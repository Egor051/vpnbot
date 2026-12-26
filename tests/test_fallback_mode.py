"""The DNS half of the failover (docs/failover.md): the failover set, the origin, the spare
server and the switch (services/fallback.py), with the repository behind them.

The automatics are in tests/test_fallback_auto.py, the migration from the hub role in
tests/test_failover_migration.py, the screens in tests/test_admin_fallback_ui.py.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import aiosqlite
import pytest
from stage_log import StageLog

from config import validators
from db.database import CURRENT_SCHEMA_VERSION, Database
from repositories.failover import META_RELAY_FAILOVER, FailoverRepository
from repositories.relays import RelayRepository

SNAPSHOT_DIR = Path(__file__).resolve().parent / "schema_snapshots"
NOW = "2026-11-17T10:00:00+00:00"


async def _db(tmp_path: Path) -> Database:
    db = Database(tmp_path / "vpn.db")
    await db.connect()
    await db.bootstrap()
    return db


# ── the schema ────────────────────────────────────────────────────────────────


async def test_v45_relays_come_out_with_every_value_kept(tmp_path: Path) -> None:
    path = tmp_path / "v45.db"
    async with aiosqlite.connect(path) as conn:
        await conn.executescript((SNAPSHOT_DIR / "v45.sql").read_text(encoding="utf-8"))
        await conn.executescript((SNAPSHOT_DIR / "v45.seed.sql").read_text(encoding="utf-8"))
        await conn.execute("INSERT OR REPLACE INTO schema_meta (key, value) VALUES ('schema_version', '45')")
        await conn.commit()
        conn.row_factory = aiosqlite.Row
        before = [dict(row) for row in await conn.execute_fetchall("SELECT * FROM relays ORDER BY id")]
    db = Database(path)
    await db.connect()
    try:
        await db.bootstrap()
        assert await db.get_meta("schema_version") == str(CURRENT_SCHEMA_VERSION)
        after = [dict(row) for row in await db.conn.execute_fetchall("SELECT * FROM relays ORDER BY id")]
        assert not [row for row in after if "role" in row]  # v53: there is no hub any more
        assert [row.pop("via_hub") for row in after] == [0, 0, 0]  # v47
        assert [row.pop("location") for row in after] == ["internal", None, None]  # v50: the name «ru1» says it
        moved = {"in_subscriptions", "basic_visible"}  # v52: server_policies (tests/test_servers.py)
        assert after == [{k: v for k, v in row.items() if k not in moved} for row in before]
        relays = await RelayRepository(db).list_all()
        assert [(r.name, r.internal, r.external) for r in relays] == [
            ("ru1", True, False), ("he2", False, False), ("manual", False, False),
        ]
        assert await FailoverRepository(db).list_names() == []
        assert await FailoverRepository(db).mode_on() is False
    finally:
        await db.close()


# ── the failover repository ───────────────────────────────────────────────────


async def test_names_are_unique_and_keep_what_the_last_write_did(tmp_path: Path) -> None:
    db = await _db(tmp_path)
    try:
        repo = FailoverRepository(db)
        first = await repo.add_name("example.net", now=NOW, created_by=None)
        assert first is not None and first.applied is None
        assert await repo.add_name("example.net", now=NOW, created_by=None) is None
        second = await repo.add_name(RELAY_NAME, now=NOW, created_by=None)
        assert second is not None
        await repo.record_error(first.id, "boom " * 200)
        stored = await repo.get_name(first.id)
        assert stored is not None and stored.applied is None and len(stored.last_error or "") == 300
        await repo.record_applied(first.id, applied="failover", ipv4="203.0.113.9", now=NOW)
        stored = await repo.get_name(first.id)
        assert stored is not None
        assert (stored.applied, stored.applied_ipv4, stored.applied_at, stored.last_error) == (
            "failover", "203.0.113.9", NOW, None,
        )
        with pytest.raises(ValueError):
            await repo.record_applied(first.id, applied="sideways", ipv4="1.2.3.4", now=NOW)
        assert [n.name for n in await repo.list_names()] == ["example.net", RELAY_NAME]
        removed = await repo.remove_name(second.id)
        assert removed is not None and removed.name == RELAY_NAME
        assert await repo.remove_name(second.id) is None
    finally:
        await db.close()


async def test_runtime_settings_default_off(tmp_path: Path) -> None:
    db = await _db(tmp_path)
    try:
        repo = FailoverRepository(db)
        assert (await repo.mode_on(), await repo.sub_fallback_url(), await repo.direct_host()) == (False, False, None)
        await repo.begin_switch(7, now=NOW)
        assert (await repo.mode_on(), await repo.switching(), await repo.mode_changed_at()) == (True, True, NOW)
        view = await RelayRepository(db).failover()
        assert (view.mode_on, view.acting, view.in_use, view.held) == (True, 7, True, frozenset())
        await repo.switch_done()
        assert await repo.switching() is False
        await repo.set_setting("failover_sub_fallback_url", "1")
        await repo.set_setting("failover_direct_host", " example.net ")
        assert await repo.sub_fallback_url() is True
        assert await repo.direct_host() == "example.net"
        assert await repo.get_setting("failover_main_ipv4") == ""
        await repo.begin_switch(None, now=NOW)
        view = await RelayRepository(db).failover()
        assert (await repo.mode_on(), view.acting, view.in_use) == (False, None, False)
    finally:
        await db.close()


# ══ the service (services/fallback.py) on a real database ═════════════════════
#
# Cloudflare is a stateful fake transport (zones, A/AAAA records, the token's
# status, injected failures); DoH answers from that same state unless a name is
# marked stale; the relays' agent is the FakeClient of the relay tests.

import json  # noqa: E402
from collections.abc import Mapping  # noqa: E402
from typing import Any  # noqa: E402

from test_relay import ADMIN, _settings  # noqa: E402
from test_relay_admin import MODERATOR, _Audit, _Users  # noqa: E402
from test_relay_agents import FakeClient  # noqa: E402

from adapters.clock import ClockProvider  # noqa: E402
from adapters.cloudflare_dns import CloudflareDns, CloudflareTokenFile, DnsApiError, DohAnswer, HttpReply  # noqa: E402
from i18n import t  # noqa: E402
from models.dto import Relay, RelayAgent  # noqa: E402
from models.failover_settings import FailoverSettings  # noqa: E402
from services.errors import AccessDenied, InvalidOperation  # noqa: E402
from repositories.dns_records import DnsRecordsRepository  # noqa: E402
from services.dns import DnsService  # noqa: E402
from services.dns_impact import DnsImpact  # noqa: E402
from services.fallback import FallbackService, check_reaches, name_settled  # noqa: E402
from services.relay import RelayCatalog, relay_link_host  # noqa: E402
from services.relay_health import LEVEL_HUB, LEVEL_OK, AgentCheck, RelayHealthSupervisor  # noqa: E402
from services.relay_ssh import AgentReply, RelaySshError  # noqa: E402
from services.relays import RelayService  # noqa: E402
from utils.redact import forget_secret  # noqa: E402

MAIN = "198.51.100.1"
SPARE, SPARE2, RU = "203.0.113.9", "203.0.113.19", "198.51.100.7"
ZONE = "example.net"
ORIGIN = "origin.example.net"
RELAY_NAME = "relay.example.net"
TOKEN = "cfTOKEN_0123456789abcdefghijklmnopqrstuv"


class FakeCloudflare:
    """A Cloudflare API in memory: the token's zones (one unless a test adds another), the
    records, the token's status — listed page by page as Cloudflare does (``result_info``),
    with HTTP 429 and a dead network on demand."""

    def __init__(self) -> None:
        self.records: dict[str, dict[str, Any]] = {}
        # The zones the token sees (name → id); a test may add another zone of the same token.
        self.zones: dict[str, str] = {ZONE: "z1"}
        # Zone ids the token may read but not edit (no «DNS · Edit» on that zone).
        self.no_edit_zones: set[str] = set()
        self.token_status = "active"
        self.reject_token = False
        self.fail_writes: set[str] = set()
        # The token may read the zone but not edit it (no «DNS · Edit»).
        self.no_edit = False
        self.calls: list[tuple[str, str, dict[str, Any] | None]] = []
        # The next this-many requests are answered 429 (with Retry-After: retry_after).
        self.rate_limited = 0
        self.retry_after: float | None = 2.0
        # Every request fails as aiohttp_transport reports a dead network.
        self.network_down = False
        # A write is stored, but Cloudflare's read-back says something else (verify fails):
        # armed per record id, it starts lying with the first PATCH of that record.
        self.lie_after_write: dict[str, dict[str, Any]] = {}
        self.lie_on_read: dict[str, dict[str, Any]] = {}
        self._n = 0

    def add(self, name: str, content: str, *, rtype: str = "A", proxied: bool = False, ttl: int = 300,
            priority: int | None = None, zone: str = "z1") -> str:
        self._n += 1
        rid = f"r{self._n}"
        self.records[rid] = {"id": rid, "type": rtype, "name": name, "content": content, "proxied": proxied, "ttl": ttl,
                             "zone_id": zone}
        if priority is not None:
            self.records[rid]["priority"] = priority
        return rid

    @staticmethod
    def _page(items: list[dict[str, Any]], params: Mapping[str, str]) -> HttpReply:
        page, per_page = int(params.get("page", "1")), int(params.get("per_page", "100"))
        chunk = items[(page - 1) * per_page: page * per_page]
        return HttpReply(200, {"success": True, "errors": [], "result": chunk, "result_info": {
            "page": page, "per_page": per_page, "count": len(chunk), "total_count": len(items),
            "total_pages": max(1, -(-len(items) // per_page)),
        }})

    def a(self, name: str) -> list[dict[str, Any]]:
        return [r for r in self.records.values() if r["name"] == name and r["type"] == "A"]

    @staticmethod
    def _ok(result: object) -> HttpReply:
        return HttpReply(200, {"success": True, "errors": [], "result": result})

    async def __call__(self, method: str, url: str, *, headers: Mapping[str, str],
                       params: Mapping[str, str] | None = None, json_body: Mapping[str, object] | None = None,
                       timeout: float) -> HttpReply:
        path = url.split("/client/v4", 1)[1]
        self.calls.append((method, path, None if json_body is None else dict(json_body)))
        if self.network_down:
            raise DnsApiError(f"{method} {url}: ClientConnectorError: Cannot connect to host api.cloudflare.com:443")
        if self.rate_limited > 0:
            self.rate_limited -= 1
            return HttpReply(429, {"success": False, "errors": [
                {"code": 971, "message": "Please wait and consider throttling your request speed"}]},
                retry_after=self.retry_after)
        if self.reject_token:
            return HttpReply(403, {"success": False, "errors": [{"code": 9109, "message": "Invalid access token"}]})
        if path == "/user/tokens/verify":
            return self._ok({"status": self.token_status})
        if path == "/zones":
            name = (params or {}).get("name")
            if name is None:
                listed = [{"id": zid, "name": zname, "status": "active"} for zname, zid in sorted(self.zones.items())]
                return self._page(listed, params or {})
            return self._ok([{"id": self.zones[name], "name": name}] if name in self.zones else [])
        if path.startswith("/zones/") and path.endswith("/dns_records") and method == "GET":
            query = params or {}
            zone_id = path.split("/")[2]
            found = sorted(
                (r for r in self.records.values()
                 if r.get("zone_id", "z1") == zone_id
                 and ("type" not in query or r["type"] == query["type"])
                 and ("name" not in query or r["name"] == query["name"])),
                key=lambda r: (r["name"], r["type"], r["id"]),
            )
            return self._page(found, query) if "page" in query else self._ok(found)
        if path.startswith("/zones/") and "/dns_records/" in path and method == "GET":
            rid = path.rsplit("/", 1)[1]
            if rid not in self.records:
                return HttpReply(404, {"success": False, "errors": [{"code": 81044, "message": "Record does not exist."}]})
            return self._ok({**self.records[rid], **self.lie_on_read.get(rid, {})})
        body = dict(json_body or {})
        if method == "POST":
            if body["name"] in self.fail_writes:
                return HttpReply(500, {"success": False, "errors": [{"code": 1, "message": "boom"}]})
            if self.no_edit or path.split("/")[2] in self.no_edit_zones:
                return HttpReply(403, {"success": False, "errors": [{"code": 10000, "message": "Authentication error"}]})
            rid = self.add(str(body["name"]), str(body["content"]), rtype=str(body.get("type", "A")),
                           proxied=bool(body.get("proxied")), ttl=int(body["ttl"]),  # type: ignore[call-overload]
                           priority=body.get("priority"), zone=path.split("/")[2])  # type: ignore[arg-type]
            return self._ok(self.records[rid])
        if method == "DELETE":
            rid = path.rsplit("/", 1)[1]
            self.records.pop(rid)
            return self._ok({"id": rid})
        if method == "PATCH":
            rid = path.rsplit("/", 1)[1]
            if rid in self.lie_after_write:
                self.lie_on_read[rid] = self.lie_after_write.pop(rid)
            record = self.records[rid]
            if record["name"] in self.fail_writes:
                return HttpReply(500, {"success": False, "errors": [{"code": 1, "message": "boom"}]})
            record.update(body)
            return self._ok(record)
        raise AssertionError(f"unexpected {method} {path}")


class Fallback:
    """The world: DB, relays, their agent, Cloudflare, DoH, the service."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path

    async def start(self, **settings: Any) -> Fallback:
        self.db = await _db(self.tmp)
        await self.db.conn.execute(
            "INSERT INTO users (telegram_user_id, username, first_name, role, created_at, updated_at) "
            "VALUES (?, 'admin', 'Admin', 'SUPERADMIN', 'now', 'now')", (ADMIN,)
        )
        await self.db.commit()
        self.audit = _Audit()
        self.relays_repo = RelayRepository(self.db)
        self.repo = FailoverRepository(self.db)
        self.client = FakeClient()
        self.client.replies["apply"] = AgentReply(0, {"ok": True, "live_target": MAIN, "resolved": [MAIN]})
        self.client.replies["status"] = self.status_reply()
        values: dict[str, Any] = dict(
            xray_public_host=MAIN, hysteria2_host=MAIN, hysteria2_sni=ZONE, hysteria2_enabled=True,
            subscription_enabled=True, subscription_public_port=2096,
        )
        values.update(settings)
        self.settings = _settings(self.tmp, **values)
        self.catalog = RelayCatalog()
        self.relay_service = RelayService(
            relays=self.relays_repo, users=_Users(), audit=self.audit,  # type: ignore[arg-type]
            clock=ClockProvider(), catalog=self.catalog, settings=self.settings, client=self.client,  # type: ignore[arg-type]
        )
        self.cf = FakeCloudflare()
        self.stale: dict[str, tuple[str, ...]] = {}
        self.doh_calls: list[str] = []
        self.token_file = CloudflareTokenFile(self.tmp / "dns_failover" / "cloudflare_token")
        self.token_file.save(TOKEN)
        self.sleeps: list[float] = []
        self.clock_value = [0.0]

        async def doh(name: str) -> list[DohAnswer]:
            self.doh_calls.append(name)
            if name in self.stale:
                return [DohAnswer("cloudflare", self.stale[name], 60)]
            return [DohAnswer("cloudflare", tuple(sorted(r["content"] for r in self.cf.a(name))), 60)]

        async def sleep(seconds: float) -> None:
            self.sleeps.append(seconds)
            self.clock_value[0] += seconds

        self.records_repo = DnsRecordsRepository(self.db)
        self.dns_service = DnsService(
            repo=self.records_repo, users=_Users(), audit=self.audit, clock=ClockProvider(),  # type: ignore[arg-type]
            token_file=self.token_file, dns=CloudflareDns(self.token_file.load, transport=self.cf, sleep=sleep),
            impact=DnsImpact(settings=self.settings, records=self.records_repo, failover=self.repo,
                             relays=self.relays_repo),
        )
        self.service = FallbackService(
            repo=self.repo, relays_repo=self.relays_repo, relays=self.relay_service, users=_Users(),  # type: ignore[arg-type]
            audit=self.audit, clock=ClockProvider(), settings=self.settings, token_file=self.token_file,  # type: ignore[arg-type]
            dns_service=self.dns_service, doh=doh, sleep=sleep,
            monotonic=lambda: self.clock_value[0], verify_timeout=20.0, verify_interval=5.0,
        )
        return self

    def status_reply(
        self, *, lines: list[str] | None = None, rc: int = 0, live: str = MAIN, target: str = ORIGIN,
        tcp: list[int] | None = None, udp: list[int] | None = None,
    ) -> AgentReply:
        return AgentReply(0, {
            "ok": True, "agent": "1", "live_target": live, "resolved": [live], "target_host": target,
            "tcp": tcp if tcp is not None else [443, 2096], "udp": udp if udp is not None else [443],
            "check": {"rc": rc, "lines": lines if lines is not None else [
                f"vpn-relay-apply: ok: TCP connect {MAIN}:443", f"vpn-relay-apply: ok: TCP connect {MAIN}:2096",
                "vpn-relay-apply: check OK",
            ]},
        })

    async def relay(self, name: str, *, target: str | None = ZONE, host: str | None = None, ssh: str = SPARE,
                    source: str | None = None, enabled: bool = True, location: str | None = None) -> Relay:
        agent = None if target is None else RelayAgent(
            ssh_host=ssh, ssh_port=22, host_key="ssh-ed25519 AAAA", target_host=target, tcp_ports=(443,),
            udp_ports=(443,), agent_version="1", paired_at=NOW,
        )
        if source is None:
            source = f"{ssh}/32"
        relay = await self.relays_repo.create(
            name=name, label=name, host=host or f"{name}.{ZONE}", source_ips=validators.parse_ipv4_networks("s", source),
            now=NOW, enabled=enabled, agent=agent,
        )
        if location is None:
            return relay
        await self.relays_repo.set_location(relay.id, location, now=NOW, updated_by=None)
        await self.relay_service.refresh_catalog()
        return await self.get(relay.id)

    async def get(self, relay_id: int) -> Relay:
        relay = await self.relays_repo.get_by_id(relay_id)
        assert relay is not None
        return relay

    async def spare(self, name: str = "he1", ssh: str = SPARE) -> Relay:
        """A relay abroad that can be the spare server: the origin is set, the relay forwards
        the VPN ports to it (services/relay_failover.py keeps the real ones so)."""
        relay = await self.relay(name, ssh=ssh, location="external")
        await self.relays_repo.update_agent_forward(relay.id, target_host=ORIGIN, tcp_ports=(443, 2096), udp_ports=(443,))
        if await self.service.origin() is None:
            await self.service.prepare_origin(ADMIN, ORIGIN)
        return await self.get(relay.id)

    async def close(self) -> None:
        forget_secret(TOKEN)
        await self.db.close()


