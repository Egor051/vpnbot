"""The setup wizard: runs of fixed, root-owned helper modes (docs/wizard.md).

What the bot does, and what it never does
    It never executes a mode and never runs a command it was given. It records a run
    in ``wizard_runs`` (the global lock: one active run, enforced by a UNIQUE index),
    asks ``/usr/local/sbin/vpn-bot-wizard launch`` — through sudo in the helper model
    (exact-path grant), directly as root otherwise — to start one phase of it, and
    from then on only READS: the run's status file
    (``/var/lib/vpn-bot-wizard/<id>.status``, JSON lines written by the root helpers)
    and whether the transient unit ``vpn-bot-wizard-<id>`` is still alive
    (``systemctl show``, no privilege needed).

Phases
    plan     the mode's ``plan`` step (dry run: what would change). A mode with
             ``needs_confirmation`` stops here: the run is ``planned`` with
             ``plan_ready`` until a superadmin confirms or cancels (or 30 minutes pass)
             — unless the run was started CONFIRMED (``start(..., confirmed=True)``:
             «⬆️ Обновить бота» asks its one confirmation before the run exists): then
             a ready plan goes on to execute by itself (:meth:`WizardService._auto_confirm`),
             unless its `plan` event says ``ask``: it does more than was confirmed.
    execute  ``apply`` → ``verify``; on a failure ``rollback``. ``running`` /
             ``verifying`` while it runs; ``succeeded`` / ``rolled_back`` / ``failed``
             at the end. A read-only mode goes straight to this phase.

A restart of the bot changes nothing for the run: it lives in its own unit. At start
the monitor finds the active run, reads where the status file got to, and carries on
— including the final report, which is delivered exactly once (``reported_at``).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Protocol

from adapters.clock import ClockProvider
from adapters.privileged_helpers import PrivilegedHelperRunner
from adapters.shell_runner import ShellRunner
from models.dto import WizardRun
from models.enums import AuditEntityType
from repositories.wizard_runs import WizardBusy, WizardRunRepository
from services.audit import AuditService
from services.deploy_stops import KEPT_KEY, kept_from
from services.deploy_result import DeployFailure, DeployWarning, deploy_failure_from, deploy_warnings_from
from services.errors import InvalidOperation, NotFound
from services.service_text import service_text
from services.settings_param import SettingsChanges, settings_changes
from services.tracked_ops import GONE_POLLS, GONE_SECONDS
from services.wizard_modes import WizardMode, get_mode
from utils.redact import redact_text, redact_value

logger = logging.getLogger(__name__)

HELPER_PATH = Path("/usr/local/sbin/vpn-bot-wizard")
STATE_DIR = Path("/var/lib/vpn-bot-wizard")
LOG_DIR = Path("/var/log/vpn-bot-wizard")
UNIT_PREFIX = "vpn-bot-wizard-"
LAUNCH_TIMEOUT_SECONDS = 60.0
# An unconfirmed plan holds the global lock; it is released after this long.
PLAN_TTL = timedelta(minutes=30)
# A unit that is gone right after the launch may simply not have written yet.
LAUNCH_GRACE = timedelta(seconds=20)
POLL_ACTIVE_SECONDS = 3
POLL_IDLE_SECONDS = 30
SCHEDULE_META_KEY = "wizard_selfcheck_daily"
# The run started confirmed (its plan goes on to execute by itself): its id.
CONFIRMED_META_KEY = "wizard_confirmed_run"
SCHEDULE_EVERY = timedelta(hours=24)
# A report that cannot be delivered (the chat is gone) is retried on every pass for
# this long, then dropped — the run stays in the history either way.
REPORT_GIVE_UP = timedelta(hours=24)
# … at the monitor's short interval at first: Telegram asked to wait, the network blinked.
REPORT_RETRY_SOON = timedelta(minutes=5)
MAX_LOG_BYTES = 2 * 1024 * 1024
MAX_ARTIFACT_BYTES = 8 * 1024 * 1024
# «🔧 Починить» after «🔧 Починить» under one report: how many are followed back.
MAX_REPAIR_CHAIN = 30
# The status file of a report is tens of kilobytes; a larger one is not read for the chain.
MAX_REPORT_BYTES = 1024 * 1024
_ALIVE = frozenset({"active", "activating", "deactivating", "reloading", "refreshing"})
_RESULT_RE = re.compile(r"Failed with result '([a-z-]{1,32})'")


class WizardError(InvalidOperation):
    """A refused wizard operation; ``key`` is the i18n message."""


# Logging here never carries a traceback (no exc_info): this monitor runs inside the
# very window in which deploy.sh scans bot.log for "Traceback"/ERROR after the
# restart it caused, and a failed Telegram edit must not roll back a good deploy.

# --------------------------------------------------------------------------- #
# The status file
# --------------------------------------------------------------------------- #

@dataclass(frozen=True, slots=True)
class FailedUnit:
    """A failed unit of the ``failed_units`` item: whose it is (managed: ours to start; warp;
    protected: only a reboot; foreign) and the last lines of its journal."""

    name: str
    cls: str
    why: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Item:
    level: str  # green | yellow | red
    key: str
    text: str  # with its code, when the helper sent one (services/service_text.py)
    # What repairs it (services/repair.py): actions of the repair mode, screens of the bot.
    fix: tuple[str, ...] = ()
    units: tuple[FailedUnit, ...] = ()


_FIX_RE = re.compile(r"[a-z][a-z_]{0,15}")
_UNIT_CLASSES = frozenset({"managed", "warp", "protected", "foreign"})


def _item(rec: dict[str, Any], level: str) -> Item:
    raw_fix, raw_units = rec.get("fix"), rec.get("units")
    units = [
        FailedUnit(str(unit["unit"])[:128], str(unit["class"]),
                   tuple(str(line)[:200] for line in unit["why"][:12]) if isinstance(unit.get("why"), list) else ())
        for unit in (raw_units[:10] if isinstance(raw_units, list) else ())
        if isinstance(unit, dict) and isinstance(unit.get("unit"), str) and unit.get("class") in _UNIT_CLASSES
    ]
    fix = [name for name in (raw_fix[:6] if isinstance(raw_fix, list) else ()) if isinstance(name, str) and _FIX_RE.fullmatch(name)]
    return Item(level, str(rec.get("key") or ""), service_text(rec), tuple(fix), tuple(units))


def replaced(report: list[Item], again: list[Item]) -> list[Item]:
    """*report* after the items of *again* were checked anew: they stand where their check's old
    ones stood («disk:boot» is of the check «disk»); a check the report did not have only when it
    found something."""
    def check(item: Item) -> str:
        return item.key.partition(":")[0]

    new = {check(item) for item in again}
    old = {check(item) for item in report}
    out: list[Item] = []
    placed: set[str] = set()
    for item in report:
        name = check(item)
        if name not in new:
            out.append(item)
        elif name not in placed:
            placed.add(name)
            out += [i for i in again if check(i) == name]
    return out + [i for i in again if check(i) not in old and i.level != "green"]


_NONCE_RE = re.compile(r"^[0-9a-f]{16}$")
_ASK_RE = re.compile(r"^[a-z][a-z0-9_]{0,15}$")
# «↩️ Откатить версию»: a deploy backup as the rollback helper lists it (its ``backups`` event).
_BACKUP_NAME_RE = re.compile(r"^backup-[0-9a-f]{7,16}-[0-9]{8}T[0-9]{6}$")
_BACKUP_DB = frozenset({"keep", "restore"})
_MAX_BACKUPS = 12
# The plan fields «↩️ Откатить версию» adds to its ``plan`` line (the rest is the text).
_PLAN_FIELDS = ("archive", "version", "subject", "db", "data_loss_since", "created", "schema_from", "schema_to")


@dataclass(frozen=True, slots=True)
class BackupChoice:
    """One deploy backup of the list: what it holds and whether the rollback may take it."""

    name: str
    created: str
    version: str
    subject: str
    code_schema: int | None
    db_schema: int | None
    live_schema: int | None
    eligible: bool
    db: str  # keep | restore | "" (not eligible)
    reason: str


def _int_or_none(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _backups(value: object) -> list[BackupChoice]:
    """A ``backups`` event's list; an entry that does not fit is dropped, never fatal."""
    if not isinstance(value, list):
        return []
    out: list[BackupChoice] = []
    for raw in value[:_MAX_BACKUPS]:
        if not isinstance(raw, dict):
            continue
        name = raw.get("name")
        if not isinstance(name, str) or not _BACKUP_NAME_RE.match(name):
            continue
        db = raw.get("db")
        out.append(BackupChoice(
            name=name,
            created=str(raw.get("created") or "")[:32],
            version=str(raw.get("version") or "")[:16],
            subject=str(raw.get("subject") or "")[:80],
            code_schema=_int_or_none(raw.get("code_schema")),
            db_schema=_int_or_none(raw.get("db_schema")),
            live_schema=_int_or_none(raw.get("live_schema")),
            eligible=raw.get("eligible") is True and db in _BACKUP_DB,
            db=db if isinstance(db, str) and db in _BACKUP_DB else "",
            reason=str(raw.get("reason") or "")[:32],
        ))
    return out


