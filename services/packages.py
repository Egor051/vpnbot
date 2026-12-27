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
  across a lost connection and its own restart. One relay at a time, a report each: the others
  wait in the queue, which is stored with the watched operation (a restart goes on with it),
  names each relay once and has them in the order in which a mistake costs least: a relay abroad
  nobody goes through first, the one that carries the others last, main after them all. After each
  one, while others wait, clients' traffic must still pass through it — or the queue stops. While
  the state of one is unknown (still running past the limit, or unreachable) the queue waits. A unit is over only
  when systemd SAYS so, three answers in a row over a minute (systemd itself may be what is
  upgraded); a verdict that comes after «failed» all the same corrects that report.

A check, a run's report and a relay's own status all leave the newest summary in the database:
an older one never replaces it. A run that broke off, or half-configured packages: «🩹 Доделать»
(`dpkg --configure -a`, then the upgrade again), and the scheduled reboot that the engine's
guard skipped for it is told once.

The setting (``schema_meta`` ``packages_settings``): the mode — ``manual`` (the default: the bot
installs nothing by itself; the ``off``, ``notify`` and ``confirm`` of earlier versions read as it) or
``auto_security`` (security updates are installed by the bot in the maintenance window) —, the window
(UTC hour, length), and the level of the notices: what the bot tells of by itself has nothing to do with
what it installs (services/packages_notices.py, the one way out of the section).

unattended-upgrades: where it is ENABLED (APT::Periodic::Unattended-Upgrade), it installs
the security updates itself, daily — the bot does not race it: no automatic security
upgrade there (its own runs still can be started by hand; they wait for the dpkg lock it
holds, or refuse while it runs). What it installed is shown (its log), and the reboot it
leaves required is caught like any other: one notice per set of packages that asked.

Who installs them — Ubuntu or the bot — is the admin's choice (services/package_security.py). While
it is the bot, the mode is ``auto_security`` whatever is stored, and its automatic runs install up
to the label the admin allows (🔴 only told of, by default).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from models.dto import Relay, WizardRun
from models.enums import AuditEntityType
from services.schedule import RebootSlot, nearest_free, reboot_schedule, window_conflicts
from services.service_text import ServiceText, say_code, service_text, with_source
from services.audit import AuditService
from services.package_labels import (
    HIGHEST,
    MAX_OWN,
    RISKS,
    Package,
    checked_name,
    in_scope,
    labels_word,
    packages_of,
    read_labels,
    risk_counts,
)
from services.package_security import BOT, HostSecurity, SecurityChoice, SecurityOwner, host_security
from services.packages_notices import (
    DEFAULT_LEVEL,
    LEVELS,
    PackagesEvent,
    PackagesNotices,
    RelayRunReport,
    Told,
    Trouble,
)
from services.relay_topology import safest_first
from services.errors import InvalidOperation, ServiceError
from services.relays import PACKAGE_SCOPES, SECURITY_SCOPES, RelayDeployDetached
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
    steady,
)
from utils.redact import redact_value

if TYPE_CHECKING:
    from services.wizard import StatusSnapshot

logger = logging.getLogger(__name__)

META_SETTINGS = "packages_settings"
META_AUTO = "packages_auto"
META_LABELS = "packages_risk"
MODES = ("manual", "auto_security")
DEFAULT_MODE = "manual"
SCOPES = PACKAGE_SCOPES
# Those a run can have; the buttons offer only SCOPES.
ALL_SCOPES = (*SCOPES, *SECURITY_SCOPES)
# What a scope covers besides itself: asked for twice, the wider one runs.
WIDER = {"all": frozenset(ALL_SCOPES), "nored": frozenset({"nored", "green", *SECURITY_SCOPES}),
         "green": frozenset({"security-green"}), "security": frozenset(SECURITY_SCOPES),
         "security-nored": frozenset({"security-green"})}
WINDOW_HOURS = (1, 2, 3, 4, 6)
DEFAULT_WINDOW = (3, 2)
CHECK_FILE = Path("/var/lib/vpn-pkg-update/check.json")
REBOOT_FLAG = Path("/var/run/reboot-required")
REBOOT_PKGS = Path("/var/run/reboot-required.pkgs")
CHECK_MAX = 1 << 20
RUN_FILE_NAME = "run.json"
REBOOT_SKIP_NAME = "reboot-skip.json"
SECURITY_NAME = "security.json"
MAIN = "main"
WIZARD_MODE = "packages"
TRACK_KIND = "pkg_update"
# A relay whose run was reported failed because its unit was gone: its verdict may still come.
TRACK_LATE = "pkg_update_late"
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
# After «failed: its unit is gone» the verdict is asked for this often and this long (while the
# upgrade's process is seen alive — FOLLOW_LIMIT).
LATE_INTERVAL = 60.0
LATE_LIMIT = 30 * 60.0
CLOCK_SKEW_SECONDS = 300
NOTICE_HOSTS_MAX = 64
QUEUE_MAX = 64
LOG_LINES = 12
MAX_NAMES = 400
# While others wait behind a relay: does the traffic still pass through it? Its services restart
# at the end of the run, so it is asked this often and this many times before the queue stops.
TRAFFIC_INTERVAL = 30.0
TRAFFIC_TRIES = 6
# A relay's list as it was last read, for the pages of its screen.
LIST_SECONDS = 600.0
# systemd's words (== scripts/vpn-pkg-update): anything else — an error, «unknown», nothing —
# says nothing about the upgrade.
UNIT_LIVE = ("active", "activating", "reloading", "refreshing", "deactivating")
UNIT_ENDED = ("inactive", "failed")
# A run that broke off before its end (== scripts/vpn-pkg-update BROKEN_REASONS).
BROKEN_REASONS = ("crashed", "stopped")
UPGRADE_PROGRAMS = (b"vpn-pkg-update", b"vpn-bot-wizard-packages")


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

    def register_after_finish(self, mode_key: str, hook: Callable[[WizardRun], Awaitable[str | None]]) -> None: ...

    def register_scheduled_report(self, mode_key: str, hook: Callable[[WizardRun, StatusSnapshot], Awaitable[bool]]) -> None: ...


class RelayPackages(Protocol):
    async def managed_relays(self) -> list[Relay]: ...

    async def packages_security(self, actor_user_id: int | None, relay_id: int, owner: str, choice: int) -> dict[str, Any]: ...

    async def carrying_relays(self) -> set[int]: ...

    async def packages_check(self, actor_user_id: int | None, relay_id: int, *, refresh: bool,
                             risk: str = "") -> dict[str, Any]: ...

    async def packages_plan(self, actor_user_id: int, relay_id: int, scope: str, *, risk: str = "") -> dict[str, Any]: ...

    async def packages_traffic(self, relay_id: int) -> bool | None: ...

    async def record_packages(self, relay_id: int, summary: Mapping[str, Any]) -> bool: ...

    async def packages_upgrade(self, actor_user_id: int | None, relay_id: int, scope: str, *,
                               repair: bool = False, remove: str = "", risk: str = "") -> dict[str, Any]: ...

    async def packages_status(self, relay_id: int) -> dict[str, Any] | None: ...


# ── the data ─────────────────────────────────────────────────────────────────
@dataclass(frozen=True, slots=True)
class PackagesSettings:
    mode: str = DEFAULT_MODE
    window_start: int = DEFAULT_WINDOW[0]
    window_hours: int = DEFAULT_WINDOW[1]
    security: SecurityChoice = field(default_factory=SecurityChoice)
    # What the bot tells of by itself (services/packages_notices.py LEVELS).
    notices: str = DEFAULT_LEVEL

    def in_window(self, now: datetime) -> bool:
        hour = now.astimezone(UTC).hour
        return (hour - self.window_start) % 24 < self.window_hours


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
    # A run broke off, or dpkg has half-configured packages: «🩹 Доделать» repeats *repair_scope*.
    repair: bool = False
    repair_scope: str = "security"
    # The last scheduled reboot the engine's guard skipped, and why (its keys).
    reboot_skip_at: int | None = None
    reboot_skip: tuple[str, ...] = ()
    # Every package with its label (a relay's summary has only the counts, *risks*); *labelled*:
    # the host's engine knows the labels. *selected*: how many each scope asks for.
    packages: tuple[Package, ...] = ()
    labelled: bool = False
    risks: Mapping[str, int] = field(default_factory=dict)
    selected: Mapping[str, int] = field(default_factory=dict)
    held: tuple[str, ...] = ()
    kept_back: tuple[str, ...] = ()
    os_name: str = ""
    kernel_running: str = ""
    # The security updates by label (None: an engine that does not count them so); who installs them.
    security_risks: Mapping[str, int] | None = None
    guard: HostSecurity | None = None
    # (unit, package, version) of the running services; unit "": one of the owner's own.
    services: tuple[tuple[str, str, str], ...] = ()

    @property
    def total(self) -> int:
        return self.security + self.kernel + self.other

    @property
    def security_total(self) -> int:
        """What a security run installs: security packages, kernel ones included."""
        return self.security + self.kernel_security

    def security_waits(self, scope: str) -> int:
        """How many packages an automatic run of *scope* (services/package_security.py) would install."""
        if scope == "security":
            return self.security_total
        if scope in self.selected:
            return self.selected[scope]
        allowed = RISKS[:RISKS.index(HIGHEST[scope]) + 1]
        return sum(self.security_risks.get(risk, 0) for risk in allowed) if self.security_risks is not None else 0

    @property
    def key(self) -> str:
        return MAIN if self.relay_id is None else f"relay:{self.relay_id}"


