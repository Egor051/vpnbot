"""Every place that looks at the status of a key or a proxy (docs/access-limits.md): a suspended access
is neither forgotten nor taken for a broken one, and each backend gets it out and back in its own way."""

from __future__ import annotations

import asyncio
import ipaddress
import json
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from access_world import ADMIN, ANN, BOB, MB, MOD, NOW, World
from conftest import make_relay, relay_snapshot
from test_rotation_bot import ask, run_of

from bot.formatters import dashboard_text, key_detail_text, key_status_text, proxy_admin_combined_text
from bot.keyboards.keys import key_actions_keyboard, keys_list_keyboard
from i18n import t, use_locale
from models.dto import ProxyAdminStats, ProxyLifecycleStats, RecipientFilter
from models.enums import (
    KeyBundleKind,
    KeyBundleStatus,
    ProxyAccessStatus,
    UserRole,
    VpnKeyStatus,
    VpnKeyType,
)
from repositories.dashboard import DashboardRepository, TrafficTotals, TrafficWindows
from repositories.failover import FailoverRepository
from repositories.key_templates import KeyTemplateRepository
from repositories.key_types import KeyTypeRepository
from repositories.relays import RelayRepository
from services.access_state import Settled
from services.compromise import CompromiseService
from services.dashboard import DashboardSnapshot
from services.key_bundles import ReconcileOutcome, ReconcileSkipReason, ServerMembersAction
from services.reality_rotation import RealityRotationService
from warp.state import WarpState

OLD_SID, NEW_SID = "ab12cd34", "ef567890"


@pytest.fixture
async def world(tmp_path: Path) -> AsyncIterator[World]:
    world = await World.open(tmp_path)
    yield world
    await world.db.close()


@pytest.fixture
async def shared(tmp_path: Path) -> AsyncIterator[World]:
    """Every key stores the one shortId of the server (XRAY_MANAGE_SHORT_IDS=false)."""
    world = await World.open(tmp_path, xray_manage_short_ids=False, xray_short_id=OLD_SID)
    yield world
    await world.db.close()


def test_the_app_wires_the_access_state() -> None:
    text = (Path(__file__).resolve().parents[1] / "bot" / "app.py").read_text(encoding="utf-8")
    for wired in ("issuer.access = access_state_service", "access_state_service.hold_bundles = key_bundle_service.still",
                  "traffic_stats_service.begin_periods = access_state_service.begin_periods",
                  "       traffic=traffic_stats_service,",
                  "access_state_service.tell = access_notifier.put", "access_notifier.bot = bot",
                  "backend_recovery.after_ok = access_state_service.settle_due"):
        assert f" {wired}\n" in text, wired


async def _relay(world: World, *names: str) -> None:
    """Relays in the database and in the catalogue, whose keys subscriptions get."""
    for name in names:
        await RelayRepository(world.db).create(name=name, label=name, host=f"{name}.example.net", now=NOW, in_subscriptions=True,
                                               source_ips=(ipaddress.IPv4Network("198.51.100.7/32"),))
    world.relays.replace(relay_snapshot(*(make_relay(number, name, label=name) for number, name in enumerate(names, 1))))


# ── the backends ──────────────────────────────────────────────────────────────

async def test_the_address_of_a_suspended_key_stays_its_own(world: World) -> None:
    key = await world.awg_key()
    await world.access.pause_user(ADMIN, ANN)
    assert (await world.awg_key(BOB)).client_ip != key.client_ip
    await world.access.resume_user(ADMIN, ANN)
    assert await world.works(key) and world.shell.runtime[str(key.public_key)] == f"{key.client_ip}/32"


async def test_a_key_that_cannot_return_does_not_hold_the_others(world: World) -> None:
    broken, whole, lost, fine = await world.awg_key(), await world.awg_key(), await world.xray_key(), await world.xray_key()
    await world.access.pause_user(ADMIN, ANN)
    async with world.db.transaction():
        await world.db.conn.execute("UPDATE vpn_keys SET public_key = NULL, client_ip = NULL, uuid = NULL, payload_json = '{}' "
                                    "WHERE id IN (?, ?)", (broken.id, lost.id))
    assert await world.access.resume_user(ADMIN, ANN) == Settled(returned=2, waiting=2)
    assert await world.all_work([whole, fine]) == {True}
    assert {(await world.key(key.id)).status for key in (broken, lost)} == {VpnKeyStatus.SUSPENDED}


