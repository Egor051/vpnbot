"""The keys of ONE server in the subscriptions people have already: adding and removing them
(:meth:`services.key_bundles.KeyBundleService.reconcile_server_members`, docs/servers.md).

Everything runs against the REAL relay / Xray / Hysteria2 / bundle / server services over a
real SQLite database (recording Xray adapters), and the subscription is checked through the
real renderer. The policies themselves and the screens: tests/test_servers.py.
"""

from __future__ import annotations

import ipaddress
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

import pytest
from test_key_bundle_reconcile import (
    ADMIN,
    DIRECT_HOST,
    EXPIRES_AT,
    OWNER,
    _Adapter,
    _Audit,
    _Ids,
    _Modules,
    _settings,
    _Users,
)

from adapters.clock import ClockProvider
from db.database import Database
from models.dto import KeyBundle, TelegramUserProfile, VpnKey
from models.enums import KeyBundleKind, UserRole, VpnKeyStatus, VpnKeyType
from repositories.key_bundles import KeyBundleRepository
from repositories.key_templates import KeyTemplateRepository
from repositories.relays import MAIN_SERVER_ID, RelayRepository
from repositories.users import UserRepository
from repositories.vpn_keys import VpnKeyRepository
from services.backend_health import BackendHealth
from services.errors import InvalidOperation
from services.hysteria import HysteriaService
from services.key_bundles import (
    KeyBundleService,
    ReconcileOutcome,
    ReconcileSkipReason,
    ServerMembersAction,
    child_audit_name,
)
from services.key_types import KeyTypeCatalog
from services.relay import RelayCatalog, RelaySnapshot
from services.relays import RelayService
from services.servers import ServerService
from services.xray import XrayService
from subscription_server.render import render_links
from subscription_server.store import BundleView

HOSTS = {"ru1": "relay1.example.net", "ru2": "relay2.example.net"}
SOURCES = {"ru1": "198.51.100.7", "ru2": "198.51.100.8"}
FINGERPRINT = "firefox"
XHTTP = ("xray_http_base", "xray_http_multi", "xray_http_antisib")


