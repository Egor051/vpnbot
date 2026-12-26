"""Relays managed from the admin panel instead of .env (relays table, v38).

Covers:

* the relays table — fresh database and an upgrade from a populated v37 one;
* the obsolete RELAY_* variables: never read, one WARNING at startup;
* RelayService — validation of every field, the immutable name, a name still
  carried by keys, SUPERADMIN-only access, the audit trail;
* deletion — with no keys, with keys (each through the key's normal delete path:
  a bundle child goes, its bundle stays), a key that fails (the relay stays, a
  retry finishes), «disable instead»;
* edits take effect at once — single links, the subscription, and a second
  process (the read-only subscription store) without a restart;
* several relays — subscription groups in relay order, «в подписках» = off;
* anomaly detection and the health loop reading relays from the database;
* the panel's handlers — list, card, the add wizard, an edit, stale callbacks.
"""

from __future__ import annotations

import base64
import ipaddress
import logging
from collections.abc import Collection
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from urllib.parse import unquote

import aiosqlite
import pytest
from stage_log import StageLog
from conftest import make_relay
from test_relay import (
    ADMIN,
    DIRECT_HOST,
    FLAG,
    OWNER,
    RELAY_HOST,
    _Ids,
    _minimal_env,
    _Modules,
    _owner,
    _settings,
)

from adapters.clock import ClockProvider
from bot.fsm.states import AdminRelayStates
from bot.handlers import admin_relays as panel
from bot.input_prompt import InputPromptMiddleware, ShownMessagesMiddleware
from config.settings import Settings, load_settings
from db.database import CURRENT_SCHEMA_VERSION, Database
from i18n import t
from models.dto import ServerPolicy, TelegramUserProfile, User
from models.enums import AuditEntityType, KeyBundleKind, KeyBundleStatus, UserRole, VpnKeyStatus, VpnKeyType
from repositories.key_bundles import KeyBundleRepository
from repositories.relays import RelayRepository
from repositories.users import UserRepository
from repositories.vpn_keys import VpnKeyRepository
from services.anomaly_detection import AnomalyDetectionService
from services.errors import AccessDenied, InvalidOperation, NotFound
from services.hysteria import HysteriaService
from services.key_bundles import KeyBundleService, subscription_sort_key
from services.relay import RelayCatalog, RelaySnapshot, RelayUnavailable
from services.relay_health import RelayHealthSupervisor
from services.relays import RelayService, warn_legacy_relay_env
from services.xray import XrayService
from subscription_server.render import render_links
from subscription_server.store import BundleView, ReadOnlyBundleStore

MODERATOR = 5
NEW_HOST = "relay2.example.net"


# ── harness ───────────────────────────────────────────────────────────────────


class _Users:
    """ADMIN is the superadmin; MODERATOR and OWNER are not."""

    def _role(self, user_id: int) -> UserRole:
        if user_id == ADMIN:
            return UserRole.SUPERADMIN
        if user_id == MODERATOR:
            return UserRole.MODERATOR
        return UserRole.APPROVED_USER

    async def get_user(self, user_id: int) -> User:
        return User(user_id, f"user{user_id}", "User", self._role(user_id), "now", "now", None)

    async def require_approved_or_admin(self, user_id: int) -> User:
        return await self.get_user(user_id)

    async def require_superadmin(self, user_id: int) -> User:
        user = await self.get_user(user_id)
        if user.role is not UserRole.SUPERADMIN:
            raise AccessDenied("Недостаточно прав", key="err_insufficient_rights")
        return user


class _Audit:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    async def write_best_effort(self, **kwargs: Any) -> None:
        self.rows.append(kwargs)

    async def write(self, **kwargs: Any) -> None:
        self.rows.append(kwargs)

    async def last_of(self, actions: Collection[str]) -> str | None:
        return next((str(r["action"]) for r in reversed(self.rows) if r["action"] in actions), None)

    def actions(self, entity_type: AuditEntityType | None = None) -> list[str]:
        return [
            str(row["action"]) for row in self.rows if entity_type is None or row["entity_type"] is entity_type
        ]


class _Adapter:
    """Records clients; ``fail_on`` uuids make ``remove_client`` raise once each."""

    def __init__(self) -> None:
        self.clients: list[str] = []
        self.removed: list[str] = []
        self.fail_on: set[str] = set()

    async def add_client(self, **kwargs: object) -> object:
        self.clients.append(str(kwargs["uuid_value"]))
        return SimpleNamespace(short_id_inserted=False)

    async def remove_client(self, **kwargs: object) -> None:
        uuid_value = str(kwargs["uuid_value"])
        if uuid_value in self.fail_on:
            self.fail_on.discard(uuid_value)
            raise RuntimeError("xray -test failed")
        self.removed.append(uuid_value)


class _World:
    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path
        self.settings: Settings = _settings(tmp_path)

    async def start(self) -> _World:
        self.db = Database(self.tmp_path / "vpn.db")
        await self.db.connect()
        await self.db.bootstrap()
        users_repo = UserRepository(self.db)
        for uid in (ADMIN, OWNER, MODERATOR):
            await users_repo.upsert_profile(
                TelegramUserProfile(uid, f"user{uid}", "User"), UserRole.APPROVED_USER, "now"
            )
        self.audit = _Audit()
        self.catalog = RelayCatalog()
        self.relay_repo = RelayRepository(self.db)
        self.vpn_keys = VpnKeyRepository(self.db)
        self.bundle_repo = KeyBundleRepository(self.db)
        self.adapter = _Adapter()
        clock = ClockProvider()
        ids = _Ids()
        self.xray = XrayService(
            vpn_keys=self.vpn_keys,
            users=_Users(),  # type: ignore[arg-type]
            adapter=self.adapter,  # type: ignore[arg-type]
            settings=self.settings,
            clock=clock,
            ids=ids,  # type: ignore[arg-type]
            audit=self.audit,  # type: ignore[arg-type]
            xhttp_adapter=_Adapter(),  # type: ignore[arg-type]
            relays=self.catalog,
        )
        self.hysteria = HysteriaService(
            vpn_keys=self.vpn_keys,
            users=_Users(),  # type: ignore[arg-type]
            settings=self.settings,
            clock=clock,
            ids=ids,  # type: ignore[arg-type]
            audit=self.audit,  # type: ignore[arg-type]
            modules=_Modules(),  # type: ignore[arg-type]
            relays=self.catalog,
        )
        self.bundles = KeyBundleService(
            bundles=self.bundle_repo,
            users=_Users(),  # type: ignore[arg-type]
            xray=self.xray,
            hysteria=self.hysteria,
            modules=_Modules(),  # type: ignore[arg-type]
            settings=self.settings,
            clock=clock,
            ids=ids,  # type: ignore[arg-type]
            audit=self.audit,  # type: ignore[arg-type]
            relays=self.catalog,
        )
        self.relays = RelayService(
            relays=self.relay_repo,
            users=_Users(),  # type: ignore[arg-type]
            audit=self.audit,  # type: ignore[arg-type]
            clock=clock,
            catalog=self.catalog,
            key_deleters={
                VpnKeyType.XRAY: self.xray.delete_xray_key,
                VpnKeyType.HYSTERIA2: self.hysteria.delete_hysteria2_key,
            },
        )
        return self

    async def close(self) -> None:
        await self.db.close()

    async def add_relay(self, name: str = "ru1", **kwargs: Any) -> Any:
        # «в подписках» unless a test says otherwise: most tests here are about a
        # relay that new bundles get members through (a new relay starts out of
        # subscriptions — tests/test_relay_subscriptions.py).
        values: dict[str, Any] = {"host": RELAY_HOST, "source_ips": "198.51.100.7", "in_subscriptions": True}
        values.update(kwargs)
        return await self.relays.create(ADMIN, name=name, **values)

    async def view(self, bundle_id: int) -> BundleView:
        bundle = await self.bundle_repo.get_by_id(bundle_id)
        assert bundle is not None
        keys = tuple(await self.bundle_repo.list_keys_of_bundle(bundle_id))
        return BundleView(
            bundle=bundle, keys=keys, traffic=None, relays=RelaySnapshot.of(await self.relay_repo.list_all())
        )


