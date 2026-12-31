"""The end of a term (docs/access-limits.md): the key is closed and told of once, a longer term brings it
back, and KEY_EXPIRED_KEEP_DAYS later it is revoked for good. 0: revoked at once, as it always was."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from access_world import ADMIN, ANN, BOB, NOW, World

from i18n import t, use_locale
from models.enums import VpnKeyStatus
from services.access_state import Settled
from services.key_expiry import KeyExpiryService, key_expiry_loop

ENDS = "2026-12-31T00:00:00+00:00"


@pytest.fixture
async def world(tmp_path: Path) -> AsyncIterator[World]:
    world = await World.open(tmp_path)
    yield world
    await world.db.close()


async def _run(job: KeyExpiryService) -> tuple[int, int]:
    """One pass of key_expiry_loop: (closed, revoked)."""
    return await job.suspend_expired_keys(), await job.revoke_expired_keys()


async def test_an_expired_key_is_closed_told_of_once_and_revoked_a_month_later(world: World) -> None:
    keys = [await world.xray_key(expires_at=ENDS), await world.awg_key(expires_at=ENDS), await world.hy2_key(expires_at=ENDS)]
    forever = await world.hy2_key(BOB)
    assert await _run(world.expiry) == (0, 0) and await world.all_work(keys) == {True}

    world.clock.value = ENDS
    assert await _run(world.expiry) == (3, 0) and await world.all_work(keys) == {False}
    assert {(key.status, key.suspend_reason) for key in await world.vpn_keys.list_by_owner(ANN, limit=10)} == {
        (VpnKeyStatus.SUSPENDED, "expired")}
    with use_locale("ru"):
        assert sorted(world.bot.sent) == sorted(
            (ANN, t("key_expired_suspended", type=key.key_type.value.upper(), id=key.id)) for key in keys)

    world.clock.shift(days=29, hours=23)
    assert await _run(world.expiry) == (0, 0)
    world.clock.shift(hours=1)
    assert await _run(world.expiry) == (0, 3)
    assert {(await world.key(key.id)).status for key in keys} == {VpnKeyStatus.REVOKED}
    assert len(world.bot.sent) == 3, "told already"
    assert world.clients() == [] and world.shell.runtime == {} and await world.works(forever)


async def test_nothing_to_keep_is_revoked_at_once(world: World) -> None:
    key = await world.hy2_key(expires_at=ENDS)
    world.clock.value = ENDS
    assert await _run(world.expiry_job(keep_days=0)) == (0, 1)
    assert (await world.key(key.id)).status is VpnKeyStatus.REVOKED
    with use_locale("ru"):
        assert world.bot.sent == [(ANN, t("key_expired_revoked", type="HYSTERIA2", id=key.id))]


async def test_the_term_passed_while_nobody_looked(world: World) -> None:
    """The bot was off for longer than the keys are kept: closed and revoked in one pass, one message."""
    key = await world.xray_key(expires_at=ENDS)
    world.clock.shift(days=60)
    assert await _run(world.expiry) == (1, 1) and not await world.works(key)
    assert (await world.key(key.id)).status is VpnKeyStatus.REVOKED and len(world.bot.sent) == 1


async def test_a_longer_term_is_told_of_anew(world: World) -> None:
    key = await world.hy2_key(expires_at=ENDS)
    job = world.expiry_job(keep_days=30, notify_days=(7,))
    assert await job.notify_expiring_keys() == 1
    world.clock.value = ENDS
    await _run(job)
    assert await world.access.set_key_expiry(ADMIN, key.id, timedelta(days=30)) == Settled(returned=1)
    assert await _run(job) == (0, 0) and await job.notify_expiring_keys() == 0
    world.clock.shift(days=25)
    assert await job.notify_expiring_keys() == 1 and await job.notify_expiring_keys() == 0
    world.clock.shift(days=5)
    assert await _run(job) == (1, 0) and len(world.bot.sent) == 4


async def test_a_pause_does_not_stop_the_clock_of_the_term(world: World) -> None:
    key = await world.hy2_key(expires_at=ENDS)
    await world.access.pause_key(ADMIN, key.id)
    world.clock.shift(days=2)
    # Paused is what it is said to be, so its owner is not told of the term yet.
    assert await _run(world.expiry) == (0, 0) and world.bot.sent == []
    await world.access.resume_key(ADMIN, key.id)
    assert (await world.key(key.id)).suspend_reason == "expired"
    assert await _run(world.expiry) == (0, 0) and len(world.bot.sent) == 1
    # And one that nobody lifts goes with the rest.
    other = await world.hy2_key(expires_at=(datetime.fromisoformat(world.clock.now()) + timedelta(days=1)).isoformat())
    await world.access.pause_key(ADMIN, other.id)
    world.clock.shift(days=40)
    assert await _run(world.expiry) == (0, 2) and (await world.key(other.id)).status is VpnKeyStatus.REVOKED
    with use_locale("ru"):
        assert world.bot.sent[1:] == [(ANN, t("key_expired_revoked", type="HYSTERIA2", id=other.id))]


async def test_a_backend_that_is_down_keeps_no_key_open_in_the_database(world: World) -> None:
    key = await world.xray_key(expires_at=ENDS)
    world.clock.value = ENDS
    world.host.down = True
    assert await _run(world.expiry) == (1, 0)
    assert (await world.key(key.id)).suspended_at is None and len(world.bot.sent) == 1
    world.host.down = False
    await world.access.settle_due()
    assert not await world.works(key) and (await world.key(key.id)).suspended_at


async def test_a_key_extended_while_its_backend_is_down_is_not_over(world: World) -> None:
    """It stays closed until the backend takes it back, and its owner is not told a second time."""
    key = await world.xray_key(expires_at=ENDS)
    world.clock.value = ENDS
    await _run(world.expiry)
    world.host.down = True
    assert await world.access.set_key_expiry(ADMIN, key.id, timedelta(days=30)) == Settled(waiting=1)
    assert (await world.key(key.id)).status is VpnKeyStatus.SUSPENDED
    assert await _run(world.expiry) == (0, 0) and len(world.bot.sent) == 1
    world.host.down = False
    assert await world.access.settle_due() == Settled(returned=1) and await world.works(key)
    assert await _run(world.expiry) == (0, 0) and len(world.bot.sent) == 1


async def test_whoever_was_told_is_not_told_again(world: World) -> None:
    """The key is revoked while something wider stops it: its owner knows of the term since it ended."""
    key = await world.hy2_key(expires_at=ENDS)
    world.clock.value = ENDS
    await _run(world.expiry)
    await world.access.pause_user(ADMIN, ANN)
    assert (await world.key(key.id)).suspend_reason == "user_paused"
    world.clock.shift(days=30)
    assert await _run(world.expiry) == (0, 1) and len(world.bot.sent) == 1


async def test_a_term_made_longer_while_the_job_goes_on_is_kept(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The page is read, and only then does an admin make the term of one of its keys longer."""
    late, over = await world.xray_key(expires_at=ENDS), await world.xray_key(expires_at=ENDS)
    world.clock.shift(days=40)
    await world.expiry.suspend_expired_keys()
    read = world.vpn_keys.list_expired_active_page

    async def page(*args: Any, **options: Any) -> Any:
        found = await read(*args, **options)
        await world.access.set_key_expiry(ADMIN, late.id, timedelta(days=30))
        return found

    monkeypatch.setattr(world.vpn_keys, "list_expired_active_page", page)
    assert await world.expiry.revoke_expired_keys() == 1
    assert await world.works(late) and (await world.key(over.id)).status is VpnKeyStatus.REVOKED