@dataclass(frozen=True, slots=True)
class Ask:
    """A step that waits for the bot (``vpn-bot-wizard-lib`` ask_bot): what it asks, the
    nonce its answer must carry, and the extra fields of the ``ask`` line."""

    what: str
    nonce: str
    step: str = ""
    fields: dict[str, Any] = field(default_factory=dict, hash=False, compare=False)


@dataclass(slots=True)
class StatusSnapshot:
    """What the status file says about the CURRENT phase (events after its launch)."""

    phase: str | None = None
    step: str = ""
    step_states: dict[str, str] = field(default_factory=dict)
    progress: list[str] = field(default_factory=list)
    plan_text: str | None = None
    plan_noop: bool = False
    # The plan does more than the start was confirmed for: it waits for «Применить» after all.
    plan_asks: bool = False
    items: list[Item] = field(default_factory=list)
    counts: dict[str, int] | None = None
    artifact: str | None = None
    result_text: str | None = None
    result_verdict: str | None = None
    outcome: str | None = None
    finish_summary: str = ""
    failed_step_text: str = ""
    events: int = 0
    # «Обновить бота»: why the deploy failed (the plan's CHECK or the apply), and the
    # findings of one that succeeded — services/deploy_result.py.
    deploy_failure: DeployFailure | None = None
    deploy_warnings: tuple[DeployWarning, ...] = ()
    # «Обновить бота»: where the deploy is (the helper's ``deploy`` events — its
    # steps and tests, read from the deploy's output while it runs).
    deploy_progress: dict[str, Any] | None = None
    # The last ``deploy`` event of the phase BEFORE this one (the plan's CHECK, when
    # this is the execute phase): the steps it already got through.
    earlier_deploy_progress: dict[str, Any] | None = None
    # A mode helper's own steps and their state (``steps`` events: «📦 Установить
    # протокол»), shown with bot/progress.py's icons; the last event of the run counts.
    helper_steps: dict[str, str] = field(default_factory=dict)
    # The countable ones among them, {step: (done, total)} (packages set up, checks made).
    helper_counts: dict[str, tuple[int, int]] = field(default_factory=dict)
    # What the running step says now: the last ``progress`` line since it began ("" — nothing).
    note: str = ""
    # Lines the bot adds to the final report (an after-success hook: the firewall after
    # an install). Never read from the status file.
    notes: list[str] = field(default_factory=list)
    # The helper waits for the bot (an ``ask`` line without its ``answered``) — «🌐 Смена
    # IP» asks the bot to write its DNS records; None when nothing waits.
    pending_ask: Ask | None = None
    # «↩️ Откатить версию»: the deploy backups its listing plan found, and the fields of the
    # plan of one picked (whether the DB goes back, from when records are lost).
    backups: list[BackupChoice] = field(default_factory=list)
    plan_fields: dict[str, Any] = field(default_factory=dict)
    # «⬆️ Xray / Hysteria2»: the core a verify found healthy — {component, version, previous}
    # (its ``core`` event); the bot pins the version (services/core_update.py).
    core: dict[str, str] | None = None
    # «⚙️ Параметры»: the run's changes and what restarts (the helper's ``settings`` event);
    # the screens name the parameters in the reader's language (bot/param_views.py).
    settings: SettingsChanges | None = None
    # An update a check stopped: which of its findings an earlier update left as they are, and
    # when (schema_meta, services/deploy_stops.py) — not from the status file.
    kept: dict[str, str] = field(default_factory=dict)
    # «🔧 Починить»: the run whose report it was started from (its ``origin`` event), and that
    # report with the items this run checked again. Any other run: its own items.
    origin: int = 0
    report: list[Item] = field(default_factory=list)
    # False: the chain of repairs does not reach the self-check any more, `report` is a part of it.
    report_whole: bool = True

    @property
    def finished(self) -> bool:
        return self.outcome is not None

    @property
    def deviations(self) -> list[Item]:
        return [item for item in self.items if item.level in ("yellow", "red")]


