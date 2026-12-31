"""The one way the bot shows a time to a person, and reads one a person typed.

Everything is stored and computed in UTC (the database, the relays, systemd's timers). The zone
people see is ONE setting of the bot («🕒 Часовой пояс», services/display_zone.py, docs/timezone.md):
UTC+3 unless a superadmin chose another offset or an IANA zone. :func:`when` renders a moment in
it, :func:`clock` and :func:`clock_range` a time of day that repeats, :func:`parse_local` reads.

An offset is the same all year; an IANA zone follows its own summer time, and the label
(``UTC+2``, ``MSK``) is the offset at the moment shown.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

from i18n import t

DEFAULT_ZONE = "UTC+3"

# What :func:`when` can show (strftime).
DATETIME = "%d.%m.%Y %H:%M"
DATETIME_S = "%d.%m.%Y %H:%M:%S"
DATE = "%d.%m.%Y"
DAY_TIME = "%d.%m %H:%M"
TIME = "%H:%M"
TIME_S = "%H:%M:%S"

DAY_MINUTES = 24 * 60
MSK_OFFSET = timedelta(hours=3)
# The offsets in use on Earth.
MIN_OFFSET, MAX_OFFSET = -12 * 60, 14 * 60
_OFFSET_RE = re.compile(r"(?:UTC|GMT)?\s*([+\-\u2212\u2013])\s*(\d{1,2})(?::?(\d{2}))?", re.IGNORECASE)
_IANA_RE = re.compile(r"[A-Za-z][A-Za-z0-9_+\-]{1,30}(?:/[A-Za-z0-9_+\-]{1,30}){1,2}")


@dataclass(frozen=True, slots=True)
class Zone:
    """*key*: what is stored — ``UTC``, ``UTC+3``, ``UTC-3:30`` or an IANA name."""

    key: str
    tz: tzinfo

    @property
    def fixed(self) -> bool:
        return isinstance(self.tz, timezone)


def _offset_text(minutes: int) -> str:
    if not minutes:
        return "UTC"
    hours, rest = divmod(abs(minutes), 60)
    return f"UTC{'-' if minutes < 0 else '+'}{hours}" + (f":{rest:02d}" if rest else "")


def offset_zone(minutes: int) -> Zone:
    """A fixed offset; ValueError when no place on Earth has it."""
    if not MIN_OFFSET <= minutes <= MAX_OFFSET or minutes % 15:
        raise ValueError(f"no such offset: {minutes} min")
    return Zone(_offset_text(minutes), timezone(timedelta(minutes=minutes)) if minutes else UTC)


def parse_zone(text: str) -> Zone:
    """``UTC+3``, ``+5:30``, ``-0330``, ``UTC`` or an IANA name (any case); else ValueError.

    May read the zone database from disk (a name in another case lists it)."""
    value = text.strip()
    if value.upper() in ("UTC", "GMT", "Z", "0", "+0", "-0"):
        return offset_zone(0)
    if (match := _OFFSET_RE.fullmatch(value)) is not None:
        minutes = int(match[2]) * 60 + int(match[3] or 0)
        if int(match[3] or 0) >= 60:
            raise ValueError("not an offset")
        return offset_zone(minutes if match[1] == "+" else -minutes)
    name = value.replace(" ", "_")
    if len(name) > 64 or not _IANA_RE.fullmatch(name):
        raise ValueError("neither an offset nor a zone's name")
    try:
        return Zone(name, ZoneInfo(name))
    except (ZoneInfoNotFoundError, OSError, ValueError):
        known = {zone.lower(): zone for zone in available_timezones()}.get(name.lower())
        if known is None:
            raise ValueError("no such zone") from None
        return Zone(known, ZoneInfo(known))


_zone = parse_zone(DEFAULT_ZONE)


def zone() -> Zone:
    return _zone


def use_zone(new: Zone) -> None:
    """Only services/display_zone.py (and a test, which puts the old one back)."""
    global _zone
    _zone = new


def zone_label(at: datetime | None = None, of: Zone | None = None) -> str:
    """``MSK`` for UTC+3, else the offset — the one in force at *at* (now)."""
    offset = (at or datetime.now(UTC)).astimezone((of or _zone).tz).utcoffset() or timedelta()
    return t("tz_msk") if offset == MSK_OFFSET else _offset_text(int(offset.total_seconds()) // 60)


def moment(value: object) -> datetime | None:
    """A unix time, an ISO string or a datetime, in UTC; None when it is none of them. A time
    without an offset is UTC, like everything the database stores."""
    if isinstance(value, bool) or value is None or value == "":
        return None
    try:
        if isinstance(value, int | float):
            return datetime.fromtimestamp(value, UTC)
        at = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
        return (at if at.tzinfo is not None else at.replace(tzinfo=UTC)).astimezone(UTC)
    except (ValueError, OverflowError, OSError):
        return None


def when(value: object, style: str = DATETIME, *, utc: bool = False, label: bool = True, empty: str | None = None) -> str:
    """*value* (:func:`moment`) in the display zone with its *label*: ``23.12.2026 15:40 MSK``.
    *utc*: the same moment in UTC beside it. Not a time: as given; nothing: *empty* («нет данных»)."""
    at = moment(value)
    if at is None or value == 0:
        return (t("no_data") if empty is None else empty) if value in (None, "", 0) else str(value)
    local = at.astimezone(_zone.tz)
    text = local.strftime(style)
    if not label:
        return text
    text = f"{text} {zone_label(at)}"
    if not utc or not local.utcoffset():
        return text
    return f"{text} ({at.strftime(TIME if at.date() == local.date() else DAY_TIME)} UTC)"


def _at_minute(minute: int, now: datetime | None) -> datetime:
    day = (now or datetime.now(UTC)).astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    return day + timedelta(minutes=minute % DAY_MINUTES)


def local_minute(minute: int, now: datetime | None = None) -> int:
    """The minute of the local day of *minute* of the UTC day (today's offset)."""
    local = _at_minute(minute, now).astimezone(_zone.tz)
    return local.hour * 60 + local.minute


def _hhmm(minute: int) -> str:
    return f"{minute % DAY_MINUTES // 60:02d}:{minute % 60:02d}"


def clock(minute: int, now: datetime | None = None, *, utc: bool = True, label: bool = True) -> str:
    """A time of day that repeats, given as *minute* of the UTC day: ``04:00 MSK (01:00 UTC)``."""
    local = _hhmm(local_minute(minute, now))
    if not label:
        return local
    text = f"{local} {zone_label(_at_minute(minute, now))}"
    return f"{text} ({_hhmm(minute)} UTC)" if utc and not text.endswith(" UTC") else text


def clock_range(minute: int, length: int, now: datetime | None = None, *, utc: bool = True) -> str:
    """The same for *length* minutes from *minute*: ``06:00-08:00 MSK (03:00-05:00 UTC)``."""
    start = local_minute(minute, now)
    text = f"{_hhmm(start)}–{_hhmm(start + length)} {zone_label(_at_minute(minute, now))}"
    return f"{text} ({_hhmm(minute)}–{_hhmm(minute + length)} UTC)" if utc and not text.endswith(" UTC") else text


def parse_day(text: str) -> datetime | None:
    """«DD.MM.YYYY» typed by a person: the start of that day in the display zone. None: not that."""
    try:
        return datetime.strptime(text.strip(), DATE).replace(tzinfo=_zone.tz)
    except (ValueError, OverflowError):
        return None


def parse_local(text: str) -> datetime | None:
    """«DD.MM.YYYY HH:MM» typed by a person, in the display zone → UTC. None: not that, or a time
    the clocks skip there (an hour that comes twice is its first one)."""
    try:
        typed = datetime.strptime(text.strip(), DATETIME)
        at = typed.replace(tzinfo=_zone.tz).astimezone(UTC)
        return at if at.astimezone(_zone.tz).replace(tzinfo=None) == typed else None
    except (ValueError, OverflowError):
        return None
