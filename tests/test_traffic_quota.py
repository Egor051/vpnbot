"""The traffic quota (docs/access-limits.md): when its count starts anew, what is counted, and what
happens when it runs out."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from access_world import ADMIN, ANN, BOB, MB, World

from adapters.errors import XrayApplyError
from bot.app import _hysteria_stats_loop
from models.dto import TrafficStats, VpnKey
from models.enums import QuotaPeriod, UserRole, VpnKeyStatus, VpnKeyType
from repositories import vpn_keys
from repositories.traffic_scope import traffic_rows_query
from services import traffic_stats
from services.access_state import Settled
from services.errors import InvalidOperation
from services.quota_period import first_start, next_start
from utils.display_time import parse_zone, use_zone, zone

DAY, WEEK, MONTH, DAYS30, NEVER = (
    QuotaPeriod.DAY, QuotaPeriod.WEEK, QuotaPeriod.MONTH, QuotaPeriod.DAYS30, QuotaPeriod.NEVER)


@pytest.fixture(autouse=True)
def _own_zone() -> Iterator[None]:
    old = zone()
    use_zone(parse_zone("UTC+3"))
    yield
    use_zone(old)


@pytest.fixture
async def world(tmp_path: Path) -> AsyncIterator[World]:
    world = await World.open(tmp_path)
    yield world
    await world.db.close()


def _at(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


# ── the periods ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize(("zone_key", "period", "now", "start"), [
    # Midnight is the one people see, not the one of UTC.
    pytest.param("UTC+3", DAY, "2026-12-30 20:59", "2026-12-30T00:00:00+03:00", id="day_before_midnight"),
    pytest.param("UTC+3", DAY, "2026-12-30 21:00", "2026-12-31T00:00:00+03:00", id="day_at_midnight"),
    pytest.param("UTC-5", DAY, "2026-12-30 04:59", "2026-12-29T00:00:00-05:00", id="day_west"),
    pytest.param("UTC+3", WEEK, "2026-12-30 12:00", "2026-12-28T00:00:00+03:00", id="week_from_monday"),
    pytest.param("UTC+3", WEEK, "2027-01-03 20:59", "2026-12-28T00:00:00+03:00", id="week_sunday_evening"),
    pytest.param("UTC+3", WEEK, "2027-01-03 21:00", "2027-01-04T00:00:00+03:00", id="week_monday"),
    pytest.param("UTC+3", MONTH, "2026-12-31 20:59", "2026-12-01T00:00:00+03:00", id="month_last_minute"),
    pytest.param("UTC+3", MONTH, "2026-12-31 21:00", "2027-01-01T00:00:00+03:00", id="month_new_year"),
    pytest.param("UTC+3", MONTH, "2027-02-28 21:00", "2027-03-01T00:00:00+03:00", id="month_after_february"),
    # Summer time ends on 2026-10-25 and begins on 2027-03-28: the day is 25 or 23 hours long.
    pytest.param("Europe/Berlin", DAY, "2026-10-25 22:59", "2026-10-25T00:00:00+02:00", id="day_of_25_hours"),
    pytest.param("Europe/Berlin", DAY, "2027-03-28 21:59", "2027-03-28T00:00:00+01:00", id="day_of_23_hours"),
    pytest.param("Europe/Berlin", MONTH, "2027-04-01 00:00", "2027-04-01T00:00:00+02:00", id="month_in_summer_time"),
    pytest.param("UTC+3", DAYS30, "2026-12-30 12:34", "2026-12-30T15:34:00+03:00", id="days30_from_now"),
    pytest.param("UTC+3", NEVER, "2026-12-30 12:34", "2026-12-30T15:34:00+03:00", id="never_from_now"),
])
def test_the_period_a_new_quota_begins_with(zone_key: str, period: QuotaPeriod, now: str, start: str) -> None:
    use_zone(parse_zone(zone_key))
    assert first_start(period, _at(now)) == start
    assert next_start(period, start, _at(now)) is None, "and it is that one until the next"


@pytest.mark.parametrize(("period", "started", "now", "start"), [
    pytest.param(DAY, "2026-12-30T00:00", "2026-12-30 20:59", None, id="same_day"),
    pytest.param(DAY, "2026-12-30T00:00", "2026-12-30 21:00", "2026-12-31T00:00", id="next_day"),
    pytest.param(DAY, "2026-12-02T00:00", "2026-12-30 21:05", "2026-12-31T00:00", id="the_bot_was_off_for_a_month"),
    pytest.param(WEEK, "2026-12-28T00:00", "2027-01-03 20:59", None, id="same_week"),
    pytest.param(WEEK, "2026-12-28T00:00", "2027-01-03 21:00", "2027-01-04T00:00", id="next_week"),
    pytest.param(MONTH, "2026-12-01T00:00", "2026-12-31 20:59", None, id="same_month"),
    pytest.param(MONTH, "2026-12-01T00:00", "2026-12-31 21:00", "2027-01-01T00:00", id="next_month"),
    # Thirty days from the date it was switched on, at midnight; not from the hour.
    pytest.param(DAYS30, "2026-12-30T15:34", "2027-01-28 20:59", None, id="days30_the_last_evening"),
    pytest.param(DAYS30, "2026-12-30T15:34", "2027-01-28 21:00", "2027-01-29T00:00", id="days30_over"),
    pytest.param(DAYS30, "2026-12-30T15:34", "2027-03-10 08:00", "2027-02-28T00:00", id="days30_the_second_one_missed"),
    pytest.param(NEVER, "2020-01-01T00:00", "2026-12-30 12:00", None, id="never"),
    # A clock set back gives nobody a new period.
    pytest.param(DAY, "2026-12-31T00:00", "2026-12-28 12:00", None, id="the_clock_went_back"),
    pytest.param(DAYS30, "2026-12-31T00:00", "2026-12-28 12:00", None, id="days30_the_clock_went_back"),
])
def test_when_the_next_period_begins(period: QuotaPeriod, started: str, now: str, start: str | None) -> None:
    assert next_start(period, f"{started}:00+03:00", _at(now)) == (None if start is None else f"{start}:00+03:00")


@pytest.mark.parametrize("started", [None, "", "soon"], ids=["none", "empty", "damaged"])
def test_a_count_without_a_start_starts_now(started: str | None) -> None:
    assert next_start(MONTH, started, _at("2026-12-30 12:00")) == "2026-12-01T00:00:00+03:00"


@pytest.mark.parametrize("period", [DAY, WEEK, MONTH, DAYS30], ids=lambda period: period.value)
@pytest.mark.parametrize("other", ["UTC", "UTC-12", "UTC+11", "Europe/Moscow"])
def test_another_time_zone_is_not_another_period(period: QuotaPeriod, other: str) -> None:
    now = _at("2026-12-30 12:00")  # the same date in every one of them, midnight in the second
    started = first_start(period, now)
    use_zone(parse_zone(other))
    assert next_start(period, started, now) is None


def test_another_time_zone_is_another_day_where_the_date_is_another() -> None:
    now = _at("2026-12-30 12:00")
    use_zone(parse_zone("UTC+14"))
    assert next_start(DAY, "2026-12-30T00:00:00+03:00", now) == "2026-12-31T00:00:00+14:00"
    assert next_start(MONTH, "2026-12-01T00:00:00+03:00", now) is None
    # Yesterday is not later than today, and the date it was switched on stays that date.
    use_zone(parse_zone("UTC-12"))
    assert next_start(DAY, "2026-12-31T00:00:00+14:00", now) is None
    assert next_start(DAYS30, "2026-12-31T01:30:00+03:00", _at("2027-01-30 11:59")) is None
    assert next_start(DAYS30, "2026-12-31T01:30:00+03:00", _at("2027-01-30 12:00")) == "2027-01-30T00:00:00-12:00"


# ── the count ─────────────────────────────────────────────────────────────────

async def test_the_traffic_of_every_protocol_uses_up_the_quota(world: World) -> None:
    xray, awg, hy2, proxy = await world.everything()
    others = await world.xray_key(BOB)
    await world.poll()  # the first poll seeds the counters
    await world.access.set_quota(ADMIN, ANN, 100 * MB, MONTH)
    assert (await world.limits_of()).period_started_at == "2026-12-01T00:00:00+03:00"

    world.stats.move(str(xray.email_label), up=10 * MB, down=30 * MB)
    world.stats.move(str(others.email_label), down=500 * MB)
    world.transfers.moved[str(awg.public_key)] = (20 * MB, 5 * MB)
    world.core.move(str(hy2.email_label), up=1 * MB, down=33 * MB)
    await world.poll()
    limits = await world.limits_of()
    assert (limits.used_bytes, limits.quota_exhausted) == (99 * MB, False)
    assert await world.access.settle_due() == Settled()

    world.stats.move(str(xray.email_label), down=1 * MB)
    await world.poll()
    # SOCKS5 is not measured and stops with the rest; somebody else's traffic is theirs.
    assert await world.access.settle_due() == Settled(stopped=4)
    assert await world.all_work([xray, awg, hy2], proxy) == {False} and await world.works(others)
    assert (await world.key(xray.id)).suspend_reason == "quota"
    assert (await world.details("access_suspended"))["actor"] is None


async def test_the_next_period_gives_the_access_back(world: World) -> None:
    key = await world.xray_key()
    link = await world.link(key)
    await world.poll()
    await world.access.set_quota(ADMIN, ANN, 10 * MB, MONTH)
    world.stats.move(str(key.email_label), down=11 * MB)
    await world.poll()
    await world.access.settle_due()
    assert not await world.works(key)

    world.clock.value = "2026-12-31T20:59:00+00:00"
    assert await world.access.settle_due() == Settled()
    world.clock.value = "2026-12-31T21:00:00+00:00"  # midnight, UTC+3
    assert await world.access.settle_due() == Settled(returned=1)
    assert await world.works(key) and await world.link(key) == link
    limits = await world.limits_of()
    assert (limits.used_bytes, limits.period_started_at) == (0, "2027-01-01T00:00:00+03:00")


async def test_a_deleted_key_leaves_its_traffic_in_the_count(world: World) -> None:
    key = await world.xray_key()
    await world.poll()
    await world.access.set_quota(ADMIN, ANN, 10 * MB, NEVER)
    world.stats.move(str(key.email_label), down=9 * MB)
    await world.poll()
    await world.xray.delete_xray_key(ADMIN, key.id)
    fresh = await world.xray_key()
    assert (await world.limits_of()).used_bytes == 9 * MB
    world.stats.move(str(fresh.email_label), down=1 * MB)
    await world.poll()
    assert await world.access.settle_due() == Settled(stopped=1) and not await world.works(fresh)
    # The hours of the key that is gone are still the person's.
    rows = await world.db.conn.execute_fetchall(
        "SELECT owner_user_id, SUM(downloaded_bytes) AS down FROM traffic_hourly GROUP BY owner_user_id")
    assert [(row["owner_user_id"], row["down"]) for row in rows] == [(ANN, 10 * MB)]


async def test_what_a_stopped_key_still_moves_is_counted(world: World) -> None:
    """The last minute before the stop and a connection that outlives it."""
    key, hy2 = await world.xray_key(), await world.hy2_key()
    await world.poll()
    await world.access.set_quota(ADMIN, ANN, 5 * MB, DAY)
    world.stats.move(str(key.email_label), down=5 * MB)
    await world.poll()
    await world.access.settle_due()
    world.stats.move(str(key.email_label), down=2 * MB)
    world.core.move(str(hy2.email_label), down=1 * MB)
    await world.poll()
    assert (await world.limits_of()).used_bytes == 8 * MB


@pytest.mark.parametrize("first", ["poll", "pass"])
async def test_what_is_polled_after_midnight_is_of_the_new_day(world: World, first: str) -> None:
    """Whichever sees the new day first: no byte of it is lost."""
    key = await world.xray_key()
    await world.poll()
    await world.access.set_quota(ADMIN, ANN, 10 * MB, DAY)
    world.stats.move(str(key.email_label), down=9 * MB)
    await world.poll()
    world.clock.value = "2026-12-30T21:00:00+00:00"  # midnight, UTC+3
    world.stats.move(str(key.email_label), down=2 * MB)
    if first == "pass":
        await world.access.settle_due()
    await world.poll()
    assert await world.access.settle_due() == Settled()
    limits = await world.limits_of()
    assert (limits.used_bytes, limits.period_started_at) == (2 * MB, "2026-12-31T00:00:00+03:00")


async def test_another_zone_of_the_bot_gives_no_traffic_back(world: World) -> None:
    """The day in the new zone begins at this very moment, and it is the date the day began with."""
    key = await world.hy2_key()
    await world.access.set_quota(ADMIN, ANN, MB, DAY)
    await _spend(world, MB)
    assert await world.access.settle(ANN) == Settled(stopped=1)
    use_zone(parse_zone("UTC-12"))
    assert await world.access.settle_due() == Settled() and not await world.works(key)
    world.clock.shift(days=1)
    assert await world.access.settle_due() == Settled(returned=1)


async def test_a_poll_writes_the_hour_and_the_quota_together(world: World) -> None:
    key = await world.xray_key()
    await world.poll()
    await world.access.set_quota(ADMIN, ANN, 10 * MB, DAY)
    world.stats.move(str(key.email_label), down=1 * MB)
    async with world.db.transaction():
        await world.db.conn.execute("CREATE TEMP TRIGGER no_quota BEFORE UPDATE OF used_down_bytes ON user_limits "
                                    "BEGIN SELECT RAISE(ABORT, 'disk'); END")
    with pytest.raises(sqlite3.IntegrityError):
        await world.poll()
    rows = await world.db.conn.execute_fetchall("SELECT * FROM traffic_hourly")
    assert list(rows) == [] and (await world.limits_of()).used_bytes == 0
    async with world.db.transaction():
        await world.db.conn.execute("DROP TRIGGER no_quota")
    await world.poll()
    assert (await world.limits_of()).used_bytes == 1 * MB, "nothing lost, nothing twice"


async def test_without_a_quota_nothing_is_counted_against_it(world: World) -> None:
    key = await world.xray_key()
    await world.poll()
    await world.access.pause_user(ADMIN, ANN)
    world.stats.move(str(key.email_label), down=1 * MB)
    await world.poll()
    assert (await world.limits_of()).used_bytes == 0


# ── a key that is taken away ──────────────────────────────────────────────────

def _move(world: World, key: VpnKey, amount: int) -> None:
    """*amount* bytes down through *key*."""
    if key.key_type is VpnKeyType.XRAY:
        world.stats.move(str(key.email_label), down=amount)
    elif key.key_type is VpnKeyType.HYSTERIA2:
        world.core.move(str(key.email_label), down=amount)
    else:
        up, down = world.transfers.moved.get(str(key.public_key), (0, 0))
        world.transfers.moved[str(key.public_key)] = (up, down + amount)


async def _take_away(world: World, how: str, *keys: VpnKey) -> None:
    """The owner revokes or deletes *keys*, or an admin pauses the owner."""
    if how == "pause":
        await world.access.pause_user(ADMIN, ANN)
        return
    for key in keys:
        actor = key.owner_user_id
        if key.key_type is VpnKeyType.XRAY:
            await (world.xray.revoke_xray_key if how == "revoke" else world.xray.delete_xray_key)(actor, key.id)
        elif key.key_type is VpnKeyType.HYSTERIA2:
            await (world.hysteria.revoke if how == "revoke" else world.hysteria.delete_hysteria2_key)(actor, key.id)
        else:
            await (world.awg.revoke_awg_key if how == "revoke" else world.awg.delete_awg_key)(actor, key.id)


async def _used(world: World) -> tuple[int, int, int]:
    """What ANN has used of the quota, by the hours and in all: the three say the same."""
    query, params = traffic_rows_query(owner_user_id=ANN)
    counts = [(await world.limits_of()).used_bytes]
    for sql, values in (("traffic_hourly WHERE owner_user_id = ?", (ANN,)), (query, params)):
        row = await world.db.conn.execute_fetchone(
            f"SELECT COALESCE(SUM(downloaded_bytes + uploaded_bytes), 0) AS moved FROM {sql}", values)  # noqa: S608
        assert row is not None
        counts.append(int(row["moved"]))
    return counts[0], counts[1], counts[2]


@pytest.mark.parametrize("how", ["revoke", "delete"])
async def test_what_a_key_moved_since_the_last_poll_is_counted_when_it_goes(world: World, how: str) -> None:
    """Otherwise: use a key for a minute, delete it, take a new one, and the quota never ends."""
    await world.access.set_quota(ADMIN, ANN, 10 * MB, NEVER)
    seen = [await world.xray_key(), await world.awg_key(), await world.hy2_key()]
    await world.poll()
    never_polled = [await world.xray_key(), await world.awg_key(), await world.hy2_key()]
    for key in (*seen, *never_polled):
        _move(world, key, 2 * MB)
    await _take_away(world, how, *seen, *never_polled)
    assert await _used(world) == (8 * MB,) * 3, "a revoke does not wait for the API of Hysteria2: a poll counts that"
    for _ in range(2):
        await world.poll()
        assert await _used(world) == (12 * MB,) * 3
    with pytest.raises(InvalidOperation) as refused:
        await world.xray_key()
    assert refused.value.key == "err_access_quota"


@pytest.mark.parametrize("how", ["revoke", "delete"])
async def test_that_poll_does_not_wait_for_its_time(world: World, monkeypatch: pytest.MonkeyPatch, how: str) -> None:
    """It may be an hour until then, and a restart of the bot would forget what is not counted."""
    monkeypatch.setattr(traffic_stats, "_SOON_SECONDS", 0)
    await world.access.set_quota(ADMIN, ANN, 10 * MB, NEVER)
    keys = [await world.hy2_key(), await world.hy2_key()]
    polls = asyncio.create_task(_hysteria_stats_loop(world.polls, 3600))
    try:
        async with asyncio.timeout(10):
            while await world.traffic.get_by_key_id(keys[-1].id) is None:
                await asyncio.sleep(0.01)
            for count, key in enumerate(keys, 1):
                _move(world, key, 2 * MB)
                await _take_away(world, how, key)
                while await _used(world) != (count * 2 * MB,) * 3:
                    await asyncio.sleep(0.01)
    finally:
        polls.cancel()
        await asyncio.gather(polls, return_exceptions=True)


async def test_the_polls_of_hysteria_keep_their_distance(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keys can go by the dozen, and a poll writes a row for every key there is."""
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", sleep)
    await world.access.set_quota(ADMIN, ANN, 10 * MB, NEVER)
    await _take_away(world, "revoke", await world.hy2_key(), await world.hy2_key())
    async with asyncio.timeout(10):
        await world.polls.until_next_hysteria_poll(3600)
    assert slept == [1]
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.05):
            await world.polls.until_next_hysteria_poll(3600)
    # Xray is read before its key goes.
    await _take_away(world, "revoke", await world.xray_key())
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.05):
            await world.polls.until_next_hysteria_poll(3600)


