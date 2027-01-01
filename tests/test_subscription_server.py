"""Endpoint tests for the standalone all-in-one subscription server.

These drive the REAL ``KeyBundleService`` (which drives the real
``XrayService``/``HysteriaService``) against a real SQLite database, then point
the read-only endpoint at that same file — so every assertion covers the actual
path a client takes: bundle rows written by the bot, read live by a separate
read-only process, rendered by the same link builders the single-key view uses.
"""

import asyncio
import base64
import html
import json
import logging
import re
import socket
import ssl
import subprocess
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote, unquote

import pytest
from aiohttp import ClientResponse, web
from aiohttp.test_utils import TestClient, TestServer
from aiohttp.typedefs import Handler
from conftest import wait_for_sqlite_workers

from adapters.clock import ClockProvider
from bot import rate_limit as rate_limit_module
from bot.handlers.common import config_delivery
from bot.rate_limit import RateLimitExceeded, RateLimiter
from config.settings import Settings, SettingsError, load_settings
from db.database import Database
from models.dto import RelayAgent, TelegramUserProfile, User, VpnKey
from models.enums import KeyBundleStatus, UserRole, VpnKeyStatus, VpnKeyType
from repositories.key_bundles import KeyBundleRepository
from repositories.key_types import KeyTypeRepository
from repositories.traffic_stats import TrafficStatsRepository
from repositories.users import UserRepository
from repositories.vpn_keys import VpnKeyRepository
from services.hysteria import HysteriaService
from services.key_bundles import KeyBundleService
from services.key_types import KeyTypeCatalog, OwnType
from services.xray import XrayService
from subscription_server import render as render_module
from subscription_server.config import SubscriptionConfig, SubscriptionConfigError, build_ssl_context, load_config
from subscription_server.render import SubscriptionRenderError, render_links, render_subscription
from subscription_server.server import build_app, token_fingerprint
from subscription_server.store import BundleStoreUnavailable, ReadOnlyBundleStore
from utils.spider_x import rotating_spider_x

ROOT = Path(__file__).resolve().parents[1]
UNIT_PATH = ROOT / "deploy" / "vpn-bot-subscription.service"

OWNER = 100
ADMIN = 1
EXPIRES_AT = "2030-01-01T00:00:00+00:00"
EXPIRES_AT_UNIX = 1893456000


# ── harness ───────────────────────────────────────────────────────────────────


def _settings(tmp_path: Path, **overrides: object) -> Settings:
    values: dict[str, object] = dict(
        bot_token="token",
        admin_ids=frozenset({ADMIN}),
        db_path=tmp_path / "vpn.db",
        log_dir=tmp_path / "logs",
        bot_lock_path=tmp_path / "vpn.lock",
        bot_drop_pending_updates=False,
        xray_config_path=tmp_path / "xray.json",
        xray_service_name="xray",
        xray_apply_mode="reload",
        xray_inbound_tag="vless-in",
        xray_public_host="vpn.example.com",
        xray_public_port=443,
        xray_reality_public_key="public",
        xray_sni="example.com",
        xray_flow="xtls-rprx-vision",
        xray_fingerprint="chrome",
        xray_network_type="tcp",
        xray_short_id="abcd",
        xray_manage_short_ids=False,
        xray_allow_restart_on_rollback=False,
        xray_stats_server="",
        awg_config_path=tmp_path / "awg.conf",
        awg_interface="awg0",
        awg_network="10.0.0.0/24",
        awg_server_address="10.0.0.1",
        awg_endpoint_host="vpn.example.com",
        awg_endpoint_port=443,
        awg_server_public_key="server-public",
        awg_client_dns="1.1.1.1",
        awg_mtu=None,
        awg_allowed_ips="0.0.0.0/0, ::/0",
        awg_persistent_keepalive=25,
        awg_use_preshared_key=True,
        default_proxy_type="",
        default_proxy_host="",
        default_proxy_port=None,
        default_proxy_login="",
        default_proxy_password="",
        default_proxy_note="",
        audit_retention_days=180,
        config_backup_keep_last=20,
        xray_xhttp_enabled=True,
        xray_xhttp_inbound_tag="vless-xhttp-reality",
        xray_xhttp_port=8443,
        xray_xhttp_path="/v1/messages/stream",
        xray_xhttp_mode="stream-one",
        hysteria2_enabled=True,
        hysteria2_host="vpn.example.com",
        hysteria2_port=443,
        hysteria2_sni="hy2.example.net",
        hysteria2_insecure=False,
        subscription_enabled=True,
        # Off by default in the harness: the limiter is keyed by client address
        # and every test client is 127.0.0.1, so a shared cooldown would throttle
        # unrelated assertions. The limiter has its own test below.
        subscription_rate_limit_seconds=0,
    )
    values.update(overrides)
    return Settings(**values)


class _Users:
    async def require_approved_or_admin(self, user_id: int) -> User:
        role = UserRole.SUPERADMIN if user_id == ADMIN else UserRole.APPROVED_USER
        return User(user_id, f"user{user_id}", "User", role, "now", "now", None)

    async def get_user(self, user_id: int) -> User:
        return await self.require_approved_or_admin(user_id)


class _Audit:
    async def write_best_effort(self, **kwargs: object) -> None:
        return None

    async def write(self, **kwargs: object) -> None:
        return None


class _Modules:
    async def is_enabled(self, name: str) -> bool:
        return True


class _Ids:
    def __init__(self) -> None:
        self._n = 0

    def _next(self) -> int:
        self._n += 1
        return self._n

    def uuid4(self) -> str:
        return f"00000000-0000-4000-8000-{self._next():012d}"

    def generated_key_name(self, prefix: str) -> str:
        return f"{prefix}_{self._next():05d}"

    def xray_short_id(self) -> str:
        return "ff69b6f523de0d17"

    def hysteria2_label(self) -> str:
        return f"hy2_{self._next():016x}"


class _RecordingAdapter:
    """Stand-in for one Xray inbound (the bundle create path applies to it)."""

    def __init__(self) -> None:
        self.clients: list[dict[str, str]] = []

    async def add_client(self, **kwargs: object) -> object:
        self.clients.append({"id": str(kwargs["uuid_value"]), "email": str(kwargs["email_label"])})
        return SimpleNamespace(short_id_inserted=False)

    async def remove_client(self, **kwargs: object) -> None:
        return None

    def find_client(self, *, uuid_value: str | None = None, email_label: str | None = None) -> dict[str, str] | None:
        return None

    def list_clients(self) -> list[dict[str, str]]:
        return [dict(client) for client in self.clients]

    def list_short_ids(self) -> set[str]:
        return set()


class _Harness:
    def __init__(self, db: Database, settings: Settings, token: str, bundle_id: int) -> None:
        self.db = db
        self.settings = settings
        self.token = token
        self.bundle_id = bundle_id
        self.bundles = KeyBundleRepository(db)
        self.vpn_keys = VpnKeyRepository(db)
        self.traffic = TrafficStatsRepository(db)


async def _seed(tmp_path: Path, **settings_overrides: object) -> _Harness:
    """Create a real all-in-one bundle (VLESS TCP + 3 XHTTP profiles + hy2)."""
    settings = _settings(tmp_path, **settings_overrides)
    db = Database(tmp_path / "vpn.db")
    await db.connect()
    await db.bootstrap()
    users_repo = UserRepository(db)
    for uid in (ADMIN, OWNER):
        await users_repo.upsert_profile(
            TelegramUserProfile(uid, f"user{uid}", "User"), UserRole.APPROVED_USER, "now"
        )
    vpn_keys = VpnKeyRepository(db)
    clock = ClockProvider()
    ids = _Ids()
    audit = _Audit()
    xray = XrayService(
        vpn_keys=vpn_keys,
        users=_Users(),  # type: ignore[arg-type]
        adapter=_RecordingAdapter(),  # type: ignore[arg-type]
        settings=settings,
        clock=clock,
        ids=ids,  # type: ignore[arg-type]
        audit=audit,  # type: ignore[arg-type]
        xhttp_adapter=_RecordingAdapter(),  # type: ignore[arg-type]
    )
    hysteria = HysteriaService(
        vpn_keys=vpn_keys,
        users=_Users(),  # type: ignore[arg-type]
        settings=settings,
        clock=clock,
        ids=ids,  # type: ignore[arg-type]
        audit=audit,  # type: ignore[arg-type]
        modules=_Modules(),  # type: ignore[arg-type]
    )
    service = KeyBundleService(
        bundles=KeyBundleRepository(db),
        users=_Users(),  # type: ignore[arg-type]
        xray=xray,
        hysteria=hysteria,
        modules=_Modules(),  # type: ignore[arg-type]
        settings=_settings(tmp_path, subscription_enabled=True),
        clock=clock,
        ids=ids,  # type: ignore[arg-type]
        audit=audit,  # type: ignore[arg-type]
    )
    result = await service.create_bundle(
        ADMIN, TelegramUserProfile(OWNER, f"user{OWNER}", "User"), None, expires_at=EXPIRES_AT
    )
    return _Harness(db, settings, result.bundle.token, result.bundle.id)


async def _client(harness: _Harness) -> tuple[TestClient, ReadOnlyBundleStore]:
    store = ReadOnlyBundleStore(harness.db.path)
    await store.connect()
    config = load_config(harness.settings)
    client = TestClient(TestServer(build_app(store, config)))
    await client.start_server()
    return client, store


def _decode(body: str) -> list[str]:
    return base64.b64decode(body.encode("ascii")).decode("utf-8").splitlines()


# ── the happy path ────────────────────────────────────────────────────────────


async def test_active_token_serves_exactly_the_bundle_children(tmp_path: Path) -> None:
    """200 + valid base64 carrying one link per child of bundle_composition():
    VLESS TCP, the three XHTTP profiles and Hysteria2 — and nothing else."""
    harness = await _seed(tmp_path)
    client, store = await _client(harness)
    try:
        resp = await client.get(f"/sub/{harness.token}")
        assert resp.status == 200
        body = await resp.text()
        links = _decode(body)

        assert len(links) == 5
        assert sum(1 for link in links if link.startswith("vless://")) == 4
        assert sum(1 for link in links if link.startswith("hysteria2://")) == 1
        # One VLESS TCP plus one link per XHTTP profile, identified by the
        # email label the create path assigned (labels ride the #fragment).
        assert sum(1 for link in links if "%23xray_tcp_" in link or "#xray_tcp_" in link) == 1
        for profile in ("base", "multi", "antisib"):
            assert sum(1 for link in links if f"xray_http_{profile}_" in link) == 1, profile
        # Nothing that cannot ride a v2ray subscription.
        for forbidden in ("awg", "wireguard", "socks", "mtproto", "PrivateKey"):
            assert forbidden not in body.lower() and forbidden.lower() not in "\n".join(links).lower()
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def test_body_is_standard_base64_of_newline_joined_links(tmp_path: Path) -> None:
    """The body must be plain standard-alphabet base64 (what every client decodes),
    not raw links and not a JSON envelope."""
    harness = await _seed(tmp_path)
    client, store = await _client(harness)
    try:
        resp = await client.get(f"/sub/{harness.token}")
        body = await resp.text()
        assert re.fullmatch(r"[A-Za-z0-9+/]+={0,2}", body), "body must be standard base64"
        assert base64.b64encode(base64.b64decode(body)).decode() == body
        assert "vless://" not in body  # never the plaintext links on the wire
        assert resp.headers["Content-Type"].startswith("text/plain")
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def _give_own_types(harness: _Harness) -> KeyTypeCatalog:
    """The VLESS children become keys of the admin's own types (docs/key-types.md), one with every setting."""
    repo = KeyTypeRepository(harness.db)
    settings: dict[str, dict[str, str | int | bool]] = {
        "xray_tcp": {"fingerprint": "safari", "spiderX": "/own path"}, "xray_http_base": {
            "mode": "packet-up", "xPaddingBytes": "200-300", "noGRPCHeader": True, "scMaxEachPostBytes": 500_000, "xmux.maxConnections": 2},
        "xray_http_multi": {}, "xray_http_antisib": {"fingerprint": "firefox"}}
    for number, (base, values) in enumerate(settings.items()):
        await repo.create(OwnType(f"own-{number}", f"Тип {number}", base, values), now="now", actor=ADMIN)
        await harness.db.conn.execute("UPDATE vpn_keys SET own_type = ? WHERE email_label GLOB ?", (f"own-{number}", f"{base}_*"))
    await harness.db.commit()
    return KeyTypeCatalog(await repo.snapshot())


@pytest.mark.parametrize("own", [False, True], ids=["factory", "own_types"])
async def test_subscription_links_match_the_single_key_view(tmp_path: Path, own: bool) -> None:
    """Drift guard: every connection parameter the endpoint renders must be
    byte-identical to the per-key config view. A subscription link that differs by
    one REALITY/xhttp parameter is a key that works from the bot's message and
    fails from the sub-URL.

    The one deliberate difference is the ``#fragment``: inside an extended
    subscription each entry's display name carries its preference mark, while a key
    shown on its own carries the server flag instead. Pinned below rather than
    waived, so the marks cannot quietly spread into the per-key link (or the flag
    into the extended subscription), nor vanish from where they belong.
    """
    harness = await _seed(tmp_path)
    types = await _give_own_types(harness) if own else KeyTypeCatalog()
    client, store = await _client(harness)
    try:
        resp = await client.get(f"/sub/{harness.token}")
        links = _decode(await resp.text())
        assert sum("fp=safari" in link or "fp=firefox" in link or "noGRPCHeader" in link for link in links) == (3 if own else 0)
        by_prefix = {link.split("#")[0]: link.split("#", 1)[1] for link in links}

        reference = XrayService(
            vpn_keys=harness.vpn_keys,
            users=_Users(),  # type: ignore[arg-type]
            adapter=_RecordingAdapter(),  # type: ignore[arg-type]
            settings=harness.settings,
            clock=ClockProvider(),
            ids=_Ids(),  # type: ignore[arg-type]
            audit=_Audit(),  # type: ignore[arg-type]
            xhttp_adapter=_RecordingAdapter(),  # type: ignore[arg-type]
            types=types,
        )
        marks = {"xray_tcp": "🟢", "xray_http_base": "🟡", "xray_http_multi": "🟠", "xray_http_antisib": "🔴"}
        for key in await harness.bundles.list_keys_of_bundle(harness.bundle_id):
            if key.key_type is not VpnKeyType.XRAY:
                continue
            # _format_config wraps the link in an HTML-escaped <code>…</code> for
            # Telegram; unwrap and unescape it to compare the link itself.
            rendered = reference._format_config(key)
            expected = html.unescape(rendered.split("<code>")[1].split("</code>")[0])
            expected_prefix, expected_fragment = expected.split("#", 1)
            assert expected_prefix in by_prefix, f"key {key.id}: endpoint link differs from the single-key view"
            label = key.email_label or ""
            member = label.rsplit("_", 1)[0]
            assert by_prefix[expected_prefix] == quote(f"{label}_{marks[member]}")
            # …and the per-key view carries the flag, never a circle.
            assert expected_fragment == quote(f"{label}_{harness.settings.server_flag_emoji}")
            assert not any(quote(mark) in expected for mark in marks.values())
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def test_links_are_served_in_the_composition_order(tmp_path: Path) -> None:
    """The order IS the recommendation: best-connection members first, so a client
    that imports the set and works down the list tries them from fastest to
    slowest. Pinned end to end, because the endpoint reads its children ``ORDER BY
    id`` and has to re-sort them itself."""
    harness = await _seed(tmp_path)
    client, store = await _client(harness)
    try:
        links = _decode(await (await client.get(f"/sub/{harness.token}")).text())

        def member(link: str) -> str:
            if link.startswith("hysteria2://"):
                return "hysteria2"
            name = link.split("#", 1)[1]
            return name.rsplit("_", 2)[0] if "xray_http" in name else "xray_tcp"

        assert [member(link) for link in links] == [
            "xray_tcp",
            "hysteria2",
            "xray_http_base",
            "xray_http_multi",
            "xray_http_antisib",
        ]
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def test_every_entry_is_named_with_its_preference_mark(tmp_path: Path) -> None:
    """Each entry's display name ends in ``_<colour>``, ranking the average speed
    and latency the member gives. The mark rides the ``#fragment`` only — the label
    the backends match on (Xray's email, the hy2 auth id) must stay untouched, or
    stats and reconciliation would stop recognising the key."""
    harness = await _seed(tmp_path)
    client, store = await _client(harness)
    try:
        links = _decode(await (await client.get(f"/sub/{harness.token}")).text())
        names = [link.split("#", 1)[1] for link in links]

        assert [name.rsplit("_", 1)[1] for name in names] == [
            quote("🟢"), quote("🟢"), quote("🟡"), quote("🟠"), quote("🔴"),
        ]
        # The stored labels themselves carry no mark.
        for key in await harness.bundles.list_keys_of_bundle(harness.bundle_id):
            assert (key.email_label or "").isascii()
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


# ── the single negative answer ────────────────────────────────────────────────


async def test_unknown_token_is_404(tmp_path: Path) -> None:
    harness = await _seed(tmp_path)
    client, store = await _client(harness)
    try:
        resp = await client.get("/sub/" + "z" * 43)
        assert resp.status == 404
        assert await resp.text() == ""
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


