"""What people are told about a stopped access and their quota (services/access_view.py): the reason, the day it
is back, and the numbers — the same words in the bot and in the subscription."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from access_world import ANN, NOW

import i18n
from models.dto import UserLimits
from models.enums import QuotaPeriod, SuspendReason
from repositories.access_state import AccessRow, Pause
from services.access_view import Stop, joint, person_access, quota_text, stop_of, stop_sentence, stop_text
from services.quota_period import first_start, next_reset, next_start
from utils.display_time import DEFAULT_ZONE, parse_zone, use_zone
from utils.formatting import format_day, format_gb

GB = 1024**3
AT = datetime.fromisoformat(NOW)  # 30 December 2026, 15:00 in Moscow
OFF = Pause(None, None)


def day(text: str) -> datetime:
    """The midnight a day in Moscow begins with, or a time of it."""
    return datetime.fromisoformat(f"{text}+03:00" if "T" in text else f"{text}T00:00:00+03:00")


def paused(until: str | None = None) -> Pause:
    return Pause(NOW, day(until).isoformat() if until is not None else None)


def limits(pause: Pause = OFF, *, period: QuotaPeriod = QuotaPeriod.MONTH, quota: int | None = None, used: int = 0,
           since: datetime = AT) -> UserLimits:
    return UserLimits(user_id=ANN, quota_bytes=quota, quota_period=period, period_started_at=first_start(period, since),
                      used_down_bytes=used, paused_at=pause.paused_at, paused_until=pause.paused_until)


def row(reason: str | None, pause: Pause = OFF, expires: str | None = None, *, bundle: Pause = OFF, key_id: int = 1,
        bundle_id: int | None = None, kind: str = "xray") -> AccessRow:
    return AccessRow(kind, key_id, ANN, reason is not None, reason, None, day(expires).isoformat() if expires else None,
                     pause.paused_at, pause.paused_until, bundle, bundle_id)


@pytest.fixture(autouse=True)
def _zone() -> Iterator[None]:
    yield
    use_zone(parse_zone(DEFAULT_ZONE))


OUT = limits(quota=GB, used=GB)


@pytest.mark.parametrize(("access", "bundle", "of", "expected"), [
    pytest.param(row("user_paused"), None, limits(paused()), "доступ приостановлен", id="person"),
    pytest.param(row("user_paused"), None, limits(paused("2027-01-05")), "доступ приостановлен, вернётся 5 января", id="person_until"),
    pytest.param(row("quota"), None, OUT, "закончился трафик, вернётся 1 января", id="quota"),
    pytest.param(row("quota"), None, limits(quota=GB, used=GB, period=QuotaPeriod.NEVER), "закончился трафик", id="quota_for_good"),
    pytest.param(row("bundle_paused"), paused("2027-01-05T18:30"), None, "подписка приостановлена, вернётся 5 января в 18:30 МСК", id="bundle"),
    pytest.param(row("key_paused", paused("2028-01-05")), None, None, "ключ приостановлен, вернётся 5 января 2028", id="key_far_away"),
    pytest.param(row("expired", expires="2026-12-29T14:35"), None, None, "срок истёк 29 декабря", id="term"),
    # The day is when it is back, not when the reason that is said ends.
    pytest.param(row("quota", paused("2027-01-05")), None, OUT, "закончился трафик, вернётся 5 января", id="the_later_of_two"),
    pytest.param(row("quota"), paused(), OUT, "закончился трафик", id="then_a_pause_without_an_end"),
    pytest.param(row("quota", expires="2026-12-31"), None, OUT, "закончился трафик", id="the_term_ends_before"),
    pytest.param(row("quota", expires="2027-01-02"), None, OUT, "закончился трафик, вернётся 1 января", id="the_term_ends_after"),
    pytest.param(row("user_paused"), None, limits(paused("2027-01-15"), quota=GB, used=GB),
                 "доступ приостановлен, вернётся 15 января", id="the_traffic_is_back_meanwhile"),
    pytest.param(row("user_paused"), None, limits(paused("2026-12-31"), quota=GB, used=GB),
                 "доступ приостановлен, вернётся 1 января", id="the_traffic_is_back_later"),
    # Over, and not back yet: the pass comes within a minute, a backend may need longer.
    pytest.param(row("key_paused", paused("2026-12-30T14:59")), None, None, "ключ приостановлен", id="over"),
    pytest.param(row("quota"), None, limits(quota=GB, used=GB, since=AT - timedelta(days=40)), "закончился трафик", id="the_period_is_over"),
    pytest.param(row("torrent"), None, None, "доступ приостановлен", id="a_reason_of_a_newer_version"),
    pytest.param(row("expired", expires=None), None, None, "срок истёк", id="a_term_without_a_date"),
])
def test_what_is_said(access: AccessRow, bundle: Pause | None, of: UserLimits | None, expected: str) -> None:
    stop = stop_of(access, bundle, of, AT)
    assert stop_text(stop, AT) == expected
    assert stop_sentence(stop, AT) == f"⏸ {expected[0].upper()}{expected[1:]}"


def test_a_subscription_says_one_reason_for_all_of_its_keys() -> None:
    one, two = Stop(SuspendReason.KEY_PAUSED, AT + timedelta(days=9)), Stop(SuspendReason.KEY_PAUSED, AT + timedelta(days=2))
    assert joint([one, two]) == Stop(SuspendReason.BUNDLE_PAUSED, two.at), "back with its first key"
    assert joint([one, Stop(SuspendReason.QUOTA)]) == Stop(SuspendReason.QUOTA, one.at)
    ended = Stop(SuspendReason.EXPIRED, AT - timedelta(days=1))
    assert joint([ended, ended]) == ended and joint([ended, Stop(SuspendReason.KEY_PAUSED)]) == Stop(SuspendReason.BUNDLE_PAUSED)
    assert joint([]) is None


def test_what_the_screens_of_a_person_know() -> None:
    rows = [
        row("quota", key_id=1), row("quota", key_id=2, bundle_id=7), row("quota", key_id=3, bundle_id=7),
        row("quota", key_id=4, bundle_id=8), row(None, key_id=5, bundle_id=8), row("quota", key_id=1, kind="socks5"),
    ]
    access = person_access(rows, OUT, AT)
    out = Stop(SuspendReason.QUOTA, day("2027-01-01"))
    assert access.stop == out and access.keys == dict.fromkeys((1, 2, 3, 4), out) and access.proxies == {1: out}
    assert access.bundles == {7: out}, "the other one has a key that works"
    said = "⏸ закончился трафик, вернётся 1 января"
    assert {access.key_state(4), access.bundle_state(7), access.proxy_state(1)} == {said}
    assert access.state == "⏸ Закончился трафик, вернётся 1 января"
    assert access.key_state(5) is access.bundle_state(8) is access.proxy_state(2) is None
    assert access.quota == "1 из 1 ГБ, сброс 1 января"
    # The next period: nothing is used in it, whether it is written down yet or not.
    later = person_access([row(None)], OUT, AT + timedelta(days=2))
    assert later.state is None and later.quota == "0 из 1 ГБ, сброс 1 февраля"
    nobody = person_access([], None, AT)
    assert nobody.stop is nobody.state is nobody.quota is None


@pytest.mark.parametrize(("used", "quota", "text"), [
    (0, 100 * GB, "0 из 100 ГБ"),
    (12 * GB + GB * 4 // 10, 100 * GB, "12,3 из 100 ГБ"),  # rounded down
    (100 * GB - 1, 100 * GB, "99,9 из 100 ГБ"),
    (100 * GB, 100 * GB, "100 из 100 ГБ"),
    (GB // 2, GB * 3 // 2, "0,5 из 1,5 ГБ"),
    (1 << 50, 1 << 50, "1048576 из 1048576 ГБ"),
])
def test_the_quota_in_words(used: int, quota: int, text: str) -> None:
    of = limits(quota=quota, used=used)
    assert quota_text(of, AT) == f"{text}, сброс 1 января"
    assert quota_text(replace(of, quota_period=QuotaPeriod.NEVER), AT) == text


def test_the_same_in_english() -> None:
    with i18n.use_locale("en"):
        assert quota_text(limits(quota=GB * 3 // 2, used=GB // 2), AT) == "0.5 of 1.5 GB, resets on 1 January"
        assert stop_text(Stop(SuspendReason.QUOTA, day("2027-01-01T18:05")), AT) == "out of traffic, back on 1 January at 18:05 MSK"
        assert format_gb(GB) == "1"


def test_a_day_has_its_year_only_when_it_is_far_away() -> None:
    assert format_day(day("2027-01-01"), AT) == "1 января" and format_day(day("2026-12-29"), AT) == "29 декабря"
    assert format_day(day("2027-12-30"), AT) == "30 декабря 2027", "not today"


@pytest.mark.parametrize(("period", "ends"), [
    (QuotaPeriod.DAY, "2026-12-31"), (QuotaPeriod.WEEK, "2027-01-04"), (QuotaPeriod.MONTH, "2027-01-01"), (QuotaPeriod.DAYS30, "2027-01-29"),
])
def test_a_period_ends_when_the_next_one_begins(period: QuotaPeriod, ends: str) -> None:
    started = first_start(period, AT)
    end = next_reset(period, started, AT)
    assert end == day(ends)
    assert next_start(period, started, end) == end.isoformat() and next_start(period, started, end - timedelta(seconds=1)) is None
    # Three periods on, before that is written down; and a start that cannot be read.
    much_later = end + timedelta(days=95)
    begun = next_start(period, started, much_later)
    assert next_reset(period, started, much_later) == next_reset(period, begun, much_later) > much_later
    assert next_reset(period, None, AT) == end


def test_a_count_for_good_has_no_end_and_midnight_is_the_bots() -> None:
    assert next_reset(QuotaPeriod.NEVER, NOW, AT) is None
    use_zone(parse_zone("Europe/Berlin"))
    # The clocks go forward on 28 March: the day is an hour shorter, and midnight is still midnight.
    at = datetime(2027, 3, 27, 23, 30, tzinfo=UTC)
    assert next_reset(QuotaPeriod.DAY, None, at) == datetime(2027, 3, 28, 22, tzinfo=UTC)
