"""Who has access, and why not (services/access_state.py, docs/access-limits.md): the verdict, and that
the backends, the subscription and the database agree with it — also after a failure on either side."""

from __future__ import annotations

import asyncio
import logging
from base64 import b64decode
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from access_world import ADMIN, ANN, BOB, EVE, MOD, NOW, World

from models.dto import UserLimits, VpnKey
from models.enums import (
    ISSUED_KEY_STATUSES,
    KeyBundleKind,
    KeyBundleStatus,
    ProxyAccessStatus,
    QuotaPeriod,
    SuspendReason,
    UserRole,
    VpnKeyStatus,
    VpnKeyType,
)
from repositories.access_state import AccessRow, Pause
from services import access_state as module
from services.access_state import Settled, access_state_loop, verdict
from services.errors import AccessDenied, InvalidOperation, NotFound

AT = datetime.fromisoformat(NOW)
PAST, FUTURE = (AT - timedelta(hours=1)).isoformat(), (AT + timedelta(hours=1)).isoformat()
LOGGER = "services.access_state"


@pytest.fixture
async def world(tmp_path: Path) -> AsyncIterator[World]:
    world = await World.open(tmp_path)
    yield world
    await world.db.close()


# ── the verdict ───────────────────────────────────────────────────────────────

ON, OFF = Pause(PAST, None), Pause(None, None)


def _row(paused: Pause = OFF, expires_at: str | None = None) -> AccessRow:
    return AccessRow("xray", 1, ANN, False, None, None, expires_at, paused.paused_at, paused.paused_until, OFF)


def _limits(paused: Pause = OFF, quota: int | None = None, used: int = 0) -> UserLimits:
    return UserLimits(user_id=ANN, quota_bytes=quota, quota_period=QuotaPeriod.NEVER, used_down_bytes=used,
                      paused_at=paused.paused_at, paused_until=paused.paused_until)


@pytest.mark.parametrize(("key", "bundle", "limits", "expected"), [
    pytest.param(_row(), None, None, None, id="nothing"),
    pytest.param(_row(), OFF, _limits(), None, id="a_row_without_limits"),
    pytest.param(_row(), None, _limits(ON), SuspendReason.USER_PAUSED, id="person"),
    pytest.param(_row(), None, _limits(Pause(PAST, FUTURE)), SuspendReason.USER_PAUSED, id="person_until_later"),
    pytest.param(_row(), None, _limits(Pause(PAST, PAST)), None, id="person_pause_over"),
    pytest.param(_row(), None, _limits(Pause(PAST, NOW)), None, id="person_pause_ends_now"),
    pytest.param(_row(), None, _limits(Pause(PAST, "junk")), SuspendReason.USER_PAUSED, id="an_end_nobody_can_read"),
    pytest.param(_row(), None, _limits(quota=10, used=9), None, id="under_the_quota"),
    pytest.param(_row(), None, _limits(quota=10, used=10), SuspendReason.QUOTA, id="quota_used_up"),
    pytest.param(_row(), None, _limits(quota=None, used=10**15), None, id="traffic_without_a_quota"),
    pytest.param(_row(), ON, _limits(), SuspendReason.BUNDLE_PAUSED, id="subscription"),
    pytest.param(_row(ON), None, None, SuspendReason.KEY_PAUSED, id="key"),
    pytest.param(_row(expires_at=NOW), None, None, SuspendReason.EXPIRED, id="term_ends_now"),
    pytest.param(_row(expires_at=FUTURE), None, None, None, id="term_ends_later"),
    # Several at once: the widest is the one that is said.
    pytest.param(_row(ON, PAST), ON, _limits(ON, 1, 1), SuspendReason.USER_PAUSED, id="all"),
    pytest.param(_row(ON, PAST), ON, _limits(quota=1, used=1), SuspendReason.QUOTA, id="all_but_the_person"),
    pytest.param(_row(ON, PAST), ON, None, SuspendReason.BUNDLE_PAUSED, id="subscription_key_term"),
    pytest.param(_row(ON, PAST), None, None, SuspendReason.KEY_PAUSED, id="key_term"),
    # Any access of the person, without a key: what is asked before a new one is issued.
    pytest.param(None, None, _limits(ON), SuspendReason.USER_PAUSED, id="no_key_person"),
    pytest.param(None, None, None, None, id="no_key_nothing"),
])
def test_the_verdict(key: AccessRow | None, bundle: Pause | None, limits: UserLimits | None, expected: SuspendReason | None) -> None:
    assert verdict(key, bundle, limits, AT) is expected