async def test_a_damaged_key_is_closed_by_its_label(world: World) -> None:
    key = await world.xray_key()
    async with world.db.transaction():
        await world.db.conn.execute("UPDATE vpn_keys SET uuid = NULL, payload_json = '{}' WHERE id = ?", (key.id,))
    assert await world.access.pause_user(ADMIN, ANN) == Settled(stopped=1) and not await world.works(key)


async def test_a_label_somebody_else_has_does_not_return(world: World) -> None:
    key = await world.xray_key()
    await world.access.pause_user(ADMIN, ANN)
    config = json.loads(world.config.read_text(encoding="utf-8"))
    config["inbounds"][0]["settings"]["clients"].append(
        {"id": "00000000-0000-4000-8000-0000000000ff", "email": key.email_label, "flow": "xtls-rprx-vision"})
    world.config.write_text(json.dumps(config), encoding="utf-8")
    assert await world.access.resume_user(ADMIN, ANN) == Settled(waiting=1)
    assert not await world.works(key) and (await world.key(key.id)).status is VpnKeyStatus.SUSPENDED


async def test_hysteria2_ends_every_session_of_a_key(world: World) -> None:
    """One kick ends one session, at its next traffic: the next pass looks again."""
    phone, laptop, idle = await world.hy2_key(), await world.hy2_key(BOB), await world.hy2_key()
    label = str(phone.email_label)
    world.core.sessions = {label: 2, str(laptop.email_label): 1}
    await world.access.pause_user(ADMIN, ANN)
    assert world.core.kicked == [[label]], "neither somebody else nor who is not online"
    assert (await world.key(idle.id)).suspended_at and not (await world.key(phone.id)).suspended_at

    assert world.core.move(label) is False
    await world.access.settle_due()
    assert world.core.kicked == [[label]] * 2 and not (await world.key(phone.id)).suspended_at
    assert world.core.move(label) is False
    await world.access.settle_due()
    assert (await world.key(phone.id)).suspended_at and len(world.core.kicked) == 2
    # No kick is left behind for the first connection after the return.
    await world.access.resume_user(ADMIN, ANN)
    world.core.sessions[label] = 1
    assert world.core.move(label, down=1) is True


async def test_hysteria2_without_its_api_is_closed_by_the_database(world: World) -> None:
    key = await world.hy2_key()
    world.hysteria.stats = None
    assert await world.access.pause_user(ADMIN, ANN) == Settled(stopped=1)
    assert not await world.works(key) and (await world.key(key.id)).suspended_at


async def test_a_proxy_whose_linux_user_is_gone(world: World) -> None:
    proxy = await world.proxy()
    login = str(proxy.payload["login"])
    del world.linux.passwords[login]
    assert await world.access.pause_user(ADMIN, ANN) == Settled(stopped=1)
    assert (await world.access_of(proxy.id)).suspended_at, "nobody to log in as"
    assert await world.access.resume_user(ADMIN, ANN) == Settled(returned=1)
    assert world.linux.lets_in(proxy) and world.linux.calls[-1] == "create"


async def test_the_reconciles_of_a_start_know_a_suspended_access(world: World) -> None:
    """Its peer or client may still be there: it is taken out, and is no stranger."""
    xray, awg, _hy2, proxy = await world.everything()
    config, peers = world.config.read_text(encoding="utf-8"), world.settings.awg_config_path.read_text(encoding="utf-8")
    runtime = dict(world.shell.runtime)
    await world.access.pause_user(ADMIN, ANN)
    world.config.write_text(config, encoding="utf-8")
    world.settings.awg_config_path.write_text(peers, encoding="utf-8")
    world.shell.runtime.update(runtime)
    for reconcile in (world.xray.startup_reconcile, world.awg.startup_reconcile, world.socks5.reconcile_socks5_state):
        assert (await reconcile())["failed"] == 0
    assert await world.all_work([xray, awg], proxy) == {False}
    assert not [status for status in world.health.snapshot() if status.degraded]


# ── REALITY and the compromise ────────────────────────────────────────────────