@pytest.fixture
async def fb(tmp_path: Path) -> Any:
    world = await Fallback(tmp_path).start()
    yield world
    await world.close()


# ── the origin ────────────────────────────────────────────────────────────────


async def test_the_origin_is_created_checked_and_never_duplicated(fb: Fallback) -> None:
    stages = StageLog()
    origin = await fb.service.prepare_origin(ADMIN, ORIGIN, on_stage=stages)
    assert stages.keys == ["dns", "verify"]
    assert (origin.name, origin.main_ipv4, origin.created_record) == (ORIGIN, MAIN, True)
    [record] = fb.cf.a(ORIGIN)
    assert (record["content"], record["proxied"], record["ttl"]) == (MAIN, False, 60)
    assert await fb.service.origin() == ORIGIN and "failover_origin_set" in fb.audit.actions()
    assert fb.client.calls == [], "no relay is touched here"
    again = await fb.service.prepare_origin(ADMIN, f"{ORIGIN}.".upper())
    assert again.created_record is False and len(fb.cf.a(ORIGIN)) == 1


async def test_an_existing_origin_record_is_corrected_not_duplicated(fb: Fallback) -> None:
    fb.cf.add(ORIGIN, "192.0.2.77", proxied=True)
    await fb.service.prepare_origin(ADMIN, ORIGIN)
    [origin] = fb.cf.a(ORIGIN)
    assert (origin["content"], origin["proxied"], origin["ttl"]) == (MAIN, False, 60)


