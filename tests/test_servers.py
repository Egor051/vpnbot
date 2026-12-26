"""«🖥 Серверы» (docs/servers.md): one policy per server says what is handed out through it.

The real relay / Xray / Hysteria2 / bundle / template / server services over a real database
(the estate of tests/test_key_templates.py), the subscription read through the endpoint's own
store and renderer, the screens pressed through the real handlers.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

import aiosqlite
import pytest
from conftest import make_relay, relay_snapshot
from test_key_bundle_reconcile import ADMIN, OWNER, _settings, _Users
from test_key_templates import (
    _TplEstate,
    estate,  # noqa: F401
)
from test_relay_subscriptions import DIRECT_HOST, HOSTS, _Callback, _callbacks

from bot.availability import FULL_AVAILABILITY
from bot.handlers import admin_bundles, admin_key_templates, admin_relays, common
from bot.handlers import admin_servers as panel
from bot.handlers import keys as key_wizard
from db.database import BUILTIN_TEMPLATE_MEMBERS, Database
from i18n import t, use_locale
from models.dto import SERVER_PROTOCOLS, ServerPolicy, TelegramUserProfile, VpnKey
from models.enums import KeyBundleKind, UserRole, VpnKeyStatus, VpnKeyType
from repositories.relays import RelayRepository
from repositories.users import UserRepository
from services.announcements import AnnouncementService
from services.errors import AccessDenied, InvalidOperation
from services.key_bundles import ReconcileOutcome, ReconcileSkipReason
from services.relay import single_routes
from services.tracked_ops import TrackedOp, TrackedOps
from subscription_server.render import render_links
from subscription_server.store import ReadOnlyBundleStore

GUEST = 700  # a second user of these tests, with single keys only
MAIN = 0


async def _hosts(estate: _TplEstate, bundle: Any) -> list[str]:  # noqa: F811
    return [urlsplit(link).hostname or "" for link in await estate.served(bundle)]


async def _single(estate: _TplEstate, relay: str | None = None, *, owner: int = OWNER, actor: int = ADMIN) -> VpnKey:  # noqa: F811
    result = await estate.xray.create_xray_key(actor, TelegramUserProfile(owner, f"user{owner}", "User"), None, relay=relay)
    return result.key


async def _status(estate: _TplEstate, key: VpnKey) -> VpnKeyStatus:  # noqa: F811
    stored = await estate.vpn_keys.get_by_id(key.id)
    assert stored is not None
    return stored.status


async def _guest(estate: _TplEstate) -> None:  # noqa: F811
    await UserRepository(estate.db).upsert_profile(TelegramUserProfile(GUEST, "guest", "Гость"), UserRole.APPROVED_USER, "now")


# ── the upgrade: nothing that is served changes ──────────────────────────────


async def _old_database(path: Path, *, main_hidden: bool) -> list[tuple[int, str, tuple[str | None, ...]]]:
    """A v51 database with every combination of the old switches. Answers its subscriptions:
    (id, style, the servers it has keys of)."""
    from test_schema_upgrade_path import _materialise

    await _materialise(path, 51)
    now = "2026-12-01T00:00:00+00:00"
    relays = (  # name, in_subscriptions, basic_visible
        (1, "both", 1, 1), (2, "hidden", 1, 0), (3, "left", 0, 1), (4, "gone", 0, 0), (5, "new", 0, 1))
    bundles = [  # id, style, template (None: none was ever stored), servers
        (1, "basic", 1, (None, "both", "hidden", "left", "gone")),
        (2, "extended", 2, (None, "both", "hidden", "left", "gone")),
        (3, "basic", None, (None, "hidden")),
        (4, "basic", 3, (None, "hidden")),  # its template became «extended» and was not applied
        (5, "extended", 4, (None, "both")),  # the other way round
        (6, "basic", 1, ("hidden", "gone")),  # nothing visible: served whole
    ]
    async with aiosqlite.connect(path) as conn:
        await conn.execute("DELETE FROM bundle_templates")
        await conn.execute("INSERT INTO users (telegram_user_id, role, created_at, updated_at) VALUES (1, 'SUPERADMIN', ?, ?)",
                           (now, now))
        for template_id, slug, kind in ((1, "basic", "basic"), (2, "extended", "extended"), (3, None, "extended"),
                                        (4, None, "basic")):
            await conn.execute(
                "INSERT INTO bundle_templates (id, slug, name, description, is_default, kind, members, created_at, updated_at) "
                "VALUES (?, ?, ?, '', ?, ?, ?, 'now', 'now')",
                (template_id, slug, slug or f"own{template_id}", int(template_id == 2), kind, BUILTIN_TEMPLATE_MEMBERS[kind]))
        for relay_id, name, subs, basic in relays:
            await conn.execute(
                "INSERT INTO relays (id, name, label, host, source_ips, enabled, in_subscriptions, basic_visible, created_at, "
                "updated_at) VALUES (?, ?, ?, ?, '198.51.100.7/32', 1, ?, ?, ?, ?)",
                (relay_id, name, name, f"{name}.example.net", subs, basic, now, now))
        key_id = 10
        for bundle_id, kind, template_id, servers in bundles:
            await conn.execute(
                "INSERT INTO key_bundles (id, user_id, label, status, token, created_at, updated_at, display_no, kind, "
                "template_id) VALUES (?, 1, ?, 'active', ?, ?, ?, ?, ?, ?)",
                (bundle_id, f"aio_{bundle_id}", f"token{bundle_id}" * 6, now, now, bundle_id, kind, template_id))
            for server in servers:
                key_id += 1
                await conn.execute(
                    "INSERT INTO vpn_keys (id, owner_user_id, key_type, status, email_label, payload_json, "
                    "public_payload_json, created_at, updated_at, created_by, bundle_id, relay, name_rand) "
                    "VALUES (?, 1, 'hysteria2', 'active', ?, ?, '{}', ?, ?, 1, ?, ?, 'a1b2c3d4e5f6')",
                    (key_id, f"hy2_{key_id}", json.dumps({"secret": f"s{key_id}"}), now, now, bundle_id, server))
        if main_hidden:
            await conn.execute("INSERT INTO schema_meta (key, value) VALUES ('basic_visible_main', '0')")
        await conn.commit()
    return [(bundle_id, kind, servers) for bundle_id, kind, _template, servers in bundles]


@pytest.mark.parametrize("main_hidden", [False, True], ids=["main_shown", "main_hidden"])
async def test_the_upgrade_serves_exactly_what_was_served(tmp_path: Path, main_hidden: bool) -> None:
    path = tmp_path / "vpn.db"
    subscriptions = await _old_database(path, main_hidden=main_hidden)
    db = Database(path)
    await db.connect()
    try:
        await db.bootstrap()
        relays = {relay.name: relay.policy for relay in await RelayRepository(db).list_all()}
        assert {name: policy.subs for name, policy in relays.items()} == {
            "both": "on", "hidden": "on", "left": "kept", "gone": "kept", "new": "off"}
        assert all(policy.singles == "approved" and not policy.protocols_off and not policy.closed for policy in relays.values())
        assert await db.get_meta("basic_visible_main") is None
        columns = {row["name"] for row in await db.conn.execute_fetchall("PRAGMA table_info(relays)")}
        assert not columns & {"in_subscriptions", "basic_visible"}
    finally:
        await db.close()

    shown = {None: not main_hidden, "both": True, "hidden": False, "left": True, "gone": False}
    store = ReadOnlyBundleStore(path)
    await store.connect()
    try:
        for bundle_id, kind, servers in subscriptions:
            view = await store.load_active_bundle(f"token{bundle_id}" * 6)
            assert view is not None
            # The rule of v51: a basic one leaves the hidden servers out — unless that is all of them.
            left = [server for server in servers if kind == "extended" or shown[server]] or list(servers)
            hosts = [urlsplit(link).hostname for link in render_links(view, _settings(tmp_path))]
            assert hosts == [f"{server}.example.net" if server else DIRECT_HOST for server in left], (bundle_id, kind)
    finally:
        await store.close()


async def test_a_relay_that_only_keeps_serving_gets_no_new_keys(estate: _TplEstate) -> None:  # noqa: F811
    await estate.add_relay("ru1", in_subscriptions=True)
    old = await estate.create(KeyBundleKind.BASIC)
    await estate.set_policy("ru1", subs="kept")
    assert await _hosts(estate, old) == [DIRECT_HOST] * 2 + [HOSTS["ru1"]] * 2
    assert await _hosts(estate, await estate.create(KeyBundleKind.BASIC)) == [DIRECT_HOST] * 2


# ── the switches change what is handed out, never a key ──────────────────────


async def test_every_switch_is_reversible_and_touches_no_key(estate: _TplEstate) -> None:  # noqa: F811
    ru1 = await estate.add_relay("ru1", in_subscriptions=True)
    basic, extended = await estate.create(KeyBundleKind.BASIC), await estate.create(KeyBundleKind.EXTENDED)
    before = {bundle.id: await estate.served(bundle) for bundle in (basic, extended)}
    keys, clients = [await estate.rows(b.id) for b in (basic, extended)], estate.live_clients()
    svc = estate.servers

    await estate.hide("ru1", "basic")
    assert set(await _hosts(estate, basic)) == {DIRECT_HOST}
    assert await estate.served(extended) == before[extended.id], "the other template is not touched"
    await estate.hide("ru1", "basic", hidden=False)

    await svc.set_subs(ADMIN, ru1.id, False)
    assert set(await _hosts(estate, basic)) == set(await _hosts(estate, extended)) == {DIRECT_HOST}
    await svc.set_subs(ADMIN, ru1.id, True)

    await svc.set_protocol(ADMIN, MAIN, "hysteria2", False)
    assert [link.split(":")[0] for link in await estate.served(basic)] == ["vless", "vless", "hysteria2"]
    assert (await estate.create_from(await estate.builtin("basic"))).id
    await svc.set_protocol(ADMIN, MAIN, "hysteria2", True)

    assert {bundle.id: await estate.served(bundle) for bundle in (basic, extended)} == before
    assert [await estate.rows(b.id) for b in (basic, extended)] == keys
    assert estate.live_clients() > clients, "only the subscription created meanwhile"
    changes = [item for item in estate.audit.items if item["action"] == "server_policy_changed"]
    assert len(changes) == 6
    # Pressed twice: nothing changes, nothing is written.
    await svc.set_subs(ADMIN, ru1.id, True)
    assert len([item for item in estate.audit.items if item["action"] == "server_policy_changed"]) == 6


async def test_a_protocol_switched_off_is_not_created_there(estate: _TplEstate) -> None:  # noqa: F811
    ru1 = await estate.add_relay("ru1", in_subscriptions=True)
    await estate.servers.set_protocol(ADMIN, ru1.id, "xhttp", False)
    bundle = await estate.create(KeyBundleKind.EXTENDED)
    members = await estate.members(bundle.id)
    assert "xray_http_base" in members and not any(m.startswith("xray_http") and m.endswith("_ru1") for m in members)
    with pytest.raises(InvalidOperation) as refused:
        await estate.xray.create_xray_key(ADMIN, TelegramUserProfile(OWNER, "u", "U"), None, relay="ru1", transport="http")
    assert refused.value.key == "err_srv_refuses" and refused.value.params == {"server": "ru1"}
    await _single(estate, "ru1")  # plain VLESS is


async def test_a_switch_that_would_leave_subscriptions_with_nothing_is_refused(estate: _TplEstate) -> None:  # noqa: F811
    svc = estate.servers
    await svc.set_subs(ADMIN, MAIN, False)  # no subscription yet: allowed
    await svc.set_subs(ADMIN, MAIN, True)
    await estate.create(KeyBundleKind.BASIC)
    basic = await estate.builtin("basic")
    for change in (svc.set_subs(ADMIN, MAIN, False), svc.set_hidden(ADMIN, MAIN, basic.id, True)):
        with pytest.raises(InvalidOperation) as refused:
            await change
        assert refused.value.key == "srv_err_would_be_empty" and refused.value.params == {"templates": f"«{t('bundle_kind_basic')}»"}
    assert await estate.relay_repo.main_policy() == ServerPolicy()
    # Another way to the keys: allowed now. And with it hidden in between: not.
    ru1 = await estate.add_relay("ru1", in_subscriptions=True)
    await svc.set_subs(ADMIN, MAIN, False)
    for protocol in ("vless", "hysteria2"):
        if protocol == "vless":
            await svc.set_protocol(ADMIN, ru1.id, protocol, False)
        else:
            with pytest.raises(InvalidOperation):
                await svc.set_protocol(ADMIN, ru1.id, protocol, False)


@pytest.mark.parametrize(("who", "user", "admin"), [("approved", True, True), ("admins", False, True), ("nobody", False, False)])
async def test_the_service_decides_who_gets_a_single_key(estate: _TplEstate, who: str, user: bool, admin: bool) -> None:  # noqa: F811
    """Not the button: a confirmation screen opened before the switch ends here too."""
    ru1 = await estate.add_relay("ru1")
    for server_id, relay in ((MAIN, None), (ru1.id, "ru1")):
        await estate.servers.set_singles(ADMIN, server_id, who)
        for actor, allowed in ((OWNER, user), (ADMIN, admin)):
            for issue in (
                lambda actor=actor, relay=relay: _single(estate, relay, actor=actor),
                lambda actor=actor, relay=relay: estate.hysteria.issue(
                    actor, TelegramUserProfile(OWNER, "u", "U"), None, None, False, relay=relay),
            ):
                if allowed:
                    await issue()
                else:
                    with pytest.raises(InvalidOperation) as refused:
                        await issue()
                    assert refused.value.key == "err_srv_refuses"
    # Subscriptions are another switch.
    assert await _hosts(estate, await estate.create(KeyBundleKind.BASIC)) == [DIRECT_HOST] * 2


async def test_only_a_superadmin_and_only_known_values(estate: _TplEstate) -> None:  # noqa: F811
    svc = estate.servers
    calls: list[Callable[[int], Awaitable[object]]] = [
        svc.servers, lambda a: svc.view(a, 0), lambda a: svc.set_subs(a, 0, False), lambda a: svc.set_hidden(a, 0, 1, True),
        lambda a: svc.set_hidden(a, 0, 999, True), lambda a: svc.set_singles(a, 0, "nobody"),
        lambda a: svc.set_protocol(a, 0, "vless", False), lambda a: svc.close_plan(a, 0, "all"), lambda a: svc.close(a, 0, "all"),
        lambda a: svc.run_close(a, 0), lambda a: svc.reopen(a, 0), lambda a: svc.notice(a, 0), lambda a: svc.begin_notice(a, 0),
        lambda a: svc.continue_notice(a, 0, 0), svc.templates_of,
    ]
    for call in calls:
        with pytest.raises(AccessDenied):
            await call(OWNER)
    for call in (svc.set_singles(ADMIN, 0, "everyone"), svc.set_protocol(ADMIN, 0, "awg", False), svc.close(ADMIN, 0, "half")):
        with pytest.raises(InvalidOperation) as refused:
            await call
        assert refused.value.key == "srv_err_value"
    assert await estate.relay_repo.main_policy() == ServerPolicy() and estate.audit.items == []


# ── closing ──────────────────────────────────────────────────────────────────


async def _estate_to_close(estate: _TplEstate) -> SimpleNamespace:  # noqa: F811
    """ru1 has keys in a subscription, one of OWNER's and two of GUEST's single keys; GUEST has nothing else."""
    await _guest(estate)
    ru1 = await estate.add_relay("ru1", in_subscriptions=True)
    bundle = await estate.create(KeyBundleKind.BASIC)
    return SimpleNamespace(
        ru1=ru1, bundle=bundle, mine=await _single(estate, "ru1"), direct=await _single(estate),
        guests=[await _single(estate, "ru1", owner=GUEST) for _ in range(2)])


async def test_the_plan_names_who_is_left_without_access(estate: _TplEstate) -> None:  # noqa: F811
    w = await _estate_to_close(estate)
    state = [await estate.rows(w.bundle.id), await estate.relay("ru1"), len(estate.audit.items)]
    plan = await estate.servers.close_plan(ADMIN, w.ru1.id, "all")
    assert plan.bundles is not None and plan.bundles.keys_to_delete == 2 and plan.bundles.keys_to_create == 0
    assert (plan.singles, plan.people, [user.telegram_user_id for user in plan.cut_off]) == (3, 2, [GUEST])
    assert plan.paths == 1 and plan.empty == ()
    assert [await estate.rows(w.bundle.id), await estate.relay("ru1"), len(estate.audit.items)] == state, "a plan writes nothing"
    only_subs = await estate.servers.close_plan(ADMIN, w.ru1.id, "subs")
    assert (only_subs.singles, only_subs.cut_off) == (0, ())
    only_singles = await estate.servers.close_plan(ADMIN, w.ru1.id, "singles")
    assert only_singles.bundles is None and only_singles.singles == 3


async def test_closing_revokes_and_nothing_brings_the_server_back(estate: _TplEstate) -> None:  # noqa: F811
    w = await _estate_to_close(estate)
    svc = estate.servers
    await svc.close(ADMIN, w.ru1.id, "all")
    assert set(await _hosts(estate, w.bundle)) == {DIRECT_HOST}, "handing out stops before the revoking"
    report = await svc.run_close(ADMIN, w.ru1.id)
    assert (report.revoked, report.failed, report.remaining) == (3, (), 0)
    assert report.bundles is not None and report.bundles.keys_deleted == 2
    assert [await _status(estate, key) for key in (w.mine, *w.guests)] == [VpnKeyStatus.REVOKED] * 3
    assert await _status(estate, w.direct) is VpnKeyStatus.ACTIVE
    assert (await estate.bundle(w.bundle.id)).token == w.bundle.token
    # The synchronisation, applying the template and a new subscription leave it closed.
    summary = await estate.service.reconcile_all(actor_user_id=ADMIN)
    assert [r.outcome for r in summary.results] == [ReconcileOutcome.NOOP]
    await estate.svc.update(ADMIN, (await estate.builtin("basic")).id, name="Дом")
    assert await _hosts(estate, await estate.create(KeyBundleKind.EXTENDED)) == [DIRECT_HOST] * 5
    for call in (_single(estate, "ru1"), estate.add("ru1")):
        with pytest.raises(InvalidOperation):
            await call
    for call in (svc.set_subs(ADMIN, w.ru1.id, True), svc.set_singles(ADMIN, w.ru1.id, "approved")):
        with pytest.raises(InvalidOperation) as refused:
            await call
        assert refused.value.key == "srv_err_closed", "opening is its own button"
    # Run again: nothing is left.
    again = await svc.run_close(ADMIN, w.ru1.id)
    assert again.revoked == 0 and again.bundles is not None and again.bundles.keys_deleted == 0


async def test_opening_hands_out_as_before_and_the_keys_are_added(estate: _TplEstate) -> None:  # noqa: F811
    w = await _estate_to_close(estate)
    svc = estate.servers
    with pytest.raises(InvalidOperation) as refused:
        await svc.run_close(ADMIN, w.ru1.id)
    assert refused.value.key == "srv_err_not_closed"
    await estate.hide("ru1", "extended")
    before = (await estate.relay("ru1")).policy
    await svc.close(ADMIN, w.ru1.id, "all")
    await svc.run_close(ADMIN, w.ru1.id)
    assert await svc.reopen(ADMIN, w.ru1.id) == before
    assert set(await _hosts(estate, w.bundle)) == {DIRECT_HOST}, "a revoked key does not come back by itself"
    summary = await estate.add("ru1")
    assert summary.keys_created == 2
    assert await _hosts(estate, w.bundle) == [DIRECT_HOST] * 2 + [HOSTS["ru1"]] * 2
    await _single(estate, "ru1", actor=OWNER)


async def test_a_subscription_is_never_left_empty(estate: _TplEstate) -> None:  # noqa: F811
    """Its keys were on the closed server only: it gets those of its template on the others
    first; when there are none, it keeps the old ones and goes on being served."""
    await estate.add_relay("ru1", in_subscriptions=True)
    await estate.servers.set_subs(ADMIN, MAIN, False)
    bundle = await estate.create(KeyBundleKind.BASIC)
    assert await _hosts(estate, bundle) == [HOSTS["ru1"]] * 2
    ru1 = await estate.relay("ru1")
    plan = await estate.servers.close_plan(ADMIN, ru1.id, "subs")
    assert plan.paths == 0 and plan.empty == (t("bundle_kind_basic"), t("bundle_kind_extended"))
    await estate.servers.close(ADMIN, ru1.id, "subs")
    report = await estate.servers.run_close(ADMIN, ru1.id)
    assert report.bundles is not None
    assert [r.skip_reason for r in report.bundles.results] == [ReconcileSkipReason.WOULD_EMPTY]
    assert await _hosts(estate, bundle) == [HOSTS["ru1"]] * 2, "served in spite of the closing"

    await estate.servers.set_subs(ADMIN, MAIN, True)
    report = await estate.servers.run_close(ADMIN, ru1.id)
    assert report.bundles is not None and (report.bundles.keys_created, report.bundles.keys_deleted) == (2, 2)
    assert await _hosts(estate, bundle) == [DIRECT_HOST] * 2
    assert (await estate.bundle(bundle.id)).token == bundle.token


async def test_a_failure_halfway_leaves_the_rest_to_the_next_run(estate: _TplEstate) -> None:  # noqa: F811
    w = await _estate_to_close(estate)
    revoke = estate.servers.revokers[VpnKeyType.XRAY]

    async def failing(actor: int, key_id: int) -> VpnKey:
        if key_id == w.guests[0].id:
            raise InvalidOperation("xray is down", key="err_xray_not_active")
        return await revoke(actor, key_id)

    estate.servers.revokers = {**estate.servers.revokers, VpnKeyType.XRAY: failing}
    await estate.servers.close(ADMIN, w.ru1.id, "all")
    report = await estate.servers.run_close(ADMIN, w.ru1.id)
    assert report.revoked == 2 and [key_id for key_id, _error in report.failed] == [w.guests[0].id]
    assert await _status(estate, w.guests[0]) is VpnKeyStatus.ACTIVE
    with pytest.raises(InvalidOperation):
        await _single(estate, "ru1")  # closed all the same

    estate.servers.revokers = {**estate.servers.revokers, VpnKeyType.XRAY: revoke}
    report = await estate.servers.run_close(ADMIN, w.ru1.id)
    assert (report.revoked, report.failed) == (1, ())


@pytest.mark.parametrize("after", [0, 1, 2])
async def test_a_stopped_run_says_what_is_left_and_goes_on(estate: _TplEstate, after: int) -> None:  # noqa: F811
    w = await _estate_to_close(estate)
    await estate.servers.close(ADMIN, w.ru1.id, "all")
    done = 0

    async def progress(count: int, _total: int) -> None:
        nonlocal done
        done = count

    report = await estate.servers.run_close(ADMIN, w.ru1.id, on_progress=progress, should_stop=lambda: done >= after)
    assert report.remaining == 4 - after, "one subscription and three single keys"
    rest = await estate.servers.run_close(ADMIN, w.ru1.id)
    assert rest.remaining == 0 and (await estate.servers.view(ADMIN, w.ru1.id)).usage.singles == 0
    assert not [key for key in await estate.children(w.bundle.id) if key.relay == "ru1"]


async def test_a_key_being_issued_while_the_server_closes_does_not_escape(estate: _TplEstate) -> None:  # noqa: F811
    """It read the old policy and is not written yet: the closing waits for it, then revokes
    it. One that starts later is refused."""
    ru1 = await estate.add_relay("ru1", in_subscriptions=True)
    started, go_on = asyncio.Event(), asyncio.Event()
    add_client = estate.tcp.add_client

    async def slow(**kwargs: object) -> object:
        started.set()
        await go_on.wait()
        return await add_client(**kwargs)

    estate.tcp.add_client = slow  # type: ignore[method-assign]
    issuing = asyncio.create_task(_single(estate, "ru1"))
    await started.wait()
    closing = asyncio.create_task(estate.servers.close(ADMIN, ru1.id, "all"))
    for _ in range(50):
        await asyncio.sleep(0)
        if (await estate.relay("ru1")).policy.closed:
            break
    late = asyncio.create_task(_single(estate, "ru1"))
    await asyncio.sleep(0.01)
    assert (await estate.relay("ru1")).policy.closed == "all" and not closing.done(), "closed, waiting for the key"
    go_on.set()
    key = await issuing
    await closing
    with pytest.raises(InvalidOperation) as refused:
        await late
    assert refused.value.key == "err_srv_refuses"
    report = await estate.servers.run_close(ADMIN, ru1.id)
    assert report.revoked == 1 and await _status(estate, key) is VpnKeyStatus.REVOKED


async def test_a_subscription_being_created_is_not_taken_for_single_keys(estate: _TplEstate) -> None:  # noqa: F811
    """Only the single keys are closed; a key of a new subscription is live, not attached yet."""
    ru1 = await estate.add_relay("ru1", in_subscriptions=True)
    await estate.servers.close(ADMIN, ru1.id, "singles")
    live, go_on = asyncio.Event(), asyncio.Event()
    attach = estate.service.bundles.attach_key_to_bundle

    async def slow(key_id: int, *args: Any) -> None:
        key = await estate.vpn_keys.get_by_id(key_id)
        if key is not None and key.relay == "ru1":
            live.set()
            await go_on.wait()
        await attach(key_id, *args)

    estate.service.bundles.attach_key_to_bundle = slow  # type: ignore[method-assign]
    creating = asyncio.create_task(estate.create(KeyBundleKind.BASIC))
    await live.wait()
    closing = asyncio.create_task(estate.servers.run_close(ADMIN, ru1.id))
    await asyncio.sleep(0.01)
    go_on.set()
    bundle = await creating
    assert (await closing).revoked == 0
    assert await _hosts(estate, bundle) == [DIRECT_HOST] * 2 + [HOSTS["ru1"]] * 2


async def test_closing_one_part_then_the_other_closes_both(estate: _TplEstate) -> None:  # noqa: F811
    w = await _estate_to_close(estate)
    assert (await estate.servers.close(ADMIN, w.ru1.id, "subs")).closed == "subs"
    assert (await estate.servers.run_close(ADMIN, w.ru1.id)).revoked == 0
    await _single(estate, "ru1")
    assert (await estate.servers.close(ADMIN, w.ru1.id, "singles")).closed == "all"
    assert (await estate.servers.run_close(ADMIN, w.ru1.id)).revoked == 4


# ── the notice to the owners ─────────────────────────────────────────────────


async def test_the_owners_of_the_revoked_keys_are_told_once(estate: _TplEstate) -> None:  # noqa: F811
    w = await _estate_to_close(estate)
    svc = estate.servers
    with pytest.raises(InvalidOperation) as nobody:
        await svc.notice(ADMIN, w.ru1.id)
    assert nobody.value.key == "srv_err_nobody"
    await svc.close(ADMIN, w.ru1.id, "all")
    await svc.run_close(ADMIN, w.ru1.id)
    assert (await svc.view(ADMIN, w.ru1.id)).to_notify == 2
    _server, people = await svc.notice(ADMIN, w.ru1.id)
    assert {to.user.telegram_user_id: to.key_ids for to in people} == {
        OWNER: (w.mine.id,), GUEST: tuple(key.id for key in w.guests)}
    await svc.set_singles(ADMIN, MAIN, "admins")
    with pytest.raises(InvalidOperation) as nothing:
        await svc.notice(ADMIN, w.ru1.id)
    assert nothing.value.key == "srv_err_no_replacement", "an offer nobody could take"
    await svc.set_singles(ADMIN, MAIN, "approved")
    assert len(await svc.begin_notice(ADMIN, w.ru1.id)) == 2
    with pytest.raises(InvalidOperation):
        await svc.begin_notice(ADMIN, w.ru1.id)
    # Cut short after the first one: the rest are those after them.
    first = min(OWNER, GUEST)
    assert [to.user.telegram_user_id for to in await svc.continue_notice(ADMIN, w.ru1.id, first)] == [max(OWNER, GUEST)]


# ── the screens ──────────────────────────────────────────────────────────────


async def _allow(*_args: object, **_kwargs: object) -> bool:
    return True


async def _full(_services: object) -> object:
    return FULL_AVAILABILITY


class _UserList(_Users):
    """The language a user reads, for the notices."""


class _Bot:
    def __init__(self, *, stop_after: int = 99) -> None:
        self.sent: list[tuple[int, str, Any]] = []
        self.edits: list[str] = []
        self.stop_after = stop_after

    async def send_message(self, chat_id: int, text: str, reply_markup: Any = None, **_kwargs: object) -> Any:
        self.sent.append((chat_id, text, reply_markup))
        if len(self.sent) >= self.stop_after:
            admin_bundles.runner._stop = True
        return SimpleNamespace(message_id=1)

    async def edit_message_text(self, text: str, *, chat_id: int, message_id: int, reply_markup: Any = None) -> None:
        self.edits.append(text)


@pytest.fixture
def services(estate: _TplEstate, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: F811
    for module in (panel, admin_relays, key_wizard):
        monkeypatch.setattr(module, "ensure_private_callback", _allow)
    for module in (panel, key_wizard):
        monkeypatch.setattr(module, "current_availability", _full)
    monkeypatch.setattr(panel, "NOTICE_PAUSE_SECONDS", 0)
    return SimpleNamespace(
        users=_UserList(), servers=estate.servers, relays=estate.relays, key_bundles=estate.service, key_templates=estate.svc,
        settings=estate.settings, tracked_ops=TrackedOps(estate.db), relay_health=SimpleNamespace(last_probe=lambda _id: None),
        announcements=AnnouncementService(users=None, users_repo=None, announcements=None, audit=None))  # type: ignore[arg-type]


async def _press(handler: Any, data: str, services: Any, *, user: int = ADMIN, bot: Any = None) -> _Callback:
    callback = _Callback(data, user)
    callback.bot = bot  # type: ignore[attr-defined]
    await handler(callback, services=services)
    return callback


async def _finish() -> None:
    task = admin_bundles.runner.task
    assert task is not None
    await task


async def test_the_page_says_what_is_handed_out(estate: _TplEstate, services: Any) -> None:  # noqa: F811
    w = await _estate_to_close(estate)
    await estate.hide(None, "basic")
    listing = await _press(panel.servers_menu, "srv:menu", services)
    assert _callbacks(listing.message.edits[-1][1]) == ["srv:s:0", f"srv:s:{w.ru1.id}", "admin:aio"]
    page = await _press(panel.server_page, "srv:s:0", services)
    text, markup = page.message.edits[-1]
    assert t("srv_page", icon="🖥", title="main" + t("srv_main_suffix"), keys=2, bundles=1, singles=1) in text
    assert t("srv_hidden_in", names=t("bundle_kind_basic")) in text
    assert t("srv_main_note") in text, "a key through a relay works directly as well: said honestly"
    assert t("srv_one_path") not in text
    assert "srv:close:0" in _callbacks(markup)
    await estate.hide(None, "basic", hidden=False)
    await estate.servers.set_subs(ADMIN, w.ru1.id, False)
    page = await _press(panel.server_page, f"srv:s:{w.ru1.id}", services)
    assert t("srv_one_path") in page.message.edits[-1][0]
    gone = await _press(panel.server_page, "srv:s:99", services)
    assert gone.answers == [(t("srv_err_gone"), True)]


async def test_no_warning_about_one_path_without_relays(estate: _TplEstate, services: Any) -> None:  # noqa: F811
    page = await _press(panel.server_page, "srv:s:0", services)
    assert t("srv_one_path") not in page.message.edits[-1][0]


OLD_BUTTONS = [
    "admin:relay:{id}:subs:add", "admin:relay:{id}:subs:rm", "admin:relay:{id}:subs:rm:run", "admin:relay:{id}:subs:add:run",
    "admin:relay:{id}:toggle:subs", "admin:relay:{id}:toggle:subs:ok", "admin:relay:{id}:basic", "admin:relay:{id}:basic:off",
    "admin:relays:mainbasic",
]


def test_the_old_buttons_come_to_this_section() -> None:
    from test_admin_panel_structure import _resolve

    assert {_resolve(data.format(id=7), None) for data in OLD_BUTTONS} == {_resolve("admin:relays:mainbasic", None)}
    assert "server_old_button" in _resolve("admin:relays:mainbasic", None)


@pytest.mark.parametrize("data", OLD_BUTTONS)
async def test_an_old_button_opens_the_page_and_changes_nothing(estate: _TplEstate, services: Any, data: str) -> None:  # noqa: F811
    relay = await estate.add_relay("ru1", in_subscriptions=True)
    bundle = await estate.create(KeyBundleKind.BASIC)
    data = data.format(id=relay.id)
    before = [await estate.rows(bundle.id), await estate.relay("ru1"), await estate.relay_repo.main_policy()]
    pressed = await _press(panel.server_old_button, data, services)
    text, markup = pressed.message.edits[-1]
    assert text.startswith(t("srv_moved"))
    assert f"srv:close:{0 if data.endswith('mainbasic') else relay.id}" in _callbacks(markup)
    assert [await estate.rows(bundle.id), await estate.relay("ru1"), await estate.relay_repo.main_policy()] == before


async def test_the_switches_from_the_page(estate: _TplEstate, services: Any) -> None:  # noqa: F811
    ru1 = await estate.add_relay("ru1")
    bundle = await estate.create(KeyBundleKind.BASIC)
    on = await _press(panel.server_subs, f"srv:subs:{ru1.id}:on", services)
    assert t("srv_offer_keys") in on.message.edits[-1][0]
    assert _callbacks(on.message.edits[-1][1]) == [f"srv:add:{ru1.id}", f"srv:s:{ru1.id}"]
    plan = await _press(panel.server_add_plan, f"srv:add:{ru1.id}", services)
    assert t("srv_add_plan", title="ru1", total=1, planned=1, create=2, noop=0, skipped=0) in plan.message.edits[-1][0]
    run = await _press(panel.server_add_run, f"srv:addgo:{ru1.id}", services)
    await _finish()
    assert t("aio_report_header", title=t("srv_add_run"), total=1, applied=1, created=2, deleted=0, noop=0, skipped=0,
             failed=0) in run.message.edits[-1][0]
    assert await _hosts(estate, bundle) == [DIRECT_HOST] * 2 + [HOSTS["ru1"]] * 2

    basic = await estate.builtin("basic")
    hide = await _press(panel.server_hidden, f"srv:hid:{ru1.id}:{basic.id}:1", services)
    assert f"srv:hid:{ru1.id}:{basic.id}:0" in _callbacks(hide.message.edits[-1][1])
    await _press(panel.server_hidden, f"srv:hid:{ru1.id}:{basic.id}:1", services)  # the old button once more
    assert (await estate.relay("ru1")).policy.hidden == {basic.id}
    refused = await _press(panel.server_hidden, f"srv:hid:0:{basic.id}:1", services)
    assert refused.answers == [(t("srv_err_would_be_empty", templates=f"«{t('bundle_kind_basic')}»"), True)]
    await _press(panel.server_singles, f"srv:who:{ru1.id}:admins", services)
    await _press(panel.server_protocol, f"srv:pr:{ru1.id}:xhttp:off", services)
    policy = (await estate.relay("ru1")).policy
    assert (policy.singles, policy.protocols_off) == ("admins", {"xhttp"})


async def test_the_buttons_are_the_superadmins(estate: _TplEstate, services: Any) -> None:  # noqa: F811
    for handler, data in (
        (panel.servers_menu, "srv:menu"), (panel.server_page, "srv:s:0"), (panel.server_old_button, "admin:relays:mainbasic"),
        (panel.server_hide_list, "srv:hide:0"), (panel.server_subs, "srv:subs:0:off"), (panel.server_hidden, "srv:hid:0:1:1"),
        (panel.server_singles, "srv:who:0:nobody"), (panel.server_protocol, "srv:pr:0:vless:off"),
        (panel.server_close_scope, "srv:close:0"), (panel.server_close_plan, "srv:cl:0:all"),
        (panel.server_close_run, "srv:clgo:0:all"), (panel.server_open, "srv:open:0"), (panel.server_add_plan, "srv:add:0"),
        (panel.server_add_run, "srv:addgo:0"), (panel.server_notice_plan, "srv:nt:0"), (panel.server_notice_run, "srv:ntgo:0"),
    ):
        pressed = await _press(handler, data, services, user=OWNER)
        assert pressed.answers == [(t("err_insufficient_rights"), True)] and pressed.message.edits == [], data
    assert await estate.relay_repo.main_policy() == ServerPolicy() and not admin_bundles.runner.running


async def test_closing_from_the_page_and_telling_the_owners(estate: _TplEstate, services: Any) -> None:  # noqa: F811
    w = await _estate_to_close(estate)
    scopes = await _press(panel.server_close_scope, f"srv:close:{w.ru1.id}", services)
    assert _callbacks(scopes.message.edits[-1][1]) == [
        f"srv:cl:{w.ru1.id}:all", f"srv:cl:{w.ru1.id}:subs", f"srv:cl:{w.ru1.id}:singles", f"srv:s:{w.ru1.id}"]
    plan = await _press(panel.server_close_plan, f"srv:cl:{w.ru1.id}:all", services)
    text, markup = plan.message.edits[-1]
    assert t("srv_close_plan_cut_off", count=1) in text and f"@guest <code>{GUEST}</code>" in text
    assert t("srv_one_path") in text
    assert _callbacks(markup) == [f"srv:clgo:{w.ru1.id}:all", f"srv:s:{w.ru1.id}"]
    run = await _press(panel.server_close_run, f"srv:clgo:{w.ru1.id}:all", services)
    second = await _press(panel.server_close_run, f"srv:clgo:{w.ru1.id}:all", services)
    assert second.answers == [(t("aio_already_running"), True)]
    early = await _press(panel.server_open, f"srv:open:{w.ru1.id}", services)
    assert early.answers == [(t("aio_already_running"), True)]
    await _finish()
    text, markup = run.message.edits[-1]
    assert t("srv_close_report_singles", count=3) in text and t("srv_close_report_notice", count=2) in text
    assert _callbacks(markup) == [f"srv:nt:{w.ru1.id}", f"srv:s:{w.ru1.id}"]
    assert await services.tracked_ops.all() == []

    bot = _Bot()
    offer = await _press(panel.server_notice_plan, f"srv:nt:{w.ru1.id}", services)
    assert t("btn_srv_notice_go", count=2) in [b.text for row in offer.message.edits[-1][1].inline_keyboard for b in row]
    told = await _press(panel.server_notice_run, f"srv:ntgo:{w.ru1.id}", services, bot=bot)
    await _finish()
    assert t("srv_notice_report", sent=2, failed=0) in told.message.edits[-1][0]
    assert sorted(chat for chat, _text, _markup in bot.sent) == sorted([OWNER, GUEST])
    assert all("ru1" in text and _callbacks(markup) == ["keys:create", "notice:ok"] for _chat, text, markup in bot.sent)
    again = await _press(panel.server_notice_run, f"srv:ntgo:{w.ru1.id}", services, bot=bot)
    assert again.answers == [(t("srv_err_nobody"), True)] and len(bot.sent) == 2

    page = await _press(panel.server_page, f"srv:s:{w.ru1.id}", services)
    buttons = _callbacks(page.message.edits[-1][1])
    assert f"srv:open:{w.ru1.id}" in buttons and not any(b.startswith(("srv:close", "srv:cl:", "srv:nt")) for b in buttons)
    opened = await _press(panel.server_open, f"srv:open:{w.ru1.id}", services)
    assert opened.message.edits[-1][0].startswith(t("srv_opened", title="ru1"))
    assert f"srv:add:{w.ru1.id}" in _callbacks(opened.message.edits[-1][1])


async def _resume(services: Any, bot: _Bot, data: dict[str, Any], *, actor: int = ADMIN) -> None:
    op = TrackedOp(kind=admin_bundles.BULK_OP, target=admin_bundles.BULK_TARGET, started_at=int(time.time()), initiator=actor,
                   chat_id=ADMIN, message_id=1, data=data)
    await services.tracked_ops.put(op)
    await admin_key_templates.resume_bulk_run(bot, services, op)
    if admin_bundles.runner.task is not None:
        await admin_bundles.runner.task


async def test_a_closing_goes_on_after_a_restart(estate: _TplEstate, services: Any) -> None:  # noqa: F811
    """The bot stopped before anything was written, or with half of the keys revoked: the same run."""
    w = await _estate_to_close(estate)
    await estate.xray.revoke_xray_key(ADMIN, w.mine.id)
    bot = _Bot()
    await _resume(services, bot, {"what": "server_close", "server": w.ru1.id, "scope": "all"})
    assert (await estate.relay("ru1")).policy.closed == "all"
    assert t("srv_close_report_singles", count=2) in bot.edits[-1]
    assert await services.tracked_ops.all() == []


@pytest.mark.parametrize("data", [
    {"what": "server_close", "server": "x"}, {"what": "server_close", "server": 1}, {"what": "server_notice", "server": 1},
    {"what": "server_add"},
], ids=str)
async def test_a_damaged_stored_run_is_dropped(estate: _TplEstate, services: Any, data: dict[str, Any]) -> None:  # noqa: F811
    await estate.add_relay("ru1", in_subscriptions=True)
    admin_bundles.runner._task = None
    await _resume(services, _Bot(), data)
    assert await services.tracked_ops.all() == []
    assert not (await estate.relay("ru1")).policy.closed


async def test_a_run_stored_by_someone_who_lost_the_right_does_nothing(estate: _TplEstate, services: Any) -> None:  # noqa: F811
    w = await _estate_to_close(estate)
    bot = _Bot()
    await _resume(services, bot, {"what": "server_close", "server": w.ru1.id, "scope": "all"}, actor=OWNER)
    assert not (await estate.relay("ru1")).policy.closed
    assert t("err_insufficient_rights") in bot.edits[-1] and await services.tracked_ops.all() == []


@pytest.mark.parametrize("marked", [False, True], ids=["before the first", "after the first"])
async def test_a_notice_cut_short_writes_to_nobody_twice(estate: _TplEstate, services: Any, marked: bool) -> None:  # noqa: F811
    w = await _estate_to_close(estate)
    await estate.servers.close(ADMIN, w.ru1.id, "all")
    await estate.servers.run_close(ADMIN, w.ru1.id)
    bot = _Bot(stop_after=1)
    if marked:
        run = await _press(panel.server_notice_run, f"srv:ntgo:{w.ru1.id}", services, bot=bot)
        await _finish()
        assert t("srv_paused", remaining=1) in run.message.edits[-1][0]
        [op] = await services.tracked_ops.all()
        assert op.data["after"] == bot.sent[0][0]
        data = op.data
    else:
        data = {"what": "server_notice", "server": w.ru1.id, "after": 0}
    bot.stop_after = 99
    await _resume(services, bot, data)
    assert sorted(chat for chat, _text, _markup in bot.sent) == sorted([OWNER, GUEST])
    assert await services.tracked_ops.all() == []


# ── the wizards offer what can be issued ─────────────────────────────────────


def test_the_routes_of_a_single_key() -> None:
    closed = ServerPolicy(closed="singles")
    relays = relay_snapshot(
        make_relay(1, "ru1"), make_relay(2, "he2", policy=ServerPolicy(subs="on", singles="admins")),
        make_relay(3, "he3", policy=ServerPolicy(subs="on", protocols_off=frozenset({"vless"}))),
        make_relay(4, "off", enabled=False), make_relay(5, "nl1", policy=closed))
    assert single_routes(relays, "xray_tcp", admin=False) == (None, "ru1")
    assert single_routes(relays, "xray_tcp", admin=True) == (None, "ru1", "he2")
    assert single_routes(relays, "hysteria2", admin=False) == (None, "ru1", "he3")
    assert single_routes(relays, "awg", admin=True) == (None,), "a relay does not carry it"
    without_main = relays.with_policy(None, closed)
    assert single_routes(without_main, "awg", admin=True) == ()
    assert single_routes(without_main, "xray_tcp", admin=False) == ("ru1",)
    services: Any = SimpleNamespace(relays=SimpleNamespace(snapshot=without_main))
    direct, offered = common.single_key_routes(services, common.single_member("xray", "http", "multi"), admin=False)
    assert not direct and [relay.name for relay in offered] == ["ru1", "he3"]
    with pytest.raises(InvalidOperation) as refused:
        common.single_key_routes(services, "awg", admin=True)
    assert refused.value.key == "err_srv_no_routes"


async def test_the_wizard_offers_no_closed_server_and_refuses_an_old_choice(estate: _TplEstate, services: Any) -> None:  # noqa: F811
    from test_key_bundle_ui import _State

    ru1 = await estate.add_relay("ru1")
    await estate.servers.set_singles(ADMIN, MAIN, "nobody")
    state = _State({"key_type": "xray", "transport": "tcp"})
    offered = _Callback("keys:create:vless:tcp", OWNER)
    await key_wizard._prompt_route_or_note(offered, state, services, key_type="xray", transport="tcp")  # type: ignore[arg-type]
    assert _callbacks(offered.message.edits[-1][1]) == [f"keys:route:{ru1.id}", "cancel"]
    # «Напрямую» of a screen opened before the switch.
    old = _Callback("keys:route:direct", OWNER)
    await key_wizard.create_key_choose_route(old, state, services)  # type: ignore[arg-type]
    assert old.answers == [(t("err_srv_refuses", server="main"), True)] and old.message.edits == []
    await estate.servers.set_singles(ADMIN, ru1.id, "admins")
    none = _Callback("keys:create:vless:tcp", OWNER)
    with pytest.raises(InvalidOperation):
        await key_wizard._prompt_route_or_note(none, state, services, key_type="xray", transport="tcp")  # type: ignore[arg-type]
    assert none.answers == [] and none.message.edits == [], "not answered yet: the refusal is seen"


# ── texts ────────────────────────────────────────────────────────────────────


def test_every_state_has_its_words_in_both_languages() -> None:
    from i18n import _CATALOGS

    keys = [
        *(f"srv_subs_{state}" for state in ("on", "kept", "off", "closed")),
        *(f"{prefix}_{who}" for prefix in ("srv_who", "btn_srv_who") for who in ("approved", "admins", "nobody")),
        *(f"{prefix}_{scope}" for prefix in ("srv_scope", "btn_srv_scope") for scope in ("all", "subs", "singles")),
        "srv_subs_now_on", "srv_opened", "srv_no_path", "srv_paused",
    ]
    for catalog in _CATALOGS.values():
        assert [key for key in keys if key not in catalog] == []
    from bot.keyboards.servers import PROTOCOL_NAMES

    assert set(PROTOCOL_NAMES) == set(SERVER_PROTOCOLS)


async def test_the_screens_in_english_have_no_russian(estate: _TplEstate, services: Any) -> None:  # noqa: F811
    w = await _estate_to_close(estate)
    await UserRepository(estate.db).upsert_profile(TelegramUserProfile(GUEST, "guest", "Guest"), UserRole.APPROVED_USER, "now")
    with use_locale("en"):
        shown = []
        for handler, data in ((panel.servers_menu, "srv:menu"), (panel.server_page, f"srv:s:{w.ru1.id}"),
                              (panel.server_hide_list, f"srv:hide:{w.ru1.id}"), (panel.server_close_scope, f"srv:close:{w.ru1.id}"),
                              (panel.server_close_plan, f"srv:cl:{w.ru1.id}:all")):
            text, markup = (await _press(handler, data, services)).message.edits[-1]
            shown += [text, *(button.text for row in markup.inline_keyboard for button in row)]
    assert not [text for text in shown if any("а" <= char.lower() <= "я" for char in text)]