@dataclass(frozen=True, slots=True)
class UpgradePlan:
    """What an upgrade of one relay would install: the packages with their labels, what comes
    along unasked (*pulled*), what is left out (*left*) because it needs one of a higher label
    (*because*), and why it cannot start (*blocks*). *labelled* False: an agent before the
    labels — the names of the last check, nothing said of what goes together."""

    relay_id: int
    relay: str
    scope: str
    packages: tuple[Package, ...] = ()
    count: int = 0
    risks: Mapping[str, int] = field(default_factory=dict)
    pulled: tuple[str, ...] = ()
    left: tuple[str, ...] = ()
    because: tuple[str, ...] = ()
    rest: int = 0
    blocks: tuple[str, ...] = ()
    checked_at: int | None = None
    labelled: bool = True


@dataclass(frozen=True, slots=True)
class QueueEntry:
    """A relay waiting for its turn, and where its progress and report go."""

    relay_id: int
    scope: str
    actor: int | None
    chat_id: int | None = None
    message_id: int | None = None
    repair: bool = False
    remove: str = ""  # the id of the packages that repair may remove (scripts/vpn-pkg-update)

    def as_json(self) -> dict[str, Any]:
        return {"id": self.relay_id, "scope": self.scope, "actor": self.actor, "chat_id": self.chat_id,
                "message_id": self.message_id, "repair": self.repair, "remove": self.remove}


@dataclass(frozen=True, slots=True)
class RunningChain:
    """The relay whose packages are upgraded now, and who waits after it."""

    relay_id: int
    relay: str
    scope: str
    chat_id: int | None
    message_id: int | None
    queue: tuple[QueueEntry, ...] = ()

    def covers(self, relay_id: int, scope: str) -> bool:
        """*relay_id* is being upgraded, or waits with *scope* or a wider one."""
        return relay_id == self.relay_id or any(
            e.relay_id == relay_id and covers(e.scope, scope) for e in self.queue)


@dataclass(frozen=True, slots=True)
class Queued:
    """What the queue button did: *added* wait after *running* (*ahead*: how many before the first
    of them), *changed* waited already and got the new scope; *running* "" — nothing ran any more
    and they were started at once."""

    running: str
    added: tuple[str, ...]
    ahead: int = 0
    changed: tuple[str, ...] = ()


def removal_id(value: object) -> str:
    """The id of a list of packages «🩹 Доделать» may remove, or ""."""
    return value if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{16}", value) else ""


def _unfinished(repair: Mapping[str, Any]) -> bool:
    """The check found packages dpkg left half-done, or dependencies that do not fit."""
    return repair.get("audit") is True or repair.get("conflict") is True


def covers(scope: str, other: str) -> bool:
    """Whether an upgrade of *scope* installs all that *other* would."""
    return other == scope or other in WIDER.get(scope, ())


def _queue_of(op: TrackedOp) -> list[QueueEntry]:
    """The queue stored with *op*; an id alone is an entry of a bot before the queue had them."""
    raw = op.data.get("queue")
    scope = op.data.get("scope")
    actor = op.data.get("actor")
    out: list[QueueEntry] = []

    def number(value: object) -> int | None:
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    for item in (raw if isinstance(raw, list) else [])[:QUEUE_MAX]:
        if (plain := number(item)) is not None:
            out.append(QueueEntry(plain, _scope(scope), number(actor), op.chat_id, op.message_id))
        elif isinstance(item, Mapping) and (relay_id := number(item.get("id"))) is not None:
            out.append(QueueEntry(relay_id, _scope(item.get("scope")), number(item.get("actor")),
                                  number(item.get("chat_id")), number(item.get("message_id")), item.get("repair") is True,
                                  removal_id(item.get("remove"))))
    return out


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


def _scope(value: object) -> str:
    return str(value) if value in ALL_SCOPES else "security"


def _redacted(text: ServiceText) -> str:
    """The engine's text for a screen: with its code, or — when it holds a secret — cleaned and without."""
    clean = redact_value(text)
    return text[:1000] if clean == text else clean[:1000]


def main_packages(data: Mapping[str, Any], own: Mapping[str, str] | None = None) -> HostPackages | None:
    """The main server's check.json (scripts/vpn-pkg-update check) as a :class:`HostPackages`."""
    return check_packages(data, host=MAIN, relay_id=None, own=own)


def _risks(value: object) -> dict[str, int]:
    counted = _mapping(value)
    return {risk: _int(counted.get(risk)) for risk in RISKS}


def check_packages(data: Mapping[str, Any], *, host: str, relay_id: int | None,
                   own: Mapping[str, str] | None = None) -> HostPackages | None:
    """A whole check (scripts/vpn-pkg-update check: main's check.json, a relay's ``pkg-check``) as a
    :class:`HostPackages`, with the labels the admin set (*own*) as they are now."""
    if not data:
        return None
    counts = _mapping(data.get("counts"))
    uu = _mapping(data.get("unattended"))
    reboot = _mapping(data.get("reboot"))
    kernel = _mapping(data.get("kernel"))
    repair = _mapping(data.get("repair"))
    broken = _list_of(data.get("sources_broken"))
    sources = tuple(
        redact_value(f"{str(b.get('source'))[:120]}: {str(b.get('reason') or 'failed')[:120]}")
        for b in broken[:12] if isinstance(b, Mapping)
    )
    packages = packages_of(data.get("packages"), own or {})
    labelled = isinstance(data.get("risks"), Mapping)
    held = _texts(data.get("held"), MAX_NAMES, 64)
    chosen = _mapping(data.get("selected"))
    risks, selected = _risks(data.get("risks")), {scope: _int(chosen.get(scope)) for scope in ALL_SCOPES if scope in chosen}
    security_risks = _risks(data.get("security_risks")) if "security_risks" in data else None
    if labelled and len(packages) == data.get("total"):
        # The whole list is here: counted with the labels as they are now.
        risks = risk_counts(packages)
        selected = {scope: sum(in_scope(p, scope, held) for p in packages) for scope in ALL_SCOPES}
        security_risks = risk_counts([p for p in packages if in_scope(p, "security", held)])
    services = tuple(
        (str(s.get("unit") or "")[:64], str(s.get("package") or "")[:64], str(s.get("version") or "")[:64])
        for s in _list_of(data.get("services"))[:40] if isinstance(s, Mapping))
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
        repair=_unfinished(repair) or bool(repair.get("interrupted")),
        repair_scope=_scope(repair.get("scope")),
        packages=packages, labelled=labelled, risks=risks, selected=selected, held=held, security_risks=security_risks,
        kept_back=_texts(data.get("kept_back"), MAX_NAMES, 64), os_name=str(data.get("os") or "")[:64],
        kernel_running=str(kernel.get("running") or "")[:64], services=services,
    )


def upgrade_plan(data: Mapping[str, Any], *, relay_id: int, relay: str, scope: str) -> UpgradePlan:
    """A relay's ``pkg-plan`` (scripts/vpn-pkg-update plan). The labels are the ones the request
    itself carried."""
    rows = [r for r in _list_of(data.get("packages")) if isinstance(r, Mapping)]
    own = {str(r.get("name")): str(r.get("risk")) for r in rows if "rule" in r}
    checked = data.get("checked_at")
    blocks = [_redacted(service_text(i)) for i in _list_of(data.get("preflight"))
              if isinstance(i, Mapping) and i.get("level") == "red"]
    if data.get("ok") is not True:
        blocks.append(_redacted(service_text(data, "error")) or "?")
    return UpgradePlan(
        relay_id=relay_id, relay=relay, scope=scope, packages=packages_of(rows, own), count=_int(data.get("count")),
        risks=_risks(data.get("risks")), pulled=_texts(data.get("pulled"), MAX_NAMES, 64),
        left=_texts(data.get("left"), MAX_NAMES, 64), because=_texts(data.get("because"), 20, 64),
        rest=_int(data.get("rest")), blocks=tuple(blocks), checked_at=checked if isinstance(checked, int) else None)


