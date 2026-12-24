"""The routing profiles themselves (services/routing_profiles.py, services/routing_document.py), no database.

* an import followed by an export gives the same object, the unknown fields too; the text sent
  back untouched changes nothing;
* each app gets its own form of the same rules, an unknown one nothing, and never more than 2048
  bytes of ASCII;
* everything wrong is said at once, in a text with its line; the text reads in both languages;
* «off» is said for one update period, and only to a subscription that had rules.
"""

from __future__ import annotations

import base64
import json
from typing import Any

import pytest

from i18n import t, use_locale
from services import routing_profiles as rp
from services.routing_document import Change, parse_profile, profile_changes, read_field, with_fields, write_profile
from services.routing_profiles import RoutingChoice, RoutingError, RoutingProfile, RoutingSettings, saying_off

HOUR = 3600


def _unpacked(value: str) -> dict[str, Any]:
    data = json.loads(base64.b64decode(value))
    assert isinstance(data, dict)
    return data


def _changed(**fields: Any) -> dict[str, Any]:
    return {**rp.STARTER, **fields}


# ── the starter, import and export ───────────────────────────────────────────


def test_the_starter_is_the_owners_profile_and_can_be_served() -> None:
    geo = "https://github.com/Loyalsoldier/v2ray-rules-dat/releases/latest/download"
    assert rp.STARTER == {
        "Name": "RU без VPN", "GlobalProxy": "true", "RouteOrder": "block-direct-proxy", "DomainStrategy": "IPIfNonMatch",
        "DirectSites": ["geosite:category-ru", "geosite:private", "geosite:category-ntp", "domain:2gis.com"],
        "DirectIp": ["geoip:ru", "geoip:private"], "ProxySites": [], "ProxyIp": [], "BlockSites": [], "BlockIp": [],
        "RemoteDNSType": "DoH", "RemoteDNSDomain": "https://cloudflare-dns.com/dns-query", "RemoteDNSIP": "1.1.1.1",
        "DomesticDNSType": "DoU", "DomesticDNSDomain": "https://dns.google/dns-query", "DomesticDNSIP": "77.88.8.8",
        "DnsHosts": {"cloudflare-dns.com": "1.1.1.1"}, "FakeDNS": "true",
        "Geoipurl": f"{geo}/geoip.dat", "Geositeurl": f"{geo}/geosite.dat"}
    assert rp.check(rp.STARTER) == [] and rp.straight_to_russia(rp.STARTER) and not rp.unknown_fields(rp.STARTER)


def test_an_import_and_an_export_lose_no_field() -> None:
    data = _changed(UseChunkFiles="true", New={"deep": [1, None, 2.5]}, LastUpdated="1700000000")
    link = rp.happ_value(data)
    packed = link.removeprefix("happ://routing/onadd/")
    for text in (link, packed, link.replace("onadd", "add"), link.replace("happ", "incy"), f" {link[:70]}\n{link[70:]} ",
                 packed.rstrip("="), packed.replace("+", "-").replace("/", "_"), json.dumps(data, indent=2)):
        read = rp.read_import(text)
        assert read == data and list(read) == list(data)
    assert rp.unknown_fields(data) == ("UseChunkFiles", "New")


@pytest.mark.parametrize(("text", "key"), [
    pytest.param("happ://routing/off", "rt_err_link_off", id="off"),
    pytest.param("https://example.net/profile.json", "rt_err_link", id="url"),
    pytest.param("happ://routing/onadd/eyJ!", "rt_err_link", id="alphabet"),
    pytest.param("happ://routing/onadd/eyJOYW1lIjoi", "rt_err_json", id="cut"),
    pytest.param("happ://routing/onadd/gICA", "rt_err_base64", id="not_text"),
    pytest.param('{"Name": ', "rt_err_json", id="json"),
    pytest.param('{"Name": NaN}', "rt_err_json", id="nan"),
    pytest.param("[" * 3000, "rt_err_link", id="no_object"),
    pytest.param('{"a":' * 3000 + "1" + "}" * 3000, "rt_err_json", id="deep"),
    pytest.param('{"rules": []}', None, id="json_of_something_else"),
    pytest.param(base64.b64encode(b'{"rules": []}').decode(), "rt_err_not_profile", id="another_app"),
])
def test_what_is_no_profile_is_refused(text: str, key: str | None) -> None:
    if key is None:
        assert [p.error.key for p in rp.check(rp.read_import(text))] == ["rt_err_name"]
        return
    with pytest.raises(RoutingError) as refused:
        rp.read_import(text)
    assert refused.value.key == key


