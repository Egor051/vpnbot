"""The formats of a subscription: which app is given which one, and the whole document of each.

docs/subscription.md, «The formats». What one KEY is in a format is services/client_nodes.py's to say; here is
what stands around the keys (the groups, the rules, the DNS) and which format an app gets:

* ``/sub/<token>/mihomo``, ``/singbox`` and ``/base64`` say it themselves (:data:`PATHS`);
* ``/sub/<token>`` goes by the beginning of the ``User-Agent`` (:data:`_APPS`), whatever its case. An app that
  is not there gets base64, as every app did before there was a choice. So does Karing: panels count it
  among the sing-box apps, but in that format it would lose its XHTTP keys.

An app that reads a config rather than a list of links gets two groups: «VPN», which the person chooses in,
and «Авто», the fastest server that answers, which is the first choice of «VPN».
"""

from __future__ import annotations

import base64
import json
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from enum import StrEnum
from itertools import islice
from typing import Any
from urllib.parse import quote

from services.client_nodes import ClientNode, VlessNode
from subscription_server.xray_config import KEYS_MAX, LAN, document


class Format(StrEnum):
    BASE64 = "base64"
    MIHOMO = "mihomo"
    # Mihomo's without XHTTP and with two fields named as that app reads them.
    STASH = "stash"
    SINGBOX = "singbox"
    # sing-box's with IPv6 inside the tunnel (:func:`_singbox`).
    SINGBOX_APPLE = "singbox-apple"
    # An array of whole configs of Xray (subscription_server/xray_config.py).
    XRAY = "xray"

    @property
    def family(self) -> Format:
        """The format this one is a variant of: what a path asks for."""
        return {Format.STASH: Format.MIHOMO, Format.SINGBOX_APPLE: Format.SINGBOX}.get(self, self)

    @property
    def content_type(self) -> str:
        return {Format.MIHOMO: "application/yaml", Format.SINGBOX: "application/json",
                Format.XRAY: "application/json"}.get(self.family, "text/plain")


# What may follow the token in the path.
PATHS: tuple[str, ...] = (Format.BASE64, Format.MIHOMO, Format.SINGBOX, Format.XRAY)

_APPS: tuple[tuple[Format, tuple[str, ...]], ...] = (
    (Format.MIHOMO, ("flclash", "mihomo", "koala-clash", "prizrak-box", "flowvy", "clash-verge", "clash-nyanpasu",
                     "clashx meta", "clash-meta", "clash.meta", "clashmeta")),
    (Format.STASH, ("stash",)),
    # The official apps of sing-box: for Android, Windows and Linux, then for iOS, macOS and tvOS.
    (Format.SINGBOX, ("sfa", "sfw", "sfl", "sing-box", "singbox")),
    (Format.SINGBOX_APPLE, ("sfi", "sfm", "sft")),
)

GROUP = "VPN"
# How often the servers are measured, and by how much another has to be faster to take over.
_AUTO_URL, _AUTO_SECONDS, _AUTO_TOLERANCE_MS = "https://www.gstatic.com/generate_204", 300, 50
# The names a config of Mihomo has already (config.parseProxies), and the outbound of ours in sing-box.
_TAKEN = ("DIRECT", "REJECT", "REJECT-DROP", "COMPATIBLE", "PASS", "PASS-RULE", "GLOBAL", "direct")
# What JSON leaves as it is and YAML does not take.
_NOT_YAML = re.compile(r"[\x7f-\x9f\u2028\u2029\ufeff\ufffe\uffff]")

# Nobody's id at an address of the documentation range, which exists nowhere: the entry that says why there
# are no servers. Not 0.0.0.0 or 127.0.0.1: on a phone a local proxy may listen there.
_NOBODY, _NOWHERE, _NO_PORT = "00000000-0000-0000-0000-000000000000", "192.0.2.1", 1


def format_for(user_agent: str | None, asked: str | None = None) -> Format | None:
    """The format of an app. *asked*: what follows the token in the path; None when that is no format."""
    if asked is not None and asked not in PATHS:
        return None
    said = (user_agent or "").strip().casefold()
    by_app = next((made for made, apps in _APPS if said.startswith(apps)), Format.BASE64)
    # An app with a variant of its own gets it under the name of the format as well.
    return by_app if asked in (None, by_app.family) else Format(asked)


def write(
    made: Format, nodes: Iterable[ClientNode], *, auto: str,
    balanced: Iterable[VlessNode] = (), rules: Mapping[str, Any] | None = None,
) -> tuple[str, int]:
    """(the document, how many keys are in it). A key the format cannot carry is left out; with none left
    the document is empty. *auto*: what the group that chooses by itself is called. *balanced* and *rules* are
    for :attr:`Format.XRAY`: the keys that group chooses from, and the data of the routing profile."""
    if made is Format.BASE64:
        links = [node.link for node in nodes]
        return _base64(links), len(links)
    if made.family is Format.SINGBOX:
        outbounds = [outbound for node in nodes if (outbound := node.singbox()) is not None]
        return (_singbox(made, outbounds, auto) if outbounds else ""), len(outbounds)
    if made is Format.XRAY:
        servers = list(islice(((node.name, outbound) for node in nodes if (outbound := node.xray()) is not None), KEYS_MAX))
        return (document(servers, [node.xray() for node in balanced], auto=auto, rules=rules) if servers else ""), len(servers)
    proxies = [proxy for node in nodes if (proxy := node.mihomo(stash=made is Format.STASH)) is not None]
    return (_mihomo(proxies, auto) if proxies else ""), len(proxies)