class _Estate:
    """One database, the real services wired the way bot/app.py wires them: ONE
    relay catalog shared by the relay service (its only writer) and every service
    that reads relays."""

    def __init__(self, tmp_path: Path, db: Database) -> None:
        self.tmp_path = tmp_path
        self.db = db
        self.settings = _settings(tmp_path)
        self.tcp = _Adapter()
        self.http = _Adapter()
        self.audit = _Audit()
        self.ids = _Ids()
        self.bundle_repo = KeyBundleRepository(db)
        self.vpn_keys = VpnKeyRepository(db)
        self.relay_repo = RelayRepository(db)
        self.catalog = RelayCatalog()
        self.types = KeyTypeCatalog()
        clock = ClockProvider()
        health = self.health = BackendHealth()
        self.relays = RelayService(
            relays=self.relay_repo, users=_Users(), audit=self.audit, clock=clock, catalog=self.catalog  # type: ignore[arg-type]
        )
        self.xray = XrayService(
            vpn_keys=self.vpn_keys,
            users=_Users(),  # type: ignore[arg-type]
            adapter=self.tcp,  # type: ignore[arg-type]
            settings=self.settings,
            clock=clock,
            ids=self.ids,  # type: ignore[arg-type]
            audit=self.audit,  # type: ignore[arg-type]
            backend_health=health,
            xhttp_adapter=self.http,  # type: ignore[arg-type]
            relays=self.catalog,
            types=self.types,
        )
        self.hysteria = HysteriaService(
            vpn_keys=self.vpn_keys,
            users=_Users(),  # type: ignore[arg-type]
            settings=self.settings,
            clock=clock,
            ids=self.ids,  # type: ignore[arg-type]
            audit=self.audit,  # type: ignore[arg-type]
            modules=_Modules(),  # type: ignore[arg-type]
            relays=self.catalog,
            types=self.types,
        )
        self.service = KeyBundleService(
            bundles=self.bundle_repo,
            users=_Users(),  # type: ignore[arg-type]
            xray=self.xray,
            hysteria=self.hysteria,
            modules=_Modules(),  # type: ignore[arg-type]
            settings=self.settings,
            clock=clock,
            ids=self.ids,  # type: ignore[arg-type]
            audit=self.audit,  # type: ignore[arg-type]
            backend_health=health,
            relays=self.catalog,
            templates=KeyTemplateRepository(db),
            types=self.types,
        )
        self.servers = ServerService(
            relays=self.relays, bundles=self.service, templates=KeyTemplateRepository(db),
            users=_Users(), users_repo=UserRepository(db), audit=self.audit, clock=clock,  # type: ignore[arg-type]
            revokers={VpnKeyType.XRAY: self.xray.revoke_xray_key, VpnKeyType.HYSTERIA2: self.hysteria.revoke},
            settle=(self.service.settle, self.xray.settle, self.hysteria.settle),
        )

    async def add_relay(self, name: str, *, in_subscriptions: bool | None = None) -> Any:
        """A relay as the service creates it — out of subscriptions unless asked."""
        extra = {} if in_subscriptions is None else {"in_subscriptions": in_subscriptions}
        return await self.relays.create(
            ADMIN, name=name, host=HOSTS[name], source_ips=SOURCES[name], label=name, **extra
        )

    async def server_id(self, server: str | None) -> int:
        return MAIN_SERVER_ID if server is None else (await self.relay(server)).id

    async def hide(self, server: str | None, kind: str = "basic", hidden: bool = True) -> None:
        """Hide a server (None: the main one) in the seeded template *kind*, or show it again."""
        template = await KeyTemplateRepository(self.db).get_by_slug(kind)
        assert template is not None
        await self.servers.set_hidden(ADMIN, await self.server_id(server), template.id, hidden)

    async def set_policy(self, server: str | None, **fields: Any) -> None:
        """A state no button sets: as the upgrade left it, or as written by hand."""
        policy = (await self.relays.load_snapshot()).policy(server)
        await self.relay_repo.set_policy(await self.server_id(server), replace(policy, **fields))
        await self.relays.refresh_catalog()

    async def relay(self, name: str) -> Any:
        relay = await self.relay_repo.get_by_name(name)
        assert relay is not None
        return relay

    async def create(self, kind: KeyBundleKind) -> KeyBundle:
        result = await self.service.create_bundle(
            ADMIN,
            TelegramUserProfile(OWNER, f"user{OWNER}", "User"),
            "семья",
            expires_at=EXPIRES_AT,
            fingerprint=FINGERPRINT,
            kind=kind,
        )
        return result.bundle

    async def bundle(self, bundle_id: int) -> KeyBundle:
        bundle = await self.bundle_repo.get_by_id(bundle_id)
        assert bundle is not None
        return bundle

    async def children(self, bundle_id: int) -> list[VpnKey]:
        return await self.bundle_repo.list_keys_of_bundle(bundle_id)

    async def members(self, bundle_id: int) -> list[str]:
        return sorted(child_audit_name(key) for key in await self.children(bundle_id))

    async def rows(self, bundle_id: int, *, relay: str | None = "*") -> dict[int, tuple[object, ...]]:
        """Every child (optionally of one relay) as (slot, status, expiry, fingerprint)."""
        return {
            key.id: (child_audit_name(key), key.status, key.expires_at, key.payload.get("fingerprint"))
            for key in await self.children(bundle_id)
            if relay == "*" or key.relay == relay
        }

    async def view(self, bundle_id: int) -> BundleView:
        keys = tuple(key for key in await self.children(bundle_id) if key.status is VpnKeyStatus.ACTIVE)
        return BundleView(
            bundle=await self.bundle(bundle_id),
            keys=keys,
            traffic=None,
            relays=RelaySnapshot.of(await self.relay_repo.list_all(), main=await self.relay_repo.main_policy()),
        )

    async def hosts(self, bundle_id: int) -> list[str]:
        return [urlsplit(link).hostname or "" for link in render_links(await self.view(bundle_id), self.settings)]

    async def add(self, name: str | None, **kwargs: Any) -> Any:
        return await self.service.reconcile_server_members(
            name, ServerMembersAction.ADD, actor_user_id=ADMIN, **kwargs
        )

    async def remove(self, name: str | None, **kwargs: Any) -> Any:
        return await self.service.reconcile_server_members(
            name, ServerMembersAction.REMOVE, actor_user_id=ADMIN, **kwargs
        )

    def live_clients(self) -> int:
        return len(self.tcp.clients) + len(self.http.clients)