async def test_a_term_made_longer_while_the_owners_are_told(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The keys to tell of are read, and one of them gets a longer term: it is not over, and the end of
    the new term is told of."""
    late, over = await world.hy2_key(expires_at=ENDS), await world.hy2_key(BOB, expires_at=ENDS)
    world.clock.value = ENDS
    read, extended = world.vpn_keys.list_expired_untold, []

    async def page(*args: Any) -> Any:
        found = await read(*args)
        if not extended:
            extended.append(await world.access.set_key_expiry(ADMIN, late.id, timedelta(days=30)))
        return found

    monkeypatch.setattr(world.vpn_keys, "list_expired_untold", page)
    await world.expiry.suspend_expired_keys()
    assert extended == [Settled(returned=1)] and await world.works(late)
    assert [chat for chat, _ in world.bot.sent] == [BOB] and not await world.works(over)
    world.clock.shift(days=30)
    await world.expiry.suspend_expired_keys()
    assert [chat for chat, _ in world.bot.sent] == [BOB, ANN]


@pytest.mark.parametrize("when", ["before", "while"])
async def test_a_reminder_of_the_old_term_uses_up_none_of_the_new(
    world: World, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    """The term is made longer *before* the reminder goes, which is not sent then, or *while* it does."""
    key = await world.hy2_key(expires_at=ENDS)
    job = world.expiry_job(keep_days=30, notify_days=(7,))
    owner, bot = (job, "_owner"), (world.bot, "send_message")
    target, name = owner if when == "before" else bot
    real = getattr(target, name)

    async def meanwhile(*args: Any, **options: Any) -> Any:
        monkeypatch.setattr(target, name, real)
        await world.access.set_key_expiry(ADMIN, key.id, timedelta(days=30))
        return await real(*args, **options)

    monkeypatch.setattr(target, name, meanwhile)
    sent = 0 if when == "before" else 1
    assert await job.notify_expiring_keys() == sent == len(world.bot.sent)
    world.clock.shift(days=25)
    assert await job.notify_expiring_keys() == 1 and len(world.bot.sent) == sent + 1


async def test_many_keys_are_closed_in_pages(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("services.key_expiry._EXPIRY_BATCH", 2)
    keys = [await world.hy2_key(owner, expires_at=ENDS) for owner in (ANN, BOB, ANN, BOB, ANN)]
    world.clock.value = ENDS
    assert (await _run(world.expiry))[0] == 5 and await world.all_work(keys) == {False}
    assert len(world.bot.sent) == 5
    world.clock.shift(days=30)
    assert await _run(world.expiry) == (0, 5)


async def test_the_loop_closes_and_revokes(world: World) -> None:
    fresh, old = await world.hy2_key(expires_at=ENDS), await world.hy2_key(expires_at=NOW)
    world.clock.shift(days=30)
    task = asyncio.create_task(key_expiry_loop(world.expiry, 3600))
    try:
        async with asyncio.timeout(10):
            while (await world.key(old.id)).status is not VpnKeyStatus.REVOKED:
                await asyncio.sleep(0)
    finally:
        task.cancel()
    assert (await world.key(fresh.id)).status is VpnKeyStatus.SUSPENDED
