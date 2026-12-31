"""Xray, AWG and SOCKS5 come back by themselves (docs/operations.md#a-backend-in-trouble).

A backend :class:`~services.backend_health.BackendHealth` has marked as degraded refuses new keys and
revocations. This service repeats the reconcile every start of the bot does — after 1, 2, 5 and 10
minutes, then every 30 — and takes the mark off once it passes and no newer error came meanwhile.

* Only marked backends. One removed from the host or switched off in «⚙️ Модули» is left alone, and
  nothing is tried while the setup wizard or a protocol's removal is at work: they stop units on purpose.
* A unit that is down gets ``reset-failed`` + ``start``, once per attempt and three times an hour at
  most. A running one is never restarted: that would cut the clients.
* The reconcile runs under the backend's own lock (services/xray.py and the others), so a key that is
  being issued is never half-seen.
* A client in the config that no key owns does not go away by itself, and the bot does not remove it
  unasked: the message names it and has the button.
* The superadmins hear about a fault once and about its end once. What was told is kept in
  ``schema_meta``: a restart in between repeats nothing, and a fault that ended with it is closed.

MTProto (a failed start stops the bot) and Hysteria2 (its health probe) are not here.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal, Protocol

from models.dto import ShellResult
from services.backend_health import STARTUP_FAILED, BackendHealth, BackendType, DegradedMark
from services.relay_health import AdminsUnreachable

logger = logging.getLogger(__name__)

# The pauses before the attempts; the last one repeats.
PAUSES = (60, 120, 300, 600, 1800)
TICK_SECONDS = 15
STARTS_PER_HOUR = 3
# Nobody got the message: not before this many seconds again.
NOTICE_PAUSE = 300
META_KEY = "backend_incidents"

UnitState = Literal["running", "starting", "down", "unknown"]
Outcome = Literal["ok", "failed", "off", "busy"]


class MetaStore(Protocol):
    async def get_meta(self, key: str) -> str | None: ...

    async def set_meta(self, key: str, value: str) -> None: ...


class Systemd(Protocol):
    async def is_active(self, service_name: str) -> ShellResult: ...

    async def reset_failed(self, service_name: str) -> ShellResult: ...

    async def start(self, service_name: str) -> ShellResult: ...


@dataclass(frozen=True, slots=True)
class RecoveryTarget:
    """A backend the bot can bring back: its module, its unit and its reconcile."""

    module: str
    unit: str
    reconcile: Callable[[], Awaitable[Mapping[str, int]]]
    # A network interface that exists means "running" even when its unit was not the one to raise it.
    interface: str = ""
    # Its config: with neither the file nor a mark the backend was never installed here.
    config: Path | None = None


@dataclass(slots=True)
class Incident:
    """One fault from its first mark to its end, and what the superadmins know of it."""

    since: datetime
    # "": nothing yet; "fault": the fault; else the tag of the unknown client they were asked about.
    told: str = ""
    attempts: int = 0
    starts: int = 0
    # What the reconciles put right (keys brought back, leftovers removed).
    repaired: int = 0
    removed: list[str] = field(default_factory=list)

    def dump(self) -> dict[str, object]:
        return {"since": self.since.isoformat(), "told": self.told, "attempts": self.attempts, "starts": self.starts,
                "repaired": self.repaired, "removed": self.removed[-5:]}

    @classmethod
    def load(cls, data: object) -> Incident | None:
        if not isinstance(data, dict):
            return None
        try:
            since = datetime.fromisoformat(str(data["since"]))
            removed = data.get("removed")
            return cls(since if since.tzinfo is not None else since.replace(tzinfo=UTC), str(data.get("told") or ""),
                       int(data.get("attempts") or 0), int(data.get("starts") or 0), int(data.get("repaired") or 0),
                       [str(name) for name in removed] if isinstance(removed, list) else [])
        except (KeyError, TypeError, ValueError):
            return None


class RecoveryNotifier(Protocol):
    async def failed(self, backend: BackendType, mark: DegradedMark, unit: str, state: UnitState, at: datetime) -> None:
        """Tell the superadmins; AdminsUnreachable when none of them got it."""

    async def recovered(self, backend: BackendType, incident: Incident, seconds: int, unit: str) -> None: ...


@dataclass(slots=True)
class _Schedule:
    step: int = 0
    due: float = 0.0


class BackendRecovery:
    def __init__(
        self,
        *,
        health: BackendHealth,
        targets: Mapping[BackendType, RecoveryTarget],
        systemd: Systemd,
        store: MetaStore,
        module_on: Callable[[str], Awaitable[bool]],
        busy: Callable[[], Awaitable[bool]],
        # False under the helper model: the bot has no right to start a unit there.
        can_start: bool = True,
        notifier: RecoveryNotifier | None = None,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        interfaces: Path = Path("/sys/class/net"),
    ) -> None:
        self._health = health
        self._targets = dict(targets)
        self._systemd = systemd
        self._store = store
        self._module_on = module_on
        self._busy = busy
        self._can_start = can_start
        self.notifier = notifier
        self._clock = clock
        self._now = now
        self._interfaces = interfaces
        # Called once a backend has passed: what it was not told while it was down
        # (AccessStateService.settle_due).
        self.after_ok: Callable[[], Awaitable[object]] | None = None
        # One check at a time: the background's and a pressed «🔁 Проверить сейчас».
        self._lock = asyncio.Lock()
        self._incidents: dict[BackendType, Incident] | None = None
        self._saved = ""
        self._schedule: dict[BackendType, _Schedule] = {}
        self._starts: dict[BackendType, deque[float]] = {}
        self._quiet_until = 0.0

    @property
    def targets(self) -> Mapping[BackendType, RecoveryTarget]:
        return self._targets

    @property
    def checking(self) -> bool:
        return self._lock.locked()

    # ── the background ──────────────────────────────────────────────────────────
    async def tick(self) -> None:
        """One pass: open and close the incidents, try the backends whose pause is over."""
        async with self._lock:
            for backend in self._targets:
                await self._pass(backend)
            await self._save()

    async def _pass(self, backend: BackendType) -> None:
        incidents = await self._load()
        mark = self._health.mark_of(backend)
        if mark is None and backend not in incidents and backend not in self._schedule:
            return  # as almost always: nothing is asked of anybody
        if not await self._present(backend):
            incidents.pop(backend, None)
            self._schedule.pop(backend, None)
            self._health.plan_attempt(backend, None)
            return
        if mark is None:
            await self._close(backend)
            return
        schedule = self._schedule.get(backend)
        if schedule is None:
            schedule = self._schedule[backend] = _Schedule()
            self._plan(backend, schedule)
        incident = incidents.setdefault(backend, Incident(since=mark.since))
        if await self._busy():
            return
        await self._tell(backend, mark, incident)
        if self._clock() < schedule.due:
            return
        if await self._attempt(backend, incident) == "ok":
            await self._close(backend)
            return
        schedule.step += 1
        self._plan(backend, schedule)
        if (mark := self._health.mark_of(backend)) is not None:
            await self._tell(backend, mark, incident)

    def _plan(self, backend: BackendType, schedule: _Schedule) -> None:
        pause = PAUSES[min(schedule.step, len(PAUSES) - 1)]
        schedule.due = self._clock() + pause
        self._health.plan_attempt(backend, self._now() + timedelta(seconds=pause))

    async def _present(self, backend: BackendType) -> bool:
        return not self._health.is_uninstalled(backend) and await self._module_on(self._targets[backend].module)

    # ── one check ───────────────────────────────────────────────────────────────
    async def _attempt(self, backend: BackendType, incident: Incident | None) -> Outcome:
        """The start's reconcile once more. The mark goes only when it passed and is the same one."""
        target = self._targets[backend]
        mark = self._health.mark_of(backend)
        started = await self._raise_unit(backend, target)
        if incident is not None:
            incident.attempts += 1
            incident.starts += started
        if await self._unit_state(target) in ("down", "starting"):
            logger.warning("Backend recovery: %s is not running, nothing reconciled", target.unit)
            if mark is None:
                self._health.mark_degraded(backend, STARTUP_FAILED)
            return "failed"
        try:
            summary = await target.reconcile()
        except Exception as exc:
            logger.warning("Backend recovery: the reconcile of %s failed (%s)", target.module, type(exc).__name__, exc_info=True)
            summary = {"failed": 1}
        if incident is not None:
            incident.repaired += summary.get("recovered", 0)
        if summary.get("failed", 0):
            if self._health.mark_of(backend) is None:
                self._health.mark_degraded(backend, STARTUP_FAILED)
            return "failed"
        if mark is not None and not self._health.clear(backend, mark.generation):
            logger.warning("Backend recovery: %s passed, but a newer error came meanwhile", target.module)
        if self._health.mark_of(backend) is not None:
            return "failed"
        logger.info("Backend recovery: %s reconciled: %s", target.module, dict(summary))
        if self.after_ok is not None:
            try:
                await self.after_ok()
            except Exception:
                logger.warning("Backend recovery: what waited for %s is not done", target.module, exc_info=True)
        return "ok"

    async def _raise_unit(self, backend: BackendType, target: RecoveryTarget) -> int:
        """Start the unit when it is down. 1: it was tried."""
        if await self._unit_state(target) != "down" or not self._can_start:
            return 0
        recent = self._starts.setdefault(backend, deque(maxlen=STARTS_PER_HOUR))
        now = self._clock()
        if len(recent) == STARTS_PER_HOUR and now - recent[0] < 3600:
            return 0
        recent.append(now)
        logger.warning("Backend recovery: %s is down, starting it", target.unit)
        try:
            await self._systemd.reset_failed(target.unit)
            result = await self._systemd.start(target.unit)
            if result.returncode != 0:
                logger.warning("Backend recovery: %s did not start (rc=%s)", target.unit, result.returncode)
        except Exception:
            logger.warning("Backend recovery: starting %s failed", target.unit, exc_info=True)
        return 1

    async def _unit_state(self, target: RecoveryTarget) -> UnitState:
        try:
            said = (await self._systemd.is_active(target.unit)).stdout.strip()
        except Exception:
            logger.warning("Backend recovery: the state of %s is unknown", target.unit, exc_info=True)
            return "unknown"
        if said in ("active", "reloading") or (target.interface and (self._interfaces / target.interface).exists()):
            return "running"
        if said == "activating":
            return "starting"
        # No answer (no systemctl, a hung one) is not "down": the reconcile then says how it is.
        return "down" if said in ("inactive", "failed", "deactivating") else "unknown"

    # ── «🔁 Проверить сейчас» ───────────────────────────────────────────────────
    async def check_now(self) -> dict[BackendType, Outcome]:
        """Every backend of this service, marked or not, now: also finishes the revocations and
        deletions an earlier failure left half-done. The background keeps its own pauses."""
        async with self._lock:
            if await self._busy():
                return dict.fromkeys(self._targets, "busy")
            result: dict[BackendType, Outcome] = {}
            for backend in self._targets:
                result[backend] = await self._check(backend)
            await self._save()
            return result

    async def check_one(self, backend: BackendType) -> Outcome:
        """One backend, even of a module that is off: its records are about to be revoked."""
        async with self._lock:
            if self._health.is_uninstalled(backend) or backend not in self._targets:
                return "off"
            if await self._busy():
                return "busy"
            outcome = await self._attempt(backend, (await self._load()).get(backend))
            await self._save()
            return outcome

    async def _check(self, backend: BackendType) -> Outcome:
        config = self._targets[backend].config
        absent = config is not None and self._health.mark_of(backend) is None and not config.exists()
        if absent or not await self._present(backend):
            return "off"
        outcome = await self._attempt(backend, (await self._load()).get(backend))
        if outcome == "ok":
            await self._close(backend)
        return outcome

    async def entry_removed(self, backend: BackendType, name: str) -> Outcome:
        """The unknown client was taken out of the config by the button: check at once."""
        async with self._lock:
            incident = (await self._load()).get(backend)
            if incident is not None:
                incident.removed.append(name)
            outcome = await self._check(backend)
            mark = self._health.mark_of(backend)
            if incident is not None and mark is not None and mark.unknown is not None:
                incident.told = mark.unknown.tag  # the next one: the screen the button ends on shows it
            await self._save()
            return outcome

    # ── what the superadmins hear ───────────────────────────────────────────────
    async def _tell(self, backend: BackendType, mark: DegradedMark, incident: Incident) -> None:
        """The fault, once; once more only when it turns out to need a person: an unknown client."""
        about = mark.unknown.tag if mark.unknown is not None and mark.unknown.tag else "fault"
        if incident.told == about or (incident.told and about == "fault"):
            return
        if self.notifier is None or self._clock() < self._quiet_until:
            return
        target = self._targets[backend]
        at = self._now() + timedelta(seconds=max(0.0, self._schedule[backend].due - self._clock()))
        try:
            await self.notifier.failed(backend, mark, target.unit, await self._unit_state(target), at)
        except AdminsUnreachable:
            logger.warning("Backend recovery: nobody heard about %s, trying again later", target.module)
            self._quiet_until = self._clock() + NOTICE_PAUSE
            return
        incident.told = about
        await self._save()

    async def _close(self, backend: BackendType) -> None:
        self._schedule.pop(backend, None)
        self._health.plan_attempt(backend, None)
        incidents = await self._load()
        incident = incidents.get(backend)
        if incident is None:
            return
        if incident.told and self.notifier is not None:
            if self._clock() < self._quiet_until:
                return
            seconds = max(0, int((self._now() - incident.since).total_seconds()))
            try:
                await self.notifier.recovered(backend, incident, seconds, self._targets[backend].unit)
            except AdminsUnreachable:
                self._quiet_until = self._clock() + NOTICE_PAUSE
                return
        del incidents[backend]

    # ── kept over a restart ─────────────────────────────────────────────────────
    async def _load(self) -> dict[BackendType, Incident]:
        if self._incidents is None:
            raw = await self._store.get_meta(META_KEY)
            try:
                data = json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                logger.warning("Backend recovery: unreadable %s in schema_meta, starting afresh", META_KEY)
                data = {}
            found = {backend: Incident.load(data.get(target.module)) for backend, target in self._targets.items()} \
                if isinstance(data, dict) else {}
            self._incidents = {backend: incident for backend, incident in found.items() if incident is not None}
            self._saved = raw or "{}"
        return self._incidents

    async def _save(self) -> None:
        incidents = await self._load()
        text = json.dumps({self._targets[b].module: incident.dump() for b, incident in incidents.items()}, sort_keys=True)
        if text != self._saved:
            await self._store.set_meta(META_KEY, text)
            self._saved = text


async def backend_recovery_loop(service: BackendRecovery) -> None:
    """The ``backend-recovery`` task of main.py. A failing pass is logged, the next one goes on."""
    while True:
        try:
            await service.tick()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("Backend recovery pass failed", exc_info=True)
        await asyncio.sleep(TICK_SECONDS)
