"""What the servers do by the clock, and where two of those things meet (docs/timezone.md).

Pure: no I/O. The scheduled reboots of main and of every managed relay (services/relay_reboot.py)
against the maintenance window of the OS packages (services/packages.py): an upgrade that runs
while its server is due to reboot costs that server its reboot — the guard skips it, the next slot
is five days later. So a window that meets a reboot is not accepted, and the nearest one that does
not is offered.

Everything here is UTC: minutes of the day, as systemd's timers have them.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from models.dto import Relay
from services.relay_reboot import REBOOT_BASE_MIN, next_slot, reboot_status_of

DAY_MINUTES = 24 * 60
# How long a server is taken to be away for its reboot (shutdown, boot, the services).
REBOOT_TAKES_MIN = 15


@dataclass(frozen=True, slots=True)
class RebootSlot:
    """One server's scheduled reboot. *minutes*: of the UTC day — the time systemd has, and the
    one .env has when the next deploy will change it; () — none is known (*known*: False) or
    none is planned (no timer)."""

    name: str
    relay_id: int = 0
    minutes: tuple[int, ...] = ()
    # Others' traffic goes through it now (services/relay_topology.py carriers).
    carries: bool = False
    known: bool = True
    next_run: int | None = None


def minute_of(text: str | None) -> int | None:
    """«HH:MM» as a minute of the day; None when it is not that."""
    if not text or len(text) != 5 or text[2] != ":" or not (text[:2] + text[3:]).isdigit():
        return None
    hours, minutes = int(text[:2]), int(text[3:])
    return hours * 60 + minutes if hours < 24 and minutes < 60 else None


def relay_slot(relay: Relay, *, carries: bool = False) -> RebootSlot:
    status = reboot_status_of(relay.agent.last_status if relay.agent is not None else None)
    if status is None:
        return RebootSlot(relay.name, relay.id, carries=carries, known=False)
    times = (minute_of(status.calendar) if status.installed else None, minute_of(status.time))
    return RebootSlot(relay.name, relay.id, tuple(dict.fromkeys(m for m in times if m is not None)), carries,
                      next_run=status.next_run)


def reboot_schedule(relays: Iterable[Relay], now: datetime, carrying: Collection[int] = ()) -> tuple[RebootSlot, ...]:
    """main first, then the relays as they reboot; those without a known time last."""
    main = RebootSlot("main", minutes=(REBOOT_BASE_MIN,), next_run=int(next_slot(0, now).timestamp()))
    slots = [relay_slot(relay, carries=relay.id in carrying) for relay in relays]
    return (main, *sorted(slots, key=lambda s: (not s.minutes, s.minutes, s.relay_id)))


def _meets(start: int, length: int, minute: int) -> bool:
    return (minute - start) % DAY_MINUTES < length or (start - minute) % DAY_MINUTES < REBOOT_TAKES_MIN


def window_conflicts(start_hour: int, hours: int, slots: Iterable[RebootSlot]) -> tuple[RebootSlot, ...]:
    """The servers whose reboot falls into the window (or is still going on when it opens)."""
    return tuple(s for s in slots if any(_meets(start_hour * 60, hours * 60, m) for m in s.minutes))


def nearest_free(start_hour: int, hours: int, slots: Sequence[RebootSlot]) -> int | None:
    """The start nearest to *start_hour* of a window as long that meets no reboot — a later one
    before an earlier one as near; None: there is none."""
    for shift in range(13):
        for start in ((start_hour + shift) % 24, (start_hour - shift) % 24):
            if not window_conflicts(start, hours, slots):
                return start
    return None


@dataclass(frozen=True, slots=True)
class DailyTimer:
    """A systemd timer of main that runs each day: from *minute* (UTC), within *spread* minutes."""

    key: str
    minute: int
    spread: int


# deploy/host/systemd/*.timer, deploy/vpn-bot-ip2asn.timer: OnCalendar=daily is the HOST's midnight,
# RandomizedDelaySec the spread (pinned by tests/test_schedule.py).
DAILY_TIMERS: tuple[tuple[str, int], ...] = (("host_check", 30), ("pkg_check", 120), ("ip2asn", 60))


def daily_timers(host_offset: timedelta | None) -> tuple[DailyTimer, ...]:
    """The daily checks of main; *host_offset*: the host's own zone (the bot runs on main)."""
    midnight = -int((host_offset or timedelta()).total_seconds()) // 60 % DAY_MINUTES
    return tuple(DailyTimer(key, midnight, spread) for key, spread in DAILY_TIMERS)
