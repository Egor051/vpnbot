"""The open sessions of Hysteria2 that may not go on (docs/hysteria.md).

hy2_auth is asked at the handshake only, so a session outlives its key: one that was revoked, deleted or given
another secret. The Traffic Stats API of the core ends sessions by the label of the key, one at a time
(extras/trafficlogger/http.go, the same in v2.8.2 and v2.14.1): ``POST /kick`` notes the label, and the next
traffic of any session with that label closes this session and takes the note away. So

- one kick ends one session, and two that nobody has taken yet are one;
- one that nobody takes waits for the next connection of the key;
- while one waits, the counters of the label stand still.

That is why only a label that is online is kicked, and again until it is not. The keys that went are not
remembered: ``GET /online`` gives the label, the database says whether it still belongs to a key that gives
access. Neither a restart of the bot nor an API that was down for an hour loses one.

A key that was given another secret stays in use and keeps its label. There as many sessions are ended as were
online at the change. That number is kept in ``schema_meta``: a run of «🚨 Компрометация» that changes REALITY
too restarts the bot a few seconds later.
"""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import suppress
from dataclasses import astuple, dataclass
from time import time
from typing import Protocol

from adapters.hysteria_stats import HysteriaStatsAdapter, HysteriaStatsUnavailable
from repositories.vpn_keys import VpnKeyRepository

logger = logging.getLogger(__name__)

PASS_SECONDS = 60
# Between two looks while sessions end one by one, and at least between any two: the session that took a kick is
# closed by then, and what changes meanwhile is one look.
SOON_SECONDS = 2
# schema_meta: {"<label>": [since, left, moved]} — the fields of _Replaced.
META_REPLACED = "hysteria2_old_sessions"
# The keys with another secret whose old sessions are still counted: so many, the latest ones, for so long.
_REPLACED_KEYS = 1000
_REPLACED_SECONDS = 24 * 3600
# IdGenerator.hysteria2_label. Whoever else the core knows did not get in with a key of the bot.
_LABEL_PREFIX = "hy2_"


class Uninstalled(Protocol):
    def is_uninstalled(self, name: str) -> bool: ...


class MetaStore(Protocol):
    async def get_meta(self, key: str) -> str | None: ...

    async def set_meta(self, key: str, value: str) -> None: ...


@dataclass(slots=True)
class _Replaced:
    """The sessions that came in with the secret a key had before *since*."""

    since: int
    # How many are still to end. None: nobody has looked since the change.
    left: int | None = None
    # What the label had moved in all right after the last kick. None: no kick waits.
    moved: int | None = None

    def count(self, online: int, moved: int) -> int:
        """How many are still to end, now that *online* sessions are open and the label has moved *moved* bytes."""
        left = online if self.left is None else self.left
        if self.moved is not None:
            if moved < self.moved:
                left = 0  # the core was restarted: whoever is online came in with the new secret
            elif moved > self.moved:
                left -= 1  # the kick was taken, or nothing would have moved
        self.left, self.moved = min(left, online), None
        return self.left


class HysteriaSessions:
    def __init__(self, *, stats: HysteriaStatsAdapter, vpn_keys: VpnKeyRepository, store: MetaStore) -> None:
        self.stats = stats
        self.vpn_keys = vpn_keys
        self.store = store
        # By label, the oldest first; and what of it is in the database (None: not read yet).
        self._replaced: dict[str, _Replaced] = {}
        self._stored: str | None = None
        self._changed = asyncio.Event()
        # What the last look left to end: so many sessions by label.
        self._left: dict[str, int] = {}
        self._failing = False

    def key_gone(self) -> None:
        """A key was revoked or deleted: the next look is now, not in a minute."""
        self._changed.set()

    async def secret_replaced(self, label: str) -> None:
        """The key with *label* has another secret, and whoever is online now came in with the old one."""
        await self._read()
        self._replaced.pop(label, None)
        self._replaced[label] = _Replaced(int(time()))
        if len(self._replaced) > _REPLACED_KEYS:
            del self._replaced[next(iter(self._replaced))]
        self._changed.set()
        await self._write()

    async def look(self) -> bool:
        """Kick every label that has a session to end. True: sessions are ending, the next look is worth it soon."""
        await self._read()
        replaced = dict(self._replaced)
        online = {label: count for label, count in (await self.stats.query_online()).items()
                  if count > 0 and label.startswith(_LABEL_PREFIX)}
        moved = await self._moved() if any(one.moved is not None for one in replaced.values()) else {}
        # Read after the others: whoever is online by then has got their key before.
        gone = online.keys() - await self.vpn_keys.hysteria2_labels()
        left = {label: online[label] for label in gone}
        counted: dict[str, _Replaced] = {}
        for label, one in replaced.items():
            if self._replaced.get(label) is not one:
                continue  # replaced once more meanwhile: the next look counts anew
            still = one.count(online.get(label, 0), moved.get(label, 0))
            if still <= 0 or label in gone or time() - one.since >= _REPLACED_SECONDS:
                del self._replaced[label]
            else:
                left[label], counted[label] = still, one
        if left:
            await self.stats.kick(sorted(left))
        if counted:
            moved = await self._moved()
            for label, one in counted.items():
                one.moved = moved.get(label, 0)
        await self._write()
        ending = bool(left) and left != self._left
        self._left = left
        return ending

    async def _read(self) -> None:
        """What was left when the bot stopped: once, before anything else is counted."""
        if self._stored is not None:
            return
        stored = await self.store.get_meta(META_REPLACED) or ""
        try:
            replaced = {label: _Replaced(*fields) for label, fields in json.loads(stored or "{}").items()}
        except (AttributeError, TypeError, ValueError):
            replaced = {}
        if self._stored is None:  # nobody was faster
            self._replaced, self._stored = replaced, stored

    async def _write(self) -> None:
        state = json.dumps({label: astuple(one) for label, one in self._replaced.items()}) if self._replaced else ""
        if state != self._stored:
            await self.store.set_meta(META_REPLACED, state)
            self._stored = state

    async def _moved(self) -> dict[str, int]:
        return {label: up + down for label, (up, down) in (await self.stats.query_all()).items()}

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
    """Look at the start, at every change, while sessions are ending, and every *interval* seconds."""
    while True:
        # Asked each time: the protocol can be removed from the server while the bot runs.
        removed = uninstalled is not None and uninstalled.is_uninstalled("hysteria2")
        ending = not removed and await sessions.try_look()
        await asyncio.sleep(soon)
        if not ending:
            await sessions.wait_for_change(interval)
