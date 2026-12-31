"""When the count of a traffic quota starts anew (docs/access-limits.md).

A day, a week and a month begin at midnight in the zone people see every time in (utils/display_time.py),
a week on Monday. ``days30`` goes by thirty days from the date the quota was switched on, ``never`` never
begins anew. The start of the period a count belongs to is stored in UTC, like every moment.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta

from models.enums import QuotaPeriod
from utils.display_time import zone

_DAYS30 = 30
# Two periods never begin closer than 23 hours apart. A start that is nearer than this to the stored one
# is the same period seen from another time zone: a change of the bot's zone alone begins no period.
_ZONE_SLACK = timedelta(hours=12)


def _midnight(day: date) -> datetime:
    return datetime.combine(day, time.min, tzinfo=zone().tz).astimezone(UTC)


def _local_date(at: datetime) -> date:
    return at.astimezone(zone().tz).date()


def _calendar_start(period: QuotaPeriod, now: datetime) -> datetime:
    today = _local_date(now)
    if period is QuotaPeriod.WEEK:
        return _midnight(today - timedelta(days=today.weekday()))
    return _midnight(today.replace(day=1) if period is QuotaPeriod.MONTH else today)


def first_start(period: QuotaPeriod, now: datetime) -> datetime:
    """The period a quota switched on *now* begins with. A calendar one has begun before: it ends with
    everybody else's, and only what is used from now on counts."""
    return now if period in (QuotaPeriod.NEVER, QuotaPeriod.DAYS30) else _calendar_start(period, now)


def next_start(period: QuotaPeriod, started_at: datetime, now: datetime) -> datetime | None:
    """The start of the period *now* is in, when that is a later one than the one begun at *started_at*."""
    if period is QuotaPeriod.NEVER:
        return None
    if period is QuotaPeriod.DAYS30:
        first = _local_date(started_at)
        passed = (_local_date(now) - first).days // _DAYS30
        return _midnight(first + timedelta(days=passed * _DAYS30)) if passed > 0 else None
    start = _calendar_start(period, now)
    return start if start - started_at >= _ZONE_SLACK else None
