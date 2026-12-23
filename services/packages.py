"""The OS packages of the main server and the relays (docs/packages.md).

ONE engine on every host — scripts/vpn-pkg-update — and three ways to it:

* **the daily check** (vpn-pkg-check.timer, both roles): apt-get update and a SIMULATED
  upgrade, security / kernel / other, a broken source as a line of its own. The main
  server's ``check.json`` is read here; a relay's summary arrives in its agent's ``status``
  (``packages``, agent 14), which the health loop records;
* **the main server's upgrade**: the wizard's ``packages`` mode — plan (a fresh check and
  the pre-checks), TOTP, apply in the wizard's own unit (needrestart may restart the bot:
  the unit outlives it, and the wizard's watch resumes after the restart), verify;
* **a relay's upgrade**: the agent's ``pkg-upgrade`` (its network check first — dns /
  egress refuse it with the reasons an update gives) runs the engine in the relay's
  vpn-pkg-update.service; the bot follows ``pkg-status`` with services/tracked_ops.py —
  across a lost connection and its own restart. «All relays» go one at a time, a report each;
  while the state of one is unknown (still running past the limit, or unreachable) the queue waits.

The setting (``schema_meta`` ``packages_settings``): the mode — ``off`` (the default:
nothing is told or done), ``notify`` (a new set of updates is told once), ``confirm`` (told
with the buttons that start it), ``auto_security`` (security updates are installed by the
bot in the maintenance window, everything else is told with its buttons) — and the window
(UTC hour, length).

unattended-upgrades: where it is ENABLED (APT::Periodic::Unattended-Upgrade), it installs
the security updates itself, daily — the bot does not race it: no automatic security
upgrade there (its own runs still can be started by hand; they wait for the dpkg lock it
holds, or refuse while it runs). What it installed is shown (its log), and the reboot it
leaves required is caught like any other: one notice per set of packages that asked.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from models.dto import Relay, WizardRun
from models.enums import AuditEntityType
from services.service_text import ServiceText, service_text
from services.audit import AuditService
from services.errors import InvalidOperation, ServiceError
from services.relays import RelayDeployDetached
from services.tracked_ops import (
    FINISHED,
    MAX_AGE_SECONDS,
    OUTCOME_FINISHED,
    OUTCOME_UNCONFIRMED,
    RUNNING,
    STALE,
    FollowResult,
    TrackedOp,
    TrackedOps,
    Waiter,
    follow,
    fresh,
)
from utils.redact import redact_value

logger = logging.getLogger(__name__)

META_SETTINGS = "packages_settings"
META_NOTICE = "packages_notice"
META_AUTO = "packages_auto"
MODES = ("off", "notify", "confirm", "auto_security")
DEFAULT_MODE = "off"
SCOPES = ("security", "all")
WINDOW_HOURS = (1, 2, 3, 4, 6)
DEFAULT_WINDOW = (3, 2)
CHECK_FILE = Path("/var/lib/vpn-pkg-update/check.json")
REBOOT_FLAG = Path("/var/run/reboot-required")
REBOOT_PKGS = Path("/var/run/reboot-required.pkgs")
CHECK_MAX = 1 << 20
MAIN = "main"
WIZARD_MODE = "packages"
TRACK_KIND = "pkg_update"
# How often the idle loop looks at the checks (they change daily).
TICK_EVERY_SECONDS = 600
# A relay's upgrade: asked every FOLLOW_INTERVAL; a status that is not this run's may stand
# START_GRACE; never seen running and never reachable for UNREACHABLE_LIMIT; seen running and
# not done after LIMIT (apt with a kernel on a 1 vCPU relay: well under an hour).
FOLLOW_INTERVAL = 15.0
FOLLOW_START_GRACE = 180.0
FOLLOW_UNREACHABLE_LIMIT = 30 * 60.0
FOLLOW_LIMIT = 3 * 3600.0
# After those limits the relay's state is unknown (or apt still runs): asked this often until
# it is known, and the queue waits — for a day at most (tracked_ops drops an older operation).
UNRESOLVED_INTERVAL = 300.0
CLOCK_SKEW_SECONDS = 300
NOTICE_HOSTS_MAX = 64
UNIT_LIVE = ("active", "activating", "reloading")


class MetaStore(Protocol):
    async def get_meta(self, key: str) -> str | None: ...

    async def set_meta(self, key: str, value: str) -> None: ...


class Superadmins(Protocol):
    async def require_superadmin(self, user_id: int) -> object: ...


class Wizard(Protocol):
    async def start(
        self, actor_user_id: int | None, mode_key: str, raw_params: dict[str, object] | None = None, *,
        chat_id: int | None = None, message_id: int | None = None, origin: str = "manual", confirmed: bool = False,
    ) -> WizardRun: ...

    async def active(self) -> WizardRun | None: ...

    def installed(self) -> bool: ...

    def add_scheduler(self, hook: Callable[[], Awaitable[WizardRun | None]]) -> None: ...

    def add_tick_hook(self, hook: Callable[[], Awaitable[bool]]) -> None: ...

    def register_after_success(self, mode_key: str, hook: Callable[[WizardRun], Awaitable[str | None]]) -> None: ...


class RelayPackages(Protocol):
    async def managed_relays(self) -> list[Relay]: ...

    async def packages_check(self, actor_user_id: int | None, relay_id: int, *, refresh: bool) -> dict[str, Any]: ...

    async def packages_upgrade(self, actor_user_id: int | None, relay_id: int, scope: str) -> dict[str, Any]: ...

    async def packages_status(self, relay_id: int) -> dict[str, Any] | None: ...


# ── the data ─────────────────────────────────────────────────────────────────
@dataclass(frozen=True, slots=True)
class PackagesSettings:
    mode: str = DEFAULT_MODE
    window_start: int = DEFAULT_WINDOW[0]
    window_hours: int = DEFAULT_WINDOW[1]

    def in_window(self, now: datetime) -> bool:
        hour = now.astimezone(UTC).hour
        return (hour - self.window_start) % 24 < self.window_hours

    @property
    def window_text(self) -> str:
        end = (self.window_start + self.window_hours) % 24
        return f"{self.window_start:02d}:00–{end:02d}:00 UTC"


@dataclass(frozen=True, slots=True)
class HostPackages:
    """One host's last check (main: its check.json; a relay: the summary in its status)."""

    host: str
    relay_id: int | None
    checked_at: int | None
    ok: bool
    security: int = 0
    kernel: int = 0
    other: int = 0
    kernel_security: int = 0
    digest: str = ""
    sources_broken: tuple[str, ...] = ()
    broken_count: int = 0
    unattended: bool = False
    uu_last_run: str = ""
    uu_recent: tuple[str, ...] = ()
    reboot_required: bool = False
    reboot_reasons: tuple[str, ...] = ()
    reboot_blocked: bool = False
    reboot_why: str = ""
    error: str = ""
    names: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

    @property
    def total(self) -> int:
        return self.security + self.kernel + self.other

    @property
    def security_total(self) -> int:
        """What a security run installs: security packages, kernel ones included."""
        return self.security + self.kernel_security

    @property
    def key(self) -> str:
        return MAIN if self.relay_id is None else f"relay:{self.relay_id}"


