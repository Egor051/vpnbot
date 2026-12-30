"""The closed networks: a client of the VPN or of the SOCKS5 proxy reaches the internet
through the server, never the server itself or a private network behind it.

Three templates carry the list, each in its own syntax: ``acl`` of
deploy/hysteria/config.yaml, ``routing`` of deploy/xray/config.skeleton.json, the
``socks block`` rules of deploy/danted.conf.example (IPv4). Nothing generates one from
another, so the first thing to go wrong is one list edited alone: the main test here.
"""

from __future__ import annotations

import ipaddress
from pathlib import Path

from tests.test_hysteria_config_bandwidth import parse_block_mapping

ROOT = Path(__file__).resolve().parents[1]
HYSTERIA = ROOT / "deploy" / "hysteria" / "config.yaml"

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


def test_the_list_holds_what_leads_to_the_server_itself() -> None:
    nets = [ipaddress.ip_network(n) for n in IPV4 + IPV6]  # strict: no host bits set
    for address in ("127.0.0.1", "0.0.0.0", "10.0.0.1", "172.16.0.2", "192.168.1.1", "100.64.0.1",  # noqa: S104 — an address to match
                    "169.254.169.254", "::1", "::", "fd00::1", "fe80::1"):
        ip = ipaddress.ip_address(address)
        assert any(ip in net for net in nets if net.version == ip.version), address
    for address in ("1.1.1.1", "8.8.8.8", "172.32.0.1", "100.128.0.1", "203.0.113.10", "2606:4700::1111"):
        ip = ipaddress.ip_address(address)
        assert not any(ip in net for net in nets if net.version == ip.version), address


def test_hysteria_refuses_every_closed_network_and_lets_the_rest_out() -> None:
    rules = hysteria_acl()
    assert rules[-1] == "direct(all)", "the first match decides: what follows direct(all) is dead"
    assert all(r.startswith("reject(") and r.endswith(")") for r in rules[:-1]), rules
    assert hysteria_networks() == IPV4 + IPV6
    assert not any("geo" in r for r in rules), "a geo file may be missing or old: plain CIDRs only"
