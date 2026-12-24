"""What a subscription says of the routing rules, through the real endpoint (docs/routing.md).

* until the rules are switched on the answer is, header by header and byte by byte, what it was;
* each app gets its own value by its User-Agent, an unknown one no header, and the body never changes;
* a profile that cannot be sent leaves the subscription whole: no header, a WARNING;
* off — for all, for a template, for one person — is said for one update period, then nothing.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_subscription_server import OWNER, _client, _Harness, _seed

from db.database import Database
from repositories.key_templates import KeyTemplateRepository
from repositories.routing_profiles import ROUTING_META_KEY, RoutingRepository
from services import routing_profiles as rp
from services.routing_profiles import RoutingChoice, RoutingSettings

Fetch = Callable[[str | None], Awaitable[SimpleNamespace]]
HAPP, INCY, TUN, OTHER = "Happ/3.1.0", "INCY/2.4/ios", "v2raytun/ios", "v2rayNG/1.9"
STARTER_LINK = rp.happ_value(rp.STARTER)


async def _with(harness: _Harness, check: Callable[[Fetch], Awaitable[None]]) -> None:
    client, store = await _client(harness)

    async def fetch(agent: str | None) -> SimpleNamespace:
        response = await client.get(f"/sub/{harness.token}", headers={"User-Agent": agent} if agent is not None else {},
                                    skip_auto_headers=["User-Agent"])
        headers = {k: v for k, v in response.headers.items() if k != "Date"}
        return SimpleNamespace(status=response.status, body=await response.read(), headers=headers, routing=headers.get("routing"))

    try:
        await check(fetch)
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def _set(harness: _Harness, **fields: object) -> None:
    await RoutingRepository(harness.db).save_settings(RoutingSettings(**fields))  # type: ignore[arg-type]


async def test_every_app_gets_its_own_value_and_the_body_never_changes(tmp_path: Path) -> None:
    harness = await _seed(tmp_path)

    async def check(fetch: Fetch) -> None:
        before = {agent: await fetch(agent) for agent in (HAPP, INCY, TUN, OTHER, None)}
        assert all(answer.status == 200 and "routing" not in answer.headers for answer in before.values())
        assert len({(answer.body, json.dumps(answer.headers)) for answer in before.values()}) == 1
        await _set(harness, on=True, started_at=1, default=1)
        after = {agent: await fetch(agent) for agent in before}
        assert {agent: answer.routing for agent, answer in after.items()} == {
            HAPP: STARTER_LINK, INCY: rp.packed(rp.STARTER), TUN: None, OTHER: None, None: None}
        for agent, answer in after.items():
            assert answer.body == before[agent].body
            assert {k: v for k, v in answer.headers.items() if k != "routing"} == before[agent].headers
        await _set(harness, on=True, started_at=1, default=1, v2raytun=True)
        assert (await fetch(TUN)).routing == rp.packed(rp.v2raytun_object(rp.STARTER))

    await _with(harness, check)


@pytest.mark.parametrize("data", [
    pytest.param("{", id="no_json"), pytest.param("[]", id="no_object"), pytest.param('{"Name":"x","RouteOrder":"no"}', id="bad_field"),
    pytest.param(json.dumps({"Name": "x", "DirectSites": [f"domain:a{i}.example.net" for i in range(99)]}), id="too_long"),
    pytest.param(None, id="gone"),
])
async def test_a_broken_profile_never_breaks_a_subscription(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, data: str | None,
) -> None:
    harness = await _seed(tmp_path)

    async def check(fetch: Fetch) -> None:
        before = await fetch(HAPP)
        await _set(harness, on=True, started_at=1, default=1)
        await harness.db.conn.execute("UPDATE routing_profiles SET data = ?" if data is not None else "DELETE FROM routing_profiles",
                                      (data,) if data is not None else ())
        await harness.db.commit()
        with caplog.at_level(logging.WARNING):
            answer = await fetch(HAPP)
        assert (answer.status, answer.body, answer.headers) == (200, before.body, before.headers)
        assert any(r.levelno == logging.WARNING and "rout" in r.message for r in caplog.records)
        assert harness.token not in caplog.text

    await _with(harness, check)


async def test_a_template_and_a_person_choose_for_themselves(tmp_path: Path) -> None:
    harness = await _seed(tmp_path)
    routing, templates = RoutingRepository(harness.db), KeyTemplateRepository(harness.db)
    second = await routing.create({"Name": "Другой", "DirectIp": ["geoip:private"]}, now="now", actor=OWNER)
    bundle = await harness.bundles.get_by_id(harness.bundle_id)
    assert bundle is not None and bundle.template_id is not None
    template, now = bundle.template_id, int(time.time())

    async def check(fetch: Fetch) -> None:
        await _set(harness, on=True, started_at=1, default=1)
        await templates.set_routing(template, RoutingChoice(profile=second.id), now="now")
        assert (await fetch(HAPP)).routing == rp.happ_value(second.data)
        await harness.bundles.set_routing(harness.bundle_id, none=True, stopped_at=now, now="now")
        assert [(await fetch(agent)).routing for agent in (HAPP, INCY, TUN, OTHER)] == ["happ://routing/off", "off", None, None]
        await harness.bundles.set_routing(harness.bundle_id, none=True, stopped_at=now - 8 * 86400, now="now")
        assert (await fetch(HAPP)).routing is None, "said long enough"
        await harness.bundles.set_routing(harness.bundle_id, none=False, stopped_at=0, now="now")
        await templates.set_routing(template, RoutingChoice(none=True, stopped_at=now + 1), now="now")
        assert (await fetch(HAPP)).routing == "happ://routing/off"
        # The profile a template chose is deleted: the default one again.
        await templates.set_routing(template, RoutingChoice(profile=second.id), now="now")
        await routing.delete(second.id)
        assert (await fetch(HAPP)).routing == STARTER_LINK

    await _with(harness, check)


async def test_switched_off_the_apps_are_told_for_one_period(tmp_path: Path) -> None:
    harness = await _seed(tmp_path)
    now = int(time.time())

    async def check(fetch: Fetch) -> None:
        plain = (await fetch(HAPP)).headers
        await _set(harness, started_at=1, stopped_at=now + 1, default=1)
        assert (await fetch(HAPP)).routing == "happ://routing/off"
        # Off since before this subscription was made: there is nothing to switch off.
        await _set(harness, started_at=1, stopped_at=now - 3600, default=1)
        assert (await fetch(HAPP)).headers == plain

    await _with(harness, check)


async def test_a_move_to_a_template_without_rules_is_noted(tmp_path: Path) -> None:
    harness = await _seed(tmp_path)
    try:
        bundle = await harness.bundles.get_by_id(harness.bundle_id)
        assert bundle is not None and bundle.template_id is not None
        other = next(tpl.id for tpl in await KeyTemplateRepository(harness.db).list_all() if tpl.id != bundle.template_id)
        templates = KeyTemplateRepository(harness.db)

        async def move(to: int, at: str) -> int:
            await harness.bundles.set_kind(harness.bundle_id, bundle.kind, now=at, template_id=to)
            moved = await harness.bundles.get_by_id(harness.bundle_id)
            assert moved is not None and moved.template_id == to
            return moved.routing_stopped_at

        first = "2026-12-24T10:00:00+00:00"
        assert await move(other, first) == 0, "both templates give rules"
        await templates.set_routing(bundle.template_id, RoutingChoice(none=True, stopped_at=5), now=first)
        assert await move(bundle.template_id, first) == 1798106400
        assert await move(bundle.template_id, "2026-12-24T12:00:00+00:00") == 1798106400, "it is there already"
        await templates.set_routing(other, RoutingChoice(none=True, stopped_at=7), now=first)
        assert await move(other, "2026-12-24T12:00:00+00:00") == 1798106400, "without rules since then"
        await templates.set_routing(bundle.template_id, RoutingChoice(), now=first)
        assert await move(bundle.template_id, first) == 0
    finally:
        await harness.db.close()


async def test_the_migration_adds_one_profile_and_switches_nothing_on(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as conn:
        conn.executescript((Path(__file__).parent / "schema_snapshots" / "v53.sql").read_text(encoding="utf-8"))
        conn.execute("INSERT OR REPLACE INTO schema_meta (key, value) VALUES ('schema_version', '53')")
    db = Database(path)
    await db.connect()
    try:
        await db.bootstrap()
        await db.bootstrap()
        repo = RoutingRepository(db)
        (profile,) = await repo.list_all()
        assert dict(profile.data) == rp.STARTER and list(profile.data) == list(rp.STARTER)
        assert await repo.settings() == RoutingSettings() and await repo.view(RoutingChoice()) is None
        assert await db.get_meta(ROUTING_META_KEY) is None
        # Deleted by the admin: it does not come back at the next start.
        await repo.delete(profile.id)
        await db.bootstrap()
        assert await repo.list_all() == []
    finally:
        await db.close()