# The lib's artifact names (scripts/wizard/vpn-bot-wizard-lib artifact_path): a file of the
# state directory, never a path out of it.
_ARTIFACT_NAME_RE = re.compile(r"[a-z][a-z0-9_.-]{0,40}")


def artifact_name_ok(name: str) -> bool:
    return bool(_ARTIFACT_NAME_RE.fullmatch(name)) and ".." not in name


def _count(value: object) -> int:
    """A summary count as the helper wrote it; anything else (junk, a bool) is 0."""
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return max(value, 0)
    if isinstance(value, str) and value.isdigit() and len(value) <= 9:
        return int(value)
    return 0


def _report_of(path: Path) -> tuple[list[Item], int] | None:
    """(the items, the run it was started from) of an earlier report; None when it is gone or is
    larger than any report. In a thread: reading and parsing both."""
    try:
        with path.open("rb") as fh:
            data = fh.read(MAX_REPORT_BYTES + 1)
    except OSError:
        return None
    if len(data) > MAX_REPORT_BYTES:
        logger.warning("%s is larger than %d bytes: not read as a report", path.name, MAX_REPORT_BYTES)
        return None
    snap = parse_status(data.decode("utf-8", errors="replace"))
    return snap.items, snap.origin


def parse_status(text: str) -> StatusSnapshot:
    """Fold the JSON lines of a status file. Junk lines are skipped, never fatal."""
    records: list[dict[str, Any]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict) and isinstance(obj.get("event"), str):
            records.append(obj)
    start = 0
    for i, rec in enumerate(records):
        if rec["event"] == "launched":
            start = i
    snap = StatusSnapshot(events=len(records))
    for rec in records[:start]:
        if rec["event"] == "deploy" and isinstance(rec.get("progress"), dict):
            snap.earlier_deploy_progress = rec["progress"]
        elif rec["event"] == "steps":
            snap.helper_steps = _helper_steps(rec.get("steps"), rec.get("order"))
        elif rec["event"] == "settings":
            snap.settings = settings_changes(rec)
        elif rec["event"] == "origin":
            snap.origin = _count(rec.get("of"))
    for rec in records[start:]:
        kind = rec["event"]
        if kind == "launched":
            snap.phase = str(rec.get("phase") or "") or None
        elif kind == "step":
            step = str(rec.get("step") or "")
            state = str(rec.get("state") or "")
            snap.step = step
            snap.step_states[step] = state
            snap.note = ""
            if state == "fail":
                snap.failed_step_text = service_text(rec)
        elif kind == "progress":
            snap.progress.append(service_text(rec))
            snap.note = snap.progress[-1]
        elif kind == "deploy":
            progress = rec.get("progress")
            if isinstance(progress, dict):
                snap.deploy_progress = progress
        elif kind == "steps":
            before = _running(snap.helper_steps)
            snap.helper_steps = _helper_steps(rec.get("steps"), rec.get("order"))
            snap.helper_counts = _helper_counts(rec.get("counts"), snap.helper_steps)
            if _running(snap.helper_steps) != before:
                snap.note = ""  # it was the previous step's
        elif kind == "plan":
            snap.plan_text = service_text(rec)
            snap.plan_noop = bool(rec.get("noop"))
            snap.plan_asks = bool(rec.get("ask"))
            snap.plan_fields = {
                k: rec[k] for k in _PLAN_FIELDS
                if isinstance(rec.get(k), str | int) and not isinstance(rec.get(k), bool)
            }
            if rec.get("reason"):
                snap.deploy_failure = deploy_failure_from(rec)
        elif kind == "backups":
            snap.backups = _backups(rec.get("backups"))
        elif kind == "item":
            level = str(rec.get("level") or "")
            if level in ("green", "yellow", "red"):
                snap.items.append(_item(rec, level))
        elif kind == "recheck":
            snap.items.clear()  # the check of a repair, or the one after its rollback: what is there now
        elif kind == "origin":
            snap.origin = _count(rec.get("of"))
        elif kind == "summary":
            snap.counts = {k: _count(rec.get(k)) for k in ("green", "yellow", "red")}
        elif kind == "ask":
            what, nonce = rec.get("what"), rec.get("nonce")
            if isinstance(what, str) and _ASK_RE.match(what) and isinstance(nonce, str) and _NONCE_RE.match(nonce):
                extra = {k: v for k, v in rec.items() if k not in ("ts", "run", "event", "what", "nonce", "step")}
                snap.pending_ask = Ask(what=what, nonce=nonce, step=str(rec.get("step") or ""), fields=extra)
        elif kind == "answered":
            if snap.pending_ask is not None and rec.get("nonce") == snap.pending_ask.nonce:
                snap.pending_ask = None
        elif kind == "artifact":
            name = rec.get("name")
            snap.artifact = name if isinstance(name, str) and artifact_name_ok(name) else None
        elif kind == "core":
            fields = {k: rec.get(k) for k in ("component", "version", "previous")}
            if all(isinstance(v, str) and len(v) <= 32 for v in fields.values()):
                snap.core = {k: str(v) for k, v in fields.items()}
        elif kind == "settings":
            snap.settings = settings_changes(rec)
        elif kind == "result":
            snap.result_text = service_text(rec)
            snap.result_verdict = str(rec.get("verdict") or "") or None
            if rec.get("reason"):
                snap.deploy_failure = deploy_failure_from(rec)
            snap.deploy_warnings = deploy_warnings_from(rec.get("warnings"))
        elif kind == "finished":
            outcome = str(rec.get("outcome") or "")
            if outcome in ("planned", "succeeded", "rolled_back", "failed"):
                snap.outcome = outcome
                snap.finish_summary = service_text(rec, "summary")
    return snap


_STEP_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_STEP_STATES = frozenset({"wait", "run", "ok", "fail", "skip"})


