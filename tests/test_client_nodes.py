"""One description of a key and what every app's format makes of it (services/client_nodes.py). The whole documents:
tests/test_subscription_formats.py; that the links are what they were: tests/test_issued_unchanged.py."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from test_xray_spider_x import _link_service

from services.client_nodes import MIHOMO_FIELDS, SINGBOX_FIELDS, XRAY_FIELDS, Hysteria2Node, VlessNode, Xhttp
from services.key_templates import MEMBERS
from services.key_types import SETTINGS, KeyTypeCatalog, KeyTypes, OwnType, Value, canonical, settings_of

# One value of each setting there is.
VALUES: dict[str, Value] = {
    "fingerprint": "safari", "spiderX": "/own", "mode": "packet-up", "xPaddingBytes": "200-400", "noGRPCHeader": True,
    "scMaxEachPostBytes": 300_000, "scMinPostsIntervalMs": "10-20", "xmux.maxConnections": 2, "xmux.maxConcurrency": "4-8",
    "xmux.cMaxReuseTimes": 64, "xmux.hMaxRequestTimes": "200-300", "xmux.hMaxReusableSecs": 900, "xmux.hKeepAlivePeriod": 30,
}
TCP = VlessNode(name="Дом", host="vpn.example.com", port=443, uuid="u", public_key="p", short_id="0123", sni="site.example.com",
                fingerprint="chrome", flow="xtls-rprx-vision")
HTTP = replace(TCP, xhttp=Xhttp("/path", "auto"))
QUIC = Hysteria2Node(name="Дом", host="vpn.example.com", port=443, secret="s", sni="hy2.example.com")


def _at(document: Any, path: str) -> object:
    for step in path.split("."):
        document = document.get(step, {})
    return document


def test_every_setting_has_its_place_in_every_format() -> None:
    """A new setting fails here until it is decided what the other apps are told of it."""
    assert set(MIHOMO_FIELDS) == set(SINGBOX_FIELDS) == set(XRAY_FIELDS) == set(SETTINGS) == set(VALUES)
    assert all(canonical(name, value) == value for name, value in VALUES.items())
    assert {name for name, path in MIHOMO_FIELDS.items() if path is None} == {"spiderX"}
    assert {name for name, path in SINGBOX_FIELDS.items() if path is not None} == {"fingerprint"}, "it has no XHTTP"
    assert None not in XRAY_FIELDS.values(), "the core the settings are named after"


@pytest.mark.parametrize("base", [member for member in MEMBERS if member.startswith("xray_")])
def test_a_key_type_loses_no_setting_on_the_way(tmp_path: Path, base: str) -> None:
    settings = {name: VALUES[name] for name in settings_of(base)}
    service = _link_service(tmp_path)
    service.types = KeyTypeCatalog(KeyTypes((OwnType("own", "Свой", base, settings),)))
    _, transport, profile = (*base.split("_"), None, None)[:3]
    node = service._vless_node("u", "0123", "Дом", transport=transport, profile=profile, own_type="own")
    assert node.settings == settings and (node.xhttp is None) is (base == "xray_tcp")

    mihomo, box, xray = node.mihomo(), node.singbox(), node.xray()
    for name, value in settings.items():
        assert _at(xray, str(XRAY_FIELDS[name])) == value, name
        if (path := MIHOMO_FIELDS[name]) is not None:
            # Xray reads a range as a number or «a-b», Mihomo always as text.
            assert _at(mihomo, path) == (str(value) if SETTINGS[name].kind == "range" else value), name
        if box is not None and (path := SINGBOX_FIELDS[name]) is not None:
            assert _at(box, path) == value, name


def test_the_apps_without_xhttp_are_not_given_half_a_key() -> None:
    assert HTTP.singbox() is None is HTTP.mihomo(stash=True)
    http = HTTP.mihomo()
    assert http is not None and http["network"] == "xhttp" and "flow" not in http, "XHTTP refuses the flow of TCP"
    assert "flow" not in HTTP.xray()["settings"] and "flow" not in replace(TCP, flow="").xray()["settings"]
    for document in (TCP.mihomo(), TCP.mihomo(stash=True), TCP.singbox(), TCP.xray()["settings"]):
        assert document is not None and document["flow"] == "xtls-rprx-vision"
    bare = replace(TCP, flow="")
    assert "flow" not in {**(bare.mihomo() or {}), **(bare.singbox() or {})} and "flow=" not in bare.link


def test_an_address_of_ipv6_has_its_brackets_only_in_a_link() -> None:
    for host in ("2001:db8::1", "[2001:db8::1]"):
        for node in (replace(TCP, host=host), replace(QUIC, host=host)):
            assert "@[2001:db8::1]:443" in node.link
            assert (node.mihomo() or {})["server"] == (node.singbox() or {})["server"] == (node.xray() or {})["settings"]["address"] == "2001:db8::1"


def test_a_certificate_is_checked_unless_the_server_says_otherwise() -> None:
    """HYSTERIA2_INSECURE, in the words of each app."""
    def unchecked(node: Hysteria2Node) -> tuple[bool, object, object, object]:
        return "insecure=1" in node.link, node.mihomo().get("skip-cert-verify"), node.mihomo(stash=True).get("skip-cert-verify"), \
            node.singbox()["tls"].get("insecure")

    assert unchecked(QUIC) == (False, None, None, None) and unchecked(replace(QUIC, insecure=True)) == (True,) * 4
    # The newer cores of Xray cannot be told so: no such key for them, not one that never connects.
    assert replace(QUIC, insecure=True).xray() is None is not QUIC.xray()


def test_stash_reads_two_fields_by_other_names() -> None:
    ours, stash = TCP.mihomo() or {}, TCP.mihomo(stash=True) or {}
    assert stash == {("sni" if name == "servername" else name): value for name, value in ours.items()} and "servername" in ours
    assert QUIC.mihomo(stash=True) == {("auth" if name == "password" else name): value for name, value in QUIC.mihomo().items()}


def test_the_key_share_that_reality_asks_for_is_switched_on() -> None:
    """Xray 26.9.9 and newer turns away a client without X25519MLKEM768, and Mihomo leaves it out unless told to."""
    for node in (TCP, HTTP):
        assert (node.mihomo() or {})["reality-opts"]["support-x25519mlkem768"] is True
