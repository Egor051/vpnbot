"""«🧪 Учебная проверка» (docs/failover.md «The drill»): one relay in Russia goes through a spare
server for two minutes on purpose, the traffic is checked, and it comes back.

WHO ENDS IT. The relay itself (scripts/vpn-relay-failover ``drill``): its 30-second timer brings
it back when the time is up or at the first probe the spare fails, whether the bot is there or
not. The bot only watches — and returns the relay earlier when the traffic does not pass, or
later when the relay did not do it by itself.

WHAT IS CHECKED. While the relay is on the spare: that its forward really has the spare's
address, and a verified TLS handshake the whole way, client's end first: → the relay in Russia
→ the spare → main. The relay adds its own probe of the spare: 32 KB of data and UDP. After it:
that the forward has main's address again and the traffic passes.

THE BOT'S RESTART. The run is stored (services/tracked_ops.py) before the relay is told, so it is
followed to its end afterwards, in the same message.

Refused: while the names are at a spare server, or the relay is not on main — then the failover
is at work for real.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

from config.settings import Settings
from models.dto import Relay
from services.errors import InvalidOperation, ServiceError
from services.fallback import FallbackService
from services.relay import relay_ipv4
from services.relay_failover import (
    MAX_UPSTREAMS,
    Block,
    Drill,
    FailoverState,
    failover_report,
    failover_state,
    upstream_id,
)
from services.relay_health import tls_probe
from services.relays import AGENT_DRILL, AGENT_FAILOVER, RelayFailoverRefused, RelayService, agent_older_than, agent_uninstalled
from services.service_text import error_said
from services.tracked_ops import MetaStore, Waiter
from services.users import UserService

logger = logging.getLogger(__name__)

DRILL_SECONDS = 120
# How often the relay is asked, and how many failed checks of the traffic end the drill.
POLL_SECONDS = 15.0
TRAFFIC_TRIES = 3
# The relay's timer comes every 30 s and a pass takes up to a minute: later than this after the
# drill's time the bot returns the relay itself.
RETURN_GRACE_SECONDS = 120.0
# The relay is not asked any longer than this: it returns by itself, the report says so.
FOLLOW_SECONDS = DRILL_SECONDS + 600.0
OP_KIND = "failover_drill"
META_LAST = "failover_drill_last"
STEPS = ("switch", "traffic", "wait", "back")

Probe = Callable[[str, int, str], Awaitable[bool]]
Progress = Callable[[str, str, int | None], Awaitable[None]]


async def _no_progress(step: str, state: str, percent: int | None) -> None:
    return None


@dataclass(frozen=True, slots=True)
class DrillOption:
    """One drill that can be asked for, or why not."""

    relay: Relay
    spare: Relay | None = None
    block: Block | None = None


@dataclass(frozen=True, slots=True)
class DrillReport:
    relay: str
    spare: str
    at: int
    # The forward had the spare's address; the traffic passed the whole way (None: not checked);
    # the forward has main's address again (None: nobody could say).
    switched: bool = False
    traffic: bool | None = None
    returned: bool | None = None
    # The relay's own probe of the spare: how long, and whether UDP passes (reported only).
    ms: int | None = None
    udp: bool | None = None
    # What went wrong: "" | backup | traffic | unseen | main_dead | stopped | lost | not_started.
    trouble: str = ""
    stage: str = ""
    error: str = ""
    seconds: int = 0

    @property
    def ok(self) -> bool:
        return self.switched and self.traffic is True and self.returned is True and not self.trouble

    @classmethod
    def parse(cls, raw: str | None) -> DrillReport | None:
        try:
            data = json.loads(raw) if raw else None
            return cls(**data) if isinstance(data, dict) else None
        except (ValueError, TypeError):
            return None


@dataclass(slots=True)
class DrillRun:
    """What is known of a drill that goes on; the handler stores it with the message: *data* is
    what the bot has seen so far."""

    relay_id: int
    spare_id: int
    started_at: int
    # The relay's last drill before this one: never taken for it.
    previous: int | None = None
    data: dict[str, Any] = field(default_factory=dict)


class RelayDrillService:
    def __init__(
        self,
        *,
        relays: RelayService,
        fallback: FallbackService,
        users: UserService,
        store: MetaStore,
        settings: Settings,
        clock: Callable[[], float] = time.time,
        probe: Probe = tls_probe,
    ) -> None:
        self.relays = relays
        self.fallback = fallback
        self.users = users
        self.store = store
        self.settings = settings
        self._clock = clock
        self._probe = probe
        # One at a time: two relays leaving main at once would be a cut, not a drill.
        self._running: int | None = None

    @property
    def running(self) -> bool:
        return self._running is not None

    async def last(self) -> DrillReport | None:
        return DrillReport.parse(await self.store.get_meta(META_LAST))

    # ── what can be asked for ─────────────────────────────────────────────────

    async def options(self, actor_user_id: int) -> tuple[DrillOption, ...]:
        """Every relay in Russia with every spare it knows; a relay that cannot — once, with why."""
        await self.users.require_superadmin(actor_user_id)
        relays = await self.relays.relays.list_all()
        found: list[DrillOption] = []
        for relay in relays:
            if not relay.enabled or not relay.internal:
                continue
            block = self._block(relay)
            spares = [] if block is not None else self._spares(relay, relays)
            if block is None and not spares:
                block = Block("drill_block_no_spare", {"name": relay.name})
            found += [DrillOption(relay, spare) for spare in spares] if block is None else [DrillOption(relay, block=block)]
        return tuple(found)

    @staticmethod
    def _state(relay: Relay) -> FailoverState | None:
        return failover_state(failover_report(relay))

    def _block(self, relay: Relay) -> Block | None:
        agent = relay.agent
        if agent is None or agent_uninstalled(agent):
            return Block("rf_block_no_agent", {"name": relay.name})
        if agent_older_than(agent, AGENT_DRILL):
            return Block("rf_block_old_agent", {"name": relay.name, "have": agent.agent_version or "?", "need": AGENT_DRILL})
        state = self._state(relay)
        if state is None:
            return Block("drill_block_not_ready", {"name": relay.name})
        if not state.on_main:
            return Block("drill_block_away", {"name": relay.name, "upstream": state.current})
        return None

    def _spares(self, relay: Relay, relays: Sequence[Relay]) -> list[Relay]:
        """The spares in the relay's own list, in its order: what it was told last."""
        report = failover_report(relay) or {}
        config = report.get("config")
        rows = config.get("upstreams") if isinstance(config, Mapping) else None
        told = [str(row.get("id") or "") for row in rows if isinstance(row, Mapping)] if isinstance(rows, list) else []
        by_id = {upstream_id(r, relays): r for r in relays if r.enabled and r.external}
        return [by_id[ident] for ident in told[:MAX_UPSTREAMS] if ident in by_id]

    # ── a run ─────────────────────────────────────────────────────────────────

    async def begin(self, actor_user_id: int, relay_id: int, spare_id: int) -> DrillRun:
        """Everything that can refuse a drill without touching the relay. The run it gives is
        stored by the caller before :meth:`run`."""
        options = await self.options(actor_user_id)
        mine = [o for o in options if o.relay.id == relay_id]
        if not mine:
            raise InvalidOperation("relay не найден", key="err_relay_not_found")
        if mine[0].block is not None:
            raise InvalidOperation("проверка невозможна", key=mine[0].block.key, params=mine[0].block.params)
        option = next((o for o in mine if o.spare is not None and o.spare.id == spare_id), None)
        if option is None:
            raise InvalidOperation("нет такого запасного", key="drill_block_no_spare", params={"name": mine[0].relay.name})
        if (await self.fallback.view()).mode_on or await self.fallback.repo.switching():
            raise InvalidOperation("имена на запасном сервере", key="drill_err_names_away")
        if self._running is not None:
            raise InvalidOperation("проверка уже идёт", key="drill_err_running")
        if await self._traffic(option.relay) is not True:
            raise InvalidOperation("трафик не проходит и так", key="drill_err_no_traffic", params={"name": option.relay.name})
        state = self._state(option.relay)
        previous = state.drill.at if state is not None and state.drill is not None else None
        return DrillRun(relay_id, spare_id, int(self._clock()), previous=previous)

    async def run(
        self, actor_user_id: int, run: DrillRun, *, timer: Waiter, stop: asyncio.Event | None = None,
        on_progress: Progress = _no_progress, resumed: bool = False,
    ) -> DrillReport:
        """The drill from the command to the report. *resumed*: the bot restarted meanwhile and
        only watches. A refusal of the relay is raised; *stop* set — CancelledError, the relay
        ends it alone."""
        await self.users.require_superadmin(actor_user_id)
        if self._running is not None:
            raise InvalidOperation("проверка уже идёт", key="drill_err_running")
        self._running = run.relay_id
        try:
            relays = await self.relays.relays.list_all()
            relay = next((r for r in relays if r.id == run.relay_id), None)
            spare = next((r for r in relays if r.id == run.spare_id), None)
            if relay is None or spare is None:
                raise InvalidOperation("relay не найден", key="err_relay_not_found")
            watch = _Watch(self, actor_user_id, run, relay, spare, upstream_id(spare, relays), timer, stop or asyncio.Event(), on_progress)
            if not resumed:
                await watch.start()
            report = await watch.follow()
            await self.store.set_meta(META_LAST, json.dumps(asdict(report), sort_keys=True))
            return report
        finally:
            self._running = None

    async def _traffic(self, relay: Relay) -> bool:
        """A verified TLS handshake with main's site through *relay*, as a client's: from main,
        and when main itself is cut off from the relay — from a relay abroad."""
        address, port, sni = relay_ipv4(relay) or relay.host.lower(), self.settings.xray_public_port, self.settings.xray_sni
        if await self._probe(address, port, sni):
            return True
        target = f"{address}:{port}/{sni}"
        for other in await self.relays.relays.list_all():
            if not other.enabled or not other.external or other.agent is None or agent_uninstalled(other.agent) \
                    or agent_older_than(other.agent, AGENT_FAILOVER):
                continue
            try:
                found = await self.relays.probe_from(other.id, [target])
            except ServiceError as exc:
                logger.info("Drill: relay %s could not be asked about %s: %s", other.name, relay.name, exc)
                continue
            rows = (found or {}).get("targets")
            row = rows.get(target) if isinstance(rows, Mapping) else None
            if isinstance(row, Mapping) and row.get("ok") is True:
                return True
        return False


