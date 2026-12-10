"""The bot's optional GET /health endpoint (adapters/health_server.py, HEALTH_PORT).

Unauthenticated and, with HEALTH_HOST off loopback, reachable from wherever that
address is: it reports each backend's state and a REDACTED reason, answers 503
while any backend is degraded, and is never cached. (audit Z10-023, Z10-024)
"""

from __future__ import annotations

from aiohttp.test_utils import TestClient, TestServer

from adapters.health_server import create_health_app
from models.enums import VpnKeyType
from services.backend_health import BackendHealth

SECRET = "f" * 40


async def test_all_backends_healthy_is_200_and_not_cacheable() -> None:
    health = BackendHealth()
    async with TestClient(TestServer(create_health_app(health))) as client:
        resp = await client.get("/health")
        body = await resp.json()
    assert resp.status == 200
    assert resp.headers["Cache-Control"] == "no-store"
    assert resp.content_type == "application/json"
    assert body["status"] == "healthy"
    assert set(body) == {"status", "backends", "timestamp"}
    assert all(entry == {"degraded": False, "uninstalled": False, "reason": None} for entry in body["backends"].values())


async def test_a_degraded_backend_is_503_with_its_reason_redacted() -> None:
    health = BackendHealth()
    health.mark_degraded(VpnKeyType.XRAY, f"reconcile failed: api_key={SECRET} at 127.0.0.1:10085")
    async with TestClient(TestServer(create_health_app(health))) as client:
        resp = await client.get("/health")
        text = await resp.text()
    assert resp.status == 503
    assert resp.headers["Cache-Control"] == "no-store"
    assert SECRET not in text
    body = await resp.json()
    assert body["status"] == "degraded"
    assert body["backends"]["xray"]["degraded"] is True
    assert body["backends"]["xray"]["reason"].startswith("reconcile failed: api_key=")


async def test_only_get_health_is_served() -> None:
    health = BackendHealth()
    async with TestClient(TestServer(create_health_app(health))) as client:
        assert (await client.get("/")).status == 404
        assert (await client.post("/health")).status == 405