# ── a pause closes everything, a return gives it back ─────────────────────────

async def test_a_paused_person_has_no_access_anywhere_and_gets_the_same_one_back(world: World) -> None:
    xray, awg, hy2, proxy = await world.everything()
    bundle = await world.bundle(kind=KeyBundleKind.EXTENDED)
    others = await world.xray_key(BOB), await world.awg_key(BOB), await world.hy2_key(BOB)
    singles = [xray, awg, hy2]
    children = await world.bundles_repo.list_keys_of_bundle(bundle.id)
    links = {key.id: await world.link(key) for key in singles}
    served, clients, short_ids = await world.subscription(bundle), world.clients(), world.short_ids()
    assert served and await world.all_work([*singles, *children], proxy) == {True}

    assert await world.access.pause_user(ADMIN, ANN) == Settled(stopped=9)

    assert await world.all_work([*singles, *children], proxy) == {False}
    stopped = b64decode(await world.subscription(bundle) or "").decode()
    assert "@192.0.2.1:1?" in stopped and "\n" not in stopped, "no link of a key (tests/test_subscription_reason.py)"
    assert await world.all_work(others) == {True}, "somebody else's keys"
    for key in await world.vpn_keys.list_by_owner(ANN, limit=100):
        assert (key.status, key.suspend_reason) == (VpnKeyStatus.SUSPENDED, "user_paused") and key.suspended_at
    assert (await world.access_of(proxy.id)).suspended_at
    assert world.short_ids() == short_ids, "the keys are going to return with them"
    # A second pass finds nothing to do.
    applies, seen = len(world.host.applies), len(await world.actions())
    assert await world.access.settle(ANN) == Settled() == await world.access.settle_due()
    assert (len(world.host.applies), len(await world.actions())) == (applies, seen)

    assert await world.access.resume_user(ADMIN, ANN) == Settled(returned=9)

    assert await world.all_work([*singles, *children], proxy) == {True}
    assert {key.id: await world.link(key) for key in singles} == links, "byte for byte"
    assert await world.subscription(bundle) == served
    assert sorted(world.clients(), key=str) == sorted(clients, key=str) and world.short_ids() == short_ids
    back = await world.key(awg.id)
    assert (back.client_ip, back.public_key, back.status) == (awg.client_ip, awg.public_key, VpnKeyStatus.ACTIVE)
    assert (back.suspend_reason, back.suspended_at) == (None, None)


async def test_a_subscription_leaves_and_returns_in_one_write_an_inbound(world: World) -> None:
    bundle = await world.bundle(kind=KeyBundleKind.EXTENDED)
    before = world.host.tests
    await world.access.pause_bundle(ADMIN, bundle.id)
    # VLESS TCP, then the three profiles of XHTTP: the file as it is and the new one are tested.
    assert world.host.tests - before == 4 and world.clients() == []
    await world.access.resume_bundle(ADMIN, bundle.id)
    assert world.host.tests - before == 8 and len(world.clients()) == 4