@pytest.fixture
async def world(tmp_path: Path) -> Any:
    w = await _World(tmp_path).start()
    try:
        yield w
    finally:
        await w.close()


def _fragment(link: str) -> str:
    return unquote(link.split("#", 1)[1])


# ── migration v38 ─────────────────────────────────────────────────────────────


async def test_fresh_database_has_an_empty_relays_table(tmp_path: Path) -> None:
    db = Database(tmp_path / "vpn.db")
    await db.connect()
    try:
        await db.bootstrap()
        version = await db.conn.execute_fetchone("SELECT value FROM schema_meta WHERE key = 'schema_version'")
        assert version is not None and int(version["value"]) == CURRENT_SCHEMA_VERSION >= 44
        assert await RelayRepository(db).count() == 0
        columns = {row["name"] for row in await db.conn.execute_fetchall("PRAGMA table_info(relays)")}
        assert columns == {
            "id", "name", "label", "host", "source_ips", "enabled", "note",
            "created_at", "updated_at", "created_by", "updated_by",
            # how the relay is managed: its agent, all NULL without one (v44)
            "ssh_host", "ssh_port", "host_key", "target_host", "tcp_ports", "udp_ports",
            "agent_version", "agent_paired_at", "agent_status_json", "agent_status_at",
            # managed through another relay (v47); the hub role of v46 is gone (v53)
            "via_hub",
            # in Russia or abroad (v50)
            "location",
        }
        tables = {row["name"] for row in await db.conn.execute_fetchall("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "relay_agents" not in tables
        # vpn_keys.relay is deliberately NOT a foreign key to relays.
        fks = await db.conn.execute_fetchall("PRAGMA foreign_key_list(vpn_keys)")
        assert all(row["table"] != "relays" for row in fks)
    finally:
        await db.close()


async def test_v37_upgrade_keeps_relay_keys_and_a_relay_row_gives_them_back(tmp_path: Path) -> None:
    """A v37 host that used the .env relay: the migrations leave vpn_keys.relay as it
    was and the relays table starts empty (nothing is seeded from .env any more);
    once the relay row exists, its keys' links point at its host again."""
    from test_schema_upgrade_path import _materialise

    db_path = tmp_path / "vpn.db"
    await _materialise(db_path, 37)
    db = Database(db_path)
    await db.connect()
    try:
        await db.bootstrap()
        async with aiosqlite.connect(db_path) as conn:
            rows = await (await conn.execute("SELECT id, relay FROM vpn_keys ORDER BY id")).fetchall()
        assert [(int(r[0]), r[1]) for r in rows] == [(20, None), (21, "ru1"), (22, "ru1"), (24, None), (25, "ru1")]
        relay_repo = RelayRepository(db)
        assert await relay_repo.count() == 0
        await relay_repo.create(
            name="ru1", label="relay", host=RELAY_HOST,
            source_ips=(ipaddress.IPv4Network("198.51.100.7/32"),), now="2026-01-01T00:00:00+00:00", in_subscriptions=True,
        )
        bundle_repo = KeyBundleRepository(db)
        bundle = await bundle_repo.get_by_id(1)
        assert bundle is not None
        view = BundleView(
            bundle=bundle,
            keys=tuple(await bundle_repo.list_keys_of_bundle(1)),
            traffic=None,
            relays=RelaySnapshot.of(await relay_repo.list_all()),
        )
        links = render_links(view, _settings(tmp_path))
        assert len(links) == 2
        assert DIRECT_HOST in links[0] and RELAY_HOST in links[1]
        assert _fragment(links[1]) == f"xray_tcp_Ii999_relay{FLAG}"
    finally:
        await db.close()


# ── the obsolete RELAY_* in .env ──────────────────────────────────────────────


def _legacy_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, **values: str) -> Settings:
    _minimal_env(monkeypatch, tmp_path)
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    return load_settings()


async def test_obsolete_relay_vars_draw_one_warning_and_create_nothing(
    world: _World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    settings = _legacy_env(
        monkeypatch, tmp_path,
        RELAY_ENABLED="true", RELAY_NAME="msk-2", RELAY_HOST=RELAY_HOST, RELAY_SOURCE_IPS="198.51.100.7, 203.0.113.0/28",
    )
    with caplog.at_level(logging.INFO, logger="services.relays"):
        assert warn_legacy_relay_env(settings) is True
    assert await world.relay_repo.count() == 0
    records = [r for r in caplog.records if r.name == "services.relays"]
    assert [r.levelno for r in records] == [logging.WARNING]
    message = records[0].getMessage()
    assert "устарели" in message and "удалите" in message
    for name in ("RELAY_ENABLED", "RELAY_NAME", "RELAY_HOST", "RELAY_SOURCE_IPS"):
        assert name in message


async def test_garbage_obsolete_relay_vars_still_start_with_one_warning(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    settings = _legacy_env(monkeypatch, tmp_path, RELAY_ENABLED="true", RELAY_HOST="bad host", RELAY_SOURCE_IPS="nope")
    with caplog.at_level(logging.WARNING, logger="services.relays"):
        assert warn_legacy_relay_env(settings) is True
    assert len([r for r in caplog.records if r.name == "services.relays"]) == 1


async def test_no_relay_vars_no_warning(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    settings = _legacy_env(monkeypatch, tmp_path)
    with caplog.at_level(logging.INFO, logger="services.relays"):
        assert warn_legacy_relay_env(settings) is False
    assert not [r for r in caplog.records if r.name == "services.relays"]


# ── RelayService: validation, immutability, rights, audit ─────────────────────


async def test_create_normalizes_and_audits(world: _World) -> None:
    relay = await world.relays.create(
        ADMIN, name="ru1", host=" relay.example.net ", source_ips=" 198.51.100.7 , 203.0.113.0/28,", note=" spb "
    )
    assert relay.host == RELAY_HOST
    assert relay.label == "relay"
    assert relay.note == "spb"
    assert relay.source_ips == (ipaddress.IPv4Network("198.51.100.7/32"), ipaddress.IPv4Network("203.0.113.0/28"))
    raw = await world.db.conn.execute_fetchone("SELECT source_ips, created_by FROM relays WHERE id = ?", (relay.id,))
    assert raw is not None and raw["source_ips"] == "198.51.100.7,203.0.113.0/28" and raw["created_by"] == ADMIN
    created = [row for row in world.audit.rows if row["action"] == "relay_created"]
    assert len(created) == 1 and created[0]["actor_user_id"] == ADMIN
    assert created[0]["details"]["host"] == RELAY_HOST
    assert world.catalog.snapshot.get("ru1") == relay


@pytest.mark.parametrize(
    ("field", "value", "key"),
    [
        ("name", "RU1", "err_relay_name_invalid"),
        ("name", "-ru1", "err_relay_name_invalid"),
        ("name", "r" * 33, "err_relay_name_invalid"),
        ("name", "ru_1", "err_relay_name_invalid"),
        ("host", "", "err_relay_host_required"),
        ("host", "2001:db8::1", "err_relay_host_invalid"),
        ("host", "bad host", "err_relay_host_invalid"),
        ("host", "1.2.3.256", "err_relay_host_invalid"),
        ("host", "relay.example.net\n", "err_relay_host_invalid"),
        # Clients cannot reach these, and the health loop would probe them from main
        # every pass (audit Z09-003).
        ("host", "127.0.0.1", "relay_pair_private_address"),
        ("host", "10.0.0.5", "relay_pair_private_address"),
        ("host", "192.168.1.10", "relay_pair_private_address"),
        ("host", "169.254.169.254", "relay_pair_private_address"),
        ("host", "100.64.0.1", "relay_pair_private_address"),
        ("source_ips", "", "err_relay_source_ips_required"),
        ("source_ips", ",", "err_relay_source_ips_required"),
        ("source_ips", "198.51.100.7,garbage", "err_relay_source_ips_invalid"),
        ("source_ips", "198.51.100.7/24", "err_relay_source_ips_invalid"),
        ("source_ips", "2001:db8::1", "err_relay_source_ips_invalid"),
        ("label", "", "err_relay_label_invalid"),
        ("label", "   ", "err_relay_label_invalid"),
        ("label", "r" * 17, "err_relay_label_invalid"),
        ("label", "🇷🇺" * 9, "err_relay_label_invalid"),  # 18 code points
        ("label", "re\nlay", "err_relay_label_invalid"),
        ("label", "re\tlay", "err_relay_label_invalid"),
        ("label", "re\u2028lay", "err_relay_label_invalid"),
        ("label", "re\x7flay", "err_relay_label_invalid"),
        ("note", "two\nlines", "err_relay_note_invalid"),
        ("note", "x" * 300, "err_relay_note_invalid"),
    ],
)
async def test_every_field_is_validated(world: _World, field: str, value: str, key: str) -> None:
    values: dict[str, Any] = {"name": "ru1", "host": RELAY_HOST, "source_ips": "198.51.100.7"}
    values[field] = value
    with pytest.raises(InvalidOperation) as excinfo:
        await world.relays.create(ADMIN, **values)
    assert excinfo.value.key == key
    assert await world.relay_repo.count() == 0


async def test_source_ip_error_names_the_bad_entry(world: _World) -> None:
    with pytest.raises(InvalidOperation) as excinfo:
        await world.relays.create(ADMIN, name="ru1", host=RELAY_HOST, source_ips="198.51.100.7, 10.0.0.300 ,203.0.113.1")
    assert excinfo.value.params == {"value": "10.0.0.300"}


async def test_edits_are_validated_too(world: _World) -> None:
    relay = await world.add_relay()
    for kwargs, key in (
        ({"host": "::1"}, "err_relay_host_invalid"),
        ({"host": "169.254.169.254"}, "relay_pair_private_address"),
        ({"source_ips": ""}, "err_relay_source_ips_required"),
        ({"label": "r" * 17}, "err_relay_label_invalid"),
    ):
        with pytest.raises(InvalidOperation) as excinfo:
            await world.relays.update(ADMIN, relay.id, **kwargs)
        assert excinfo.value.key == key
    assert await world.relay_repo.get_by_id(relay.id) == relay


@pytest.mark.parametrize(
    ("typed", "stored"),
    [
        ("🇷🇺➜", "🇷🇺➜"),
        ("➜", "➜"),
        ("  🇷🇺 ➜  ", "🇷🇺 ➜"),  # surrounding whitespace is trimmed, inner kept
        ("ru_", "ru_"),
        ("Relay", "Relay"),
        ("Москва", "Москва"),
        ("a<b>&c", "a<b>&c"),
        ("🏴\U000e0067\U000e0062\U000e0073\U000e0063\U000e0074\U000e007f", "🏴\U000e0067\U000e0062\U000e0073\U000e0063\U000e0074\U000e007f"),
        ("👨\u200d👩\u200d👧", "👨\u200d👩\u200d👧"),  # ZWJ sequence
        ("r" * 16, "r" * 16),
    ],
)
async def test_labels_take_emoji_and_any_symbols(world: _World, typed: str, stored: str) -> None:
    relay = await world.add_relay(label=typed)
    assert relay.label == stored
    stored_row = await world.relay_repo.get_by_id(relay.id)
    assert stored_row is not None and stored_row.label == stored
    # The edit path takes the same values.
    await world.relays.update(ADMIN, relay.id, label="tmp")
    other = await world.add_relay("ru2", label="b", host="b.example.net", source_ips="198.51.100.8")
    updated = await world.relays.update(ADMIN, other.id, label=typed)
    assert updated.relay.label == stored


async def test_names_and_labels_are_unique(world: _World) -> None:
    await world.add_relay("ru1")
    with pytest.raises(InvalidOperation) as excinfo:
        await world.add_relay("ru1", label="other")
    assert excinfo.value.key == "err_relay_name_taken"
    with pytest.raises(InvalidOperation) as excinfo:
        await world.add_relay("ru2")  # default label "relay" is taken
    assert excinfo.value.key == "err_relay_label_taken"
    second = await world.add_relay("ru2", label="msk")
    with pytest.raises(InvalidOperation) as excinfo:
        await world.relays.update(ADMIN, second.id, label="relay")
    assert excinfo.value.key == "err_relay_label_taken"


async def test_the_name_is_immutable(world: _World) -> None:
    relay = await world.add_relay()
    with pytest.raises(TypeError):
        await world.relays.update(ADMIN, relay.id, name="ru9")  # type: ignore[call-arg]
    with pytest.raises(ValueError, match="name"):
        await world.relay_repo.update(relay.id, {"name": "ru9"}, now="now", updated_by=ADMIN)
    stored = await world.relay_repo.get_by_id(relay.id)
    assert stored is not None and stored.name == "ru1"


@pytest.mark.parametrize("status", ["active", "revoked", "deleted"])
async def test_a_name_still_carried_by_keys_cannot_be_reused(world: _World, status: str) -> None:
    """Keys — even deleted ones — keep the name forever; a new relay under it would
    silently re-point them."""
    # A relay "old1" once existed; its row is gone, one of its keys is left behind.
    await world.relay_repo.create(
        name="old1", label="old", host=RELAY_HOST, source_ips=(ipaddress.IPv4Network("198.51.100.7/32"),), now="now"
    )
    key = await world.vpn_keys.create_pending(
        owner_user_id=OWNER, username="u", key_type=VpnKeyType.XRAY, note=None, payload={}, public_payload={},
        created_by=OWNER, now="now", relay="old1",
    )
    await world.db.conn.execute("UPDATE vpn_keys SET status = ? WHERE id = ?", (status, key.id))
    await world.db.conn.execute("DELETE FROM relays WHERE name = 'old1'")
    await world.db.commit()
    with pytest.raises(InvalidOperation) as excinfo:
        await world.add_relay("old1")
    assert excinfo.value.key == "err_relay_name_used_by_keys"
    with pytest.raises(InvalidOperation):
        await world.relays.check_new_name(ADMIN, "old1")
    assert await world.relays.check_new_name(ADMIN, "fresh1") == "fresh1"


@pytest.mark.parametrize("actor", [OWNER, MODERATOR])
async def test_only_a_superadmin_may_touch_relays(world: _World, actor: int) -> None:
    relay = await world.add_relay()
    calls = [
        world.relays.list_overview(actor),
        world.relays.get(actor, relay.id),
        world.relays.usage(actor, relay.id),
        world.relays.check_new_name(actor, "ru2"),
        world.relays.create(actor, name="ru2", host=NEW_HOST, source_ips="203.0.113.5", label="b"),
        world.relays.update(actor, relay.id, host=NEW_HOST),
        world.relays.add_source_ip(actor, relay.id, "203.0.113.5"),
        world.relays.delete(actor, relay.id, with_keys=True),
    ]
    for call in calls:
        with pytest.raises(AccessDenied):
            await call
    assert await world.relay_repo.get_by_id(relay.id) == relay
    assert world.audit.actions(AuditEntityType.RELAY) == ["relay_created"]


async def test_update_audits_before_and_after(world: _World) -> None:
    relay = await world.add_relay()
    result = await world.relays.update(ADMIN, relay.id, label="msk", enabled=False, note="spb")
    assert result.changed == ("enabled", "label", "note")
    row = [r for r in world.audit.rows if r["action"] == "relay_updated"][-1]
    assert row["actor_user_id"] == ADMIN and row["entity_id"] == relay.id
    assert row["details"]["changes"] == {
        "enabled": {"before": True, "after": False},
        "label": {"before": "relay", "after": "msk"},
        "note": {"before": None, "after": "spb"},
    }
    # A no-op edit changes nothing and writes nothing.
    again = await world.relays.update(ADMIN, relay.id, label="msk")
    assert again.changed == ()
    assert world.audit.actions(AuditEntityType.RELAY).count("relay_updated") == 1
    stored = await world.relay_repo.get_by_id(relay.id)
    assert stored is not None and stored.updated_by == ADMIN


async def test_a_missing_relay_is_not_found(world: _World) -> None:
    for call in (
        world.relays.get(ADMIN, 99),
        world.relays.update(ADMIN, 99, host=NEW_HOST),
        world.relays.delete(ADMIN, 99, with_keys=False),
    ):
        with pytest.raises(NotFound) as excinfo:
            await call
        assert excinfo.value.key == "err_relay_not_found"


# ── delete ────────────────────────────────────────────────────────────────────


async def test_delete_a_relay_without_keys(world: _World) -> None:
    relay = await world.add_relay()
    report = await world.relays.delete(ADMIN, relay.id, with_keys=False)
    assert report.deleted and report.deleted_key_ids == ()
    assert await world.relay_repo.count() == 0
    assert world.catalog.snapshot.get("ru1") is None
    assert world.audit.actions(AuditEntityType.RELAY)[-1] == "relay_deleted"


async def _relay_estate(world: _World) -> dict[str, Any]:
    """A relay with a single VLESS key, a single hy2 key and a basic bundle."""
    await world.add_relay()
    single_vless = (await world.xray.create_xray_key(ADMIN, _owner(), None, relay="ru1")).key
    single_hy2 = (await world.hysteria.issue(ADMIN, _owner(), None, relay="ru1")).key
    direct = (await world.xray.create_xray_key(ADMIN, _owner(), None)).key
    bundle = await world.bundles.create_bundle(ADMIN, _owner(), None, kind=KeyBundleKind.BASIC)
    await world.db.conn.execute(
        "INSERT INTO vpn_key_traffic_stats (key_id, downloaded_bytes, uploaded_bytes, last_success_at, available) "
        "VALUES (?, 1000, 200, 'now', 1)",
        (single_vless.id,),
    )
    await world.db.commit()
    return {"vless": single_vless, "hy2": single_hy2, "direct": direct, "bundle": bundle}


async def test_usage_counts_keys_bundles_and_singles(world: _World) -> None:
    estate = await _relay_estate(world)
    relay = await world.relay_repo.get_by_name("ru1")
    assert relay is not None
    _, usage = await world.relays.usage(ADMIN, relay.id)
    assert (usage.keys, usage.bundle_keys, usage.bundles, usage.active_keys, usage.single_active_keys) == (4, 2, 1, 4, 2)
    overview = await world.relays.list_overview(ADMIN)
    assert [(o.relay.name, o.active_keys) for o in overview] == [("ru1", 4)]
    assert estate["direct"].relay is None


async def test_delete_without_keys_flag_refuses_while_keys_remain(world: _World) -> None:
    await _relay_estate(world)
    relay = await world.relay_repo.get_by_name("ru1")
    assert relay is not None
    report = await world.relays.delete(ADMIN, relay.id, with_keys=False)
    assert not report.deleted and report.remaining_keys == 4
    assert await world.relay_repo.count() == 1


async def test_delete_with_keys_goes_through_the_key_delete_path(world: _World) -> None:
    estate = await _relay_estate(world)
    relay = await world.relay_repo.get_by_name("ru1")
    assert relay is not None
    bundle = estate["bundle"].bundle
    relay_children = [k for k in estate["bundle"].keys if k.relay]
    direct_children = [k for k in estate["bundle"].keys if not k.relay]

    stages = StageLog()
    report = await world.relays.delete(ADMIN, relay.id, with_keys=True, on_stage=stages)
    count = len(report.deleted_key_ids)
    assert count and stages == [*(("keys", number, count) for number in range(count)), ("record", None, None)]

    assert report.deleted
    assert sorted(report.deleted_key_ids) == sorted(
        [estate["vless"].id, estate["hy2"].id, *(k.id for k in relay_children)]
    )
    assert await world.relay_repo.count() == 0
    # Every relay key is gone, every other key is untouched.
    for key_id in report.deleted_key_ids:
        assert await world.vpn_keys.get_by_id(key_id) is None
    assert await world.vpn_keys.get_by_id(estate["direct"].id) is not None
    # The VLESS ones were removed from Xray, through the adapter.
    vless_uuids = {k.uuid for k in (estate["vless"], *relay_children) if k.key_type is VpnKeyType.XRAY}
    assert vless_uuids <= set(world.adapter.removed)
    # Traffic was archived, exactly as deleting the key on its own screen does.
    archived = await world.db.conn.execute_fetchone(
        "SELECT downloaded_bytes FROM deleted_key_traffic_archive WHERE key_id = ?", (estate["vless"].id,)
    )
    assert archived is not None and int(archived["downloaded_bytes"]) == 1000
    # Each key's own audit entry was written by its service.
    actions = world.audit.actions()
    assert actions.count("xray_key_hard_deleted") == 2 and actions.count("hysteria2_key_hard_deleted") == 2
    # The bundle survives with its direct members.
    kept = await world.bundle_repo.get_by_id(bundle.id)
    assert kept is not None and kept.status is KeyBundleStatus.ACTIVE
    children = await world.bundle_repo.list_keys_of_bundle(bundle.id)
    assert {k.id for k in children} == {k.id for k in direct_children}
    deleted = [r for r in world.audit.rows if r["action"] == "relay_deleted"][-1]
    assert sorted(deleted["details"]["deleted_key_ids"]) == sorted(report.deleted_key_ids)


async def test_a_failing_key_stops_the_delete_and_a_retry_finishes(world: _World) -> None:
    estate = await _relay_estate(world)
    relay = await world.relay_repo.get_by_name("ru1")
    assert relay is not None
    world.adapter.fail_on.add(str(estate["bundle"].keys[2].uuid))  # the bundle's relay VLESS child

    report = await world.relays.delete(ADMIN, relay.id, with_keys=True)
    assert not report.deleted
    assert report.failed_key_id == estate["bundle"].keys[2].id
    assert isinstance(report.failure, Exception)
    assert report.remaining_keys >= 1
    assert estate["vless"].id in report.deleted_key_ids
    assert await world.relay_repo.get_by_id(relay.id) is not None
    assert "relay_delete_incomplete" in world.audit.actions(AuditEntityType.RELAY)
    # The relay is still in the snapshot (not deleted), so its remaining keys still render.
    assert world.catalog.snapshot.get("ru1") is not None

    retry = await world.relays.delete(ADMIN, relay.id, with_keys=True)
    assert retry.deleted
    assert await world.relay_repo.count() == 0
    assert await world.vpn_keys.get_by_id(estate["bundle"].keys[2].id) is None


async def test_disable_instead_of_delete_keeps_the_keys(world: _World) -> None:
    estate = await _relay_estate(world)
    relay = await world.relay_repo.get_by_name("ru1")
    assert relay is not None
    await world.relays.update(ADMIN, relay.id, enabled=False)
    stored = await world.vpn_keys.get_by_id(estate["vless"].id)
    assert stored is not None and stored.status is VpnKeyStatus.ACTIVE
    with pytest.raises(RelayUnavailable):
        world.xray.connection_link(stored)
    # …and it is no longer offered for new keys.
    with pytest.raises(RelayUnavailable):
        await world.xray.create_xray_key(ADMIN, _owner(), None, relay="ru1")


# ── issuing a key races a relay being deleted or switched off ─────────────────


async def _key_rows(world: _World) -> list[tuple[int, str, str | None]]:
    rows = await world.db.conn.execute_fetchall("SELECT id, status, relay FROM vpn_keys ORDER BY id")
    return [(int(r["id"]), str(r["status"]), r["relay"]) for r in rows]


@pytest.mark.parametrize("gone", ["deleted", "disabled"])
async def test_the_key_insert_itself_requires_an_enabled_relay(world: _World, gone: str) -> None:
    """The relay check and the key write are one statement, so a relay deleted (or
    switched off) after the service's up-front check can never get a new key."""
    relay = await world.add_relay()
    if gone == "deleted":
        await world.db.conn.execute("DELETE FROM relays WHERE id = ?", (relay.id,))
    else:
        await world.db.conn.execute("UPDATE relays SET enabled = 0 WHERE id = ?", (relay.id,))
    await world.db.commit()
    with pytest.raises(RelayUnavailable):
        await world.vpn_keys.create_pending(
            owner_user_id=OWNER, username="u", key_type=VpnKeyType.XRAY, note=None, payload={},
            public_payload={}, created_by=OWNER, now="now", relay="ru1",
        )
    assert await _key_rows(world) == []
    # A direct key is unaffected.
    await world.vpn_keys.create_pending(
        owner_user_id=OWNER, username="u", key_type=VpnKeyType.XRAY, note=None, payload={},
        public_payload={}, created_by=OWNER, now="now",
    )
    assert len(await _key_rows(world)) == 1


async def test_a_relay_deleted_while_a_key_is_being_issued_leaves_nothing_behind(world: _World) -> None:
    """The bot's snapshot still offers the relay (the service's check passes), but
    the admin deleted it during the awaits that follow: no row, no Xray client."""
    await world.add_relay()
    snapshot = world.catalog.snapshot
    relay = await world.relay_repo.get_by_name("ru1")
    assert relay is not None
    assert (await world.relays.delete(ADMIN, relay.id, with_keys=False)).deleted
    world.catalog.replace(snapshot)  # the issuing coroutine checked before the delete
    with pytest.raises(RelayUnavailable):
        await world.xray.create_xray_key(ADMIN, _owner(), None, relay="ru1")
    with pytest.raises(RelayUnavailable):
        await world.hysteria.issue(ADMIN, _owner(), None, relay="ru1")
    assert await _key_rows(world) == []
    assert world.adapter.clients == []


async def test_a_key_inserted_first_blocks_the_relay_delete(world: _World) -> None:
    """The other order: the key's row is written first — the plain delete refuses."""
    relay = await world.add_relay()
    await world.vpn_keys.create_pending(
        owner_user_id=OWNER, username="u", key_type=VpnKeyType.XRAY, note=None, payload={},
        public_payload={}, created_by=OWNER, now="now", relay="ru1",
    )
    report = await world.relays.delete(ADMIN, relay.id, with_keys=False)
    assert not report.deleted and report.remaining_keys == 1


def _switch_off_after_insert(world: _World, monkeypatch: pytest.MonkeyPatch, relay_id: int) -> None:
    """The admin switches the relay off right after the next relay key's row is written."""
    real_create = world.vpn_keys.create_pending
    fired = {"done": False}

    async def create_then_switch_off(**kwargs: Any) -> Any:
        key = await real_create(**kwargs)
        if kwargs.get("relay") and not fired["done"]:
            fired["done"] = True
            await world.relays.update(ADMIN, relay_id, enabled=False)
        return key

    monkeypatch.setattr(world.vpn_keys, "create_pending", create_then_switch_off)


@pytest.mark.parametrize("protocol", ["xray", "hysteria2"])
async def test_a_relay_switched_off_mid_issue_still_returns_the_live_key(
    world: _World, monkeypatch: pytest.MonkeyPatch, protocol: str
) -> None:
    """Switched off right after the row was written: the key is still a valid key
    of that relay — applied, activated and handed back to the caller — and the
    config text says why there is no link, instead of creation failing after the
    key went live (or leaving it PENDING_APPLY with no Xray client)."""
    relay = await world.add_relay()
    _switch_off_after_insert(world, monkeypatch, relay.id)
    if protocol == "xray":
        result = await world.xray.create_xray_key(ADMIN, _owner(), None, relay="ru1")
        assert len(world.adapter.clients) == 1
        assert "link" not in result.key.public_payload
    else:
        result = await world.hysteria.issue(ADMIN, _owner(), None, relay="ru1")
    assert result.key.status is VpnKeyStatus.ACTIVE and result.key.relay == "ru1"
    assert t("err_relay_unavailable", relay="ru1") in result.config_text
    assert [(status, name) for _, status, name in await _key_rows(world)] == [("active", "ru1")]


async def test_a_relay_switched_off_mid_bundle_rolls_the_whole_bundle_back(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The relay goes off after the bundle's first relay child went live: that
    child is handed back like the others, so when the next relay child is refused
    the rollback removes it too — no key, no Xray client, no bundle is left."""
    relay = await world.add_relay()
    _switch_off_after_insert(world, monkeypatch, relay.id)
    with pytest.raises(RelayUnavailable):
        await world.bundles.create_bundle(ADMIN, _owner(), None, kind=KeyBundleKind.BASIC)
    assert await _key_rows(world) == []
    assert sorted(world.adapter.removed) == sorted(world.adapter.clients)
    assert len(world.adapter.clients) == 2  # the direct and the relay VLESS child, both removed again
    rows = await world.db.conn.execute_fetchall("SELECT id FROM key_bundles")
    assert rows == []


# ── edits take effect at once, in both processes ──────────────────────────────


async def test_host_change_reaches_links_and_subscriptions_at_once(world: _World) -> None:
    estate = await _relay_estate(world)
    relay = await world.relay_repo.get_by_name("ru1")
    assert relay is not None
    store = ReadOnlyBundleStore(world.db.path)
    await store.connect()
    try:
        before = await store.load_active_bundle(estate["bundle"].bundle.token)
        assert before is not None
        assert any(RELAY_HOST in link for link in render_links(before, world.settings))

        result = await world.relays.update(ADMIN, relay.id, host=NEW_HOST)
        assert result.changed == ("host",)
        assert result.single_keys_to_reimport == 2
        assert result.suggest_source_ip is None  # a DNS name: nothing to suggest

        vless = await world.vpn_keys.get_by_id(estate["vless"].id)
        hy2 = await world.vpn_keys.get_by_id(estate["hy2"].id)
        assert vless is not None and hy2 is not None
        assert f"@{NEW_HOST}:443?" in world.xray.connection_link(vless)
        assert world.hysteria.connection_link(hy2).startswith(f"hysteria2://{hy2.payload['secret']}@{NEW_HOST}:443/")
        # The second process sees the change on its very next read — no restart.
        after = await store.load_active_bundle(estate["bundle"].bundle.token)
        assert after is not None
        links = render_links(after, world.settings)
        assert [link for link in links if NEW_HOST in link] and not [link for link in links if RELAY_HOST in link]
    finally:
        await store.close()


async def test_label_change_renames_relay_keys_at_once(world: _World) -> None:
    estate = await _relay_estate(world)
    relay = await world.relay_repo.get_by_name("ru1")
    assert relay is not None
    await world.relays.update(ADMIN, relay.id, label="spb")
    vless = await world.vpn_keys.get_by_id(estate["vless"].id)
    assert vless is not None
    assert _fragment(world.xray.connection_link(vless)) == f"{vless.email_label}_spb{FLAG}"
    names = [_fragment(link) for link in render_links(await world.view(estate["bundle"].bundle.id), world.settings)]
    # A basic bundle: the relay VLESS entry ends with the flag, the relay hy2 one with "(alt.)" after it.
    assert sum(name.endswith(f"_spb{FLAG}") for name in names) == 1
    assert sum(name.endswith(f"_spb{FLAG}(alt.)") for name in names) == 1


async def test_an_ipv4_host_outside_the_source_ips_is_suggested(world: _World) -> None:
    relay = await world.add_relay(host="203.0.113.5", source_ips="203.0.113.5")
    result = await world.relays.update(ADMIN, relay.id, host="198.51.100.20")
    assert result.suggest_source_ip == "198.51.100.20"
    added = await world.relays.add_source_ip(ADMIN, relay.id, "198.51.100.20")
    assert added.relay.source_ips == (
        ipaddress.IPv4Network("203.0.113.5/32"),
        ipaddress.IPv4Network("198.51.100.20/32"),
    )
    # Covered now: no suggestion on the next edit.
    covered = await world.relays.update(ADMIN, relay.id, host="203.0.113.5")
    assert covered.suggest_source_ip is None


# ── several relays ────────────────────────────────────────────────────────────


async def test_two_relays_subscription_is_grouped_in_relay_order(world: _World) -> None:
    """Direct members, then those of relay #1, then relay #2 — by relays.id, not by name."""
    await world.add_relay("zz-first", label="a", host="a.example.net", source_ips="198.51.100.7")
    await world.add_relay("aa-second", label="b", host="b.example.net", source_ips="198.51.100.8")
    result = await world.bundles.create_bundle(ADMIN, _owner(), None, kind=KeyBundleKind.EXTENDED)
    assert len(result.keys) == 15
    links = render_links(await world.view(result.bundle.id), world.settings)
    assert len(links) == 15
    assert all(DIRECT_HOST in link for link in links[:5])
    assert all("a.example.net" in link for link in links[5:10])
    assert all("b.example.net" in link for link in links[10:])
    names = [_fragment(link) for link in links]
    assert all(name[:-1].endswith("_a") for name in names[5:10])
    assert all(name[:-1].endswith("_b") for name in names[10:])
    # Each group carries the direct twins' circles in the same order.
    assert [n[-1] for n in names[5:10]] == [n[-1] for n in names[:5]]
    assert [n[-1] for n in names[10:]] == [n[-1] for n in names[:5]]
    # The bot's «Состав» preview sorts the same way.
    snapshot = world.catalog.snapshot
    ordered = sorted(result.keys, key=lambda key: subscription_sort_key(key, snapshot))
    assert [k.relay for k in ordered] == [None] * 5 + ["zz-first"] * 5 + ["aa-second"] * 5


async def test_a_relay_out_of_subscriptions_is_left_out_of_new_bundles(world: _World) -> None:
    await world.add_relay("ru1", host="a.example.net")
    second = await world.add_relay("ru2", label="b", host="b.example.net", source_ips="198.51.100.8")
    await world.relay_repo.set_policy(second.id, ServerPolicy(subs="off"))
    await world.relays.refresh_catalog()
    result = await world.bundles.create_bundle(ADMIN, _owner(), None, kind=KeyBundleKind.BASIC)
    assert sorted({k.relay or "" for k in result.keys}) == ["", "ru1"]
    assert len(result.keys) == 4
    # …while single keys can still be issued through it.
    key = (await world.xray.create_xray_key(ADMIN, _owner(), None, relay="ru2")).key
    assert "@b.example.net:443" in world.xray.connection_link(key)


async def test_an_existing_bundle_skips_a_relay_switched_off_later(world: _World) -> None:
    await world.add_relay("ru1", host="a.example.net")
    second = await world.add_relay("ru2", label="b", host="b.example.net", source_ips="198.51.100.8")
    result = await world.bundles.create_bundle(ADMIN, _owner(), None, kind=KeyBundleKind.BASIC)
    assert len(render_links(await world.view(result.bundle.id), world.settings)) == 6
    await world.relays.update(ADMIN, second.id, enabled=False)
    links = render_links(await world.view(result.bundle.id), world.settings)
    assert len(links) == 4 and not any("b.example.net" in link for link in links)


# ── anomaly detection reads the relays every cycle ────────────────────────────


async def test_anomaly_picks_up_source_ip_changes_on_the_next_cycle(world: _World) -> None:
    relay = await world.add_relay(source_ips="198.51.100.7")
    await world.add_relay("ru2", label="b", host="b.example.net", source_ips="198.51.100.9")
    svc = AnomalyDetectionService(
        vpn_keys=world.vpn_keys,
        awg=AsyncMock(),
        xray_service=AsyncMock(),
        awg_service=AsyncMock(),
        admin_ids=frozenset([ADMIN]),
        relays=world.relay_repo,
    )
    await svc.check_all()
    assert svc._is_relay_source("198.51.100.7") and svc._is_relay_source("198.51.100.9")
    # A switched-off relay keeps its addresses excluded.
    second = await world.relay_repo.get_by_name("ru2")
    assert second is not None
    await world.relays.update(ADMIN, second.id, enabled=False)
    await world.relays.update(ADMIN, relay.id, source_ips="203.0.113.0/28")
    assert svc._is_relay_source("198.51.100.7")  # not until the next cycle
    await svc.check_all()
    assert not svc._is_relay_source("198.51.100.7")
    assert svc._is_relay_source("203.0.113.4") and svc._is_relay_source("198.51.100.9")
    # A failed read keeps the previous set instead of counting relay IPs again.
    svc._relays = SimpleNamespace(list_all=AsyncMock(side_effect=RuntimeError("locked")))  # type: ignore[assignment]
    await svc.check_all()
    assert svc._is_relay_source("203.0.113.4")


# ── the health loop over every relay ──────────────────────────────────────────


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


async def test_health_latches_are_independent_and_survive_a_deletion() -> None:
    relays = [make_relay(1, "ru1", host="a.example.net"), make_relay(2, "ru2", label="b", host="b.example.net")]
    up = {"a.example.net": False, "b.example.net": True}
    probes: list[str] = []

    async def load() -> list[Any]:
        return list(relays)

    async def probe(host: str, port: int, sni: str) -> bool:
        probes.append(host)
        if host == "boom.example.net":
            raise RuntimeError("probe exploded")
        return up[host]

    sent: list[str] = []
    bot = SimpleNamespace(send_message=AsyncMock(side_effect=lambda chat_id, text, reply_markup=None: sent.append(text)))
    clock = _Clock()
    supervisor = RelayHealthSupervisor(
        load_relays=load, port=443, sni="example.com", admin_ids=frozenset({ADMIN}), window=300,
        probe=probe, clock=clock, wall_clock=lambda: "2026-11-03T10:00:00+00:00", bot=bot,  # type: ignore[arg-type]
    )
    for _ in range(3):
        await supervisor.check_once()
        clock.now += 300
    assert sent == [
        t("relay_alert_down", label="relay", name="ru1", host="a.example.net", port=443,
          reason=t("relay_reason_tcp_down", port=443))
    ]
    assert supervisor.healthy(1) is False and supervisor.healthy(2) is True
    last = supervisor.last_probe(2)
    assert last is not None and last.ok and last.checked_at == "2026-11-03T10:00:00+00:00"

    # ru1 is deleted mid-run: the loop carries on, its latch and last probe go.
    relays.pop(0)
    await supervisor.check_once()
    assert supervisor.healthy(1) is None and supervisor.last_probe(1) is None
    assert supervisor.healthy(2) is True
    # A new relay starts healthy; a probe that raises does not stop the others.
    relays.append(make_relay(3, "ru3", label="c", host="boom.example.net"))
    probes.clear()
    await supervisor.check_once()
    assert probes == ["b.example.net", "boom.example.net"]
    assert supervisor.healthy(3) is True
    # Switched off: no longer probed, latch dropped, last probe kept for its card.
    relays[0] = make_relay(2, "ru2", label="b", host="b.example.net", enabled=False)
    probes.clear()
    await supervisor.check_once()
    assert "b.example.net" not in probes and supervisor.healthy(2) is None
    assert supervisor.last_probe(2) is not None


async def test_probe_now_records_the_result_for_the_card() -> None:
    async def probe(host: str, port: int, sni: str) -> bool:
        return host == "ok.example.net"

    supervisor = RelayHealthSupervisor(
        load_relays=AsyncMock(return_value=[]), port=443, sni="example.com", admin_ids=frozenset(), window=300,
        probe=probe, wall_clock=lambda: "2026-11-03T11:00:00+00:00",
    )
    result = await supervisor.probe_now(make_relay(7, "ru7", host="ok.example.net"))
    assert result.ok and result.host == "ok.example.net"
    assert supervisor.last_probe(7) == result
    # It never feeds the latch (alerts must not depend on a button).
    assert supervisor.healthy(7) is None


# ── the panel's handlers ──────────────────────────────────────────────────────


class _Message:
    def __init__(self, text: str | None = None, user_id: int = ADMIN) -> None:
        self.message_id = 1
        self.text = text
        self.from_user = SimpleNamespace(id=user_id, username="admin", first_name="Admin")
        self.chat = SimpleNamespace(id=user_id)
        self.sent: list[tuple[str, Any]] = []

    async def edit_text(self, text: str, reply_markup: Any = None, **kwargs: object) -> None:
        self.sent.append((text, reply_markup))

    async def answer(self, text: str, reply_markup: Any = None, **kwargs: object) -> None:
        self.sent.append((text, reply_markup))

    @property
    def last_text(self) -> str:
        return self.sent[-1][0]

    @property
    def last_markup(self) -> Any:
        return self.sent[-1][1]


class _Callback:
    def __init__(self, data: str, user_id: int = ADMIN, message: _Message | None = None) -> None:
        self.from_user = SimpleNamespace(id=user_id, username="admin", first_name="Admin")
        self.message = message or _Message(user_id=user_id)
        self.data = data
        self.answers: list[tuple[str, bool | None]] = []

    async def answer(self, text: str | None = None, show_alert: bool | None = None, **kwargs: object) -> None:
        self.answers.append((text or "", show_alert))

    @property
    def alerts(self) -> list[str]:
        return [text for text, show_alert in self.answers if show_alert]


class _State:
    def __init__(self) -> None:
        self.data: dict[str, Any] = {}
        self.state: Any = None

    async def get_state(self) -> str | None:
        return None if self.state is None else str(self.state.state)

    async def get_data(self) -> dict[str, Any]:
        return dict(self.data)

    async def set_state(self, state: Any) -> None:
        self.state = state

    async def update_data(self, data: dict[str, Any] | None = None, **kwargs: Any) -> None:
        self.data.update(data or {})
        self.data.update(kwargs)

    async def clear(self) -> None:
        self.data.clear()
        self.state = None


def _callbacks(markup: Any) -> list[str]:
    return [button.callback_data for row in markup.inline_keyboard for button in row]


@pytest.fixture
def panel_services(world: _World, monkeypatch: pytest.MonkeyPatch) -> Any:
    async def allow(*args: object, **kwargs: object) -> bool:
        return True

    monkeypatch.setattr(panel, "ensure_private_callback", allow)
    monkeypatch.setattr(panel, "ensure_private_message", allow)
    health = RelayHealthSupervisor(
        load_relays=world.relay_repo.list_all, port=443, sni="example.com", admin_ids=frozenset(), window=300,
        probe=AsyncMock(return_value=True), wall_clock=lambda: "2026-11-03T12:00:00+00:00",
    )
    return SimpleNamespace(users=_Users(), relays=world.relays, relay_health=health)


async def test_panel_is_superadmin_only(panel_services: Any) -> None:
    callback = _Callback("admin:relays", user_id=MODERATOR)
    await panel.relays_panel(callback, _State(), panel_services)  # type: ignore[arg-type]
    assert callback.alerts == [t("err_insufficient_rights")]
    assert callback.message.sent == []


async def test_list_and_card(world: _World, panel_services: Any) -> None:
    """A relay set up by hand is listed with «⚠️ без агента»; its page offers to
    connect one; «Проверить сейчас» shows the one verdict."""
    relay = await world.add_relay(note="spb")
    callback = _Callback("admin:relays")
    await panel.relays_panel(callback, _State(), panel_services)  # type: ignore[arg-type]
    text = callback.message.last_text
    assert "ru1" in text and RELAY_HOST in text and t("relay_managed_none") in text
    # «Назад» returns to the «Протоколы и маршрутизация» section of the panel.
    assert _callbacks(callback.message.last_markup) == [f"admin:relay:{relay.id}", "admin:relay:add", "admin:grp:infra"]
    assert callback.message.last_markup.inline_keyboard[0][0].text.endswith("⚠️")

    card = _Callback(f"admin:relay:{relay.id}")
    await panel.relay_card(card, _State(), panel_services)  # type: ignore[arg-type]
    assert "198.51.100.7" in card.message.last_text and "spb" in card.message.last_text
    assert t("relay_no_agent_hint") in card.message.last_text
    buttons = _callbacks(card.message.last_markup)
    assert f"admin:relay:{relay.id}:check" in buttons and f"admin:relay:{relay.id}:ag:attach" in buttons
    assert not any(":ag:up" in b or ":ag:fw" in b or ":ag:detach" in b for b in buttons)

    check = _Callback(f"admin:relay:{relay.id}:check")
    await panel.relay_check_now(check, panel_services)  # type: ignore[arg-type]
    assert check.message.last_text.startswith(
        t("relay_check_result", icon="🟢", host=f"<code>{RELAY_HOST}</code>", reason=t("relay_reason_ok", udp="—"))
    )
    assert panel_services.relay_health.last_probe(relay.id) is not None


async def test_stale_callbacks_get_a_short_answer_and_the_list(world: _World, panel_services: Any) -> None:
    relay = await world.add_relay()
    await world.relays.delete(ADMIN, relay.id, with_keys=False)
    for handler, data in (
        (panel.relay_card, f"admin:relay:{relay.id}"),
        (panel.relay_edit_start, f"admin:relay:{relay.id}:edit:host"),
        (panel.relay_toggle, f"admin:relay:{relay.id}:toggle:enabled"),
        (panel.relay_delete_execute, f"admin:relay:{relay.id}:del:keys"),
        (panel.relay_attach, f"admin:relay:{relay.id}:ag:attach"),
    ):
        callback = _Callback(data)
        await handler(callback, _State(), panel_services)  # type: ignore[operator]
        assert callback.alerts == [t("err_relay_not_found")], data
        assert t("relays_empty") in callback.message.last_text
    for handler, data in (
        (panel.relay_check_now, f"admin:relay:{relay.id}:check"),
        (panel.relay_delete_prompt, f"admin:relay:{relay.id}:del"),
        (panel.relay_detach_prompt, f"admin:relay:{relay.id}:ag:detach"),
    ):
        callback = _Callback(data)
        await handler(callback, panel_services)  # type: ignore[operator]
        assert callback.alerts == [t("err_relay_not_found")], data


async def test_no_manual_relay_creation_in_the_panel(world: _World, panel_services: Any) -> None:
    """«Добавить relay» is the pairing code; without the agent machinery wired it
    says so — it never falls back to a form that writes a relay without an agent."""
    state = _State()
    start = _Callback("admin:relay:add")
    await panel.relay_add_start(start, state, panel_services)  # type: ignore[arg-type]
    assert start.alerts == [t("relay_agent_unavailable")]
    assert state.state is None
    assert await world.relay_repo.count() == 0


@pytest.mark.parametrize("data", ["admin:relay:add:srcashost", "admin:relay:add:labeldefault", "admin:relay:add:confirm"])
async def test_old_manual_add_buttons_lead_to_the_list(world: _World, panel_services: Any, data: str) -> None:
    """Buttons of the removed manual «Добавить relay» still in the chat: the list, not an error."""
    callback = _Callback(data)
    await panel.stale_relay_callback(callback, _State(), panel_services)  # type: ignore[arg-type]
    assert callback.alerts == [t("action_stale")]
    assert t("relays_title") in callback.message.last_text
    assert await world.relay_repo.count() == 0


async def test_a_rejected_label_is_echoed_html_escaped(world: _World, panel_services: Any) -> None:
    """The reply is HTML: a label holding < or & must not break it."""
    relay = await world.add_relay(label="<ru>&")
    second = await world.add_relay("ru2", label="b", host="b.example.net", source_ips="198.51.100.8")
    state = _State()
    start = _Callback(f"admin:relay:{second.id}:edit:label")
    await panel.relay_edit_start(start, state, panel_services)  # type: ignore[arg-type]
    taken = _Message("<ru>&")
    await panel.relay_edit_label(taken, state, panel_services)  # type: ignore[arg-type]
    assert state.state == AdminRelayStates.edit_label
    assert t("err_relay_label_taken", value="&lt;ru&gt;&amp;") in taken.last_text
    assert "<ru>" not in taken.last_text
    bad = _Message("<b>" + "x" * 20)
    await panel.relay_edit_label(bad, state, panel_services)  # type: ignore[arg-type]
    assert t("err_relay_label_invalid", value="&lt;b&gt;" + "x" * 20) in bad.last_text
    # A valid one goes through and the card shows it escaped.
    ok = _Message("🇷🇺➜<")
    await panel.relay_edit_label(ok, state, panel_services)  # type: ignore[arg-type]
    assert state.state is None
    assert "<code>🇷🇺➜&lt;</code>" in ok.last_text
    stored = await world.relay_repo.get_by_id(second.id)
    assert stored is not None and stored.label == "🇷🇺➜<"
    assert (await world.relay_repo.get_by_id(relay.id)) == relay


async def test_edit_host_shows_the_reimport_notice_and_the_source_ip_offer(
    world: _World, panel_services: Any
) -> None:
    relay = await world.add_relay(host="203.0.113.5", source_ips="203.0.113.5")
    await world.xray.create_xray_key(ADMIN, _owner(), None, relay="ru1")
    state = _State()
    start = _Callback(f"admin:relay:{relay.id}:edit:host")
    await panel.relay_edit_start(start, state, panel_services)  # type: ignore[arg-type]
    assert state.state == AdminRelayStates.edit_host
    message = _Message("198.51.100.20")
    await panel.relay_edit_host(message, state, panel_services)  # type: ignore[arg-type]
    assert state.state is None
    assert t("relay_host_changed", host="<code>198.51.100.20</code>", count=1) in message.last_text
    # An IPv4 host for links is allowed, with the warning.
    assert t("relay_host_ipv4_warning") in message.last_text
    assert f"admin:relay:{relay.id}:addsrc" in _callbacks(message.last_markup)

    add = _Callback(f"admin:relay:{relay.id}:addsrc")
    await panel.relay_add_host_to_sources(add, _State(), panel_services)  # type: ignore[arg-type]
    stored = await world.relay_repo.get_by_id(relay.id)
    assert stored is not None and ipaddress.IPv4Network("198.51.100.20/32") in stored.source_ips


async def test_edit_with_a_bad_value_asks_again(world: _World, panel_services: Any) -> None:
    relay = await world.add_relay()
    state = _State()
    await panel.relay_edit_start(_Callback(f"admin:relay:{relay.id}:edit:src"), state, panel_services)  # type: ignore[arg-type]
    message = _Message("not-an-ip")
    await panel.relay_edit_source_ips(message, state, panel_services)  # type: ignore[arg-type]
    assert state.state == AdminRelayStates.edit_source_ips
    assert t("err_relay_source_ips_invalid", value="not-an-ip") in message.last_text
    assert await world.relay_repo.get_by_id(relay.id) == relay


async def test_delete_flow_from_the_panel(world: _World, panel_services: Any) -> None:
    await _relay_estate(world)
    relay = await world.relay_repo.get_by_name("ru1")
    assert relay is not None
    prompt = _Callback(f"admin:relay:{relay.id}:del")
    await panel.relay_delete_prompt(prompt, panel_services)  # type: ignore[arg-type]
    assert _callbacks(prompt.message.last_markup) == [
        f"admin:relay:{relay.id}:del:keys",
        f"admin:relay:{relay.id}:del:disable",
        f"admin:relay:{relay.id}",
    ]
    assert "4" in prompt.message.last_text
    assert t("relay_delete_no_agent_note") in prompt.message.last_text

    disable = _Callback(f"admin:relay:{relay.id}:del:disable")
    await panel.relay_delete_execute(disable, _State(), panel_services)  # type: ignore[arg-type]
    stored = await world.relay_repo.get_by_id(relay.id)
    assert stored is not None and not stored.enabled
    assert t("relay_disabled_instead", label="relay") in disable.message.last_text

    delete = _Callback(f"admin:relay:{relay.id}:del:keys")
    await panel.relay_delete_execute(delete, _State(), panel_services)  # type: ignore[arg-type]
    assert await world.relay_repo.count() == 0
    assert t("relay_deleted", label="relay", count=4) in delete.message.last_text


async def test_delete_a_relay_without_keys_from_the_panel(world: _World, panel_services: Any) -> None:
    relay = await world.add_relay()
    prompt = _Callback(f"admin:relay:{relay.id}:del")
    await panel.relay_delete_prompt(prompt, panel_services)  # type: ignore[arg-type]
    assert _callbacks(prompt.message.last_markup) == [f"admin:relay:{relay.id}:del:yes", f"admin:relay:{relay.id}"]
    yes = _Callback(f"admin:relay:{relay.id}:del:yes")
    await panel.relay_delete_execute(yes, _State(), panel_services)  # type: ignore[arg-type]
    assert await world.relay_repo.count() == 0


async def test_the_toggle_of_the_card(world: _World, panel_services: Any) -> None:
    relay = await world.add_relay()
    await panel.relay_toggle(_Callback(f"admin:relay:{relay.id}:toggle:enabled"), _State(), panel_services)  # type: ignore[arg-type]
    stored = await world.relay_repo.get_by_id(relay.id)
    assert stored is not None and stored.in_subscriptions and not stored.enabled
    assert world.catalog.snapshot.enabled == ()


async def test_leaving_to_the_list_abandons_a_relay_step(world: _World, panel_services: Any) -> None:
    relay = await world.add_relay()
    state = _State()
    await panel.relay_edit_start(_Callback(f"admin:relay:{relay.id}:edit:note"), state, panel_services)  # type: ignore[arg-type]
    assert state.state == AdminRelayStates.edit_note
    await panel.relays_panel(_Callback("admin:relays"), state, panel_services)  # type: ignore[arg-type]
    assert state.state is None


# ── bot startup ───────────────────────────────────────────────────────────────


async def test_bot_startup_creates_nothing_from_env_and_warns_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """create_app with the obsolete RELAY_* still in .env: the bot starts, the table
    stays as it is (nothing is seeded) and ONE warning says to delete them."""
    import bot.app as app_module

    _minimal_env(monkeypatch, tmp_path)
    for name, value in {
        "BOT_TOKEN": "123456:test-token",
        "LOG_DIR": str(tmp_path / "logs"),
        "XRAY_CONFIG_PATH": str(tmp_path / "xray.json"),
        "XRAY_APPLY_MODE": "reload",
        "AWG_CONFIG_PATH": str(tmp_path / "awg.conf"),
        "RELAY_ENABLED": "true",
        "RELAY_HOST": RELAY_HOST,
        "RELAY_SOURCE_IPS": "198.51.100.7",
    }.items():
        monkeypatch.setenv(name, value)
    settings = load_settings()
    # The routers are module-level and attach to one Dispatcher per process; this
    # test is about startup state, not routing, so it does not attach them.
    monkeypatch.setattr(app_module.Dispatcher, "include_router", lambda self, router: router)
    # deploy.sh Phase 1 runs this suite ON the production host: startup
    # reconciliation (which talks to the live Xray/AWG/Dante) is not this test's
    # business, and nothing else in create_app may shell out either — a stray
    # command would fail the test here instead of touching the host.
    from adapters.shell_runner import ShellRunner

    async def no_reconcile(_services: object) -> None:
        return None

    async def no_shell(self: object, *args: object, **kwargs: object) -> object:
        raise AssertionError(f"create_app ran a host command in a test: {args!r}")

    monkeypatch.setattr(app_module, "_startup_reconcile_keys", no_reconcile)
    monkeypatch.setattr(ShellRunner, "run", no_shell)

    with caplog.at_level(logging.INFO, logger="services.relays"):
        bot, dp, db, _health, services = await app_module.create_app(settings)
        try:
            assert services.relays.snapshot.relays == ()
            assert services.xray.relays is services.hysteria.relays is services.key_bundles.relays
            assert services.relays.agents_available
            assert services.relay_health.agent_probe == services.relays.poll_agent
            assert not hasattr(services, "relay_agents")
            # The prompts of the typed steps are cleaned up in one place (tests/test_input_prompt.py).
            for observer in (dp.message, dp.callback_query):
                assert any(isinstance(m, InputPromptMiddleware) for m in observer.middleware)
            assert any(isinstance(m, ShownMessagesMiddleware) for m in bot.session.middleware)
            # Another superadmin reaches the rescue bot and the relays that watch this server.
            told: list[str] = []
            monkeypatch.setattr(services.rescue, "poke", lambda: told.append("rescue"))
            monkeypatch.setattr(services.main_watch, "poke", lambda: told.append("watch"))
            services.settings.admin_ids.changed()
            assert told == ["rescue", "watch"]
        finally:
            await bot.session.close()
            await db.close()
    warnings = [r for r in caplog.records if r.name == "services.relays" and r.levelno == logging.WARNING]
    assert len(warnings) == 1 and "RELAY_ENABLED" in warnings[0].getMessage()