def _during_the_next_poll(world: World, monkeypatch: pytest.MonkeyPatch, happens: Callable[[], Awaitable[object]]) -> None:
    """The poll has its list of keys by then, and waits for the API of Hysteria2."""
    query_all = world.core.query_all

    async def meanwhile() -> dict[str, tuple[int, int]]:
        monkeypatch.setattr(world.core, "query_all", query_all)
        await happens()
        return await query_all()

    monkeypatch.setattr(world.core, "query_all", meanwhile)


@pytest.mark.parametrize("quota", [True, False], ids=["quota", "no_quota"])
@pytest.mark.parametrize("how", ["revoke", "delete", "revoke, then delete"])
async def test_a_key_that_goes_during_a_poll(
    world: World, monkeypatch: pytest.MonkeyPatch, how: str, quota: bool,
) -> None:
    """A deleted key has no row to count into: that must not cost the others their count."""
    monkeypatch.setattr(vpn_keys, "_IDS_PER_QUERY", 1)
    if quota:
        await world.access.set_quota(ADMIN, ANN, 10 * MB, NEVER)
    seen, others = await world.hy2_key(), await world.hy2_key(BOB)
    await world.poll()
    keys = [seen, await world.hy2_key(), await world.hy2_key()]  # two of them are new to the poll
    for key in (*keys, others):
        _move(world, key, 2 * MB)

    async def go() -> None:
        for step in how.split(", then "):
            await _take_away(world, step, *keys)

    _during_the_next_poll(world, monkeypatch, go)
    for _ in range(2):
        await world.polls.refresh_all_hysteria()
        for key in (others, *(keys if how == "revoke" else ())):
            stats = await world.traffic.get_by_key_id(key.id)
            assert stats is not None and stats.downloaded_bytes == 2 * MB
        if quota:
            assert await _used(world) == (6 * MB,) * 3, "in this poll, and once"