@pytest.mark.parametrize(
    "status", [KeyBundleStatus.REVOKED, KeyBundleStatus.PENDING_REVOKE, KeyBundleStatus.DELETE_FAILED]
)
async def test_non_active_bundle_is_indistinguishable_from_unknown(
    tmp_path: Path, status: KeyBundleStatus
) -> None:
    """A revoked/deleted bundle must answer EXACTLY like a token that never
    existed — same status, same (empty) body, same headers — so the endpoint
    cannot be used to confirm that a token exists."""
    harness = await _seed(tmp_path)
    client, store = await _client(harness)
    try:
        unknown = await client.get("/sub/" + "z" * 43)
        unknown_headers = {k: v for k, v in unknown.headers.items() if k.lower() != "date"}
        unknown_body = await unknown.text()

        await harness.bundles.set_status(harness.bundle_id, status, "now")
        resp = await client.get(f"/sub/{harness.token}")

        assert resp.status == unknown.status == 404
        assert await resp.text() == unknown_body == ""
        assert {k: v for k, v in resp.headers.items() if k.lower() != "date"} == unknown_headers
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def test_deleted_bundle_row_is_404(tmp_path: Path) -> None:
    """A hard-deleted bundle (row gone) is the same 404, with no server error."""
    harness = await _seed(tmp_path)
    client, store = await _client(harness)
    try:
        for key in await harness.bundles.list_keys_of_bundle(harness.bundle_id):
            await harness.vpn_keys.clear_bundle_id(key.id, "now") if hasattr(
                harness.vpn_keys, "clear_bundle_id"
            ) else await harness.db.conn.execute(
                "UPDATE vpn_keys SET bundle_id = NULL WHERE id = ?", (key.id,)
            )
        await harness.db.commit()
        await harness.bundles.delete(harness.bundle_id)

        resp = await client.get(f"/sub/{harness.token}")
        assert resp.status == 404
        assert await resp.text() == ""
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def test_revoked_children_leave_nothing_to_serve(tmp_path: Path) -> None:
    """An ACTIVE bundle whose children are all revoked serves 404, never an empty
    (but successful) subscription a client would happily install."""
    harness = await _seed(tmp_path)
    client, store = await _client(harness)
    try:
        for key in await harness.bundles.list_keys_of_bundle(harness.bundle_id):
            await harness.vpn_keys.mark_revoked(key.id, ADMIN, "now")
        resp = await client.get(f"/sub/{harness.token}")
        assert resp.status == 404
        assert await resp.text() == ""
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def test_one_revoked_child_disappears_live_without_a_restart(tmp_path: Path) -> None:
    """The read is live: revoking a single child drops exactly that link on the
    very next fetch, with no cache to invalidate and no process to restart."""
    harness = await _seed(tmp_path)
    client, store = await _client(harness)
    try:
        assert len(_decode(await (await client.get(f"/sub/{harness.token}")).text())) == 5
        keys = await harness.bundles.list_keys_of_bundle(harness.bundle_id)
        hy2 = next(key for key in keys if key.key_type is VpnKeyType.HYSTERIA2)
        await harness.vpn_keys.mark_revoked(hy2.id, ADMIN, "now")

        links = _decode(await (await client.get(f"/sub/{harness.token}")).text())
        assert len(links) == 4
        assert not any(link.startswith("hysteria2://") for link in links)
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