async def _key_count(estate: _Estate) -> int:
    row = await estate.db.conn.execute_fetchone("SELECT COUNT(*) AS n FROM vpn_keys")
    assert row is not None
    return int(row["n"])


@pytest.fixture
async def estate(tmp_path: Path) -> Any:
    db = Database(tmp_path / "vpn.db")
    await db.connect()
    await db.bootstrap()
    users = UserRepository(db)
    for uid in (ADMIN, OWNER):
        await users.upsert_profile(TelegramUserProfile(uid, f"user{uid}", "User"), UserRole.APPROVED_USER, "now")
    try:
        yield _Estate(tmp_path, db)
    finally:
        await db.close()


# ── a new relay starts out of subscriptions ───────────────────────────────────


async def test_a_new_relay_starts_out_of_subscriptions_and_new_bundles_skip_it(estate: _Estate) -> None:
    relay = await estate.add_relay("ru1")

    assert not relay.in_subscriptions
    row = await estate.db.conn.execute_fetchone("SELECT subs, singles FROM server_policies WHERE server_id = ?", (relay.id,))
    assert row is not None and tuple(row) == ("off", "approved")  # written by the code, not the column default
    assert estate.catalog.snapshot.for_subscriptions == ()
    bundle = await estate.create(KeyBundleKind.BASIC)
    assert await estate.members(bundle.id) == ["hysteria2", "xray_tcp"]


async def test_a_paired_relay_is_written_out_of_subscriptions(estate: _Estate) -> None:
    """The pairing completion (RelayService._complete_new) goes through
    RelayRepository.complete_new, which writes the policy explicitly."""
    pairing = await estate.relay_repo.create_pairing(
        kind="new", name="ru1", token="t" * 43, target_host="vpn.example.com", tcp_ports=(443,),
        udp_ports=(443,), expires_at=2_000_000_000, created_by=ADMIN, now="2026-01-01T00:00:00+00:00",
        relay_host=HOSTS["ru1"],
    )
    from models.dto import RelayAgent

    agent = RelayAgent("203.0.113.5", 22, "ssh-ed25519 AAAA", "vpn.example.com", (443,), (443,), "1", "now")
    relay = await estate.relay_repo.complete_new(
        pairing.id, name="ru1", label="ru1", host=HOSTS["ru1"],
        source_ips=(ipaddress.IPv4Network("198.51.100.7/32"),), note=None, agent=agent,
        created_by=ADMIN, now="2026-01-01T00:00:00+00:00",
    )
    assert relay is not None and not relay.in_subscriptions


# ── «Добавить в подписки»: only this relay's members, every active bundle ──


