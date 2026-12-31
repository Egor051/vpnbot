"""What people are told about an access that is stopped, and about their traffic quota (docs/access-limits.md).

The bot's screens and the subscription endpoint say it in the same words. The reason is the one
services/access_state.py stored with the stop. The day is the one the access is back on by itself: when a
pause ends but the traffic has run out as well, that is the later of the two.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Protocol

from i18n import t
from models.dto import UserLimits
from models.enums import SuspendReason
from repositories.access_state import AccessRow
from services.access_state import Paused, Termed, verdict
from services.quota_period import next_reset, next_start
from utils.display_time import moment
from utils.formatting import format_day, format_gb, sentence

# In the order services/access_state.verdict asks: from the widest to the narrowest.
_ORDER = tuple(SuspendReason)


class Stoppable(Termed, Protocol):
    """A key, or a row of repositories/access_state.py."""

    @property
    def suspend_reason(self) -> str | None: ...


@dataclass(frozen=True, slots=True)
class Stop:
    """Why an access is stopped. *at*: when it is back by itself, of an ended term when it ended; None:
    it stays stopped until somebody changes something."""

    reason: SuspendReason
    at: datetime | None = None


@dataclass(frozen=True, slots=True)
class PersonAccess:
    """What the screens show of the access of one person: what is stopped, by its id, and the quota. The
    ``*_state`` stand where a status does, :attr:`state` in a line of its own; None: that is not stopped."""

    now: datetime
    limits: UserLimits | None
    keys: Mapping[int, Stop]
    # The subscriptions with no key left that works.
    bundles: Mapping[int, Stop]
    proxies: Mapping[int, Stop]
    # Of each single key and each subscription; None: without a term.
    terms: Collection[str | None] = ()
    # The subscription of each key that is in one.
    bundle_of: Mapping[int, int] = field(default_factory=dict)

    @property
    def term(self) -> str | None:
        return term_text(self.terms, self.now)

    @property
    def stop(self) -> Stop | None:
        """What stops everything the person has; None: nothing does."""
        reason = verdict(None, None, self.limits, self.now)
        return Stop(reason, _back_at(None, None, self.limits, self.now)) if reason is not None else None

    @property
    def state(self) -> str | None:
        stop = self.stop
        return stop_sentence(stop, self.now) if stop is not None else None

    @property
    def quota(self) -> str | None:
        return quota_text(self.limits, self.now)

    def key_state(self, key_id: int) -> str | None:
        return self.state_of(self.keys.get(key_id))

    def bundle_state(self, bundle_id: int) -> str | None:
        return self.state_of(self.bundles.get(bundle_id))

    def proxy_state(self, access_id: int) -> str | None:
        return self.state_of(self.proxies.get(access_id))

    def state_of(self, stop: Stop | None) -> str | None:
        return f"⏸ {stop_text(stop, self.now)}" if stop is not None else None


def in_period(limits: UserLimits | None, now: datetime) -> UserLimits | None:
    """*limits* with the count of the period *now* is in. A new period starts at zero, also in the minute
    before services/access_state.py writes it down."""
    if limits is None or limits.quota_bytes is None:
        return limits
    start = next_start(limits.quota_period, limits.period_started_at, now)
    if start is None:
        return limits
    return replace(limits, period_started_at=start, used_down_bytes=0, used_up_bytes=0, warned_percent=0)


def stop_of(access: Stoppable, bundle: Paused | None, limits: UserLimits | None, now: datetime) -> Stop:
    """Why the suspended *access* is stopped."""
    try:
        reason = SuspendReason(access.suspend_reason or "")
    except ValueError:  # of a newer version: it is stopped, that much is known
        return Stop(SuspendReason.USER_PAUSED)
    if reason is SuspendReason.EXPIRED:
        return Stop(reason, moment(access.expires_at))
    return Stop(reason, _back_at(access, bundle, limits, now))


def pause_of(
    reason: SuspendReason, access: Termed | None, bundle: Paused | None, limits: UserLimits | None, now: datetime
) -> Stop:
    """A pause just set, also where something wider holds the access already. The day is the one it is back."""
    return Stop(reason, _back_at(access, bundle, in_period(limits, now), now))


def _back_at(access: Termed | None, bundle: Paused | None, limits: UserLimits | None, now: datetime) -> datetime | None:
    """The first moment nothing stops the access any more, if nobody changes anything. None: there is
    none, or it has come and the return is on its way."""
    paused: dict[SuspendReason, Paused | None] = {
        SuspendReason.USER_PAUSED: limits, SuspendReason.BUNDLE_PAUSED: bundle, SuspendReason.KEY_PAUSED: access}
    at = now
    while (reason := verdict(access, bundle, in_period(limits, at), at)) is not None:
        end = None  # of a term that has ended: it does not come back by itself
        if reason is SuspendReason.QUOTA and limits is not None:
            end = next_reset(limits.quota_period, limits.period_started_at, at)
        elif (holder := paused.get(reason)) is not None:
            end = moment(holder.paused_until)
        if end is None:
            return None
        at = end  # later than it was, and past the end of that reason for good
    return at if at > now else None


def joint(stops: Collection[Stop]) -> Stop | None:
    """The one stop of a subscription whose keys are all stopped: the widest reason, and the day its first
    key is back. Keys paused one by one are the subscription paused."""
    if not stops:
        return None
    reason = min((stop.reason for stop in stops), key=_ORDER.index)
    ended = reason is SuspendReason.EXPIRED  # then every key of it is, and the day is not one of a return
    days = [stop.at for stop in stops if stop.at is not None and (stop.reason is SuspendReason.EXPIRED) is ended]
    return Stop(SuspendReason.BUNDLE_PAUSED if reason is SuspendReason.KEY_PAUSED else reason, min(days, default=None))


def person_access(rows: Iterable[AccessRow], limits: UserLimits | None, now: datetime) -> PersonAccess:
    """*rows*: every access of the person that is active or suspended."""
    limits = in_period(limits, now)
    keys: dict[int, Stop] = {}
    proxies: dict[int, Stop] = {}
    of_bundle: dict[int, list[Stop | None]] = defaultdict(list)
    terms: dict[tuple[str, int], str | None] = {}
    bundle_of: dict[int, int] = {}
    for row in rows:
        stop = stop_of(row, row.bundle, limits, now) if row.suspended else None
        if stop is not None:
            (proxies if row.kind == "socks5" else keys)[row.id] = stop
        if row.bundle_id is not None:
            of_bundle[row.bundle_id].append(stop)
            bundle_of[row.id] = row.bundle_id
            terms["subscription", row.bundle_id] = row.expires_at
        elif row.kind != "socks5":
            terms["key", row.id] = row.expires_at
    bundles = {}
    for bundle_id, stops in of_bundle.items():
        stopped = [stop for stop in stops if stop is not None]
        whole = joint(stopped) if len(stopped) == len(stops) else None
        if whole is not None:
            bundles[bundle_id] = whole
    return PersonAccess(now, limits, keys, bundles, proxies, tuple(terms.values()), bundle_of)


# ── the words ─────────────────────────────────────────────────────────────────


def stop_text(stop: Stop, now: datetime) -> str:
    """«закончился трафик, вернётся 1 января»."""
    text = t(f"stop_{stop.reason.value}")
    if stop.at is None:
        return text
    over = stop.reason is SuspendReason.EXPIRED
    return t("stop_ended" if over else "stop_back", stop=text, day=format_day(stop.at, now, time=not over))


def stop_sentence(stop: Stop, now: datetime) -> str:
    """:func:`stop_text` that stands alone."""
    return f"⏸ {sentence(stop_text(stop, now))}"


def term_text(terms: Collection[str | None], now: datetime) -> str | None:
    """«до 30 января», «бессрочно»; of several different *terms* the one that ends first. None: there are none."""
    if not terms:
        return None
    ends = [at for at in map(moment, terms) if at is not None]
    if not ends:
        return t("term_none")
    first = min(ends)
    text = t("term_ended" if first <= now else "term_until", day=format_day(first, now, time=False))
    return text if len(set(terms)) == 1 else t("term_first", term=text)


def quota_text(limits: UserLimits | None, now: datetime) -> str | None:
    """«12,3 из 100 ГБ» and the day the count starts anew; None: no quota. *limits*: with the count of
    the current period."""
    if limits is None or limits.quota_bytes is None:
        return None
    text = t("quota_used", used=format_gb(limits.used_bytes), quota=format_gb(limits.quota_bytes))
    reset = next_reset(limits.quota_period, limits.period_started_at, now)
    return text if reset is None else t("quota_reset", quota=text, day=format_day(reset, now))