@pytest.mark.parametrize(("case", "key"), [
    ("in_set", "fb_err_origin_in_set"), ("relay_host", "fb_err_origin_is_relay_host"), ("bad_name", "fb_err_bad_name"),
    ("not_resolving", "fb_err_origin_not_resolving"), ("no_main", "fb_err_no_main_ipv4"), ("mode_on", "fb_err_mode_on"),
])
async def test_a_refused_origin_is_not_kept(fb: Fallback, tmp_path: Path, case: str, key: str) -> None:
    relay = await fb.relay("he1", location="external")
    name = {"relay_host": relay.host, "bad_name": "203.0.113.1"}.get(case, ORIGIN)
    if case == "in_set":
        await fb.repo.add_name(ORIGIN, now=NOW, created_by=None)
    elif case == "not_resolving":
        fb.stale[ORIGIN] = ()
    elif case == "no_main":
        await fb.close()
        fb.__dict__.update((await Fallback(tmp_path / "x").start(
            xray_public_host="vpn.example.com", hysteria2_host="vpn.example.com")).__dict__)
    elif case == "mode_on":
        await fb.repo.begin_switch(relay.id, now=NOW)
    with pytest.raises(InvalidOperation) as info:
        await fb.service.prepare_origin(ADMIN, name)
    assert info.value.key == key and await fb.service.origin() is None