async def test_add_creates_only_this_relays_members_in_basic_and_extended(estate: _Estate) -> None:
    await estate.add_relay("ru2", in_subscriptions=True)  # already in subscriptions
    basic = await estate.create(KeyBundleKind.BASIC)
    extended = await estate.create(KeyBundleKind.EXTENDED)
    await estate.add_relay("ru1")  # added later, out of subscriptions
    before = {bundle.id: await estate.rows(bundle.id) for bundle in (basic, extended)}
    tokens = {bundle.id: bundle.token for bundle in (basic, extended)}

    await estate.servers.set_subs(ADMIN, (await estate.relay("ru1")).id, True)
    summary = await estate.add("ru1")

    assert [result.outcome for result in summary.results] == [ReconcileOutcome.APPLIED] * 2
    assert summary.keys_created == 2 + 5 and summary.keys_deleted == 0
    for bundle, created in ((basic, ["hysteria2_relay_ru1", "xray_tcp_relay_ru1"]),
                            (extended, sorted(["xray_tcp_relay_ru1", "hysteria2_relay_ru1",
                                               *(f"{name}_relay_ru1" for name in XHTTP)]))):
        after = await estate.rows(bundle.id)
        # Nothing else touched: every earlier child — direct, VLESS XHTTP, ru2 — is
        # the same row with the same values.
        assert {key_id: after[key_id] for key_id in before[bundle.id]} == before[bundle.id]
        added = {key_id: row for key_id, row in after.items() if key_id not in before[bundle.id]}
        assert sorted(str(row[0]) for row in added.values()) == created
        # The bundle's shared expiry and VLESS fingerprint, an active status.
        for slot, status, expires_at, fingerprint in added.values():
            assert status is VpnKeyStatus.ACTIVE and expires_at == EXPIRES_AT
            assert fingerprint == (None if str(slot).startswith("hysteria2") else FINGERPRINT)
        current = await estate.bundle(bundle.id)
        assert current.token == tokens[bundle.id] and current.kind is bundle.kind
    # Served: the ru1 group after the direct one and ru2's (relay id order).
    assert await estate.hosts(basic.id) == [DIRECT_HOST] * 2 + [HOSTS["ru2"]] * 2 + [HOSTS["ru1"]] * 2
    records = [item for item in estate.audit.items if item["action"] == "key_bundle_server_members_added"]
    assert len(records) == 2
    details = records[0]["details"]
    assert isinstance(details, dict) and details["server"] == "ru1" and details["server_action"] == "add"

    again = await estate.add("ru1")
    assert {result.outcome for result in again.results} == {ReconcileOutcome.NOOP}


async def test_add_dry_run_plans_and_writes_nothing(estate: _Estate) -> None:
    await estate.create(KeyBundleKind.BASIC)
    await estate.create(KeyBundleKind.EXTENDED)
    await estate.add_relay("ru1", in_subscriptions=True)
    keys, clients, audits = await _key_count(estate), estate.live_clients(), len(estate.audit.items)

    plan = await estate.add("ru1", dry_run=True)

    assert [result.outcome for result in plan.results] == [ReconcileOutcome.PLANNED] * 2
    assert plan.keys_to_create == 7 and plan.keys_to_delete == 0
    assert plan.results[0].to_create == ("xray_tcp_relay_ru1", "hysteria2_relay_ru1")
    assert (await _key_count(estate), estate.live_clients(), len(estate.audit.items)) == (keys, clients, audits)
    for result in plan.results:
        assert all(not name.endswith("_relay_ru1") for name in await estate.members(result.bundle_id))


@pytest.mark.parametrize("why", ["switched off", "out of subscriptions", "closed", "no such relay"])
async def test_keys_of_a_server_that_gives_none_are_not_added(estate: _Estate, why: str) -> None:
    """Refused before anything is planned: the synchronisation never brings a closed server back."""
    await estate.create(KeyBundleKind.BASIC)
    if why != "no such relay":
        relay = await estate.add_relay("ru1", in_subscriptions=why != "out of subscriptions")
        if why == "switched off":
            await estate.relays.update(ADMIN, relay.id, enabled=False)
        elif why == "closed":
            await estate.servers.close(ADMIN, relay.id, "subs")

    with pytest.raises(InvalidOperation) as exc:
        await estate.add("ru1", dry_run=True)

    assert exc.value.key == "err_srv_add_off"