async def test_several_people_are_settled_with_one_write(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    for owner in (ANN, BOB, EVE):
        await world.xray_key(owner)
        await world.limits.set_pause(owner, paused_at=PAST, paused_until=None, actor_user_id=ADMIN, now=NOW)
    before = world.host.tests
    assert await world.access.settle_due() == Settled(stopped=3) and world.host.tests - before == 2
    # More people than are held at once: batches, nobody is left out.
    monkeypatch.setattr(module, "_PEOPLE_PER_BATCH", 2)
    world.clock.shift(days=1)
    for owner in (ANN, BOB, EVE):
        await world.limits.set_pause(owner, paused_at=None, paused_until=None, actor_user_id=ADMIN, now=NOW)
    assert await world.access.settle_many([BOB, ANN, EVE, ANN]) == Settled(returned=3) and len(world.clients()) == 3


async def test_a_pause_of_a_subscription_or_of_a_key_is_only_that(world: World) -> None:
    single, bundle = await world.xray_key(), await world.bundle()
    children = await world.bundles_repo.list_keys_of_bundle(bundle.id)
    await world.access.pause_bundle(ADMIN, bundle.id)
    assert await world.works(single) and await world.all_work(children) == {False}
    assert (await world.key(children[0].id)).suspend_reason == "bundle_paused"
    assert (await world.bundles_repo.get_by_id(bundle.id)).status is KeyBundleStatus.ACTIVE  # type: ignore[union-attr]

    await world.access.pause_key(ADMIN, single.id)
    assert not await world.works(single) and (await world.key(single.id)).suspend_reason == "key_paused"
    await world.access.resume_key(ADMIN, single.id)
    assert await world.works(single) and await world.all_work(children) == {False}


async def test_a_pause_ends_by_itself(world: World) -> None:
    key = await world.hy2_key()
    until = AT + timedelta(days=7)
    assert await world.access.pause_user(ADMIN, ANN, until) == Settled(stopped=1)
    assert (await world.limits_of()).paused_until == until.isoformat()
    world.clock.shift(days=6, hours=23, minutes=59)
    assert await world.access.settle_due() == Settled()
    world.clock.shift(minutes=1)
    assert await world.access.settle_due() == Settled(returned=1) and await world.works(key)
    assert (await world.details("access_resumed")) == {"active": [f"hysteria2 {key.id}"], "actor": None}


async def test_two_reasons_at_once(world: World) -> None:
    """The key returns when neither holds, and says the one that still does."""
    key = await world.xray_key()
    await world.access.pause_user(ADMIN, ANN)
    before = world.host.tests
    assert await world.access.pause_key(ADMIN, key.id) == Settled()
    assert (await world.key(key.id)).suspend_reason == "user_paused", "the wider one"

    assert await world.access.resume_user(ADMIN, ANN) == Settled()
    kept = await world.key(key.id)
    assert (kept.status, kept.suspend_reason) == (VpnKeyStatus.SUSPENDED, "key_paused") and kept.suspended_at
    assert world.host.tests == before, "Xray is not told of a new reason"
    assert await world.details("access_suspend_reason_changed") == {"key_paused": [f"xray {key.id}"], "actor": ADMIN}

    assert await world.access.resume_key(ADMIN, key.id) == Settled(returned=1) and await world.works(key)


async def test_a_pause_given_another_end_is_the_same_pause(world: World) -> None:
    await world.access.pause_user(ADMIN, ANN)
    world.clock.shift(days=1)
    await world.access.pause_user(MOD, ANN, AT + timedelta(days=5))
    limits = await world.limits_of()
    assert (limits.paused_at, limits.paused_until, limits.updated_by) == (NOW, (AT + timedelta(days=5)).isoformat(), MOD)
    world.clock.shift(days=10)
    await world.access.pause_user(ADMIN, ANN)
    assert (await world.limits_of()).paused_at == world.clock.now(), "a new one"


@pytest.mark.parametrize("until", [AT, AT - timedelta(days=1)], ids=["now", "yesterday"])
async def test_a_pause_ends_later(world: World, until: datetime) -> None:
    key, bundle = await world.hy2_key(), await world.bundle()
    for pause in (world.access.pause_user(ADMIN, ANN, until), world.access.pause_key(ADMIN, key.id, until),
                  world.access.pause_bundle(ADMIN, bundle.id, until)):
        with pytest.raises(InvalidOperation) as refused:
            await pause
        assert refused.value.key == "err_pause_in_past"
    assert await world.works(key)


# ── a failure between the database and a backend ──────────────────────────────

async def test_a_backend_that_is_down_is_told_later_and_the_person_is_out_at_once(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    keys = xray, awg, hy2, proxy = await world.everything()
    world.host.down = world.shell.down = world.core.down = world.linux.down = True
    with caplog.at_level(logging.DEBUG, LOGGER):
        assert await world.access.pause_user(ADMIN, ANN) == Settled(stopped=4, waiting=4)
        # Hysteria2 asks the database, so that one is closed whatever its API says.
        assert not await world.works(hy2) and await world.works(xray) and await world.works(awg) and world.linux.lets_in(proxy)
        for key in (xray, awg, hy2):
            stored = await world.key(key.id)
            assert (stored.status, stored.suspended_at) == (VpnKeyStatus.SUSPENDED, None)
        assert await world.access.settle_due() == Settled(waiting=4)
    # One warning a backend, not one a minute.
    assert [record.levelname for record in caplog.records if "did not take" in record.message] == ["WARNING"] * 4 + ["DEBUG"] * 4

    world.host.down = world.shell.down = world.core.down = world.linux.down = False
    caplog.clear()
    with caplog.at_level(logging.INFO, LOGGER):
        assert await world.access.settle_due() == Settled()
    assert sum("takes the changes again" in record.message for record in caplog.records) == 4
    assert await world.all_work(keys[:3], proxy) == {False}
    assert all([(await world.key(key.id)).suspended_at for key in (xray, awg, hy2)])
    assert (await world.actions()).count("access_suspended") == 1, "stopped once"


async def test_a_return_a_backend_did_not_take_is_repeated(world: World) -> None:
    xray, awg, hy2, proxy = await world.everything()
    links = [await world.link(key) for key in (xray, awg, hy2)]
    await world.access.pause_user(ADMIN, ANN)
    world.host.down = world.shell.down = world.linux.down = True

    assert await world.access.resume_user(ADMIN, ANN) == Settled(returned=1, waiting=3)
    # Not active yet: a link that does not work is not shown, and the state says what is left to do.
    for key in (xray, awg):
        stored = await world.key(key.id)
        assert (stored.status, stored.suspended_at) == (VpnKeyStatus.SUSPENDED, None)
    assert (await world.access_of(proxy.id)).status is ProxyAccessStatus.SUSPENDED

    world.host.down = world.shell.down = world.linux.down = False
    assert await world.access.settle_due() == Settled(returned=3)
    assert await world.all_work([xray, awg, hy2], proxy) == {True}
    assert [await world.link(key) for key in (xray, awg, hy2)] == links


async def test_a_return_interrupted_after_the_backend_took_the_client(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The bot dies between Xray and the database: the client is in the config, the key is suspended."""
    key = await world.xray_key()
    link = await world.link(key)
    await world.access.pause_user(ADMIN, ANN)
    with monkeypatch.context() as patched:
        async def dies(*_: Any) -> list[int]:
            raise RuntimeError("killed")
        patched.setattr(world.vpn_keys, "mark_resumed", dies)
        assert await world.access.resume_user(ADMIN, ANN) == Settled(waiting=1)
    assert await world.works(key) and (await world.key(key.id)).status is VpnKeyStatus.SUSPENDED
    # The next start: the reconcile takes a client of a key that is not active out, then the key returns whole.
    await world.xray.startup_reconcile()
    assert not await world.works(key)
    assert (await world.key(key.id)).status is VpnKeyStatus.SUSPENDED, "not apply_failed: the key is not lost"
    assert await world.access.settle_start() == Settled(returned=1)
    assert await world.works(key) and await world.link(key) == link


async def test_a_stop_interrupted_before_the_backend_is_finished_by_the_reconcile(world: World) -> None:
    key = await world.xray_key()
    await world.vpn_keys.mark_suspended({key.id: "user_paused"}, NOW)  # and the bot died
    await world.xray.startup_reconcile()
    assert not await world.works(key)


async def test_the_start_closes_the_suspended_once_more(world: World) -> None:
    """A database from a backup says «closed» of an access that is open on this host by now."""
    xray, awg, hy2, proxy = await world.everything()
    await world.access.pause_user(ADMIN, ANN)
    config, peers = world.config.read_text(encoding="utf-8"), dict(world.shell.runtime)
    await world.access.resume_user(ADMIN, ANN)
    await world.access.pause_user(ADMIN, ANN)
    world.linux.locked.clear()
    world.shell.runtime[str(awg.public_key)] = "10.0.0.2/32"
    assert await world.access.settle_due() == Settled(), "nothing to say that they are open"
    await world.access.settle_start()
    assert await world.all_work([xray, awg, hy2], proxy) == {False}
    assert world.config.read_text(encoding="utf-8") == config and world.shell.runtime == peers


async def test_a_key_revoked_meanwhile_does_not_return(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    key = await world.hy2_key()
    await world.access.pause_user(ADMIN, ANN)
    listed = world.vpn_keys.list_suspended

    async def after_a_revoke(*args: Any) -> list[VpnKey]:
        found = await listed(*args)
        await world.vpn_keys.mark_revoked(key.id, ADMIN, NOW)
        return found

    monkeypatch.setattr(world.vpn_keys, "list_suspended", after_a_revoke)
    await world.access.resume_user(ADMIN, ANN)
    assert (await world.key(key.id)).status is VpnKeyStatus.REVOKED and not await world.works(key)


async def test_a_degraded_backend_waits_for_its_recovery(world: World) -> None:
    key = await world.xray_key()
    world.health.mark_degraded(VpnKeyType.XRAY, "reload failed")
    assert await world.access.pause_user(ADMIN, ANN) == Settled(stopped=1, waiting=1) and await world.works(key)
    world.health.mark_healthy(VpnKeyType.XRAY)
    await world.access.settle_due()
    assert not await world.works(key)


# ── the term ──────────────────────────────────────────────────────────────────

async def test_a_longer_term_brings_an_expired_key_back(world: World) -> None:
    ends = AT + timedelta(days=2)
    key = await world.xray_key(expires_at=ends.isoformat())
    link = await world.link(key)
    world.clock.shift(days=3)
    assert await world.expiry.suspend_expired_keys() == 1 and not await world.works(key)
    assert await world.vpn_keys.list_expired_untold(world.clock.now(), 10) == []

    # From now, not from the term that has passed.
    assert await world.access.set_key_expiry(ADMIN, key.id, timedelta(days=30)) == Settled(returned=1)
    back = await world.key(key.id)
    assert back.expires_at == (AT + timedelta(days=33)).isoformat()
    assert await world.works(key) and await world.link(back) == link
    # The owner is told of the new term like of the first one: the reminders and the end.
    row = await world.db.conn.execute_fetchone("SELECT expiry_notified_days FROM vpn_keys WHERE id = ?", (key.id,))
    assert row is not None and row[0] is None
    # And from the term while it lasts.
    await world.access.set_key_expiry(ADMIN, key.id, timedelta(days=7))
    assert (await world.key(key.id)).expires_at == (AT + timedelta(days=40)).isoformat()
    until = datetime(2027, 3, 1, tzinfo=UTC)
    await world.access.set_key_expiry(ADMIN, key.id, until)
    assert (await world.key(key.id)).expires_at == until.isoformat()
    assert await world.details("vpn_key_expiry_changed") == {
        "owner_user_id": ANN, "from": [(AT + timedelta(days=40)).isoformat()], "to": until.isoformat(), "keys": 1, "actor": ADMIN}
    await world.access.set_key_expiry(ADMIN, key.id, None)
    assert (await world.key(key.id)).expires_at is None


async def test_the_keys_of_a_subscription_get_one_term(world: World) -> None:
    bundle = await world.bundle(expires_at=FUTURE)
    children = await world.bundles_repo.list_keys_of_bundle(bundle.id)
    longest = AT + timedelta(days=5)
    await world.vpn_keys.set_expiry([children[0].id], longest.isoformat(), NOW)
    await world.access.set_bundle_expiry(ADMIN, bundle.id, timedelta(days=30))
    assert {key.expires_at for key in await world.bundles_repo.list_keys_of_bundle(bundle.id)} == {
        (longest + timedelta(days=30)).isoformat()}
    with pytest.raises(InvalidOperation) as refused:
        await world.access.set_key_expiry(ADMIN, children[0].id, timedelta(days=1))
    assert refused.value.key == "err_expiry_of_bundle_key"
    for key in children:
        await world.vpn_keys.mark_revoked(key.id, ADMIN, NOW)
    with pytest.raises(InvalidOperation) as refused:
        await world.access.set_bundle_expiry(ADMIN, bundle.id, None)
    assert refused.value.key == "err_expiry_no_keys"


async def test_the_term_of_a_person_is_changed_for_all_or_for_nothing(world: World) -> None:
    near, far = await world.hy2_key(expires_at=FUTURE), await world.hy2_key()
    await world.access.set_key_expiry(ADMIN, far.id, timedelta(days=350))
    bundle = await world.bundle()
    before = {key.id: key.expires_at for key in await world.vpn_keys.list_by_owner(ANN, limit=100)}
    with pytest.raises(InvalidOperation) as refused:
        await world.access.set_user_expiry(ADMIN, ANN, timedelta(days=30))
    assert refused.value.key == "err_expiry_out_of_reach"
    assert {key.id: key.expires_at for key in await world.vpn_keys.list_by_owner(ANN, limit=100)} == before
    with pytest.raises(AccessDenied):
        await world.access.set_user_expiry(MOD, ANN, None)
    with pytest.raises(InvalidOperation) as refused:
        await world.access.set_user_expiry(ADMIN, BOB, None)
    assert refused.value.key == "err_expiry_nothing"
    # What nobody can extend any more is no part of it.
    await world.hysteria.revoke_hysteria2_key_system(far.id, actor_user_id=ADMIN)
    await world.access.set_user_expiry(ADMIN, ANN, timedelta(days=30))
    after = {key.id: key.expires_at for key in await world.vpn_keys.list_by_owner(ANN, limit=100)}
    assert after == {**before, near.id: (datetime.fromisoformat(FUTURE) + timedelta(days=30)).isoformat()}
    assert (await world.details("user_expiry_changed"))["to"].keys() == {f"key {near.id}"} and bundle.id
    # Nothing has a term: the days are for everything.
    await world.access.set_user_expiry(ADMIN, ANN, None)
    await world.access.set_user_expiry(ADMIN, ANN, timedelta(days=30))
    left = [key for key in await world.vpn_keys.list_by_owner(ANN, limit=100) if key.status is VpnKeyStatus.ACTIVE]
    assert len(left) == 3 and {key.expires_at for key in left} == {(AT + timedelta(days=30)).isoformat()}


@pytest.mark.parametrize("term", [timedelta(0), timedelta(days=-3), AT, timedelta(days=366), timedelta(days=10**8),
                                  datetime(9999, 1, 1, tzinfo=UTC)],
                         ids=["none", "back", "now", "too_long", "beyond_every_calendar", "far_date"])
async def test_a_term_is_in_reach(world: World, term: timedelta | datetime) -> None:
    key = await world.hy2_key()
    with pytest.raises(InvalidOperation) as refused:
        await world.access.set_key_expiry(ADMIN, key.id, term)
    assert (refused.value.key, refused.value.params) == ("err_expiry_out_of_reach", {"days": 365})


async def test_without_the_check_of_the_terms_no_term_closes_a_key(world: World) -> None:
    """KEY_EXPIRY_CHECK_INTERVAL = 0: as before, nothing expires; what was closed stays closed."""
    first = await world.hy2_key(expires_at=FUTURE)
    second = await world.hy2_key(expires_at=FUTURE)
    world.clock.shift(hours=2)
    await world.access.settle(ANN)
    assert (await world.key(first.id)).suspend_reason == "expired"
    await world.vpn_keys.mark_resumed([second.id], NOW)
    world.change(key_expiry_check_interval=0)
    assert await world.access.settle(ANN) == Settled()
    assert not await world.works(first) and await world.works(second)


# ── who may ───────────────────────────────────────────────────────────────────

async def test_a_moderator_pauses_people_and_nobody_of_the_staff(world: World) -> None:
    other_mod = 301
    await world.users_repo.upsert_profile(world.profile(other_mod), UserRole.MODERATOR, NOW)
    key, bundle = await world.hy2_key(), await world.bundle()
    for done in (world.access.pause_user(MOD, ANN), world.access.resume_user(MOD, ANN), world.access.pause_key(MOD, key.id),
                 world.access.resume_key(MOD, key.id), world.access.pause_bundle(MOD, bundle.id),
                 world.access.resume_bundle(MOD, bundle.id)):
        await done
    assert await world.works(key)
    for staff in (other_mod, ADMIN):
        with pytest.raises(AccessDenied) as refused:
            await world.access.pause_user(MOD, staff)
        assert refused.value.key == "err_moderator_pauses_staff"
    # The quota and the term are the superadmin's; nobody else is staff at all.
    for call in (world.access.set_quota(MOD, ANN, 1, QuotaPeriod.DAY), world.access.clear_quota(MOD, ANN),
                 world.access.reset_usage(MOD, ANN), world.access.set_key_expiry(MOD, key.id, None),
                 world.access.set_bundle_expiry(MOD, bundle.id, None), world.access.pause_user(ANN, BOB),
                 world.access.pause_key(ANN, key.id), world.access.resume_user(BOB, BOB)):
        with pytest.raises(AccessDenied):
            await call


async def test_the_pause_is_written_down(world: World) -> None:
    key, bundle = await world.hy2_key(), await world.bundle()
    children = [child.id for child in await world.bundles_repo.list_keys_of_bundle(bundle.id)]
    since = len(await world.actions())
    await world.access.pause_user(MOD, ANN, AT + timedelta(days=1))
    assert await world.details("user_paused") == {"until": (AT + timedelta(days=1)).isoformat(), "actor": MOD}
    stopped = await world.details("access_suspended")
    assert stopped["actor"] == MOD and set(stopped["user_paused"]) == {
        f"hysteria2 {key.id}", f"xray {children[0]}", f"hysteria2 {children[1]}"}
    await world.access.resume_user(MOD, ANN)
    await world.access.resume_user(MOD, ANN)  # not paused any more: nothing to write
    assert (await world.actions(since=since)) == ["user_paused", "access_suspended", "user_resumed", "access_resumed"]
    for _ in range(2):
        await world.access.resume_key(ADMIN, key.id)
        await world.access.resume_bundle(ADMIN, bundle.id)
    assert await world.actions(since=since + 4) == []
    await world.access.pause_key(ADMIN, key.id)
    await world.access.resume_key(ADMIN, key.id)
    await world.access.pause_bundle(ADMIN, bundle.id)
    await world.access.resume_bundle(ADMIN, bundle.id)
    assert [name for name in await world.actions() if name.startswith(("vpn_key_", "key_bundle_"))][-4:] == [
        "vpn_key_paused", "vpn_key_resumed", "key_bundle_paused", "key_bundle_resumed"]
    assert await world.details("key_bundle_paused") == {"owner_user_id": ANN, "until": None, "actor": ADMIN}


async def test_only_what_is_in_use_is_paused_or_extended(world: World) -> None:
    key, bundle = await world.hy2_key(), await world.bundle()
    await world.hysteria.revoke(ADMIN, key.id)
    await world.bundles.revoke_bundle(ADMIN, bundle.id)
    for call in (world.access.pause_key(ADMIN, key.id), world.access.resume_key(ADMIN, key.id),
                 world.access.set_key_expiry(ADMIN, key.id, None)):
        with pytest.raises(InvalidOperation) as refused:
            await call
        assert refused.value.key == "err_access_key_not_standing"
    for call in (world.access.pause_bundle(ADMIN, bundle.id), world.access.resume_bundle(ADMIN, bundle.id),
                 world.access.set_bundle_expiry(ADMIN, bundle.id, None)):
        with pytest.raises(InvalidOperation) as refused:
            await call
        assert refused.value.key == "err_access_bundle_not_standing"
    for call in (world.access.pause_key(ADMIN, 999), world.access.pause_bundle(ADMIN, 999), world.access.pause_user(ADMIN, 999),
                 world.access.set_quota(ADMIN, 999, 1, QuotaPeriod.DAY)):
        with pytest.raises(NotFound):
            await call


# ── nothing new for whoever is stopped ────────────────────────────────────────

async def test_nothing_is_issued_to_a_paused_person(world: World) -> None:
    await world.access.pause_user(ADMIN, ANN)
    for issue in (world.xray_key(), world.awg_key(), world.hy2_key(), world.proxy(), world.bundle()):
        with pytest.raises(InvalidOperation) as refused:
            await issue
        assert refused.value.key == "err_access_paused"
    assert await world.vpn_keys.list_by_owner(ANN, limit=10) == [] and world.linux.passwords == {}
    assert await world.works(await world.hy2_key(BOB))


async def test_a_suspended_proxy_is_neither_shown_nor_replaced(world: World) -> None:
    proxy = await world.proxy()
    await world.access.pause_user(ADMIN, ANN)
    for call in (world.socks5.issue_socks5_proxy(ANN, world.profile(ANN)), world.socks5.get_socks5_proxy_config(ANN)):
        with pytest.raises(InvalidOperation) as refused:
            await call
        assert refused.value.key in ("err_access_paused", "err_socks5_suspended")
    await world.access.resume_user(ADMIN, ANN)
    assert (await world.socks5.get_socks5_proxy_config(ANN)).payload == proxy.payload


# ── the minute pass ───────────────────────────────────────────────────────────

async def test_the_loop_outlives_a_failed_pass(caplog: pytest.LogCaptureFixture) -> None:
    calls = 0
    done = asyncio.Event()

    class Service:
        async def settle_due(self) -> Settled:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise RuntimeError("database is locked")
            done.set()
            return Settled()

    task = asyncio.create_task(access_state_loop(Service(), interval=0))  # type: ignore[arg-type]
    with caplog.at_level(logging.WARNING, LOGGER):
        await asyncio.wait_for(done.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert [record.message for record in caplog.records] == ["Access state: the pass failed"]


async def test_an_idle_pass_writes_nothing(world: World) -> None:
    await world.everything()
    await world.access.pause_user(ADMIN, BOB)
    before = world.db.conn.total_changes, len(world.linux.calls), len(world.host.applies)
    assert await world.access.settle_due() == Settled()
    assert (world.db.conn.total_changes, len(world.linux.calls), len(world.host.applies)) == before


async def test_the_clock_must_give_a_time(world: World) -> None:
    world.clock.value = "now"
    with pytest.raises(RuntimeError, match="gave no time"):
        await world.access.settle_due()


def test_the_statuses_an_issued_key_has() -> None:
    assert ISSUED_KEY_STATUSES == {VpnKeyStatus.ACTIVE, VpnKeyStatus.SUSPENDED}
    limits = _limits(quota=5, used=3)
    assert replace(limits, used_up_bytes=2).quota_exhausted and limits.used_bytes == 3
