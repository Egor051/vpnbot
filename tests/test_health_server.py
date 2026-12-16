"""The bot's optional GET /health endpoint (adapters/health_server.py, HEALTH_PORT).

Unauthenticated and, with HEALTH_HOST off loopback, reachable from wherever that
address is: it reports each backend's state and a REDACTED reason, answers 503
while any backend is degraded, and is never cached. (audit Z10-023, Z10-024)
"""

from __future__ import annotations

import ast
import logging
from pathlib import Path

import pytest
from aiohttp import ClientSession, web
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


async def test_the_bots_health_runner_writes_no_access_log(caplog: pytest.LogCaptureFixture) -> None:
    """A monitor polling /health wrote one aiohttp.access line per probe into the
    bot's log; main.py starts the runner with ``access_log=None``, like the
    subscription endpoint does."""
    source = (Path(__file__).resolve().parent.parent / "main.py").read_text(encoding="utf-8")
    runners = [
        node for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "AppRunner"
    ]
    assert len(runners) == 1
    keywords = {kw.arg: kw.value for kw in runners[0].keywords}
    assert isinstance(keywords.get("access_log"), ast.Constant) and keywords["access_log"].value is None

    # And the same runner setting really silences aiohttp.access.
    runner = web.AppRunner(create_health_app(BackendHealth()), access_log=None)
    await runner.setup()
    try:
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = runner.addresses[0][1]
        with caplog.at_level(logging.DEBUG, logger="aiohttp.access"):
            async with ClientSession() as session, session.get(f"http://127.0.0.1:{port}/health") as resp:
                assert resp.status == 200
        assert not [r for r in caplog.records if r.name == "aiohttp.access"]
    finally:
        await runner.cleanup()