def relay_summary(data: Mapping[str, Any]) -> dict[str, Any]:
    """A relay's whole check as the summary its agent keeps in ``status`` (scripts/vpn-relay-agent
    packages_summary): what the menu reads."""
    host = check_packages(data, host="", relay_id=0)
    if host is None:
        return {}
    return {
        "checked_at": host.checked_at, "ok": host.ok, "digest": host.digest, "sources_broken": host.broken_count,
        "counts": {"security": host.security, "kernel": host.kernel, "other": host.other,
                   "kernel_security": host.kernel_security},
        "unattended": host.unattended, "reboot_required": host.reboot_required,
        "reboot_reasons": list(host.reboot_reasons), "reboot_blocked": host.reboot_blocked,
        "repair": host.repair, "repair_scope": host.repair_scope,
        **({"risks": dict(host.risks)} if host.labelled else {}),
        **({"security_risks": dict(host.security_risks)} if host.security_risks is not None else {}),
    }


def _skipped(record: Mapping[str, Any], keys: Sequence[object]) -> dict[str, Any]:
    at = record.get("at")
    if not isinstance(at, int) or isinstance(at, bool):
        return {}
    return {"reboot_skip_at": at, "reboot_skip": tuple(str(k)[:16] for k in keys[:5])}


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
        repair=data.get("repair") is True, repair_scope=_scope(data.get("repair_scope")),
        labelled="risks" in data, risks=_risks(data.get("risks")),
        security_risks=_risks(data.get("security_risks")) if "security_risks" in data else None,
        guard=host_security(data.get("security")),
        **_skipped(skip := _mapping(data.get("reboot_skip")), _list_of(skip.get("keys"))),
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
        # Gone without a verdict (an OOM, a reboot): its process does not live and systemd SAYS
        # the unit ended — believed once it has said so for a while (_steady).
        return FINISHED if unit in UNIT_ENDED and status.get("alive") is not True else RUNNING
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


def _broke(status: Mapping[str, Any]) -> bool:
    """A finished one that wrote no verdict: only its unit's end says it is over."""
    return _mapping(status.get("run")).get("state") == "running"


def _steady(op: TrackedOp, timer: Waiter) -> Callable[[Mapping[str, Any]], str]:
    """:func:`_judge_op` that believes a unit gone after a few answers (tracked_ops.steady)."""
    return steady(_judge_op(op), _broke, now=timer.now)


def _settled(result: FollowResult) -> bool:
    """The relay's upgrade is known to be over, or never to have begun: its end was read, or
    the relay answers and knows no such run. Not settled: still running past the limit, or
    nothing heard from the relay."""
    return result.outcome == OUTCOME_FINISHED or (result.outcome == OUTCOME_UNCONFIRMED and result.status is not None)


def unit_gone_run(run: Mapping[str, Any], end: object = None) -> dict[str, Any]:
    """run.json still «running» though its unit is gone: a failure — and *end*, why the unit
    ended (scripts/vpn-pkg-update unit_end), when the relay's agent says it."""
    return {**run, "state": "failed", "reason": "unit", "failed_step": str(run.get("step") or ""),
            "end": dict(_mapping(end)), "message": "the upgrade's unit ended without a verdict",
            "msg": "upgrade_unit_ended_without_verdict", "args": {}}


def stopped_lines(run: Mapping[str, Any]) -> list[str]:
    """Where a failed run (its run.json) stopped, how far it was and why its unit ended, for the
    reader — not escaped; the last lines of its log go to «Технические подробности»."""
    from i18n import t

    lines = []
    step = run.get("failed_step") or run.get("step")
    if step and step != "done":
        lines.append(t("packages_run_stopped_at", step=say_code("packages_step", step), done=_int(run.get("done")),
                       planned=_int(run.get("planned"))))
    log = [str(line)[:300] for line in _list_of(run.get("tail"))[-LOG_LINES:]]
    end = _mapping(run.get("end"))
    if run.get("reason") == "unit":
        lines.append(t("packages_run_end", cause=say_code("packages_end", end.get("result") or "unknown")))
        if end.get("line"):
            log.append(str(end["line"])[:300])
    if log:
        lines.append(with_source(t("packages_run_log"), log))
    return lines


def _entry_of(op: TrackedOp) -> QueueEntry:
    """What was asked of the relay *op* watches."""
    actor = op.data.get("actor")
    return QueueEntry(int(op.target), _scope(op.data.get("scope")),
                      actor if isinstance(actor, int) and not isinstance(actor, bool) else None,
                      op.chat_id, op.message_id, op.data.get("repair") is True, removal_id(op.data.get("remove")))


def _changes_owner(run: WizardRun) -> bool:
    """A run of the ``packages`` mode that is no upgrade: who installs the security updates."""
    return run.params.get("owner", "none") != "none"


def _started(run: WizardRun) -> int:
    """When *run* was created, as a unix time (0: unreadable)."""
    try:
        return int(datetime.fromisoformat(run.created_at).timestamp())
    except ValueError:
        return 0