@pytest.mark.parametrize(
    "token",
    ["  ", "short", "a" * 200, "tok en", "'; DROP TABLE key_bundles;--", "%2e%2e%2fetc%2fpasswd"],
)
async def test_malformed_tokens_never_reach_the_database(
    tmp_path: Path, token: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Anything that cannot be a token we issued is rejected on shape alone,
    before the database is touched — a public endpoint must not turn junk paths
    into queries."""
    harness = await _seed(tmp_path)
    client, store = await _client(harness)
    reads = 0
    original = store.load_active_bundle

    async def _counting(value: str) -> object:
        nonlocal reads
        reads += 1
        return await original(value)

    monkeypatch.setattr(store, "load_active_bundle", _counting)
    try:
        resp = await client.get(f"/sub/{token}")
        assert resp.status == 404
        assert await resp.text() == ""
        assert reads == 0
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def test_only_the_sub_and_the_relay_probe_routes_exist(tmp_path: Path) -> None:
    """Two routes, one method each. No health endpoint, no listing, no writes —
    and anything else is the same empty 404 as every refusal (Z10-010: aiohttp's
    "404: Not Found" / "405: Method Not Allowed" + Allow mapped the routes)."""
    harness = await _seed(tmp_path)
    client, store = await _client(harness)
    try:
        for resp in (
            await client.get("/healthz"),
            await client.get("/"),
            await client.get("/sub/"),
            await client.post(f"/sub/{harness.token}"),
            await client.get("/relay/ssh-probe"),
            await client.post("/relay/ssh-probe/x", data=b"[22]"),
            await client.request("PUT", "/sub/x"),
        ):
            assert resp.status == 404
            assert await resp.text() == ""
            assert "Allow" not in resp.headers
            assert "Server" not in resp.headers
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def test_no_response_names_the_server_software(tmp_path: Path) -> None:
    """Z10-010: every response carried `Server: Python/3.x aiohttp/3.y.z`."""
    harness = await _seed(tmp_path, subscription_rate_limit_seconds=30, subscription_rate_limit_burst=1)
    client, store = await _client(harness)
    try:
        ok = await client.get(f"/sub/{harness.token}")
        throttled = await client.get(f"/sub/{harness.token}")
        assert (ok.status, throttled.status) == (200, 429)
        for resp in (ok, throttled):
            assert "Server" not in resp.headers
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


# ── the feature flag ──────────────────────────────────────────────────────────


async def test_disabled_flag_answers_404_and_never_reads_the_database(tmp_path: Path) -> None:
    """SUBSCRIPTION_ENABLED=false has teeth at the endpoint too: the valid token
    of a live bundle gets the same empty 404, and no DB read happens at all."""
    harness = await _seed(tmp_path, subscription_enabled=False)
    store = ReadOnlyBundleStore(harness.db.path)
    await store.connect()
    reads = 0
    original = store.load_active_bundle

    async def _counting(token: str) -> object:
        nonlocal reads
        reads += 1
        return await original(token)

    store.load_active_bundle = _counting  # type: ignore[method-assign]
    client = TestClient(TestServer(build_app(store, load_config(harness.settings))))
    await client.start_server()
    try:
        resp = await client.get(f"/sub/{harness.token}")
        assert resp.status == 404
        assert await resp.text() == ""
        assert reads == 0, "a disabled endpoint must not touch the database"
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def test_disabled_flag_reads_no_hub_networks_either(tmp_path: Path) -> None:
    """Z10-012: with the rate limit on, the hub lookup in front of the limiter read
    the relays table even while SUBSCRIPTION_ENABLED=false."""
    harness = await _seed(
        tmp_path, subscription_enabled=False, subscription_rate_limit_seconds=30, subscription_rate_limit_burst=2
    )
    store = ReadOnlyBundleStore(harness.db.path)
    await store.connect()
    reads: list[str] = []

    async def _no_relays() -> object:
        reads.append("relays")
        raise AssertionError("a disabled endpoint must not read the relays table")

    store.load_relays = _no_relays  # type: ignore[method-assign]
    client = TestClient(TestServer(build_app(store, load_config(harness.settings))))
    await client.start_server()
    try:
        statuses = [(await client.get(f"/sub/{harness.token}")).status for _ in range(3)]
        assert statuses == [404, 404, 429], "still limited per peer, still a bare 404"
        assert reads == []
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


# ── fail-closed ───────────────────────────────────────────────────────────────


async def test_render_failure_is_404_not_500_and_never_partial(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If ANY child fails to render, the whole response is an empty 404 — never a
    500 with a traceback, never the subset of links that did render."""
    harness = await _seed(tmp_path)
    client, store = await _client(harness)
    real = render_module.hysteria2_node

    def _boom(*args: object, **kwargs: object) -> str:
        raise RuntimeError("link renderer exploded")

    monkeypatch.setattr(render_module, "hysteria2_node", _boom)
    try:
        resp = await client.get(f"/sub/{harness.token}")
        assert resp.status == 404
        assert await resp.text() == ""
        assert "Traceback" not in await resp.text()
        # ... and the endpoint recovers once the fault clears (no poisoned state).
        monkeypatch.setattr(render_module, "hysteria2_node", real)
        assert (await client.get(f"/sub/{harness.token}")).status == 200
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def test_malformed_child_row_fails_the_whole_render(tmp_path: Path) -> None:
    """A child whose payload lost its uuid must not be silently dropped: a
    subscription quietly missing one protocol is worse than no subscription."""
    harness = await _seed(tmp_path)
    client, store = await _client(harness)
    try:
        keys = await harness.bundles.list_keys_of_bundle(harness.bundle_id)
        victim = next(key for key in keys if key.key_type is VpnKeyType.XRAY)
        await harness.db.conn.execute(
            "UPDATE vpn_keys SET payload_json = '{}', uuid = NULL WHERE id = ?", (victim.id,)
        )
        await harness.db.commit()

        resp = await client.get(f"/sub/{harness.token}")
        assert resp.status == 404
        assert await resp.text() == ""
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def test_unreadable_database_is_404_not_500(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    harness = await _seed(tmp_path)
    client, store = await _client(harness)
    try:
        async def _boom(token: str) -> object:
            raise BundleStoreUnavailable("database is locked")

        monkeypatch.setattr(store, "load_active_bundle", _boom)
        resp = await client.get(f"/sub/{harness.token}")
        assert resp.status == 404
        assert await resp.text() == ""
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def test_unexpected_error_never_surfaces_a_500(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The last safety net: even an error nobody anticipated leaves as a 404."""
    harness = await _seed(tmp_path)
    client, store = await _client(harness)
    try:
        async def _boom(token: str) -> object:
            raise ZeroDivisionError("something nobody planned for")

        monkeypatch.setattr(store, "load_active_bundle", _boom)
        resp = await client.get(f"/sub/{harness.token}")
        assert resp.status == 404
        assert await resp.text() == ""
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


@pytest.mark.parametrize("bad", ["vpn.example.net\r\nSet-Cookie: x=1", "a\x00b", "хост.example.net"],
                         ids=["crlf", "nul", "non_ascii"])
async def test_a_header_that_cannot_be_sent_is_the_empty_404(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad: str
) -> None:
    """Z10-011: aiohttp refuses a control character only while writing the response,
    after the handler returned — the connection was dropped and an "Unhandled
    exception" logged, not the endpoint's empty 404."""
    from subscription_server import server as server_module

    real = server_module.render_subscription

    def _with_bad_header(*args: object, **kwargs: object) -> object:
        rendered = real(*args, **kwargs)  # type: ignore[arg-type]
        return replace(rendered, headers={**rendered.headers, "fallback-url": bad})

    monkeypatch.setattr(server_module, "render_subscription", _with_bad_header)
    harness = await _seed(tmp_path)
    client, store = await _client(harness)
    try:
        resp = await client.get(f"/sub/{harness.token}")
        assert resp.status == 404
        assert await resp.text() == ""
        assert "Set-Cookie" not in resp.headers
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


# ── headers ───────────────────────────────────────────────────────────────────


async def test_subscription_headers_are_present_and_truthful(tmp_path: Path) -> None:
    """Profile-Title is the bundle's own label, the update interval comes from
    settings, expire is the children's shared expiry as unix seconds, and total
    is absent because this deployment has no quota to report."""
    harness = await _seed(tmp_path)
    client, store = await _client(harness)
    try:
        resp = await client.get(f"/sub/{harness.token}")
        bundle = await harness.bundles.get_by_id(harness.bundle_id)
        assert bundle is not None

        assert resp.headers["Profile-Title"] == bundle.label
        assert resp.headers["Profile-Update-Interval"] == "12"
        assert resp.headers["Cache-Control"] == "no-store"
        userinfo = resp.headers["Subscription-Userinfo"]
        assert f"expire={EXPIRES_AT_UNIX}" in userinfo
        assert "total=" not in userinfo
        # No traffic was ever collected for these keys, so no counters are claimed.
        assert "upload=" not in userinfo and "download=" not in userinfo
        # The token never travels in a header.
        assert harness.token not in "".join(f"{k}{v}" for k, v in resp.headers.items())
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def test_measured_traffic_is_summed_across_the_owners_keys(tmp_path: Path) -> None:
    harness = await _seed(tmp_path)
    client, store = await _client(harness)
    try:
        keys = await harness.bundles.list_keys_of_bundle(harness.bundle_id)
        for index, key in enumerate(keys[:2]):
            await harness.traffic.upsert_success(
                key_id=key.id,
                downloaded_bytes=1000 * (index + 1),
                uploaded_bytes=10 * (index + 1),
                raw_downloaded_bytes=None,
                raw_uploaded_bytes=None,
                now="2026-01-01T00:00:00+00:00",
                source="test",
            )
        userinfo = (await client.get(f"/sub/{harness.token}")).headers["Subscription-Userinfo"]
        assert "upload=30" in userinfo
        assert "download=3000" in userinfo
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def test_the_header_reports_the_same_figure_the_personal_cabinet_shows(tmp_path: Path) -> None:
    """The endpoint is a third process reading a third copy of the same question.

    It used to answer it its own way — this bundle's children, and only those a
    poll had confirmed — so one account could read three different traffic
    figures: the cabinet's, the dashboard's, and whatever a VPN client showed
    from this header. All three now come off one scoped query.

    #285 summed only the keys the user still holds, and that turned out to be the
    wrong question for a client app: the app's counter is read as "what this
    account has used", so a deleted key made it go DOWN. The header is the traffic
    of all time, deleted keys included — «Трафик за всё время» of the cabinet and of
    the admin card. No key is deleted here; that case is pinned by
    ``test_the_header_counts_a_deleted_key_as_the_cabinet_does``.
    """
    harness = await _seed(tmp_path)
    client, store = await _client(harness)
    try:
        keys = await harness.bundles.list_keys_of_bundle(harness.bundle_id)
        for index, key in enumerate(keys):
            await harness.traffic.upsert_success(
                key_id=key.id,
                downloaded_bytes=1_000_000 * (index + 1),
                uploaded_bytes=7 * (index + 1),
                raw_downloaded_bytes=None,
                raw_uploaded_bytes=None,
                now="2026-01-01T00:00:00+00:00",
                source="test",
            )
        # The owner also holds a key OUTSIDE this bundle. It counts toward what
        # the cabinet shows them, so it has to count toward the header too —
        # this is the figure the endpoint used to answer its own way.
        standalone = await harness.vpn_keys.create_pending(
            owner_user_id=OWNER,
            username=f"user{OWNER}",
            key_type=VpnKeyType.XRAY,
            note=None,
            payload={},
            public_payload={},
            created_by=ADMIN,
            now="2026-01-01T00:00:00+00:00",
            uuid="00000000-0000-4000-8000-0000000000ff",
            email_label="xray_tcp_standalone",
        )
        await harness.traffic.upsert_success(
            key_id=standalone.id,
            downloaded_bytes=500_000_000,
            uploaded_bytes=4242,
            raw_downloaded_bytes=None,
            raw_uploaded_bytes=None,
            now="2026-01-01T00:00:00+00:00",
            source="test",
        )

        cabinet = await harness.vpn_keys.sum_traffic_for_owner(OWNER)
        userinfo = (await client.get(f"/sub/{harness.token}")).headers["Subscription-Userinfo"]

        assert f"upload={cabinet.uploaded_bytes}" in userinfo
        assert f"download={cabinet.downloaded_bytes}" in userinfo
        # Every key of the owner, children and standalone alike.
        assert cabinet.downloaded_bytes == sum(1_000_000 * (i + 1) for i in range(len(keys))) + 500_000_000
        assert cabinet.uploaded_bytes == sum(7 * (i + 1) for i in range(len(keys))) + 4242
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def test_a_revoked_key_still_counts_toward_the_header(tmp_path: Path) -> None:
    """A revoked key is not a deleted key: its row stays, and its bytes with it.

    The endpoint used to sum only ACTIVE children, so revoking one silently
    dropped the bytes it had already moved out of the header while the cabinet
    went on counting them. Traffic that happened does not un-happen. Nothing is
    archived by a revoke: the bytes come from the key's own row.
    """
    harness = await _seed(tmp_path)
    client, store = await _client(harness)
    try:
        keys = await harness.bundles.list_keys_of_bundle(harness.bundle_id)
        await harness.traffic.upsert_success(
            key_id=keys[0].id,
            downloaded_bytes=900,
            uploaded_bytes=90,
            raw_downloaded_bytes=None,
            raw_uploaded_bytes=None,
            now="2026-01-01T00:00:00+00:00",
            source="test",
        )
        await harness.db.conn.execute(
            "UPDATE vpn_keys SET status = ? WHERE id = ?",
            (VpnKeyStatus.REVOKED.value, keys[0].id),
        )
        await harness.db.commit()

        cabinet = await harness.vpn_keys.sum_traffic_for_owner(OWNER)
        assert (cabinet.downloaded_bytes, cabinet.uploaded_bytes) == (900, 90)

        userinfo = (await client.get(f"/sub/{harness.token}")).headers["Subscription-Userinfo"]
        assert "upload=90" in userinfo
        assert "download=900" in userinfo
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def test_the_header_counts_a_deleted_key_as_the_cabinet_does(tmp_path: Path) -> None:
    """A DELETED child's bytes must stay in the header.

    Deleting a key hard-deletes the row and archives its counters
    (``hard_delete_with_stats`` → ``deleted_key_traffic_archive``), so while the
    header summed only the keys that exist, the number a client app displayed
    dropped the moment a key was revoked-and-deleted: the app said 900 one refresh
    and 400 the next. A counter that goes backwards reads as data loss.

    Driven end to end: real deletion path → live read by the endpoint → the header
    on the wire, compared against what the fixture put in and against the figure
    the bot shows.
    """
    harness = await _seed(tmp_path)
    client, store = await _client(harness)
    try:
        keys = await harness.bundles.list_keys_of_bundle(harness.bundle_id)
        survivor, doomed = keys[0], keys[1]
        for key, (down, up) in ((survivor, (400, 40)), (doomed, (500, 50))):
            await harness.traffic.upsert_success(
                key_id=key.id,
                downloaded_bytes=down,
                uploaded_bytes=up,
                raw_downloaded_bytes=None,
                raw_uploaded_bytes=None,
                now="2026-01-01T00:00:00+00:00",
                source="test",
            )

        before = (await client.get(f"/sub/{harness.token}")).headers["Subscription-Userinfo"]
        assert "download=900" in before and "upload=90" in before

        # Revoke, then really delete — the same repository call every delete flow
        # (xray/hysteria/awg services) ends in, so the archive row is written by
        # production code and not by the test.
        await harness.vpn_keys.mark_revoked(doomed.id, ADMIN, "now")
        await harness.vpn_keys.hard_delete_with_stats(doomed.id, "2026-01-02T00:00:00+00:00")

        # The row and its counters are really gone; only the survivor's are left.
        left = await harness.traffic.list_by_key_ids([survivor.id, doomed.id])
        assert {key_id: (s.downloaded_bytes, s.uploaded_bytes) for key_id, s in left.items()} == {survivor.id: (400, 40)}
        all_time = await harness.vpn_keys.sum_traffic_for_owner(OWNER)
        assert (all_time.downloaded_bytes, all_time.uploaded_bytes) == (400 + 500, 40 + 50)

        after = (await client.get(f"/sub/{harness.token}")).headers["Subscription-Userinfo"]
        assert f"download={all_time.downloaded_bytes}" in after
        assert f"upload={all_time.uploaded_bytes}" in after
        # The deleted key's 500/50 did NOT vanish, and the counter did not shrink.
        assert "download=400" not in after and "upload=40" not in after
        # …and the archive is counted ONCE: the vpn_keys row is gone, so there is
        # nothing to double up, and the header proves it.
        assert "download=1400" not in after
        assert "total=" not in after
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def test_an_account_with_no_deleted_key_is_the_sum_of_its_keys(tmp_path: Path) -> None:
    """With nothing ever deleted the figure is exactly the sum of the keys the owner
    has, byte for byte what #285 shipped.
    """
    harness = await _seed(tmp_path)
    client, store = await _client(harness)
    try:
        keys = await harness.bundles.list_keys_of_bundle(harness.bundle_id)
        for index, key in enumerate(keys):
            await harness.traffic.upsert_success(
                key_id=key.id,
                downloaded_bytes=1_500 * (index + 1),
                uploaded_bytes=15 * (index + 1),
                raw_downloaded_bytes=None,
                raw_uploaded_bytes=None,
                now="2026-01-01T00:00:00+00:00",
                source="test",
            )
        # One child revoked as well: a revoke archives nothing and drops nothing.
        await harness.vpn_keys.mark_revoked(keys[-1].id, ADMIN, "now")

        own = await harness.traffic.list_by_key_ids([key.id for key in keys])
        totals = await harness.vpn_keys.sum_traffic_for_owner(OWNER)
        assert totals.measured_keys == len(own) == len(keys)
        assert totals.downloaded_bytes == sum(stats.downloaded_bytes for stats in own.values())
        assert totals.uploaded_bytes == sum(stats.uploaded_bytes for stats in own.values())

        userinfo = (await client.get(f"/sub/{harness.token}")).headers["Subscription-Userinfo"]
        # The pre-change expectation, unchanged: 1500+3000+4500+6000+7500 ↓.
        assert "download=22500" in userinfo
        assert "upload=225" in userinfo
        assert f"download={totals.downloaded_bytes}" in userinfo
        assert f"upload={totals.uploaded_bytes}" in userinfo
        assert "total=" not in userinfo
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def test_a_measured_zero_is_reported_but_an_absence_is_not(tmp_path: Path) -> None:
    """`total=` is never invented, and neither is a counter nobody ever measured."""
    harness = await _seed(tmp_path)
    client, store = await _client(harness)
    try:
        # Nothing measured at all: the header claims no counter.
        first = (await client.get(f"/sub/{harness.token}")).headers["Subscription-Userinfo"]
        assert "upload=" not in first and "download=" not in first

        # Measured, and the answer happens to be zero: that IS a figure.
        keys = await harness.bundles.list_keys_of_bundle(harness.bundle_id)
        await harness.traffic.upsert_success(
            key_id=keys[0].id,
            downloaded_bytes=0,
            uploaded_bytes=0,
            raw_downloaded_bytes=0,
            raw_uploaded_bytes=0,
            now="2026-01-01T00:00:00+00:00",
            source="test",
        )
        second = (await client.get(f"/sub/{harness.token}")).headers["Subscription-Userinfo"]
        assert "upload=0" in second and "download=0" in second
        assert "total=" not in second
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def test_no_expiry_omits_expire_rather_than_inventing_one(tmp_path: Path) -> None:
    harness = await _seed(tmp_path)
    client, store = await _client(harness)
    try:
        await harness.db.conn.execute("UPDATE vpn_keys SET expires_at = NULL")
        await harness.db.commit()
        resp = await client.get(f"/sub/{harness.token}")
        assert resp.status == 200
        assert "Subscription-Userinfo" not in resp.headers
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


def test_expire_uses_the_earliest_child_expiry() -> None:
    """Children share one expires_at by construction; if that ever stops holding,
    the truthful answer is the earliest one — that is when the subscription starts
    losing protocols."""
    from subscription_server.store import BundleView

    def _key(key_id: int, expires_at: str | None) -> VpnKey:
        return VpnKey(
            id=key_id,
            owner_user_id=OWNER,
            username=None,
            key_type=VpnKeyType.XRAY,
            status=VpnKeyStatus.ACTIVE,
            note=None,
            uuid=None,
            email_label=None,
            public_key=None,
            client_ip=None,
            payload={},
            public_payload={},
            created_at="now",
            updated_at="now",
            revoked_at=None,
            deleted_at=None,
            created_by=ADMIN,
            revoked_by=None,
            deleted_by=None,
            expires_at=expires_at,
        )

    view = BundleView(
        bundle=None,  # type: ignore[arg-type]
        keys=(_key(1, "2031-01-01T00:00:00+00:00"), _key(2, EXPIRES_AT), _key(3, None)),
        traffic=(),
    )
    assert view.expires_at == EXPIRES_AT

    # Z10-021: earliest by the instant, not by the text. 03:00+03:00 is midnight
    # UTC, i.e. before 01:00Z, although it sorts after it as a string.
    mixed = BundleView(
        bundle=None,  # type: ignore[arg-type]
        keys=(_key(1, "2030-01-01T01:00:00Z"), _key(2, "2030-01-01T03:00:00+03:00"), _key(3, "garbage")),
        traffic=(),
    )
    assert mixed.expires_at == "2030-01-01T03:00:00+03:00"


# ── rate limiting ─────────────────────────────────────────────────────────────


class _FakeClock:
    """Stand-in for ``bot.rate_limit``'s clock, so a window can be expired
    without the test sleeping through it."""

    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def limiter_clock(monkeypatch: pytest.MonkeyPatch) -> _FakeClock:
    """Replace the limiter's ``time`` module (it only ever calls ``monotonic``).

    Scoped to ``bot.rate_limit`` on purpose: patching ``time.monotonic`` globally
    would also move the event loop's and aiohttp's idea of time.
    """
    clock = _FakeClock()
    monkeypatch.setattr(rate_limit_module, "time", clock)
    return clock


async def test_rate_limit_throttles_a_hot_client(tmp_path: Path) -> None:
    """Regression pin for ``burst=1`` — the shape the limiter had before bursts
    existed: the second request inside the cooldown is refused with 429 +
    Retry-After, and the refusal happens before the database is read."""
    harness = await _seed(tmp_path, subscription_rate_limit_seconds=30, subscription_rate_limit_burst=1)
    client, store = await _client(harness)
    try:
        first = await client.get(f"/sub/{harness.token}")
        assert first.status == 200
        second = await client.get(f"/sub/{harness.token}")
        assert second.status == 429
        assert int(second.headers["Retry-After"]) >= 1
        assert await second.text() == ""
        # An unknown token is throttled the same way — the limiter is keyed by
        # client, so it cannot be used to probe which tokens exist.
        assert (await client.get("/sub/" + "z" * 43)).status == 429
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


def test_burst_of_one_is_byte_for_byte_the_old_cooldown(limiter_clock: _FakeClock) -> None:
    """The bot's call sites pass no burst at all, so the default must behave
    exactly like an explicit ``burst=1``: one call per window, a refusal that does
    not extend the window, and the same retry_after."""
    default = RateLimiter()
    explicit = RateLimiter()

    def outcome(limiter: RateLimiter, **kwargs: int) -> str:
        try:
            limiter.check(7, "act", 30, **kwargs)
        except RateLimitExceeded as exc:
            return f"429/{exc.retry_after}"
        return "ok"

    trace_default: list[str] = []
    trace_explicit: list[str] = []
    for step in (0, 1, 10, 10, 9, 1, 5):
        limiter_clock.advance(step)
        trace_default.append(outcome(default))
        trace_explicit.append(outcome(explicit, burst=1))

    assert trace_default == trace_explicit
    # ... and that shared trace is the documented cooldown: accept, refuse while
    # the window runs (counting down, never restarting), accept again after it.
    assert trace_default == ["ok", "429/29", "429/19", "429/9", "ok", "429/29", "429/24"]


async def test_burst_lets_a_shared_nat_through_before_throttling(tmp_path: Path) -> None:
    """The whole point of the burst: several requests from one address (two
    devices behind one NAT, or a client that opens the URL twice on launch) are
    served, and only what exceeds the allowance is refused."""
    harness = await _seed(tmp_path, subscription_rate_limit_seconds=30, subscription_rate_limit_burst=3)
    client, store = await _client(harness)
    try:
        for attempt in range(3):
            assert (await client.get(f"/sub/{harness.token}")).status == 200, attempt
        refused = await client.get(f"/sub/{harness.token}")
        assert refused.status == 429
        assert await refused.text() == ""
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def test_expired_window_allows_the_full_burst_again(tmp_path: Path, limiter_clock: _FakeClock) -> None:
    """The counter resets with the window: a client that waited out its refusal
    gets the whole allowance back, not a single request."""
    harness = await _seed(tmp_path, subscription_rate_limit_seconds=30, subscription_rate_limit_burst=3)
    client, store = await _client(harness)
    try:
        for _ in range(3):
            assert (await client.get(f"/sub/{harness.token}")).status == 200
        assert (await client.get(f"/sub/{harness.token}")).status == 429

        limiter_clock.advance(31)

        for attempt in range(3):
            assert (await client.get(f"/sub/{harness.token}")).status == 200, attempt
        assert (await client.get(f"/sub/{harness.token}")).status == 429
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def test_retry_after_carries_what_is_left_of_the_window(
    tmp_path: Path, limiter_clock: _FakeClock
) -> None:
    """Retry-After is the remainder of the current window, not a constant: a
    client that obeys it comes back exactly when it will be served."""
    harness = await _seed(tmp_path, subscription_rate_limit_seconds=30, subscription_rate_limit_burst=2)
    client, store = await _client(harness)
    try:
        for _ in range(2):
            assert (await client.get(f"/sub/{harness.token}")).status == 200

        immediately = await client.get(f"/sub/{harness.token}")
        assert immediately.status == 429
        assert int(immediately.headers["Retry-After"]) == 30

        limiter_clock.advance(25)
        later = await client.get(f"/sub/{harness.token}")
        assert later.status == 429
        # The refusals themselves did not push the window out.
        assert int(later.headers["Retry-After"]) == 5

        # A part of a second is a whole one: a client that came back at once would be refused again.
        limiter_clock.advance(0.5)
        assert (await client.get(f"/sub/{harness.token}")).headers["Retry-After"] == "5"
        limiter_clock.advance(5)
        assert (await client.get(f"/sub/{harness.token}")).status == 200
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def test_refusal_is_logged_with_the_bucket_and_never_the_token(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A 429 must be visible in journalctl — otherwise a client that cannot
    refresh is undiagnosable — but the limit is decided before the token is even
    looked at, so the line carries the bucket and nothing token-shaped."""
    from subscription_server.server import _bucket_tag, _client_key

    harness = await _seed(tmp_path, subscription_rate_limit_seconds=30, subscription_rate_limit_burst=1)
    client, store = await _client(harness)
    try:
        with caplog.at_level(logging.WARNING):
            caplog.clear()
            assert (await client.get(f"/sub/{harness.token}")).status == 200
            assert (await client.get(f"/sub/{harness.token}")).status == 429

        refusals = [
            record.getMessage()
            for record in caplog.records
            if record.name == "subscription_server.server" and record.levelno == logging.WARNING
        ]
        assert len(refusals) == 1, "a throttled request must leave exactly one WARNING"
        line = refusals[0]

        assert "429" in line
        # The bucket the limiter actually used, so two lines about one client
        # correlate — 127.0.0.1 is the peer of every test request.
        assert _bucket_tag(_client_key(SimpleNamespace(remote="127.0.0.1"))) in line  # type: ignore[arg-type]

        assert harness.token not in line
        # Not the fingerprint the success path prints either, nor any prefix of
        # the token long enough to be worth brute-forcing.
        assert token_fingerprint(harness.token) not in line
        for length in (8, 12, 16):
            assert harness.token[:length] not in line
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


def test_client_key_is_derived_from_the_peer_address_alone() -> None:
    """The bucket is the peer address and nothing else — not the path, so it
    cannot be steered by the caller, and not a header, so it cannot be spoofed."""
    from subscription_server.server import _client_key

    def key(remote: str | None) -> int:
        return _client_key(SimpleNamespace(remote=remote))  # type: ignore[arg-type]

    assert key("203.0.113.7") == key("203.0.113.7")
    assert key("203.0.113.7") != key("203.0.113.8")
    # A connection with no peer address still buckets somewhere rather than
    # raising — one shared bucket for the unknown.
    assert key(None) == key(None)



def test_an_ipv6_client_is_its_slash_64() -> None:
    """Z10-001: an IPv6 host holds a whole /64 and picks source addresses in it at
    will, so a bucket per address was no limit at all. One /64 is one client; an
    IPv4-mapped peer is its IPv4 address."""
    from subscription_server.server import _client_key, _client_network

    def key(remote: str | None) -> int:
        return _client_key(SimpleNamespace(remote=remote))  # type: ignore[arg-type]

    assert key("2001:db8:1:2::1") == key("2001:db8:1:2:ffff:ffff:ffff:ffff")
    assert key("2001:db8:1:2::1") == key("2001:db8:1:2:abcd::1%eth0")
    assert key("2001:db8:1:2::1") != key("2001:db8:1:3::1")
    assert key("::ffff:203.0.113.7") == key("203.0.113.7")
    assert _client_network("2001:db8:1:2:3:4:5:6") == "2001:db8:1:2::/64"
    assert _client_network("203.0.113.7") == "203.0.113.7"
    assert _client_network(None) == "unknown"


async def test_fresh_ipv6_addresses_of_one_host_share_its_limit(tmp_path: Path) -> None:
    """Through the endpoint: the burst is spent by one /64, whichever address in it asks."""
    harness = await _seed(tmp_path, subscription_rate_limit_seconds=30, subscription_rate_limit_burst=2)
    store = ReadOnlyBundleStore(harness.db.path)
    await store.connect()
    peers = iter(f"2001:db8:5:6::{n:x}" for n in range(1, 100))

    @web.middleware
    async def _rotating_peer(request: web.Request, handler: Handler) -> web.StreamResponse:
        return await handler(request.clone(remote=next(peers)))

    app = build_app(store, load_config(harness.settings))
    app.middlewares.append(_rotating_peer)
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        statuses = [(await client.get(f"/sub/{harness.token}")).status for _ in range(3)]
        assert statuses == [200, 200, 429]
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def test_one_peer_cannot_throttle_another(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Buckets are per address: a client that burns its allowance must not cost
    an unrelated address a single request."""
    from subscription_server import server as server_module

    real_client_key = server_module._client_key
    # Every TestClient request really does come from 127.0.0.1, so the peer is
    # taken from a header here; the production derivation is pinned above.
    monkeypatch.setattr(
        server_module,
        "_client_key",
        lambda request: real_client_key(SimpleNamespace(remote=request.headers.get("X-Test-Peer"))),
    )

    harness = await _seed(tmp_path, subscription_rate_limit_seconds=30, subscription_rate_limit_burst=2)
    client, store = await _client(harness)
    try:
        noisy = {"X-Test-Peer": "203.0.113.7"}
        quiet = {"X-Test-Peer": "198.51.100.9"}
        for _ in range(2):
            assert (await client.get(f"/sub/{harness.token}", headers=noisy)).status == 200
        assert (await client.get(f"/sub/{harness.token}", headers=noisy)).status == 429

        for attempt in range(2):
            assert (await client.get(f"/sub/{harness.token}", headers=quiet)).status == 200, attempt
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def test_rate_limit_disabled_by_zero(tmp_path: Path) -> None:
    harness = await _seed(tmp_path, subscription_rate_limit_seconds=0)
    client, store = await _client(harness)
    try:
        for _ in range(3):
            assert (await client.get(f"/sub/{harness.token}")).status == 200
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def test_the_served_line_counts_the_links_actually_served(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Z10-019: «served … with N links» counted every active child, also one that
    was skipped (its relay is gone) and so never reached the body."""
    harness = await _seed(tmp_path)
    keys = await harness.bundles.list_keys_of_bundle(harness.bundle_id)
    await harness.db.conn.execute("UPDATE vpn_keys SET relay = 'gone' WHERE id = ?", (keys[0].id,))
    await harness.db.conn.commit()
    client, store = await _client(harness)
    try:
        with caplog.at_level(logging.INFO, logger="subscription_server.server"):
            resp = await client.get(f"/sub/{harness.token}")
        assert resp.status == 200
        served = len(_decode(await resp.text()))
        assert served == len(keys) - 1
        (line,) = [r.getMessage() for r in caplog.records if "served bundle_id" in r.getMessage()]
        assert line.endswith(f"with {served} links")
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


# ── the token never reaches a log ─────────────────────────────────────────────


async def test_token_never_appears_in_logs(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Not on the success path, not on the reject path, not in the access log —
    the token is a working credential and a log file is not a place for it."""
    harness = await _seed(tmp_path)
    client, store = await _client(harness)
    try:
        with caplog.at_level(logging.DEBUG):
            caplog.clear()
            await client.get(f"/sub/{harness.token}")
            for tail in ("/mihomo", "/singbox", "/nothing"):
                await client.get(f"/sub/{harness.token}{tail}")
            await client.get("/sub/" + "y" * 43)
            await harness.bundles.set_status(harness.bundle_id, KeyBundleStatus.REVOKED, "now")
            await client.get(f"/sub/{harness.token}")

        logged = "\n".join(record.getMessage() for record in caplog.records)
        assert harness.token not in logged
        assert "y" * 43 not in logged
        # ... but the request is still diagnosable by a stable fingerprint.
        assert token_fingerprint(harness.token) in logged
        assert len(token_fingerprint(harness.token)) == 12
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def test_access_log_line_is_redacted_even_if_it_is_switched_on(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """aiohttp's access log prints the request line — which contains the token.
    The runner disables that log; this asserts the second line of defence, the
    filter the app installs, so a re-enabled access log still cannot leak."""
    harness = await _seed(tmp_path)
    client, store = await _client(harness)
    try:
        with caplog.at_level(logging.INFO):
            caplog.clear()
            await client.get(f"/sub/{harness.token}")
        access = [
            record.getMessage() for record in caplog.records if record.name == "aiohttp.access"
        ]
        assert access, "the test server must have logged an access line to assert on"
        for line in access:
            assert harness.token not in line
            assert f"/sub/<redacted:{token_fingerprint(harness.token)}>" in line
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


def test_log_guards_are_idempotent_and_pin_aiosqlite() -> None:
    """aiosqlite logs every statement WITH its bound parameters at DEBUG, and the
    token is a bound parameter of the bundle lookup."""
    from subscription_server.server import _TokenRedactingFilter, install_log_guards

    install_log_guards()
    install_log_guards()
    access = logging.getLogger("aiohttp.access")
    assert sum(isinstance(f, _TokenRedactingFilter) for f in access.filters) == 1
    assert logging.getLogger("aiosqlite").level >= logging.INFO


def test_token_fingerprint_is_not_reversible() -> None:
    token = "s3cr3t-token-value-that-must-never-be-logged"
    fingerprint = token_fingerprint(token)
    assert token not in fingerprint
    assert fingerprint != token_fingerprint(token + "x")
    assert fingerprint == token_fingerprint(token)


# ── the store: read-only, live ────────────────────────────────────────────────


async def test_store_connection_is_read_only(tmp_path: Path) -> None:
    """The endpoint physically cannot write: the connection is opened mode=ro, so
    even a repository method that tried would raise."""
    harness = await _seed(tmp_path)
    store = ReadOnlyBundleStore(harness.db.path)
    await store.connect()
    try:
        assert "mode=ro" in store.uri
        with pytest.raises(Exception) as exc:  # sqlite3.OperationalError: readonly
            await store._db.conn.execute("UPDATE key_bundles SET note = 'x' WHERE id = -1")
        assert "readonly" in str(exc.value).lower()
    finally:
        await store.close()
        await harness.db.close()


async def test_store_reads_through_the_repositories(tmp_path: Path) -> None:
    """Rows come back as the ordinary DTOs (decoded enums, parsed payloads), which
    is the whole point of going through the repositories rather than raw SQL."""
    harness = await _seed(tmp_path)
    store = ReadOnlyBundleStore(harness.db.path)
    await store.connect()
    try:
        view = await store.load_active_bundle(harness.token)
        assert view is not None
        assert view.bundle.status is KeyBundleStatus.ACTIVE
        assert view.bundle.id == harness.bundle_id
        assert len(view.keys) == 5
        assert all(key.status is VpnKeyStatus.ACTIVE for key in view.keys)
        assert view.expires_at == EXPIRES_AT
        assert await store.healthcheck() is True
    finally:
        await store.close()
        await harness.db.close()


async def test_store_infra_failure_is_counted_and_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A broken DB is loud (error + counter) and fails closed; it never looks like
    a token that simply does not exist."""
    import aiosqlite

    harness = await _seed(tmp_path)
    store = ReadOnlyBundleStore(harness.db.path)
    await store.connect()
    try:
        async def _boom(*args: object, **kwargs: object) -> object:
            raise aiosqlite.OperationalError("database disk image is malformed")

        monkeypatch.setattr(store._db._conn, "execute", _boom)
        with caplog.at_level(logging.ERROR), pytest.raises(BundleStoreUnavailable):
            await store.load_active_bundle(harness.token)
        assert store.infra_failures == 1
        assert [record for record in caplog.records if record.levelno >= logging.ERROR]
        assert await store.healthcheck() is False
    finally:
        await store.close()
        await harness.db.close()


async def test_store_reopens_after_the_db_file_is_swapped(tmp_path: Path) -> None:
    """A restore that atomically replaces vpn.db must be visible on the next read:
    the connection pins an inode, so the store has to detect the swap and reopen —
    otherwise a bundle revoked in the restored file would keep being served."""
    import os

    harness = await _seed(tmp_path)
    store = ReadOnlyBundleStore(harness.db.path)
    await store.connect()
    try:
        assert await store.load_active_bundle(harness.token) is not None

        replacement = await _seed(tmp_path / "replacement")
        await replacement.bundles.set_status(replacement.bundle_id, KeyBundleStatus.REVOKED, "now")
        await replacement.db.close()  # checkpoints the WAL into the main file
        await harness.db.close()
        os.replace(replacement.db.path, harness.db.path)
        for suffix in ("-wal", "-shm"):
            sidecar = Path(f"{harness.db.path}{suffix}")
            if sidecar.exists():
                sidecar.unlink()

        # The swapped-in file has a different token entirely, so the old one is gone.
        assert await store.load_active_bundle(harness.token) is None
    finally:
        await store.close()


@pytest.mark.parametrize("dirname", ["we?ird", "we#ird", "we%3Fird"], ids=["question", "hash", "percent"])
async def test_store_uri_keeps_mode_ro_whatever_the_path_holds(tmp_path: Path, dirname: str) -> None:
    """Z10-005: an unescaped `?` in DB_PATH dropped `mode=ro` (a writable connection
    plus an empty file at the truncated path); `#` and `%3F` opened another file."""
    import aiosqlite

    harness = await _seed(tmp_path / dirname)
    store = ReadOnlyBundleStore(harness.db.path)
    await store.connect()
    try:
        assert store.uri.startswith("file:///") and store.uri.endswith("?mode=ro")
        assert await store.load_active_bundle(harness.token) is not None
        with pytest.raises(aiosqlite.OperationalError, match="readonly"):
            await store._db.conn.execute("CREATE TABLE evil (x)")
        assert sorted(p.name for p in tmp_path.iterdir()) == [dirname], "no stray file at a truncated path"
    finally:
        await store.close()
        await harness.db.close()


async def test_store_reconnects_after_a_failed_reopen_even_on_a_reused_inode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Z10-006: after a reopen that failed, the next read opens again even when the
    file has the inode number on record (a freed inode is reused)."""
    import aiosqlite

    harness = await _seed(tmp_path)
    store = ReadOnlyBundleStore(harness.db.path)
    await store.connect()
    try:
        real_open = store._db._open_readonly

        async def _broken() -> None:
            raise aiosqlite.OperationalError("unable to open database file")

        monkeypatch.setattr(store._db, "_open_readonly", _broken)
        store._db._file_id = (-1, -1)  # an inode change triggers the reopen
        with pytest.raises(BundleStoreUnavailable):
            await store.load_active_bundle(harness.token)
        assert store._db._conn is None
        monkeypatch.setattr(store._db, "_open_readonly", real_open)
        store._db._file_id = store._db._current_file_id()
        assert await store.load_active_bundle(harness.token) is not None
    finally:
        await store.close()
        await harness.db.close()


async def test_a_missing_database_without_a_connection_is_an_infra_failure_not_a_crash(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Z10-006: with no connection and no file, a read used to raise a bare
    RuntimeError("Database is not connected") — no infra count, a traceback per
    request, and a hub cache that never got its expiry set."""
    harness = await _seed(tmp_path)
    await harness.db.close()
    store = ReadOnlyBundleStore(harness.db.path)
    await store.connect()
    await store.close()
    harness.db.path.unlink()
    try:
        with caplog.at_level(logging.ERROR), pytest.raises(BundleStoreUnavailable):
            await store.load_active_bundle(harness.token)
        with pytest.raises(BundleStoreUnavailable):
            await store.load_relays()
        assert store.infra_failures == 2
        assert await store.healthcheck() is False
        assert not harness.db.path.exists(), "a read-only open must never create the database"
    finally:
        await store.close()
        wait_for_sqlite_workers()


async def test_closing_the_read_only_store_runs_no_wal_checkpoint(tmp_path: Path) -> None:
    """Z10-020: Database.close() checkpoints the WAL; on a mode=ro connection that
    can only fail (disk I/O error), so the read-only database closes plainly."""
    harness = await _seed(tmp_path)
    store = ReadOnlyBundleStore(harness.db.path)
    await store.connect()
    statements: list[str] = []
    conn = store._db._conn
    assert conn is not None
    real_execute = conn.execute

    def _spy(sql: str, *args: object, **kwargs: object) -> object:
        statements.append(sql)
        return real_execute(sql, *args, **kwargs)  # type: ignore[arg-type]

    conn.execute = _spy  # type: ignore[method-assign]
    try:
        await store.close()
        assert store._db._conn is None
        assert not [sql for sql in statements if "wal_checkpoint" in sql]
    finally:
        await harness.db.close()


# ── config ────────────────────────────────────────────────────────────────────


def test_public_port_without_tls_refuses_to_start(tmp_path: Path) -> None:
    """Cleartext off-loopback must be unreachable by configuration, not by
    convention: the process refuses to start rather than binding it."""
    settings = _settings(tmp_path, subscription_public_port=2096)
    with pytest.raises(SettingsError):
        settings.validate_subscription_ready()
    with pytest.raises(SubscriptionConfigError):
        load_config(settings)


def test_loopback_only_bind_host_is_enforced(monkeypatch: pytest.MonkeyPatch) -> None:
    """The plain-HTTP bind must never leave the box."""
    monkeypatch.setenv("BOT_TOKEN", "1234567890:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")
    monkeypatch.setenv("ADMIN_IDS", "1")
    for host in ("0.0.0.0", "10.0.0.5", "example.com"):  # noqa: S104 - the point is that these are refused
        monkeypatch.setenv("SUBSCRIPTION_BIND_HOST", host)
        with pytest.raises(SettingsError):
            load_settings()
    for host in ("127.0.0.1", "::1", "localhost"):
        monkeypatch.setenv("SUBSCRIPTION_BIND_HOST", host)
        assert load_settings().subscription_bind_host in {"127.0.0.1", "::1", "localhost"}


def test_default_bind_port_avoids_the_ports_this_host_already_uses(monkeypatch: pytest.MonkeyPatch) -> None:
    """8443 is taken twice on this host (XRAY_XHTTP_PORT on loopback, MTPROTO_PORT
    publicly), so the endpoint must not default to it."""
    monkeypatch.setenv("BOT_TOKEN", "1234567890:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")
    monkeypatch.setenv("ADMIN_IDS", "1")
    settings = load_settings()
    assert settings.subscription_bind_port == 8445
    assert settings.subscription_bind_port != settings.xray_xhttp_port
    assert settings.subscription_public_port == 0  # public listener off by default
    assert settings.subscription_enabled is False


def test_ssl_context_is_none_while_the_public_port_is_off(tmp_path: Path) -> None:
    config = load_config(_settings(tmp_path))
    assert config.tls_configured is False
    assert build_ssl_context(config) is None


def test_unreadable_tls_material_is_a_startup_failure(tmp_path: Path) -> None:
    """A missing/unreadable key must stop the process, never silently downgrade
    the public listener to plaintext."""
    config = SubscriptionConfig(
        settings=_settings(tmp_path),
        db_path=tmp_path / "vpn.db",
        bind_host="127.0.0.1",
        bind_port=8445,
        public_port=2096,
        tls_cert=tmp_path / "missing-cert.pem",
        tls_key=tmp_path / "missing-key.pem",
        lock_path=tmp_path / "sub.lock",
    )
    with pytest.raises(SubscriptionConfigError):
        build_ssl_context(config)


def test_tls_context_loads_a_real_certificate(tmp_path: Path) -> None:
    """The public listener really does terminate TLS in-process (option (a)) —
    exercised here with a self-signed pair so the wiring is covered, not mocked."""
    pytest.importorskip("cryptography")
    cert_path, key_path = _self_signed_pair(tmp_path)
    config = SubscriptionConfig(
        settings=_settings(tmp_path),
        db_path=tmp_path / "vpn.db",
        bind_host="127.0.0.1",
        bind_port=8445,
        public_port=2096,
        tls_cert=cert_path,
        tls_key=key_path,
        lock_path=tmp_path / "sub.lock",
    )
    context = build_ssl_context(config)
    assert context is not None
    assert context.minimum_version >= ssl.TLSVersion.TLSv1_2


def _self_signed_pair(tmp_path: Path) -> tuple[Path, Path]:
    from datetime import datetime, timedelta, timezone

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "sub.test")])
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    cert_path = tmp_path / "cert.pem"
    key_path = tmp_path / "key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    return cert_path, key_path


# ── the runner: which sockets actually come up ────────────────────────────────


async def _run_sites(
    harness: _Harness, config: SubscriptionConfig
) -> tuple[object, ReadOnlyBundleStore, list[tuple[str, int]]]:
    """Start the real sites and return (host, port) per bound socket.

    Assertions below are written against hosts and ports rather than a socket
    COUNT on purpose: `host=None` binds a dual-stack machine twice (`0.0.0.0`
    and `::`) and a v4-only one once, so a count is a property of the runner, not
    of the endpoint.
    """
    from subscription_server.__main__ import _start_sites, make_runner

    store = ReadOnlyBundleStore(harness.db.path)
    await store.connect()
    runner = make_runner(build_app(store, config))
    await runner.setup()
    await _start_sites(runner, config)
    bound = [(str(address[0]), int(address[1])) for address in runner.addresses]
    return runner, store, bound


def _is_loopback(host: str) -> bool:
    import ipaddress

    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _config(harness: _Harness, tmp_path: Path, **overrides: object) -> SubscriptionConfig:
    values: dict[str, object] = dict(
        settings=harness.settings,
        db_path=harness.db.path,
        bind_host="127.0.0.1",
        bind_port=0,  # ephemeral: never collide with a real service on the runner
        public_port=0,
        tls_cert=None,
        tls_key=None,
        lock_path=tmp_path / "sub.lock",
    )
    values.update(overrides)
    return SubscriptionConfig(**values)  # type: ignore[arg-type]


async def test_runner_binds_loopback_only_while_tls_is_off(tmp_path: Path) -> None:
    """Without TLS material every socket the process holds is on loopback — there
    is no configuration in which it serves cleartext off the box."""
    harness = await _seed(tmp_path)
    runner, store, bound = await _run_sites(harness, _config(harness, tmp_path))
    try:
        assert bound, "the loopback site must be up"
        assert all(_is_loopback(host) for host, _ in bound), bound
    finally:
        await runner.cleanup()  # type: ignore[attr-defined]
        await store.close()
        await harness.db.close()


def _sites_on_loopback(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str | None, int, bool]]:
    """Record every site _start_sites asks for, and bind the public one on loopback.

    The public site asks for EVERY interface (host=None); binding that for real
    would open a TLS port on every address of the machine running pytest — on a
    deploy (Phase 1) the production server — and depend on that port being free
    on all of them (audit Z10-016). The request is what the assertions check; the
    socket goes to 127.0.0.1 on an ephemeral port.
    """
    import subscription_server.__main__ as main_module

    requested: list[tuple[str | None, int, bool]] = []
    real_site = main_module.web.TCPSite

    def _site(runner: web.BaseRunner, host: str | None, port: int, **kwargs: object) -> web.TCPSite:
        requested.append((host, port, kwargs.get("ssl_context") is not None))
        if host is None:
            host, port = "127.0.0.1", 0
        return real_site(runner, host, port, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(main_module.web, "TCPSite", _site)
    return requested


async def test_public_listener_terminates_tls_in_process(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """End-to-end proof of the chosen TLS design (option (a)): the endpoint itself
    speaks HTTPS on the public port — no reverse proxy anywhere — on every
    interface, and serves the very same base64 body the loopback socket does."""
    pytest.importorskip("cryptography")
    import aiohttp

    harness = await _seed(tmp_path)
    cert_path, key_path = _self_signed_pair(tmp_path)
    requested = _sites_on_loopback(monkeypatch)
    config = _config(harness, tmp_path, public_port=2096, tls_cert=cert_path, tls_key=key_path)

    runner, store, bound = await _run_sites(harness, config)
    try:
        # A loopback plain site, then the public TLS site on every interface.
        assert requested == [("127.0.0.1", 0, False), (None, 2096, True)]
        assert len(bound) == 2 and all(_is_loopback(host) for host, _ in bound), bound
        tls_port = bound[1][1]  # runner.addresses lists the sites in start order
        async with aiohttp.ClientSession() as session:
            async with session.get(f"https://127.0.0.1:{tls_port}/sub/{harness.token}", ssl=False) as resp:
                assert resp.status == 200
                assert len(_decode(await resp.text())) == 5
                assert resp.headers["Profile-Update-Interval"] == "12"
    finally:
        await runner.cleanup()  # type: ignore[attr-defined]
        await store.close()
        await harness.db.close()


async def test_disabled_feature_holds_no_public_socket(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """With SUBSCRIPTION_ENABLED=false the public listener is not started at all:
    a port that could only ever answer 404 is attack surface with no function."""
    pytest.importorskip("cryptography")
    harness = await _seed(tmp_path, subscription_enabled=False)
    cert_path, key_path = _self_signed_pair(tmp_path)
    requested = _sites_on_loopback(monkeypatch)
    config = _config(harness, tmp_path, public_port=2096, tls_cert=cert_path, tls_key=key_path)

    runner, store, bound = await _run_sites(harness, config)
    try:
        assert requested == [("127.0.0.1", 0, False)], f"public site asked for while disabled: {requested}"
        assert bound, "the loopback site must still be up"
        assert all(_is_loopback(host) for host, _ in bound), bound
    finally:
        await runner.cleanup()  # type: ignore[attr-defined]
        await store.close()
        await harness.db.close()


async def test_an_idle_or_dribbling_connection_is_closed_at_the_keepalive_timeout(tmp_path: Path) -> None:
    """Z10-002: aiohttp's default idle timeout (3630 s, armed at accept) let a client
    hold a connection of the public port for an hour by sending nothing — or a
    header byte at a time. The endpoint's runner closes it after KEEPALIVE_TIMEOUT."""
    from subscription_server.__main__ import KEEPALIVE_TIMEOUT, make_runner

    assert KEEPALIVE_TIMEOUT <= 30
    harness = await _seed(tmp_path)
    store = ReadOnlyBundleStore(harness.db.path)
    await store.connect()
    runner = make_runner(build_app(store, load_config(harness.settings)), keepalive_timeout=0.3)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = int(runner.addresses[0][1])
    try:
        for opening in (b"", b"GET /sub/"):
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(opening)
            await writer.drain()
            assert await asyncio.wait_for(reader.read(), 5.0) == b"", "the server must close it"
            writer.close()
    finally:
        await runner.cleanup()
        await store.close()
        await harness.db.close()


def test_main_exits_instead_of_starting_misconfigured(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A configuration the endpoint refuses stops the process at startup rather
    than running it in a weaker posture."""
    import subscription_server.__main__ as main_module

    def _boom() -> SubscriptionConfig:
        raise SubscriptionConfigError("SUBSCRIPTION_PUBLIC_PORT требует TLS")

    monkeypatch.setattr(main_module, "load_config", _boom)
    with pytest.raises(SystemExit) as exc:
        main_module.main()
    assert exc.value.code == 1


def test_main_reads_the_tls_pair_before_anything_binds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Z10-008: an unreadable TLS key used to surface from inside the running loop,
    after the database was opened and the loopback site bound, as a traceback. It
    is now the same one-line refusal as every other bad configuration, before
    anything starts."""
    import subscription_server.__main__ as main_module

    settings = _settings(
        tmp_path,
        subscription_public_port=2096,
        subscription_tls_cert=tmp_path / "missing-fullchain.pem",
        subscription_tls_key=tmp_path / "missing-privkey.pem",
        subscription_lock_path=tmp_path / "sub.lock",
    )
    started: list[object] = []

    async def _never(config: SubscriptionConfig) -> None:
        started.append(config)

    monkeypatch.setattr(main_module, "load_config", lambda: load_config(settings))
    monkeypatch.setattr(main_module, "_run", _never)
    with caplog.at_level(logging.ERROR, logger="subscription_server"), pytest.raises(SystemExit) as exc:
        main_module.main()
    assert exc.value.code == 1
    assert started == [], "nothing may start with an unreadable TLS pair"
    (line,) = [r.getMessage() for r in caplog.records if r.name == "subscription_server"]
    assert line.startswith("subscription endpoint refuses to start: ") and "TLS" in line


def test_main_turns_a_refusal_raised_while_starting_into_exit_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import subscription_server.__main__ as main_module

    settings = _settings(tmp_path, subscription_lock_path=tmp_path / "sub.lock")

    async def _port_taken(config: SubscriptionConfig) -> None:
        raise SubscriptionConfigError("не удалось занять порт 127.0.0.1:8445: [Errno 98] Address already in use")

    monkeypatch.setattr(main_module, "load_config", lambda: load_config(settings))
    monkeypatch.setattr(main_module, "_run", _port_taken)
    with caplog.at_level(logging.ERROR, logger="subscription_server"), pytest.raises(SystemExit) as exc:
        main_module.main()
    assert exc.value.code == 1
    assert any("refuses to start" in r.getMessage() and "8445" in r.getMessage() for r in caplog.records)


async def test_a_port_that_cannot_be_bound_is_a_refusal_not_a_traceback(tmp_path: Path) -> None:
    from subscription_server.__main__ import _start_sites, make_runner

    harness = await _seed(tmp_path)
    store = ReadOnlyBundleStore(harness.db.path)
    await store.connect()
    holder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    holder.bind(("127.0.0.1", 0))
    holder.listen(1)
    taken = int(holder.getsockname()[1])
    runner = make_runner(build_app(store, _config(harness, tmp_path, bind_port=taken)))
    await runner.setup()
    try:
        with pytest.raises(SubscriptionConfigError, match=str(taken)):
            await _start_sites(runner, _config(harness, tmp_path, bind_port=taken))
    finally:
        holder.close()
        await runner.cleanup()
        await store.close()
        await harness.db.close()


def test_a_public_port_equal_to_the_bind_port_is_refused(tmp_path: Path) -> None:
    """Z10-008: the public site binds every interface, loopback included, so the same
    port as the loopback site could only fail with EADDRINUSE after the imports."""
    clash = dict(
        subscription_bind_port=2096,
        subscription_public_port=2096,
        subscription_tls_cert=tmp_path / "c.pem",
        subscription_tls_key=tmp_path / "k.pem",
    )
    with pytest.raises(SubscriptionConfigError, match="SUBSCRIPTION_BIND_PORT"):
        load_config(_settings(tmp_path, **clash))
    # While the feature is off no public site is bound, so nothing collides.
    assert load_config(_settings(tmp_path, subscription_enabled=False, **clash)).public_port == 2096


# ── render unit-level guards ──────────────────────────────────────────────────


async def test_render_refuses_a_protocol_that_cannot_ride_a_subscription(tmp_path: Path) -> None:
    """AWG never belongs in a bundle; if a row ever claims otherwise the render
    fails closed instead of emitting a link no client can use."""
    harness = await _seed(tmp_path)
    store = ReadOnlyBundleStore(harness.db.path)
    await store.connect()
    try:
        keys = await harness.bundles.list_keys_of_bundle(harness.bundle_id)
        await harness.db.conn.execute(
            "UPDATE vpn_keys SET key_type = 'awg' WHERE id = ?", (keys[0].id,)
        )
        await harness.db.commit()
        view = await store.load_active_bundle(harness.token)
        assert view is not None
        with pytest.raises(SubscriptionRenderError):
            render_subscription(view, harness.settings)
    finally:
        await store.close()
        await harness.db.close()


# ── spiderX rotation of bundle children (XRAY_SPIDER_X_ROTATION_HOURS) ─────────

_SPX_POOL = ("/", "/api", "/blog/", "/static/app.js", "/v2/feed")
_DAY = 86_400
# 2027-01-15T08:00:00Z — an arbitrary fixed second the clocks below are frozen at.
_FROZEN = 1_800_000_000


def _frozen(at: int) -> Callable[[], float]:
    return lambda: float(at)


def _spx_value(link: str) -> str | None:
    """Decoded ``spx`` of a ``vless://`` link, or None when it carries none."""
    query = link.split("?", 1)[1].split("#", 1)[0]
    for part in query.split("&"):
        if part.startswith("spx="):
            return unquote(part.removeprefix("spx="))
    return None


def _link_of(config_text: str) -> str:
    """The ``vless://`` link inside the HTML config screen ``_format_config`` renders."""
    return html.unescape(config_text.split("<code>")[1].split("</code>")[0])


def _bot_xray(harness: _Harness, now: Callable[[], float]) -> XrayService:
    """The bot's XrayService over the harness DB, with its rotation clock injected."""
    ids = _Ids()
    ids._n = 10_000  # clear of every uuid/label the bundle's children already took
    return XrayService(
        vpn_keys=harness.vpn_keys,
        users=_Users(),  # type: ignore[arg-type]
        adapter=_RecordingAdapter(),  # type: ignore[arg-type]
        settings=harness.settings,
        clock=ClockProvider(),
        ids=ids,  # type: ignore[arg-type]
        audit=_Audit(),  # type: ignore[arg-type]
        xhttp_adapter=_RecordingAdapter(),  # type: ignore[arg-type]
        unix_clock=now,
    )


async def _endpoint_links(harness: _Harness, at: int) -> list[str]:
    store = ReadOnlyBundleStore(harness.db.path)
    await store.connect()
    client = TestClient(TestServer(build_app(store, load_config(harness.settings), clock=_frozen(at))))
    await client.start_server()
    try:
        resp = await client.get(f"/sub/{harness.token}")
        assert resp.status == 200
        return _decode(await resp.text())
    finally:
        await client.close()
        await store.close()


async def test_rotation_off_serves_the_stored_spx_byte_for_byte_whatever_the_time(tmp_path: Path) -> None:
    """XRAY_SPIDER_X_ROTATION_HOURS=0 with a pool: every child carries its STORED
    spx, the body does not depend on the clock at all, and each link is the per-key
    view's link (plus the subscription's preference mark)."""
    harness = await _seed(tmp_path, xray_spider_x_pool=_SPX_POOL, xray_spider_x_rotation_hours=0)
    try:
        now_links = await _endpoint_links(harness, _FROZEN)
        assert await _endpoint_links(harness, _FROZEN + 400 * _DAY) == now_links
        by_prefix = {link.split("#")[0] for link in now_links}
        reference = _bot_xray(harness, _frozen(_FROZEN))
        children = await harness.bundles.list_keys_of_bundle(harness.bundle_id)
        xray_children = [key for key in children if key.key_type is VpnKeyType.XRAY]
        assert len(xray_children) == 4
        for key in xray_children:
            assert key.spider_x in _SPX_POOL
            expected = _link_of(reference._format_config(key))
            assert expected.split("#")[0] in by_prefix
            assert _spx_value(expected) == key.spider_x
    finally:
        await harness.db.close()


async def test_rotation_walks_every_vless_child_and_leaves_hysteria2_alone(tmp_path: Path) -> None:
    harness = await _seed(tmp_path, xray_spider_x_pool=_SPX_POOL, xray_spider_x_rotation_hours=24)
    store = ReadOnlyBundleStore(harness.db.path)
    await store.connect()
    try:
        view = await store.load_active_bundle(harness.token)
        assert view is not None
        off = replace(harness.settings, xray_spider_x_rotation_hours=0)
        hy2_off = [link for link in render_links(view, off) if link.startswith("hysteria2://")]
        assert len(hy2_off) == 1
        by_uuid = {str(key.payload["uuid"]): key for key in view.keys if key.key_type is VpnKeyType.XRAY}
        changed = 0
        previous: dict[str, str | None] = {}
        for day in range(10):
            at = _FROZEN + day * _DAY
            links = render_links(view, harness.settings, clock=_frozen(at))
            # Hysteria2 is byte-for-byte the rotation-off link, at every instant.
            assert [link for link in links if link.startswith("hysteria2://")] == hy2_off
            vless = [link for link in links if link.startswith("vless://")]
            assert len(vless) == 4
            for link in vless:
                uuid_value = link.removeprefix("vless://").split("@", 1)[0]
                spx = _spx_value(link)
                assert spx == rotating_spider_x(uuid_value, _SPX_POOL, _DAY, at)
                if uuid_value in previous:
                    # A day apart is always the adjacent epoch: never the same value.
                    assert spx != previous[uuid_value]
                    changed += 1
                previous[uuid_value] = spx
        assert changed == 9 * len(by_uuid)
        # Nothing was written back: the stored values are what they were.
        for key in await harness.bundles.list_keys_of_bundle(harness.bundle_id):
            if key.key_type is VpnKeyType.XRAY:
                assert key.spider_x == by_uuid[str(key.payload["uuid"])].spider_x
    finally:
        await store.close()
        await harness.db.close()


async def test_a_child_is_stable_within_its_epoch_and_switches_at_its_boundary(tmp_path: Path) -> None:
    harness = await _seed(tmp_path, xray_spider_x_pool=_SPX_POOL, xray_spider_x_rotation_hours=1)
    store = ReadOnlyBundleStore(harness.db.path)
    await store.connect()
    try:
        view = await store.load_active_bundle(harness.token)
        assert view is not None
        period = 3600
        boundaries: set[int] = set()
        for key in view.keys:
            if key.key_type is not VpnKeyType.XRAY:
                continue
            uuid_value = str(key.payload["uuid"])
            # This key's first switch after _FROZEN, found from the pure walk.
            boundary = next(
                t
                for t in range(_FROZEN + 1, _FROZEN + period + 1)
                if rotating_spider_x(uuid_value, _SPX_POOL, period, t)
                != rotating_spider_x(uuid_value, _SPX_POOL, period, t - 1)
            )
            boundaries.add(boundary)

            def served(at: int, uuid_value: str = uuid_value) -> str | None:
                links = render_links(view, harness.settings, clock=_frozen(at))
                return _spx_value(next(link for link in links if f"vless://{uuid_value}@" in link))

            inside = served(boundary)
            assert served(boundary - 1) != inside
            for at in (boundary + 1, boundary + period // 2, boundary + period - 1):
                assert served(at) == inside
            assert served(boundary + period) != inside
        # The four children switch at four different seconds, not all together.
        assert len(boundaries) == 4
    finally:
        await store.close()
        await harness.db.close()


async def test_endpoint_and_the_bots_config_screen_agree_at_the_same_frozen_second(tmp_path: Path) -> None:
    """A bundle child opened on its own in the bot (the admin's view of a user's keys
    lists children; «Конфиг» renders text + QR) must carry the very spx the
    subscription serves at that second — and a standalone key keeps its stored one."""
    harness = await _seed(tmp_path, xray_spider_x_pool=_SPX_POOL, xray_spider_x_rotation_hours=24)
    try:
        now = [float(_FROZEN)]
        bot_xray = _bot_xray(harness, lambda: now[0])
        services = SimpleNamespace(xray=bot_xray)
        standalone = (
            await bot_xray.create_xray_key(ADMIN, TelegramUserProfile(OWNER, f"user{OWNER}", "User"), None)
        ).key
        stored_standalone_link: str | None = None
        children = [
            key
            for key in await harness.bundles.list_keys_of_bundle(harness.bundle_id)
            if key.key_type is VpnKeyType.XRAY
        ]
        seen: dict[int, list[str | None]] = {key.id: [] for key in children}
        for day in (0, 1, 2):
            at = _FROZEN + day * _DAY
            now[0] = float(at)
            endpoint = {link.split("#")[0] for link in await _endpoint_links(harness, at)}
            for key in children:
                text_link = _link_of(await bot_xray.get_xray_key_config(ADMIN, key.id))
                qr_link, document = await config_delivery(services, ADMIN, key)  # type: ignore[arg-type]
                assert document is None
                # The QR and the text are one string, and it is the endpoint's.
                assert qr_link == text_link
                assert text_link.split("#")[0] in endpoint
                spx = _spx_value(text_link)
                assert spx == rotating_spider_x(str(key.payload["uuid"]), _SPX_POOL, _DAY, at)
                seen[key.id].append(spx)
            standalone_link = _link_of(await bot_xray.get_xray_key_config(ADMIN, standalone.id))
            assert (await config_delivery(services, ADMIN, standalone))[0] == standalone_link  # type: ignore[arg-type]
            assert _spx_value(standalone_link) == standalone.spider_x
            if stored_standalone_link is None:
                stored_standalone_link = standalone_link
            assert standalone_link == stored_standalone_link
        # Not vacuous: every child really did move from one day to the next.
        for values in seen.values():
            assert values[0] != values[1] != values[2]
    finally:
        await harness.db.close()


async def test_bundle_membership_is_the_same_predicate_the_key_list_uses(tmp_path: Path) -> None:
    harness = await _seed(tmp_path)
    try:
        standalone = (
            await _bot_xray(harness, _frozen(_FROZEN)).create_xray_key(
                ADMIN, TelegramUserProfile(OWNER, f"user{OWNER}", "User"), None
            )
        ).key
        children = {key.id for key in await harness.bundles.list_keys_of_bundle(harness.bundle_id)}
        everything = await harness.vpn_keys.list_by_owner(OWNER, limit=100)
        visible = {key.id for key in await harness.vpn_keys.list_by_owner(OWNER, limit=100, exclude_bundled=True)}
        assert standalone.id in visible
        for key in everything:
            member = await harness.vpn_keys.is_bundle_member(key.id)
            assert member == (key.id in children)
            assert member == (key.id not in visible)
        assert await harness.vpn_keys.is_bundle_member(999_999) is False
    finally:
        await harness.db.close()


def test_profile_title_wraps_only_non_ascii_labels() -> None:
    assert render_module._profile_title("bundle_ab12x") == "bundle_ab12x"
    wrapped = render_module._profile_title("подписка")
    assert wrapped.startswith("base64:")
    assert base64.b64decode(wrapped.removeprefix("base64:")).decode("utf-8") == "подписка"


def test_unparseable_expiry_omits_expire() -> None:
    assert render_module._expire_timestamp("not-a-date") is None
    assert render_module._expire_timestamp(None) is None
    # A naive stamp is read as UTC (that is what the clock provider writes).
    assert render_module._expire_timestamp("2030-01-01T00:00:00") == EXPIRES_AT_UNIX


# ── the systemd unit ──────────────────────────────────────────────────────────


def test_subscription_unit_is_a_hardened_simple_service() -> None:
    """Structural guard on the shipped unit: a long-running simple service, run
    unprivileged, with the full sandbox — an accidental weakening fails CI."""
    text = UNIT_PATH.read_text(encoding="utf-8")
    assert "Type=simple" in text
    assert "ExecStart=/opt/vpn-service/.venv/bin/python -m subscription_server" in text
    assert "Restart=on-failure" in text
    assert "User=vpn-bot" in text and "Group=vpn-bot" in text
    assert "User=root" not in text
    for hardening in (
        "NoNewPrivileges=yes",
        "PrivateTmp=true",
        "ProtectHome=true",
        "ProtectSystem=strict",
        "ProtectKernelTunables=true",
        "ProtectKernelModules=true",
        "ProtectControlGroups=true",
        "RestrictRealtime=true",
        "RestrictSUIDSGID=true",
        "RestrictNamespaces=true",
        "LockPersonality=true",
        "MemoryDenyWriteExecute=true",
        "RestrictAddressFamilies=AF_INET AF_INET6",
        "SystemCallFilter=@system-service",
        "UMask=0077",
    ):
        assert hardening in text, hardening
    assert "RuntimeDirectory=vpn-bot-subscription" in text
    assert "RuntimeDirectoryMode=0700" in text


def test_subscription_unit_grants_write_only_to_the_wal_sidecars() -> None:
    """The data directory is the ONLY writable path (WAL readers must write the
    -shm/-wal sidecars); the database itself stays read-only via `mode=ro`, and
    nothing else on the box is writable to this unit."""
    text = UNIT_PATH.read_text(encoding="utf-8")
    read_write = [line.strip() for line in text.splitlines() if line.strip().startswith("ReadWritePaths=")]
    assert read_write == ["ReadWritePaths=/opt/vpn-service/data"]
    for forbidden in ("/etc/systemd/system", "/usr/local/etc/xray", "/etc/hysteria", "/etc/passwd"):
        assert forbidden not in "\n".join(read_write)
    # deploy.sh installs it (MANAGED_HOST_FILES, gate=SUBSCRIPTION) — no manual step.
    assert "MANAGED_HOST_FILES, gate=SUBSCRIPTION" in text
    assert "sudo install" not in text


def test_phase1_sees_the_unit_through_the_shipped_service_glob() -> None:
    """deploy.sh assembles UNIT_SET from every deploy/*.service basename (source
    (c)), so a repo-shipped unit needs no managed-units.list entry — that file is
    explicitly for units with no .env variable that ship no unit file."""
    assert UNIT_PATH.name.endswith(".service")
    assert not UNIT_PATH.name.endswith(".example.service")
    deploy_sh = (ROOT / "scripts" / "deploy.sh").read_text(encoding="utf-8")
    assert 'for f in "$WT"/deploy/*.service; do' in deploy_sh
    managed = (ROOT / "deploy" / "managed-units.list").read_text(encoding="utf-8")
    assert "vpn-bot-subscription" not in managed


def test_deploy_sh_checks_the_endpoint_informationally() -> None:
    """Phase 1 reports the unit + listening state and NEVER dies over it."""
    text = (ROOT / "scripts" / "deploy.sh").read_text(encoding="utf-8")
    assert "subscription_endpoint_status()" in text
    assert "SUBSCRIPTION_UNIT=" in text
    assert "SUBSCRIPTION_ENABLED" in text
    index = text.index("subscription_endpoint_status()")
    body = text[index : index + 2000]
    assert "die " not in body, "the subscription check must never be fatal"
    # Wired into both the live path (warn) and the PHASE1_ONLY report.
    assert 'warn "subscription endpoint:' in text
    assert "Subscription endpoint (%s — MANAGED_HOST_FILES, gate=SUBSCRIPTION;enable=new)" in text


def _run_endpoint_check(env_lines: str, *, unit_loaded: bool, listening_ports: list[str], tmp_path: Path) -> tuple[int, str]:
    """Drive the real `subscription_endpoint_status` through deploy.sh's documented
    DEPLOY_SELFTEST=1 source seam, with `systemctl`/`ss` shadowed by bash
    functions. Nothing here runs a real systemctl or reads a production .env."""
    env_file = tmp_path / ".env"
    env_file.write_text(env_lines, encoding="utf-8")
    load_state = "loaded" if unit_loaded else "not-found"
    active_state = "active" if unit_loaded else "inactive"
    ss_output = "\n".join(f"LISTEN 0 128 {port} 0.0.0.0:*" for port in listening_ports)
    driver = (
        "set -uo pipefail\n"
        "export DEPLOY_SELFTEST=1\n"
        f'export ENV_FILE="{env_file}"\n'
        f'source "{ROOT / "scripts" / "deploy.sh"}"\n'
        'VENV=/nonexistent; VENV_PREV=/nonexistent; WT=""; STAGE=""\n'
        "set +e\n"
        "systemctl() {\n"
        '  if [[ "${1:-}" == "show" ]]; then\n'
        f'    case "$3" in LoadState) echo "{load_state}";; ActiveState) echo "{active_state}";; esac\n'
        "  fi\n"
        "  return 0\n"
        "}\n"
        f'ss() {{ printf "%s\\n" "{ss_output}"; }}\n'
        # Instant sleep: wait_for_listen caps the start-to-bind wait by a retry
        # COUNT, so the dead-port case still runs every re-test (and reports the
        # window as passed) without burning SUBSCRIPTION_BIND_WAIT real seconds.
        # Each call is recorded so a test can see the re-tests happened.
        f'sleep() {{ printf "%s\\n" "$*" >> "{tmp_path / "sleeps"}"; }}\n'
        "subscription_endpoint_status\n"
        "exit $?\n"
    )
    result = subprocess.run(["bash", "-c", driver], capture_output=True, text=True, timeout=120)
    return result.returncode, result.stdout.strip()


def test_deploy_check_reports_a_healthy_endpoint(tmp_path: Path) -> None:
    rc, message = _run_endpoint_check(
        "SUBSCRIPTION_ENABLED=true\nSUBSCRIPTION_BIND_PORT=8445\nSUBSCRIPTION_PUBLIC_PORT=2096\n",
        unit_loaded=True,
        listening_ports=["127.0.0.1:8445", "*:2096"],
        tmp_path=tmp_path,
    )
    assert rc == 0, message
    assert "loaded/active" in message
    assert "8445" in message and "2096" in message


def test_deploy_check_flags_a_missing_unit_and_a_dead_port(tmp_path: Path) -> None:
    """Both failure modes are reported (never fatally): the unit was never
    installed, and the unit is installed but nothing is listening."""
    rc, message = _run_endpoint_check(
        "SUBSCRIPTION_ENABLED=true\nSUBSCRIPTION_BIND_PORT=8445\n",
        unit_loaded=False,
        listening_ports=[],
        tmp_path=tmp_path,
    )
    assert rc == 1
    assert "not installed" in message

    rc, message = _run_endpoint_check(
        "SUBSCRIPTION_ENABLED=true\nSUBSCRIPTION_BIND_PORT=8445\nSUBSCRIPTION_PUBLIC_PORT=2096\n",
        unit_loaded=True,
        listening_ports=["127.0.0.1:8445"],
        tmp_path=tmp_path,
    )
    assert rc == 1
    assert "NOT listening" in message and "2096" in message
    # The default 30s window was waited out as 15 re-tests 2s apart (stubbed).
    assert "the start-to-bind window has passed" in message
    assert (tmp_path / "sleeps").read_text(encoding="utf-8").splitlines() == ["2"] * 15


def test_deploy_check_is_silent_while_the_feature_is_off(tmp_path: Path) -> None:
    """A host that has not enabled the subscription is a normal state, not a flag."""
    rc, message = _run_endpoint_check(
        "SUBSCRIPTION_ENABLED=false\n", unit_loaded=False, listening_ports=[], tmp_path=tmp_path
    )
    assert rc == 0
    assert "intentionally inert" in message


def test_the_public_port_is_a_row_of_the_ufw_module_table_not_a_script() -> None:
    """The firewall rule is computed, not typed: scripts/vpn-bot-ufw-apply opens
    SUBSCRIPTION_PUBLIC_PORT/tcp while SUBSCRIPTION_ENABLED is true (and closes it
    when it is not). The hand-run deploy/ufw-subscription.sh is gone, and nothing
    points an operator at it any more (docs/host-state.md#the-firewall-ufw)."""
    helper = (ROOT / "scripts" / "vpn-bot-ufw-apply").read_text(encoding="utf-8")
    assert re.search(
        r'Module\("subscription", "SUBSCRIPTION_ENABLED", "", "tcp", \("SUBSCRIPTION_PUBLIC_PORT",\), "0"\)', helper
    )
    assert not (ROOT / "deploy" / "ufw-subscription.sh").exists()
    # deploy/vpn-bot-subscription.service is not in the list on purpose: deploy.sh installs
    # it from MANAGED_HOST_FILES (gate=SUBSCRIPTION), not through managed-units.list.
    for rel in ("scripts/deploy.sh", ".env.example",
                "subscription_server/__main__.py", "docs/subscription.md", "docs/subscription.ru.md",
                "docs/configuration.md", "docs/configuration.ru.md", "docs/relay.md", "docs/relay.ru.md"):
        assert "ufw-subscription.sh" not in (ROOT / rel).read_text(encoding="utf-8"), rel


def test_docs_document_the_tls_decision_and_the_reading_user() -> None:
    """The runbook must state HOW TLS is terminated and UNDER WHICH USER the key
    is read — the two facts an operator cannot infer from the unit alone."""
    for doc in (ROOT / "docs" / "subscription.md", ROOT / "docs" / "subscription.ru.md"):
        text = doc.read_text(encoding="utf-8")
        assert "ssl_context" in text
        assert "vpn-bot" in text
        assert "acme.sh" in text
        assert "0640" in text
        assert "vpn-bot-ufw-apply" in text


# ── POST /relay/ssh-probe: main confirms a relay's input filter ───────────────

RELAY_PEER = "203.0.113.7"


class _Connect:
    """The probe's TCP connect, recorded: (host, port, timeout) per call."""

    def __init__(self, open_ports: frozenset[int] = frozenset({22})) -> None:
        self.open_ports = open_ports
        self.calls: list[tuple[str, int, float]] = []

    async def __call__(self, host: str, port: int, timeout: float) -> bool:
        self.calls.append((host, port, timeout))
        return port in self.open_ports


async def _add_relay(harness: _Harness, *, name: str = "ru1", source_ips: str = "203.0.113.0/24",
                     enabled: bool = True) -> int:
    from config import validators
    from repositories.relays import RelayRepository

    relay = await RelayRepository(harness.db).create(
        name=name,
        label=name,
        host=f"{name}.example.net",
        source_ips=validators.parse_ipv4_networks("source_ips", source_ips),
        now="2026-11-12T00:00:00+00:00",
        enabled=enabled,
    )
    return relay.id


async def _probe_client(
    harness: _Harness, connect: _Connect | None = None
) -> tuple[TestClient[web.Request, web.Application], ReadOnlyBundleStore, _Connect]:
    """A client whose requests come from the address in X-Test-Peer.

    Every TestClient request really comes from 127.0.0.1, which the probe refuses to
    connect to; the peer is rewritten before the app sees the request, so the
    handler's own derivation (request.remote) is what is tested.
    """
    store = ReadOnlyBundleStore(harness.db.path)
    await store.connect()
    connect = connect or _Connect()
    app = build_app(store, load_config(harness.settings), probe_connect=connect)

    @web.middleware
    async def _peer(request: web.Request, handler: Handler) -> web.StreamResponse:
        peer = request.headers.get("X-Test-Peer")
        return await handler(request.clone(remote=peer) if peer else request)

    app.middlewares.append(_peer)
    client = TestClient(TestServer(app))
    await client.start_server()
    return client, store, connect


async def _post_probe(
    client: TestClient[web.Request, web.Application], body: bytes | str, peer: str = RELAY_PEER
) -> tuple[int, str, ClientResponse]:
    resp = await client.post(
        "/relay/ssh-probe",
        data=body.encode("utf-8") if isinstance(body, str) else body,
        headers={"X-Test-Peer": peer, "Content-Type": "application/json"},
    )
    return resp.status, await resp.text(), resp


async def test_relay_probe_connects_back_to_the_callers_own_address(tmp_path: Path) -> None:
    harness = await _seed(tmp_path)
    await _add_relay(harness)
    client, store, connect = await _probe_client(harness)
    try:
        status, body, resp = await _post_probe(client, "[22, 2222]")
        assert status == 200
        assert body == '{"22":"ok","2222":"fail"}'
        assert resp.headers["Content-Type"].startswith("application/json")
        assert resp.headers["Cache-Control"] == "no-store"
        # Only the caller, only the ports it named, 5 s each — nothing from the body
        # can name another address.
        assert connect.calls == [(RELAY_PEER, 22, 5.0), (RELAY_PEER, 2222, 5.0)]
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def test_relay_probe_unwraps_an_ipv4_mapped_peer(tmp_path: Path) -> None:
    harness = await _seed(tmp_path)
    await _add_relay(harness)
    client, store, connect = await _probe_client(harness)
    try:
        status, body, _ = await _post_probe(client, "[22]", peer=f"::ffff:{RELAY_PEER}")
        assert (status, body) == (200, '{"22":"ok"}')
        assert connect.calls == [(RELAY_PEER, 22, 5.0)]
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


@pytest.mark.parametrize(
    ("relay", "peer"),
    [
        ({}, "198.51.100.9"),                         # not in any relay's source IPs
        ({"enabled": False}, RELAY_PEER),             # in them, but the relay is switched off
        (None, RELAY_PEER),                           # no relay at all
        ({}, "2001:db8::7"),                          # an IPv6 peer: relays are IPv4
        ({"source_ips": "127.0.0.0/8"}, "127.0.0.1"),  # never back to this host itself
    ],
)
async def test_relay_probe_answers_404_to_anyone_but_an_enabled_relay(
    tmp_path: Path, relay: dict[str, object] | None, peer: str
) -> None:
    harness = await _seed(tmp_path)
    if relay is not None:
        await _add_relay(harness, **relay)  # type: ignore[arg-type]
    client, store, connect = await _probe_client(harness)
    try:
        # A body that would be a 400 for a relay: a stranger learns nothing from it.
        for body in ("[22]", "[0, 1, 2, 3, 4, 5]", "junk"):
            status, text, _ = await _post_probe(client, body, peer=peer)
            assert (status, text) == (404, ""), body
        assert connect.calls == [], "no connection for a stranger"
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


@pytest.mark.parametrize(
    "body",
    [
        "[]",
        "[22, 2222, 2223, 2224, 2225]",   # more than 4
        "[0]",
        "[65536]",
        "[-22]",
        '["22"]',
        "[22.0]",
        "[true]",
        "[22, 22]",
        "[null]",
        '{"ports": [22]}',
        "22",
        "not json",
        b"\xff\xfe",
    ],
)
async def test_relay_probe_refuses_a_bad_port_list_with_400(tmp_path: Path, body: str | bytes) -> None:
    harness = await _seed(tmp_path)
    await _add_relay(harness)
    client, store, connect = await _probe_client(harness)
    try:
        status, text, _ = await _post_probe(client, body)
        assert (status, text) == (400, "")
        assert connect.calls == []
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def test_relay_probe_refuses_an_oversized_body_with_400(tmp_path: Path) -> None:
    harness = await _seed(tmp_path)
    await _add_relay(harness)
    client, store, connect = await _probe_client(harness)
    try:
        status, _, _ = await _post_probe(client, "[" + " " * 8192 + "22]")
        assert status == 400
        assert connect.calls == []
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def test_relay_probe_accepts_the_edges_of_the_range(tmp_path: Path) -> None:
    harness = await _seed(tmp_path)
    await _add_relay(harness)
    client, store, connect = await _probe_client(harness, _Connect(frozenset({1, 65535})))
    try:
        status, body, _ = await _post_probe(client, "[1, 65535, 22, 443]")
        assert status == 200
        assert body == '{"1":"ok","65535":"ok","22":"fail","443":"fail"}'
        assert [port for _, port, _ in connect.calls] == [1, 65535, 22, 443]
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def test_relay_probe_is_off_with_the_subscription(tmp_path: Path) -> None:
    harness = await _seed(tmp_path, subscription_enabled=False)
    await _add_relay(harness)
    client, store, connect = await _probe_client(harness)
    try:
        assert (await _post_probe(client, "[22]"))[:2] == (404, "")
        assert connect.calls == []
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def test_relay_probe_reads_the_relays_live(tmp_path: Path) -> None:
    """A relay switched off (or added) in the admin panel is answered that way on the
    very next probe — no restart, like every other read of this server."""
    from repositories.relays import RelayRepository

    harness = await _seed(tmp_path)
    client, store, connect = await _probe_client(harness)
    try:
        assert (await _post_probe(client, "[22]"))[0] == 404
        relay_id = await _add_relay(harness)
        assert (await _post_probe(client, "[22]"))[0] == 200
        await RelayRepository(harness.db).update(
            relay_id, {"enabled": False}, now="2026-11-12T00:00:01+00:00", updated_by=None
        )
        assert (await _post_probe(client, "[22]"))[0] == 404
        assert len(connect.calls) == 1
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def test_relay_probe_fails_closed_on_an_unreadable_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = await _seed(tmp_path)
    await _add_relay(harness)
    client, store, connect = await _probe_client(harness)

    async def _boom() -> object:
        raise BundleStoreUnavailable("disk I/O error")

    monkeypatch.setattr(store, "load_relays", _boom)
    try:
        assert (await _post_probe(client, "[22]"))[:2] == (404, "")
        assert connect.calls == []
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def test_relay_probe_is_rate_limited_per_peer_whatever_the_subscription_limit(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The harness switches SUBSCRIPTION_RATE_LIMIT_SECONDS off; the probe opens
    connections, so its own limit holds anyway — before the relay check, so a 429
    cannot tell a relay from a stranger."""
    from subscription_server.server import RELAY_PROBE_RATE_BURST

    harness = await _seed(tmp_path)
    await _add_relay(harness)
    client, store, connect = await _probe_client(harness)
    try:
        for _ in range(RELAY_PROBE_RATE_BURST):
            assert (await _post_probe(client, "[22]"))[0] == 200
        with caplog.at_level(logging.WARNING, logger="subscription_server.server"):
            status, text, resp = await _post_probe(client, "[22]")
        assert (status, text) == (429, "")
        assert 1 <= int(resp.headers["Retry-After"]) <= 60
        assert len(connect.calls) == RELAY_PROBE_RATE_BURST, "a refused probe connects nowhere"
        assert "relay ssh-probe: rate limit hit for client" in caplog.text
        assert RELAY_PEER not in caplog.text
        # A stranger gets its own bucket, and the same 429 once it is spent.
        for _ in range(RELAY_PROBE_RATE_BURST):
            assert (await _post_probe(client, "[22]", peer="198.51.100.9"))[0] == 404
        assert (await _post_probe(client, "[22]", peer="198.51.100.9"))[0] == 429
        # The subscription route is not throttled by the probe's bucket.
        assert (await client.get(f"/sub/{harness.token}", headers={"X-Test-Peer": RELAY_PEER})).status == 200
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def test_relay_probe_logs_the_relay_and_the_verdicts_and_nothing_else(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    harness = await _seed(tmp_path)
    await _add_relay(harness, name="ru2")
    client, store, _ = await _probe_client(harness)
    try:
        with caplog.at_level(logging.DEBUG):
            await _post_probe(client, "[22, 2222]")
            await _post_probe(client, "[22]", peer="198.51.100.9")
        assert "relay ssh-probe: relay ru2 — tcp 22 ok, 2222 fail" in caplog.text
        assert RELAY_PEER not in caplog.text and "198.51.100.9" not in caplog.text
        assert harness.token not in caplog.text
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


def test_probe_caller_refuses_addresses_that_are_not_a_relay_out_there() -> None:
    from subscription_server.server import _probe_caller

    assert str(_probe_caller("203.0.113.7")) == "203.0.113.7"
    assert str(_probe_caller("::ffff:203.0.113.7")) == "203.0.113.7"
    for remote in (None, "", "junk", "127.0.0.1", "::1", "::ffff:127.0.0.1", "0.0.0.0", "224.0.0.1",  # noqa: S104
                   "169.254.1.1", "240.0.0.1", "255.255.255.255", "2001:db8::1"):
        assert _probe_caller(remote) is None, remote


async def test_tcp_connect_reports_an_open_and_a_closed_port() -> None:
    from subscription_server.server import tcp_connect

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    open_port = listener.getsockname()[1]
    # Bound and never listening: refused for sure, and held, so no other process
    # can take the port between the bind and the connect (audit Z10-017).
    closed = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    closed.bind(("127.0.0.1", 0))
    closed_port = closed.getsockname()[1]
    try:
        assert await tcp_connect("127.0.0.1", open_port, 2.0) is True
        assert await tcp_connect("127.0.0.1", closed_port, 2.0) is False
    finally:
        listener.close()
        closed.close()


async def test_tcp_connect_gives_up_at_its_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    from subscription_server.server import tcp_connect

    async def _never(host: str, port: int) -> object:
        await asyncio.sleep(3600)
        raise AssertionError("unreachable")

    monkeypatch.setattr(asyncio, "open_connection", _never)
    loop = asyncio.get_running_loop()
    started = loop.time()
    assert await tcp_connect("192.0.2.1", 22, 0.2) is False
    assert loop.time() - started < 2


async def test_relay_probe_connects_to_every_port_at_once(tmp_path: Path) -> None:
    """Four ports cost one timeout, not four: the relay's curl gives main 20 s."""

    class _Slow(_Connect):
        async def __call__(self, host: str, port: int, timeout: float) -> bool:
            await asyncio.sleep(0.3)
            return await super().__call__(host, port, timeout)

    harness = await _seed(tmp_path)
    await _add_relay(harness)
    client, store, connect = await _probe_client(harness, _Slow())
    try:
        loop = asyncio.get_running_loop()
        started = loop.time()
        status, _, _ = await _post_probe(client, "[22, 2222, 2223, 2224]")
        assert status == 200
        assert loop.time() - started < 1.0
        assert len(connect.calls) == 4
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


# ── external relays with the failover in use: rate limit, ssh-probe, fallback-url ──
#
# docs/failover.md. While the DNS names are at a spare every client — and every relay in
# Russia — reaches this server from that relay's address (it masquerades), so a limit per
# peer would be one bucket for everybody and the ssh-probe would connect back to the spare
# instead of the relay that asked. Which external relay is the spare can change at any
# moment: all of them count, for as long as the failover is on. Below «hub» is one of them.

HUB_PEER = "192.0.2.10"


async def _make_hub(harness: _Harness, *, name: str = "he1", source_ips: str = "192.0.2.0/28",
                    enabled: bool = True) -> int:
    from repositories.relays import RelayRepository

    relay_id = await _add_relay(harness, name=name, source_ips=source_ips, enabled=enabled)
    relays = RelayRepository(harness.db)
    assert await relays.set_location(relay_id, "external", now="2026-11-17T00:00:00+00:00", updated_by=None)
    # Only one the bot manages can be the spare (services.relay.spare_order).
    await relays.set_agent(relay_id, RelayAgent(
        ssh_host="203.0.113.250", ssh_port=22, host_key="ssh-ed25519 AAAA", target_host="vpn.example.net",
        tcp_ports=(443,), udp_ports=(443,), agent_version="17", paired_at="2026-11-17T00:00:00+00:00"), now="x", updated_by=None)
    await harness.db.set_meta("relay_failover", '{"dns":true}')
    return relay_id


async def test_requests_through_a_hub_are_limited_per_token_not_per_peer(tmp_path: Path) -> None:
    harness = await _seed(tmp_path, subscription_rate_limit_seconds=30, subscription_rate_limit_burst=2)
    await _make_hub(harness)
    client, store, _ = await _probe_client(harness)
    other = "A" * 43  # well-formed, unknown: its own bucket, a 404
    try:
        via_hub = {"X-Test-Peer": HUB_PEER}
        for _ in range(2):
            assert (await client.get(f"/sub/{harness.token}", headers=via_hub)).status == 200
        assert (await client.get(f"/sub/{harness.token}", headers=via_hub)).status == 429
        # Another subscriber behind the same hub is NOT throttled by the first one.
        assert (await client.get(f"/sub/{other}", headers=via_hub)).status == 404
        assert (await client.get(f"/sub/{other}", headers=via_hub)).status == 404
        # ...and the 429 still comes BEFORE the lookup: an unknown token is throttled
        # exactly like a real one, so the refusal tells nothing about existence.
        assert (await client.get(f"/sub/{other}", headers=via_hub)).status == 429

        # Outside the hub the bucket is the peer, as before: one peer, two tokens.
        direct = {"X-Test-Peer": "198.51.100.9"}
        assert (await client.get(f"/sub/{harness.token}", headers=direct)).status == 200
        assert (await client.get(f"/sub/{other}", headers=direct)).status == 404
        assert (await client.get(f"/sub/{harness.token}", headers=direct)).status == 429
        # An IPv4-mapped hub peer is the hub too.
        mapped = {"X-Test-Peer": f"::ffff:{HUB_PEER}"}
        assert (await client.get(f"/sub/{harness.token}", headers=mapped)).status == 429
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def test_a_hub_rate_limit_refusal_logs_no_token(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    from subscription_server.server import _bucket_tag, _token_key

    harness = await _seed(tmp_path, subscription_rate_limit_seconds=30, subscription_rate_limit_burst=1)
    await _make_hub(harness)
    client, store, _ = await _probe_client(harness)
    try:
        with caplog.at_level(logging.DEBUG):
            assert (await client.get(f"/sub/{harness.token}", headers={"X-Test-Peer": HUB_PEER})).status == 200
            assert (await client.get(f"/sub/{harness.token}", headers={"X-Test-Peer": HUB_PEER})).status == 429
        refusal = [r.getMessage() for r in caplog.records if "rate limit hit" in r.getMessage()]
        assert len(refusal) == 1
        assert "token bucket (via hub)" in refusal[0]
        assert _bucket_tag(_token_key(harness.token)) in refusal[0]
        for text in (caplog.text, refusal[0]):
            assert harness.token not in text
            for length in (8, 12, 16):
                assert harness.token[:length] not in text
        assert token_fingerprint(harness.token) not in refusal[0]
        assert HUB_PEER not in caplog.text
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


def _unknown(i: int) -> str:
    """A well-formed token that resolves to nothing."""
    return f"{i:043d}".replace("0", "U")


async def test_unknown_tokens_through_a_hub_share_one_miss_budget(tmp_path: Path, limiter_clock: _FakeClock) -> None:
    """Z10-013: misses through the hubs have one budget a minute; a served token is not touched."""
    harness = await _seed(tmp_path, subscription_rate_limit_seconds=30, subscription_rate_limit_burst=5,
                          subscription_hub_miss_per_minute=3)
    await _make_hub(harness)
    client, store, _ = await _probe_client(harness)
    via_hub = {"X-Test-Peer": HUB_PEER}
    try:
        assert (await client.get(f"/sub/{harness.token}", headers=via_hub)).status == 200
        for i in range(3):
            assert (await client.get(f"/sub/{_unknown(i)}", headers=via_hub)).status == 404
        spent = await client.get(f"/sub/{_unknown(3)}", headers=via_hub)
        assert spent.status == 429
        assert 1 <= int(spent.headers["Retry-After"]) <= 60
        assert await spent.text() == ""
        # The subscriber the endpoint already served keeps working.
        assert (await client.get(f"/sub/{harness.token}", headers=via_hub)).status == 200
        # Outside the hubs nothing changes: a peer is its own bucket, misses are free.
        direct = {"X-Test-Peer": "198.51.100.9"}
        assert (await client.get(f"/sub/{_unknown(4)}", headers=direct)).status == 404
        # The next minute the budget is back.
        limiter_clock.advance(61)
        assert (await client.get(f"/sub/{_unknown(5)}", headers=via_hub)).status == 404
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def test_a_spent_miss_budget_closes_nobody_with_a_subscription(tmp_path: Path, limiter_clock: _FakeClock) -> None:
    """Anyone can spend a relay's budget with junk through its public port. A subscription not
    served yet still comes through; junk is refused before it is looked up."""
    harness = await _seed(tmp_path, subscription_rate_limit_seconds=30, subscription_rate_limit_burst=5,
                          subscription_hub_miss_per_minute=2)
    await _make_hub(harness)
    client, store, _ = await _probe_client(harness)
    via_hub = {"X-Test-Peer": HUB_PEER}
    lookups: list[str] = []
    real_load = store.load_active_bundle

    async def _counting(token: str, **options: bool) -> object:
        lookups.append(token)
        return await real_load(token, **options)

    store.load_active_bundle = _counting  # type: ignore[method-assign]
    try:
        for i in range(2):
            assert (await client.get(f"/sub/{_unknown(i)}", headers=via_hub)).status == 404
        for i in range(2, 12):
            spent = await client.get(f"/sub/{_unknown(i)}", headers=via_hub)
            assert (spent.status, await spent.text()) == (429, "")
        assert len(lookups) == 2, "a refused token must not be looked up"
        assert (await client.get(f"/sub/{harness.token}", headers=via_hub)).status == 200
        assert await store.active_tokens(10) == [harness.token]
        await harness.bundles.set_status(harness.bundle_id, KeyBundleStatus.REVOKED, "now")
        assert await store.active_tokens(10) == [], "a revoked one is not among them"
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def test_the_active_tokens_are_read_once_a_while_and_survive_a_failed_read() -> None:
    from subscription_server.server import _ActiveTokens, _token_key

    clock, reads = _FakeClock(), 0
    answer: list[str] | None = ["A" * 43]

    class _Store:
        async def active_tokens(self, limit: int) -> list[str]:
            nonlocal reads
            reads += 1
            await asyncio.sleep(0)
            if answer is None:
                raise BundleStoreUnavailable("locked")
            return answer[:limit]

    store, active = _Store(), _ActiveTokens(ttl=10, clock=clock.monotonic)
    known, other = _token_key("A" * 43), _token_key("B" * 43)
    assert await asyncio.gather(*(active.has(store, key) for key in (known, other, known))) == [True, False, True]  # type: ignore[arg-type]
    assert reads == 1, "a flood of junk reads the table once"
    answer = None
    clock.advance(11)
    assert await active.has(store, known) and reads == 2  # type: ignore[arg-type]
    answer = ["B" * 43]
    clock.advance(11)
    assert not await active.has(store, known) and await active.has(store, other) and reads == 3  # type: ignore[arg-type]


async def test_junk_through_one_relay_does_not_close_another(tmp_path: Path, limiter_clock: _FakeClock) -> None:
    """Anyone can send junk tokens through a relay's public port: the budget they spend is
    that relay's."""
    from repositories.relays import RelayRepository

    harness = await _seed(tmp_path, subscription_rate_limit_seconds=30, subscription_rate_limit_burst=5,
                          subscription_hub_miss_per_minute=2)
    await _make_hub(harness)
    ru1 = await _add_relay(harness, name="ru1", source_ips="203.0.113.77/32")
    await RelayRepository(harness.db).set_location(ru1, "internal", now="2026-12-22T00:00:00+00:00", updated_by=None)
    client, store, _ = await _probe_client(harness)
    via_hub, via_ru1 = {"X-Test-Peer": HUB_PEER}, {"X-Test-Peer": "203.0.113.77"}
    try:
        for i in range(2):
            assert (await client.get(f"/sub/{_unknown(i)}", headers=via_ru1)).status == 404
        assert (await client.get(f"/sub/{_unknown(2)}", headers=via_ru1)).status == 429
        assert (await client.get(f"/sub/{_unknown(3)}", headers=via_hub)).status == 404
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def test_a_zero_hub_miss_budget_is_off(tmp_path: Path) -> None:
    harness = await _seed(tmp_path, subscription_rate_limit_seconds=30, subscription_rate_limit_burst=5,
                          subscription_hub_miss_per_minute=0)
    await _make_hub(harness)
    client, store, _ = await _probe_client(harness)
    try:
        for i in range(70):
            assert (await client.get(f"/sub/{_unknown(i)}", headers={"X-Test-Peer": HUB_PEER})).status == 404
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def test_a_spent_hub_miss_budget_is_logged_once_a_window(
    tmp_path: Path, limiter_clock: _FakeClock, caplog: pytest.LogCaptureFixture
) -> None:
    harness = await _seed(tmp_path, subscription_rate_limit_seconds=30, subscription_rate_limit_burst=5,
                          subscription_hub_miss_per_minute=1)
    await _make_hub(harness)
    client, store, _ = await _probe_client(harness)
    try:
        with caplog.at_level(logging.WARNING, logger="subscription_server.server"):
            assert (await client.get(f"/sub/{_unknown(0)}", headers={"X-Test-Peer": HUB_PEER})).status == 404
            for i in range(1, 6):
                assert (await client.get(f"/sub/{_unknown(i)}", headers={"X-Test-Peer": HUB_PEER})).status == 429
        lines = [r.getMessage() for r in caplog.records if "hub miss budget" in r.getMessage()]
        assert len(lines) == 1
        assert _unknown(3) not in caplog.text
        assert HUB_PEER not in caplog.text
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


def test_the_limiter_can_say_when_without_counting() -> None:
    limiter = RateLimiter()
    assert limiter.retry_after(1, "a", 60, burst=2) == 0
    limiter.check(1, "a", 60, burst=2)
    assert limiter.retry_after(1, "a", 60, burst=2) == 0
    limiter.check(1, "a", 60, burst=2)
    assert limiter.retry_after(1, "a", 60, burst=2) >= 1
    # Asking consumed nothing: the window still holds exactly two calls.
    assert limiter._windows[1, "a"][1] == 2


def test_the_token_bucket_is_not_the_token_or_its_fingerprint() -> None:
    from subscription_server.server import _bucket_tag, _client_key, _token_key

    token = "B" * 43
    assert _token_key(token) == _token_key(token)
    assert _token_key(token) != _token_key("C" * 43)
    tag = _bucket_tag(_token_key(token))
    assert token[:8] not in tag and tag not in token_fingerprint(token)
    # Never the peer bucket of the same string either.
    assert _token_key(token) != _client_key(SimpleNamespace(remote=token))  # type: ignore[arg-type]


async def test_hub_networks_are_cached_and_survive_a_failed_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from subscription_server.server import _HubNetworks

    harness = await _seed(tmp_path)
    await _make_hub(harness)
    store = ReadOnlyBundleStore(harness.db.path)
    await store.connect()
    now = [0.0]
    cache = _HubNetworks(ttl=30.0, clock=lambda: now[0])
    try:
        first = await cache.get(store)
        assert [str(n) for n in first] == ["192.0.2.0/28"]

        async def _boom() -> object:
            raise BundleStoreUnavailable("disk I/O error")

        monkeypatch.setattr(store, "load_relays", _boom)
        assert await cache.get(store) == first  # within the TTL: not read at all
        now[0] = 31.0
        assert await cache.get(store) == first  # read failed: the previous set holds
    finally:
        await store.close()
        await harness.db.close()


async def test_an_expired_hub_cache_is_refreshed_once_under_load(tmp_path: Path) -> None:
    """Many requests hitting an expired cache at once: ONE table read, the others
    wait for it (they would otherwise queue reads before the limiter could act)."""
    import asyncio

    from subscription_server.server import _HubNetworks

    reads = 0
    release = asyncio.Event()

    class _Store:
        async def load_relays(self) -> object:
            nonlocal reads
            reads += 1
            await release.wait()
            return SimpleNamespace(shared_networks=("hub",))

    cache = _HubNetworks(ttl=30.0)
    tasks = [asyncio.create_task(cache.get(_Store())) for _ in range(50)]  # type: ignore[arg-type]
    await asyncio.sleep(0)
    release.set()
    results = await asyncio.gather(*tasks)
    assert reads == 1
    assert all(result == ("hub",) for result in results)


@pytest.mark.parametrize("hub_enabled", [True, False])
async def test_relay_probe_refuses_a_caller_inside_an_external_relays_source_ips(tmp_path: Path, hub_enabled: bool) -> None:
    """SECURITY: an external relay masquerades the subscription port. While the failover is in
    use, the POST /relay/ssh-probe of a relay in Russia may arrive from ITS address;
    connecting back would test the external one's SSH ports and confirm a filter that is
    somebody else's. So a caller inside any external relay's source IPs gets the stranger's
    404 — even when an ordinary relay also covers that address — and no connection is opened."""
    harness = await _seed(tmp_path)
    await _make_hub(harness, source_ips="203.0.113.0/28", enabled=hub_enabled)
    # An enabled edge relay whose source IPs ALSO cover the peer: without the hub
    # rule, _relay_of would answer it.
    await _add_relay(harness, name="ru1", source_ips="203.0.113.0/24")
    client, store, connect = await _probe_client(harness)
    try:
        status, text, _ = await _post_probe(client, "[22]", peer=RELAY_PEER)
        assert (status, text) == (404, "")
        status, text, _ = await _post_probe(client, "[22]", peer=f"::ffff:{RELAY_PEER}")
        assert (status, text) == (404, "")
        assert connect.calls == [], "nothing behind a hub is ever probed"
        # Outside the hub's networks the edge relay is answered exactly as before.
        status, text, _ = await _post_probe(client, "[22]", peer="203.0.113.77")
        assert (status, text) == (200, '{"22":"ok"}')
        assert connect.calls == [("203.0.113.77", 22, 5.0)]
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def test_an_external_relay_stops_being_probed_the_moment_the_failover_is_in_use(tmp_path: Path) -> None:
    from repositories.relays import RelayRepository

    harness = await _seed(tmp_path)
    relay_id = await _add_relay(harness)
    client, store, connect = await _probe_client(harness)
    try:
        await RelayRepository(harness.db).set_location(relay_id, "external", now="x", updated_by=None)
        assert (await _post_probe(client, "[22]"))[0] == 200, "it carries nobody's traffic but its own"
        await _set_meta(harness, "relay_failover", '{"enabled":true}')
        assert (await _post_probe(client, "[22]"))[:2] == (404, "")
        await _set_meta(harness, "relay_failover", "{}")
        await _set_meta(harness, "failover_mode", "on")
        assert (await _post_probe(client, "[22]"))[:2] == (404, "")
        assert len(connect.calls) == 1
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def _set_meta(harness: _Harness, key: str, value: str) -> None:
    await harness.db.set_meta(key, value)


async def _public_client(harness: _Harness, port: int) -> tuple[TestClient, ReadOnlyBundleStore]:
    """A client of an endpoint whose settings carry a public port (the TLS listener
    itself is not what these tests are about, so the config is built around it)."""
    from dataclasses import replace

    store = ReadOnlyBundleStore(harness.db.path)
    await store.connect()
    config = load_config(harness.settings)
    config = replace(config, settings=replace(harness.settings, subscription_public_port=port))
    client = TestClient(TestServer(build_app(store, config)))
    await client.start_server()
    return client, store


async def test_fallback_url_header_is_off_by_default(tmp_path: Path) -> None:
    harness = await _seed(tmp_path)
    await _make_hub(harness)
    client, store = await _public_client(harness, 2096)
    try:
        resp = await client.get(f"/sub/{harness.token}")
        assert resp.status == 200
        assert "fallback-url" not in resp.headers
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def test_fallback_url_header_points_at_the_spare_when_switched_on(tmp_path: Path) -> None:
    harness = await _seed(tmp_path)
    hub_id = await _make_hub(harness)
    await _set_meta(harness, "failover_sub_fallback_url", "1")
    client, store = await _public_client(harness, 2096)
    try:
        resp = await client.get(f"/sub/{harness.token}")
        assert resp.status == 200
        assert resp.headers["fallback-url"] == f"https://he1.example.net:2096/sub/{harness.token}"
        # The format the address names is asked for there as well.
        resp = await client.get(f"/sub/{harness.token}/mihomo")
        assert resp.headers["fallback-url"] == f"https://he1.example.net:2096/sub/{harness.token}/mihomo"
        # With two of them: the first of the admin's order, and while the names are at one
        # of them — that one; a relay switched off is none.
        from repositories.relays import RelayRepository

        extra = await _make_hub(harness, name="he9", source_ips="192.0.2.64/28")

        async def given() -> str:
            return (await client.get(f"/sub/{harness.token}")).headers["fallback-url"].partition(".example.net")[0]

        assert await given() == "https://he1"
        await _set_meta(harness, "relay_failover", f'{{"dns":true,"order":[{extra},{hub_id}]}}')
        assert await given() == "https://he9"
        await _set_meta(harness, "failover_mode", "on")
        await _set_meta(harness, "failover_spare", str(hub_id))
        assert await given() == "https://he1"
        await RelayRepository(harness.db).update(hub_id, {"enabled": False}, now="x", updated_by=None)
        assert await given() == "https://he9"
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def test_the_backup_url_goes_through_the_internal_relay_before_the_spare(tmp_path: Path) -> None:
    """docs/failover.md: the name the bot stored (schema_meta) — read on every request,
    so switching it needs no restart of the endpoint."""
    harness = await _seed(tmp_path)
    await _make_hub(harness)
    await _set_meta(harness, "failover_sub_fallback_url", "1")
    client, store = await _public_client(harness, 2096)
    try:
        await _set_meta(harness, "sub_backup_host", "ru1.example.net")
        resp = await client.get(f"/sub/{harness.token}")
        assert resp.headers["fallback-url"] == f"https://ru1.example.net:2096/sub/{harness.token}"
        await _set_meta(harness, "sub_backup_host", "")
        resp = await client.get(f"/sub/{harness.token}")
        assert resp.headers["fallback-url"] == f"https://he1.example.net:2096/sub/{harness.token}", "the spare's, as before"
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def test_the_spares_url_is_given_only_under_a_certificate_that_covers_it(tmp_path: Path) -> None:
    harness = await _seed(tmp_path)
    await _make_hub(harness)
    await _set_meta(harness, "failover_sub_fallback_url", "1")
    client, store = await _public_client(harness, 2096)
    try:
        for names, given in ((None, True), ('["example.net", "www.example.net"]', False), ("broken", True),
                             ('["example.net", "*.example.net"]', True), ('["*.vpn.example.net"]', False)):
            if names is not None:
                await _set_meta(harness, "sub_cert_names", names)
            resp = await client.get(f"/sub/{harness.token}")
            assert resp.status == 200 and ("fallback-url" in resp.headers) is given, names
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def test_requests_through_a_relay_with_a_location_are_limited_per_token(tmp_path: Path) -> None:
    """Everybody whose client uses the second URL arrives from the internal relay's address:
    one bucket for them all would refuse the third subscriber. A relay whose location was never
    said is limited as before."""
    from repositories.relays import RelayRepository

    harness = await _seed(tmp_path, subscription_rate_limit_seconds=30, subscription_rate_limit_burst=1)
    relay_id = await _add_relay(harness, name="ru1", source_ips=f"{HUB_PEER}/32")
    await _add_relay(harness, name="old", source_ips="198.51.100.44/32")
    await RelayRepository(harness.db).set_location(relay_id, "internal", now="2026-12-22T00:00:00+00:00", updated_by=None)
    client, store, _ = await _probe_client(harness)
    other = "A" * 43
    try:
        for peer, second in ((HUB_PEER, 404), ("198.51.100.44", 429)):
            headers = {"X-Test-Peer": peer}
            assert (await client.get(f"/sub/{harness.token}", headers=headers)).status == 200
            assert (await client.get(f"/sub/{other}", headers=headers)).status == second, peer
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


def test_fallback_url_needs_a_public_port_and_drops_the_default_https_port(tmp_path: Path) -> None:
    from dataclasses import replace

    from models.dto import KeyBundle, Relay
    from models.failover_settings import FailoverSettings, FailoverView
    from services.relay import RelaySnapshot
    from subscription_server.render import fallback_url
    from subscription_server.store import BundleView

    hub = Relay(
        id=1, name="he1", label="he1", host="hub.example.net",
        source_ips=validators_networks("192.0.2.0/28"), enabled=True, note=None,
        created_at="x", updated_at="x", created_by=None, updated_by=None, location="external",
        agent=RelayAgent(ssh_host="203.0.113.250", ssh_port=22, host_key="k", target_host="vpn.example.net",
                         tcp_ports=(443,), udp_ports=(443,), agent_version="17", paired_at="x"),
    )
    failover = FailoverView(FailoverSettings(dns=True))
    bundle = SimpleNamespace(token="tok/en")
    view = BundleView(bundle=bundle, keys=(), traffic=None, relays=RelaySnapshot.of([hub], failover=failover), fallback_url=True)  # type: ignore[arg-type]
    assert fallback_url(view, _settings(tmp_path, subscription_public_port=443)) == "https://hub.example.net/sub/tok%2Fen"
    assert fallback_url(view, _settings(tmp_path, subscription_public_port=0)) is None
    assert fallback_url(replace(view, fallback_url=False), _settings(tmp_path, subscription_public_port=443)) is None
    assert KeyBundle  # imported for the type only


def validators_networks(value: str) -> tuple[object, ...]:
    from config import validators

    return validators.parse_ipv4_networks("source_ips", value)


async def test_direct_children_follow_the_direct_host_name(tmp_path: Path) -> None:
    """«host прямых ссылок = имя»: subscriptions are rendered on the fly, so the
    direct children carry the name on the very next fetch; unset — the .env host."""
    harness = await _seed(tmp_path)
    client, store = await _client(harness)
    try:
        before = _decode(await (await client.get(f"/sub/{harness.token}")).text())
        assert any("@vpn.example.com:443" in link for link in before)
        await _set_meta(harness, "failover_direct_host", "edge.example.net")
        after = _decode(await (await client.get(f"/sub/{harness.token}")).text())
        assert not any("@vpn.example.com:" in link for link in after)
        assert len([link for link in after if "@edge.example.net:443" in link]) == len(before)
        # Only the host moved: everything else in every link is byte-identical.
        assert [link.replace("edge.example.net", "vpn.example.com") for link in after] == before
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


# ── «🌐 Смена домена»: which host each subscription is fetched through ─────────


async def test_served_subscriptions_are_counted_per_host_without_the_token(tmp_path: Path) -> None:
    """docs/domain-change.md: per day and Host, the fingerprints of the subscriptions served —
    an imported subscription URL keeps its host; the token itself never reaches the file."""
    from subscription_server.hosts import HostCounter

    harness = await _seed(tmp_path)
    store = ReadOnlyBundleStore(harness.db.path)
    await store.connect()
    path = tmp_path / "run" / "hosts.json"
    path.parent.mkdir()
    counter = HostCounter(path, clock=lambda: 1_764_500_000.0, flush_every=0.0)
    client = TestClient(TestServer(build_app(store, load_config(harness.settings), hosts=counter)))
    await client.start_server()
    try:
        for host in ("vpn.example.org:2096", "VPN.example.org", "edge.example.org", "[2001:db8::1]:2096"):
            resp = await client.get(f"/sub/{harness.token}", headers={"Host": host})
            assert resp.status == 200
        assert (await client.get("/sub/" + "x" * 32, headers={"Host": "evil.example.org"})).status == 404
    finally:
        await client.close()
        await store.close()
        await harness.db.close()
    data = json.loads(path.read_text(encoding="utf-8"))
    (day,) = data["days"]
    assert sorted(data["days"][day]) == ["edge.example.org", "vpn.example.org"], "a 404 and an IPv6 literal are not counted"
    assert len(data["days"][day]["vpn.example.org"]) == 1, "one subscription, counted once"
    assert harness.token not in path.read_text(encoding="utf-8")
    assert oct(path.stat().st_mode & 0o777) == "0o600"


def test_the_host_counter_lives_in_the_units_runtime_directory() -> None:
    from subscription_server.hosts import hosts_file_from_env, request_host

    assert hosts_file_from_env({"RUNTIME_DIRECTORY": "/run/vpn-bot-subscription"}) == Path(
        "/run/vpn-bot-subscription/hosts.json")
    assert hosts_file_from_env({}) is None and hosts_file_from_env({"RUNTIME_DIRECTORY": "relative"}) is None
    assert request_host("Edge.Example.org.:443") == "edge.example.org"
    assert request_host("a b") is None and request_host("[::1]") is None and request_host(None) is None


def test_one_subscription_cannot_fill_the_days_host_slots(tmp_path: Path) -> None:
    """Z10-014: the day's MAX_HOSTS slots went to the first names seen, so the holder
    of one valid token could fill them with junk Host headers and the real old domain
    was not counted that day — «🌐 Смена домена» would read nobody still on it."""
    from subscription_server.hosts import MAX_HOSTS, MAX_HOSTS_PER_FINGERPRINT, HostCounter

    counter = HostCounter(tmp_path / "hosts.json", clock=lambda: 1_764_500_000.0, flush_every=3600.0)
    for n in range(MAX_HOSTS * 2):
        counter.record(f"junk{n}.example.net", "aaaaaaaaaaaa")
    counter.record("old.example.net", "bbbbbbbbbbbb")
    (day,) = counter.days
    hosts = counter.days[day]
    assert sum("aaaaaaaaaaaa" in seen for seen in hosts.values()) == MAX_HOSTS_PER_FINGERPRINT
    assert hosts["old.example.net"] == {"bbbbbbbbbbbb"}
    # A host already counted still takes the fingerprint: no slot is spent on it.
    counter.record("old.example.net", "aaaaaaaaaaaa")
    assert hosts["old.example.net"] == {"aaaaaaaaaaaa", "bbbbbbbbbbbb"}