# ── which relay is the spare ──────────────────────────────────────────────────


async def test_the_spare_is_the_first_external_relay_by_the_admins_order(fb: Fallback) -> None:
    he1 = await fb.spare()
    he2 = await fb.spare("he2", ssh=SPARE2)
    await fb.relay("ru1", ssh=RU, location="internal")
    await fb.relay("unknown", ssh="192.0.2.8")
    await fb.relay("off", ssh="192.0.2.9", location="external", enabled=False)
    await fb.relay("manual", target=None, ssh="192.0.2.10", location="external")
    assert [r.name for r in await fb.service.spares()] == ["he1", "he2"], "abroad, enabled, with an agent"
    await fb.repo.set_setting(META_RELAY_FAILOVER, FailoverSettings(order=(he2.id, he1.id)).dump())
    assert [r.name for r in await fb.service.spares()] == ["he2", "he1"]
    # The one in use is not left for a better one while it serves.
    await fb.repo.begin_switch(he1.id, now=NOW)
    assert [r.name for r in await fb.service.spares()] == ["he1", "he2"]
    assert (await fb.service.spare()).id == he1.id  # type: ignore[union-attr]


async def test_a_spare_that_fails_the_preflight_is_passed_over(fb: Fallback) -> None:
    await _ready(fb)
    await fb.spare("he2", ssh=SPARE2)
    good = fb.client.call

    async def call(host: str, *args: Any, **kwargs: Any) -> AgentReply:
        if host == SPARE:
            raise RelaySshError("timed out", key="relay_ssh_timeout")
        return await good(host, *args, **kwargs)

    fb.client.call = call  # type: ignore[method-assign]
    report = await fb.service.enable(ADMIN)
    assert report.complete and report.spare is not None and report.spare.name == "he2"
    assert {r["content"] for name in (ZONE, RELAY_NAME) for r in fb.cf.a(name)} == {SPARE2}
    assert report.preflight is not None
    warned = {item.key for item in report.preflight.items if item.warning and not item.ok}
    assert {"fb_pf_spare_refused", "fb_pf_agent_failed"} <= warned, "why the first one was passed over is shown"


async def test_the_relay_the_names_point_at_cannot_be_deleted_or_detached(fb: Fallback) -> None:
    spare = await _ready(fb)
    await fb.service.enable(ADMIN)
    fb.client.calls.clear()
    for call in (
        fb.relay_service.delete(ADMIN, spare.id, with_keys=False),
        fb.relay_service.delete(ADMIN, spare.id, with_keys=True, relay_side=False),
        fb.relay_service.detach_agent(ADMIN, spare.id, uninstall=True),
    ):
        with pytest.raises(InvalidOperation) as info:
            await call
        assert info.value.key == "relay_carries_names"
    assert fb.client.calls == [], "nothing reached its agent"
    # A return that did not finish: the mode is off, but a record still points at it.
    fb.cf.fail_writes.add(RELAY_NAME)
    report = await fb.service.disable(ADMIN)
    assert not report.complete and await fb.repo.mode_on() is False
    with pytest.raises(InvalidOperation):
        await fb.relay_service.detach_agent(ADMIN, spare.id, uninstall=True)
    fb.cf.fail_writes.clear()
    assert (await fb.service.repeat(ADMIN)).complete
    fb.client.replies["uninstall"] = AgentReply(0, {"ok": True})
    await fb.relay_service.detach_agent(ADMIN, spare.id, uninstall=True)


