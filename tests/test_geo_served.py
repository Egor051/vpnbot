"""The geo files under the subscription's own address, through the real endpoint (docs/geo-files.md)."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import ssl
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from stage_log import StageLog
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from geo_fakes import OLD, originals, write_original
from test_subscription_server import _add_relay, _Harness, _seed

from adapters.https_probe import fetch
from models.dto import Relay
from repositories.failover import FailoverRepository
from repositories.routing_profiles import RoutingRepository
from services import geo_admin as ga
from services import routing_profiles as rp
from services.geo_files import FILE_NAMES, GEO_KINDS, GEOIP, GEOSITE, build, categories
from services.geo_serving import MANIFEST, SERVED, ServedFile, Serving, write_serving
from services.relay import RelaySnapshot
from subscription_server import server as endpoint
from subscription_server.config import load_config
from subscription_server.geo import CHECK_USER_AGENT, DownloadCounter, GeoShelf, counter_from_env
from subscription_server.server import build_app
from subscription_server.store import ReadOnlyBundleStore
from utils.geo_downloads import last_day, read_downloads

SECRET = "abcdefghijklmnopqrstuv"
HAPP = {"User-Agent": "Happ/3.1.0"}


def _stand(root: Path, *, on: bool = True, extra: str = "") -> Serving:
    """Files as the bot builds them, and the note that says what stands."""
    source = root / "originals" / OLD
    if not source.exists():
        write_original(source, originals())
        (root / SERVED).mkdir()
    files = {}
    for kind, wanted in ((GEOIP, ("ru", "private")), (GEOSITE, ("category-ru", "private", "category-ntp"))):
        path = source / FILE_NAMES[kind]
        made = build(root / SERVED, kind, path, [span for code, span in categories(path).items() if code in wanted],
                     {"my-extra": [extra]} if extra and kind == GEOSITE else {})
        files[kind] = ServedFile(made.name, made.size, made.sha256, made.categories)
    serving = Serving(on, SECRET, 1_700_000_000, OLD, 1, files)
    write_serving(root, serving)
    return serving


class _Env:
    def __init__(self, harness: _Harness, client: TestClient[Any, Any], root: Path, counter: DownloadCounter) -> None:
        self.harness, self.client, self.root, self.counter = harness, client, root, counter

    async def get(self, path: str, method: str = "GET", **headers: str) -> SimpleNamespace:
        response = await self.client.request(method, path, headers={k.replace("_", "-"): v for k, v in headers.items()})
        return SimpleNamespace(status=response.status, body=await response.read(), headers=response.headers)

    async def profile(self, host: str | None = None) -> dict[str, Any]:
        """What Happ is told, coming to *host*."""
        response = await self.client.get(f"/sub/{self.harness.token}", headers=HAPP | ({"Host": host} if host else {}))
        value = response.headers["routing"].removeprefix("happ://routing/onadd/")
        return dict(json.loads(base64.b64decode(value)))


@pytest_asyncio.fixture
async def env(tmp_path: Path) -> AsyncIterator[_Env]:
    harness = await _seed(tmp_path)
    store = ReadOnlyBundleStore(harness.db.path)
    await store.connect()
    config = load_config(harness.settings)
    config = replace(config, settings=replace(harness.settings, hysteria2_sni="sub.example.net", subscription_public_port=8443))
    root, counter = tmp_path / "geo", DownloadCounter(tmp_path / "geo.json")
    root.mkdir()
    app = build_app(store, config, geo=GeoShelf(root), geo_counter=counter)

    @web.middleware
    async def _peer(request: web.Request, handler: Any) -> web.StreamResponse:
        peer = request.headers.get("X-Test-Peer")
        return await handler(request.clone(remote=peer) if peer else request)  # type: ignore[no-any-return]

    app.middlewares.append(_peer)
    client: TestClient[Any, Any] = TestClient(TestServer(app))
    await client.start_server()
    await RoutingRepository(harness.db).save_settings(rp.RoutingSettings(on=True, started_at=1, default=1))
    try:
        yield _Env(harness, client, root, counter)
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


# ── the profile ──────────────────────────────────────────────────────────────


async def test_a_profile_names_our_files_at_a_host_of_ours(env: _Env) -> None:
    assert await env.profile() == dict(rp.STARTER), "no files: GitHub's, as before"
    _stand(env.root)
    ours = await env.profile()
    assert ours["Geoipurl"] == f"https://sub.example.net:8443/geo/{SECRET}/geoip.dat" and ours["LastUpdated"] == "1700000000"
    # Through a relay the client reaches the relay: its name, once the certificate covers it.
    await _add_relay(env.harness)
    through = "https://ru1.example.net:8443/geo/"
    assert not (await env.profile("ru1.example.net:8443"))["Geoipurl"].startswith(through), "nothing known of the certificate"
    await FailoverRepository(env.harness.db).set_cert_names(("sub.example.net", "*.example.net"))
    assert (await env.profile("RU1.example.net:8443"))["Geoipurl"].startswith(through)
    for junk in ("evil.example.net", "evil.example.org:8443", "[::1]:8443", "ru1.example.net.evil.example.org"):
        assert (await env.profile(junk))["Geoipurl"] == ours["Geoipurl"], junk


async def test_switched_off_or_gone_the_links_are_githubs(env: _Env) -> None:
    serving = _stand(env.root, on=False)
    assert (await env.profile())["Geoipurl"] == rp.STARTER["Geoipurl"]
    assert (await env.get(f"/geo/{SECRET}/geoip.dat")).status == 200, "an app that has the address still gets it"
    serving = _stand(env.root)
    (env.root / SERVED / serving.files[GEOIP].name).unlink()
    (env.root / MANIFEST).touch()
    assert (await env.profile())["Geoipurl"] == rp.STARTER["Geoipurl"]


# ── the files ────────────────────────────────────────────────────────────────


async def test_the_files_and_their_digests(env: _Env) -> None:
    serving = _stand(env.root)
    for kind, name in FILE_NAMES.items():
        got = await env.get(f"/geo/{SECRET}/{name}")
        assert (got.status, len(got.body), hashlib.sha256(got.body).hexdigest()) == (200, serving.files[kind].size, serving.files[kind].sha256)
        assert "Server" not in got.headers
        again = await env.get(f"/geo/{SECRET}/{name}", If_None_Match=got.headers["ETag"])
        assert (again.status, again.body) == (304, b"")
        digest = await env.get(f"/geo/{SECRET}/{name}.sha256")
        assert (digest.status, digest.body.decode()) == (200, serving.files[kind].sha256)
        part = await env.get(f"/geo/{SECRET}/{name}", Range="bytes=5-9")
        assert (part.status, part.body) == (206, got.body[5:10])
    etag = got.headers["ETag"]
    _stand(env.root, extra="domain:new.test")
    changed = await env.get(f"/geo/{SECRET}/geosite.dat", If_None_Match=etag)
    assert changed.status == 200 and b"new.test" in changed.body, "the new build, at once"


async def test_anything_else_is_the_same_empty_404(env: _Env) -> None:
    before = await env.get(f"/geo/{SECRET}/geoip.dat")
    _stand(env.root)
    unknown = await env.get("/nothing/here")
    answers = [before, *[await env.get(path) for path in (
        f"/geo/{SECRET[:-1]}x/geoip.dat", "/geo/x/geoip.dat", f"/geo/{SECRET}/geo.dat", f"/geo/{SECRET}/serving.json", f"/geo/{SECRET}/",
        f"/geo/{SECRET}", "/geo", f"/geo/{SECRET}/..%2fserving.json", f"/geo/{SECRET}/geoip.dat/", f"/geo/{'%C3%A9' * 9}/geoip.dat")],
        await env.get(f"/geo/{SECRET}/geoip.dat", method="POST")]
    seen = {(a.status, a.body, tuple((k, v) for k, v in a.headers.items() if k != "Date")) for a in [unknown, *answers]}
    assert len(seen) == 1 and unknown.status == 404 and unknown.body == b""


async def test_the_limit_is_its_own_and_larger_behind_a_relay(env: _Env, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.setattr(endpoint, "GEO_RATE_BURST", 2)
    monkeypatch.setattr(endpoint, "GEO_RATE_BURST_RELAY", 5)
    _stand(env.root)
    path = f"/geo/{SECRET}/geoip.dat"
    with caplog.at_level(logging.DEBUG):
        assert [(await env.get(p)).status for p in (path, "/geo/wrong/geoip.dat", path, "/geo/wrong/geoip.dat")] == [200, 404, 429, 429]
        assert (await env.client.get(f"/sub/{env.harness.token}")).status == 200, "the subscription is counted apart"
        assert (await env.get(path, X_Test_Peer="198.51.100.9")).status == 200
    assert SECRET not in caplog.text and "198.51.100" not in caplog.text
    await _add_relay(env.harness, source_ips="203.0.113.0/24")
    await env.harness.db.conn.execute("UPDATE relays SET location = 'internal'")
    await env.harness.db.commit()
    env.client.server.app[endpoint._HUB_NETWORKS_KEY]._expires = None  # type: ignore[union-attr]
    assert [(await env.get(path, X_Test_Peer="203.0.113.5")).status for _ in range(6)] == [200] * 5 + [429]


async def test_a_switched_off_endpoint_gives_nothing(tmp_path: Path) -> None:
    harness = await _seed(tmp_path)
    store = ReadOnlyBundleStore(harness.db.path)
    root = tmp_path / "geo"
    root.mkdir()
    _stand(root)
    settings = replace(harness.settings, subscription_enabled=False)
    client: TestClient[Any, Any] = TestClient(TestServer(build_app(store, load_config(settings), geo=GeoShelf(root))))
    await client.start_server()
    try:
        assert (await client.get(f"/geo/{SECRET}/geoip.dat")).status == 404
    finally:
        await client.close()
        await harness.db.close()


# ── the count ────────────────────────────────────────────────────────────────


async def test_whole_copies_are_counted_and_nothing_about_people(env: _Env) -> None:
    _stand(env.root)
    ip, site = f"/geo/{SECRET}/geoip.dat", f"/geo/{SECRET}/geosite.dat"
    got = await env.get(ip)
    await env.get(ip)
    await env.get(site)
    await env.get(ip, If_None_Match=got.headers["ETag"])
    await env.get(ip, method="HEAD")
    await env.get(ip, Range="bytes=0-3")
    await env.get(ip, User_Agent=CHECK_USER_AGENT)
    await env.get(f"{ip}.sha256")
    env.counter.flush()
    raw = env.counter.path.read_text()
    assert set(json.loads(raw)) == {"version", "hours"}
    hours = read_downloads(env.counter.path)
    assert last_day(hours, env.counter.clock()) == {"geoip": 2, "geosite": 1}
    assert last_day(hours, env.counter.clock() + 25 * 3600) == {}
    # After a restart the count goes on.
    after = DownloadCounter(env.counter.path)
    after.record(GEOIP)
    after.flush()
    assert last_day(read_downloads(env.counter.path), env.counter.clock())["geoip"] == 3


def test_the_count_forgets_old_hours_and_survives_a_damaged_file(tmp_path: Path) -> None:
    now = [3600.0 * 1000]
    path = tmp_path / "geo.json"
    path.write_text("{")
    counter = DownloadCounter(path, clock=lambda: now[0])
    for _ in range(40):
        counter.record(GEOSITE)
        now[0] += 3600
    counter.flush()
    assert len(read_downloads(path)) == 25 and counter_from_env({}) is None
    path.write_text(json.dumps({"hours": [1]}))
    assert read_downloads(path) == {}


# ── «🔍 Проверить раздачу» ───────────────────────────────────────────────────


def _certificate(tmp_path: Path, name: str) -> tuple[Path, Path]:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    who, now = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)]), datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(who).issuer_name(who).public_key(key.public_key()).serial_number(1)
            .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), False).sign(key, hashes.SHA256()))
    pem, private = tmp_path / "c.pem", tmp_path / "k.pem"
    pem.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    private.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return pem, private


async def test_a_probe_checks_the_name_wherever_it_connects(tmp_path: Path) -> None:
    pem, private = _certificate(tmp_path, "sub.example.net")
    serve = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    serve.load_cert_chain(pem, private)
    trust = ssl.create_default_context(cafile=str(pem))

    async def answer(request: web.Request) -> web.Response:
        assert request.headers["User-Agent"] == "probe" and request.host.startswith("sub.")
        return web.Response(body=b"12345") if request.path == "/f" else web.Response(status=404)

    app = web.Application()
    app.router.add_get("/{name}", answer)
    server = TestServer(app, host="127.0.0.1")
    await server.start_server(ssl=serve)

    async def probe(url: str, **changed: Any) -> Any:
        return await fetch(url, **({"via": "127.0.0.1", "seconds": 5, "max_bytes": 10, "user_agent": "probe", "context": trust} | changed))

    try:
        ok = await probe(f"https://sub.example.net:{server.port}/f")
        assert (ok.failed, ok.size, ok.sha256) == ("", 5, hashlib.sha256(b"12345").hexdigest())
        assert (await probe(f"https://sub.example.org:{server.port}/f")).failed == "tls", "another name"
        assert (await probe(f"https://sub.example.net:{server.port}/f", context=None)).failed == "tls", "an unknown issuer"
        missing = await probe(f"https://sub.example.net:{server.port}/x")
        assert (missing.failed, missing.status) == ("status", 404)
        assert (await probe(f"https://sub.example.net:{server.port}/f", max_bytes=3)).failed == "size"
    finally:
        await server.close()
    assert (await probe(f"https://sub.example.net:{server.port}/f")).failed == "network"


async def test_the_check_goes_straight_and_through_every_relay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    serving = _stand(tmp_path)
    asked: list[tuple[str, str | None]] = []

    async def fake(url: str, *, via: str | None, **options: Any) -> Any:
        asked.append((url, via))
        kind = GEOIP if url.endswith("geoip.dat") else GEOSITE
        assert options["user_agent"] == CHECK_USER_AGENT and options["max_bytes"] == serving.files[kind].size + 1
        if via is not None:
            return ga.Fetched("timeout")
        return ga.Fetched("", 200, serving.files[kind].size, "0" * 64 if "he2" in url else serving.files[kind].sha256)

    monkeypatch.setattr(ga, "fetch", fake)

    def relay(name: str, host: str, enabled: bool = True) -> Relay:
        return Relay(id=len(name), name=name, label=name, host=host, source_ips=(), enabled=enabled, note=None, created_at="", updated_at="",
                     created_by=None, updated_by=None)

    async def allowed(_actor: int) -> None:
        return None

    snapshot = RelaySnapshot.of([relay("he2", "he2.example.net"), relay("ru1", "192.0.2.1"), relay("off", "off.example.net", False)])
    service = ga.GeoService(store=None, routing=None, templates=None, users=SimpleNamespace(require_superadmin=allowed),  # type: ignore[arg-type]
                            audit=None, root=tmp_path, relays=lambda: snapshot, cert_names=lambda: ("sub.example.net", "*.example.net"),  # type: ignore[arg-type]
                            settings=SimpleNamespace(hysteria2_sni="sub.example.net", hysteria2_host="", subscription_public_port=443))  # type: ignore[arg-type]
    stages = StageLog()
    checks = await service.check(1, on_stage=stages)
    assert stages == [("fetch", number, 3) for number in range(4)]
    assert [(c.relay, c.host, c.same) for c in checks] == [
        (None, "sub.example.net", True), ("he2", "he2.example.net", False), ("ru1", "sub.example.net", False)]
    assert (f"https://sub.example.net/geo/{SECRET}/geoip.dat", "192.0.2.1") in asked and len(asked) == 3 * len(GEO_KINDS)