@dataclass(frozen=True, slots=True)
class PackagesNotice:
    """What the bot tells the superadmins (bot/app.py renders it): ``updates`` — a new set
    (with the buttons the mode allows); ``reboot`` — a reboot is required (and why)."""

    kind: str
    host: HostPackages
    settings: PackagesSettings


@dataclass(frozen=True, slots=True)
class RelayRunReport:
    """A relay's upgrade for the bot layer: ``progress`` (the run.json so far), ``done``
    (finished, *run* is its verdict), ``refused`` (did not start: *reason*, *error*),
    ``lost`` (never confirmed / never ended: *outcome*). A ``lost`` one is *waiting* while
    its relay's state is unknown — watched on, the queue held — and *stopped* when that was
    given up: the *remaining* relays were not started."""

    kind: str
    relay_id: int
    relay: str
    scope: str
    chat_id: int | None
    message_id: int | None
    run: Mapping[str, Any] = field(default_factory=dict)
    reason: str = ""
    error: str = ""
    outcome: str = ""
    remaining: int = 0
    waiting: bool = False
    stopped: bool = False


def _mapping(value: object) -> Mapping[str, Any]:
    """*value* when it is a mapping, else an empty one (a status read from another host)."""
    return value if isinstance(value, Mapping) else {}


def _list_of(value: object) -> list[Any]:
    return value if isinstance(value, list) else []