async def test_only_a_superadmin(fb: Fallback) -> None:
    for call in (
        fb.service.overview(MODERATOR), fb.service.prepare_origin(MODERATOR, ORIGIN),
        fb.service.enable(MODERATOR), fb.service.disable(MODERATOR), fb.service.add_name(MODERATOR, ZONE),
        fb.service.set_token(MODERATOR, TOKEN), fb.service.preflight(MODERATOR),
    ):
        with pytest.raises(AccessDenied):
            await call
    assert fb.cf.calls == [] and fb.client.calls == []


# ── the failover set ──────────────────────────────────────────────────────────


async def test_names_never_include_the_origin_or_an_external_relays_host(fb: Fallback) -> None:
    spare = await fb.spare()
    for value in (ORIGIN, spare.host):
        with pytest.raises(InvalidOperation):
            await fb.service.add_name(ADMIN, value)
    with pytest.raises(InvalidOperation):
        await fb.service.add_name(ADMIN, "198.51.100.1")
    added = await fb.service.add_name(ADMIN, "Example.NET.")
    assert added.name == ZONE
    with pytest.raises(InvalidOperation):
        await fb.service.add_name(ADMIN, ZONE)
    assert [n.name for n in await fb.repo.list_names()] == [ZONE]
    assert "failover_name_added" in fb.audit.actions()


async def test_candidates_are_the_sni_and_the_targets_of_relays_not_abroad(fb: Fallback) -> None:
    await fb.relay("ru1", target="relay-target.example.net", ssh=RU, location="internal")
    await fb.relay("manual", target=None, ssh="198.51.100.8")
    await fb.spare()
    assert await fb.service.candidates(ADMIN) == [ZONE, "relay-target.example.net"]
    await fb.service.add_name(ADMIN, ZONE)
    assert await fb.service.candidates(ADMIN) == ["relay-target.example.net"]


async def test_a_name_pointing_at_a_spare_cannot_be_removed(fb: Fallback) -> None:
    added = await fb.service.add_name(ADMIN, ZONE)
    await fb.repo.record_applied(added.id, applied="failover", ipv4=SPARE, now=NOW)
    with pytest.raises(InvalidOperation):
        await fb.service.remove_name(ADMIN, added.id)
    await fb.repo.record_applied(added.id, applied="normal", ipv4=MAIN, now=NOW)
    assert (await fb.service.remove_name(ADMIN, added.id)).name == ZONE
    with pytest.raises(Exception, match="имени нет"):
        await fb.service.remove_name(ADMIN, added.id)


# ── the switch ────────────────────────────────────────────────────────────────


async def _ready(fb: Fallback) -> Relay:
    """A spare, two names pointing at the main server, a relay in Russia on the origin."""
    spare = await fb.spare()
    fb.cf.add(ZONE, MAIN)
    fb.cf.add(RELAY_NAME, MAIN, ttl=1)
    await fb.service.add_name(ADMIN, ZONE)
    await fb.service.add_name(ADMIN, RELAY_NAME)
    await fb.relay("ru1", target=ORIGIN, ssh=RU, location="internal")
    fb.client.calls.clear()
    fb.cf.calls.clear()
    return spare


async def test_enable_switches_every_name_to_the_spare_and_disable_switches_back(fb: Fallback) -> None:
    spare = await _ready(fb)
    report = await fb.service.enable(ADMIN)
    assert report.preflight is not None and report.preflight.passed, report.preflight
    assert report.complete and report.started
    assert [(r.name, r.ok, r.propagated) for r in report.results] == [(ZONE, True, True), (RELAY_NAME, True, True)]
    for name in (ZONE, RELAY_NAME):
        [record] = fb.cf.a(name)
        assert (record["content"], record["proxied"], record["ttl"]) == (SPARE, False, 60)
    assert [c["request"] for c in fb.client.calls] == ["status"], "the preflight asks the spare's agent, once"
    overview = await fb.service.overview(ADMIN)
    assert overview.spare is not None and overview.spare.id == spare.id
    assert (overview.state, overview.spare_ipv4, overview.origin, overview.switching) == ("on", SPARE, ORIGIN, False)
    # Health: main is not expected to reach a relay in Russia now; the spare and a relay whose
    # place is not known that forwards elsewhere are judged as ever.
    ru1 = await fb.relays_repo.get_by_name("ru1")
    other = await fb.relay("de1", target="elsewhere.example.org", ssh="192.0.2.5")
    assert ru1 is not None and fb.service.behind_hub(ru1)
    assert not fb.service.behind_hub(spare) and not fb.service.behind_hub(other)
    details = json.dumps([row["details"] for row in fb.audit.rows if row["action"] == "failover_enabled"])
    assert SPARE in details and TOKEN not in details

    back = await fb.service.disable(ADMIN)
    assert back.preflight is None and back.complete
    assert {r["content"] for name in (ZONE, RELAY_NAME) for r in fb.cf.a(name)} == {MAIN}
    assert (await fb.service.overview(ADMIN)).state == "off"
    assert ru1 is not None and not fb.service.behind_hub(ru1)
    assert fb.audit.actions()[-1] == "failover_disabled"


async def test_a_failed_preflight_touches_no_record_and_keeps_the_mode(fb: Fallback) -> None:
    await _ready(fb)
    fb.cf.records[next(iter(r["id"] for r in fb.cf.a(ZONE)))]["proxied"] = True
    fb.client.replies["status"] = fb.status_reply(lines=[f"ok: TCP connect {MAIN}:443", f"FAIL: TCP connect {MAIN}:2096"], rc=13)
    report = await fb.service.enable(ADMIN)
    assert report.preflight is not None and not report.started and not report.complete
    failed = {item.key for item in report.preflight.failures}
    assert {"fb_pf_reach", "fb_pf_record_proxied"} <= failed
    assert not [c for c in fb.cf.calls if c[0] in ("POST", "PATCH")]
    assert await fb.repo.mode_on() is False
    assert "failover_preflight_failed" in fb.audit.actions()


