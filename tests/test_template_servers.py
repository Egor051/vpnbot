"""«Серверы» and «Порядок» of a template's keys (docs/key-templates.md).

* the routes: ``all``, ``servers:<list>`` and its one form, a relay called ``main``;
* the order: the same keys either way, where each stands, with 0, 1 and 3 relays, overlaps,
  a relay switched off, main hidden;
* the upgrade to v55: which compositions become the short ones, and the body of every
  subscription is the same before and after — also with a relay off, hidden or closed while
  its keys are active;
* «↕️ Порядок», «🔑 Сменить ключ» and «🖥 Сменить серверы» in the bot, and their stale buttons.

The estate (a real database, the real services and renderer) is tests/test_key_templates.py's.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

import aiosqlite
import pytest
from test_key_bundle_reconcile import ADMIN, _Users
from test_key_templates import _TplEstate, estate  # noqa: F401 (the fixture)
from test_relay_subscriptions import _Callback, _callbacks
from test_template_editing import _State

from bot.availability import FULL_AVAILABILITY
from bot.bundle_choice import relay_ways
from bot.handlers import admin_key_templates as panel
from bot.keyboards.admin_key_templates import (
    member_keyboard,
    member_servers_keyboard,
    members_keyboard,
    route_label,
    servers_pick_keyboard,
    template_card_keyboard,
)
from db.database import BUILTIN_TEMPLATE_MEMBERS, V49_TEMPLATE_MEMBERS, Database
from i18n import t
from models.enums import KeyBundleKind
from repositories.key_templates import KeyTemplateRepository
from services.key_bundles import ReconcileOutcome
from services.key_templates import (
    FACTORY_MEMBERS,
    MEMBERS,
    OLD_FACTORY_MEMBERS,
    ORDER_PROTOCOL,
    ORDER_SERVER,
    ORDERS,
    ROUTE_ALL,
    ROUTE_DIRECT,
    ROUTE_EXTERNAL,
    ROUTE_INTERNAL,
    ROUTE_RELAYS,
    SERVERS_MAX,
    TemplateError,
    TemplateMember,
    canonical_route,
    dump_members,
    expand,
    members_mark,
    named_servers,
    parse_members,
    servers_route,
)
from services.key_templates_admin import NeedsConfirmation
from services.template_document import (
    apply_document,
    parse_template,
    template_changes,
    template_version,
    write_template,
)

LOCATIONS = {"ru1": "internal", "he2": "external", "old": None}
RELAYS = ("ru1", "he2", "old")


def _slots(members: Sequence[tuple[str, str]], relays: Sequence[str], order: str) -> list[str]:
    asked = tuple(TemplateMember(member, route) for member, route in members)
    return [f"{slot.member}@{slot.relay or 'main'}" for slot in expand(asked, relays, LOCATIONS, order)]


# ── the routes ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("written", "stored"), [
    ("all", "all"), ("direct", "direct"), ("relays:internal", "relays:internal"), ("relay:main", "relay:main"),
    ("servers:relay:ru1,direct,relay:he2,relay:ru1", "servers:direct,relay:he2,relay:ru1"),
    ("servers:relay:main,direct", "servers:direct,relay:main"),
    ("servers:direct", "direct"), ("servers:relay:ru1,relay:ru1", "relay:ru1"),
])
def test_a_choice_of_servers_has_one_form(written: str, stored: str) -> None:
    assert canonical_route(written) == stored == canonical_route(stored)
    (read,) = parse_members(json.dumps([{"member": "xray_tcp", "route": written, "name": None}]))
    assert read.route == stored


@pytest.mark.parametrize("route", [
    "", "servers:", "servers:all", "servers:ru1", "servers:direct,", "servers:relays", "servers:direct,relay:", "main", "relay:Ru 1",
    "servers:" + ",".join(f"relay:r{i}" for i in range(SERVERS_MAX + 1)),
], ids=lambda route: route[:24] or "empty")
def test_what_is_not_a_route_is_refused(route: str) -> None:
    assert canonical_route(route) is None and named_servers(route) is None
    with pytest.raises(TemplateError):
        parse_members(json.dumps([{"member": "xray_tcp", "route": route}]))


def test_no_servers_is_no_choice() -> None:
    with pytest.raises(TemplateError) as refused:
        servers_route(())
    assert refused.value.key == "tpl_err_no_servers"


# ── where the keys stand ─────────────────────────────────────────────────────


def test_the_two_orders_of_the_prompt() -> None:
    members = [("xray_tcp", "all"), ("hysteria2", "all")]
    assert _slots(members, ("ru1", "he2"), ORDER_SERVER) == [
        "xray_tcp@main", "hysteria2@main", "xray_tcp@ru1", "hysteria2@ru1", "xray_tcp@he2", "hysteria2@he2"]
    assert _slots(members, ("ru1", "he2"), ORDER_PROTOCOL) == [
        "xray_tcp@main", "xray_tcp@ru1", "xray_tcp@he2", "hysteria2@main", "hysteria2@ru1", "hysteria2@he2"]


@pytest.mark.parametrize(("route", "servers"), [
    (ROUTE_ALL, ["main", "ru1", "he2", "old"]), ("servers:direct,relay:he2,relay:ru1", ["main", "ru1", "he2"]),
    ("servers:relay:gone,relay:old", ["old"]), (ROUTE_RELAYS, ["ru1", "he2", "old"]), (ROUTE_INTERNAL, ["ru1"]),
    (ROUTE_EXTERNAL, ["he2"]), (ROUTE_DIRECT, ["main"]), ("relay:he2", ["he2"]), ("relay:gone", []),
])
@pytest.mark.parametrize("served", [0, 1, 3])
def test_every_route_in_both_orders(route: str, servers: list[str], served: int) -> None:
    """The relays go in the order of the snapshot, not of the list; one that serves nothing gives no key."""
    here = [name for name in servers if name in ("main", *RELAYS[:served])]
    members = [("hysteria2", route), ("xray_tcp", route)]
    by_server = [f"{member}@{server}" for server in here for member in ("hysteria2", "xray_tcp")]
    by_protocol = [f"{member}@{server}" for member in ("hysteria2", "xray_tcp") for server in here]
    # Members of one server stand where the list puts them, whatever the order.
    assert _slots(members, RELAYS[:served], ORDER_SERVER) == by_server
    assert _slots(members, RELAYS[:served], ORDER_PROTOCOL) == by_protocol


@pytest.mark.parametrize("served", [0, 1, 3])
def test_the_order_never_changes_which_keys_there_are(served: int) -> None:
    members = [("hysteria2", "relay:ru1"), ("xray_tcp", ROUTE_ALL), ("xray_tcp", "servers:direct,relay:he2"), ("hysteria2", ROUTE_ALL),
               ("xray_http_base", ROUTE_INTERNAL), ("xray_http_base", ROUTE_RELAYS), ("hysteria2", ROUTE_EXTERNAL)]
    by_server, by_protocol = (_slots(members, RELAYS[:served], order) for order in ORDERS)
    assert sorted(by_server) == sorted(by_protocol) and len(set(by_server)) == len(by_server)
    if served == 3:
        assert by_protocol == [
            "hysteria2@ru1", "xray_tcp@main", "xray_tcp@ru1", "xray_tcp@he2", "xray_tcp@old", "hysteria2@main", "hysteria2@he2",
            "hysteria2@old", "xray_http_base@ru1", "xray_http_base@he2", "xray_http_base@old"]


@pytest.mark.parametrize("order", ORDERS)
def test_an_overlap_is_one_key_under_the_name_that_came_first(order: str) -> None:
    def named(*members: TemplateMember) -> dict[str | None, str | None]:
        slots = expand(members, RELAYS, LOCATIONS, order)
        assert len({slot.relay for slot in slots}) == len(slots)
        return {slot.relay: slot.name for slot in slots}

    everywhere, one = TemplateMember("xray_tcp", ROUTE_ALL, "A"), TemplateMember("xray_tcp", "relay:ru1", "B")
    assert named(everywhere, one) == {None: "A", "ru1": "A", "he2": "A", "old": "A"}
    assert named(one, everywhere) == {"ru1": "B", None: "A", "he2": "A", "old": "A"}


@pytest.mark.parametrize("kind", ["basic", "extended"])
@pytest.mark.parametrize("served", [0, 1, 3])
def test_the_factory_lists_give_the_keys_they_gave(kind: str, served: int) -> None:
    assert len(FACTORY_MEMBERS[kind]) == {"basic": 2, "extended": 5}[kind]
    assert expand(FACTORY_MEMBERS[kind], RELAYS[:served], LOCATIONS) == expand(OLD_FACTORY_MEMBERS[kind], RELAYS[:served], LOCATIONS)


# ── the upgrade ──────────────────────────────────────────────────────────────


def _old(kind: str) -> str:
    return V49_TEMPLATE_MEMBERS[kind]


async def test_v55_shortens_exactly_the_old_factory_lists(tmp_path: Path) -> None:
    from test_schema_upgrade_path import _materialise

    named = [*json.loads(_old("basic"))]
    named[1] = {**named[1], "name": "Мой"}
    moved = [json.loads(_old("basic"))[i] for i in (1, 0, 2, 3)]
    spaced = json.dumps([{"route": m["route"], "member": m["member"]} for m in json.loads(_old("extended"))], indent=2)
    cases = {
        "basic": ("basic", "basic", _old("basic"), BUILTIN_TEMPLATE_MEMBERS["basic"]),
        "extended": ("extended", "extended", _old("extended"), BUILTIN_TEMPLATE_MEMBERS["extended"]),
        "own": (None, "basic", _old("basic"), BUILTIN_TEMPLATE_MEMBERS["basic"]),
        "own, another style": (None, "extended", _old("basic"), BUILTIN_TEMPLATE_MEMBERS["basic"]),
        "own, written otherwise": (None, "extended", spaced, BUILTIN_TEMPLATE_MEMBERS["extended"]),
        "named": (None, "basic", json.dumps(named), None),
        "moved": (None, "basic", json.dumps(moved), None),
        "shorter": (None, "basic", json.dumps(json.loads(_old("basic"))[:3]), None),
        "damaged": (None, "basic", "{", None),
    }
    path = tmp_path / "vpn.db"
    await _materialise(path, 54)
    async with aiosqlite.connect(path) as conn:
        await conn.execute("DELETE FROM bundle_templates")
        for name, (slug, kind, members, _new) in cases.items():
            await conn.execute(
                "INSERT INTO bundle_templates (slug, name, description, is_default, kind, members, created_at, updated_at) "
                "VALUES (?, ?, '', ?, ?, ?, 'then', 'then')", (slug, name, int(slug == "extended"), kind, members))
        await conn.commit()
    fresh = Database(tmp_path / "fresh.db")
    db = Database(path)
    for one in (fresh, db):
        await one.connect()
    try:
        await db.bootstrap()
        await fresh.bootstrap()
        rows = await (await db.conn.execute("SELECT name, members, key_order, updated_at FROM bundle_templates")).fetchall()
        for row in rows:
            _slug, _kind, before, after = cases[row["name"]]
            assert row["members"] == (after or before), row["name"]
            assert (row["key_order"], row["updated_at"]) == (ORDER_SERVER, "then")
        for slug in ("basic", "extended"):
            upgraded, new = [await KeyTemplateRepository(one).get_by_slug(slug) for one in (db, fresh)]
            assert upgraded is not None and new is not None
            assert upgraded.factory == new.factory == slug and upgraded.members == new.members
        # Run again, as after a crash before the version was written: nothing more changes.
        await db._migrate_v55()
        again = await (await db.conn.execute("SELECT name, members, key_order, updated_at FROM bundle_templates")).fetchall()
        assert [tuple(row) for row in again] == [tuple(row) for row in rows]
    finally:
        await db.close()
        await fresh.close()


async def _put(estate: _TplEstate, template_id: int, members: str) -> None:  # noqa: F811
    await estate.db.conn.execute("UPDATE bundle_templates SET members = ? WHERE id = ?", (members, template_id))
    await estate.db.commit()


async def test_every_subscription_is_the_same_before_and_after_the_upgrade(
    estate: _TplEstate, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """The seeded two and copies of them, whose own list decides the order: with every state a
    server can be in while the keys issued through it are still active."""
    for name in ("ru1", "ru2"):
        await estate.add_relay(name, in_subscriptions=True)
    bundles = {}
    for kind in ("basic", "extended"):
        bundles[kind, "seeded"] = await estate.create(KeyBundleKind(kind))
        bundles[kind, "own"] = await estate.create_from(await estate.make(kind))
        bundles[kind, "other style"] = await estate.create_from(
            await estate.make(kind, name=f"{kind} other", kind="extended" if kind == "basic" else "basic"))
    kinds = {bundle.id: kind for (kind, _), bundle in bundles.items()}

    async def bodies(label: str) -> dict[tuple[str, str, str], list[str]]:
        return {(label, *key): list(await estate.served(bundle)) for key, bundle in bundles.items()}

    async def states() -> dict[tuple[str, str, str], list[str]]:
        ru1 = (await estate.relay("ru1")).id
        out = await bodies("all on")
        await estate.relays.update(ADMIN, ru1, enabled=False)
        out |= await bodies("ru1 off")
        await estate.relays.update(ADMIN, ru1, enabled=True)
        for subs in ("kept", "off"):
            await estate.set_policy("ru1", subs=subs)
            out |= await bodies(f"ru1 {subs}")
        await estate.set_policy("ru1", subs="on")
        for server in ("ru1", None):
            for template in await estate.templates.list_all():
                await estate.servers.set_hidden(ADMIN, await estate.server_id(server), template.id, True)
            out |= await bodies(f"{server} hidden")
            for template in await estate.templates.list_all():
                await estate.servers.set_hidden(ADMIN, await estate.server_id(server), template.id, False)
        return out

    template_ids = {bundle.id: (await estate.bundle(bundle.id)).template_id for bundle in bundles.values()}
    for bundle_id, template_id in template_ids.items():
        assert template_id is not None
        await _put(estate, template_id, _old(kinds[bundle_id]))
    with monkeypatch.context() as v390:  # which knew an untouched template by the long lists
        for kind, members in OLD_FACTORY_MEMBERS.items():
            v390.setitem(FACTORY_MEMBERS, kind, members)
        before = await states()
    assert len(before["all on", "basic", "seeded"]) == 6 and len(before["None hidden", "extended", "own"]) == 10
    await estate.db._migrate_v55()
    await estate.db.commit()
    for bundle_id, template_id in template_ids.items():
        template = await estate.templates.get(template_id or 0)
        assert template is not None and template.members == FACTORY_MEMBERS[kinds[bundle_id]]
    assert await states() == before


# ── the order of a template ──────────────────────────────────────────────────


@pytest.mark.parametrize("kind", [KeyBundleKind.BASIC, KeyBundleKind.EXTENDED])
async def test_an_untouched_template_is_switched_and_back(estate: _TplEstate, kind: KeyBundleKind) -> None:  # noqa: F811
    for name in ("ru1", "ru2"):
        await estate.add_relay(name, in_subscriptions=True)
    template = await estate.builtin(kind.value)
    bundle = await estate.create(kind)
    before = list(await estate.served(bundle))

    with pytest.raises(NeedsConfirmation) as asked:
        await estate.svc.update(ADMIN, template.id, order=ORDER_PROTOCOL)
    assert asked.value.count == 1 and list(await estate.served(bundle)) == before, "not saved without the yes"
    switched = await estate.svc.update(ADMIN, template.id, order=ORDER_PROTOCOL, confirmed=True)
    assert switched.factory is None and switched.factory_members == kind.value
    after = list(await estate.served(bundle))
    # The same links, the names by the style included: only where they stand.
    assert sorted(after) == sorted(before) and after != before
    per_server = len(FACTORY_MEMBERS[kind.value])
    assert after == [before[server * per_server + i] for i in range(per_server) for server in range(3)]
    assert [urlsplit(link).scheme for link in after][:6] == ["vless"] * 3 + ["hysteria2"] * 3
    # Nothing to issue or revoke.
    plan = await estate.svc.plan_apply(ADMIN, template.id)
    assert [result.outcome for result in plan.results] == [ReconcileOutcome.NOOP]
    details = [item["details"] for item in estate.audit.items if item["action"] == "key_template_updated"]
    assert details[-1]["changed"] == ["order"]  # type: ignore[index]

    row = await estate.svc.template(ADMIN, template.id)
    assert f"tpl:rst:{template.id}" in _callbacks(template_card_keyboard(row))
    restored = await estate.svc.restore(ADMIN, template.id)
    assert restored.order == ORDER_SERVER and restored.factory == kind.value
    assert list(await estate.served(bundle)) == before


async def test_the_order_goes_with_a_copy_and_not_with_a_new_one(estate: _TplEstate) -> None:  # noqa: F811
    source = await estate.make("basic", order=ORDER_PROTOCOL)
    assert (await estate.svc.copy(ADMIN, source.id)).order == ORDER_PROTOCOL
    assert (await estate.svc.create_from(ADMIN, "basic")).order == ORDER_SERVER
    with pytest.raises(TemplateError):
        await estate.svc.update(ADMIN, source.id, order="other")


async def test_the_preview_shows_the_order(estate: _TplEstate) -> None:  # noqa: F811
    await estate.add_relay("ru1", in_subscriptions=True)
    template = await estate.make("basic", members=[TemplateMember(m, ROUTE_ALL, "{proto} {n}") for m in ("xray_tcp", "hysteria2")])
    shown = {order: [name for _slot, name in await estate.svc.preview(replace(template, order=order))] for order in ORDERS}
    assert shown == {ORDER_SERVER: ["VLESS 1", "HY2 2", "VLESS 3", "HY2 4"], ORDER_PROTOCOL: ["VLESS 1", "VLESS 2", "HY2 3", "HY2 4"]}


async def test_a_new_relay_and_one_switched_off(estate: _TplEstate) -> None:  # noqa: F811
    """The route for all the servers takes a relay added later by itself; a chosen list does not."""
    await estate.add_relay("ru1", in_subscriptions=True)
    everywhere = await estate.make("basic", name="Все", members=[TemplateMember("xray_tcp", ROUTE_ALL)])
    chosen = await estate.make("basic", name="Список", members=[TemplateMember("xray_tcp", "servers:direct,relay:ru1")])
    first, second = await estate.create_from(everywhere), await estate.create_from(chosen)
    assert await estate.members(first.id) == await estate.members(second.id) == ["xray_tcp", "xray_tcp_relay_ru1"]
    await estate.add_relay("ru2", in_subscriptions=True)
    assert [r.to_create for r in (await estate.svc.plan_apply(ADMIN, everywhere.id)).results] == [("xray_tcp_relay_ru2",)]
    assert [r.outcome for r in (await estate.svc.plan_apply(ADMIN, chosen.id)).results] == [ReconcileOutcome.NOOP]
    # "Add its keys to the subscriptions" of the new relay's page goes by the same lists.
    added = await estate.add("ru2")
    assert {r.bundle_id: r.to_create for r in added.results if r.to_create} == {first.id: ("xray_tcp_relay_ru2",)}
    # Main hidden from the template: its key goes, the others stay.
    await estate.servers.set_hidden(ADMIN, 0, chosen.id, True)
    assert len(await estate.served(second)) == 1


async def test_a_relay_called_main_is_not_main(estate: _TplEstate) -> None:  # noqa: F811
    await estate.relays.create(ADMIN, name="main", host="relay9.example.net", source_ips="198.51.100.9", label="m➜",
                               in_subscriptions=True)
    template = await estate.make("basic", members=[
        TemplateMember("xray_tcp", "servers:relay:main,direct", "{route} {n}"), TemplateMember("hysteria2", "relay:main")])
    assert template.members[0].route == "servers:direct,relay:main"
    bundle = await estate.create_from(template)
    assert await estate.members(bundle.id) == ["hysteria2_relay_main", "xray_tcp", "xray_tcp_relay_main"]
    doc, problems = parse_template(write_template(template, ["main"]))
    assert not problems and doc.members == template.members


async def test_a_name_is_checked_on_every_server_of_the_key(estate: _TplEstate) -> None:  # noqa: F811
    for name in ("ru1", "ru2"):
        await estate.add_relay(name, in_subscriptions=True)
    template = await estate.make("basic")
    for route in (ROUTE_ALL, "servers:direct,relay:ru1"):  # {relay} is empty on main
        with pytest.raises(TemplateError) as refused:
            await estate.svc.update(ADMIN, template.id, members=[TemplateMember("xray_tcp", route, "{relay}")])
        assert refused.value.key == "tpl_err_name_renders_empty"
    await estate.svc.update(ADMIN, template.id, members=[TemplateMember("xray_tcp", "servers:relay:ru2,relay:ru1", "{relay}")])
    with pytest.raises(TemplateError) as gone:
        await estate.svc.update(ADMIN, template.id, members=[TemplateMember("xray_tcp", "servers:direct,relay:gone")])
    assert gone.value.key == "tpl_err_route" and gone.value.params == {"route": "relay:gone"}


async def test_the_choice_screen_knows_the_relays_of_the_new_routes(estate: _TplEstate) -> None:  # noqa: F811
    await estate.add_relay("ru1", in_subscriptions=True)
    template = await estate.make("basic")

    def ways(*members: TemplateMember) -> Any:
        return relay_ways(replace(template, members=members), FULL_AVAILABILITY, estate.catalog.snapshot)

    old = ways(*OLD_FACTORY_MEMBERS["basic"])
    assert old.relays == ("ru1",) and ways(*FACTORY_MEMBERS["basic"]) == old
    assert ways(*(TemplateMember(m, "servers:direct,relay:ru1") for m in ("xray_tcp", "hysteria2"))) == old
    assert ways(*(TemplateMember(m, ROUTE_DIRECT) for m in ("xray_tcp", "hysteria2"))).relays == ()


# ── the text ─────────────────────────────────────────────────────────────────


def _text(*keys: str, order: str | None = None) -> str:
    return "\n".join(["название: Моя", *([f"порядок: {order}"] if order else []), "", *keys])


async def test_a_document_sent_back_changes_nothing(estate: _TplEstate) -> None:  # noqa: F811
    from i18n import use_locale

    own = await estate.make("extended", order=ORDER_PROTOCOL, members=[
        TemplateMember("xray_tcp", ROUTE_ALL, "a|b"), TemplateMember("xray_http_base", "servers:direct"),
        TemplateMember("hysteria2", ROUTE_RELAYS)])
    for template in (own, await estate.builtin("basic")):
        for language in ("ru", "en"):
            with use_locale(language):
                text = write_template(template, ["ru1"])
                doc, problems = parse_template(text)
            assert not problems and doc.order == template.order and doc.version == template_version(template)
            assert apply_document(doc, template) == template and template_changes(template, apply_document(doc, template)) == []


async def test_what_the_text_says_of_the_servers_and_the_order(estate: _TplEstate) -> None:  # noqa: F811
    template = await estate.make("basic")
    text = write_template(template, ["ru1"])
    assert "порядок: по серверам" in text and "vless-tcp" in text and "| все серверы" in text
    for line, route in (("vless | all servers", "all"), ("xhttp-base | relay:ru1 + напрямую", "servers:direct,relay:ru1"),
                        ("hy2 | direct + relay:ru1 + relay:ru1", "servers:direct,relay:ru1"), ("vless-xhttp-multi | все серверы", "all")):
        doc, problems = parse_template(_text(line, order="by protocol"))
        assert not problems and [m.route for m in doc.members] == [route] and doc.order == ORDER_PROTOCOL
    for line in ("vless | все серверы + relay:ru1", "vless | direct +", "vless | везде"):
        _doc, problems = parse_template(_text(line))
        assert [problem.error.key for problem in problems] == ["tpl_doc_err_route"], line
    _doc, problems = parse_template(_text("vless | напрямую", order="как-нибудь"))
    assert len(problems) == 1
    # No line: the order stays as it is; and it is a part of the version and of «было → стало».
    doc, _ = parse_template(_text("vless | all servers"))
    by_protocol = replace(template, order=ORDER_PROTOCOL)
    assert apply_document(doc, by_protocol).order == ORDER_PROTOCOL
    assert template_version(by_protocol) != template_version(template)
    changes = template_changes(template, by_protocol)
    assert [(c.name, c.old, c.new) for c in changes] == [("order", "по серверам", "по протоколам")]


async def test_the_factory_text_of_before_keeps_the_template_a_factory_one(estate: _TplEstate) -> None:  # noqa: F811
    """The text an admin saved from v3.9.0."""
    basic = await estate.builtin("basic")
    doc, problems = parse_template(
        "название: Базовая\n\nvless | напрямую\nhysteria2 | напрямую\nvless | все relay\nhysteria2 | relays")
    assert not problems and doc.members == OLD_FACTORY_MEMBERS["basic"]
    assert apply_document(doc, basic) == basic
    # By protocol it is another order of the keys, so it stays as it was written.
    by_protocol = replace(basic, order=ORDER_PROTOCOL)
    assert apply_document(doc, by_protocol).members == OLD_FACTORY_MEMBERS["basic"]


# ── the bot's screens ────────────────────────────────────────────────────────


async def _allow(*_args: object, **_kwargs: object) -> bool:
    return True


@pytest.fixture
async def screens(estate: _TplEstate, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: F811
    monkeypatch.setattr(panel, "ensure_private_callback", _allow)
    monkeypatch.setattr(panel, "ensure_private_message", _allow)
    for name in ("ru1", "ru2"):
        await estate.add_relay(name, in_subscriptions=name == "ru1")
    services = SimpleNamespace(users=_Users(), key_templates=estate.svc, settings=estate.settings, relays=estate.relays,
                               key_bundles=estate.service)

    async def press(handler: Any, data: str, state: Any = None) -> _Callback:
        assert len(data.encode()) <= 64, data
        callback = _Callback(data)
        await handler(callback, services=services, state=state)
        for _text, markup in callback.message.edits:
            assert markup is None or all(len(one.encode()) <= 64 for one in _callbacks(markup))
        return callback

    return press


def _pressed(markup: Any, label: str) -> str:
    return next(b.callback_data for row in markup.inline_keyboard for b in row if b.text == label)


def _labels(markup: Any) -> list[str]:
    return [b.text for row in markup.inline_keyboard for b in row]


async def _members(estate: _TplEstate, template_id: int) -> list[tuple[str, str, str | None]]:  # noqa: F811
    return [(m.member, m.route, m.name) for m in (await estate.svc.template(ADMIN, template_id)).template.members]


async def test_the_key_and_its_servers_change_in_their_place(estate: _TplEstate, screens: Any) -> None:  # noqa: F811
    template = await estate.make("basic", members=[
        TemplateMember("xray_tcp", ROUTE_ALL, "Дом {n}"), TemplateMember("hysteria2", ROUTE_ALL)])
    state = _State()
    card = await screens(panel.tpl_member, f"tpl:mi:{template.id}:0", state)
    assert "VLESS TCP · Все серверы" in card.message.edits[-1][0]

    keys = await screens(panel.tpl_member_key, _pressed(card.message.edits[-1][1], "🔑 Сменить ключ"), state)
    assert _labels(keys.message.edits[-1][1])[:-1] == [t(f"tpl_member_{member}") for member in MEMBERS]
    done = await screens(panel.tpl_member_key, _pressed(keys.message.edits[-1][1], "VLESS XHTTP · Базовый"), state)
    assert done.answers[-1] == (t("tpl_saved"), None)
    assert await _members(estate, template.id) == [("xray_http_base", ROUTE_ALL, "Дом {n}"), ("hysteria2", ROUTE_ALL, None)]
    # The same key twice on the same servers is refused, and nothing changes.
    keys = await screens(panel.tpl_member_key, _pressed(done.message.edits[-1][1], "🔑 Сменить ключ"), state)
    twice = await screens(panel.tpl_member_key, _pressed(keys.message.edits[-1][1], "Hysteria2"), state)
    assert twice.answers[-1] == (t("tpl_err_duplicate", member="Hysteria2", route="все серверы"), True)

    servers = await screens(panel.tpl_member_servers, _pressed(done.message.edits[-1][1], "🖥 Сменить серверы"), state)
    assert _labels(servers.message.edits[-1][1])[:6] == [
        "✅ Все серверы", "Только main", "Все relay", "Relay в РФ", "Relay за рубежом", "Выбрать…"]
    done = await screens(panel.tpl_member_servers, _pressed(servers.message.edits[-1][1], "Только main"), state)
    assert await _members(estate, template.id) == [("xray_http_base", ROUTE_DIRECT, "Дом {n}"), ("hysteria2", ROUTE_ALL, None)]


async def test_servers_are_ticked_one_by_one(estate: _TplEstate, screens: Any) -> None:  # noqa: F811
    template = await estate.make("basic", members=[TemplateMember("xray_tcp", ROUTE_ALL), TemplateMember("hysteria2", ROUTE_ALL)])
    state = _State()
    mark = members_mark(template.members)
    pick = await screens(panel.tpl_member_servers, f"tpl:ms:{template.id}:1:{mark}:c", state)
    markup = pick.message.edits[-1][1]
    # What all the servers were: main and the relay in subscriptions; the other one says why it is not.
    assert _labels(markup)[:3] == ["✅ main", "✅ relay ru1", "▫️ relay ru2 — не в подписках"]
    for label in ("▫️ relay ru2 — не в подписках", "✅ main"):
        pick = await screens(panel.tpl_servers_pick, _pressed(markup, label), state)
        markup = pick.message.edits[-1][1]
    assert _labels(markup)[:3] == ["▫️ main", "✅ relay ru1", "✅ relay ru2 — не в подписках"]
    assert await _members(estate, template.id) == [("xray_tcp", ROUTE_ALL, None), ("hysteria2", ROUTE_ALL, None)], "not saved yet"
    done = await screens(panel.tpl_servers_pick, _pressed(markup, "✅ Готово"), state)
    assert done.answers[-1] == (t("tpl_saved"), None)
    assert (await _members(estate, template.id))[1] == ("hysteria2", "servers:relay:ru1,relay:ru2", None)
    # The same «Готово» again: the choice is over.
    again = await screens(panel.tpl_servers_pick, _pressed(markup, "✅ Готово"), state)
    assert again.answers[-1] == (t("tpl_err_moved"), True)

    # The last tick stays; and one server is its own route.
    pick = await screens(panel.tpl_member_servers, f"tpl:ms:{template.id}:1:{members_mark((await estate.templates.get(template.id)).members)}:c", state)  # type: ignore[union-attr]
    pick = await screens(panel.tpl_servers_pick, _pressed(pick.message.edits[-1][1], "✅ relay ru2 — не в подписках"), state)
    last = await screens(panel.tpl_servers_pick, _pressed(pick.message.edits[-1][1], "✅ relay ru1"), state)
    assert last.answers[-1] == (t("tpl_err_no_servers"), True)
    await screens(panel.tpl_servers_pick, _pressed(pick.message.edits[-1][1], "✅ Готово"), state)
    assert (await _members(estate, template.id))[1] == ("hysteria2", "relay:ru1", None)


async def test_a_key_is_added_on_chosen_servers(estate: _TplEstate, screens: Any) -> None:  # noqa: F811
    template = await estate.make("basic", members=[TemplateMember("xray_tcp", ROUTE_ALL)])
    state = _State()
    servers = await screens(panel.tpl_member_add_route, f"tpl:ma:{template.id}:{MEMBERS.index('hysteria2')}", state)
    assert _labels(servers.message.edits[-1][1])[0] == "Все серверы"
    pick = await screens(panel.tpl_member_add_done, _pressed(servers.message.edits[-1][1], "Выбрать…"), state)
    assert _labels(pick.message.edits[-1][1])[:2] == ["✅ main", "▫️ relay ru1"]
    pick = await screens(panel.tpl_servers_pick, _pressed(pick.message.edits[-1][1], "▫️ relay ru1"), state)
    await screens(panel.tpl_servers_pick, _pressed(pick.message.edits[-1][1], "✅ Готово"), state)
    assert await _members(estate, template.id) == [("xray_tcp", ROUTE_ALL, None), ("hysteria2", "servers:direct,relay:ru1", None)]


async def test_a_button_of_an_old_message_touches_no_other_key(estate: _TplEstate, screens: Any) -> None:  # noqa: F811
    template = await estate.make("basic", members=[TemplateMember("xray_tcp", ROUTE_ALL), TemplateMember("hysteria2", ROUTE_ALL)])
    state = _State()
    old = (await screens(panel.tpl_member, f"tpl:mi:{template.id}:1", state)).message.edits[-1][1]
    pick = await screens(panel.tpl_member_servers, f"tpl:ms:{template.id}:1:{members_mark(template.members)}:c", state)
    ticked = await screens(panel.tpl_servers_pick, _pressed(pick.message.edits[-1][1], "✅ relay ru1"), state)
    # Someone moves the keys meanwhile.
    moved = [TemplateMember("hysteria2", ROUTE_ALL), TemplateMember("xray_tcp", ROUTE_ALL)]
    await estate.svc.update(ADMIN, template.id, members=moved)
    now = await _members(estate, template.id)
    stale = [
        (panel.tpl_member_key, _pressed(old, "🔑 Сменить ключ") + ":2"), (panel.tpl_member_key, _pressed(old, "🔑 Сменить ключ")),
        (panel.tpl_member_servers, _pressed(old, "🖥 Сменить серверы") + ":d"),
        (panel.tpl_member_servers, _pressed(old, "🖥 Сменить серверы") + ":c"),
        (panel.tpl_member_change, _pressed(old, t("btn_tpl_member_remove"))), (panel.tpl_member_change, _pressed(old, t("btn_tpl_up"))),
        (panel.tpl_member_change, f"tpl:mx:{template.id}:1"),  # a button of v3.9.0 carries no mark
        (panel.tpl_member_name_ask, _pressed(old, t("btn_tpl_member_name"))),
        (panel.tpl_servers_pick, _pressed(ticked.message.edits[-1][1], "✅ Готово")),
    ]
    for handler, data in stale:
        refused = await screens(handler, data, state)
        assert refused.answers[-1] == (t("tpl_err_moved"), True), data
        assert await _members(estate, template.id) == now


async def test_the_order_is_switched_from_the_card(estate: _TplEstate, screens: Any) -> None:  # noqa: F811
    template = await estate.make("basic", members=[TemplateMember("xray_tcp", ROUTE_ALL), TemplateMember("hysteria2", ROUTE_ALL)])
    bundle = await estate.create_from(template)
    before = list(await estate.served(bundle))
    state = _State()
    card = await screens(panel.tpl_card, f"tpl:t:{template.id}", state)
    text, markup = card.message.edits[-1]
    assert t("tpl_order_one_server") not in text
    ask = await screens(panel.tpl_order, _pressed(markup, "↕️ Порядок: по серверам"), state)
    assert ask.message.edits[-1][0] == t("tpl_confirm_names", count=1) and list(await estate.served(bundle)) == before
    await screens(panel.tpl_confirm_names, f"tpl:cf:{template.id}", state)
    after = await estate.served(bundle)
    assert list(after) == [before[0], before[2], before[1], before[3]]
    card = await screens(panel.tpl_card, f"tpl:t:{template.id}", state)
    assert "↕️ Порядок: по протоколам" in _labels(card.message.edits[-1][1])

    # Only keys of one server: the list decides, and the card says so.
    await estate.svc.update(ADMIN, template.id, confirmed=True, members=[
        TemplateMember("xray_tcp", "relay:ru1"), TemplateMember("hysteria2", ROUTE_DIRECT)])
    card = await screens(panel.tpl_card, f"tpl:t:{template.id}", state)
    assert t("tpl_order_one_server") in card.message.edits[-1][0]


async def test_a_waiting_order_is_not_saved_over_a_later_change(estate: _TplEstate, screens: Any) -> None:  # noqa: F811
    template = await estate.make("basic", members=[TemplateMember("xray_tcp", ROUTE_ALL), TemplateMember("hysteria2", ROUTE_ALL)])
    await estate.create_from(template)
    state = _State()
    await screens(panel.tpl_order, f"tpl:ord:{template.id}:p", state)
    await estate.svc.update(ADMIN, template.id, name="Другое имя")
    refused = await screens(panel.tpl_confirm_names, f"tpl:cf:{template.id}", state)
    assert refused.answers and refused.answers[-1][1] is True
    assert (await estate.svc.template(ADMIN, template.id)).template.order == ORDER_SERVER


def test_every_button_fits_telegram() -> None:
    """The longest there can be: a template and a key of nine and three digits, a relay of 32 letters."""
    relay = "r" * 32
    members = tuple(TemplateMember(m, f"relay:{relay}") for m in MEMBERS)
    template = SimpleNamespace(id=999_999_999, members=members)
    markups = [member_keyboard(template, 4, removable=True), members_keyboard(template),  # type: ignore[arg-type]
               servers_pick_keyboard("f" * 8, [(relay, False)], [relay], f"tpl:ms:999999999:39:{'f' * 8}"),
               member_servers_keyboard(f"tpl:ms:999999999:39:{'f' * 8}", "tpl:m:999999999", servers_route([None, relay]))]
    for markup in markups:
        for data in _callbacks(markup):
            assert len(data.encode()) <= 64, data
    assert route_label(servers_route([None, "main"])) == "main + relay main"


def test_the_seeded_lists_are_the_factory_ones() -> None:
    for kind, raw in BUILTIN_TEMPLATE_MEMBERS.items():
        assert parse_members(raw) == FACTORY_MEMBERS[kind] and raw == dump_members(FACTORY_MEMBERS[kind])
        assert parse_members(V49_TEMPLATE_MEMBERS[kind]) == OLD_FACTORY_MEMBERS[kind]