def test_an_import_too_large_is_not_read() -> None:
    with pytest.raises(RoutingError) as refused:
        rp.read_import("A" * (rp.SOURCE_MAX + 1))
    assert refused.value.key == "rt_err_too_large"


# ── entries and checks ───────────────────────────────────────────────────────


@pytest.mark.parametrize(("typed", "kind", "stored"), [
    ("Example.COM.", "sites", "domain:example.com"), ("*.example.com", "sites", "domain:example.com"),
    ("пример.рф", "sites", "domain:xn--e1afmkfd.xn--p1ai"), ("full:www.example.com", "sites", "full:www.example.com"),
    ("GeoSite:Category-RU", "sites", "geosite:category-ru"), ("geosite:google@cn", "sites", "geosite:google@cn"),
    ("keyword:Bank", "sites", "keyword:bank"), (r"regexp:\.ru$", "sites", r"regexp:\.ru$"),
    ("GEOIP:RU", "ip", "geoip:ru"), ("geoip:!cn", "ip", "geoip:!cn"),
    ("192.0.2.7/24", "ip", "192.0.2.0/24"), ("2001:DB8::1", "ip", "2001:db8::1"),
])
def test_an_entry_is_stored_the_way_the_apps_read_it(typed: str, kind: str, stored: str) -> None:
    assert rp.read_entry(typed) == (kind, stored)


@pytest.mark.parametrize("typed", ["", "word", "geosite:", "geoip:ru cn", "192.0.2.300", "domain:", "https://example.com/x", "a" * 201])
def test_an_entry_no_app_would_read_is_refused(typed: str) -> None:
    with pytest.raises(RoutingError):
        rp.read_entry(typed)


def test_every_problem_of_a_profile_is_found_at_once() -> None:
    bad = _changed(Name=" x", GlobalProxy="maybe", RouteOrder="direct-proxy", DomainStrategy="ip", DirectSites="geosite:ru",
                   ProxyIp=["geosite:ru"], RemoteDNSType="DoT", DomesticDNSIP="dns", DnsHosts={"a b": "192.0.2.1"},
                   Geoipurl="http://example.net/geoip.dat", RemoteDNSDomain="cloudflare")
    assert {p.field for p in rp.check(bad)} == {
        "Name", "GlobalProxy", "RouteOrder", "DomainStrategy", "DirectSites", "ProxyIp", "RemoteDNSType", "RemoteDNSDomain",
        "DomesticDNSIP", "DnsHosts", "Geoipurl"}
    # What an app wrote itself is not made prettier: a bare word, a boolean, a missing list.
    assert rp.check({"Name": "x", "GlobalProxy": True, "DirectSites": ["vk", "ya.ru"]}) == []


def test_a_profile_longer_than_the_header_is_refused() -> None:
    longest = _changed(DirectSites=[f"domain:site-number-{i}.example.net" for i in range(60)])
    (problem,) = rp.check(longest)
    assert problem.error.key == "rt_err_size" and problem.error.params["max"] == 2048
    with pytest.raises(RoutingError):
        rp.header_value("happ", RoutingProfile(1, longest), v2raytun=False)


# ── the apps ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("agent", "client"), [
    ("Happ/3.1.0", "happ"), ("happ/2.0/android/1", "happ"), ("INCY/2.4.1/ios", "incy"), ("v2raytun/ios", "v2raytun"),
    ("v2RayTun/android 5.1", "v2raytun"), ("Happy/1.0", None), ("Mozilla/5.0 (Happ/3.1.0)", None), ("v2rayNG/1.9", None), ("", None),
    (None, None),
])
def test_an_app_is_known_by_the_start_of_its_user_agent(agent: str | None, client: str | None) -> None:
    assert rp.client_of(agent) == client


def test_each_app_gets_its_own_form_of_the_rules() -> None:
    profile = RoutingProfile(1, rp.STARTER)
    happ, incy = (rp.header_value(client, profile, v2raytun=False) for client in ("happ", "incy"))
    assert happ is not None and incy is not None
    assert happ == f"happ://routing/onadd/{incy}" and _unpacked(incy) == rp.STARTER
    assert happ.isascii() and len(happ) <= 2048 and b'": ' not in base64.b64decode(incy)
    assert rp.header_value(None, profile, v2raytun=True) is None
    assert rp.header_value("v2raytun", profile, v2raytun=False) is None, "off until somebody checks it in the real app"
    assert (rp.off_value("happ"), rp.off_value("incy"), rp.off_value("v2raytun"), rp.off_value(None)) == (
        "happ://routing/off", "off", None, None)


