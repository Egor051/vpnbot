"""The closed networks: a client of the VPN or of the SOCKS5 proxy reaches the internet
through the server, never the server itself or a private network behind it.

Three templates carry the list, each in its own syntax: ``acl`` of
deploy/hysteria/config.yaml, ``routing`` of deploy/xray/config.skeleton.json, the
``socks block`` rules of deploy/danted.conf.example (IPv4). Nothing generates one from
another, so the first thing to go wrong is one list edited alone: the main test here.
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import ipaddress
import json
import re
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from adapters.xray_config import apply_warp_send_through
from tests.test_hysteria_config_bandwidth import parse_block_mapping

ROOT = Path(__file__).resolve().parents[1]
HYSTERIA = ROOT / "deploy" / "hysteria" / "config.yaml"
XRAY = ROOT / "deploy" / "xray" / "config.skeleton.json"
DANTED = ROOT / "deploy" / "danted.conf.example"
SYNC = ROOT / "deploy" / "backend-config-sync.py"

IPV4 = [
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12",
    "192.0.0.0/24", "192.168.0.0/16", "198.18.0.0/15", "224.0.0.0/4", "240.0.0.0/4",
]
IPV6 = ["::/128", "::1/128", "fc00::/7", "fe80::/10", "ff00::/8"]


def hysteria_acl() -> list[str]:
    acl = parse_block_mapping(HYSTERIA.read_text(encoding="utf-8"))["acl"]
    assert set(acl) == {"inline"}, "one inline list: no acl file, no geo files to download"
    return list(acl["inline"])


def hysteria_networks() -> list[str]:
    return [rule.removeprefix("reject(").removesuffix(")") for rule in hysteria_acl()[:-1]]


def xray_skeleton() -> dict[str, Any]:
    config: dict[str, Any] = json.loads(XRAY.read_text(encoding="utf-8"))
    return config


def xray_networks() -> list[str]:
    rules = [r for r in xray_skeleton()["routing"]["rules"] if "ip" in r]
    assert len(rules) == 1, rules
    return list(rules[0]["ip"])


def danted_rules() -> list[tuple[str, dict[str, str]]]:
    """``("socks block", {"from": .., "to": .., "command": ..})`` in the order danted reads them."""
    rules: list[tuple[str, dict[str, str]]] = []
    text = "\n".join(ln for ln in DANTED.read_text(encoding="utf-8").splitlines() if not ln.lstrip().startswith("#"))
    for kind, body in re.findall(r"^((?:client|socks) (?:pass|block)) \{\n(.*?)^\}$", text, re.M | re.S):
        lines = [ln.strip() for ln in body.splitlines()]
        source, _, target = lines[0].removeprefix("from: ").partition(" to: ")
        rules.append((kind, {"from": source, "to": target, **dict(ln.split(": ", 1) for ln in lines[1:])}))
    return rules


def danted_networks() -> list[str]:
    return [rule["to"] for kind, rule in danted_rules() if kind == "socks block"]


@pytest.fixture
def sync() -> ModuleType:
    loader = importlib.machinery.SourceFileLoader("backend_config_sync_closed", str(SYNC))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


# --------------------------------------------------------------------------- #
# The list
# --------------------------------------------------------------------------- #
def test_the_templates_carry_one_list() -> None:
    assert hysteria_networks() == xray_networks() == IPV4 + IPV6
    assert danted_networks() == IPV4, "SOCKS5 listens and goes out over IPv4 only"


def test_the_list_holds_what_leads_to_the_server_itself() -> None:
    nets = [ipaddress.ip_network(n) for n in IPV4 + IPV6]  # strict: no host bits set
    for address in ("127.0.0.1", "0.0.0.0", "10.0.0.1", "172.16.0.2", "192.168.1.1", "100.64.0.1",  # noqa: S104 — an address to match
                    "169.254.169.254", "::1", "::", "fd00::1", "fe80::1"):
        ip = ipaddress.ip_address(address)
        assert any(ip in net for net in nets if net.version == ip.version), address
    for address in ("1.1.1.1", "8.8.8.8", "172.32.0.1", "100.128.0.1", "203.0.113.10", "2606:4700::1111"):
        ip = ipaddress.ip_address(address)
        assert not any(ip in net for net in nets if net.version == ip.version), address


# --------------------------------------------------------------------------- #
# Hysteria2
# --------------------------------------------------------------------------- #
def test_hysteria_refuses_every_closed_network_and_lets_the_rest_out() -> None:
    rules = hysteria_acl()
    assert rules[-1] == "direct(all)", "the first match decides: what follows direct(all) is dead"
    assert all(r.startswith("reject(") and r.endswith(")") for r in rules[:-1]), rules
    assert not any("geo" in r for r in rules), "a geo file may be missing or old: plain CIDRs only"


# --------------------------------------------------------------------------- #
# SOCKS5
# --------------------------------------------------------------------------- #
def test_danted_refuses_every_closed_network_before_it_lets_a_client_out() -> None:
    rules = danted_rules()
    assert [kind for kind, _ in rules] == ["client pass", *["socks block"] * len(IPV4), "socks pass"], "the first match decides"
    for kind, rule in rules:
        if kind == "socks block":
            # Without `command:` the rule also takes the replies to a client whose own address is
            # private, and that client loses UDP. The three commands are all a client can ask for.
            assert rule == {"from": "0.0.0.0/0", "to": rule["to"], "command": "bind connect udpassociate", "log": "connect error"}


def test_dantes_rules_stand_between_the_markers_the_deploy_looks_for(sync: ModuleType) -> None:
    lines = DANTED.read_bytes().splitlines(keepends=True)
    start, end = sync.danted_region(lines, DANTED)
    inside, outside = b"".join(lines[start:end]).decode(), b"".join(lines[:start] + lines[end:]).decode()
    assert re.findall(r"to: (\S+)", inside) == IPV4 and "socks block" not in outside
    assert not re.search(r"<[A-Z_]+>", inside), "the deploy fills in no placeholder"


# --------------------------------------------------------------------------- #
# Xray
# --------------------------------------------------------------------------- #
def test_xray_sends_every_closed_network_to_a_blackhole() -> None:
    config = xray_skeleton()
    # The first outbound is the way out of everything no rule names, and the one the bot
    # binds to the WARP address: it stays first and without a tag.
    # ForceIPv4, not UseIPv4: a name Xray's own DNS does not know (localhost, a line of the
    # server's /etc/hosts) then ends there. UseIPv4 asked the system resolver, after the rules.
    assert config["outbounds"][0] == {"protocol": "freedom", "settings": {"domainStrategy": "ForceIPv4"}}
    # Two of them, not one: the access log names the outbound, so it tells the reasons apart.
    assert config["outbounds"][1:] == [{"tag": "blocked", "protocol": "blackhole"}, {"tag": "torrent", "protocol": "blackhole"}]
    routing = config["routing"]
    # With AsIs a name is not resolved before the rules: one that points at a closed network passed.
    assert routing["domainStrategy"] == "IPIfNonMatch"
    api, closed, torrent = routing["rules"]
    # First, or the bot loses the API: its inbound is on a closed network itself.
    assert api == {"type": "field", "inboundTag": ["api"], "outboundTag": "api"}
    assert closed == {"type": "field", "ip": IPV4 + IPV6, "outboundTag": "blocked"}
    assert torrent == {"type": "field", "protocol": ["bittorrent"], "outboundTag": "torrent"}
    assert "geoip" not in json.dumps(config), "a geo file may be missing or old: plain CIDRs only"


def test_xray_judges_the_address_it_will_connect_to() -> None:
    # The rules must see the target itself, not the host a request inside names. Sniffing stays on
    # for the protocol alone (the torrent rule); no rule here is written for a domain.
    config = xray_skeleton()
    sniffing = [i["sniffing"] for i in config["inbounds"] if "sniffing" in i]
    assert sniffing == [{"enabled": True, "destOverride": [], "routeOnly": True}] * 2
    assert not any("domain" in rule for rule in config["routing"]["rules"])


def test_the_warp_binding_touches_the_way_out_only() -> None:
    config = xray_skeleton()
    apply_warp_send_through(config, "172.16.0.2")
    assert [o.get("sendThrough") for o in config["outbounds"]] == ["172.16.0.2", None, None]


def _host_before(tmp_path: Path) -> tuple[Path, dict[str, Any]]:
    """A host's config.json as v3.10.1 left it, with keys issued and WARP egress on."""
    config = xray_skeleton()
    config["outbounds"] = [{"protocol": "freedom", "settings": {"domainStrategy": "UseIPv4"}, "sendThrough": "172.16.0.2"}]
    config["routing"] = {"rules": config["routing"]["rules"][:1]}
    direct, _api, xhttp = config["inbounds"]
    for inbound in (direct, xhttp):
        inbound["sniffing"]["destOverride"] = ["http", "tls", "quic"]
    direct["settings"]["clients"] = [{"id": "uuid-1", "email": "key-1", "flow": "xtls-rprx-vision"}]
    direct["settings"]["fallbacks"][0]["dest"] = xhttp["port"] = 8001
    direct["streamSettings"]["realitySettings"].update(
        serverNames=["vpn.example.net"], privateKey="live-key", shortIds=["ab12cd34", "ef56"])
    xhttp["settings"]["clients"] = [{"id": "uuid-2", "email": "key-2"}, {"id": "uuid-3", "email": "key-3"}]
    xhttp["streamSettings"]["xhttpSettings"]["path"] = "/live"
    live = tmp_path / "config.json"
    live.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    return live, config


def test_an_installed_xray_gets_the_rules_and_keeps_its_keys(sync: ModuleType, tmp_path: Path) -> None:
    live, before = _host_before(tmp_path)
    count, lines = sync.check_xray(XRAY, live)
    report = "\n".join(lines)
    assert count and "outbounds[blocked]" in report and "outbounds[torrent]" in report and "routing" in report, report

    assert sync.install_xray(XRAY, live, tmp_path / ".env", dry_run=False, xray_bin="/bin/true") == 0

    after = json.loads(live.read_text(encoding="utf-8"))
    for inbound in before["inbounds"]:
        if "sniffing" in inbound:
            inbound["sniffing"]["destOverride"] = []
    assert after["inbounds"] == before["inbounds"], "clients, shortIds and every value of the host"
    way_out, *blackholes = xray_skeleton()["outbounds"]
    assert after["outbounds"] == [{**way_out, "sendThrough": "172.16.0.2"}, *blackholes], "the way out keeps its sendThrough"
    assert after["routing"] == xray_skeleton()["routing"]
    assert sync.check_xray(XRAY, live)[0] == 0, "the second check is clean"