def _int(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _texts(value: object, limit: int, chars: int = 120) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(str(v)[:chars] for v in value[:limit] if isinstance(v, str | int | float))


def _redacted(text: ServiceText) -> str:
    """The engine's text for a screen: with its code, or — when it holds a secret — cleaned and without."""
    clean = redact_value(text)
    return text[:1000] if clean == text else clean[:1000]


def main_packages(data: Mapping[str, Any]) -> HostPackages | None:
    """The main server's check.json (scripts/vpn-pkg-update check) as a :class:`HostPackages`."""
    return check_packages(data, host=MAIN, relay_id=None)


def check_packages(data: Mapping[str, Any], *, host: str, relay_id: int | None) -> HostPackages | None:
    """A whole check (scripts/vpn-pkg-update check: main's check.json, a relay's fresh
    ``pkg-check refresh=1``) as a :class:`HostPackages`."""
    if not data:
        return None
    counts = _mapping(data.get("counts"))
    uu = _mapping(data.get("unattended"))
    reboot = _mapping(data.get("reboot"))
    kernel = _mapping(data.get("kernel"))
    broken = _list_of(data.get("sources_broken"))
    sources = tuple(
        redact_value(f"{str(b.get('source'))[:120]}: {str(b.get('reason') or 'failed')[:120]}")
        for b in broken[:12] if isinstance(b, Mapping)
    )
    names: dict[str, list[str]] = {"security": [], "kernel": [], "other": []}
    for p in data.get("packages") or []:
        if not isinstance(p, Mapping):
            continue
        cls = "kernel" if p.get("kernel") else "security" if p.get("security") else "other"
        if len(names[cls]) < 40:
            names[cls].append(str(p.get("name"))[:64])
    runs = _list_of(uu.get("runs"))
    recent = tuple(
        f"{str(r.get('at'))[:19]}: {', '.join(str(n)[:40] for n in (r.get('packages') or [])[:10]) or '—'}"
        for r in runs[-3:] if isinstance(r, Mapping)
    )
    checked = data.get("checked_at")
    return HostPackages(
        host=host, relay_id=relay_id, checked_at=checked if isinstance(checked, int) else None,
        ok=data.get("ok") is True, security=_int(counts.get("security")), kernel=_int(counts.get("kernel")),
        other=_int(counts.get("other")), kernel_security=_int(counts.get("kernel_security")),
        digest=str(data.get("digest") or "")[:16], sources_broken=sources, broken_count=len(broken),
        unattended=uu.get("enabled") is True, uu_last_run=str(uu.get("last_run") or "")[:19], uu_recent=recent,
        reboot_required=reboot.get("required") is True, reboot_reasons=_texts(reboot.get("reasons"), 5, 16),
        reboot_blocked=kernel.get("reboot_blocked") is True, reboot_why=_redacted(service_text(kernel, "why")),
        error=_redacted(service_text(data, "error")),
        names={k: tuple(v) for k, v in names.items()},
    )


def relay_packages(relay: Relay) -> HostPackages | None:
    """A relay's summary (``status["packages"]``, agent 14) as a :class:`HostPackages`."""
    status = relay.agent.last_status if relay.agent is not None else None
    data = status.get("packages") if isinstance(status, Mapping) else None
    if not isinstance(data, Mapping) or not data:
        return None
    counts = _mapping(data.get("counts"))
    checked = data.get("checked_at")
    return HostPackages(
        host=relay.name, relay_id=relay.id, checked_at=checked if isinstance(checked, int) else None,
        ok=data.get("ok") is True, security=_int(counts.get("security")), kernel=_int(counts.get("kernel")),
        other=_int(counts.get("other")), kernel_security=_int(counts.get("kernel_security")),
        digest=str(data.get("digest") or "")[:16], broken_count=_int(data.get("sources_broken")),
        unattended=data.get("unattended") is True, reboot_required=data.get("reboot_required") is True,
        reboot_reasons=_texts(data.get("reboot_reasons"), 5, 16), reboot_blocked=data.get("reboot_blocked") is True,
    )


def judge_run(status: Mapping[str, Any], started_at: int, *, before: int | None = None,
              skew: int = CLOCK_SKEW_SECONDS) -> str:
    """What a ``pkg-status`` answer says of the upgrade started at *started_at*
    (services/tracked_ops.py's verdicts). *before*: the ``started_at`` of the run the relay
    told of before this start — that run is over and is never this one, however close."""
    run = _mapping(status.get("run"))
    unit = str(status.get("unit") or "")
    if not run or not fresh(run.get("started_at"), started_at, skew=skew):
        return STALE
    if before is not None and run.get("started_at") == before:
        return STALE
    state = run.get("state")
    if state in ("ok", "noop", "failed"):
        return FINISHED
    if state == "running":
        # Its unit gone without a verdict: killed (an OOM, a reboot) — over.
        return RUNNING if unit in UNIT_LIVE or not unit else FINISHED
    if state == "starting":
        return RUNNING if unit in UNIT_LIVE else STALE
    return STALE


def _judge_op(op: TrackedOp) -> Callable[[Mapping[str, Any]], str]:
    """:func:`judge_run` for a watched upgrade: a start the relay answered has the relay's own
    time (no clocks to allow for), a lost one the bot's — and the run before it is known."""
    before = op.data.get("before")
    known = before if isinstance(before, int) and not isinstance(before, bool) else None
    skew = 0 if op.data.get("answered") is True else CLOCK_SKEW_SECONDS
    return lambda status: judge_run(status, op.started_at, before=known, skew=skew)


def _settled(result: FollowResult) -> bool:
    """The relay's upgrade is known to be over, or never to have begun: its end was read, or
    the relay answers and knows no such run. Not settled: still running past the limit, or
    nothing heard from the relay."""
    return result.outcome == OUTCOME_FINISHED or (result.outcome == OUTCOME_UNCONFIRMED and result.status is not None)


def unit_gone_run(run: Mapping[str, Any]) -> dict[str, Any]:
    return {**run, "state": "failed", "reason": "unit",
            "message": "the upgrade's unit ended without a verdict — journalctl -u vpn-pkg-update on the relay",
            "msg": "upgrade_unit_ended_without_verdict_journalct", "args": {}}


class _Timer:
    """tracked_ops.Waiter on the real clock."""

    def now(self) -> float:
        return time.monotonic()

    async def wait(self, event: asyncio.Event, timeout: float) -> bool:
        try:
            await asyncio.wait_for(event.wait(), timeout)
        except TimeoutError:
            return False
        return True


# ── the service ──────────────────────────────────────────────────────────────
async def _tell(notify: Callable[[PackagesNotice], Awaitable[None]], notice: PackagesNotice) -> bool:
    """One notice; False when it was not delivered (the bot's notify raises when no admin got it):
    it is not remembered, so the next pass tells it again, and the others still go."""
    try:
        await notify(notice)
    except Exception:
        logger.warning("The packages notice %s of %s was not delivered", notice.kind, notice.host.key, exc_info=True)
        return False
    return True


class PackagesService:
    def __init__(
        self,
        *,
        store: MetaStore,
        users: Superadmins,
        audit: AuditService,
        wizard: Wizard | None,
        relays: RelayPackages | None,
        tracked: TrackedOps | None,
        check_path: Path = CHECK_FILE,
        reboot_flag: Path = REBOOT_FLAG,
        reboot_pkgs: Path = REBOOT_PKGS,
        clock: Callable[[], float] = time.time,
        timer: Waiter | None = None,
    ) -> None:
        self.store = store
        self.users = users
        self.audit = audit
        self.wizard = wizard
        self.relays = relays
        self.tracked = tracked
        self.check_path = check_path
        self.reboot_flag = reboot_flag
        self.reboot_pkgs = reboot_pkgs
        self.clock = clock
        self.timer: Waiter = timer or _Timer()
        self._last_tick = 0.0
        # Who holds the place of the one relay chain now (_one_chain); a watched one is in *tracked*.
        self._chains = 0
        # Wired by the bot layer (bot/app.py): a notice to every superadmin, a relay run's report.
        self.notify: Callable[[PackagesNotice], Awaitable[None]] | None = None
        self.report: Callable[[RelayRunReport], Awaitable[None]] | None = None
        if wizard is not None:
            wizard.add_scheduler(self.maybe_auto_main)
            wizard.add_tick_hook(self.tick)
            wizard.register_after_success(WIZARD_MODE, self._after_main_run)
        if tracked is not None:
            tracked.register(TRACK_KIND, self._resume)

    # ── the settings ─────────────────────────────────────────────────────────
    async def settings(self) -> PackagesSettings:
        raw = await self.store.get_meta(META_SETTINGS)
        try:
            data = json.loads(raw) if raw else {}
        except ValueError:
            data = {}
        if not isinstance(data, dict):
            data = {}
        mode = data.get("mode") if data.get("mode") in MODES else DEFAULT_MODE
        start = data.get("window_start")
        hours = data.get("window_hours")
        return PackagesSettings(
            mode=str(mode),
            window_start=start if isinstance(start, int) and not isinstance(start, bool) and 0 <= start <= 23 else DEFAULT_WINDOW[0],
            window_hours=hours if hours in WINDOW_HOURS else DEFAULT_WINDOW[1],
        )

    async def _save_settings(self, actor_user_id: int, settings: PackagesSettings, changed: str) -> PackagesSettings:
        await self.store.set_meta(META_SETTINGS, json.dumps(
            {"mode": settings.mode, "window_start": settings.window_start, "window_hours": settings.window_hours},
            sort_keys=True))
        await self.audit.write_best_effort(
            actor_user_id=actor_user_id, action="packages_settings_changed", entity_type=AuditEntityType.WIZARD,
            entity_id=WIZARD_MODE,
            details={"changed": changed, "mode": settings.mode, "window_start": settings.window_start,
                     "window_hours": settings.window_hours},
        )
        return settings

    async def set_mode(self, actor_user_id: int, mode: str) -> PackagesSettings:
        await self.users.require_superadmin(actor_user_id)
        if mode not in MODES:
            raise InvalidOperation("нет такого режима", key="packages_bad_mode")
        current = await self.settings()
        return await self._save_settings(
            actor_user_id, PackagesSettings(mode, current.window_start, current.window_hours), "mode")

    async def set_window(self, actor_user_id: int, start: int, hours: int) -> PackagesSettings:
        await self.users.require_superadmin(actor_user_id)
        if not (0 <= start <= 23) or hours not in WINDOW_HOURS:
            raise InvalidOperation("окно: час 0–23, длина 1, 2, 3, 4 или 6 ч", key="packages_bad_window")
        current = await self.settings()
        return await self._save_settings(actor_user_id, PackagesSettings(current.mode, start, hours), "window")

    # ── the checks ───────────────────────────────────────────────────────────
    def _read_check(self) -> dict[str, Any]:
        try:
            with self.check_path.open("rb") as fh:
                raw = fh.read(CHECK_MAX)
            data = json.loads(raw.decode("utf-8", errors="replace"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _read_reboot(self) -> tuple[bool, tuple[str, ...]]:
        if not self.reboot_flag.exists():
            return False, ()
        try:
            with self.reboot_pkgs.open("rb") as fh:
                pkgs = fh.read(64 << 10).decode("utf-8", errors="replace").split()
        except OSError:
            pkgs = []
        return True, tuple(sorted(set(pkgs))[:30])

    async def main(self) -> HostPackages | None:
        """The main server's last check, with reboot-required as it is NOW (a run, or
        unattended-upgrades, may have asked for one after the check)."""
        data = await asyncio.to_thread(self._read_check)
        host = main_packages(data)
        required, pkgs = await asyncio.to_thread(self._read_reboot)
        if host is None:
            return None
        return replace(host, reboot_required=required,
                       reboot_reasons=(reboot_reasons(pkgs) or host.reboot_reasons) if required else ())

    async def relays_overview(self) -> list[tuple[Relay, HostPackages | None]]:
        if self.relays is None:
            return []
        return [(r, relay_packages(r)) for r in await self.relays.managed_relays()]

    async def refresh_relay(self, actor_user_id: int, relay_id: int, name: str) -> HostPackages | None:
        """A fresh check on a relay (apt-get update there), as the screen shows it: the
        agent's status carries its summary only at the next poll."""
        await self.users.require_superadmin(actor_user_id)
        if self.relays is None:
            raise ServiceError("relay-агенты не подключены", key="relay_agent_unavailable")
        data = await self.relays.packages_check(actor_user_id, relay_id, refresh=True)
        return check_packages(data, host=name, relay_id=relay_id)

    # ── the main server: the wizard ──────────────────────────────────────────
    async def start_main(self, actor_user_id: int, scope: str, *, chat_id: int | None = None,
                         message_id: int | None = None) -> WizardRun:
        """The wizard's ``packages`` run (TOTP is the handler's): plan first, then «Применить»."""
        await self.users.require_superadmin(actor_user_id)
        if scope not in SCOPES:
            raise InvalidOperation("scope: security | all", key="packages_bad_scope")
        if self.wizard is None:
            raise ServiceError("мастер не подключён", key="wizard_not_installed")
        return await self.wizard.start(actor_user_id, WIZARD_MODE, {"scope": scope}, chat_id=chat_id,
                                       message_id=message_id)

    async def _after_main_run(self, run: WizardRun) -> str | None:
        """The line under a successful run: a reboot now required, and why."""
        from i18n import t

        required, pkgs = await asyncio.to_thread(self._read_reboot)
        if not required:
            return None
        reasons = reboot_reasons(pkgs)
        return t("packages_reboot_after_run", reasons=", ".join(reason_text(r) for r in reasons) or "—")

    async def maybe_auto_main(self) -> WizardRun | None:
        """The wizard's idle scheduler: the main server's security updates, in the window,
        once a day, when the mode says so and unattended-upgrades does not do it."""
        settings = await self.settings()
        if settings.mode != "auto_security" or self.wizard is None or not self.wizard.installed():
            return None
        now = datetime.fromtimestamp(self.clock(), UTC)
        if not settings.in_window(now):
            return None
        host = await self.main()
        if host is None or not host.ok or host.unattended or host.security_total <= 0:
            return None
        done = await self._auto_done()
        today = now.strftime("%Y-%m-%d")
        if done.get(MAIN) == today or await self.wizard.active() is not None:
            return None
        await self._mark_auto(MAIN, today)
        try:
            return await self.wizard.start(None, WIZARD_MODE, {"scope": "security"}, origin="scheduled", confirmed=True)
        except ServiceError as exc:
            logger.warning("Automatic security upgrade of the main server not started: %s", exc)
            return None

    # ── relays: one at a time, followed ──────────────────────────────────────
    async def start_relays(self, actor_user_id: int | None, relay_ids: Sequence[int], scope: str, *,
                           chat_id: int | None = None, message_id: int | None = None) -> None:
        """The upgrade on *relay_ids*, one after the other; each reported as it ends."""
        if actor_user_id is not None:
            await self.users.require_superadmin(actor_user_id)
        if scope not in SCOPES:
            raise InvalidOperation("scope: security | all", key="packages_bad_scope")
        if self.relays is None or self.tracked is None:
            raise ServiceError("relay-агенты не подключены", key="relay_agent_unavailable")
        ids = [int(i) for i in relay_ids][:64]
        async with self._one_chain() as admitted:
            if not admitted:
                raise InvalidOperation("обновление пакетов relay уже идёт", key="packages_relay_busy")
            if ids:
                await self._start_next(actor_user_id, ids, scope, chat_id, message_id)

    @contextlib.asynccontextmanager
    async def _one_chain(self) -> AsyncIterator[bool]:
        """One chain at a time: True — the caller may start one. The place is taken before the
        first await, so of two starts at once one is refused; a chain between two relays
        (:meth:`_follow` holds the place then) and one being watched count too."""
        self._chains += 1
        try:
            if self._chains > 1:
                yield False
                return
            watched = await self.relay_chain_running()
            yield not watched and self._chains == 1
        finally:
            self._chains -= 1

    async def relay_chain_running(self) -> bool:
        return self.tracked is not None and any(op.kind == TRACK_KIND for op in await self.tracked.all())

    async def _start_next(self, actor: int | None, ids: list[int], scope: str, chat_id: int | None,
                          message_id: int | None) -> None:
        assert self.relays is not None and self.tracked is not None
        while ids:
            relay_id, rest = ids[0], ids[1:]
            if actor is None:
                # The automatic chain (the maintenance window): each relay starts only while
                # the window is open and the mode still says so; the rest wait for the next
                # window (marked done only once started — _auto_relays).
                day = await self._auto_day()
                if day is None:
                    logger.info("The automatic packages chain stops: the window closed or the mode changed "
                                "(%d relay(s) left for the next window)", len(ids))
                    return
                await self._mark_auto(f"relay:{relay_id}", day)
            name = await self._relay_name(relay_id)
            before = await self._last_run(relay_id)
            # Watched from BEFORE the start: a bot that stops while the relay answers still
            # finds the run after its restart («starting»: it may never have begun).
            op = TrackedOp(kind=TRACK_KIND, target=str(relay_id), started_at=int(self.clock()),
                           initiator=actor or 0, chat_id=chat_id, message_id=message_id,
                           data={"scope": scope, "queue": rest, "name": name, "actor": actor, "starting": True,
                                 **({} if before is None else {"before": before})})
            await self.tracked.put(op)
            answered = True
            try:
                started = await self.relays.packages_upgrade(actor, relay_id, scope)
            except RelayDeployDetached as exc:
                # The answer was lost, not refused: the run may go on on the relay. Follow
                # pkg-status from the bot's start time; a run that never shows up within
                # FOLLOW_START_GRACE is reported «lost» (unconfirmed).
                started = {"started_at": exc.started_at}
                answered = False
            except ServiceError as exc:
                await self.tracked.drop(TRACK_KIND, op.target)
                await self._report(RelayRunReport(
                    kind="refused", relay_id=relay_id, relay=name, scope=scope, chat_id=chat_id, message_id=message_id,
                    reason=str(exc.params.get("reason") or exc.key or "failed"),
                    error=str(exc.params.get("error") or exc)[:300], remaining=len(rest)))
                ids = rest
                continue
            except Exception:
                await self.tracked.drop(TRACK_KIND, op.target)
                raise
            started_at = started.get("started_at")
            op = replace(op, started_at=started_at if isinstance(started_at, int) else op.started_at,
                         data={**{k: v for k, v in op.data.items() if k != "starting"},
                               "answered": answered and isinstance(started_at, int)})
            await self.tracked.put(op)
            self.tracked.spawn(self._follow(op), name=f"pkg-update-{relay_id}")
            return

    async def _last_run(self, relay_id: int) -> int | None:
        """The ``started_at`` of the relay's last upgrade, asked before the next one starts: if
        that start's answer is lost, the relay tells of the old run until it writes the new
        one (:func:`judge_run`). None: none yet, or the relay did not say."""
        assert self.relays is not None
        try:
            status = await self.relays.packages_status(relay_id)
        except ServiceError as exc:
            logger.info("The last packages run of relay %d is not known before the next: %s", relay_id, exc.key)
            return None
        started = _mapping((status or {}).get("run")).get("started_at")
        return started if isinstance(started, int) and not isinstance(started, bool) else None

    async def _relay_name(self, relay_id: int) -> str:
        if self.relays is None:
            return str(relay_id)
        for relay in await self.relays.managed_relays():
            if relay.id == relay_id:
                return relay.name
        return f"#{relay_id}"

    async def _resume(self, op: TrackedOp) -> None:
        """services/tracked_ops.py: the bot restarted while a relay upgraded."""
        await self._follow(op, resumed=True)

    async def _follow(self, op: TrackedOp, *, resumed: bool = False) -> None:
        assert self.relays is not None and self.tracked is not None
        relay_id = int(op.target)
        scope = str(op.data.get("scope") or "security")
        name = str(op.data.get("name") or op.target)
        queue = [int(i) for i in op.data.get("queue") or [] if isinstance(i, int)]
        actor = op.data.get("actor") if isinstance(op.data.get("actor"), int) else None
        relays = self.relays

        async def fetch() -> Mapping[str, Any] | None:
            return await relays.packages_status(relay_id)

        async def on_status(status: Mapping[str, Any]) -> None:
            run = _mapping(status.get("run"))
            await self._report(RelayRunReport(kind="progress", relay_id=relay_id, relay=name, scope=scope,
                                              chat_id=op.chat_id, message_id=op.message_id, run=dict(run),
                                              remaining=len(queue)))

        result: FollowResult | None = None
        if op.data.get("unresolved") is not True:
            result = await follow(
                fetch, _judge_op(op), timer=self.timer, interval=FOLLOW_INTERVAL,
                limit=FOLLOW_LIMIT, start_grace=FOLLOW_START_GRACE, unreachable_limit=FOLLOW_UNREACHABLE_LIMIT,
                confirmed=resumed and op.data.get("starting") is not True, on_status=on_status,
                stop=self.tracked.stop_event, first_at_once=resumed,
            )
        if result is None or not _settled(result):
            # apt may still run there (or the relay is down): told once, watched on, and the
            # next relay is not started on a guess.
            if result is not None:
                await self.tracked.annotate(TRACK_KIND, op.target, {"unresolved": True})
                await self._report(RelayRunReport(kind="lost", relay_id=relay_id, relay=name, scope=scope,
                                                  chat_id=op.chat_id, message_id=op.message_id, outcome=result.outcome,
                                                  remaining=len(queue), waiting=True))
            result = await self._until_known(op, fetch)
        # The chain keeps its place from here until the next relay is watched (_one_chain).
        self._chains += 1
        try:
            await self.tracked.drop(TRACK_KIND, op.target)
            await self._finish(op, result, scope=scope, name=name, actor=actor, queue=queue)
        finally:
            self._chains -= 1

    async def _until_known(
        self, op: TrackedOp, fetch: Callable[[], Awaitable[Mapping[str, Any] | None]]
    ) -> FollowResult | None:
        """Ask on until the relay says how the run ended, or that it does not know it, or
        its agent is removed from the bot (``unconfirmed``, reachable: nothing to wait
        for). None: a day has passed — given up."""
        assert self.relays is not None and self.tracked is not None
        stop = self.tracked.stop_event
        while True:
            if await self.timer.wait(stop, UNRESOLVED_INTERVAL):
                raise asyncio.CancelledError
            if self.clock() - op.started_at >= MAX_AGE_SECONDS:
                return None
            if all(relay.id != int(op.target) for relay in await self.relays.managed_relays()):
                return FollowResult(OUTCOME_UNCONFIRMED, None, reachable=True)
            status: Mapping[str, Any] | None = None
            with contextlib.suppress(ServiceError):
                status = await fetch()
            if stop.is_set():
                raise asyncio.CancelledError
            if not status:
                continue
            verdict = _judge_op(op)(status)
            if verdict == FINISHED:
                return FollowResult(OUTCOME_FINISHED, status, confirmed=True, reachable=True)
            if verdict == STALE:
                return FollowResult(OUTCOME_UNCONFIRMED, status, reachable=True)

    async def _finish(self, op: TrackedOp, result: FollowResult | None, *, scope: str, name: str, actor: int | None,
                      queue: list[int]) -> None:
        """Report how the watch of *op* ended (None: given up), then start the next relay."""
        relay_id = int(op.target)
        if result is None:
            await self._report(RelayRunReport(kind="lost", relay_id=relay_id, relay=name, scope=scope,
                                              chat_id=op.chat_id, message_id=op.message_id,
                                              outcome=OUTCOME_UNCONFIRMED, remaining=len(queue), stopped=True))
            return
        if result.outcome == OUTCOME_FINISHED and result.status is not None:
            raw = _mapping(result.status.get("run"))
            run = dict(raw)
            if run.get("state") == "running":
                run = unit_gone_run(run)
            await self._report(RelayRunReport(kind="done", relay_id=relay_id, relay=name, scope=scope,
                                              chat_id=op.chat_id, message_id=op.message_id, run=run,
                                              remaining=len(queue)))
            await self.audit.write_best_effort(
                actor_user_id=actor, action="relay_packages_done", entity_type=AuditEntityType.RELAY, entity_id=relay_id,
                details={"name": name, "scope": scope, "state": str(run.get("state") or ""),
                         "reason": str(run.get("reason") or ""), "installed": len(run.get("installed") or [])},
            )
        elif result.status is not None:
            await self._report(RelayRunReport(kind="lost", relay_id=relay_id, relay=name, scope=scope,
                                              chat_id=op.chat_id, message_id=op.message_id, outcome=result.outcome,
                                              remaining=len(queue)))
        if queue:
            await self._start_next(actor, queue, scope, op.chat_id, op.message_id)

    async def _report(self, report: RelayRunReport) -> None:
        if self.report is None:
            return
        try:
            await self.report(report)
        except Exception:
            logger.exception("The packages report of relay %s failed", report.relay)

    # ── the loop: notices and the window ─────────────────────────────────────
    async def tick(self) -> bool:
        """The wizard's idle hook (services/wizard.py): the notices and the relays' window,
        at most every TICK_EVERY_SECONDS. Never keeps the loop fast (False)."""
        now = self.clock()
        if now - self._last_tick < TICK_EVERY_SECONDS:
            return False
        self._last_tick = now
        try:
            settings = await self.settings()
            if settings.mode == "off":
                return False
            hosts: list[HostPackages] = []
            main = await self.main()
            if main is not None:
                hosts.append(main)
            hosts += [h for _, h in await self.relays_overview() if h is not None]
            await self._notices(settings, hosts)
            if settings.mode == "auto_security":
                await self._auto_relays(settings, hosts)
        except Exception:
            logger.exception("The packages pass failed")
        return False

    async def _notified(self) -> dict[str, str]:
        raw = await self.store.get_meta(META_NOTICE)
        try:
            data = json.loads(raw) if raw else {}
        except ValueError:
            data = {}
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}

    async def _notices(self, settings: PackagesSettings, hosts: Sequence[HostPackages]) -> None:
        notify = self.notify
        if notify is None:
            return
        notified = await self._notified()
        changed = False
        for host in hosts:
            if (host.total > 0 and host.digest and notified.get(f"{host.key}:updates") != host.digest
                    and await _tell(notify, PackagesNotice("updates", host, settings))):
                notified[f"{host.key}:updates"] = host.digest
                changed = True
            reboot_mark = ",".join(host.reboot_reasons) or "yes"
            if host.reboot_required and notified.get(f"{host.key}:reboot") != reboot_mark:
                if await _tell(notify, PackagesNotice("reboot", host, settings)):
                    notified[f"{host.key}:reboot"] = reboot_mark
                    changed = True
            elif not host.reboot_required and f"{host.key}:reboot" in notified:
                notified.pop(f"{host.key}:reboot")
                changed = True
        if changed:
            kept = dict(list(notified.items())[-NOTICE_HOSTS_MAX * 2:])
            await self.store.set_meta(META_NOTICE, json.dumps(kept, sort_keys=True))

    async def _auto_done(self) -> dict[str, str]:
        raw = await self.store.get_meta(META_AUTO)
        try:
            data = json.loads(raw) if raw else {}
        except ValueError:
            data = {}
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}

    async def _mark_auto(self, key: str, day: str) -> None:
        done = await self._auto_done()
        done[key] = day
        await self.store.set_meta(META_AUTO, json.dumps(dict(list(done.items())[-NOTICE_HOSTS_MAX:]), sort_keys=True))

    async def _auto_relays(self, settings: PackagesSettings, hosts: Sequence[HostPackages]) -> None:
        now = datetime.fromtimestamp(self.clock(), UTC)
        if not settings.in_window(now) or self.relays is None or self.tracked is None:
            return
        async with self._one_chain() as admitted:
            if not admitted:
                return
            today = now.strftime("%Y-%m-%d")
            done = await self._auto_done()
            due = [h.relay_id for h in hosts if h.relay_id is not None and h.ok and not h.unattended
                   and h.security_total > 0 and done.get(h.key) != today]
            # Each one is marked done for today as it starts (_start_next): one left over when
            # the window closes is due again in the next window.
            if due:
                await self._start_next(None, due, "security", None, None)

    async def _auto_day(self) -> str | None:
        """The day an automatic start counts for (UTC) — None: not now (the mode is no longer
        «auto security», or the window is closed)."""
        settings = await self.settings()
        now = datetime.fromtimestamp(self.clock(), UTC)
        if settings.mode != "auto_security" or not settings.in_window(now):
            return None
        return now.strftime("%Y-%m-%d")


REASON_TEXT_KEYS = {"kernel": "packages_reason_kernel", "glibc": "packages_reason_glibc",
                    "systemd": "packages_reason_systemd", "dbus": "packages_reason_dbus", "other": "packages_reason_other"}


def reboot_reasons(packages: Sequence[str]) -> tuple[str, ...]:
    """== scripts/vpn-pkg-update reboot_reasons (pinned by tests/test_pkg_update_engine.py)."""
    names = list(packages)
    out: list[str] = []
    if any(n.startswith(("linux-image", "linux-modules", "linux-headers", "linux-generic", "linux-virtual",
                         "linux-kvm", "linux-aws", "linux-azure", "linux-gcp", "linux-oracle", "linux-lowlatency"))
           for n in names):
        out.append("kernel")
    if any(n in ("libc6", "libc-bin") or n.startswith("libc6-") for n in names):
        out.append("glibc")
    if any(n in ("systemd", "systemd-sysv", "libsystemd0", "udev", "libudev1") for n in names):
        out.append("systemd")
    if any(n.startswith(("dbus", "libdbus")) for n in names):
        out.append("dbus")
    if names and not out:
        out.append("other")
    return tuple(out)


def reason_text(reason: str) -> str:
    from i18n import t

    return t(REASON_TEXT_KEYS.get(reason, "packages_reason_other"))