async def test_a_failing_create_rolls_the_bundle_back_and_the_rest_go_on(estate: _Estate) -> None:
    first = await estate.create(KeyBundleKind.BASIC)
    second = await estate.create(KeyBundleKind.BASIC)
    await estate.add_relay("ru1", in_subscriptions=True)
    before = {bundle.id: await estate.rows(bundle.id) for bundle in (first, second)}
    clients = estate.live_clients()
    real_issue = estate.hysteria.issue
    calls = [0]

    async def fail_once(*args: Any, **kwargs: Any) -> Any:
        calls[0] += 1
        if calls[0] == 1:  # the first bundle's relay Hysteria2 member
            raise RuntimeError("hy2 exploded")
        return await real_issue(*args, **kwargs)

    estate.hysteria.issue = fail_once  # type: ignore[method-assign]

    summary = await estate.add("ru1")

    failed, applied = summary.results
    assert failed.outcome is ReconcileOutcome.FAILED and isinstance(failed.error, RuntimeError)
    assert len(failed.created_key_ids) == 1 and failed.rollback_failed_key_ids == ()
    assert await estate.vpn_keys.get_by_id(failed.created_key_ids[0]) is None
    assert await estate.rows(first.id) == before[first.id]  # exactly as it was
    assert applied.outcome is ReconcileOutcome.APPLIED and len(applied.created_key_ids) == 2
    assert estate.live_clients() == clients + 1  # only the second bundle's VLESS member
    rolled = [item for item in estate.audit.items if item["action"] == "key_bundle_reconcile_rolled_back"]
    assert len(rolled) == 1
    assert isinstance(rolled[0]["details"], dict) and rolled[0]["details"]["server"] == "ru1"
    # A re-run finishes the job for the first bundle only.
    retry = await estate.add("ru1")
    assert [result.outcome for result in retry.results] == [ReconcileOutcome.APPLIED, ReconcileOutcome.NOOP]


async def test_an_anomalous_bundle_is_skipped_with_the_reason(estate: _Estate) -> None:
    odd = await estate.create(KeyBundleKind.BASIC)
    fine = await estate.create(KeyBundleKind.BASIC)
    await estate.add_relay("ru1", in_subscriptions=True)
    hy2 = next(key for key in await estate.children(odd.id) if key.key_type.value == "hysteria2")
    await estate.db.conn.execute(
        "UPDATE vpn_keys SET expires_at = ? WHERE id = ?", ("2031-01-01T00:00:00+00:00", hy2.id)
    )
    await estate.db.commit()
    before = await estate.rows(odd.id)

    summary = await estate.add("ru1")

    skipped, applied = summary.results
    assert skipped.outcome is ReconcileOutcome.SKIPPED and skipped.skip_reason is ReconcileSkipReason.MIXED_EXPIRY
    assert await estate.rows(odd.id) == before
    assert applied.bundle_id == fine.id and applied.outcome is ReconcileOutcome.APPLIED


async def _child(estate: _Estate, bundle_id: int, relay: str | None, key_type: VpnKeyType) -> VpnKey:
    return next(key for key in await estate.children(bundle_id) if key.relay == relay and key.key_type is key_type)


async def _set(estate: _Estate, sql: str, *params: object) -> None:
    await estate.db.conn.execute(sql, params)
    await estate.db.commit()


@pytest.mark.parametrize(
    "case",
    ["duplicate", "inactive_member", "expired", "no_active", "degraded"],
)
async def test_add_skips_every_kind_of_anomalous_bundle_untouched(estate: _Estate, case: str) -> None:
    await estate.add_relay("ru1", in_subscriptions=True)
    bundle = await estate.create(KeyBundleKind.BASIC)
    await estate.add_relay("ru2", in_subscriptions=True)
    expected = {
        "duplicate": ReconcileSkipReason.DUPLICATE_MEMBER,
        "inactive_member": ReconcileSkipReason.INACTIVE_CHILD,
        "expired": ReconcileSkipReason.EXPIRED,
        "no_active": ReconcileSkipReason.NO_ACTIVE_CHILDREN,
        "degraded": ReconcileSkipReason.BACKEND_DEGRADED,
    }[case]
    target = "ru2"
    if case == "duplicate":  # two active children in the direct Hysteria2 slot
        hy2 = await _child(estate, bundle.id, "ru1", VpnKeyType.HYSTERIA2)
        await _set(estate, "UPDATE vpn_keys SET relay = NULL WHERE id = ?", hy2.id)
    elif case == "inactive_member":  # a revoked child holding a slot the add targets
        target = "ru1"
        await estate.hysteria.revoke(ADMIN, (await _child(estate, bundle.id, "ru1", VpnKeyType.HYSTERIA2)).id)
    elif case == "expired":
        await _set(estate, "UPDATE vpn_keys SET expires_at = ? WHERE bundle_id = ?", "2020-01-01T00:00:00+00:00", bundle.id)
    elif case == "no_active":
        await _set(estate, "UPDATE vpn_keys SET status = 'revoked' WHERE bundle_id = ?", bundle.id)
    else:
        estate.health.mark_degraded(VpnKeyType.XRAY, "test")
    before = await estate.rows(bundle.id)

    [result] = (await estate.add(target)).results

    assert result.outcome is ReconcileOutcome.SKIPPED and result.skip_reason is expected
    assert await estate.rows(bundle.id) == before


