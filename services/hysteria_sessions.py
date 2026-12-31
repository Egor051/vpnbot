"""The open sessions of Hysteria2 that may not go on (docs/hysteria.md).

hy2_auth is asked at the handshake only, so a session outlives its key: one that was revoked, deleted or given
another secret. The Traffic Stats API of the core ends sessions by their auth id, one at a time
(extras/trafficlogger/http.go, the same in v2.8.2 and v2.14.1): ``POST /kick`` notes the id, and the next traffic
of any session with that id closes this session and takes the note away. So one kick ends one session, two that
nobody has taken yet are one, and one that nobody takes waits for the next connection with that id.

That is why only an id that is online is kicked, and again until it is not. Which ones, nobody has to remember:
``GET /online`` gives the ids, the database says whether there still is a key with it. A key with another secret
has another id (adapters/hysteria_stats.py). Neither a restart of the bot nor an API that was down for an hour
loses a session.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import suppress
from typing import Protocol

from adapters.hysteria_stats import HysteriaStatsAdapter, HysteriaStatsUnavailable, label_of
from repositories.vpn_keys import VpnKeyRepository

logger = logging.getLogger(__name__)

PASS_SECONDS = 60
# Before every look, also while sessions end one by one. By then the one that took a kick is closed, a handshake that
# was let in just before a change is online, and many changes at once are one look.
SOON_SECONDS = 1
# IdGenerator.hysteria2_label. Whoever else the core knows did not get in with a key of the bot.
_LABEL_PREFIX = "hy2_"


class Uninstalled(Protocol):
    def is_uninstalled(self, name: str) -> bool: ...


class HysteriaSessions:
    def __init__(self, *, stats: HysteriaStatsAdapter, vpn_keys: VpnKeyRepository) -> None:
        self.stats = stats
        self.vpn_keys = vpn_keys
        self._changed = asyncio.Event()
        # What the last look left to end: so many sessions by auth id.
        self._left: dict[str, int] = {}
        self._failing = False

    def changed(self) -> None:
        """A key was revoked, deleted or given another secret: the next look is soon, not in a minute."""
        self._changed.set()

    async def look(self) -> bool:
        """Kick every auth id that has no key any more. True: sessions are ending, the next look is worth it soon."""
        online = {auth_id: count for auth_id, count in (await self.stats.query_online_ids()).items()
                  if count > 0 and auth_id.startswith(_LABEL_PREFIX)}
        # Read after them: whoever is online by then has got their key before.
        gone = online.keys() - await self.vpn_keys.hysteria2_auth_ids({label_of(auth_id) for auth_id in online})
        left = {auth_id: online[auth_id] for auth_id in sorted(gone)}
        if left:
            await self.stats.kick(list(left))
        ending = bool(left) and left != self._left
        self._left = left
        return ending

    async def try_look(self) -> bool:
        """:meth:`look` for the loop: what fails is repeated by the next one, and an API that does not answer is one
        warning, not one a minute."""
        try:
            ending = await self.look()
        except HysteriaStatsUnavailable as exc:
            logger.log(logging.DEBUG if self._failing else logging.WARNING,
                       "Hysteria2: the sessions of the keys that are gone cannot be ended, tried again every minute: %s", exc)
            self._failing = True
            return False
        except Exception:
            logger.warning("Hysteria2: the look at the open sessions failed", exc_info=True)
            return False
        if self._failing:
            self._failing = False
            logger.info("Hysteria2: the Traffic Stats API answers again")
        return ending

    async def wait_for_change(self, seconds: float) -> None:
        """Until a key goes or gets another secret, *seconds* at most."""
        with suppress(TimeoutError):
            async with asyncio.timeout(seconds):
                await self._changed.wait()
        self._changed.clear()  # what changes during the next look sets it again, and is looked at after that one


async def hysteria_sessions_loop(
    sessions: HysteriaSessions, uninstalled: Uninstalled | None = None, *, interval: float = PASS_SECONDS,
    soon: float = SOON_SECONDS,
) -> None:
    """Look at the start, *soon* seconds after a change, while sessions are ending, and every *interval* seconds."""
    while True:
        # Asked each time: the protocol can be removed from the server while the bot runs.
        removed = uninstalled is not None and uninstalled.is_uninstalled("hysteria2")
        ending = not removed and await sessions.try_look()
        if not ending:
            await sessions.wait_for_change(interval)
        await asyncio.sleep(soon)