def write_reason(made: Format, text: str) -> str:
    """The document with one entry that leads nowhere and is called *text*: why there are no servers."""
    if made is Format.BASE64:
        return _base64([f"vless://{_NOBODY}@{_NOWHERE}:{_NO_PORT}?encryption=none&security=none&type=tcp#{quote(text, safe='')}"])
    if made.family is Format.SINGBOX:
        return _singbox(made, [{"type": "vless", "tag": text, "server": _NOWHERE, "server_port": _NO_PORT, "uuid": _NOBODY}], "")
    if made is Format.XRAY:
        nobody = {"address": _NOWHERE, "port": _NO_PORT, "id": _NOBODY, "encryption": "none"}
        return document([(text, {"protocol": "vless", "settings": nobody, "streamSettings": {"network": "tcp", "security": "tls"}})],
                        [], auto="")
    return _mihomo([{"name": text, "type": "vless", "server": _NOWHERE, "port": _NO_PORT, "uuid": _NOBODY, "network": "tcp"}], "")


def _base64(links: Sequence[str]) -> str:
    return base64.b64encode("\n".join(links).encode("utf-8")).decode("ascii")


def _own_names(entries: Sequence[dict[str, Any]], field: str, auto: str) -> list[str]:
    """Names the entries so that no two of them are called the same, nor as a group of ours or a word of the
    app's own: such a config is refused whole. The admin's name templates may give several keys one name."""
    used = {*_TAKEN, GROUP, auto}
    names: list[str] = []
    for entry in entries:
        name, number = entry[field], 2
        while name in used:
            name, number = f"{entry[field]} {number}", number + 1
        used.add(name)
        names.append(name)
        entry[field] = name
    return names


def _mihomo(proxies: Sequence[dict[str, Any]], auto: str) -> str:
    names = _own_names(proxies, "name", auto)
    several = len(names) > 1
    groups: list[dict[str, Any]] = [{"name": GROUP, "type": "select", "proxies": [auto, *names] if several else names}]
    if several:
        groups.append({"name": auto, "type": "url-test", "proxies": names, "url": _AUTO_URL,
                       "interval": _AUTO_SECONDS, "tolerance": _AUTO_TOLERANCE_MS})
    lan = [f"{'IP-CIDR6' if ':' in network else 'IP-CIDR'},{network},DIRECT,no-resolve" for network in LAN]
    config = {"proxies": proxies, "proxy-groups": groups, "rules": [*lan, f"MATCH,{GROUP}"]}
    return "\n".join(_yaml(config)) + "\n"


def _scalar(value: object) -> str:
    """A string, a number or a flag. JSON's are YAML's, quoted, so nothing in a value is ever read as markup
    and a shortId of digits stays a string."""
    return _NOT_YAML.sub(lambda found: f"\\u{ord(found[0]):04x}", json.dumps(value, ensure_ascii=False))


def _yaml(value: Mapping[str, Any] | Sequence[Any], indent: str = "") -> Iterator[str]:
    """*value* as block YAML, line by line. The keys are our own words, so they need no quotes."""
    if isinstance(value, Mapping):
        for key, item in value.items():
            if isinstance(item, Mapping | list | tuple):
                yield f"{indent}{key}:"
                yield from _yaml(item, indent + "  ")
            else:
                yield f"{indent}{key}: {_scalar(item)}"
        return
    for item in value:
        if isinstance(item, Mapping):
            first, *rest = _yaml(item, indent + "  ")
            yield f"{indent}- {first.strip()}"
            yield from rest
        else:
            yield f"{indent}- {_scalar(item)}"


def _singbox(made: Format, outbounds: Sequence[dict[str, Any]], auto: str) -> str:
    """The whole profile: the app has no settings of its own for what is not in it. For sing-box 1.12 and
    newer (checked with 1.14.12).

    IPv6 has no way out of the servers. iOS, macOS and tvOS let it past a tunnel without an address of it, so
    there the tunnel has one; Android, Windows and Linux close it themselves, and a tunnel with one would not
    even start where the system has IPv6 switched off."""
    names = _own_names(outbounds, "tag", auto)
    several = len(names) > 1
    groups: list[dict[str, Any]] = [{"type": "selector", "tag": GROUP, "outbounds": [auto, *names] if several else names}]
    if several:
        groups.append({"type": "urltest", "tag": auto, "outbounds": names, "url": _AUTO_URL,
                       "interval": f"{_AUTO_SECONDS}s", "tolerance": _AUTO_TOLERANCE_MS})
    address = ["172.19.0.1/30", *(["fdfe:dcba:9876::1/126"] if made is Format.SINGBOX_APPLE else [])]
    return json.dumps({
        "log": {"level": "warn"},
        "dns": {
            # Names are asked through the VPN; those of the servers themselves of the device's own resolver.
            "servers": [{"type": "https", "tag": "vpn", "server": "1.1.1.1", "detour": GROUP}, {"type": "local", "tag": "local"}],
            "final": "vpn",
            "strategy": "ipv4_only",
        },
        "inbounds": [{"type": "tun", "tag": "tun", "address": address, "auto_route": True, "strict_route": True}],
        "outbounds": [*groups, *outbounds, {"type": "direct", "tag": "direct"}],
        "route": {
            "rules": [{"action": "sniff"}, {"protocol": "dns", "action": "hijack-dns"},
                      {"ip_is_private": True, "outbound": "direct"}],
            "final": GROUP,
            "default_domain_resolver": "local",
            "auto_detect_interface": True,
        },
    }, ensure_ascii=False, indent=2) + "\n"