def test_v2raytun_gets_the_rules_in_its_own_form_or_the_admins_export() -> None:
    data = _changed(BlockSites=["geosite:category-ads-all"], GlobalProxy="false")
    made = _unpacked(rp.header_value("v2raytun", RoutingProfile(1, data), v2raytun=True) or "")
    assert made == rp.v2raytun_object(data) and made["name"] == "RU без VPN" and made["domainStrategy"] == "IPIfNonMatch"
    assert [(r["outboundTag"], r.get("domain") or r.get("ip") or r.get("network")) for r in made["rules"]] == [
        ("block", ["geosite:category-ads-all"]), ("direct", rp.STARTER["DirectSites"]), ("direct", rp.STARTER["DirectIp"]),
        ("direct", "tcp,udp")], "a rule with both sites and addresses would need both to match"
    export = base64.b64encode(json.dumps({"name": "mine", "rules": [{"outboundTag": "direct"}]}).encode()).decode()
    own = RoutingProfile(1, data, v2raytun=rp.read_v2raytun(f"{export[:20]}\n{export[20:]}"))
    assert rp.header_value("v2raytun", own, v2raytun=True) == export
    for text, key in (("{}", "rt_err_json"), (rp.packed(rp.STARTER), "rt_err_not_v2raytun"), ("?", "rt_err_base64")):
        with pytest.raises(RoutingError) as refused:
            rp.read_v2raytun(text)
        assert refused.value.key == key


def test_a_change_moves_last_updated_and_never_the_name() -> None:
    old = _changed(LastUpdated="2000")
    new = rp.touched(_changed(Name="another", FakeDNS="false"), old, 1000)
    assert (new["Name"], new["LastUpdated"], new["FakeDNS"]) == ("RU без VPN", "2001", "false"), "later even with a clock behind"
    assert rp.touched(_changed(LastUpdated="1"), old, 9000) == old, "nothing changed: the apps load no file again"
    assert rp.touched(rp.STARTER, None, 5000)["LastUpdated"] == "5000"


# ── «off» ────────────────────────────────────────────────────────────────────

NONE = RoutingChoice()
ON, OFF = RoutingSettings(on=True, started_at=100, default=1), RoutingSettings(started_at=100, stopped_at=1000, default=1)


@pytest.mark.parametrize(("settings", "template", "own", "created", "now", "said"), [
    pytest.param(OFF, NONE, NONE, 0, 1000, True, id="switched_off"),
    pytest.param(OFF, NONE, NONE, 0, 1000 + 7 * HOUR - 1, True, id="last_moment"),
    pytest.param(OFF, NONE, NONE, 0, 1000 + 7 * HOUR, False, id="over"),
    pytest.param(OFF, NONE, NONE, 1001, 1500, False, id="made_after"),
    pytest.param(RoutingSettings(), NONE, NONE, 0, 1000, False, id="never_on"),
    pytest.param(ON, RoutingChoice(none=True, stopped_at=900), NONE, 0, 1000, True, id="template"),
    pytest.param(ON, RoutingChoice(none=True, stopped_at=50), NONE, 0, 1000, False, id="template_without_from_the_start"),
    pytest.param(ON, RoutingChoice(none=True), RoutingChoice(stopped_at=950), 0, 1000, True, id="moved_to_such_a_template"),
    pytest.param(ON, NONE, RoutingChoice(none=True, stopped_at=900), 0, 1000, True, id="own"),
    pytest.param(OFF, NONE, RoutingChoice(none=True, stopped_at=60), 0, 1000, False, id="own_long_before"),
    pytest.param(OFF, RoutingChoice(none=True, stopped_at=950), RoutingChoice(none=True, stopped_at=200), 0, 200 + 8 * HOUR, False,
                 id="the_first_cause_counts"),
])
def test_off_is_said_for_one_period_to_whoever_had_rules(
    settings: RoutingSettings, template: RoutingChoice, own: RoutingChoice, created: int, now: int, said: bool,
) -> None:
    assert saying_off(settings, template, own, created=created, now=now, period=6 * HOUR) is said


def test_a_damaged_setting_is_off() -> None:
    settings = RoutingSettings(on=True, started_at=5, stopped_at=3, default=2, v2raytun=True)
    assert rp.read_settings(settings.as_json()) == settings
    for raw in (None, "", "[]", "{", '{"on": 1, "default": "x", "stopped_at": -4, "started_at": true}'):
        assert rp.read_settings(raw) == RoutingSettings()