def _reality(world: World) -> RealityRotationService:
    clock: Any = world.clock
    return RealityRotationService(store=world.db, settings=world.settings, vpn_keys=world.vpn_keys,
                                  failover=FailoverRepository(world.db), users=world.users, audit=world.audit, clock=clock,
                                  answer_dir=world.config.parent / "answers")


def _server_takes(world: World, short_id: str) -> None:
    """What the helper does to config.json and .env: the new shortId alone."""
    config = json.loads(world.config.read_text(encoding="utf-8"))
    for inbound in config["inbounds"]:
        if "realitySettings" in inbound["streamSettings"]:
            inbound["streamSettings"]["realitySettings"]["shortIds"] = [short_id]
    world.config.write_text(json.dumps(config), encoding="utf-8")


async def test_a_key_returns_with_the_short_id_it_got_on_the_pause(shared: World) -> None:
    key, bundle = await shared.xray_key(), await shared.bundle()
    assert f"sid={OLD_SID}" in await shared.link(key)
    await shared.access.pause_user(ADMIN, ANN)
    reality = _reality(shared)
    run = run_of("reality", {"stage": "rotate", "key": "1", "sid": "1", "grace": "0"}, state="succeeded")
    plan = await reality.asks.answer_now(run, ask("plan", stage="rotate", sid=1, old_sid=OLD_SID, new_sid=NEW_SID))
    assert plan["keys"] == 2 and plan["owners"] == 1
    assert (await reality.asks.answer_now(run, ask("apply", old_sid=OLD_SID, new_sid=NEW_SID)))["ok"]
    _server_takes(shared, NEW_SID)
    await reality.after_finish(run)
    assert await reality.notice_keys({"with_relays": True}) == [(ANN, key.id, "xray")], "its owner has to import it anew"

    await shared.access.resume_user(ADMIN, ANN)
    assert await shared.works(key) and f"sid={NEW_SID}" in await shared.link(key)
    assert await shared.subscription(bundle) and set(shared.short_ids()) == {NEW_SID}, "the old one is not brought back"


async def test_an_expired_key_is_not_somebody_s_to_import_anew(shared: World) -> None:
    key = await shared.xray_key(expires_at=(world_day := "2026-12-31T00:00:00+00:00"))
    shared.clock.shift(days=2)
    await shared.expiry.suspend_expired_keys()
    assert (await shared.key(key.id)).expires_at == world_day
    assert await _reality(shared).notice_keys({"with_relays": True}) == []


async def test_a_leaked_secret_does_not_come_back(shared: World) -> None:
    hy2, proxy, xray = await shared.hy2_key(), await shared.proxy(), await shared.xray_key()
    bundle = await shared.bundle()
    await shared.access.pause_user(ADMIN, ANN)
    clock: Any = shared.clock
    compromise = CompromiseService(
        store=shared.db, vpn_keys=shared.vpn_keys, bundles=shared.bundles_repo, accesses=shared.accesses,
        failover=FailoverRepository(shared.db), users=shared.users, audit=shared.audit, clock=clock,
        answer_dir=shared.config.parent / "answers", hysteria=shared.hysteria, socks5=shared.socks5, reality=_reality(shared))
    every = {"hy2": "1", "socks5": "1", "subs": "1", "reality": "1"}
    preview = await compromise.preview(ADMIN, list(every))
    assert (preview.hy2_keys, preview.socks5, preview.subs, preview.count("xray")) == (2, 1, 1, 1)
    answer = await compromise.asks.answer_now(run_of("compromise", every), ask("apply", old_sid=OLD_SID, new_sid=NEW_SID))
    assert answer["ok"], answer
    assert not shared.linux.lets_in(proxy) and str(proxy.payload["login"]) in shared.linux.locked, "still closed"

    _server_takes(shared, NEW_SID)
    await shared.access.resume_user(ADMIN, ANN)
    new_hy2, new_proxy = await shared.key(hy2.id), await shared.access_of(proxy.id)
    assert not await shared.works(hy2) and await shared.works(new_hy2), "only the new password"
    assert not shared.linux.lets_in(proxy) and shared.linux.lets_in(new_proxy)
    assert f"sid={NEW_SID}" in await shared.link(xray)
    assert await shared.subscription(bundle) is None, "the old address of the subscription"
    fresh = await shared.bundles_repo.get_by_id(bundle.id)
    assert fresh is not None and await shared.subscription(fresh)


