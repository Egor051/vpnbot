"""«⚡️ Авто» (docs/subscription.md): a subscription as whole configs of Xray, which Happ and INCY get instead of links
once its template says so. Who gets them, what «Авто» chooses from, how a routing profile is written into them, and
the switch. The documents themselves are in tests/fixtures/subscription_formats; the real core takes them, and runs
what the bot serves, in the job setup-e2e (tests/e2e/check_apps.py)."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Mapping
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import aiosqlite
import pytest
from access_world import ADMIN, ANN, NOW, World
from test_client_nodes import QUIC, TCP
from test_key_bundle_reconcile import _Users
from test_key_templates import _TplEstate
from test_key_templates import estate as estate
from test_relay_subscriptions import _Callback, _callbacks
from test_subscription_formats import BOX, CLASH, PUBLIC_KEY, STOPPED, keys_in, on_file
from test_subscription_reason import Answer, fetch

from bot.handlers import admin_key_templates as panel
from db.database import Database
from i18n import t
from models.dto import KeyBundle, ServerPolicy
from models.enums import KeyBundleKind, VpnKeyType
from repositories.key_templates import KeyTemplateRepository
from repositories.routing_profiles import RoutingRepository
from services import routing_profiles as rp
from services.client_nodes import Xhttp
from services.errors import AccessDenied
from services.geo_serving import META_OWN, OWN_WRITTEN_MAX, OwnCategory, own_written
from services.key_naming import key_member_name
from services.key_templates import ROUTE_DIRECT, TemplateMember
from services.routing_profiles import RoutingChoice, RoutingSettings
from subscription_server import render
from subscription_server.formats import Format, write
from subscription_server.render import balanced
from subscription_server.xray_config import KEYS_MAX, LAN, document

HAPP, INCY, TUN, ANY = ({"User-Agent": agent} for agent in ("Happ/3.1.0", "INCY/2.4/ios", "v2raytun/ios", "curl/8"))
AUTO = "⚡️ Авто"


@pytest.fixture
async def world(tmp_path: Path) -> AsyncIterator[World]:
    world = await World.open(tmp_path, subscription_rate_limit_seconds=0)
    yield world
    await world.db.close()


async def _issued(world: World, *, auto: bool = True) -> KeyBundle:
    """VLESS TCP, Hysteria2 and the three XHTTP on one server."""
    bundle = await world.bundle(kind=KeyBundleKind.EXTENDED)
    await _switch(world, bundle, auto)
    return bundle


async def _switch(world: World, bundle: KeyBundle, on: bool) -> None:
    assert bundle.template_id is not None
    await KeyTemplateRepository(world.db).set_auto(bundle.template_id, on, now=NOW)


def _configs(answer: Answer) -> dict[str, dict[str, Any]]:
    assert answer.status == 200 and answer.headers["Content-Type"] == "application/json; charset=utf-8"
    return {config["remarks"]: config for config in json.loads(answer.body)}


# ── who gets it ───────────────────────────────────────────────────────────────


async def test_happ_and_incy_get_configs_once_the_template_says_so(world: World) -> None:
    bundle = await _issued(world, auto=False)
    apps = (HAPP, INCY, TUN, {"User-Agent": "v2rayNG/1.9"}, CLASH, BOX, ANY)
    before = [await fetch(world, bundle, app) for app in apps]
    by_path = await fetch(world, bundle, ANY, "/xray")
    assert before[0] == before[1] == before[-1], "links, until the owner switches it on"
    assert list(_configs(by_path)) == [AUTO, *keys_in(before[0])], "the path gives them to anyone"

    await _switch(world, bundle, True)
    assert [await fetch(world, bundle, app) for app in (HAPP, INCY)] == [by_path] * 2 == [await fetch(world, bundle, ANY, "/xray")] * 2
    assert [await fetch(world, bundle, app) for app in apps[2:]] == before[2:], "the others notice nothing"
    assert await fetch(world, bundle, HAPP, "/base64") == before[0], "the path is stronger than the switch"

    await _switch(world, bundle, False)
    assert [await fetch(world, bundle, app) for app in apps] == before, "byte for byte"


async def test_with_nothing_to_choose_from_the_links_stay(world: World) -> None:
    bundle = await _issued(world)
    (tcp,) = [key for key in await world.bundles_repo.list_keys_of_bundle(bundle.id) if key_member_name(key) == "xray_tcp"]
    await world.access.pause_key(ADMIN, tcp.id)
    links = await fetch(world, bundle, HAPP)
    assert links == await fetch(world, bundle, ANY) and len(links.lines) == 4
    assert list(_configs(await fetch(world, bundle, HAPP, "/xray"))) == keys_in(links), "every key, and no «Авто»"


async def test_a_subscription_of_hundreds_of_keys_keeps_its_links(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """All of the rules stand in every config: an answer without an end would be megabytes."""
    bundle = await _issued(world)
    links, whole = [await fetch(world, bundle, app) for app in (ANY, HAPP)]
    monkeypatch.setattr(render, "KEYS_MAX", 5)
    assert await fetch(world, bundle, HAPP) == whole and len(links.lines) == 5
    monkeypatch.setattr(render, "KEYS_MAX", 4)
    assert await fetch(world, bundle, HAPP) == links, "and none of them is lost"

    body, count = write(Format.XRAY, (replace(TCP, name=str(n)) for n in range(KEYS_MAX + 1)), auto="")
    assert [config["remarks"] for config in json.loads(body)] == [str(n) for n in range(KEYS_MAX)] and count == KEYS_MAX


async def test_no_servers_are_told_of_as_before(world: World) -> None:
    bundle = await _issued(world)
    await world.devices.set_limit(ADMIN, ANN, 1)
    phone, tablet = ({**HAPP, "X-HWID": hwid} for hwid in ("phone-0001", "tablet-0002"))
    assert AUTO in _configs(await fetch(world, bundle, phone))
    refused = "Лимит устройств: 1 из 1, отвяжите старое в боте"
    assert (await fetch(world, bundle, tablet)).reason == refused
    assert list(_configs(await fetch(world, bundle, tablet, "/xray"))) == [refused], "no path goes round the limit"

    await world.access.pause_bundle(ADMIN, bundle.id)
    assert (await fetch(world, bundle, phone)).reason == STOPPED
    said = await fetch(world, bundle, phone, "/xray")
    ((name, config),) = _configs(said).items()
    assert name == STOPPED and said.headers["announce"] and said.headers["Profile-Update-Interval"] == "1"
    assert config["outbounds"][0]["settings"]["address"] == "192.0.2.1", "nobody is there"


async def test_auto_takes_a_key_of_every_server_and_then_the_second_ones(world: World) -> None:
    """Not Hysteria2: a core older than 26 refuses the whole config for one. Not the other XHTTP: the same servers."""
    keys = await world.bundles_repo.list_keys_of_bundle((await _issued(world)).id)

    def chosen(*relays: str) -> list[str]:
        return [node.name for node in balanced(
            (replace(key, relay=relay), QUIC if key.key_type is VpnKeyType.HYSTERIA2 else replace(TCP, name=f"{relay} {key_member_name(key)}"))
            for relay in (None, *relays) for key in keys)]

    assert chosen() == ["None xray_tcp", "None xray_http_base"]
    assert chosen("r1", "r2") == [f"{relay} {member}" for member in ("xray_tcp", "xray_http_base") for relay in (None, "r1", "r2")]
    assert chosen(*(f"r{n}" for n in range(1, 6))) == [f"{relay} xray_tcp" for relay in (None, "r1", "r2", "r3", "r4", "r5")] + [
        "None xray_http_base", "r1 xray_http_base"], "eight at most"
    assert len(chosen(*(f"r{n}" for n in range(1, 12)))) == 8


# ── the routing profile in a config ───────────────────────────────────────────

ENTRY = {"protocol": "vless", "settings": {}}
PROFILE: dict[str, Any] = {
    "Name": "x", "GlobalProxy": "true", "RouteOrder": "block-direct-proxy", "DomainStrategy": "IPIfNonMatch",
    "BlockSites": ["domain:block"], "BlockIp": ["192.0.2.1"], "DirectSites": ["domain:direct"], "DirectIp": ["192.0.2.2"],
    "ProxySites": ["domain:proxy"], "ProxyIp": ["192.0.2.3"], "RemoteDNSType": "DoH", "RemoteDNSDomain": "https://dns.example/q",
    "RemoteDNSIP": "192.0.2.53", "DomesticDNSType": "DoU", "DomesticDNSDomain": "", "DomesticDNSIP": "192.0.2.54",
}
THROUGH_REMOTE = "dns → proxy"


def _config(rules: Mapping[str, Any] | None, servers: int = 1) -> dict[str, Any]:
    text = document([("Ключ", ENTRY)] * servers, [ENTRY] * servers, auto=AUTO, rules=rules)
    first: dict[str, Any] = json.loads(text)[0]
    return first


def _rules(config: dict[str, Any]) -> list[str]:
    """«what → where», in their order."""
    out = []
    for rule in config["routing"]["rules"]:
        what = [str(rule[name] if isinstance(rule[name], str) else ",".join(rule[name])) for name in ("inboundTag", "domain", "ip", "network") if name in rule]
        out.append(f"{' '.join(what)} → {rule.get('outboundTag') or rule['balancerTag']}")
    return out


@pytest.mark.parametrize(("changes", "strategy", "expected"), [
    pytest.param({}, "IPOnDemand", ["domain:block → block", "domain:direct → direct", "domain:proxy → proxy", "192.0.2.1 → block",
                                    "192.0.2.2 → direct", "192.0.2.3 → proxy"], id="addresses_only_after_every_site"),
    pytest.param({"DomainStrategy": "IPOnDemand"}, "IPOnDemand", ["domain:block → block", "192.0.2.1 → block", "domain:direct → direct",
                                                                  "192.0.2.2 → direct", "domain:proxy → proxy", "192.0.2.3 → proxy"], id="on_demand"),
    pytest.param({"DomainStrategy": "AsIs", "RouteOrder": "proxy-direct-block"}, "AsIs", [
        "domain:proxy → proxy", "192.0.2.3 → proxy", "domain:direct → direct", "192.0.2.2 → direct", "domain:block → block", "192.0.2.1 → block"], id="as_is_in_its_order"),
])
def test_the_order_and_the_strategy_of_the_profile(changes: dict[str, str], strategy: str, expected: list[str]) -> None:
    config = _config(PROFILE | changes)
    lan = f"{','.join(LAN)} → direct"
    assert config["routing"]["domainStrategy"] == strategy
    assert _rules(config) == ["dns 192.0.2.54 → direct", THROUGH_REMOTE, *expected, lan, "tcp,udp → proxy"]
    assert _rules(_config(PROFILE | changes, servers=2)) == [line.replace("→ proxy", "→ auto") for line in _rules(config)]


def test_the_ready_profile_in_a_whole_document() -> None:
    """The one a server starts with (services/routing_profiles.STARTER); the real core looks its categories up."""
    tcp = replace(TCP, uuid="00000000-0000-4000-8000-000000000001", public_key=PUBLIC_KEY)
    nodes = [tcp, replace(tcp, name="Дом XHTTP", xhttp=Xhttp("/path", "auto"))]
    text, count = write(Format.XRAY, nodes, auto=AUTO, balanced=nodes, rules=rp.STARTER)
    on_file("xray-rules.json", text)
    assert count == 2 and [config["remarks"] for config in json.loads(text)] == [AUTO, "Дом", "Дом XHTTP"]


def test_what_no_rule_names_goes_where_the_profile_says() -> None:
    assert _rules(_config(PROFILE))[-1] == "tcp,udp → proxy" and _rules(_config(PROFILE | {"GlobalProxy": "false"}))[-1] == "tcp,udp → direct"
    bare = _config(None)
    assert _rules(bare) == [THROUGH_REMOTE, f"{','.join(LAN)} → direct", "tcp,udp → proxy"], "no profile: everything but the home network"
    assert [out["tag"] for out in bare["outbounds"]] == ["proxy", "direct"], "nothing is blocked, so nothing to block with"
    assert [out["tag"] for out in _config(PROFILE, servers=2)["outbounds"]] == ["auto-1", "auto-2", "direct", "block"]


REMOTE, DOMESTIC = "https://dns.example/q", {"address": "192.0.2.54", "domains": ["domain:direct"], "skipFallback": True}
CLOUDFLARE = "https://cloudflare-dns.com/dns-query"


@pytest.mark.parametrize(("rules", "servers", "hosts", "queries"), [
    pytest.param(None, [CLOUDFLARE], {"cloudflare-dns.com": "1.1.1.1"}, [THROUGH_REMOTE], id="no_profile"),
    pytest.param(PROFILE, [REMOTE, DOMESTIC], {"dns.example": "192.0.2.53"}, ["dns 192.0.2.54 → direct", THROUGH_REMOTE], id="both"),
    pytest.param(PROFILE | {"DirectSites": []}, [REMOTE], {"dns.example": "192.0.2.53"}, ["dns 192.0.2.54 → direct", THROUGH_REMOTE], id="nothing_direct"),
    pytest.param(PROFILE | {"GlobalProxy": "false"}, ["192.0.2.54", {"address": REMOTE, "domains": ["domain:proxy"], "skipFallback": True}],
                 {"dns.example": "192.0.2.53"}, ["dns 192.0.2.54 → direct", THROUGH_REMOTE], id="the_rest_is_direct"),
    pytest.param(PROFILE | {"RemoteDNSType": "DoU"}, ["192.0.2.53", DOMESTIC], {}, ["dns 192.0.2.54 → direct", THROUGH_REMOTE], id="plain_remote"),
    pytest.param(PROFILE | {"DomesticDNSIP": "192.0.2.53", "RemoteDNSType": "DoU"}, ["192.0.2.53"], {}, [THROUGH_REMOTE], id="one_server_for_both"),
    pytest.param(PROFILE | {"DomesticDNSType": "DoH", "DomesticDNSDomain": "https://home.example/q"},
                 [REMOTE, DOMESTIC | {"address": "https://home.example/q"}], {"dns.example": "192.0.2.53", "home.example": "192.0.2.54"},
                 ["dns full:home.example → direct", THROUGH_REMOTE], id="domestic_by_name"),
    pytest.param(PROFILE | {"DomesticDNSType": "DoH", "DomesticDNSDomain": "https://home.example/q", "DomesticDNSIP": ""}, [REMOTE],
                 {"dns.example": "192.0.2.53"}, [THROUGH_REMOTE], id="nobody_knows_its_address"),
    pytest.param(PROFILE | {"DomesticDNSType": "DoH", "DomesticDNSDomain": "https://home.example/q", "DomesticDNSIP": "", "DnsHosts": {"home.example": "192.0.2.55"}},
                 [REMOTE, DOMESTIC | {"address": "https://home.example/q"}], {"dns.example": "192.0.2.53", "home.example": "192.0.2.55"},
                 ["dns full:home.example → direct", THROUGH_REMOTE], id="its_address_among_the_hosts"),
    pytest.param(PROFILE | {"DomesticDNSType": "DoH", "DomesticDNSDomain": "https://192.0.2.56/q"}, [REMOTE, DOMESTIC | {"address": "https://192.0.2.56/q"}],
                 {"dns.example": "192.0.2.53"}, ["dns 192.0.2.56 → direct", THROUGH_REMOTE], id="domestic_by_address"),
    pytest.param({"Name": "x"}, [CLOUDFLARE], {"cloudflare-dns.com": "1.1.1.1"}, [THROUGH_REMOTE], id="no_dns_in_the_profile"),
])
def test_the_names_of_direct_sites_are_asked_past_the_vpn(
    rules: dict[str, Any] | None, servers: list[object], hosts: dict[str, str], queries: list[str],
) -> None:
    config = _config(rules)
    assert (config["dns"]["servers"], config["dns"]["hosts"], config["dns"]["queryStrategy"]) == (servers, hosts, "UseIPv4")
    assert [line for line in _rules(config) if line.startswith(config["dns"]["tag"])] == queries


async def _profile(world: World, data: Mapping[str, Any], **settings: Any) -> None:
    routing = RoutingRepository(world.db)
    made = await routing.create(data, now=NOW, actor=ADMIN)
    await routing.save_settings(RoutingSettings(**({"on": True, "started_at": 1, "default": made.id} | settings)))


def _ruled(answer: Answer) -> set[bool]:
    """Whether the configs of an answer know the direct sites of PROFILE."""
    return {any("domain:direct" in rule.get("domain", ()) for rule in config["routing"]["rules"]) for config in _configs(answer).values()}


async def test_the_rules_a_subscription_has_stand_in_every_config(world: World) -> None:
    """The template, the person and the common switch choose, as they do for the header."""
    bundle = await _issued(world)
    assert bundle.template_id is not None
    templates = KeyTemplateRepository(world.db)
    assert _ruled(await fetch(world, bundle, HAPP)) == {False}
    await _profile(world, PROFILE)
    for app, path in ((HAPP, ""), (INCY, ""), (ANY, "/xray")):
        answer = await fetch(world, bundle, app, path)
        assert _ruled(answer) == {True}, app
        assert ("routing" in answer.headers) is (app is not ANY), "the app takes the geo files from there"
    await world.bundles_repo.set_routing(bundle.id, none=True, stopped_at=1, now=NOW)
    assert _ruled(await fetch(world, bundle, HAPP)) == {False}, "the person switched them off"
    await world.bundles_repo.set_routing(bundle.id, none=False, stopped_at=0, now=NOW)
    await templates.set_routing(bundle.template_id, RoutingChoice(none=True, stopped_at=1), now=NOW)
    assert _ruled(await fetch(world, bundle, HAPP)) == {False}, "the template has none"
    await templates.set_routing(bundle.template_id, RoutingChoice(), now=NOW)
    assert _ruled(await fetch(world, bundle, HAPP)) == {True}
    await RoutingRepository(world.db).save_settings(RoutingSettings(on=False, started_at=1, stopped_at=1))
    assert _ruled(await fetch(world, bundle, HAPP)) == {False}


@pytest.mark.parametrize("data", [
    pytest.param(PROFILE | {"RouteOrder": "no"}, id="bad_field"),
    pytest.param(PROFILE | {"DirectSites": ["domain:direct", "geosite:my-shops"]}, id="own_category_without_our_files"),
])
async def test_rules_the_header_cannot_say_are_not_written_either(world: World, caplog: pytest.LogCaptureFixture, data: dict[str, Any]) -> None:
    """The app would have no geo files for them, and a category its files do not have stops the whole config."""
    bundle = await _issued(world)
    links = keys_in(await fetch(world, bundle, ANY))
    await world.db.set_meta(META_OWN, json.dumps({"my-shops": {"sites": ["domain:shop.example"], "ip": []}}))
    await _profile(world, data)
    with caplog.at_level(logging.WARNING, logger="subscription_server.render"):
        answer = await fetch(world, bundle, HAPP)
    assert _ruled(answer) == {False} and list(_configs(answer)) == [AUTO, *links] and "routing" not in answer.headers
    said = [record.getMessage() for record in caplog.records if record.name == "subscription_server.render"]
    assert len(said) == 2 and "cannot be written into the configs" in said[0] and "cannot be sent" in said[1]


def test_an_own_category_is_written_entry_by_entry(caplog: pytest.LogCaptureFixture) -> None:
    own = {"my-shops": OwnCategory("my-shops", ("domain:shop.example", "full:a.example"), ("192.0.2.7",)),
           "my-many": OwnCategory("my-many", tuple(f"domain:s{n}.example" for n in range(OWN_WRITTEN_MAX - 1)))}
    data = {"Name": "x", "DirectSites": ["geosite:category-ru", "geosite:my-shops"], "DirectIp": ["geoip:my-shops"]}
    assert own_written(data, own) | {"Name": "x"} == {
        "Name": "x", **{name: [] for name in ("ProxySites", "ProxyIp", "BlockSites", "BlockIp")},
        "DirectSites": ["geosite:category-ru", "domain:shop.example", "full:a.example"], "DirectIp": ["192.0.2.7"]}
    assert own_written({"Name": "x", "DirectSites": ["geosite:category-ru"]}, own) == {"Name": "x", "DirectSites": ["geosite:category-ru"]}
    with caplog.at_level(logging.WARNING, logger="services.geo_serving"):
        left = own_written({"Name": "x", "DirectSites": ["geosite:my-shops", "geosite:my-many", "geosite:my-gone", "domain:last"]}, own)
    assert left["DirectSites"] == ["domain:shop.example", "full:a.example", "domain:last"], "too many together, and one that is gone"
    assert [record.getMessage().split()[3] for record in caplog.records if record.name == "services.geo_serving"] == ["my-many"]


# ── the switch ────────────────────────────────────────────────────────────────


async def test_the_upgrade_switches_it_on_for_nobody(tmp_path: Path) -> None:
    from test_schema_upgrade_path import _materialise

    path = tmp_path / "vpn.db"
    await _materialise(path, 58)
    async with aiosqlite.connect(path) as conn:
        await conn.execute("INSERT INTO bundle_templates (name, kind, members, created_at, updated_at) VALUES ('Семья', 'basic', '[]', 'now', 'now')")
        await conn.commit()
    db = Database(path)
    await db.connect()
    try:
        await db.bootstrap()
        assert not any(template.auto for template in await KeyTemplateRepository(db).list_all())
    finally:
        await db.close()


async def test_a_copy_and_a_personal_template_keep_it(estate: _TplEstate) -> None:
    template = await estate.make("extended")
    bundle, other = await estate.create_from(template), await estate.create_from(template)
    row = await estate.svc.set_auto(ADMIN, template.id, True)
    assert row.template.auto and row.subscriptions == 2
    await estate.svc.update(ADMIN, template.id, name="Семья")
    assert (await estate.svc.template(ADMIN, template.id)).template.auto, "a change of anything else leaves it"
    assert (await estate.svc.copy(ADMIN, template.id)).auto and (await estate.svc.personal(ADMIN, bundle.id)).auto
    await estate.svc.set_auto(ADMIN, template.id, False)
    assert not (await estate.svc.personal(ADMIN, other.id)).auto
    with pytest.raises(AccessDenied):
        await estate.svc.set_auto(ANN, template.id, True)


async def test_the_card_has_the_switch(estate: _TplEstate, monkeypatch: pytest.MonkeyPatch) -> None:
    async def allow(*_args: object, **_kwargs: object) -> bool:
        return True

    monkeypatch.setattr(panel, "ensure_private_callback", allow)
    services: Any = SimpleNamespace(users=_Users(), key_templates=estate.svc, settings=estate.settings, relays=estate.relays)
    template = await estate.make("extended", members=(TemplateMember("xray_tcp", ROUTE_DIRECT), TemplateMember("xray_http_base", ROUTE_DIRECT)))
    await estate.create_from(template)

    async def pressed(handler: Any, data: str) -> tuple[str, list[str]]:
        callback = _Callback(data)
        await handler(callback, services)
        text, markup = callback.message.edits[-1]
        return text, _callbacks(markup)

    assert f"tpl:au:{template.id}" in (await pressed(panel.tpl_card, f"tpl:t:{template.id}"))[1]
    text, buttons = await pressed(panel.tpl_auto, f"tpl:au:{template.id}")
    assert t("tpl_auto_now_off", count=1) in text and t("tpl_auto_keys", count=2) in text and "VLESS TCP, VLESS XHTTP · Базовый" in text
    assert buttons == [f"tpl:aus:{template.id}:1", f"tpl:t:{template.id}"]
    text, buttons = await pressed(panel.tpl_auto_set, buttons[0])
    assert t("tpl_auto_now_on", count=1) in text and buttons == [f"tpl:aus:{template.id}:0", f"tpl:t:{template.id}"]
    assert (await estate.svc.template(ADMIN, template.id)).template.auto
    await pressed(panel.tpl_auto_set, f"tpl:aus:{template.id}:1")
    written: list[Any] = [item["details"] for item in estate.audit.items if item["action"] == "key_template_auto"]
    assert [(entry["on"], entry["subscriptions"]) for entry in written] == [(True, 1)], "a second press changes nothing"

    # Hidden on the only server: the screen says why the apps would get links all the same.
    estate.catalog.replace(replace(estate.catalog.snapshot, main=ServerPolicy(hidden=frozenset({template.id}))))
    assert t("tpl_auto_few", count=0) in (await pressed(panel.tpl_auto, f"tpl:au:{template.id}"))[0]