class _Watch:
    """One run being followed."""

    def __init__(
        self, service: RelayDrillService, actor: int, run: DrillRun, relay: Relay, spare: Relay, ident: str, timer: Waiter,
        stop: asyncio.Event, on_progress: Progress,
    ) -> None:
        self.service, self.actor, self.run_, self.relay, self.spare, self.ident = service, actor, run, relay, spare, ident
        self.timer, self.stop, self.on_progress = timer, stop, on_progress
        # What the bot saw before its restart, if there was one.
        self.switched = run.data.get("switched") is True
        self.traffic: bool | None = True if run.data.get("traffic") is True else None
        self.failed = 0
        self.asked_back = False
        self.drill: Drill | None = None

    async def start(self) -> None:
        """An ssh session that died says nothing about the drill: the status does."""
        await self.on_progress("switch", "run", None)
        try:
            await self.service.relays.failover_drill(self.actor, self.relay.id, self.ident, DRILL_SECONDS)
        except RelayFailoverRefused:
            raise
        except ServiceError as exc:
            if not (exc.key or "").startswith("relay_ssh"):
                raise
            logger.info("Drill: the answer of relay %s was lost (%s) — its status decides", self.relay.name, exc)

    async def follow(self) -> DrillReport:
        began = self.timer.now()
        seen, error = False, ""
        while True:
            elapsed = self.timer.now() - began
            status, error = await self._status(error)
            if status is not None:
                state = failover_state(status.get("failover") if isinstance(status.get("failover"), Mapping) else None)
                drill = state.drill if state is not None else None
                mine = drill if drill is not None and drill.at != self.run_.previous and drill.to == self.ident else None
                if mine is not None:
                    seen, self.drill = True, mine
                    if mine.ended is not None:
                        return await self._over(mine, str(status.get("live_target") or ""))
                    await self._check(str(status.get("live_target") or ""))
                    if self.failed >= TRAFFIC_TRIES or elapsed > DRILL_SECONDS + RETURN_GRACE_SECONDS:
                        await self._back()
                    else:
                        await self.on_progress("wait", "run", min(99, int(elapsed * 100 / DRILL_SECONDS)))
                elif not seen and elapsed >= 4 * POLL_SECONDS:
                    return self._report(trouble="not_started", error=error)
            if elapsed >= FOLLOW_SECONDS:
                return self._report(trouble="lost", error=error)
            if await self.timer.wait(self.stop, POLL_SECONDS):
                raise asyncio.CancelledError

    async def _status(self, error: str) -> tuple[Mapping[str, Any] | None, str]:
        try:
            return (await self.service.relays.system_status(self.relay.id)).payload, ""
        except ServiceError as exc:
            return None, str(error_said(exc))[:200] or error

    async def _check(self, live: str) -> None:
        """The relay is on the spare: does the forward say so, does the traffic pass."""
        fallback = self.service.fallback
        if not self.switched and live and live != await fallback.main_ipv4() and live == (await fallback.spare_ipv4(self.spare) or live):
            self.switched = self.run_.data["switched"] = True
            await self.on_progress("switch", "ok", None)
        if self.traffic is True:
            return
        await self.on_progress("traffic", "run", None)
        if self.switched and await self.service._traffic(self.relay):
            self.traffic, self.failed = True, 0
            self.run_.data["traffic"] = True
            await self.on_progress("traffic", "ok", None)
            return
        self.failed += 1
        if self.failed >= TRAFFIC_TRIES:
            self.traffic = False
            await self.on_progress("traffic", "fail", None)

    async def _back(self) -> None:
        """Now, not when the time is up. A refusal (main does not answer the relay) is no
        reason to insist: the relay tries again every 30 seconds."""
        await self.on_progress("back", "run", None)
        self.failed = 0  # asked again only after another series of failures
        try:
            await self.service.relays.failover_return(self.actor, self.relay.id)
            self.asked_back = True
        except ServiceError as exc:
            logger.warning("Drill: relay %s could not be returned to main: %s", self.relay.name, exc)

    async def _over(self, drill: Drill, live: str) -> DrillReport:
        await self.on_progress("wait", "ok", None)
        await self.on_progress("back", "run", None)
        main = await self.service.fallback.main_ipv4()
        returned: bool | None = live == main if live and main else None
        if returned:
            returned = await self._passes()
        await self.on_progress("back", "ok" if returned else "fail", None)
        trouble = drill.why if drill.why != "time" else ""
        if trouble == "stopped" and self.asked_back:
            # The bot ended it itself.
            trouble = "traffic" if self.traffic is False else ""
        elif not trouble and self.traffic is not True:
            # None: the bot was not there to check it (its own restart).
            trouble = "traffic" if self.traffic is False else "unseen"
        if drill.why != "not_started":
            self.switched = True  # the relay itself says it was there
        return self._report(trouble=trouble, returned=returned)

    async def _passes(self) -> bool:
        """The connections are dropped with the switch: the first try may be too early."""
        for _ in range(TRAFFIC_TRIES):
            if await self.service._traffic(self.relay):
                return True
            if await self.timer.wait(self.stop, POLL_SECONDS / 3):
                raise asyncio.CancelledError
        return False

    def _report(self, *, trouble: str, returned: bool | None = None, error: str = "") -> DrillReport:
        drill = self.drill
        return DrillReport(
            relay=self.relay.name, spare=self.spare.name, at=self.run_.started_at, switched=self.switched, traffic=self.traffic,
            returned=returned, ms=drill.ms if drill is not None else None, udp=drill.udp if drill is not None else None,
            trouble=trouble, stage=drill.stage if drill is not None else "", error=error or (drill.error if drill is not None else ""),
            seconds=drill.ended - drill.at if drill is not None and drill.ended is not None else 0,
        )