# ── subscriptions ─────────────────────────────────────────────────────────────

async def _statuses(world: World, bundle_id: int) -> set[VpnKeyStatus]:
    return {key.status for key in await world.bundles_repo.list_keys_of_bundle(bundle_id)}


async def test_a_paused_subscription_is_left_alone(world: World) -> None:
    bundle = await world.bundle(kind=KeyBundleKind.EXTENDED)
    await world.access.pause_bundle(ADMIN, bundle.id)
    await _relay(world, "de")
    for result in (await world.bundles.reconcile_composition(bundle.id, actor_user_id=ADMIN),
                   *(await world.bundles.reconcile_all(actor_user_id=ADMIN)).results,
                   *(await world.bundles.reconcile_server_members("de", ServerMembersAction.ADD, actor_user_id=ADMIN)).results):
        assert (result.outcome, result.skip_reason) == (ReconcileOutcome.SKIPPED, ReconcileSkipReason.SUSPENDED)
    assert await _statuses(world, bundle.id) == {VpnKeyStatus.SUSPENDED}
    # Once back it gets what it lacks.
    await world.access.resume_bundle(ADMIN, bundle.id)
    added = await world.bundles.reconcile_composition(bundle.id, actor_user_id=ADMIN)
    assert added.outcome is ReconcileOutcome.APPLIED and await _statuses(world, bundle.id) == {VpnKeyStatus.ACTIVE}
    assert len(await world.bundles_repo.list_keys_of_bundle(bundle.id)) == 10


async def test_one_paused_key_is_reason_enough(world: World) -> None:
    bundle = await world.bundle()
    child = (await world.bundles_repo.list_keys_of_bundle(bundle.id))[0]
    await world.access.pause_key(ADMIN, child.id)
    result = await world.bundles.reconcile_composition(bundle.id, actor_user_id=ADMIN)
    assert result.skip_reason is ReconcileSkipReason.SUSPENDED and await world.subscription(bundle), "the other key is served"


async def test_an_expired_subscription_says_so(world: World) -> None:
    bundle = await world.bundle(expires_at="2026-12-31T00:00:00+00:00")
    world.clock.shift(days=2)
    await world.expiry.suspend_expired_keys()
    result = await world.bundles.reconcile_composition(bundle.id, actor_user_id=ADMIN)
    assert result.skip_reason is ReconcileSkipReason.EXPIRED


