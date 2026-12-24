"""The relays' slots of the scheduled reboot (docs/relay.md «Scheduled reboot»).

Main reboots on days 5, 10, 15, 20, 25, 30 at 01:00 UTC (deploy/host/systemd/
even-day-reboot.timer). A relay runs the same timer, moved by RELAY_REBOOT_OFFSET_MIN of
its .env — minutes after 01:00, 0..REBOOT_OFFSET_MAX, absent = REBOOT_OFFSET_DEFAULT
(scripts/vpn-relay-reboot; the agent's ``reboot-offset-set``, agent 11). The bot's own
proposal (:func:`reboot_slots`): REBOOT_STEP minutes times the relay's place — the edges by
id, the hub last — so main, the hub and the edges never reboot at once.

Pure: no I/O. The agent's facts arrive as ``status["reboot"]`` (:func:`reboot_status_of`).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from i18n import t
from models.dto import Relay
from services.errors import InvalidOperation
from utils.display_time import DAY_TIME, clock, when, zone, zone_label

# == scripts/vpn-relay-reboot (DAYS, BASE_MINUTES, DEFAULT_OFFSET, MAX_OFFSET); pinned by
# tests/test_relay_reboot.py.
REBOOT_DAYS = (5, 10, 15, 20, 25, 30)
REBOOT_BASE_MIN = 60
REBOOT_OFFSET_DEFAULT = 30
REBOOT_OFFSET_MAX = 360
REBOOT_STEP = 30
_OFFSET_RE = re.compile(r"(?:0|[1-9][0-9]{0,2})")


def slot_time(offset: int) -> str:
    """The time of day (UTC, ``HH:MM``) of a relay rebooting *offset* minutes after main."""
    minutes = REBOOT_BASE_MIN + offset
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def parse_offset(text: str) -> int:
    """What a superadmin typed: minutes after 01:00 UTC, 0..REBOOT_OFFSET_MAX."""
    value = text.strip()
    if not _OFFSET_RE.fullmatch(value) or int(value) > REBOOT_OFFSET_MAX:
        raise InvalidOperation(
            "сдвиг перезагрузки: минуты 0..360", key="relay_reboot_bad_offset",
            params={"value": value[:20], "max": REBOOT_OFFSET_MAX},
        )
    return int(value)


def reboot_slots(relays: Iterable[Relay]) -> dict[int, int]:
    """{relay id: its offset}: REBOOT_STEP times its place — the edges by id, then the hub(s).

    More relays than REBOOT_OFFSET_MAX // REBOOT_STEP share the six hours evenly (a
    smaller step) instead of piling up on the last slot."""
    ordered = [r.id for r in sorted(relays, key=lambda r: (r.is_hub, r.id))]
    step = reboot_step(len(ordered))
    return {relay_id: step * (place + 1) for place, relay_id in enumerate(ordered)}


def reboot_step(count: int) -> int:
    """The minutes between two places of the order for *count* relays."""
    return REBOOT_STEP if count <= REBOOT_OFFSET_MAX // REBOOT_STEP else max(1, REBOOT_OFFSET_MAX // count)


def pairing_slot(relays: Iterable[Relay], new_id: int, taken: Iterable[int]) -> int:
    """The new relay's slot at its pairing: its place's from :func:`reboot_slots`, unless
    another relay reboots then already — a relay removed since the others were set moves
    the places, not their timers — then the earliest slot of the order nobody has.

    *taken*: the offsets the OTHER edges run now (as their agents last said). A hub's own
    place counts as taken too: the pairing moves the hub there or later (:func:`hub_slots`)."""
    relays = list(relays)
    slots = reboot_slots(relays)
    busy = set(taken) | {slots[r.id] for r in relays if r.is_hub and r.id != new_id}
    own = slots[new_id]
    if own not in busy:
        return own
    free = [value for value in sorted(slots.values()) if value not in busy]
    # Every slot taken (offsets set by hand): the place's own, as `auto` would give.
    return free[0] if free else own


def hub_slots(relays: Iterable[Relay], slots: Mapping[int, int], edge_offsets: Iterable[int]) -> dict[int, int]:
    """{hub id: its slot} at a pairing: its place's from *slots*, unless an edge runs at or
    after it — a removed edge moves the places, not the other edges' timers — then a step
    after the latest edge (hubs by id, each a step after the one before; 360 at most).

    *edge_offsets*: what the edges run once the pairing is done (the new edge's slot
    included), as their agents last said."""
    relays = list(relays)
    hubs = sorted((r for r in relays if r.is_hub), key=lambda r: r.id)
    step = reboot_step(len(relays))
    before = max(edge_offsets, default=0)
    placed: dict[int, int] = {}
    for hub in hubs:
        placed[hub.id] = min(max(slots[hub.id], before + step), REBOOT_OFFSET_MAX)
        before = placed[hub.id]
    return placed


def next_slot(offset: int, now: datetime) -> datetime:
    """The next run of a timer at *offset* (UTC), from *now* — when the agent has no ``next``."""
    now = now.astimezone(UTC)
    minutes = REBOOT_BASE_MIN + offset
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    for _ in range(64):
        if day.day in REBOOT_DAYS:
            at = day + timedelta(minutes=minutes)
            if at > now:
                return at
        day += timedelta(days=1)
    raise AssertionError("no reboot day within 64 days")  # every month has day 5


@dataclass(frozen=True, slots=True)
class RebootStatus:
    """``status["reboot"]`` of an agent 11+ (scripts/vpn-relay-agent: reboot_facts)."""

    # None: RELAY_REBOOT_OFFSET_MIN is not 0..360 (source "invalid": a deploy stops on it).
    offset_min: int | None
    # env | default | invalid
    source: str
    # .env's slot, HH:MM UTC (None with an invalid value)
    time: str | None
    # systemd's view of even-day-reboot.timer
    timer_load: str
    timer_enabled: str
    timer_active: str
    # the time of day systemd schedules ("" when it shows none)
    calendar: str
    # the next run, unix seconds (None: systemd said none)
    next_run: int | None
    guard: bool

    @property
    def installed(self) -> bool:
        return self.timer_load == "loaded"

    @property
    def running(self) -> bool:
        return self.timer_enabled == "enabled" and self.timer_active == "active"

    @property
    def pending(self) -> bool:
        """.env says another time than systemd schedules: the next update applies it."""
        return self.installed and self.time is not None and self.calendar not in ("", self.time)


def _text(value: Any, limit: int = 32) -> str:
    return value[:limit] if isinstance(value, str) else ""


def reboot_status_of(status: Mapping[str, Any] | None) -> RebootStatus | None:
    """The reboot facts of a status answer; None from an agent before 11 (or garbage)."""
    raw = (status or {}).get("reboot")
    if not isinstance(raw, Mapping):
        return None
    offset = raw.get("offset_min")
    timer = raw.get("timer")
    timer = timer if isinstance(timer, Mapping) else {}
    next_run = timer.get("next")
    when = raw.get("time")
    return RebootStatus(
        offset_min=offset if isinstance(offset, int) and not isinstance(offset, bool)
        and 0 <= offset <= REBOOT_OFFSET_MAX else None,
        source=_text(raw.get("source"), 16) or "invalid",
        time=when if isinstance(when, str) and re.fullmatch(r"[0-9]{2}:[0-9]{2}", when) else None,
        timer_load=_text(timer.get("load")),
        timer_enabled=_text(timer.get("enabled")),
        timer_active=_text(timer.get("active")),
        calendar=_text(timer.get("calendar"), 5),
        next_run=next_run if isinstance(next_run, int) and not isinstance(next_run, bool) and next_run > 0 else None,
        guard=raw.get("guard") is True,
    )


def format_next(next_run: int | None) -> str | None:
    if next_run is None:
        return None
    return when(next_run, DAY_TIME, utc=True)


# ── the slots in words (the display zone, docs/timezone.md) ──────────────────
def _day_before(offset: int) -> bool:
    """West of UTC the reboot's local day is the one before (01:00 UTC on the 5th is the 4th)."""
    at = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(minutes=REBOOT_BASE_MIN + offset)
    return at.astimezone(zone().tz).date() < at.date()


def reboot_clock(offset: int, *, utc: bool = True) -> str:
    """The time of a scheduled reboot *offset* minutes after main's."""
    return clock(REBOOT_BASE_MIN + offset, utc=utc)


def reboot_days(offset: int) -> str:
    """The days of the month, or the evenings before them where it is still the day before."""
    return t("reboot_days_before" if _day_before(offset) else "reboot_days")


def server_restart_when() -> str:
    """For the users: when the main server restarts."""
    return t("server_restart_when_before" if _day_before(0) else "server_restart_when",
             time=clock(REBOOT_BASE_MIN, label=False), zone=zone_label())