@pytest.mark.parametrize("breakage", ["loop_live", "origin_public", "origin_in_set", "token", "foreign", "count",
                                      "agent", "forward", "no_spare", "upstream_by_hand", "ip_forward",
                                      "udp_by_hand"])
async def test_every_preflight_blocker(fb: Fallback, breakage: str) -> None:
    spare = await _ready(fb)
    expected = {
        "loop_live": "fb_pf_loop", "origin_public": "fb_pf_loop", "origin_in_set": "fb_pf_loop",
        "token": "fb_pf_token", "foreign": "fb_pf_record_foreign", "count": "fb_pf_record_count",
        "agent": "fb_pf_agent_failed", "forward": "fb_pf_forward", "no_spare": "fb_pf_no_spare",
        "upstream_by_hand": "fb_pf_loop", "ip_forward": "fb_pf_reach", "udp_by_hand": "fb_pf_forward",
    }[breakage]
    if breakage == "loop_live":
        fb.client.replies["status"] = fb.status_reply(live=SPARE)
    elif breakage == "origin_public":
        fb.stale[ORIGIN] = (SPARE,)
    elif breakage == "origin_in_set":
        await fb.db.conn.execute("INSERT INTO failover_names (name, created_at) VALUES (?, ?)", (ORIGIN, NOW))
        await fb.db.commit()
    elif breakage == "token":
        fb.cf.token_status = "disabled"
    elif breakage == "foreign":
        fb.cf.records[fb.cf.a(ZONE)[0]["id"]]["content"] = "192.0.2.200"
    elif breakage == "count":
        fb.cf.add(ZONE, MAIN)
    elif breakage == "agent":
        fb.client.replies["status"] = AgentReply(255, {})
    elif breakage == "forward":
        fb.client.replies["status"] = fb.status_reply(tcp=[443])
    elif breakage == "no_spare":
        await fb.relays_repo.update(spare.id, {"enabled": False}, now=NOW, updated_by=None)
    elif breakage == "upstream_by_hand":
        # Re-pointed on the relay by hand to a failover name: it resolves to main
        # today, so every address agrees — only the reported NAME tells.
        fb.client.replies["status"] = fb.status_reply(target=ZONE)
    elif breakage == "udp_by_hand":
        # The relay's .env changed by hand: its own check passes (it compares with
        # that .env and probes TCP only); only the fresh status shows UDP is gone.
        fb.client.replies["status"] = fb.status_reply(udp=[8443])
    elif breakage == "ip_forward":
        # The check's FIRST failure is the input filter's (rc 16), but forwarding is
        # off too: the relay would accept the names and forward nothing.
        fb.client.replies["status"] = fb.status_reply(rc=16, lines=[
            "FAIL: table inet vpnrelay_input is absent although RELAY_INPUT_FILTER=on",
            "FAIL: net.ipv4.ip_forward = 0, expected 1",
            f"ok: TCP connect {MAIN}:443", f"ok: TCP connect {MAIN}:2096",
        ])
    preflight = await fb.service.preflight(ADMIN)
    assert not preflight.passed
    assert expected in {item.key for item in preflight.failures}, preflight
    assert not [c for c in fb.cf.calls if c[0] in ("POST", "PATCH")]


async def test_an_aaaa_record_is_a_warning_not_a_blocker(fb: Fallback) -> None:
    await _ready(fb)
    fb.cf.add(ZONE, "2001:db8::1", rtype="AAAA")
    preflight = await fb.service.preflight(ADMIN)
    assert preflight.passed
    assert [item.key for item in preflight.items if item.warning] == ["fb_pf_record_aaaa"]


async def test_a_partial_switch_is_visible_per_name_and_the_repeat_finishes_it(fb: Fallback) -> None:
    await _ready(fb)
    fb.cf.fail_writes.add(RELAY_NAME)
    report = await fb.service.enable(ADMIN)
    assert report.started and not report.complete and report.failed_names == (RELAY_NAME,)
    overview = await fb.service.overview(ADMIN)
    assert overview.state == "partial" and [n.name for n in overview.pending] == [RELAY_NAME]
    failed = [n for n in overview.names if n.name == RELAY_NAME][0]
    assert failed.applied is None and "boom" in (failed.last_error or "")
    fb.cf.fail_writes.clear()
    again = await fb.service.repeat(ADMIN)
    assert again.complete and (await fb.service.overview(ADMIN)).state == "on"
    # The repeat did not rewrite the name that was already right: only the failed
    # record was patched again.
    patched = [c[1].rsplit("/", 1)[1] for c in fb.cf.calls if c[0] == "PATCH"]
    zone_id = fb.cf.a(ZONE)[0]["id"]
    relay_id = fb.cf.a(RELAY_NAME)[0]["id"]
    assert patched == [zone_id, relay_id, relay_id]


async def test_the_switch_waits_for_resolvers_then_reports_what_they_say(fb: Fallback) -> None:
    await _ready(fb)
    fb.stale[RELAY_NAME] = (MAIN,)
    report = await fb.service.enable(ADMIN)
    assert report.complete, "the records are written: a slow resolver is a report, not a failure"
    assert [(r.name, r.propagated) for r in report.results] == [(ZONE, True), (RELAY_NAME, False)]
    assert fb.sleeps == [5.0, 5.0, 5.0, 5.0]


async def test_disable_needs_only_the_token(fb: Fallback) -> None:
    await _ready(fb)
    spare = (await fb.service.enable(ADMIN)).spare
    assert spare is not None
    await fb.relays_repo.update(spare.id, {"enabled": False}, now=NOW, updated_by=None)
    fb.client.replies["status"] = AgentReply(255, {})
    assert (await fb.service.disable(ADMIN)).complete
    fb.token_file.delete()
    with pytest.raises(InvalidOperation):
        await fb.service.disable(ADMIN)


async def test_switching_an_empty_set_is_refused(fb: Fallback) -> None:
    with pytest.raises(InvalidOperation):
        await fb.service.enable(ADMIN)


# ── the token ─────────────────────────────────────────────────────────────────