def _upgrade_alive(pid: object) -> bool:
    """main: is *pid* still the upgrade's process (== scripts/vpn-pkg-update upgrade_process_alive)?"""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as fh:
            cmdline = fh.read(4096)
    except OSError:
        return False
    return any(name in cmdline for name in UPGRADE_PROGRAMS)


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
        self._starting = 0
        # The queue changes hands and grows under it.
        self._queue_lock = asyncio.Lock()
        # Each relay's list as it was last read (relay_host), for LIST_SECONDS.
        self._lists: dict[int, tuple[float, HostPackages]] = {}
        # The labels go to the relays one pass at a time; a change meanwhile makes one more.
        self._relabel_due = self._relabelling = False
        # Who installs the security updates.
        self.security = SecurityOwner(self)
        # What the bot says by itself: every notice goes through it, and only it calls *notify*.
        self.notices = PackagesNotices(self)
        # Wired by the bot layer (bot/app.py): a notice to every superadmin (raises when none got it) …
        self.notify: Callable[[Told], Awaitable[None]] | None = None
        # … and the report of a run an admin started, into its own chat; the answer: where it was
        # shown (chat, message), for a correction.
        self.report: Callable[[RelayRunReport], Awaitable[tuple[int, int] | None]] | None = None
        # «⬆️ Обновить все серверы» goes from server to server now (services/fleet.py): no package is
        # installed meanwhile.
        self.held: Callable[[], Awaitable[bool]] | None = None
        if wizard is not None:
            wizard.add_scheduler(self.maybe_auto_main)
            wizard.add_tick_hook(self.tick)
            wizard.register_after_success(WIZARD_MODE, self._after_main_run)
            wizard.register_after_finish(WIZARD_MODE, self._after_failed_main_run)
            wizard.register_scheduled_report(WIZARD_MODE, self._tell_main)
        if tracked is not None:
            tracked.register(TRACK_KIND, self._resume)
            tracked.register(TRACK_LATE, self._watch_late)

    # ── the settings ─────────────────────────────────────────────────────────
    async def settings(self) -> PackagesSettings:
        """The setting in force: while the bot installs the security updates, its mode is
        ``auto_security``; the stored one waits until Ubuntu installs them again."""
        stored = await self._stored_settings()
        choice = await self.security.choice()
        return replace(stored, security=choice, mode="auto_security" if choice.owner == BOT else stored.mode)

    async def stored_mode(self) -> str:
        """The admin's own mode: in force again as soon as Ubuntu installs the security updates."""
        return (await self._stored_settings()).mode

    async def _stored_settings(self) -> PackagesSettings:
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
            notices=str(data["notices"]) if data.get("notices") in LEVELS else DEFAULT_LEVEL,
        )

    async def _save_settings(self, actor_user_id: int, settings: PackagesSettings, changed: str) -> PackagesSettings:
        await self.store.set_meta(META_SETTINGS, json.dumps(
            {"mode": settings.mode, "window_start": settings.window_start, "window_hours": settings.window_hours,
             "notices": settings.notices}, sort_keys=True))
        await self.audit.write_best_effort(
            actor_user_id=actor_user_id, action="packages_settings_changed", entity_type=AuditEntityType.WIZARD,
            entity_id=WIZARD_MODE,
            details={"changed": changed, "mode": settings.mode, "window_start": settings.window_start,
                     "window_hours": settings.window_hours, "notices": settings.notices},
        )
        return settings

    async def set_mode(self, actor_user_id: int, mode: str) -> PackagesSettings:
        await self.users.require_superadmin(actor_user_id)
        if mode not in MODES:
            raise InvalidOperation("нет такого режима", key="packages_bad_mode")
        current = await self.settings()
        if current.security.owner == BOT:
            # Any other mode would leave the hosts without security updates until their guard acts.
            raise InvalidOperation("security ставит бот", key="packages_security_mode_locked")
        return await self._save_settings(actor_user_id, replace(current, mode=mode), "mode")

    async def set_notices(self, actor_user_id: int, level: str) -> PackagesSettings:
        """What the bot tells of by itself, whatever the mode and whoever installs the security
        updates. What the level before kept quiet counts as shown."""
        await self.users.require_superadmin(actor_user_id)
        if level not in LEVELS:
            raise InvalidOperation("нет такого уровня уведомлений", key="packages_bad_level")
        stored = await self._stored_settings()
        if level != stored.notices:
            await self.notices.silence(stored.notices, await self.hosts())
            await self._save_settings(actor_user_id, replace(stored, notices=level), "notices")
        return await self.settings()

    async def reboots(self) -> tuple[RebootSlot, ...]:
        """The scheduled reboots of main and of the managed relays (services/schedule.py)."""
        relays = await self.relays.managed_relays() if self.relays is not None else []
        carrying = await self.relays.carrying_relays() if self.relays is not None else set()
        return reboot_schedule(relays, datetime.fromtimestamp(self.clock(), UTC), carrying)

    async def set_window(self, actor_user_id: int, start: int, hours: int) -> PackagesSettings:
        """The window from *start* (the hour, UTC). One that meets a scheduled reboot of any
        server is refused; services/schedule.py nearest_free is what the screen offers."""
        await self.users.require_superadmin(actor_user_id)
        if not (0 <= start <= 23) or hours not in WINDOW_HOURS:
            raise InvalidOperation("окно: час 0–23, длина 1, 2, 3, 4 или 6 ч", key="packages_bad_window")
        busy = window_conflicts(start, hours, await self.reboots())
        if busy:
            raise InvalidOperation("окно пересекается с плановой перезагрузкой", key="packages_window_busy",
                                   params={"names": ", ".join(slot.name for slot in busy)})
        await self._save_settings(actor_user_id, replace(await self._stored_settings(), window_start=start, window_hours=hours), "window")
        return await self.settings()

    async def fix_window(self, actor_user_id: int) -> PackagesSettings:
        """The stored window, moved to the nearest hour that meets no reboot (as it is, when it
        meets none any more)."""
        await self.users.require_superadmin(actor_user_id)
        current = await self.settings()
        slots = await self.reboots()
        if not window_conflicts(current.window_start, current.window_hours, slots):
            return current
        start = nearest_free(current.window_start, current.window_hours, slots)
        if start is None:
            raise InvalidOperation("свободного окна такой длины нет", key="packages_window_none")
        return await self.set_window(actor_user_id, start, current.window_hours)

    # ── the admin's labels ───────────────────────────────────────────────────
    async def labels(self) -> dict[str, str]:
        """package → the label the admin set for it (docs/packages.md)."""
        return read_labels(await self.store.get_meta(META_LABELS))

    async def set_label(self, actor_user_id: int, name: str, risk: str | None) -> dict[str, str]:
        """The admin's own label of a package (None: by the rules again), for every host: main's at
        its next request, the relays' at once, in the background."""
        await self.users.require_superadmin(actor_user_id)
        name = checked_name(name)
        if risk is not None and risk not in RISKS:
            raise InvalidOperation("нет такой метки", key="packages_label_bad")
        labels = await self.labels()
        before = labels.pop(name, None)
        if risk is not None:
            if len(labels) >= MAX_OWN:
                raise InvalidOperation("слишком много своих меток", key="packages_label_many", params={"n": MAX_OWN})
            labels[name] = risk
        if before == risk:
            return labels
        await self.store.set_meta(META_LABELS, json.dumps(labels, sort_keys=True))
        self._lists.clear()
        await self.audit.write_best_effort(
            actor_user_id=actor_user_id, action="packages_label_changed", entity_type=AuditEntityType.WIZARD,
            entity_id=WIZARD_MODE, details={"package": name, "before": before or "rules", "after": risk or "rules"})
        if self.tracked is not None and self.relays is not None:
            self._relabel_due = True
            if not self._relabelling:
                self._relabelling = True
                self.tracked.spawn(self._relabel(), name="pkg-labels")
        return labels

    async def _relabel(self) -> None:
        """Every relay's kept check with the labels as they are now (no apt there): the counts of
        the menu. One that does not answer gets them with the next request to it."""
        assert self.relays is not None
        try:
            while self._relabel_due:
                self._relabel_due = False
                word = labels_word(await self.labels())
                for relay in await self.relays.managed_relays():
                    try:
                        data = await self.relays.packages_check(None, relay.id, refresh=False, risk=word)
                    except ServiceError as exc:
                        logger.info("The packages' labels of relay %d wait for the next request: %s", relay.id, exc.key)
                        continue
                    if data:
                        await self.relays.record_packages(relay.id, relay_summary(data))
        finally:
            self._relabelling = False

    async def find_package(self, name: str) -> Package | None:
        """*name* as main's last check has it, else as a relay's list read lately does."""
        main = await self.main()
        for host in [*([main] if main is not None else []), *(listed for _, listed in self._lists.values())]:
            for package in host.packages:
                if package.name == name:
                    return package
        return None

    # ── the checks ───────────────────────────────────────────────────────────
    def _read_state(self, path: Path) -> dict[str, Any]:
        try:
            with path.open("rb") as fh:
                raw = fh.read(CHECK_MAX)
            data = json.loads(raw.decode("utf-8", errors="replace"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _read_main(self) -> tuple[dict[str, Any], dict[str, Any], str]:
        """main's check.json, its reboot-skip.json, and the scope of its last run when that one
        broke off ("" — it did not): run.json as it is now, a killed run made no new check."""
        run = self._read_state(self.check_path.with_name(RUN_FILE_NAME))
        state = run.get("state")
        broke = ((state == "running" and not _upgrade_alive(run.get("pid")))
                 or (state == "failed" and run.get("reason") in BROKEN_REASONS))
        return (self._read_state(self.check_path), self._read_state(self.check_path.with_name(REBOOT_SKIP_NAME)),
                _scope(run.get("scope")) if broke else "")

    async def main_security(self) -> HostSecurity | None:
        """What the main server says of who installs its security updates."""
        return host_security(await asyncio.to_thread(self._read_state, self.check_path.with_name(SECURITY_NAME)))

    async def mode_idle(self) -> bool:
        """The mode is «auto security» and installs nothing: Ubuntu does it on every host."""
        if (await self.settings()).mode != "auto_security":
            return False
        hosts = await self.hosts()
        return bool(hosts) and all(host.unattended for host in hosts)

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
        data, skip, broke = await asyncio.to_thread(self._read_main)
        host = main_packages(data, await self.labels())
        required, pkgs = await asyncio.to_thread(self._read_reboot)
        if host is None:
            return None
        unfinished = _unfinished(_mapping(data.get("repair")))
        guard = await self.main_security()
        # Of the check, or of a change made after it.
        unattended = guard.enabled if guard is not None and guard.at >= (host.checked_at or 0) else host.unattended
        return replace(host, reboot_required=required, guard=guard, unattended=unattended,
                       reboot_reasons=(reboot_reasons(pkgs) or host.reboot_reasons) if required else (),
                       repair=unfinished or bool(broke), repair_scope=broke or "security",
                       **_skipped(skip, [_mapping(r).get("key") for r in _list_of(skip.get("reasons"))]))

    async def relays_overview(self) -> list[tuple[Relay, HostPackages | None]]:
        if self.relays is None:
            return []
        return [(r, relay_packages(r)) for r in await self.relays.managed_relays()]

    async def hosts(self) -> list[HostPackages]:
        """main and the relays, those with a check."""
        main = await self.main()
        return [*([main] if main is not None else []), *(host for _, host in await self.relays_overview() if host is not None)]

    async def troubles(self) -> dict[str, Trouble]:
        """The hosts whose last run did not end well, for the screen (:attr:`HostPackages.key`)."""
        return await self.notices.troubles(await self.hosts())

    async def relay_host(self, actor_user_id: int, relay: Relay, *, kept: bool = False) -> HostPackages | None:
        """A relay's packages one by one: its daily check, read there (no apt). *kept*: the list read
        a moment ago will do (another page). A relay that does not answer: its summary, the
        counts alone."""
        await self.users.require_superadmin(actor_user_id)
        summary = relay_packages(relay)
        if self.relays is None or summary is None:
            return summary
        at, listed = self._lists.get(relay.id, (0.0, None))
        if kept and listed is not None and self.clock() - at < LIST_SECONDS:
            return listed
        own = await self.labels()
        try:
            data = await self.relays.packages_check(actor_user_id, relay.id, refresh=False, risk=labels_word(own))
        except ServiceError as exc:
            logger.info("The packages of relay %d are not listed: %s", relay.id, exc.key)
            return summary
        host = await self._keep_list(relay.id, relay.name, data, own)
        # Only the summary knows of a run that broke off after the check, and of a skipped reboot.
        return summary if host is None else replace(
            host, repair=summary.repair, repair_scope=summary.repair_scope, reboot_skip_at=summary.reboot_skip_at,
            reboot_skip=summary.reboot_skip, guard=summary.guard, unattended=summary.unattended)

    async def _keep_list(self, relay_id: int, name: str, data: Mapping[str, Any], own: Mapping[str, str]) -> HostPackages | None:
        """A relay's whole check: its summary into the database, its list for the pages."""
        assert self.relays is not None
        host = check_packages(data, host=name, relay_id=relay_id, own=own)
        if host is not None:
            await self.relays.record_packages(relay_id, relay_summary(data))
            if len(self._lists) >= NOTICE_HOSTS_MAX:
                self._lists.clear()
            self._lists[relay_id] = (self.clock(), host)
        return host

    async def refresh_relay(self, actor_user_id: int, relay_id: int, name: str) -> HostPackages | None:
        """A fresh check on a relay (apt-get update there), as the screen shows it; its summary
        goes to the database at once — the agent's status carries it only at the next poll."""
        await self.users.require_superadmin(actor_user_id)
        if self.relays is None:
            raise ServiceError("relay-агенты не подключены", key="relay_agent_unavailable")
        own = await self.labels()
        data = await self.relays.packages_check(actor_user_id, relay_id, refresh=True, risk=labels_word(own))
        host = await self._keep_list(relay_id, name, data, own)
        kept = next((h for r, h in await self.relays_overview() if r.id == relay_id and h is not None), None)
        return replace(host, guard=kept.guard) if host is not None and kept is not None else host

    # ── what an upgrade would do ─────────────────────────────────────────────
    async def plan_relay(self, actor_user_id: int, relay_id: int, scope: str) -> UpgradePlan:
        """What *scope* installs on the relay, before anybody confirms it. An agent before the labels
        cannot say what goes together: the names of its last check, and no scope by label."""
        await self.users.require_superadmin(actor_user_id)
        if scope not in SCOPES:
            raise InvalidOperation(f"scope: {' | '.join(SCOPES)}", key="packages_bad_scope")
        if self.relays is None:
            raise ServiceError("relay-агенты не подключены", key="relay_agent_unavailable")
        name = await self._relay_name(relay_id)
        own = await self.labels()
        try:
            data = await self.relays.packages_plan(actor_user_id, relay_id, scope, risk=labels_word(own))
        except ServiceError as exc:
            if exc.key != "relay_agent_outdated" or scope not in ("security", "all"):
                raise
        else:
            return upgrade_plan(data, relay_id=relay_id, relay=name, scope=scope)
        host = check_packages(await self.relays.packages_check(actor_user_id, relay_id, refresh=False), host=name, relay_id=relay_id)
        if host is None:
            return UpgradePlan(relay_id, name, scope, labelled=False)
        count = host.security_total if scope == "security" else host.total
        return UpgradePlan(relay_id, name, scope, packages=tuple(p for p in host.packages if in_scope(p, scope)), count=count,
                           rest=host.total - count, checked_at=host.checked_at, labelled=False)

    async def plan_relays(self, actor_user_id: int) -> list[tuple[Relay, HostPackages | None, bool]]:
        """Every relay with its last check, in the order the upgrade goes (:meth:`_in_order`); True:
        the others' traffic goes through it now."""
        await self.users.require_superadmin(actor_user_id)
        if self.relays is None:
            return []
        carrying = await self.relays.carrying_relays()
        found = {relay.id: (relay, host, relay.id in carrying) for relay, host in await self.relays_overview()}
        return [found[i] for i in await self._in_order(sorted(found))]

    async def relays_before_main(self, scope: str) -> list[str]:
        """The relays that still wait for 🔴 packages while *scope* would bring some to main, the last
        in the order: the screen says so first."""
        main = await self.main()
        if main is None or not main.labelled or not any(p.risk == "red" and in_scope(p, scope, main.held) for p in main.packages):
            return []
        return [relay.name for relay, host in await self.relays_overview() if host is not None and host.risks.get("red")]

    async def _refresh_after_run(self, relay_id: int, started_at: int) -> None:
        """The summary after a relay's run: the check the run itself made at its end; a run that
        could not (it broke off, an engine before that) — a new one."""
        assert self.relays is not None
        try:
            data = await self.relays.packages_check(None, relay_id, refresh=False)
            if _int(data.get("checked_at")) < started_at:
                data = await self.relays.packages_check(None, relay_id, refresh=True)
            self._lists.pop(relay_id, None)
            if data:
                await self.relays.record_packages(relay_id, relay_summary(data))
        except ServiceError as exc:
            logger.info("The packages summary of relay %d after its run was not read: %s", relay_id, exc.key)

    # ── the main server: the wizard ──────────────────────────────────────────
    async def check_main(self, actor_user_id: int, *, chat_id: int | None = None,
                         message_id: int | None = None) -> WizardRun:
        """A fresh check of the main server (apt-get update): the wizard's ``packages`` plan
        with nothing to confirm — it leaves the new check.json and installs nothing."""
        await self.users.require_superadmin(actor_user_id)
        if self.wizard is None:
            raise ServiceError("мастер не подключён", key="wizard_not_installed")
        return await self.wizard.start(actor_user_id, WIZARD_MODE, {"scope": "all", "check": "1", "risk": await self._word()},
                                       chat_id=chat_id, message_id=message_id)

    async def _held(self) -> bool:
        return self.held is not None and await self.held()

    async def _refuse_held(self) -> None:
        if await self._held():
            raise InvalidOperation("серверы обновляются", key="packages_err_fleet")

    @contextlib.asynccontextmanager
    async def _free(self) -> AsyncIterator[bool]:
        """Around the start of an upgrade, up to what is stored of it. The place is taken (:meth:`busy`)
        before the question whether all servers are updated, and services/fleet.py does the same:
        of two starts at once one sees the other."""
        self._starting += 1
        try:
            yield not await self._held()
        finally:
            self._starting -= 1

    async def busy(self) -> bool:
        """An upgrade of a relay's packages runs, or one of any server is about to begin (main's own is
        the wizard's run after that)."""
        return self._starting > 0 or await self.relay_chain_running()

    async def _word(self) -> str:
        return labels_word(await self.labels())

    async def start_main(self, actor_user_id: int, scope: str, *, chat_id: int | None = None,
                         message_id: int | None = None, repair: bool = False, remove: str = "") -> WizardRun:
        """The wizard's ``packages`` run (TOTP is the handler's): plan first, then «Применить».
        *repair*: the packages are put in order before the upgrade; *remove*: with the removal of
        the packages of this list."""
        await self.users.require_superadmin(actor_user_id)
        if scope not in ALL_SCOPES:
            raise InvalidOperation(f"scope: {' | '.join(SCOPES)}", key="packages_bad_scope")
        if self.wizard is None:
            raise ServiceError("мастер не подключён", key="wizard_not_installed")
        async with self._free() as free:
            if not free:
                raise InvalidOperation("серверы обновляются", key="packages_err_fleet")
            return await self.wizard.start(
                actor_user_id, WIZARD_MODE, {"scope": scope, "risk": await self._word(), **({"repair": "1"} if repair else {}),
                                            **({"remove": remove} if repair and remove else {})},
                chat_id=chat_id, message_id=message_id)

    async def _after_main_run(self, run: WizardRun) -> str | None:
        """The line under a successful run: a reboot now required, and why; under a change of who
        installs the security updates — the relays."""
        from i18n import t

        if _changes_owner(run):
            return await self.security.report() or None
        if run.origin == "scheduled" and run.phase == "plan":
            # Nothing to install in what waits (it needs a package the scope leaves out).
            main = await self.main()
            if main is not None:
                await self._mark_auto(f"{MAIN}:noop", f"{run.params.get('scope')}:{main.digest}")
            return None
        required, pkgs = await asyncio.to_thread(self._read_reboot)
        if not required:
            return None
        reasons = reboot_reasons(pkgs)
        return t("packages_reboot_after_run", reasons=", ".join(reason_text(r) for r in reasons) or "—")

    async def _after_failed_main_run(self, run: WizardRun) -> str | None:
        """After every run on the main server that was to install: how it ended, for the screen. Under a
        failed one: where it stopped and the end of its log."""
        if _changes_owner(run) or run.state == "cancelled" or (run.phase != "execute" and run.origin != "scheduled"):
            return None
        await self.notices.ended(None, int(self.clock()), "" if run.state == "succeeded" else "failed")
        if run.phase != "execute":
            return None
        await self.notices.began(None, _started(run))
        if run.state != "failed":
            return None
        return "\n".join(stopped_lines(await self._main_run_state(run))) or None

    async def _main_run_state(self, run: WizardRun) -> dict[str, Any]:
        """run.json of *run*; empty: another run's file, this one did not get as far as its own."""
        state = await asyncio.to_thread(self._read_state, self.check_path.with_name(RUN_FILE_NAME))
        return state if state and _int(state.get("started_at")) >= _started(run) else {}

    async def _tell_main(self, run: WizardRun, snap: StatusSnapshot) -> bool:
        """The end of a run on main the bot started itself; False: the wizard brings it again."""
        owner, installed = "", []
        if run.state == "cancelled":
            return True  # by a superadmin
        if run.state != "succeeded":
            kind = "failed"
        elif run.phase != "execute":
            if not snap.deviations:
                return True  # nothing to install: it is on the screen
            kind = "warnings"
        elif _changes_owner(run):
            kind, owner = "security_moved", str(run.params.get("owner"))
        else:
            kind = "installed"
            installed = _list_of((await self._main_run_state(run)).get("installed"))
        return await self.notices.tell(PackagesEvent(
            kind, int(self.clock()), MAIN, count=len(snap.deviations if kind == "warnings" else installed), owner=owner,
            main=(run, snap)))

    async def maybe_auto_main(self) -> WizardRun | None:
        """The wizard's idle scheduler: the main server's security updates, in the window,
        once a day, when the mode says so and unattended-upgrades does not do it."""
        if await self._held():
            return None
        chosen = await self.security.bring_main()
        if chosen is not None:
            return chosen
        settings = await self.settings()
        scope = settings.security.scope
        if settings.mode != "auto_security" or self.wizard is None or not self.wizard.installed():
            return None
        now = datetime.fromtimestamp(self.clock(), UTC)
        if not settings.in_window(now):
            return None
        host = await self.main()
        if host is None or not host.ok or host.unattended or host.security_waits(scope) <= 0:
            return None
        done = await self._auto_done()
        today = now.strftime("%Y-%m-%d")
        if (done.get(MAIN) == today or done.get(f"{MAIN}:noop") == f"{scope}:{host.digest}"
                or await self.wizard.active() is not None):
            return None
        async with self._free() as free:
            if not free:
                return None
            await self._mark_auto(MAIN, today)
            try:
                return await self.wizard.start(None, WIZARD_MODE, {"scope": scope, "risk": await self._word()},
                                               origin="scheduled", confirmed=True)
            except ServiceError as exc:
                logger.warning("Automatic security upgrade of the main server not started: %s", exc)
                return None

    # ── relays: one at a time, followed ──────────────────────────────────────
    async def start_relays(self, actor_user_id: int | None, relay_ids: Sequence[int], scope: str, *,
                           chat_id: int | None = None, message_id: int | None = None, repair: bool = False,
                           remove: str = "") -> None:
        """The upgrade on *relay_ids*, one after the other, in the order of :meth:`_in_order`; each
        reported as it ends. While another relay is upgraded: refused (``packages_relay_busy``, with its name)
        — :meth:`enqueue` puts them after it."""
        entries = await self._entries(actor_user_id, relay_ids, scope, chat_id, message_id, repair, remove)
        async with self._one_chain() as admitted:
            if not admitted:
                running = await self.running_chain()
                raise InvalidOperation("обновление пакетов relay уже идёт", key="packages_relay_busy",
                                       params={"name": running.relay if running is not None else "relay"})
            if entries:
                async with self._free() as free:
                    if not free:
                        raise InvalidOperation("серверы обновляются", key="packages_err_fleet")
                    await self._next(None, entries)

    async def _entries(self, actor: int | None, relay_ids: Sequence[int], scope: str, chat_id: int | None,
                       message_id: int | None, repair: bool, remove: str = "") -> list[QueueEntry]:
        """The checked request: a superadmin's, a known scope, each relay once, in the order they go."""
        if actor is not None:
            await self.users.require_superadmin(actor)
        if scope not in ALL_SCOPES:
            raise InvalidOperation(f"scope: {' | '.join(SCOPES)}", key="packages_bad_scope")
        if self.relays is None or self.tracked is None:
            raise ServiceError("relay-агенты не подключены", key="relay_agent_unavailable")
        await self._refuse_held()
        ids = list(dict.fromkeys(int(i) for i in relay_ids))[:QUEUE_MAX]
        return await self._ordered([QueueEntry(i, scope, actor, chat_id, message_id, repair, removal_id(remove)) for i in ids])

    async def _in_order(self, relay_ids: Sequence[int]) -> list[int]:
        assert self.relays is not None
        return await safest_first(self.relays, relay_ids)

    async def _ordered(self, entries: Sequence[QueueEntry]) -> list[QueueEntry]:
        by_id = {e.relay_id: e for e in entries}
        return [by_id[i] for i in await self._in_order(list(by_id))]

    async def enqueue(self, actor_user_id: int, relay_ids: Sequence[int], scope: str, *, chat_id: int | None = None,
                      message_id: int | None = None, repair: bool = False) -> Queued:
        """The queue button: *relay_ids* after the relay that is upgraded now. One that waits
        already keeps its one place (with the wider scope of the two, else the one asked for now);
        the one being upgraded is not added. Nothing runs any more: they start at once."""
        entries = await self._entries(actor_user_id, relay_ids, scope, chat_id, message_id, repair)
        assert self.relays is not None and self.tracked is not None
        names = {relay.id: relay.name for relay in await self.relays.managed_relays()}
        entries = [e for e in entries if e.relay_id in names]
        if not entries:
            raise ServiceError("relay не найден", key="err_relay_not_found")
        async with self._queue_lock:
            op = await self._running_op()
            if op is not None:
                queue = {e.relay_id: e for e in _queue_of(op)}
                added = [e for e in entries if e.relay_id != int(op.target) and e.relay_id not in queue]
                changed = []
                for e in entries:
                    waiting = queue.get(e.relay_id)
                    if waiting is not None:
                        wanted = waiting.scope if covers(waiting.scope, e.scope) else e.scope
                        if wanted != waiting.scope:
                            changed.append(names[e.relay_id])
                        queue[e.relay_id] = replace(waiting, scope=wanted, repair=waiting.repair or e.repair)
                merged = await self._ordered([*queue.values(), *added])
                await self.tracked.annotate(TRACK_KIND, op.target, {"queue": [e.as_json() for e in merged[:QUEUE_MAX]]})
                first = next((i for i, e in enumerate(merged) if added and e.relay_id == added[0].relay_id), 0)
                result = Queued(str(op.data.get("name") or op.target), tuple(names[e.relay_id] for e in added), first,
                                tuple(changed))
        if op is None:
            await self.start_relays(actor_user_id, [e.relay_id for e in entries], scope, chat_id=chat_id,
                                    message_id=message_id, repair=repair)
            return Queued("", tuple(names[e.relay_id] for e in entries))
        if result.added or result.changed:
            await self.audit.write_best_effort(
                actor_user_id=actor_user_id, action="relay_packages_queued", entity_type=AuditEntityType.RELAY,
                entity_id=entries[0].relay_id,
                details={"names": [*result.added, *result.changed][:10], "scope": scope, "after": result.running},
            )
        return result

    async def _running_op(self) -> TrackedOp | None:
        if self.tracked is None:
            return None
        return next((op for op in await self.tracked.all() if op.kind == TRACK_KIND), None)

    async def running_chain(self) -> RunningChain | None:
        """What the chain does now, for the screen; None: nothing runs."""
        op = await self._running_op()
        if op is None:
            return None
        return RunningChain(relay_id=int(op.target), relay=str(op.data.get("name") or op.target),
                            scope=str(op.data.get("scope") or "security"), chat_id=op.chat_id, message_id=op.message_id,
                            queue=tuple(_queue_of(op)))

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
        return await self._running_op() is not None

    async def _next(self, done: TrackedOp | None, entries: Sequence[QueueEntry] = ()) -> None:
        """The next relay of the queue takes the place of *done* (None: *entries* are a new
        chain), until one runs or none is left. Its operation is stored — ``pending``: not
        asked to start yet — in the same write that ends *done*'s: a bot that stops here goes
        on with exactly this relay, and with the queue as it is by then."""
        assert self.tracked is not None
        while True:
            async with self._queue_lock:
                if done is not None:
                    entries = _queue_of(await self.tracked.get(TRACK_KIND, done.target) or done)
                op = None
                if entries:
                    first = entries[0]
                    op = TrackedOp(
                        kind=TRACK_KIND, target=str(first.relay_id), started_at=int(self.clock()), initiator=first.actor or 0,
                        chat_id=first.chat_id, message_id=first.message_id,
                        data={"scope": first.scope, "name": await self._relay_name(first.relay_id), "actor": first.actor,
                              "repair": first.repair, "remove": first.remove, "pending": True, "queue": [e.as_json() for e in entries[1:]]})
                if done is not None:
                    await self.tracked.swap(done, op)
                elif op is not None:
                    await self.tracked.put(op)
            if op is None or await self._start(op):
                return
            done = op

    async def _change(self, op: TrackedOp, *, started_at: int | None = None, drop: tuple[str, ...] = (),
                      **data: Any) -> TrackedOp:
        """*op* as it is stored now (its queue may have grown) with these changes, stored."""
        assert self.tracked is not None
        async with self._queue_lock:
            current = await self.tracked.get(TRACK_KIND, op.target) or op
            kept = {k: v for k, v in current.data.items() if k not in drop}
            changed = replace(current, started_at=current.started_at if started_at is None else started_at,
                              data={**kept, **data})
            await self.tracked.put(changed)
        return changed

    async def _start(self, op: TrackedOp) -> bool:
        """Ask a ``pending`` relay to start and watch it; False: it did not (reported)."""
        assert self.relays is not None and self.tracked is not None
        relay_id = int(op.target)
        entry = _entry_of(op)
        # Seen from the first moment: what comes before the relay's answer takes its time too.
        await self._report_of(op, "progress", run={"step": "starting", "repair": entry.repair})
        if entry.actor is None:
            # The automatic chain (the maintenance window): each relay starts only while the
            # window is open and the mode still says so; the rest wait for the next window
            # (marked done only once started — _auto_relays).
            day = await self._auto_day()
            if day is None:
                logger.info("The automatic packages upgrade of %s waits for the next window", op.data.get("name"))
                return False
            await self._mark_auto(f"relay:{relay_id}", day)
        before = await self._last_run(relay_id)
        # Compared with after the run, while others wait for their turn (_still_passes).
        passed = await self._traffic(relay_id)
        # Watched from BEFORE the start: a bot that stops while the relay answers still
        # finds the run after its restart («starting»: it may never have begun).
        op = await self._change(op, drop=("pending",), started_at=int(self.clock()), starting=True, passed=passed is True,
                                **({} if before is None else {"before": before}))
        answered = True
        try:
            started = await self.relays.packages_upgrade(entry.actor, relay_id, entry.scope, risk=await self._word(),
                                                         repair=entry.repair, remove=entry.remove if entry.repair else "")
        except RelayDeployDetached as exc:
            # The answer was lost, not refused: the run may go on on the relay. Follow
            # pkg-status from the bot's start time; a run that never shows up within
            # FOLLOW_START_GRACE is reported «lost» (unconfirmed).
            started = {"started_at": exc.started_at}
            answered = False
        except ServiceError as exc:
            await self._report_of(op, "refused", reason=str(exc.params.get("reason") or exc.key or "failed"),
                                  error=str(exc.params.get("error") or exc)[:300])
            return False
        except Exception:
            await self._report_of(op, "progress", stopped=True)
            await self.tracked.drop(TRACK_KIND, op.target)
            raise
        started_at = started.get("started_at")
        known = started_at if isinstance(started_at, int) else None
        op = await self._change(op, started_at=known, drop=("starting",), answered=answered and known is not None)
        await self.notices.began(relay_id, op.started_at)
        self.tracked.spawn(self._follow(op), name=f"pkg-update-{relay_id}")
        return True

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

    async def _traffic(self, relay_id: int) -> bool | None:
        """Does clients' traffic pass through the relay now; None: it cannot be told."""
        assert self.relays is not None
        try:
            return await self.relays.packages_traffic(relay_id)
        except Exception:
            logger.warning("The traffic through relay %d was not checked", relay_id, exc_info=True)
            return None

    async def _still_passes(self, op: TrackedOp) -> bool:
        """After the run of *op*, while others wait: is the traffic through it as before? Its services
        may still restart, so a failure is believed after TRAFFIC_TRIES. No others, no traffic
        before the run either, or nothing to tell it by: nothing to stop for."""
        assert self.tracked is not None
        if op.data.get("passed") is not True or not _queue_of(await self.tracked.get(TRACK_KIND, op.target) or op):
            return True
        for left in reversed(range(TRAFFIC_TRIES)):
            if await self._traffic(int(op.target)) is not False:
                return True
            if left and await self.timer.wait(self.tracked.stop_event, TRAFFIC_INTERVAL):
                raise asyncio.CancelledError
        return False

    async def _go_on(self, op: TrackedOp) -> None:
        """*op* is over and reported: the next relay — or, when the traffic through this one no longer
        passes, none: what broke it here would break the others too."""
        assert self.tracked is not None
        if await self._still_passes(op):
            await self._next(op)
            return
        await self._report_of(op, "traffic", stopped=True)
        await self.audit.write_best_effort(
            actor_user_id=_entry_of(op).actor, action="relay_packages_stopped", entity_type=AuditEntityType.RELAY,
            entity_id=int(op.target), details={"name": str(op.data.get("name") or op.target), "reason": "traffic"})
        await self.tracked.drop(TRACK_KIND, op.target)

    async def _relay_name(self, relay_id: int) -> str:
        if self.relays is None:
            return str(relay_id)
        for relay in await self.relays.managed_relays():
            if relay.id == relay_id:
                return relay.name
        return f"#{relay_id}"

    async def _resume(self, op: TrackedOp) -> None:
        """services/tracked_ops.py: the bot restarted while a relay upgraded — or between two
        (``pending``: this one was not asked to start yet; ``reported``: this one is done)."""
        if op.data.get("pending") is not True and op.data.get("reported") is not True:
            await self._follow(op, resumed=True)
            return
        self._chains += 1  # the chain's place (_one_chain) until the next relay is watched
        try:
            if op.data.get("reported") is True:
                await self._go_on(op)
            elif not await self._start(op):
                await self._next(op)
        finally:
            self._chains -= 1

    async def _follow(self, op: TrackedOp, *, resumed: bool = False) -> None:
        assert self.relays is not None and self.tracked is not None
        relay_id = int(op.target)
        relays = self.relays

        async def fetch() -> Mapping[str, Any] | None:
            return await relays.packages_status(relay_id)

        async def on_status(status: Mapping[str, Any]) -> None:
            await self._report_of(op, "progress", run=dict(_mapping(status.get("run"))))

        result: FollowResult | None = None
        if op.data.get("unresolved") is not True:
            if resumed:
                await self._report_of(op, "progress")  # its message moves again before the relay answers
            result = await follow(
                fetch, _steady(op, self.timer), timer=self.timer, interval=FOLLOW_INTERVAL,
                limit=FOLLOW_LIMIT, start_grace=FOLLOW_START_GRACE, unreachable_limit=FOLLOW_UNREACHABLE_LIMIT,
                confirmed=resumed and op.data.get("starting") is not True, on_status=on_status,
                stop=self.tracked.stop_event, first_at_once=resumed,
            )
        if result is None or not _settled(result):
            # apt may still run there (or the relay is down): told once, watched on, and the
            # next relay is not started on a guess.
            if result is not None:
                await self.tracked.annotate(TRACK_KIND, op.target, {"unresolved": True})
                await self._report_of(op, "lost", outcome=result.outcome, waiting=True)
            result = await self._until_known(op, fetch)
        # The chain keeps its place from here until the next relay is watched (_one_chain).
        self._chains += 1
        try:
            await self._finish(op, result)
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
        judge = _steady(op, self.timer)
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
            verdict = judge(status)
            if verdict == FINISHED:
                return FollowResult(OUTCOME_FINISHED, status, confirmed=True, reachable=True)
            if verdict == STALE:
                return FollowResult(OUTCOME_UNCONFIRMED, status, reachable=True)

    async def _finish(self, op: TrackedOp, result: FollowResult | None) -> None:
        """Report how the watch of *op* ended (None: given up — the queue stops), then the next relay."""
        assert self.tracked is not None
        if result is None:
            await self._report_of(op, "lost", outcome=OUTCOME_UNCONFIRMED, stopped=True)
            await self.tracked.drop(TRACK_KIND, op.target)
            return
        if result.outcome == OUTCOME_FINISHED and result.status is not None:
            guessed = _broke(result.status)
            run = dict(_mapping(result.status.get("run")))
            if guessed:
                run = unit_gone_run(run, result.status.get("end"))
            shown = None
            if _entry_of(op).actor is None and run.get("state") == "noop":
                # Nothing to install in what waits: said by the notice, not again every night.
                waiting = next((h.digest for r, h in await self.relays_overview() if str(r.id) == op.target and h is not None), "")
                await self._mark_auto(f"relay:{op.target}:noop", f"{_scope(op.data.get('scope'))}:{waiting}")
                await self.notices.ended(int(op.target), int(self.clock()), "")
            else:
                shown = await self._report_of(op, "done", run=run, main_next=await self._main_next(op))
            if run.get("state") == "noop":
                await self.notices.idle(int(op.target))
            await self._audit_run(op, run)
            await self.tracked.annotate(TRACK_KIND, op.target, {"reported": True})
            if guessed:
                await self._expect_late(op, run, shown)
            self.tracked.spawn(self._refresh_after_run(int(op.target), _int(run.get("started_at"))),
                               name=f"pkg-summary-{op.target}")
        elif result.status is not None:
            await self._report_of(op, "lost", outcome=result.outcome)
        await self._go_on(op)

    async def _main_next(self, op: TrackedOp) -> bool:
        """The last relay an admin's upgrade had, and main still has packages for the same scope."""
        assert self.tracked is not None
        if _entry_of(op).actor is None or _queue_of(await self.tracked.get(TRACK_KIND, op.target) or op):
            return False
        main = await self.main()
        return main is not None and main.selected.get(_scope(op.data.get("scope")), 0) > 0

    async def _audit_run(self, op: TrackedOp, run: Mapping[str, Any], **details: Any) -> None:
        await self.audit.write_best_effort(
            actor_user_id=_entry_of(op).actor, action="relay_packages_done", entity_type=AuditEntityType.RELAY,
            entity_id=int(op.target),
            details={"name": str(op.data.get("name") or op.target), "scope": str(op.data.get("scope") or "security"),
                     "state": str(run.get("state") or ""), "reason": str(run.get("reason") or ""),
                     "installed": len(_list_of(run.get("installed"))), **details},
        )

    # ── a verdict that comes after «failed» ──────────────────────────────────
    async def _expect_late(self, op: TrackedOp, run: Mapping[str, Any], shown: tuple[int, int] | None) -> None:
        """The run was reported failed only because its unit was gone: its relay is asked a while
        longer (nothing waits for it), and a verdict that comes corrects *shown*."""
        assert self.tracked is not None
        started = run.get("started_at")
        if not isinstance(started, int):
            return
        chat_id, message_id = shown if shown is not None else (op.chat_id, None)
        late = TrackedOp(kind=TRACK_LATE, target=op.target, started_at=started, initiator=op.initiator, chat_id=chat_id,
                         message_id=message_id, data={**{k: op.data.get(k) for k in ("scope", "name", "actor", "repair")},
                                                      "since": int(self.clock())})
        await self.tracked.put(late)
        self.tracked.spawn(self._watch_late(late), name=f"pkg-late-{op.target}")

    async def _watch_late(self, op: TrackedOp) -> None:
        assert self.relays is not None and self.tracked is not None
        stop = self.tracked.stop_event
        since = _int(op.data.get("since")) or op.started_at
        waited = 0.0
        while True:
            if await self.timer.wait(stop, LATE_INTERVAL):
                raise asyncio.CancelledError
            waited = max(waited + LATE_INTERVAL, self.clock() - since)
            status: Mapping[str, Any] = {}
            with contextlib.suppress(ServiceError):
                status = await self.relays.packages_status(int(op.target)) or {}
            if stop.is_set():
                raise asyncio.CancelledError
            run = _mapping(status.get("run"))
            if run and run.get("started_at") != op.started_at:
                break  # another run: nobody will say any more how this one ended
            if run.get("state") in ("ok", "noop", "failed"):
                await self._report_of(op, "corrected", run=dict(run))
                await self._audit_run(op, run, corrected=True)
                self.tracked.spawn(self._refresh_after_run(int(op.target), op.started_at), name=f"pkg-summary-{op.target}")
                break
            alive = status.get("alive") is True or status.get("unit") in UNIT_LIVE
            if waited >= (FOLLOW_LIMIT if alive else LATE_LIMIT):
                break
        await self.tracked.drop(TRACK_LATE, op.target)

    async def _report_of(self, op: TrackedOp, kind: str, **details: Any) -> tuple[int, int] | None:
        """One report of the watched *op* (with the queue as it is now); where it was shown. A run the
        bot started itself has no chat: its end is a notice (services/packages_notices.py)."""
        if self.tracked is None:
            return None
        queue: list[QueueEntry] = []
        if op.kind == TRACK_KIND:
            queue = _queue_of(await self.tracked.get(TRACK_KIND, op.target) or op)
        actor = _entry_of(op).actor
        return await self.notices.report(RelayRunReport(
            kind=kind, relay_id=int(op.target), relay=str(op.data.get("name") or op.target),
            scope=str(op.data.get("scope") or "security"),
            chat_id=None if actor is None else actor if op.chat_id is None else op.chat_id, message_id=op.message_id,
            remaining=len(queue), last_here=all(e.message_id != op.message_id for e in queue), **details))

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
            hosts = await self.hosts()
            try:
                await self.notices.run(settings, hosts)
            except Exception:
                logger.exception("The packages notices failed")  # the updates below do not wait for them
            await self.security.tick()
            if settings.mode == "auto_security":
                await self._auto_relays(settings, hosts)
        except Exception:
            logger.exception("The packages pass failed")
        return False

    async def tell_security(self, name: str, relay_id: int, choice: SecurityChoice) -> None:
        """services/package_security.py: a relay has the choice at last."""
        await self.notices.tell(PackagesEvent("security_moved", int(self.clock()), name, relay_id, owner=choice.owner))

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
        await self.store.set_meta(META_AUTO, json.dumps(dict(list(done.items())[-NOTICE_HOSTS_MAX * 2:]), sort_keys=True))

    async def _auto_relays(self, settings: PackagesSettings, hosts: Sequence[HostPackages]) -> None:
        now = datetime.fromtimestamp(self.clock(), UTC)
        if not settings.in_window(now) or self.relays is None or self.tracked is None or await self._held():
            return
        async with self._one_chain() as admitted:
            if not admitted:
                return
            today = now.strftime("%Y-%m-%d")
            done = await self._auto_done()
            scope = settings.security.scope
            due = [h.relay_id for h in hosts if h.relay_id is not None and h.ok and not h.unattended
                   and h.security_waits(scope) > 0 and done.get(h.key) != today
                   and done.get(f"{h.key}:noop") != f"{scope}:{h.digest}"]
            # Each one is marked done for today as it starts (_start): one left over when
            # the window closes is due again in the next window.
            async with self._free() as free:
                if due and free:
                    await self._next(None, await self._ordered([QueueEntry(i, scope, None) for i in due]))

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
