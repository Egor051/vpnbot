"""«🛟 Следить за main»: a relay abroad tells that the main server is gone (docs/rescue-bot.md).

The rescue bot works while the main bot does not, but on the same server. A relay abroad looks at
the server from outside (scripts/vpn-relay-watch) and writes with the rescue bot's token; it only
sends. Which relays do is kept in ``schema_meta``; what a relay has is in its status
(``main_watch``, agent 22+), with a mark of the config it was given. :meth:`MainWatchService.sync`
brings a relay that differs in line: another token, another superadmin, another address of the
server, no rescue bot any more. The token passes through here on its way to the agent's stdin and
is kept nowhere.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import ipaddress
import json
import logging
import time
import weakref
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from typing import Any, Protocol

from config.settings import Settings
from models.dto import Relay, WizardRun
from services.errors import InvalidOperation, ServiceError
from services.relays import AGENT_MAIN_WATCH, RelayService, agent_older_than, main_watch_report, watches_main
from services.rescue import RescueService

logger = logging.getLogger(__name__)

META_RELAYS = "main_watch_relays"
RETRY_SECONDS = 1800.0
DEFAULT_API = "https://api.telegram.org"


class _Meta(Protocol):
    async def get_meta(self, key: str) -> str | None: ...

    async def set_meta(self, key: str, value: str) -> None: ...


@dataclass(frozen=True, slots=True)
class WatchView:
    """What the page says: *state* is no_rescue · old_agent · off · pending · ok · port · down · net ·
    token · unsent."""

    relay: Relay
    state: str

    @property
    def on(self) -> bool:
        return self.state not in ("no_rescue", "old_agent", "off")


class MainWatchService:
    def __init__(
        self,
        *,
        relays: RelayService,
        rescue: RescueService,
        store: _Meta,
        settings: Settings,
        main_ipv4: Callable[[], Awaitable[str | None]],
        failover_on: Callable[[], bool],
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.relays = relays
        self.rescue = rescue
        self.store = store
        self.settings = settings
        self._main_ipv4 = main_ipv4
        self._failover_on = failover_on
        self._monotonic = monotonic
        self._failed: dict[int, float] = {}
        self._task: asyncio.Task[None] | None = None
        self._retry: asyncio.TimerHandle | None = None
        self._again = False
        # The list is read and written back: two admins at once must not lose one another's choice.
        self._list = asyncio.Lock()
        # One relay is changed by one at a time, from the look at the list to the relay's answer: a
        # pass of :meth:`sync` that began before «off» would bring the token back after it. A lock
        # lives while somebody has it or waits for it.
        self._turns: weakref.WeakValueDictionary[int, asyncio.Lock] = weakref.WeakValueDictionary()

    def _turn(self, relay_id: int) -> asyncio.Lock:
        return self._turns.setdefault(relay_id, asyncio.Lock())

    async def chosen(self) -> set[int]:
        try:
            data: Any = json.loads(await self.store.get_meta(META_RELAYS) or "[]")
        except ValueError:
            data = []
        return {i for i in data if type(i) is int} if isinstance(data, list) else set()

    async def _choose(self, relay_id: int, on: bool) -> None:
        async with self._list:
            there = {relay.id for relay in await self.relays.managed_relays()}
            ids = (await self.chosen() & there) | ({relay_id} if on else set())
            await self.store.set_meta(META_RELAYS, json.dumps(sorted(ids if on else ids - {relay_id})))

    # ---------------------------------------------------------------- the page
    async def view(self, actor_user_id: int, relay_id: int) -> WatchView:
        relay = await self.relays.get(actor_user_id, relay_id)
        report = main_watch_report(relay) or {}
        if not watches_main(relay):
            if agent_older_than(relay.agent, AGENT_MAIN_WATCH):
                return WatchView(relay, "old_agent")
            if not (await self.rescue.status()).configured:
                return WatchView(relay, "no_rescue")
            return WatchView(relay, "pending" if relay_id in await self.chosen() else "off")
        error, seen = report.get("error"), str(report.get("seen") or "")
        if error:
            return WatchView(relay, "token" if error == "token" else "unsent")
        return WatchView(relay, seen if seen in ("ok", "port", "down", "net") else "pending")

    async def enable(self, actor_user_id: int, relay_id: int) -> WatchView:
        """The relay greets *actor_user_id* in the rescue bot first: it proves that it can write."""
        async with self._turn(relay_id):
            relay = await self.relays.get(actor_user_id, relay_id)
            if not relay.external:
                raise InvalidOperation("not a relay abroad", key="main_watch_err_location", params={"name": relay.name})
            if agent_older_than(relay.agent, AGENT_MAIN_WATCH):
                raise InvalidOperation("агент relay устарел", key="relay_agent_outdated", params={"name": relay.name})
            config = await self._config(relay)
            if config is None:
                raise InvalidOperation("no rescue bot", key="main_watch_err_no_rescue")
            await self.relays.main_watch_set(actor_user_id, relay_id, {**config, "greet": actor_user_id})
            await self._choose(relay_id, True)
            self._later(owed=True)
        return await self.view(actor_user_id, relay_id)

    async def disable(self, actor_user_id: int, relay_id: int) -> WatchView:
        """Off here first: a relay that does not answer is asked again until it does (:meth:`_later`)."""
        async with self._turn(relay_id):
            relay = await self.relays.get(actor_user_id, relay_id)
            await self._choose(relay_id, False)
            if watches_main(relay):
                try:
                    await self.relays.main_watch_off(actor_user_id, relay_id)
                except ServiceError:
                    self._later(owed=True)
                    raise
        return await self.view(actor_user_id, relay_id)

    @contextlib.asynccontextmanager
    async def leaving(self, relay_id: int) -> AsyncIterator[None]:
        """The bot forgets the relay's agent (services/relays.py ``detach_agent``): from the token's
        deletion there to the record's here nothing gives it one again, and an agent it gets later does
        not watch unasked. An agent that stays after all watches as before."""
        async with self._turn(relay_id):
            on = relay_id in await self.chosen()
            if on:
                await self._choose(relay_id, False)
            try:
                yield
            except BaseException:
                if on:
                    await self._choose(relay_id, True)
                    self.poke()
                raise

    # ---------------------------------------------------------------- what a relay is told
    async def _config(self, relay: Relay) -> dict[str, Any] | None:
        """None: no rescue bot is connected."""
        shared = await self.rescue.share()
        if shared is None:
            return None
        token, api_base = shared
        status = (relay.agent.last_status or {}) if relay.agent is not None else {}
        host = await self._main_ipv4() or _ipv4(status.get("live_target"))
        if host is None:
            raise InvalidOperation("нет IPv4 main", key="fb_err_no_main_ipv4")
        tcp = status.get("tcp")
        forwarded = [p for p in tcp if type(p) is int] if isinstance(tcp, list) else []
        port = self.settings.xray_public_port
        config: dict[str, Any] = {
            "token": token,
            # A Bot API server of our own on this host is out of a relay's reach.
            "api_base": api_base if api_base.startswith("https://") else DEFAULT_API,
            "name": relay.name, "host": host, "port": port if port in forwarded or not forwarded else forwarded[0],
            "ssh": list(dict.fromkeys((self.settings.ssh_port, 22))),
            "admins": [{"id": i, "lang": await self.rescue.language(i) or "ru"} for i in sorted(self.rescue.admin_ids)],
            "failover": self._failover_on(),
        }
        mark = hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()[:16]
        return {**config, "mark": mark}

    async def _bring(self, relay: Relay, chosen: AbstractSet[int]) -> None:
        """This relay as it should be. Nothing is asked of one that is."""
        on = watches_main(relay)
        wanted = relay.id in chosen and relay.external
        if (not on and not wanted) or agent_older_than(relay.agent, AGENT_MAIN_WATCH):
            return
        config = await self._config(relay) if wanted else None
        if config is None:
            if on:
                await self.relays.main_watch_off(None, relay.id)
        elif not on or (main_watch_report(relay) or {}).get("mark") != config["mark"]:
            await self.relays.main_watch_set(None, relay.id, config)

    # ---------------------------------------------------------------- in line
    async def relay_status(self, relay: Relay, payload: Mapping[str, Any]) -> None:
        """A kept status (a listener of services/relays.py)."""
        if isinstance(payload.get("main_watch"), Mapping) and (watches_main(relay) or relay.id in await self.chosen()):
            self.poke()

    async def wizard_finished(self, run: WizardRun) -> None:
        """The server has another address, or is another one."""
        if run.mode in ("ipchange", "domain", "restore", "settings"):
            self.poke()

    def _later(self, *, owed: bool) -> None:
        """The next pass by itself, while a relay watches or still owes a change: nothing else may ever
        wake this up, without RELAY_HEALTH_INTERVAL and for a relay that is switched off in the list.
        It also finds what tells nobody: a language, a port. A pass
        without a difference asks no relay."""
        if self._retry is not None:
            self._retry.cancel()
        self._retry = asyncio.get_running_loop().call_later(RETRY_SECONDS, self.poke) if owed else None

    def poke(self) -> None:
        self._again = True
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="main-watch-sync")

    async def _run(self) -> None:
        owed = True
        while self._again:
            self._again = False
            try:
                await self.sync()
                chosen = await self.chosen()
                # One that watches and is not in the list too: its «off» failed during this pass.
                owed = bool(self._failed) or any(r.id in chosen or watches_main(r) for r in await self.relays.managed_relays())
            except Exception:
                owed = True
                logger.warning("The relays that watch this server were not brought in line", exc_info=True)
        self._later(owed=owed)

    async def sync(self) -> None:
        managed = await self.relays.managed_relays()
        for gone in self._failed.keys() - {relay.id for relay in managed}:
            del self._failed[gone]
        for listed in managed:
            failed = self._failed.get(listed.id)
            if failed is not None and self._monotonic() - failed < RETRY_SECONDS:
                continue
            async with self._turn(listed.id):
                # Both anew: the relay before this one took its time, or somebody switched this one.
                chosen = await self.chosen()
                relay = next((r for r in await self.relays.managed_relays() if r.id == listed.id), None)
                if relay is None:
                    continue
                try:
                    await self._bring(relay, chosen)
                    self._failed.pop(relay.id, None)
                except ServiceError as exc:
                    self._failed[relay.id] = self._monotonic()
                    logger.info("Relay %s: its watch over this server was not brought in line: %s", relay.name, exc)

    async def shutdown(self) -> None:
        if self._retry is not None:
            self._retry.cancel()
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


def _ipv4(value: object) -> str | None:
    try:
        return str(ipaddress.IPv4Address(str(value)))
    except ValueError:
        return None