async def test_remove_skips_a_bundle_on_a_degraded_backend(estate: _Estate) -> None:
    await estate.add_relay("ru1", in_subscriptions=True)
    bundle = await estate.create(KeyBundleKind.BASIC)
    estate.health.mark_degraded(VpnKeyType.XRAY, "test")
    before = await estate.rows(bundle.id)

    [result] = (await estate.remove("ru1")).results

    assert result.skip_reason is ReconcileSkipReason.BACKEND_DEGRADED
    assert await estate.rows(bundle.id) == before


async def test_add_with_every_member_switched_off_skips_with_no_members(
    estate: _Estate, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = await estate.create(KeyBundleKind.BASIC)
    await estate.add_relay("ru1", in_subscriptions=True)

    async def nothing_enabled(_member: object, _relays: object) -> bool:
        return False

    monkeypatch.setattr(estate.service, "_member_enabled", nothing_enabled)
    [result] = (await estate.add("ru1")).results

    assert result.bundle_id == bundle.id and result.skip_reason is ReconcileSkipReason.NO_MEMBERS


async def test_add_finishes_a_removal_of_its_own_relay_and_leaves_other_slots_alone(estate: _Estate) -> None:
    """A child of the relay left ``delete_failed`` by an earlier failure is removed
    and its slot filled afresh; a revoked child of ANOTHER relay is not touched."""
    await estate.add_relay("ru1", in_subscriptions=True)
    await estate.add_relay("ru2", in_subscriptions=True)
    bundle = await estate.create(KeyBundleKind.BASIC)
    children = await estate.children(bundle.id)
    stuck = next(key for key in children if key.relay == "ru1" and key.key_type.value == "xray")
    other = next(key for key in children if key.relay == "ru2" and key.key_type.value == "hysteria2")
    await estate.db.conn.execute("UPDATE vpn_keys SET status = 'delete_failed' WHERE id = ?", (stuck.id,))
    await estate.db.commit()
    other_before = await estate.rows(bundle.id, relay="ru2")

    [result] = (await estate.add("ru1")).results

    assert result.outcome is ReconcileOutcome.APPLIED
    assert result.to_create == ("xray_tcp_relay_ru1",) and result.deleted_key_ids == (stuck.id,)
    assert await estate.rows(bundle.id, relay="ru2") == other_before
    assert other.id in other_before


# ── «Убрать из подписок»: only this relay's members go ──────────────────────


async def test_remove_deletes_only_this_relays_members(estate: _Estate) -> None:
    await estate.add_relay("ru1", in_subscriptions=True)
    await estate.add_relay("ru2", in_subscriptions=True)
    basic = await estate.create(KeyBundleKind.BASIC)
    extended = await estate.create(KeyBundleKind.EXTENDED)
    keep = {bundle.id: {k: v for k, v in (await estate.rows(bundle.id)).items() if not str(v[0]).endswith("_ru1")}
            for bundle in (basic, extended)}
    clients = estate.live_clients()

    plan = await estate.remove("ru1", dry_run=True)
    assert plan.keys_to_delete == 2 + 5 and plan.keys_to_create == 0
    await estate.servers.set_subs(ADMIN, (await estate.relay("ru1")).id, False)
    summary = await estate.remove("ru1")

    assert [result.outcome for result in summary.results] == [ReconcileOutcome.APPLIED] * 2
    assert summary.keys_deleted == 7 and summary.keys_created == 0
    for bundle in (basic, extended):
        assert await estate.rows(bundle.id) == keep[bundle.id]
        assert (await estate.bundle(bundle.id)).token == bundle.token
    assert estate.live_clients() == clients - 1 - 4  # basic: 1 VLESS, extended: 4 VLESS
    assert await estate.hosts(basic.id) == [DIRECT_HOST] * 2 + [HOSTS["ru2"]] * 2
    removed = [item for item in estate.audit.items if item["action"] == "key_bundle_server_members_removed"]
    assert len(removed) == 2
    again = await estate.remove("ru1")
    assert {result.outcome for result in again.results} == {ReconcileOutcome.NOOP}


async def test_remove_skips_a_bundle_it_would_leave_without_an_active_key(estate: _Estate) -> None:
    await estate.add_relay("ru1", in_subscriptions=True)
    bundle = await estate.create(KeyBundleKind.BASIC)
    await estate.db.conn.execute(
        "UPDATE vpn_keys SET status = 'revoked' WHERE bundle_id = ? AND relay IS NULL", (bundle.id,)
    )
    await estate.db.commit()
    before = await estate.rows(bundle.id)

    [result] = (await estate.remove("ru1")).results

    assert result.outcome is ReconcileOutcome.SKIPPED and result.skip_reason is ReconcileSkipReason.WOULD_EMPTY
    assert await estate.rows(bundle.id) == before


async def test_remove_counts_a_switched_off_relay_as_serving_nothing(estate: _Estate) -> None:
    """Direct children revoked, the rest on ru1 and on ru2 — and ru2 is switched
    off, so the renderer skips its children. Removing ru1 would leave nothing to
    serve (a 404): skipped. Removing ru2 instead loses nothing served: allowed."""
    await estate.add_relay("ru1", in_subscriptions=True)
    ru2 = await estate.add_relay("ru2", in_subscriptions=True)
    bundle = await estate.create(KeyBundleKind.BASIC)
    await _set(estate, "UPDATE vpn_keys SET status = 'revoked' WHERE bundle_id = ? AND relay IS NULL", bundle.id)
    await estate.relays.update(ADMIN, ru2.id, enabled=False)
    before = await estate.rows(bundle.id)

    [result] = (await estate.remove("ru1")).results

    assert result.outcome is ReconcileOutcome.SKIPPED and result.skip_reason is ReconcileSkipReason.WOULD_EMPTY
    assert await estate.rows(bundle.id) == before
    assert await estate.hosts(bundle.id) == [HOSTS["ru1"]] * 2  # still served
    [result] = (await estate.remove("ru2")).results
    assert result.outcome is ReconcileOutcome.APPLIED and len(result.deleted_key_ids) == 2
    assert await estate.hosts(bundle.id) == [HOSTS["ru1"]] * 2


async def test_only_a_superadmin_runs_it(estate: _Estate) -> None:
    from services.errors import AccessDenied

    await estate.add_relay("ru1", in_subscriptions=True)
    with pytest.raises(AccessDenied):
        await estate.service.reconcile_server_members("ru1", ServerMembersAction.ADD, actor_user_id=OWNER)


# ── stand-ins of Telegram, shared with the tests of the screens ─────────────────


class _Message:
    def __init__(self) -> None:
        self.message_id = 1
        self.chat = SimpleNamespace(id=ADMIN, type="private")
        self.edits: list[tuple[str, Any]] = []

    async def edit_text(self, text: str, reply_markup: Any = None) -> None:
        self.edits.append((text, reply_markup))


class _Callback:
    def __init__(self, data: str, user_id: int = ADMIN) -> None:
        self.from_user = SimpleNamespace(id=user_id)
        self.message = _Message()
        self.data = data
        self.answers: list[tuple[str, bool | None]] = []

    async def answer(self, text: str | None = None, show_alert: bool | None = None, **kwargs: object) -> None:
        self.answers.append((text or "", show_alert))


def _callbacks(markup: Any) -> list[str]:
    return [button.callback_data for row in markup.inline_keyboard for button in row]
