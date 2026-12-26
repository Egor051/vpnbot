"""What the bot says of the OS packages by itself, and when (docs/packages.md#notifications).

THE one way out of the section: whatever services/packages.py and services/package_security.py have to
tell goes through :class:`PackagesNotices`, which asks :func:`route` first — the level the admin chose
(«🔔 Уведомления») against what the kind of the notice weighs (:data:`KINDS`):

* ``all`` — everything, at once;
* ``daily`` — the important at once, the rest in one message a day about every server, in the morning
  of the display zone, and only when something changed;
* ``important`` (the default) — what needs somebody: a run that failed or whose end is unknown, traffic
  that stopped, a reboot that was skipped or is blocked, security updates that go back to Ubuntu;
* ``off`` — nothing.

The level has nothing to do with what is installed (the mode) nor with who installs the security
updates. A run an admin started is no notice: it always reports into its own message.

What a level kept quiet counts as shown: nothing old comes in a pack when a louder one is chosen. The
state itself is on the packages screen, with what went wrong last (:meth:`PackagesNotices.troubles`).

Two sorts of news. A STATE (a set of updates, a required reboot …) stands on its host, and what was told
of it is a mark in ``packages_notice``: undelivered — no mark, and the next pass tells it. An EVENT
(:class:`PackagesEvent`: a run ended) happens once: one nobody received is kept, bounded, in
``packages_told`` until it is delivered. So is what waits for the daily message.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, fields, replace
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any

from models.dto import WizardRun
from services.package_security import reminder_due
from utils.display_time import zone

if TYPE_CHECKING:
    from services.packages import HostPackages, PackagesService, PackagesSettings
    from services.wizard import StatusSnapshot

logger = logging.getLogger(__name__)

# {"<host>:<kind>": mark}: the states already told.
META_NOTICE = "packages_notice"
# The day of the last daily message, the events that wait for it or were not delivered, what went
# wrong last on each host, the hosts whose new list is of the bot's own run.
META_TOLD = "packages_told"

LEVELS = ("all", "daily", "important", "off")
DEFAULT_LEVEL = "important"
IMPORTANT, ORDINARY = "important", "ordinary"
# EVERY kind of notice of the section, and what it weighs.
KINDS: Mapping[str, str] = {
    # a run the bot started itself (or, unknown: whose end nobody could say)
    "failed": IMPORTANT, "unknown": IMPORTANT, "traffic": IMPORTANT, "corrected": IMPORTANT,
    "installed": ORDINARY, "warnings": ORDINARY,
    # the hosts' states
    "reboot_skipped": IMPORTANT, "reboot_blocked": IMPORTANT, "security_back": IMPORTANT, "security_due": IMPORTANT,
    "updates": ORDINARY, "reboot": ORDINARY,
    # a relay (or main) has the choice of who installs the security updates at last
    "security_moved": ORDINARY,
}
NOW, DIGEST, SKIP = "now", "digest", "skip"

# The daily message goes out from this hour on, in the display zone.
DIGEST_HOUR = 9
# The reasons a skipped scheduled reboot is told for: somebody has to finish the packages. (One
# skipped for the kernel is «blocked», one while an upgrade runs simply comes later.)
SKIP_TOLD = ("interrupted", "dpkg_audit")
# A mark that is dropped when its state is over: the next one is news again.
PASSING = ("reboot", "reboot_blocked")
MARK_KEYS = {"reboot_skipped": "reboot_skip"}
# The first check this long after the start of a run of ours shows what the run left.
OWN_RUN_SECONDS = 6 * 3600
UNDELIVERED_SECONDS = 7 * 86400
MAX_HOSTS = 64
MAX_EVENTS = 64
MAX_UNDELIVERED = 16
MAX_ITEMS = 400
MAX_CHARS = 500


# ── what is told ─────────────────────────────────────────────────────────────
@dataclass(frozen=True, slots=True)
class PackagesNotice:
    """A state of *host*: ``updates`` — a new set; ``reboot`` — one is required (and why);
    ``reboot_blocked`` — the next kernel has no amneziawg; ``reboot_skipped`` — a scheduled one did not
    happen: the packages must be finished first; ``security_back`` — the host's own guard gave the
    security updates back to Ubuntu; ``security_due`` — it soon will."""

    kind: str
    host: HostPackages
    settings: PackagesSettings


@dataclass(frozen=True, slots=True)
class RelayRunReport:
    """A relay's upgrade for the bot layer: ``progress`` (the run.json so far — {}: nothing is
    known of it yet; *stopped*: no report follows, whoever started it says why), ``done``
    (finished, *run* is its verdict), ``refused`` (did not start: *reason*, *error*),
    ``lost`` (never confirmed / never ended: *outcome*), ``corrected`` (*message_id* is a
    ``done`` report that was wrong: *run* is the verdict that came after it), ``traffic`` (the
    run is over and clients' traffic no longer passes: the queue stopped). A ``lost`` one
    is *waiting* while its relay's state is unknown — watched on, the queue held — and
    *stopped* when that was given up: the *remaining* relays were not started. *last_here*:
    no other relay of the queue shows its progress in *message_id*. *chat_id* None: the bot
    started the run itself — it is told as a :class:`PackagesEvent`."""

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
    last_here: bool = False
    # The last relay is done, and main has something for the same scope: it is the last of all.
    main_next: bool = False


@dataclass(frozen=True, slots=True)
class PackagesEvent:
    """Something that happened once on *name* (*relay_id* None: main): the end of a run the bot started
    itself — a relay's *report*, or main's wizard run *main* (its notes and items with it) — with
    *count* packages installed (``warnings``: remarks), or ``security_moved``: *owner* installs the
    security updates there now. *late*: it could not be delivered at the time, *at*."""

    kind: str
    at: int
    name: str
    relay_id: int | None = None
    count: int = 0
    owner: str = ""
    report: RelayRunReport | None = None
    main: tuple[WizardRun, StatusSnapshot] | None = None
    late: bool = False

    @property
    def key(self) -> str:
        return host_key(self.relay_id)


@dataclass(frozen=True, slots=True)
class DigestHost:
    """A server in the daily message: a new set of *updates*, a *reboot* that is required since then,
    and what happened. *host* None: nothing is known of it any more but its *events*."""

    name: str
    host: HostPackages | None
    updates: bool = False
    reboot: bool = False
    events: tuple[PackagesEvent, ...] = ()


@dataclass(frozen=True, slots=True)
class PackagesDigest:
    """The daily message: every server that changed, and the names of the others."""

    settings: PackagesSettings
    hosts: tuple[DigestHost, ...]
    same: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Trouble:
    """How the last run on a host ended, when it did not end well (``failed``, ``unknown``,
    ``traffic``)."""

    kind: str
    at: int


Told = PackagesNotice | PackagesEvent | PackagesDigest


def host_key(relay_id: int | None) -> str:
    return "main" if relay_id is None else f"relay:{relay_id}"


def route(level: str, kind: str) -> str:
    """What becomes of a notice of *kind* at *level*. A kind without a weight is a bug: it raises."""
    if kind not in KINDS:
        raise ValueError(f"a packages notice of an unknown kind: {kind!r} (KINDS says what each one weighs)")
    if level == "off":
        return SKIP
    if level == "all" or KINDS[kind] == IMPORTANT:
        return NOW
    return DIGEST if level == "daily" else SKIP


def run_kind(report: RelayRunReport) -> str:
    """The notice a finished run of a relay is."""
    if report.kind in ("traffic", "corrected"):
        return report.kind
    if report.kind == "lost":
        return "unknown"
    return "installed" if report.kind == "done" and report.run.get("state") in ("ok", "noop") else "failed"


def standing(host: HostPackages, now: float) -> dict[str, str]:
    """The states of *host* there is something to say of: kind → its mark (a new mark is news)."""
    guard = host.guard
    marks = {
        "reboot_skipped": str(host.reboot_skip_at) if host.reboot_skip_at is not None and set(host.reboot_skip) & set(SKIP_TOLD) else "",
        "security_back": str(guard.restored_at) if guard is not None and guard.restored_at else "",
        "security_due": str(guard.due_at) if guard is not None and reminder_due(host, now) else "",
        "reboot_blocked": "yes" if host.reboot_blocked else "",
        "updates": host.digest if host.total > 0 else "",
        # Blocked: said by that notice; it is news once the reboot is possible.
        "reboot": (",".join(host.reboot_reasons) or "yes") if host.reboot_required and not host.reboot_blocked else "",
    }
    return {kind: mark for kind, mark in marks.items() if mark}


def _over(host: HostPackages, kind: str) -> bool:
    return not (host.reboot_required if kind == "reboot" else host.reboot_blocked)


def _mark_key(host: HostPackages, kind: str) -> str:
    return f"{host.key}:{MARK_KEYS.get(kind, kind)}"


# ── what is kept ─────────────────────────────────────────────────────────────
@dataclass(slots=True)
class _Kept:
    """:data:`META_TOLD`."""

    day: str = ""
    events: list[dict[str, Any]] = field(default_factory=list)
    undelivered: list[dict[str, Any]] = field(default_factory=list)
    troubles: dict[str, dict[str, Any]] = field(default_factory=dict)
    installed: dict[str, int] = field(default_factory=dict)

    def as_json(self) -> str:
        while len(self.undelivered) > MAX_UNDELIVERED:
            # The oldest ordinary one goes first.
            spare = next((i for i, one in enumerate(self.undelivered) if KINDS.get(str(one.get("kind"))) == ORDINARY), 0)
            del self.undelivered[spare]
        return json.dumps({
            "day": self.day, "events": self.events[-MAX_EVENTS:], "undelivered": self.undelivered,
            "troubles": dict(list(self.troubles.items())[-MAX_HOSTS:]),
            "installed": dict(list(self.installed.items())[-MAX_HOSTS:])}, sort_keys=True)


def _number(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _dicts(value: object, limit: int) -> list[dict[str, Any]]:
    return [one for one in value[-limit:] if isinstance(one, dict)] if isinstance(value, list) else []


def _object(raw: str | None) -> dict[str, Any]:
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        data = {}
    return data if isinstance(data, dict) else {}


def _read_kept(raw: str | None) -> _Kept:
    """The stored state; whatever is damaged in it is left out."""
    data = _object(raw)
    troubles, installed = data.get("troubles"), data.get("installed")
    return _Kept(
        day=str(data.get("day") or "")[:10], events=_dicts(data.get("events"), MAX_EVENTS),
        undelivered=_dicts(data.get("undelivered"), MAX_UNDELIVERED),
        troubles={str(k): v for k, v in troubles.items() if isinstance(v, dict)} if isinstance(troubles, dict) else {},
        installed={str(k): _number(v) for k, v in installed.items() if _number(v)} if isinstance(installed, dict) else {})


def _bounded(value: object, depth: int = 0) -> Any:
    """A relay's run.json, cut to what may be stored."""
    if isinstance(value, str):
        return value[:MAX_CHARS]
    if value is None or isinstance(value, bool | int | float):
        return value
    if depth < 4 and isinstance(value, Mapping):
        return {str(k)[:64]: _bounded(v, depth + 1) for k, v in list(value.items())[:MAX_ITEMS]}
    if depth < 4 and isinstance(value, list | tuple):
        return [_bounded(v, depth + 1) for v in value[:MAX_ITEMS]]
    return None


def event_json(event: PackagesEvent) -> dict[str, Any]:
    """*event* as it is stored (without main's run: the wizard keeps that one)."""
    data: dict[str, Any] = {"kind": event.kind, "at": event.at, "name": event.name, "relay_id": event.relay_id,
                            "count": event.count, "owner": event.owner}
    if event.report is not None:
        data["report"] = {f.name: _bounded(getattr(event.report, f.name)) for f in fields(event.report)}
    return data


def _read_report(data: Mapping[str, Any]) -> RelayRunReport | None:
    def number(name: str) -> int | None:
        value = data.get(name)
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    relay_id = number("relay_id")
    if relay_id is None or data.get("kind") not in ("done", "refused", "lost", "corrected", "traffic"):
        return None
    run = data.get("run")
    return RelayRunReport(
        kind=str(data["kind"]), relay_id=relay_id, relay=str(data.get("relay") or f"#{relay_id}"),
        scope=str(data.get("scope") or "security"), chat_id=number("chat_id"), message_id=number("message_id"),
        run=run if isinstance(run, dict) else {}, reason=str(data.get("reason") or ""), error=str(data.get("error") or ""),
        outcome=str(data.get("outcome") or ""), remaining=_number(data.get("remaining")), waiting=data.get("waiting") is True,
        stopped=data.get("stopped") is True, last_here=data.get("last_here") is True, main_next=data.get("main_next") is True)


def read_event(data: Mapping[str, Any]) -> PackagesEvent | None:
    """A stored event; None: damaged, or of a kind this version does not know."""
    kind, relay_id, stored = data.get("kind"), data.get("relay_id"), data.get("report")
    if kind not in KINDS:
        return None
    report = _read_report(stored) if isinstance(stored, dict) else None
    if stored is not None and report is None:
        return None
    return PackagesEvent(
        kind=str(kind), at=_number(data.get("at")), name=str(data.get("name") or "?")[:64],
        relay_id=relay_id if isinstance(relay_id, int) and not isinstance(relay_id, bool) else None,
        count=_number(data.get("count")), owner=str(data.get("owner") or "")[:16], report=report)


class PackagesNotices:
    """The notices of a :class:`services.packages.PackagesService`."""

    def __init__(self, packages: PackagesService) -> None:
        self.packages = packages
        # The runs' reports, the pass and the level's button change the kept state.
        self._lock = asyncio.Lock()

    # ── the store ────────────────────────────────────────────────────────────
    async def _kept(self) -> _Kept:
        return _read_kept(await self.packages.store.get_meta(META_TOLD))

    async def _change(self, change: Callable[[_Kept], object]) -> None:
        async with self._lock:
            raw = await self.packages.store.get_meta(META_TOLD)
            kept = _read_kept(raw)
            change(kept)
            if (new := kept.as_json()) != raw:
                await self.packages.store.set_meta(META_TOLD, new)

    async def _marks(self) -> dict[str, str]:
        return {str(k): str(v) for k, v in _object(await self.packages.store.get_meta(META_NOTICE)).items()}

    async def _mark(self, marks: Mapping[str, str | None]) -> None:
        """These states are told now (None: forgotten)."""
        if not marks:
            return
        async with self._lock:
            told = await self._marks()
            for key, mark in marks.items():
                told.pop(key, None)
                if mark is not None:
                    told[key] = mark
            await self.packages.store.set_meta(META_NOTICE, json.dumps(dict(list(told.items())[-MAX_HOSTS * len(KINDS):])))

    # ── THE way out ──────────────────────────────────────────────────────────
    async def _send(self, told: Told) -> bool:
        """One message to the superadmins; False when none of them got it (bot/app.py's notify raises).
        Nothing else in the section sends by itself (tests/test_packages_notices.py)."""
        assert self.packages.notify is not None
        try:
            await self.packages.notify(told)
        except Exception:
            what = "the daily message" if isinstance(told, PackagesDigest) else f"{told.kind} of {told.host.key if isinstance(told, PackagesNotice) else told.key}"
            logger.warning("The packages notice (%s) was not delivered", what, exc_info=True)
            return False
        return True

    async def tell(self, event: PackagesEvent) -> bool:
        """*event*, as the level says: now, in the daily message, or not at all. False: nobody got it
        now — it is kept and goes with a later pass (main's run: the wizard brings it again)."""
        way = route((await self.packages.settings()).notices, event.kind)
        if way == SKIP or self.packages.notify is None:
            return True
        if way == DIGEST:
            await self._change(lambda kept: kept.events.append(event_json(event)))
            return True
        if await self._send(event):
            return True
        if event.main is None and not event.late:
            await self._change(lambda kept: kept.undelivered.append(event_json(event)))
        return False

    async def report(self, report: RelayRunReport) -> tuple[int, int] | None:
        """A relay's run for its reader; where the report was shown. A run an admin started
        reports into its own chat at every level."""
        if report.kind == "progress":
            return (await self._show(report))[0] if report.chat_id is not None else None
        kind, now = run_kind(report), int(self.packages.clock())
        well = report.kind in ("done", "corrected") and report.run.get("state") in ("ok", "noop")
        await self.ended(report.relay_id, now, "" if well else "failed" if kind == "corrected" else kind)
        installed = report.run.get("installed")
        event = PackagesEvent(kind, now, report.relay, report.relay_id, report=report,
                              count=len(installed) if isinstance(installed, list) else 0)
        if report.chat_id is None:
            await self.tell(event)
            return None
        shown, delivered = await self._show(report)
        if not delivered:
            await self._change(lambda kept: kept.undelivered.append(event_json(event)))
        return shown

    async def _show(self, report: RelayRunReport) -> tuple[tuple[int, int] | None, bool]:
        if self.packages.report is None:
            return None, True
        try:
            return await self.packages.report(report), True
        except Exception:
            logger.exception("The packages report of relay %s failed", report.relay)
        return None, False

    # ── the pass ─────────────────────────────────────────────────────────────
    async def run(self, settings: PackagesSettings, hosts: Sequence[HostPackages]) -> None:
        """Every pass of the packages loop."""
        if self.packages.notify is None:
            return
        await self._undelivered()
        await self._own_runs(hosts)
        await self._states(hosts)
        if settings.notices == "daily":
            await self._digest(settings, hosts)

    async def _undelivered(self) -> None:
        for data in (await self._kept()).undelivered:
            event = read_event(data)
            if event is not None and self.packages.clock() - event.at < UNDELIVERED_SECONDS:
                if event.report is not None and event.report.chat_id is not None:
                    _shown, gone = await self._show(event.report)
                else:
                    gone = await self.tell(replace(event, late=True))
                if not gone:
                    continue
            await self._drop(data)

    async def _drop(self, done: dict[str, Any]) -> None:
        def drop(kept: _Kept) -> None:
            if done in kept.undelivered:
                kept.undelivered.remove(done)

        await self._change(drop)

    async def _own_runs(self, hosts: Sequence[HostPackages]) -> None:
        """The list a run of ours left is not news: the first check since the run began is it."""
        runs = (await self._kept()).installed
        for host in hosts:
            started = runs.get(host.key)
            if started is None:
                continue
            seen = host.checked_at is not None and host.checked_at >= started
            if seen and host.digest:
                await self._mark({_mark_key(host, "updates"): host.digest})
            if seen or self.packages.clock() - started > OWN_RUN_SECONDS:
                await self.idle(host.relay_id)

    async def _states(self, hosts: Sequence[HostPackages]) -> None:
        for host in hosts:
            # Read for each server: the level may change while the ones before are being told of.
            settings, told = await self.packages.settings(), await self._marks()
            now = standing(host, self.packages.clock())
            quiet: dict[str, str | None] = {
                key: None for kind in PASSING if _over(host, kind) and (key := _mark_key(host, kind)) in told}
            for kind, mark in now.items():
                key = _mark_key(host, kind)
                way = route(settings.notices, kind)
                if told.get(key) == mark or way == DIGEST:
                    continue
                if way == SKIP:
                    quiet[key] = mark
                elif await self._send(PackagesNotice(kind, host, settings)):
                    await self._mark({key: mark})
            await self._mark(quiet)

    def _today(self) -> tuple[str, bool]:
        """The day in the display zone, and whether the time of its daily message has come."""
        local = datetime.fromtimestamp(self.packages.clock(), UTC).astimezone(zone().tz)
        return local.date().isoformat(), local.hour >= DIGEST_HOUR

    def _said(self, day: str, today: str) -> bool:
        """The message of *today* went out on *day*: the same one, or the next — the zone moved west.
        Anything else (damaged, a clock that ran ahead) is no answer."""
        try:
            return 0 <= (date.fromisoformat(day) - date.fromisoformat(today)).days <= 1
        except ValueError:
            return False

    async def _digest(self, settings: PackagesSettings, hosts: Sequence[HostPackages]) -> None:
        kept = await self._kept()
        today, due = self._today()
        if not due or self._said(kept.day, today):
            return
        told = await self._marks()
        events = [event for data in kept.events if (event := read_event(data)) is not None]
        marks: dict[str, str | None] = {}
        lines, same = [], []
        for host in hosts:
            news = {kind: mark for kind, mark in standing(host, self.packages.clock()).items()
                    if route(settings.notices, kind) == DIGEST and told.get(_mark_key(host, kind)) != mark}
            marks |= {_mark_key(host, kind): mark for kind, mark in news.items()}
            own = tuple(event for event in events if event.key == host.key)
            if news or own:
                lines.append(DigestHost(host.host, host, "updates" in news, "reboot" in news, own))
            else:
                same.append(host.host)
        known = {host.key for host in hosts}
        for key in dict.fromkeys(event.key for event in events if event.key not in known):
            own = tuple(event for event in events if event.key == key)
            lines.append(DigestHost(own[-1].name, None, events=own))
        if lines and not await self._send(PackagesDigest(settings, tuple(lines), tuple(same))):
            return
        await self._mark(marks)

        def over(now: _Kept) -> None:
            now.day = today
            now.events = [one for one in now.events if one not in kept.events]

        await self._change(over)

    # ── the level ────────────────────────────────────────────────────────────
    async def silence(self, before: str, hosts: Sequence[HostPackages]) -> None:
        """The level changes from *before*: what it kept quiet, or for the daily message, is shown."""
        now = self.packages.clock()
        await self._mark({_mark_key(host, kind): mark for host in hosts for kind, mark in standing(host, now).items()
                          if route(before, kind) != NOW})
        today, due = self._today()

        def forget(kept: _Kept) -> None:
            kept.events.clear()
            if due:
                kept.day = today  # the next daily message is tomorrow's

        await self._change(forget)

    # ── how the runs ended, for the screen ───────────────────────────────────
    async def began(self, relay_id: int | None, started_at: int) -> None:
        """A run of ours on the host: the list it leaves is not told."""
        await self._change(lambda kept: kept.installed.update({host_key(relay_id): started_at}))

    async def idle(self, relay_id: int | None) -> None:
        """No run of ours to wait for: its list was seen, or it had nothing to install."""
        await self._change(lambda kept: kept.installed.pop(host_key(relay_id), None))

    async def ended(self, relay_id: int | None, at: int, trouble: str) -> None:
        """How it ended ("": well)."""
        key = host_key(relay_id)

        def note(kept: _Kept) -> None:
            kept.troubles.pop(key, None)
            if trouble:
                kept.troubles[key] = {"kind": trouble, "at": at}

        await self._change(note)

    async def troubles(self, hosts: Sequence[HostPackages]) -> dict[str, Trouble]:
        """The hosts whose last run did not end well — until the next one does, or a later check
        finds nothing left to install there."""
        kept = (await self._kept()).troubles
        out = {}
        for host in hosts:
            one = kept.get(host.key)
            if one is None or one.get("kind") not in ("failed", "unknown", "traffic"):
                continue
            at = _number(one.get("at"))
            if host.ok and host.total == 0 and not host.repair and (host.checked_at or 0) > at:
                continue
            out[host.key] = Trouble(str(one["kind"]), at)
        return out