async def test_a_key_on_its_way_into_a_subscription_gets_the_new_term(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The subscription is given the key it lacks, and an admin makes its term longer meanwhile."""
    bundle = await world.bundle(expires_at="2026-12-31T00:00:00+00:00")
    lost = next(key for key in await world.bundles_repo.list_keys_of_bundle(bundle.id) if key.key_type is VpnKeyType.HYSTERIA2)
    await world.hysteria.delete_hysteria2_key(ADMIN, lost.id)
    issue, asked = world.hysteria.issue, []

    async def slowly(*args: Any, **options: Any) -> Any:
        asked.append(asyncio.create_task(world.access.set_bundle_expiry(ADMIN, bundle.id, timedelta(days=30))))
        await asyncio.wait(asked, timeout=0.1)  # it goes as far as it can
        return await issue(*args, **options)

    monkeypatch.setattr(world.hysteria, "issue", slowly)
    added = await world.bundles.reconcile_composition(bundle.id, actor_user_id=ADMIN)
    await asked[0]
    keys = await world.bundles_repo.list_keys_of_bundle(bundle.id)
    assert added.outcome is ReconcileOutcome.APPLIED and len(keys) == 2
    assert {key.expires_at for key in keys} == {"2027-01-30T00:00:00+00:00"}


async def test_closing_a_server_takes_the_suspended_keys_along(world: World) -> None:
    await _relay(world, "de")
    both = await world.bundle()
    assert len(await world.bundles_repo.list_keys_of_bundle(both.id)) == 4
    await world.access.pause_user(ADMIN, ANN)

    async def close(server: str | None) -> Any:
        return (await world.bundles.reconcile_server_members(server, ServerMembersAction.REMOVE, actor_user_id=ADMIN)).results[0]

    assert (await close("de")).outcome is ReconcileOutcome.APPLIED
    left = await world.bundles_repo.list_keys_of_bundle(both.id)
    assert {key.relay for key in left} == {None} and len(left) == 2
    # The last server it has: it would come back empty. It keeps its keys, and a later run moves it.
    last = await close(None)
    assert (last.outcome, last.skip_reason) == (ReconcileOutcome.SKIPPED, ReconcileSkipReason.SUSPENDED)
    await world.access.resume_user(ADMIN, ANN)
    assert await world.all_work(left) == {True} and await world.subscription(both)


async def test_a_working_key_elsewhere_is_needed_to_close_a_working_one(world: World) -> None:
    """The keys of one server work, those of the other are paused: the first are the only access."""
    await _relay(world, "de")
    bundle = await world.bundle()
    for key in await world.bundles_repo.list_keys_of_bundle(bundle.id):
        if key.relay is None:
            await world.access.pause_key(ADMIN, key.id)
    results = await world.bundles.reconcile_server_members("de", ServerMembersAction.REMOVE, actor_user_id=ADMIN)
    assert results.results[0].skip_reason is ReconcileSkipReason.SUSPENDED and await world.subscription(bundle)


@pytest.mark.parametrize("way", ["revoke", "delete"])
async def test_a_paused_subscription_is_revoked_and_deleted_whole(world: World, way: str) -> None:
    bundle = await world.bundle(kind=KeyBundleKind.EXTENDED)
    await world.access.pause_bundle(ADMIN, bundle.id)
    if way == "revoke":
        await world.bundles.revoke_bundle(ADMIN, bundle.id)
        assert await _statuses(world, bundle.id) == {VpnKeyStatus.REVOKED}
        assert (await world.bundles_repo.get_by_id(bundle.id)).status is KeyBundleStatus.REVOKED  # type: ignore[union-attr]
    else:
        await world.bundles.delete_bundle(ADMIN, bundle.id)
        assert await _statuses(world, bundle.id) <= {VpnKeyStatus.DELETED}
    world.clock.shift(days=400)
    assert await world.access.settle(ANN) == Settled() and world.clients() == []


async def test_a_fingerprint_chosen_on_the_pause_is_in_the_returned_link(world: World) -> None:
    single, bundle = await world.xray_key(), await world.bundle()
    await world.access.pause_user(ADMIN, ANN)
    await world.xray.change_fingerprint(ADMIN, single.id, "safari")
    await world.bundles.change_fingerprint(ADMIN, bundle.id, "safari")
    async with world.bundles.composition(bundle.id) as (_bundle, keys):
        assert len(keys) == 2, "its composition is what it will be"
    await world.access.resume_user(ADMIN, ANN)
    assert "fp=safari" in await world.link(single)
    children = [key for key in await world.bundles_repo.list_keys_of_bundle(bundle.id) if key.key_type is VpnKeyType.XRAY]
    assert {key.payload["fingerprint"] for key in children} == {"safari"}


# ── the person ────────────────────────────────────────────────────────────────

async def test_a_block_revokes_what_is_suspended(world: World) -> None:
    *keys, proxy = await world.everything()
    bundle = await world.bundle()
    children = await world.bundles_repo.list_keys_of_bundle(bundle.id)
    await world.access.pause_user(ADMIN, ANN, None)
    result = await world.users.block_user(ADMIN, ANN)
    assert not result.errors
    assert {(await world.key(key.id)).status for key in [*keys, *children]} == {VpnKeyStatus.REVOKED}
    assert (await world.access_of(proxy.id)).status is ProxyAccessStatus.REVOKED
    # Unblocked and with the pause lifted, the person starts anew.
    await world.users_repo.set_role(ANN, UserRole.APPROVED_USER, NOW)
    assert await world.access.resume_user(ADMIN, ANN) == Settled()
    assert await world.all_work([*keys, *children]) == {False}


@pytest.mark.parametrize("way", ["revoke", "delete"])
async def test_a_suspended_key_can_be_revoked_and_deleted(world: World, way: str) -> None:
    xray, awg, hy2, proxy = await world.everything()
    await world.access.pause_user(ADMIN, ANN)
    if way == "revoke":
        await world.xray.revoke_xray_key(ADMIN, xray.id)
        await world.awg.revoke_awg_key(ADMIN, awg.id)
        await world.hysteria.revoke(ADMIN, hy2.id)
        await world.socks5.revoke_socks5_proxy(ADMIN, proxy.id)
        assert {(await world.key(key.id)).status for key in (xray, awg, hy2)} == {VpnKeyStatus.REVOKED}
    else:
        await world.xray.delete_xray_key(ADMIN, xray.id)
        await world.awg.delete_awg_key(ADMIN, awg.id)
        await world.hysteria.delete_hysteria2_key(ADMIN, hy2.id)
        await world.socks5.delete_socks5_proxy(ADMIN, proxy.id)
    assert await world.access.resume_user(ADMIN, ANN) == Settled()
    # Whatever was theirs is free again.
    assert (await world.awg_key(BOB)).client_ip == awg.client_ip
    assert str(xray.payload["short_id"]) not in world.short_ids()
    assert (await world.proxy()).id != proxy.id


# ── the counters and the lists ────────────────────────────────────────────────

async def test_the_counters_know_the_suspended(world: World) -> None:
    await _relay(world, "de")
    single, through = await world.xray_key(), await world.xray_key(relay="de")
    await world.awg_key()
    await world.proxy()
    bundle = await world.bundle(BOB)
    relays, templates, types = RelayRepository(world.db), KeyTemplateRepository(world.db), KeyTypeRepository(world.db)
    default = await templates.default()
    assert default is not None
    async with world.db.transaction():
        await world.db.conn.execute("UPDATE key_bundles SET template_id = ? WHERE id = ?", (default.id, bundle.id))
        await world.db.conn.execute("UPDATE vpn_keys SET own_type = 'x1' WHERE id = ?", (single.id,))
    failover = FailoverRepository(world.db)

    async def counted() -> list[object]:
        return [await relays.server_usage(), await relays.server_owners(None, bundled=False), await relays.server_owners("de", bundled=True),
                await relays.other_keys_of_single_owners("de"), [key.id for key in await relays.single_keys("de")],
                await templates.issued_ways(), len(await templates.issued_slots(default.id)), await types.usage(),
                (await relays.usage("de")).imported_keys, await failover.standalone_keys(["xray", "awg"]),
                await failover.single_direct_keys(),
                [await world.users_repo.count_segment_recipients(RecipientFilter(protocols=frozenset({name})))
                 for name in ("xray", "awg", "hysteria2", "socks5", "mtproto")]]

    before = await counted()
    for person in (ANN, BOB):
        await world.access.pause_user(ADMIN, person)
    assert await counted() == before, "nobody is lost while paused"
    usage = await relays.usage("de")
    assert (usage.active_keys, usage.suspended_keys, usage.imported_keys, usage.keys) == (0, 3, 1, 3)
    assert await world.vpn_keys.get_by_id(through.id) is not None and await relays.name_used_by_keys("de")

    summary = await DashboardRepository(world.db).keys_summary(NOW, NOW, NOW)
    assert (summary.active, summary.suspended, summary.stuck) == (0, 7, 0)


async def test_the_traffic_of_a_stopped_key_is_still_read(world: World) -> None:
    """The last minute before the stop and a connection that outlives it. Every hour says whose it was,
    also once the key is gone."""
    xray, hy2, awg = await world.xray_key(), await world.hy2_key(), await world.awg_key()
    await world.poll()  # the first poll seeds the counters
    await world.access.pause_user(ADMIN, ANN)
    world.stats.move(str(xray.email_label), down=2 * MB)
    world.core.move(str(hy2.email_label), down=1 * MB)
    await world.poll()
    # The peer of AmneziaWG is gone with its counter; that is no fault of the key.
    row = await world.db.conn.execute_fetchone("SELECT unavailable_reason FROM vpn_key_traffic_stats WHERE key_id = ?", (awg.id,))
    assert row is not None and row["unavailable_reason"] is None
    # It returns with a counter at zero, and what it moves then is counted from there.
    await world.access.resume_user(ADMIN, ANN)
    world.transfers.moved[str(awg.public_key)] = (1 * MB, 0)
    await world.poll()
    await world.xray.delete_xray_key(ADMIN, xray.id)
    rows = await world.db.conn.execute_fetchall(
        "SELECT owner_user_id, SUM(downloaded_bytes + uploaded_bytes) AS moved FROM traffic_hourly GROUP BY owner_user_id")
    assert [(row["owner_user_id"], row["moved"]) for row in rows] == [(ANN, 4 * MB)]


async def test_whose_term_has_ended_uses_nothing(world: World) -> None:
    """Such a key counts among the keys of its server until it is revoked; its owner is not written to."""
    await _relay(world, "de")
    await world.xray_key(relay="de", expires_at="2026-12-31T00:00:00+00:00")
    world.clock.shift(days=2)
    await world.expiry.suspend_expired_keys()
    relays = RelayRepository(world.db)
    assert (await relays.server_usage())["de"].singles == 1
    assert [key.expired for key in await relays.single_keys("de")] == [True]
    assert await relays.server_owners("de", bundled=False) == set() and (await relays.usage("de")).imported_keys == 0
    assert await world.users_repo.count_segment_recipients(RecipientFilter(protocols=frozenset({"xray"}))) == 0


# ── the screens there are ─────────────────────────────────────────────────────

def _buttons(markup: Any) -> list[tuple[str, str]]:
    return [(button.text, button.callback_data or "") for row in markup.inline_keyboard for button in row]


@pytest.mark.parametrize(("locale", "paused", "expired"), [("ru", "приостановлен", "срок истёк"), ("en", "suspended", "expired")])
async def test_what_the_screens_call_it(world: World, locale: str, paused: str, expired: str) -> None:
    key = await world.xray_key()
    ending = await world.hy2_key(expires_at="2026-12-31T00:00:00+00:00")
    await world.access.pause_key(ADMIN, key.id)
    world.clock.shift(days=2)
    await world.expiry.suspend_expired_keys()
    stored, over = await world.key(key.id), await world.key(ending.id)
    with use_locale(locale):
        assert (key_status_text(stored), key_status_text(over)) == (paused, expired)
        assert paused in key_detail_text(stored, viewer_user_id=ADMIN)
        listed = [text for text, _data in _buttons(keys_list_keyboard([stored, over], page=0, has_next=False))]
        assert listed[0].endswith(paused) and listed[1].endswith(expired)
        data = [data for _text, data in _buttons(key_actions_keyboard(stored))]
    # Its link does not work now, so it is not offered; revoking and deleting are.
    assert f"key:revoke:{key.id}" in data and f"key:delete:{key.id}" in data
    assert not [value for value in data if value.startswith(("key:config:", "key:show:", "key:qr:"))]


async def test_the_admin_s_screens_name_the_suspended_when_there_are_any(world: World) -> None:
    proxy = await world.proxy()
    await world.xray_key()

    async def screens() -> tuple[str, str]:
        proxies = ProxyAdminStats(
            total_accesses=1, active_total=0, active_socks5=0, active_mtproto=0, apply_failed=0, revoked=0, deleted=0, pending=0,
            users_with_active_proxies=0, last_issued_at=None, last_failed_at=None, mtproto_mode_counts={}, users=(), total_users=0,
            type_status_counts=await world.accesses.count_by_type_status())
        snapshot = DashboardSnapshot(
            refreshed_at=NOW, users_by_role={}, new_users_7d=0, new_users_30d=0, users_with_active_keys=0, pending_access_requests=0,
            pending_trial_requests=0, keys=await DashboardRepository(world.db).keys_summary(NOW, NOW, NOW),
            traffic=TrafficTotals(0, 0, 0, 0, 0), traffic_windows=TrafficWindows(0, {}, None), top_users=[], active_socks5=0,
            active_mtproto=0, stuck_proxies=0, backend_health=(), warp=WarpState(enabled=False, routes_count=0), active_modules=[],
            last_backup_at=None, db_size_bytes=0, audit_count_24h=0, audit_count_7d=0, recent_audit_entries=[], announcements_30d=0)
        return proxy_admin_combined_text(ProxyLifecycleStats(1, 0, 0, 0, 0, 0), proxies), dashboard_text(snapshot)

    assert not [text for text in await screens() if "риостановлен" in text]
    await world.access.pause_user(MOD, ANN)
    assert (await world.access_of(proxy.id)).status is ProxyAccessStatus.SUSPENDED
    assert [line for text in await screens() for line in text.splitlines() if "риостановлен" in line] == [
        t("proxy_admin_suspended", n=1), t("dashboard_keys_suspended", count=1)]