def _helper_steps(value: object, order: object = None) -> dict[str, str]:
    """A ``steps`` event's {step: state}; anything else is dropped. In the event's
    ``order`` when it has one — the status file's JSON has its keys sorted (Status.emit), so
    the dict's own order is alphabetical, not the helper's."""
    if not isinstance(value, dict):
        return {}
    steps = {
        str(k): str(v) for k, v in list(value.items())[:32]
        if isinstance(k, str) and _STEP_KEY_RE.match(k) and v in _STEP_STATES
    }
    if isinstance(order, list):
        known = [str(k) for k in order if isinstance(k, str) and k in steps]
        steps = {**{k: steps[k] for k in known}, **{k: v for k, v in steps.items() if k not in known}}
    return steps


def _running(steps: dict[str, str]) -> list[str]:
    return [key for key, state in steps.items() if state == "run"]


def _helper_counts(value: object, steps: dict[str, str]) -> dict[str, tuple[int, int]]:
    """A ``steps`` event's ``counts``, {step: [done, total]}; what does not fit is dropped (an
    older helper sends none)."""
    if not isinstance(value, dict):
        return {}
    counts: dict[str, tuple[int, int]] = {}
    for key, pair in value.items():
        if key not in steps or not isinstance(pair, list) or len(pair) != 2:
            continue
        done, total = _int_or_none(pair[0]), _int_or_none(pair[1])
        if done is not None and total is not None and 0 <= done and 0 < total <= 10**6:
            counts[str(key)] = (min(done, total), total)
    return counts


# --------------------------------------------------------------------------- #
# Who renders: the bot layer implements this (bot/wizard_notifier.py)
# --------------------------------------------------------------------------- #
class WizardNotifier(Protocol):
    async def progress(self, run: WizardRun, snap: StatusSnapshot) -> None: ...

    async def plan_ready(self, run: WizardRun, snap: StatusSnapshot) -> bool: ...

    async def finished(self, run: WizardRun, snap: StatusSnapshot) -> bool: ...

    async def scheduled_alert(self, run: WizardRun, snap: StatusSnapshot) -> bool: ...


AfterSuccess = Callable[[WizardRun], Awaitable[str | None]]


class MetaStore(Protocol):
    async def get_meta(self, key: str) -> str | None: ...

    async def set_meta(self, key: str, value: str) -> None: ...