async def test_the_token_is_checked_before_it_is_stored_and_never_audited(fb: Fallback) -> None:
    fb.token_file.delete()
    fb.cf.token_status = "disabled"
    with pytest.raises(InvalidOperation):
        await fb.service.set_token(ADMIN, TOKEN)
    assert not fb.token_file.exists()
    fb.cf.reject_token = True
    with pytest.raises(InvalidOperation):
        await fb.service.set_token(ADMIN, TOKEN)
    with pytest.raises(InvalidOperation):
        await fb.service.set_token(ADMIN, "not a token")
    fb.cf.reject_token = False
    fb.cf.token_status = "active"
    assert await fb.service.set_token(ADMIN, f"  {TOKEN}\n") == "active"
    assert fb.token_file.load() == TOKEN
    overview = await fb.service.overview(ADMIN)
    assert overview.token_set and overview.token_fingerprint and overview.token_fingerprint not in TOKEN
    assert await fb.service.delete_token(ADMIN) is True
    assert await fb.service.delete_token(ADMIN) is False
    assert TOKEN not in json.dumps([row["details"] for row in fb.audit.rows], default=str)
    assert {"failover_token_set", "failover_token_deleted", "failover_token_rejected"} <= set(fb.audit.actions())


# ── settings ──────────────────────────────────────────────────────────────────


async def test_addresses_are_derived_and_can_be_overridden(fb: Fallback) -> None:
    assert await fb.service.main_ipv4() == MAIN
    with pytest.raises(InvalidOperation) as info:
        await fb.service.set_address(ADMIN, "spare", "8.8.4.4")
    assert info.value.key == "fb_err_no_spare", "there is no relay it could be about"
    he1 = await fb.relay("he1", host="hub.example.org", ssh="hub-ssh.example.org", source="203.0.113.10/32", location="external")
    he2 = await fb.relay("he2", ssh=SPARE2, location="external")
    assert await fb.service.spare_ipv4(he1) == "203.0.113.10"
    await fb.service.set_address(ADMIN, "spare", "8.8.4.4")
    assert (await fb.service.spare_ipv4(he1), await fb.service.spare_ipv4(he2)) == ("8.8.4.4", SPARE2), "of that relay alone"
    assert await fb.service.spare_addresses() == {"8.8.4.4", SPARE2}
    await fb.service.set_address(ADMIN, "spare", "-")
    assert await fb.service.spare_ipv4(he1) == "203.0.113.10"
    with pytest.raises(InvalidOperation):
        await fb.service.set_address(ADMIN, "main", "10.0.0.1")
    with pytest.raises(InvalidOperation):
        await fb.service.set_address(ADMIN, "main", "nonsense")
    await fb.repo.begin_switch(he1.id, now=NOW)
    with pytest.raises(InvalidOperation):
        await fb.service.set_address(ADMIN, "main", "8.8.8.8")
    assert await fb.service.spare_ipv4(None) is None


async def test_the_direct_host_moves_new_direct_links_and_counts_the_old_ones(fb: Fallback) -> None:
    fb.cf.add(ZONE, MAIN)
    fb.stale["elsewhere.example.net"] = ("192.0.2.200",)
    with pytest.raises(InvalidOperation):
        await fb.service.set_direct_host(ADMIN, "elsewhere.example.net")
    with pytest.raises(InvalidOperation):
        await fb.service.set_direct_host(ADMIN, "198.51.100.1")
    assert await fb.service.set_direct_host(ADMIN, ZONE) == ZONE
    assert fb.catalog.snapshot.direct_host == ZONE
    assert relay_link_host(fb.catalog.snapshot, None, direct_host=MAIN) == ZONE
    overview = await fb.service.overview(ADMIN)
    assert overview.direct_host == ZONE and (overview.direct_keys, overview.direct_people) == (0, 0)
    assert await fb.service.set_direct_host(ADMIN, "-") is None
    assert fb.catalog.snapshot.direct_host is None
    assert relay_link_host(fb.catalog.snapshot, None, direct_host=MAIN) == MAIN
    assert "failover_direct_host_changed" in fb.audit.actions()


async def test_the_subscription_header_switch(fb: Fallback) -> None:
    assert (await fb.service.overview(ADMIN)).sub_fallback_url is False
    await fb.service.set_sub_fallback_url(ADMIN, True)
    assert (await fb.service.overview(ADMIN)).sub_fallback_url is True
    assert fb.service.suggest_origin() == ORIGIN
    assert fb.service.vpn_ports() == ((443, 2096), (443,))
    fb.service.settings = replace(fb.settings, subscription_enabled=False)
    assert fb.service.vpn_ports() == ((443,), (443,)), "its port stays in .env, nobody listens on it"


async def test_single_direct_keys_are_counted_without_bundle_children(fb: Fallback) -> None:
    async def key(kid: int, *, key_type: str = "xray", relay: str | None = None, bundle: int | None = None,
                  status: str = "active", created: str = "2026-01-01T00:00:00+00:00", owner: int = ADMIN) -> None:
        await fb.db.conn.execute(
            "INSERT INTO vpn_keys (id, owner_user_id, key_type, status, created_by, created_at, updated_at, "
            "payload_json, public_payload_json, relay, bundle_id) VALUES (?, ?, ?, ?, ?, ?, ?, '{}', '{}', ?, ?)",
            (kid, owner, key_type, status, ADMIN, created, created, relay, bundle),
        )

    await fb.db.conn.execute(
        "INSERT INTO key_bundles (id, user_id, label, status, token, created_at, updated_at) "
        "VALUES (1, ?, 'b', 'active', 'tok', 'now', 'now')", (ADMIN,)
    )
    await key(1)
    await key(2, key_type="hysteria2", created="2026-12-01T00:00:00+00:00")
    await key(3, relay="ru1")
    await key(4, bundle=1)
    await key(5, status="revoked")
    await key(6, key_type="awg")
    await fb.db.conn.execute(
        "INSERT INTO users (telegram_user_id, first_name, role, created_at, updated_at) VALUES (77, 'B', 'APPROVED_USER', 'now', 'now')")
    await key(7, owner=77)
    await fb.db.commit()
    assert await fb.repo.single_direct_keys() == (3, 2), "the keys, and the people who hold them"
    assert await fb.repo.single_direct_keys(issued_before="2026-06-01T00:00:00+00:00") == (2, 2)


# ── pure helpers ──────────────────────────────────────────────────────────────