async def test_a_key_that_goes_while_a_poll_writes(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The deletion waits for the write, or the write for the deletion: never one between two halves of the other."""
    await world.access.set_quota(ADMIN, ANN, 10 * MB, NEVER)
    key, others = await world.hy2_key(), await world.hy2_key(BOB)
    await world.poll()
    for one in (key, others):
        _move(world, one, 2 * MB)
    read, list_by_key_ids = asyncio.Event(), world.traffic.list_by_key_ids

    async def go() -> None:
        await read.wait()
        await _take_away(world, "delete", key)

    async def slow(key_ids: list[int]) -> dict[int, TrafficStats]:
        rows = await list_by_key_ids(key_ids)
        read.set()
        await asyncio.sleep(0.05)
        return rows

    gone = asyncio.create_task(go())
    monkeypatch.setattr(world.traffic, "list_by_key_ids", slow)
    await world.polls.refresh_all_hysteria()
    await gone
    for _ in range(2):
        stats = await world.traffic.get_by_key_id(others.id)
        assert stats is not None and stats.downloaded_bytes == 2 * MB and await _used(world) == (2 * MB,) * 3
        await world.poll()


async def test_the_card_of_a_key_that_is_deleted_meanwhile(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    key = await world.hy2_key()
    _during_the_next_poll(world, monkeypatch, lambda: _take_away(world, "delete", key))
    assert (await world.polls.refresh_for_actor(ANN, key.id)).stats is None


@pytest.mark.parametrize("how", ["revoke", "delete", "revoke, then delete", "pause, then delete"])
async def test_a_connection_that_outlives_its_key_is_counted(world: World, how: str) -> None:
    """Xray lets an open one live, and Hysteria2 ends its sessions one by one."""
    await world.access.set_quota(ADMIN, ANN, 100 * MB, NEVER)
    keys = [await world.xray_key(), await world.hy2_key()]
    for key in keys:
        _move(world, key, MB)
    await world.poll()
    for step in how.split(", then "):
        await _take_away(world, step, *keys)
        world.core.kicks.clear()  # the one of the pause, taken by another session of the key
        for key in keys:
            _move(world, key, 3 * MB)
        await world.poll()
        await world.poll()
    moved = (2 + 6 * (1 + how.count("then"))) * MB
    assert await _used(world) == (moved,) * 3
    # It uses up the quota: nothing new after that.
    await world.access.resume_user(ADMIN, ANN)
    _move(world, keys[0], 100 * MB)
    await world.poll()
    with pytest.raises(InvalidOperation) as refused:
        await world.hy2_key()
    assert refused.value.key == "err_access_quota"


@pytest.mark.parametrize("how", ["revoke", "delete"])
async def test_a_connection_that_had_moved_nothing_is_counted_too(world: World, how: str) -> None:
    """Its core has no counter for the key until then: that is no restart of the core."""
    await world.access.set_quota(ADMIN, ANN, 100 * MB, NEVER)
    polled = [await world.xray_key(), await world.hy2_key()]
    await world.poll()
    keys = [*polled, await world.xray_key(), await world.hy2_key()]
    await _take_away(world, how, *keys)
    for _ in range(2):
        await world.poll()
    assert await _used(world) == (0,) * 3
    for key in keys:
        _move(world, key, MB)
    await world.poll()
    assert await _used(world) == (4 * MB,) * 3


async def test_a_key_that_is_gone_is_followed_until_its_connections_must_be_over(world: World) -> None:
    await world.access.set_quota(ADMIN, ANN, 100 * MB, NEVER)
    restarted, silent, lively = await world.xray_key(), await world.hy2_key(), await world.xray_key()
    for key in (restarted, silent, lively):
        _move(world, key, MB)
    await _take_away(world, "delete", restarted, silent, lively)
    await world.poll()
    assert set(world.polls._gone) == {restarted.id, silent.id, lively.id}
    assert all(not one.key.payload and one.key.uuid is None for one in world.polls._gone.values()), "no secret is kept"

    world.clock.shift(hours=40)
    for name in [name for name in world.stats.counters if str(restarted.email_label) in name]:
        del world.stats.counters[name]
    _move(world, lively, MB)
    await world.poll()
    assert set(world.polls._gone) == {silent.id, lively.id}, "a core that was restarted has no connection left"
    world.clock.shift(hours=40)
    await world.poll()
    assert set(world.polls._gone) == {lively.id}, "two days without a byte"
    world.clock.shift(hours=40)
    await world.poll()
    assert world.polls._gone == {}
    assert await _used(world) == (4 * MB,) * 3


async def test_a_connection_that_was_silent_for_two_days_is_counted_when_it_closes(world: World) -> None:
    """The longest one Xray lets be, and up to v26.11.9 it adds a download over TLS 1.3 to the counter at its end only."""
    await world.access.set_quota(ADMIN, ANN, 100 * MB, NEVER)
    key = await world.xray_key()
    _move(world, key, MB)
    await _take_away(world, "delete", key)
    for _ in range(48):
        world.clock.shift(hours=1)
        await world.poll()
    _move(world, key, 5 * MB)
    await world.poll()
    assert await _used(world) == (6 * MB,) * 3


async def test_so_many_keys_that_are_gone_are_followed(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(traffic_stats, "_GONE_KEYS", 2)
    await world.access.set_quota(ADMIN, ANN, 100 * MB, NEVER)
    keys = [await world.hy2_key() for _ in range(4)]
    await _take_away(world, "revoke", *keys[:3])
    assert list(world.polls._gone) == [key.id for key in keys[1:3]]
    for key in keys:
        _move(world, key, MB)
    _during_the_next_poll(world, monkeypatch, lambda: _take_away(world, "delete", keys[3]))
    await world.poll()
    assert list(world.polls._gone) == [key.id for key in keys[2:]]
    assert await _used(world) == (3 * MB,) * 3


async def test_a_key_that_could_not_be_taken_away_is_counted_once(world: World) -> None:
    await world.access.set_quota(ADMIN, ANN, 100 * MB, NEVER)
    key = await world.xray_key()
    _move(world, key, MB)
    world.host.down = True
    with pytest.raises(XrayApplyError):
        await _take_away(world, "revoke", key)
    assert (await world.key(key.id)).status is VpnKeyStatus.ACTIVE
    for _ in range(2):
        _move(world, key, MB)
        await world.poll()
    assert await _used(world) == (3 * MB,) * 3
    world.host.down = False
    _move(world, key, MB)
    await _take_away(world, "delete", key)
    _move(world, key, MB)
    await world.poll()
    assert await _used(world) == (5 * MB,) * 3


@pytest.mark.parametrize("how", ["revoke", "delete"])
async def test_counters_that_cannot_be_read_hold_no_key_back(
    world: World, how: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    await world.access.set_quota(ADMIN, ANN, 100 * MB, NEVER)
    late, lost = await world.hy2_key(), [await world.hy2_key(), await world.xray_key()]
    _move(world, late, MB)
    world.core.down = True
    await _take_away(world, how, late)
    await world.poll()
    assert (await world.limits_of()).used_bytes == 0 and not await world.works(late)
    world.core.down = False
    await world.poll()
    assert (await world.limits_of()).used_bytes == MB, "counted when the core answers again"

    async def fails(*_: object) -> None:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(world.traffic, "get_by_key_id", fails)
    monkeypatch.setattr(world.polls, "refresh_views", fails)
    with caplog.at_level(logging.WARNING, logger="services.access_state"):
        await _take_away(world, how, *lost)
    assert all(f"key {key.id}" in caplog.text for key in lost) and await world.all_work(lost) == {False}


async def test_a_revoked_key_of_hysteria2_is_closed_before_it_is_counted(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Traffic Stats API may take its time to answer."""
    await world.access.set_quota(ADMIN, ANN, 100 * MB, NEVER)
    key = await world.hy2_key()
    open_while_counting: list[bool] = []

    async def count(leaving: VpnKey) -> None:
        open_while_counting.append(await world.works(leaving))

    monkeypatch.setattr(world.polls, "count_leaving", count)
    await _take_away(world, "revoke", key)
    second = await world.hy2_key()
    await world.hysteria.revoke_hysteria2_key_system(second.id)
    assert open_while_counting == [False, False]


async def test_the_keys_of_somebody_without_a_quota_are_taken_away_as_before(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    keys = [await world.xray_key(BOB), await world.awg_key(BOB), await world.hy2_key(BOB)]
    await world.access.pause_user(ADMIN, BOB)
    await world.access.resume_user(ADMIN, BOB)
    asked: list[object] = []

    async def count(key: VpnKey) -> None:
        asked.append(key)

    monkeypatch.setattr(world.polls, "count_leaving", count)
    await _take_away(world, "delete", *keys)
    assert asked == [] and await world.vpn_keys.get_by_id(keys[0].id) is None


async def test_the_last_minute_of_amneziawg_before_a_stop_is_counted(world: World) -> None:
    """Its counter goes with the peer."""
    awg, hy2 = await world.awg_key(), await world.hy2_key()
    await world.access.set_quota(ADMIN, ANN, 5 * MB, DAY)
    _move(world, hy2, 5 * MB)
    await world.poll()
    _move(world, awg, 2 * MB)
    assert await world.access.settle_due() == Settled(stopped=2)
    assert await _used(world) == (7 * MB,) * 3


# ── the admin's hand ──────────────────────────────────────────────────────────

async def _spend(world: World, amount: int) -> None:
    async with world.db.transaction():
        await world.db.conn.execute("UPDATE user_limits SET used_down_bytes = used_down_bytes + ? WHERE user_id = ?",
                                    (amount, ANN))


async def test_another_amount_keeps_the_count_and_another_period_starts_it_anew(world: World) -> None:
    key = await world.hy2_key()
    await world.access.set_quota(ADMIN, ANN, 10 * MB, MONTH)
    await _spend(world, 10 * MB)
    await world.access.settle(ANN)
    assert not await world.works(key)

    assert await world.access.set_quota(ADMIN, ANN, 20 * MB, MONTH) == Settled(returned=1)
    assert (await world.limits_of()).used_bytes == 10 * MB and await world.works(key)
    assert await world.details("user_quota_set") == {
        "quota_bytes": 20 * MB, "period": "month", "count_kept": True, "quota_bytes_before": 10 * MB, "actor": ADMIN}
    assert await world.access.set_quota(ADMIN, ANN, 5 * MB, MONTH) == Settled(stopped=1), "less than is used already"

    assert await world.access.set_quota(ADMIN, ANN, 5 * MB, DAYS30) == Settled(returned=1)
    limits = await world.limits_of()
    assert (limits.used_bytes, limits.period_started_at) == (0, "2026-12-30T15:00:00+03:00")


async def test_a_quota_taken_away_or_reset_gives_the_access_back(world: World) -> None:
    key = await world.hy2_key()
    with pytest.raises(InvalidOperation) as refused:
        await world.access.reset_usage(ADMIN, ANN)
    assert refused.value.key == "err_quota_none"
    assert await world.access.clear_quota(ADMIN, ANN) == Settled(), "there was none"

    await world.access.set_quota(ADMIN, ANN, MB, MONTH)
    started = (await world.limits_of()).period_started_at
    await _spend(world, MB)
    assert await world.access.settle(ANN) == Settled(stopped=1)
    assert await world.access.reset_usage(ADMIN, ANN) == Settled(returned=1)
    limits = await world.limits_of()
    assert (limits.used_bytes, limits.period_started_at) == (0, started), "the period ends when it would have"
    assert await world.details("user_usage_reset") == {"used_bytes": MB, "actor": ADMIN}

    await _spend(world, MB)
    await world.access.settle(ANN)
    assert await world.access.clear_quota(ADMIN, ANN) == Settled(returned=1) and await world.works(key)
    limits = await world.limits_of()
    assert (limits.quota_bytes, limits.used_bytes, limits.period_started_at) == (None, 0, None)
    assert await world.details("user_quota_cleared") == {"quota_bytes_before": MB, "used_bytes": MB, "actor": ADMIN}


async def test_the_quota_and_the_pause_do_not_touch_each_other(world: World) -> None:
    await world.access.set_quota(ADMIN, ANN, MB, MONTH)
    await _spend(world, 5)
    await world.access.pause_user(ADMIN, ANN)
    await world.access.set_quota(ADMIN, ANN, 2 * MB, MONTH)
    limits = await world.limits_of()
    assert limits.paused_at and (limits.quota_bytes, limits.used_bytes) == (2 * MB, 5)
    await world.access.clear_quota(ADMIN, ANN)
    assert (await world.limits_of()).paused_at
    await world.access.resume_user(ADMIN, ANN)
    assert await world.limits.list_in_force() == []


@pytest.mark.parametrize("amount", [0, -1, 2**50 + 1, True, "5", 1.5], ids=["zero", "less", "too_much", "bool", "text", "part"])
async def test_an_amount_of_traffic(world: World, amount: object) -> None:
    with pytest.raises(InvalidOperation) as refused:
        await world.access.set_quota(ADMIN, ANN, amount, MONTH)  # type: ignore[arg-type]
    assert refused.value.key == "err_quota_amount" and await world.limits.get(ANN) is None


@pytest.mark.parametrize(("off", "named"), [
    ({"xray_stats_interval": 0}, "XRAY_STATS_INTERVAL"),
    ({"hysteria2_stats_interval": 0}, "HYSTERIA2_STATS_INTERVAL"),
    ({"awg_stats_interval": 0}, "AWG_STATS_INTERVAL"),
    ({"xray_stats_interval": 0, "awg_stats_interval": 0}, "XRAY_STATS_INTERVAL, AWG_STATS_INTERVAL"),
], ids=["xray", "hysteria2", "awg", "two"])
async def test_a_quota_nobody_would_count_is_refused(world: World, off: dict[str, int], named: str) -> None:
    world.change(**off)
    with pytest.raises(InvalidOperation) as refused:
        await world.access.set_quota(ADMIN, ANN, MB, MONTH)
    assert (refused.value.key, refused.value.params) == ("err_quota_not_counted", {"parameters": named})
    assert await world.limits.get(ANN) is None


async def test_a_quota_needs_the_counters_of_hysteria2(world: World) -> None:
    world.change(hysteria2_enabled=True, hysteria2_stats_secret="")
    with pytest.raises(InvalidOperation) as refused:
        await world.access.set_quota(ADMIN, ANN, MB, MONTH)
    assert refused.value.key == "err_quota_no_hysteria2_stats"
    world.change(hysteria2_enabled=False)
    await world.access.set_quota(ADMIN, ANN, MB, MONTH)


async def test_nothing_is_issued_to_somebody_out_of_traffic(world: World) -> None:
    await world.access.set_quota(ADMIN, ANN, MB, DAY)
    await _spend(world, MB)
    for issue in (world.xray_key(), world.awg_key(), world.hy2_key(), world.proxy(), world.bundle()):
        with pytest.raises(InvalidOperation) as refused:
            await issue
        assert refused.value.key == "err_access_quota"
    # The period is over, whether the minute pass has been there or not.
    world.clock.shift(days=1)
    assert (await world.hy2_key()).status is VpnKeyStatus.ACTIVE


async def test_the_staff_can_have_a_quota_too(world: World) -> None:
    await world.access.set_quota(ADMIN, ADMIN, MB, DAY)
    assert (await world.users_repo.get_by_id(ADMIN)).role is UserRole.SUPERADMIN  # type: ignore[union-attr]
    assert (await world.limits_of(ADMIN)).quota_bytes == MB


async def test_a_new_period_is_begun_once(world: World) -> None:
    """The gate and the minute pass both look at the period: the second finds it begun, and what was
    used in between stays counted."""
    await world.access.set_quota(ADMIN, ANN, 10 * MB, DAY)
    seen = (await world.limits_of()).period_started_at
    world.clock.shift(days=1)
    await world.access.require_not_stopped(ANN)
    await _spend(world, MB)
    assert await world.limits.start_period(ANN, world.clock.now(), seen=seen) is False
    await world.access.settle_due()
    limits = await world.limits_of()
    assert (limits.used_bytes, limits.period_started_at) == (MB, "2026-12-31T00:00:00+03:00")