def _parse_iso(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


class WizardService:
    def __init__(
        self,
        *,
        repo: WizardRunRepository,
        audit: AuditService,
        clock: ClockProvider,
        shell: ShellRunner,
        runner: PrivilegedHelperRunner | None,
        store: MetaStore,
        helper: Path = HELPER_PATH,
        state_dir: Path = STATE_DIR,
        log_dir: Path = LOG_DIR,
        notifier: WizardNotifier | None = None,
    ) -> None:
        self.repo = repo
        self.audit = audit
        self.clock = clock
        self.shell = shell
        self.runner = runner
        self.store = store
        self.helper = helper
        self.state_dir = state_dir
        self.log_dir = log_dir
        self.notifier = notifier
        self._seen: dict[int, tuple[int, str, int | None]] = {}
        # run id -> how many passes in a row found its unit gone without a verdict, since when.
        self._gone: dict[int, tuple[int, datetime]] = {}
        # mode -> what the bot does once a run of it succeeded, before the report (the
        # firewall after «📦 Установить протокол»); its line goes into the report. Runs in
        # whichever process reports the run (also after a restart), so it is idempotent.
        self._after_success: dict[str, AfterSuccess] = {}
        # mode -> what the bot does once a run of it ENDED, whatever the outcome, before the
        # report: «🌐 Смена IP» puts the bot's own changes back after a rollback. Idempotent
        # for the same reason.
        self._after_finish: dict[str, AfterSuccess] = {}
        # run id -> the lines its after-success / after-finish hooks returned: a report that
        # could not be delivered is tried again every pass (for REPORT_GIVE_UP), the hooks
        # (a firewall apply, a restore's audit) run once per process, not once per pass.
        self._hook_notes: dict[int, list[str]] = {}
        # mode -> whether a scheduled run of it reports although nothing deviates (the report
        # after a boot: always after «🔁 Безопасный ребут», else as its setting says).
        self._report_always: dict[str, Callable[[WizardRun], Awaitable[bool]]] = {}
        self._scheduled_reports: dict[str, Callable[[WizardRun, StatusSnapshot], Awaitable[bool]]] = {}
        # Told of every run once it has been reported (any outcome): «🧭 Первичная
        # настройка» moves on when the run it waits for ends (services/first_setup.py).
        self._finish_listeners: list[Callable[[WizardRun], Awaitable[None]]] = []
        self._startup_hooks: list[Callable[[], Awaitable[None]]] = []
        # Called after every monitor pass (outside its lock): the first setup starts the
        # run it waits for once the previous run's unit is gone.
        # A hook that returns True still waits: the monitor keeps its short interval.
        self._tick_hooks: list[Callable[[], Awaitable[bool]]] = []
        # Asked by the idle loop after the daily self-check: a scheduled run of their own
        # (the offsite channel's full backup, services/full_backup.py), or None.
        self._schedulers: list[Callable[[], Awaitable[WizardRun | None]]] = []
        # Plans whose confirmation screen reached the chat in THIS process. Empty after
        # a restart on purpose: the screen is shown again (an edit to the same text is a
        # no-op), so neither a failed delivery nor a restart leaves a stale screen.
        self._plan_shown: set[int] = set()
        self._poll_lock = asyncio.Lock()
        # Set by whatever starts a phase: the monitor looks at once, not after its idle pause.
        self.wake = asyncio.Event()

    # ------------------------------------------------------------- helpers

    def _now(self) -> datetime:
        """The clock's time (the one every timestamp of a run is written with) as a datetime."""
        return _parse_iso(self.clock.now()) or datetime.now(timezone.utc)

    def installed(self) -> bool:
        return self.helper.is_file()

    def status_path(self, run_id: int) -> Path:
        return self.state_dir / f"{run_id}.status"

    def artifact_path(self, run_id: int, name: str) -> Path:
        if not artifact_name_ok(name):
            raise ValueError(f"bad artifact name {name[:60]!r}")
        return self.state_dir / f"{run_id}.{name}"

    async def snapshot(self, run_id: int) -> StatusSnapshot:
        try:
            text = await asyncio.to_thread(self.status_path(run_id).read_text, encoding="utf-8", errors="replace")
        except FileNotFoundError:
            return StatusSnapshot()
        except OSError as exc:
            logger.warning("wizard run %d: status file unreadable: %s", run_id, exc)
            return StatusSnapshot()
        snap = parse_status(text)
        snap.report, snap.report_whole = await self._merged(run_id, snap)
        if snap.deploy_failure is not None and snap.deploy_failure.stops:
            snap.kept = kept_from(await self.store.get_meta(KEPT_KEY))
        return snap

    async def _merged(self, run_id: int, snap: StatusSnapshot) -> tuple[list[Item], bool]:
        """The items of *snap*; for a repair, the report it was started from with these in their
        places. Repairs follow one another: each names an earlier run. False with it: the first
        report was not reached (pruned, or too many repairs), so what it found besides is not here."""
        chain = [snap.items]
        at, origin = run_id, snap.origin
        while 0 < origin < at and len(chain) <= MAX_REPAIR_CHAIN:
            earlier = await asyncio.to_thread(_report_of, self.status_path(origin))
            if earlier is None:
                break
            chain.append(earlier[0])
            at, origin = origin, earlier[1]
        report = chain.pop()
        while chain:
            report = replaced(report, chain.pop())
        return report, origin == 0

    async def unit_alive(self, run_id: int) -> bool | None:
        """Whether vpn-bot-wizard-<id>.service still runs; None when systemctl did not answer."""
        result = await self.shell.run(
            ["systemctl", "show", "--property=ActiveState", "--value", f"{UNIT_PREFIX}{run_id}.service"],
            timeout=15,
        )
        state = result.stdout.strip()
        if result.returncode != 0 or not state:
            return None
        return state in _ALIVE

    async def _unit_end(self, run_id: int) -> str:
        """Why the unit ended without a verdict, in the journal's words (the unit itself is gone)."""
        result = await self.shell.run(
            ["journalctl", "--no-pager", "-o", "cat", "-n", "50", "-u", f"{UNIT_PREFIX}{run_id}.service"], timeout=15)
        found = _RESULT_RE.findall(result.stdout) if result.returncode == 0 else []
        if "oom-kill" in found or "killed by the OOM killer" in result.stdout:
            return "it was killed: out of memory (OOM)"
        if found:
            result_word = found[-1]
            return f"systemd says «{result_word}»"
        return "the journal does not say why"

    async def _launch(self, run: WizardRun, phase: str) -> tuple[bool, str]:
        if self.runner is None:
            return False, "no runner for vpn-bot-wizard"
        args = ["launch", "--mode", run.mode, "--run", str(run.id), "--phase", phase]
        for name in sorted(run.params):
            args += ["--param", f"{name}={run.params[name]}"]
        try:
            result = await self.runner.run(self.helper, args, timeout=LAUNCH_TIMEOUT_SECONDS, max_output_chars=2000)
        except Exception as exc:
            logger.warning("wizard run %d: launch could not run (%s: %s)", run.id, type(exc).__name__, exc)
            return False, f"vpn-bot-wizard could not run: {type(exc).__name__}"
        text = ((result.stdout or "") + (result.stderr or "")).strip()
        if result.returncode != 0:
            logger.warning("wizard run %d: launch refused (rc %s): %s", run.id, result.returncode, text)
            return False, text.splitlines()[-1] if text else f"exit {result.returncode}"
        self.wake.set()
        return True, text

    # ------------------------------------------------------------- lifecycle
    async def start(
        self,
        actor_user_id: int | None,
        mode_key: str,
        raw_params: dict[str, object] | None = None,
        *,
        chat_id: int | None = None,
        message_id: int | None = None,
        origin: str = "manual",
        confirmed: bool = False,
    ) -> WizardRun:
        """Validate, take the global lock (a row), launch the first phase.

        Authorisation (SUPERADMIN, TOTP for a dangerous mode) is the caller's job.
        *confirmed*: the superadmin confirmed the run itself before it started (its
        one confirmation) — a ready plan then goes on to execute without asking again.
        """
        mode = get_mode(mode_key)
        params = mode.validate(raw_params or {})
        if not self.installed():
            raise WizardError("helper не установлен", key="wizard_not_installed")
        now = self.clock.now()
        try:
            run = await self.repo.create(
                mode=mode.key,
                params={k: redact_value(v) for k, v in params.items()},
                started_by=actor_user_id,
                origin=origin,
                chat_id=chat_id,
                message_id=message_id,
                log_path_template=str(self.log_dir / "{id}.log"),
                now=now,
            )
        except WizardBusy:
            active = await self.repo.active()
            raise WizardError(
                "уже идёт запуск",
                key="wizard_busy",
                params={"id": active.id if active else "?", "mode": active.mode if active else "?"},
            ) from None
        await self.audit.write_best_effort(
            actor_user_id=actor_user_id,
            action="wizard_run_started",
            entity_type=AuditEntityType.WIZARD,
            entity_id=run.id,
            details={"mode": mode.key, "params": params, "origin": origin},
        )
        phase = "plan" if mode.needs_confirmation else "execute"
        if phase == "plan" and confirmed:
            await self.store.set_meta(CONFIRMED_META_KEY, str(run.id))
        if phase == "execute":
            await self.repo.update(run.id, now, phase="execute", state="running", current_step="apply")
        ok, detail = await self._launch(run, phase)
        if not ok:
            await self._finish(run.id, "failed", f"launch: {detail}", actor_user_id)
            raise WizardError("запуск не удался", key="wizard_launch_failed", params={"detail": detail[:200]})
        fresh = await self.repo.get(run.id)
        assert fresh is not None
        return fresh

    async def started_confirmed(self, run_id: int) -> bool:
        """The run was started confirmed (its plan goes on by itself)."""
        return (await self.store.get_meta(CONFIRMED_META_KEY)) == str(run_id)

    async def _auto_confirm(self, run: WizardRun) -> bool:
        """A ready plan of a run started confirmed: on to execute, as «Применить» would
        (the same atomic claim; the confirmation was the superadmin's, before the start)."""
        if not await self.repo.claim_plan(run.id, self.clock.now()):
            return False
        await self.audit.write_best_effort(
            actor_user_id=run.started_by,
            action="wizard_run_confirmed",
            entity_type=AuditEntityType.WIZARD,
            entity_id=run.id,
            details={"mode": run.mode, "confirmed": "before the start"},
        )
        ok, detail = await self._launch(run, "execute")
        if not ok:
            await self._finish(run.id, "failed", f"launch: {detail}", run.started_by)
        return ok

    def exclusive(self) -> asyncio.Lock:
        """Held by a monitor pass; a handler that starts/confirms a run and renders its
        message holds it too, so a fast run cannot be reported in between and then
        overwritten with a stale progress screen."""
        return self._poll_lock

    async def attach_message(self, run_id: int, chat_id: int, message_id: int) -> None:
        await self.repo.set_message(run_id, chat_id, message_id, self.clock.now())

    async def confirm(self, actor_user_id: int, run_id: int) -> WizardRun:
        run = await self.repo.get(run_id)
        if run is None:
            raise NotFound("нет запуска", key="wizard_run_not_found")
        if not run.active or run.state != "planned" or not run.plan_ready:
            raise WizardError("план не ждёт подтверждения", key="wizard_not_awaiting")
        # The one transition that launches the execute phase, claimed atomically: a
        # concurrent «Отменить», the plan's expiry or a second «Применить» that won
        # makes this a no-op, and nothing is launched.
        if not await self.repo.claim_plan(run.id, self.clock.now()):
            raise WizardError("план не ждёт подтверждения", key="wizard_not_awaiting")
        await self.audit.write_best_effort(
            actor_user_id=actor_user_id,
            action="wizard_run_confirmed",
            entity_type=AuditEntityType.WIZARD,
            entity_id=run.id,
            details={"mode": run.mode},
        )
        ok, detail = await self._launch(run, "execute")
        if not ok:
            await self._finish(run.id, "failed", f"launch: {detail}", actor_user_id)
            raise WizardError("запуск не удался", key="wizard_launch_failed", params={"detail": detail[:200]})
        fresh = await self.repo.get(run.id)
        assert fresh is not None
        return fresh

    async def cancel(self, actor_user_id: int, run_id: int) -> WizardRun:
        run = await self.repo.get(run_id)
        if run is None:
            raise NotFound("нет запуска", key="wizard_run_not_found")
        if not run.active or run.state != "planned" or not run.plan_ready:
            raise WizardError("отменить можно только готовый план", key="wizard_not_awaiting")
        if not await self._finish(run.id, "cancelled", "cancelled by a superadmin", actor_user_id, only_ready_plan=True):
            # A confirmation claimed the plan first: it is running now, not cancelled.
            raise WizardError("отменить можно только готовый план", key="wizard_not_awaiting")
        await self.repo.mark_reported(run.id, self.clock.now())
        fresh = await self.repo.get(run.id)
        assert fresh is not None
        return fresh

    async def _finish(
        self, run_id: int, state: str, summary: str, actor: int | None = None, *, only_ready_plan: bool = False
    ) -> bool:
        done = await self.repo.finish(
            run_id, state, redact_text(summary)[:2000], self.clock.now(), only_ready_plan=only_ready_plan
        )
        if done:
            run = await self.repo.get(run_id)
            await self.audit.write_best_effort(
                actor_user_id=actor,
                action="wizard_run_finished",
                entity_type=AuditEntityType.WIZARD,
                entity_id=run_id,
                details={"mode": run.mode if run else "?", "state": state, "summary": summary[:200]},
            )
        self._seen.pop(run_id, None)
        self._gone.pop(run_id, None)
        self._plan_shown.discard(run_id)
        return done

    # ---------------------------------------------------------------- monitor
    async def resume_on_startup(self) -> None:
        """Log what a restart found; the monitor loop does the rest."""
        run = await self.repo.active()
        if run is not None:
            logger.info(
                "Setup wizard: resuming run #%d (%s, state %s, phase %s) after a restart",
                run.id,
                run.mode,
                run.state,
                run.phase,
            )
        pending = await self.repo.unreported()
        if pending:
            logger.info("Setup wizard: %d finished run(s) still owe their report", len(pending))
        for hook in self._startup_hooks:
            try:
                await hook()
            except Exception as exc:
                logger.warning("Setup wizard: a startup hook failed (%s: %s)", type(exc).__name__, exc)

    async def poll_once(self) -> bool:
        """One pass over the active run and the undelivered reports. True while a run is active or
        its report still has to arrive: the next pass comes soon."""
        async with self._poll_lock:
            run = await self.repo.active()
            if run is not None:
                await self._drive(run)
            owed = False
            for done in await self.repo.unreported():
                owed = (not await self._report(done) and self._ended_just_now(done)) or owed
            busy = owed or (await self.repo.active()) is not None
        for hook in self._tick_hooks:
            try:
                busy = await hook() or busy
            except Exception as exc:
                logger.warning("Setup wizard: a tick hook failed (%s: %s)", type(exc).__name__, exc)
        return busy

    async def _drive(self, run: WizardRun) -> None:
        now = self._now()
        if run.state == "planned" and run.plan_ready:
            if await self.started_confirmed(run.id):
                # A restart between the ready plan and its launch: go on now.
                await self._auto_confirm(run)
                return
            updated = _parse_iso(run.updated_at)
            if updated is not None and now - updated > PLAN_TTL:
                await self._finish(run.id, "cancelled", "the plan was not confirmed within 30 minutes", only_ready_plan=True)
                return
            if run.id not in self._plan_shown:
                await self._show_plan(run, await self.snapshot(run.id))
            return
        alive = await self.unit_alive(run.id)
        snap = await self.snapshot(run.id)
        if snap.finished and snap.phase in (None, run.phase):
            await self._on_finished(run, snap)
            return
        if alive is not False:
            self._gone.pop(run.id, None)
        if alive is None:
            return
        if not alive:
            created = _parse_iso(run.updated_at)
            if created is not None and now - created < LAUNCH_GRACE:
                return
            snap = await self.snapshot(run.id)  # it may have finished between the two reads
            if snap.finished and snap.phase in (None, run.phase):
                await self._on_finished(run, snap)
                return
            # Believed after a few passes in a row: systemd may be what the run upgrades.
            polls, since = self._gone.get(run.id, (0, now))
            self._gone[run.id] = (polls + 1, since)
            if polls + 1 < GONE_POLLS or now - since < timedelta(seconds=GONE_SECONDS):
                return
            step = snap.step or run.current_step or run.phase
            cause = await self._unit_end(run.id)
            await self._finish(run.id, "failed", f"the unit {UNIT_PREFIX}{run.id} ended without a final status at step "
                                                 f"«{step}»: {cause}")
            return
        new_state = {"verify": "verifying"}.get(snap.step, "running") if run.phase == "execute" else "planned"
        if snap.step and (snap.step != run.current_step or new_state != run.state):
            await self.repo.update(run.id, self.clock.now(), state=new_state, current_step=snap.step)
            run = await self.repo.get(run.id) or run
        marker = (snap.events, run.state, run.message_id)
        if self._seen.get(run.id) != marker:
            self._seen[run.id] = marker
            if self.notifier is not None:
                try:
                    await self.notifier.progress(run, snap)
                except Exception as exc:
                    logger.warning("wizard run %d: progress message failed (%s: %s)", run.id, type(exc).__name__, exc)

    async def _on_finished(self, run: WizardRun, snap: StatusSnapshot) -> None:
        if run.phase == "plan":
            if snap.outcome == "planned" and not snap.plan_noop:
                if snap.plan_asks and await self.started_confirmed(run.id):
                    # Before the plan is ready: a restart in between must not carry it out.
                    await self.store.set_meta(CONFIRMED_META_KEY, "")
                await self.repo.update(
                    run.id, self.clock.now(), plan_ready=True, current_step="plan", summary=(snap.plan_text or "")[:3000]
                )
                await self.audit.write_best_effort(
                    actor_user_id=None,
                    action="wizard_plan_ready",
                    entity_type=AuditEntityType.WIZARD,
                    entity_id=run.id,
                    details={"mode": run.mode},
                )
                ready = await self.repo.get(run.id) or run
                if await self.started_confirmed(run.id):
                    await self._auto_confirm(ready)
                    return
                await self._show_plan(ready, snap)
                return
            if snap.outcome == "planned":
                await self._finish(run.id, "succeeded", snap.plan_text or "nothing to do")
                return
            await self._finish(run.id, "failed", snap.plan_text or snap.result_text or snap.finish_summary or snap.failed_step_text or "plan failed")
            return
        summary = snap.result_text or snap.finish_summary or snap.failed_step_text or ""
        if snap.counts is not None:
            summary = f"green={snap.counts['green']} yellow={snap.counts['yellow']} red={snap.counts['red']}"
        await self._finish(run.id, snap.outcome or "failed", summary)

    async def _show_plan(self, run: WizardRun, snap: StatusSnapshot) -> None:
        """The confirmation screen; retried on every pass until it reached the chat."""
        if self.notifier is None:
            return
        try:
            shown = await self.notifier.plan_ready(run, snap)
        except Exception as exc:
            logger.warning("wizard run %d: plan message failed (%s: %s)", run.id, type(exc).__name__, exc)
            shown = False
        if shown:
            self._plan_shown.add(run.id)

    def add_finish_listener(self, listener: Callable[[WizardRun], Awaitable[None]]) -> None:
        self._finish_listeners.append(listener)

    def add_tick_hook(self, hook: Callable[[], Awaitable[bool]]) -> None:
        self._tick_hooks.append(hook)

    def add_scheduler(self, hook: Callable[[], Awaitable[WizardRun | None]]) -> None:
        """*hook* may start a scheduled run when nothing else runs (:meth:`maybe_run_scheduled`)."""
        self._schedulers.append(hook)

    def add_startup_hook(self, hook: Callable[[], Awaitable[None]]) -> None:
        """Run once by :meth:`resume_on_startup` (the first setup resumes there)."""
        self._startup_hooks.append(hook)

    def register_after_success(self, mode_key: str, hook: AfterSuccess) -> None:
        get_mode(mode_key)
        self._after_success[mode_key] = hook

    def register_report_always(self, mode_key: str, predicate: Callable[[WizardRun], Awaitable[bool]]) -> None:
        """A scheduled run of *mode_key* is reported also when all is green, when *predicate*
        says so (the default: only a deviation or a failure speaks)."""
        get_mode(mode_key)
        self._report_always[mode_key] = predicate

    def register_scheduled_report(self, mode_key: str, hook: Callable[[WizardRun, StatusSnapshot], Awaitable[bool]]) -> None:
        """*hook* tells of every scheduled run of *mode_key* that ended, in place of the self-check's
        alert, and decides whether there is anything to tell (the packages: the level of their
        notices). False: not delivered — it is asked again on the next pass."""
        get_mode(mode_key)
        self._scheduled_reports[mode_key] = hook

    def register_after_finish(self, mode_key: str, hook: AfterSuccess) -> None:
        """*hook* runs for every ended run of *mode_key* (succeeded, rolled back, failed,
        cancelled) before its report; a line it returns goes into the report."""
        get_mode(mode_key)
        self._after_finish[mode_key] = hook

    async def _hook_lines(self, run: WizardRun) -> list[str]:
        """The lines of *run*'s after-success / after-finish hooks — run once per process."""
        cached = self._hook_notes.get(run.id)
        if cached is not None:
            return cached
        lines: list[str] = []
        hook = self._after_success.get(run.mode)
        if hook is not None and run.state == "succeeded":
            try:
                note = await hook(run)
            except Exception as exc:
                logger.warning("wizard run %d: after-success step failed (%s: %s)", run.id, type(exc).__name__, exc)
                note = None
            if note:
                lines.append(note)
        finish_hook = self._after_finish.get(run.mode)
        if finish_hook is not None:
            try:
                note = await finish_hook(run)
            except Exception as exc:
                logger.warning("wizard run %d: after-finish step failed (%s: %s)", run.id, type(exc).__name__, exc)
                note = None
            if note:
                lines.append(note)
        self._hook_notes[run.id] = lines
        return lines

    def _ended_just_now(self, run: WizardRun) -> bool:
        finished = _parse_iso(run.finished_at or "")
        return finished is not None and self._now() - finished < REPORT_RETRY_SOON

    async def _report(self, run: WizardRun) -> bool:
        """The run's report and what follows it; False: not delivered, a later pass tries again."""
        snap = await self.snapshot(run.id)
        snap.notes.extend(await self._hook_lines(run))
        delivered = True
        if self.notifier is not None:
            try:
                if run.origin == "scheduled" and run.mode in self._scheduled_reports:
                    delivered = await self._scheduled_reports[run.mode](run, snap)
                elif run.origin == "scheduled":
                    # The daily self-check speaks only when something deviates (a mode may
                    # say it speaks always: the report after a boot).
                    if snap.deviations or run.state != "succeeded" or await self._always(run):
                        delivered = await self.notifier.scheduled_alert(run, snap)
                else:
                    delivered = await self.notifier.finished(run, snap)
            except Exception as exc:
                logger.warning("wizard run %d: final report failed (%s: %s)", run.id, type(exc).__name__, exc)
                delivered = False
        if not delivered:
            finished = _parse_iso(run.finished_at or "")
            if finished is None or self._now() - finished < REPORT_GIVE_UP:
                return False
            logger.warning("wizard run %d: report undeliverable for %s — giving up", run.id, REPORT_GIVE_UP)
        await self.repo.mark_reported(run.id, self.clock.now())
        self._hook_notes.pop(run.id, None)
        for listener in self._finish_listeners:
            try:
                await listener(run)
            except Exception as exc:
                logger.warning("wizard run %d: a finish listener failed (%s: %s)", run.id, type(exc).__name__, exc)
        return True

    async def _always(self, run: WizardRun) -> bool:
        predicate = self._report_always.get(run.mode)
        if predicate is None:
            return False
        try:
            return await predicate(run)
        except Exception as exc:
            logger.warning("wizard run %d: report policy failed (%s: %s)", run.id, type(exc).__name__, exc)
            return True

    # ---------------------------------------------------------------- reading
    async def get(self, run_id: int) -> WizardRun:
        run = await self.repo.get(run_id)
        if run is None:
            raise NotFound("нет запуска", key="wizard_run_not_found")
        return run

    async def history(self, limit: int = 8, offset: int = 0) -> tuple[list[WizardRun], int]:
        return await self.repo.list_recent(limit, offset), await self.repo.count()

    async def active(self) -> WizardRun | None:
        return await self.repo.active()

    async def busy_with(self, mode_key: str) -> bool:
        """A run of *mode_key* is active, or ended and still owes its report (the bot
        restarted in between: its after-finish hook has not run yet)."""
        active = await self.repo.active()
        if active is not None and active.mode == mode_key:
            return True
        return any(run.mode == mode_key for run in await self.repo.unreported())

    async def log_document(self, actor_user_id: int, run_id: int) -> tuple[str, bytes]:
        run = await self.get(run_id)
        path = self.log_dir / f"{run.id}.log"
        try:
            data = await asyncio.to_thread(_read_tail, path, MAX_LOG_BYTES)
        except FileNotFoundError:
            raise WizardError("нет лога", key="wizard_log_missing") from None
        except OSError as exc:
            logger.warning("wizard run %d: log unreadable: %s", run.id, exc)
            raise WizardError("лог недоступен", key="wizard_log_missing") from exc
        await self.audit.write_best_effort(
            actor_user_id=actor_user_id,
            action="wizard_log_sent",
            entity_type=AuditEntityType.WIZARD,
            entity_id=run.id,
            details={"bytes": len(data)},
        )
        return f"wizard-{run.id}-{run.mode}.log", redact_text(data).encode("utf-8")

    async def artifact_document(self, run: WizardRun, name: str) -> tuple[str, bytes] | None:
        if not artifact_name_ok(name):
            return None
        path = self.artifact_path(run.id, name)
        try:
            data = await asyncio.to_thread(_read_tail, path, MAX_ARTIFACT_BYTES)
        except OSError:
            return None
        return f"wizard-{run.id}-{name}", redact_text(data).encode("utf-8")

    # ---------------------------------------------------------------- schedule
    async def daily_selfcheck_enabled(self) -> bool:
        return (await self.store.get_meta(SCHEDULE_META_KEY)) == "1"

    async def set_daily_selfcheck(self, actor_user_id: int, enabled: bool) -> None:
        await self.store.set_meta(SCHEDULE_META_KEY, "1" if enabled else "0")
        await self.audit.write_best_effort(
            actor_user_id=actor_user_id,
            action="wizard_schedule_changed",
            entity_type=AuditEntityType.WIZARD,
            entity_id="selfcheck",
            details={"daily": enabled},
        )

    async def maybe_run_scheduled(self) -> WizardRun | None:
        """The daily self-check, when it is switched on, due and nothing else runs — else
        a scheduler's run (the full backup)."""
        run = await self._scheduled_selfcheck()
        if run is not None:
            return run
        for hook in self._schedulers:
            try:
                run = await hook()
            except Exception as exc:
                logger.warning("Setup wizard: a scheduler failed (%s: %s)", type(exc).__name__, exc)
                continue
            if run is not None:
                return run
        return None

    async def _scheduled_selfcheck(self) -> WizardRun | None:
        if not await self.daily_selfcheck_enabled() or not self.installed():
            return None
        if await self.repo.active() is not None:
            return None
        last = await self.repo.last_scheduled("selfcheck")
        if last is not None:
            created = _parse_iso(last.created_at)
            if created is not None and self._now() - created < SCHEDULE_EVERY:
                return None
        try:
            return await self.start(None, "selfcheck", origin="scheduled")
        except WizardError as exc:
            logger.warning("Scheduled self-check not started: %s", exc)
            return None

    def mode(self, key: str) -> WizardMode:
        return get_mode(key)


def _read_tail(path: Path, limit: int) -> str:
    with path.open("rb") as fh:
        fh.seek(0, 2)
        size = fh.tell()
        fh.seek(max(0, size - limit))
        return fh.read().decode("utf-8", errors="replace")


async def wizard_loop(service: WizardService, *, active_interval: int = POLL_ACTIVE_SECONDS, idle_interval: int = POLL_IDLE_SECONDS) -> None:
    """Drive the active run often, look for the daily self-check rarely."""
    await service.resume_on_startup()
    while True:
        busy = False
        service.wake.clear()  # before the pass: what starts during it is looked at next
        try:
            busy = await service.poll_once()
            if not busy:
                started = await service.maybe_run_scheduled()
                busy = started is not None
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Setup wizard pass failed (%s: %s)", type(exc).__name__, exc)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(service.wake.wait(), active_interval if busy else idle_interval)