def test_check_reaches_accepts_16_to_18_only_when_every_failure_is_the_input_filters() -> None:
    ok_tcp = [f"ok: TCP connect {MAIN}:443"]
    only_filter = {"check": {"rc": 18, "lines": [
        "FAIL: port 8080/tcp listens on 0.0.0.0 but is not in RELAY_INPUT_EXTRA_TCP (listening but filtered)",
        *ok_tcp,
    ]}}
    assert check_reaches(only_filter, MAIN, (443,)) == (True, [])
    forward_off = {"check": {"rc": 17, "lines": [
        "FAIL: table inet vpnrelay_input differs from the one rendered",
        "FAIL: net.ipv4.ip_forward = 0, expected 1", *ok_tcp,
    ]}}
    assert check_reaches(forward_off, MAIN, (443,))[0] is False


def test_check_reaches_reads_the_agents_check_lines() -> None:
    good = {"check": {"rc": 17, "lines": [f"ok: TCP connect {MAIN}:443", f"ok: TCP connect {MAIN}:2096"]}}
    assert check_reaches(good, MAIN, (443, 2096)) == (True, [])
    assert check_reaches(good, SPARE, (443,)) == (False, [443])
    bad = {"check": {"rc": 13, "lines": [f"ok: TCP connect {MAIN}:443", f"FAIL: TCP connect {MAIN}:2096 failed"]}}
    assert check_reaches(bad, MAIN, (443, 2096)) == (False, [2096])
    assert check_reaches({"check": {"rc": 11, "lines": good["check"]["lines"]}}, MAIN, (443,))[0] is False
    assert check_reaches({}, MAIN, (443,)) == (False, [443])


def test_name_settled() -> None:
    from models.dto import FailoverName

    def name(applied: str | None, error: str | None = None) -> FailoverName:
        return FailoverName(1, ZONE, applied, None, None, error, NOW, None)

    assert name_settled(name(None), mode_on=False) and name_settled(name("normal"), mode_on=False)
    assert not name_settled(name("failover"), mode_on=False)
    assert name_settled(name("failover"), mode_on=True) and not name_settled(name(None), mode_on=True)
    assert not name_settled(name("failover"), True, SPARE), "written for another spare, or by an older bot"
    assert not name_settled(name("normal", "boom"), mode_on=False)


# ── health: a relay main is not expected to reach, no alert storm ──────────────────────────────────────────


async def test_health_marks_a_relay_out_of_mains_reach_without_an_alert() -> None:
    ru1 = Relay(
        id=1, name="ru1", label="ru1", host=RELAY_NAME,
        source_ips=validators.parse_ipv4_networks("s", "198.51.100.7/32"), enabled=True,
        note=None, created_at=NOW, updated_at=NOW, created_by=None, updated_by=None,
        agent=RelayAgent(ssh_host="198.51.100.7", ssh_port=22, host_key="k", target_host=ZONE, tcp_ports=(443,),
                         udp_ports=(443,), agent_version="1", paired_at=NOW),
    )
    traffic = [False]
    agent_calls: list[str] = []
    sent: list[str] = []
    now = [0.0]

    async def probe(host: str, port: int, sni: str) -> bool:
        return traffic[0]

    async def agent_probe(relay: Relay) -> AgentCheck:
        agent_calls.append(relay.name)
        return AgentCheck(ok=True)

    async def load() -> list[Relay]:
        return [ru1]

    class _Bot:
        async def send_message(self, chat_id: int, text: str, reply_markup: object = None) -> None:
            sent.append(text)

    supervisor = RelayHealthSupervisor(
        load_relays=load, port=443, sni="example.com", admin_ids=frozenset({1}), window=10.0, probe=probe,
        clock=lambda: now[0], agent_probe=agent_probe, bot=_Bot(),  # type: ignore[arg-type]
    )
    behind = [True]
    supervisor.behind_hub = lambda relay: behind[0]
    for step in range(4):
        now[0] = step * 10.0
        await supervisor.check_once()
    assert supervisor.level(ru1.id) == LEVEL_HUB
    assert supervisor.last_probe(ru1.id).level == LEVEL_HUB  # type: ignore[union-attr]
    assert supervisor.reason(supervisor.last_probe(ru1.id)) == t("relay_reason_behind_hub")  # type: ignore[arg-type]
    # Its agent is still asked: the relay service routes the call through an external relay.
    assert agent_calls == ["ru1"] * 4
    assert sent == [], "no alert while the names are at a spare"
    # The mode is switched off and the relay is reachable again: back to ok, silently.
    behind[0] = False
    traffic[0] = True
    for step in range(4, 8):
        now[0] = step * 10.0
        await supervisor.check_once()
    assert supervisor.level(ru1.id) == LEVEL_OK and sent == [] and agent_calls
    # Off and unreachable: an ordinary «down», alerted as before.  (From one straight to the
    # other is covered by the test below.)
    traffic[0] = False
    for step in range(8, 12):
        now[0] = step * 10.0
        await supervisor.check_once()
    assert len(sent) == 1 and "🔴" in sent[0]


async def test_an_unreachable_relay_is_told_about_once_the_names_are_back() -> None:
    """The names are at main again and the relay did not come back: NOT silent."""
    relay = Relay(
        id=1, name="ru1", label="ru1", host=RELAY_NAME,
        source_ips=validators.parse_ipv4_networks("s", "198.51.100.7/32"), enabled=True,
        note=None, created_at=NOW, updated_at=NOW, created_by=None, updated_by=None,
    )
    sent: list[str] = []
    now = [0.0]

    async def probe(host: str, port: int, sni: str) -> bool:
        return False

    async def load() -> list[Relay]:
        return [relay]

    class _Bot:
        async def send_message(self, chat_id: int, text: str, reply_markup: object = None) -> None:
            sent.append(text)

    supervisor = RelayHealthSupervisor(
        load_relays=load, port=443, sni="example.com", admin_ids=frozenset({1}), window=10.0, probe=probe,
        clock=lambda: now[0], bot=_Bot(),  # type: ignore[arg-type]
    )
    behind = [True]
    supervisor.behind_hub = lambda r: behind[0]
    for step in range(3):
        now[0] = step * 10.0
        await supervisor.check_once()
    assert supervisor.level(relay.id) == LEVEL_HUB and sent == []
    behind[0] = False
    for step in range(3, 6):
        now[0] = step * 10.0
        await supervisor.check_once()
    assert supervisor.level(relay.id) == "down"
    assert len(sent) == 1 and "🔴" in sent[0]