# ── the text ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("language", ["ru", "en"])
def test_a_text_sent_back_untouched_changes_nothing(language: str) -> None:
    odd = {"Name": "x", "DirectSites": ["vk", "GEOSITE:ru"], "GlobalProxy": True, "Extra": [1], "RemoteDns": "192.0.2.1",
           "DirectIp": ["192.0.2.7/24"]}
    for data in (rp.STARTER, odd, {"Name": "x"}):
        with use_locale(language):
            text = write_profile(data)
        with use_locale("en" if language == "ru" else "ru"):
            doc, problems = parse_profile(text, data, named=True)
        assert not problems and doc.data == data and list(doc.data) == list(data)
        assert doc.version == rp.version(data)
    assert "# " + t("rt_doc_unknown", fields="Extra") in write_profile(odd)


def test_a_changed_text_changes_what_it_says_and_nothing_else() -> None:
    data = _changed(Extra=1)
    text = write_profile(data)
    for old, new in (("остальное: через VPN", "остальное: Напрямую"), ("блокировать, напрямую, через VPN", "напрямую, блокировать, VPN"),
                     ("fakedns: да", "fakedns: НЕТ"), ("dns vpn: DoH https://cloudflare-dns.com/dns-query 1.1.1.1", "dns vpn: dou 192.0.2.53"),
                     ("cloudflare-dns.com = 1.1.1.1", ""), ("geosite:category-ntp", "example.com")):
        assert old in text, old
        text = text.replace(old, new)
    text += "блокировать | 192.0.2.0/24\nблок | geosite:category-ads-all\n"
    doc, problems = parse_profile(text, data, named=True)
    assert not problems
    assert doc.data == {**data, "GlobalProxy": "false", "RouteOrder": "direct-block-proxy", "FakeDNS": "false", "RemoteDNSType": "DoU",
                        "RemoteDNSDomain": "", "RemoteDNSIP": "192.0.2.53", "DnsHosts": {},
                        "DirectSites": ["geosite:category-ru", "geosite:private", "domain:example.com", "domain:2gis.com"],
                        "BlockSites": ["geosite:category-ads-all"], "BlockIp": ["192.0.2.0/24"]}
    changes = profile_changes(data, doc.data)
    assert [c.name for c in changes if c.what == "field"] == ["rest", "order", "fakedns", "dns_remote", "hosts"]
    assert Change("added", "block", new="192.0.2.0/24") in changes and Change("removed", "direct", old="geosite:category-ntp") in changes
    assert profile_changes(data, {**data, "Extra": 2, "LastUpdated": "5"}) == [Change("other", "Extra")]


def test_every_error_of_a_text_is_said_with_its_line() -> None:
    text = "\n".join([
        "маршрутизация: Другой", "остальное: блокировать", "порядок: напрямую, напрямую, VPN", "стратегия: быстро", "fakedns: возможно",
        "dns vpn: DoH DoU", "dns адреса: просто имя", "geosite:category-ru", "цвет: синий", "просто строка", "мимо | example.com",
        "напрямую | не сайт", "напрямую | example.com", "напрямую | example.com", "fakedns: да"])
    _, problems = parse_profile(text, rp.STARTER, named=True)
    assert [(p.line, p.error.key) for p in problems] == [
        (1, "rt_doc_err_name"), (2, "tpl_doc_err_value"), (3, "rt_doc_err_order"), (4, "tpl_doc_err_value"), (5, "tpl_doc_err_value"),
        (6, "rt_doc_err_dns"), (7, "rt_doc_err_host"), (8, "rt_doc_err_line"), (9, "tpl_doc_err_field"), (10, "rt_doc_err_line"),
        (11, "tpl_doc_err_value"), (12, "rt_err_entry"), (14, "tpl_doc_err_twice"), (15, "tpl_doc_err_twice")]
    _, problems = parse_profile("напрямую | example.com", rp.STARTER, named=True)
    assert [(p.line, p.error.key) for p in problems] == [(None, "tpl_doc_err_whole")], "a part of a text"
    # What only the whole shows, at the line of its field.
    _, problems = parse_profile("маршрутизация: x\ngeoip: http://example.net/geoip.dat", {}, named=False)
    assert [(p.line, p.error.key) for p in problems] == [(2, "rt_err_url")]


def test_one_field_reads_as_in_the_text() -> None:
    said, problems = read_field("dns_domestic", "DoU 192.0.2.1")
    data = with_fields({"Name": "x", "DomesticDns": "192.0.2.9"}, said)
    assert not problems and rp.dns_of(data, "domestic") == ("DoU", "", "192.0.2.1") and "DomesticDns" not in data
    assert [p.error.key for p in read_field("dns_remote", "a b")[1]] == ["rt_doc_err_dns"]
