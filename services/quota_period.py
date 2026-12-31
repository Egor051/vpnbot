"""When the count of a traffic quota starts anew (docs/access-limits.md).

A day, a week and a month begin at midnight in the zone people see every time in (utils/display_time.py),
a week on Monday. ``days30`` goes by thirty days from the date the quota was switched on, ``never`` never
begins anew. The start of the period a count belongs to is stored as it was in that zone, offset
included: the next period goes by its date, so another zone of the bot begins one only where it is
another date already.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from models.enums import QuotaPeriod
from utils.display_time import zone

_DAYS30 = 30


def _midnight(day: date) -> str:
    return datetime.combine(day, time.min, tzinfo=zone().tz).isoformat()


def _first_day(period: QuotaPeriod, today: date) -> date:
    if period is QuotaPeriod.WEEK:
        return today - timedelta(days=today.weekday())
    return today.replace(day=1) if period is QuotaPeriod.MONTH else today


def first_start(period: QuotaPeriod, now: datetime) -> str:
    """The period a quota switched on *now* begins with. A calendar one has begun before: it ends with
    everybody else's, and only what is used from now on counts."""
    here = now.astimezone(zone().tz)
    if period in (QuotaPeriod.NEVER, QuotaPeriod.DAYS30):
        return here.isoformat()
    return _midnight(_first_day(period, here.date()))


def next_start(period: QuotaPeriod, started_at: str | None, now: datetime) -> str | None:
    """The start of the period *now* is in, when that is a later one than the one begun at *started_at*."""
    try:
        began = datetime.fromisoformat(started_at or "").date()
    except ValueError:
        return first_start(period, now)
    if period is QuotaPeriod.NEVER:
        return None
    today = now.astimezone(zone().tz).date()
    if period is QuotaPeriod.DAYS30:
        start = began + timedelta(days=(today - began).days // _DAYS30 * _DAYS30)
    else:
        start = _first_day(period, today)
    return _midnight(start) if start > began else None


def next_reset(period: QuotaPeriod, started_at: str | None, now: datetime) -> datetime | None:
    """When the period *now* is in ends and the count starts anew; None: never."""
    if period is QuotaPeriod.NEVER:
        return None
    start = datetime.fromisoformat(next_start(period, started_at, now) or started_at or "").date()
    if period is QuotaPeriod.MONTH:
        end = (start.replace(day=1) + timedelta(days=31)).replace(day=1)
    else:
        end = start + timedelta(days={QuotaPeriod.DAY: 1, QuotaPeriod.WEEK: 7}.get(period, _DAYS30))
    return datetime.combine(end, time.min, tzinfo=zone().tz)
