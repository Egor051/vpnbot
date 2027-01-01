"""An update never changes what was issued: subscriptions and keys are served byte for byte as before.

tests/fixtures/issued/v3.9.0.sql is a whole database made by the CODE of v3.9.0 (schema 54) — the seeded
templates, a copy, own names with placeholders, a template that asks for less than was issued, a personal
one, single keys of every protocol, two relays — and v3.9.0.json what that code served from it: every link
of every subscription, with the spiderX rotation off and on, and of every single key, with a relay on and
off. Here the database is upgraded by this version and served by this version's endpoint store and renderer.

A difference is a change of what people already have in their clients. The fixture is not made anew for it:
the change is wrong, or the admin has to make it himself. The one exception is a link that connects nowhere
any more: REFUSED below.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from test_key_bundle_reconcile import ADMIN
from test_key_templates import _TplEstate

from db.database import CURRENT_SCHEMA_VERSION, Database
from subscription_server.render import render_links
from subscription_server.store import ReadOnlyBundleStore

ISSUED = Path(__file__).resolve().parent / "fixtures" / "issued"
POOL = ("/", "/api", "/blog/", "/static/app.js", "/v2/feed")
# The second the links of the fixture were rendered at.
AT = 1_800_000_000
# Xray refuses this fingerprint in every app since v26.9.9: the link of the key issued with it carries XRAY_FINGERPRINT
# instead (utils/fingerprints.py). What is stored of the key stays as it is.
REFUSED = ("&fp=edge&", "&fp=chrome&")


@pytest.fixture
async def upgraded(tmp_path: Path) -> Any:
    raw = sqlite3.connect(tmp_path / "vpn.db")
    raw.executescript((ISSUED / "v3.9.0.sql").read_text(encoding="utf-8"))
    raw.close()
    db = Database(tmp_path / "vpn.db")
    await db.connect()
    await db.bootstrap()
    try:
        estate = _TplEstate(tmp_path, db)
        estate.xray.settings = replace(estate.settings, xray_spider_x_pool=POOL)
        await estate.relays.refresh_catalog()
        await estate.svc.refresh()
        estate.xray.single_names = estate.hysteria.single_names = estate.svc.single_names
        yield estate
    finally:
        await db.close()


async def _served(estate: _TplEstate, said: dict[str, Any]) -> dict[str, Any]:
    """What *said* lists, as this version serves it."""
    store = ReadOnlyBundleStore(estate.tmp_path / "vpn.db")
    await store.connect()
    subscriptions = {}
    try:
        for title, bundle in said["subscriptions"].items():
            view = await store.load_active_bundle(bundle["token"])
            assert view is not None, title
            links = {
                name: list(render_links(view, replace(estate.xray.settings, xray_spider_x_rotation_hours=hours), clock=lambda: AT))
                for name, hours in (("links", 0), ("rotating", 24))}
            subscriptions[title] = {"token": bundle["token"], **links}
    finally:
        await store.close()
    singles = {}
    for title, one in said["singles"].items():
        key = await estate.vpn_keys.get_by_id(one["id"])
        assert key is not None, title
        service = estate.hysteria if title == "hy2" else estate.xray
        singles[title] = {"id": one["id"], "link": service.connection_link(key)}
    return {"subscriptions": subscriptions, "singles": singles}


async def test_everything_issued_by_v3_9_0_is_served_as_it_was(upgraded: _TplEstate) -> None:
    issued = (ISSUED / "v3.9.0.json").read_text(encoding="utf-8")
    assert issued.count(REFUSED[0]) == 2, "one single key, with the relay on and off"
    said = json.loads(issued.replace(*REFUSED))
    row = await upgraded.db.conn.execute_fetchone("SELECT value FROM schema_meta WHERE key = 'schema_version'")
    assert row is not None and int(row["value"]) == CURRENT_SCHEMA_VERSION > 54
    before = [tuple(row) for row in await upgraded.db.conn.execute_fetchall("SELECT * FROM vpn_keys")]

    assert await _served(upgraded, said["every relay on"]) == said["every relay on"]
    await upgraded.db.conn.execute("UPDATE relays SET enabled = 0 WHERE name = 'ru2'")
    await upgraded.db.commit()
    await upgraded.relays.refresh_catalog()
    assert await _served(upgraded, said["relay ru2 off"]) == said["relay ru2 off"]
    assert before == [tuple(row) for row in await upgraded.db.conn.execute_fetchall("SELECT * FROM vpn_keys")]


async def test_the_templates_ask_for_the_keys_that_are_there(upgraded: _TplEstate) -> None:
    """«Применить к существующим» right after the update: the compositions it wrote anew change nothing."""
    planned = {}
    for template in await upgraded.templates.list_all():
        for result in (await upgraded.svc.plan_apply(ADMIN, template.id)).results:
            planned[result.bundle_id] = (len(result.to_create), len(result.to_delete))
    said = json.loads((ISSUED / "v3.9.0.json").read_text(encoding="utf-8"))["every relay on"]["subscriptions"]
    titles = {title: (await upgraded.bundle_repo.get_by_token(one["token"])).id for title, one in said.items()}  # type: ignore[union-attr]
    # Two were left behind by the admin himself: relays added after one, a template cut after the other.
    assert {title: planned[number] for title, number in titles.items() if planned[number] != (0, 0)} == {
        "extended before the relays": (10, 0), "a shorter template": (0, 12)}
