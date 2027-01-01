"""What a client app connects with: one description of a key, written in each app's format.

docs/subscription.md, «The formats». Pure logic, no database: the bot, the subscription process and the
tests all use it.

* A **node** is everything a client needs to use one key: where it connects, as whom, and how. It is put
  together in ONE place per protocol — ``XrayService._key_node`` (services/xray.py) and
  :func:`hysteria2_node` — from the key, the relays and the settings as they stand now. Everything a
  person is given is written from it: the link and its QR code in the bot, and every format of a
  subscription, so an app gets the same key whichever format it asks for.
* ``link`` is what the bot has always handed out, byte for byte.
* A format that cannot carry a node gives ``None``: the key is left out of that format
  (subscription_server/formats.py), never written half.
* A key type of the admin's own is made of settings (services/key_types.SETTINGS). Where each of them
  stands in a format is :data:`MIHOMO_FIELDS`, :data:`SINGBOX_FIELDS` and :data:`XRAY_FIELDS`; ``None`` says
  that the format has no such thing and the key works without it. tests/test_client_nodes.py holds the
  tables to ``SETTINGS``, so a new setting is not lost in silence.
"""

from __future__ import annotations

import ipaddress
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, urlencode

from config.settings import Settings
from models.dto import VpnKey
from services.key_naming import NameStyle, key_display_name
from services.key_types import (
    CONCURRENCY,
    CONNECTIONS,
    FINGERPRINT,
    KEEP_ALIVE,
    MODE,
    NO_GRPC,
    PADDING,
    POST_BYTES,
    POST_INTERVAL,
    SETTINGS,
    SPIDER_X,
    XMUX,
    Value,
    link_extra,
)
from services.relay import RelaySnapshot, relay_link_host

_REUSE = "xhttp-opts.reuse-settings."
# The path of each setting in a proxy of Mihomo; None: there is no field for it.
MIHOMO_FIELDS: dict[str, str | None] = {
    FINGERPRINT: "client-fingerprint",
    SPIDER_X: None,
    MODE: "xhttp-opts.mode",
    PADDING: "xhttp-opts.x-padding-bytes",
    NO_GRPC: "xhttp-opts.no-grpc-header",
    POST_BYTES: "xhttp-opts.sc-max-each-post-bytes",
    POST_INTERVAL: "xhttp-opts.sc-min-posts-interval-ms",
    CONNECTIONS: _REUSE + "max-connections",
    CONCURRENCY: _REUSE + "max-concurrency",
    XMUX + "cMaxReuseTimes": _REUSE + "c-max-reuse-times",
    XMUX + "hMaxRequestTimes": _REUSE + "h-max-request-times",
    XMUX + "hMaxReusableSecs": _REUSE + "h-max-reusable-secs",
    KEEP_ALIVE: _REUSE + "h-keep-alive-period",
}
# The same of an outbound of sing-box. It has no XHTTP, so nothing of XHTTP either.
SINGBOX_FIELDS: dict[str, str | None] = {**dict.fromkeys(SETTINGS), FINGERPRINT: "tls.utls.fingerprint"}
# The same of an outbound of Xray: the settings are called there what they are called here.
XRAY_FIELDS: dict[str, str | None] = {
    **{name: "streamSettings.xhttpSettings.extra." + name for name in SETTINGS},
    MODE: "streamSettings.xhttpSettings.mode",
    FINGERPRINT: "streamSettings.realitySettings.fingerprint",
    SPIDER_X: "streamSettings.realitySettings.spiderX",
}


def _uri_host(host: str) -> str:
    """*host* as the authority of a URI: an IPv6 literal goes in brackets (RFC 3986)."""
    if host.startswith("[") and host.endswith("]"):
        return host
    try:
        parsed = ipaddress.ip_address(host)
    except ValueError:
        return host
    return f"[{host}]" if parsed.version == 6 else host


def _address(host: str) -> str:
    """*host* as a field of a config: without the brackets of a URI."""
    return host[1:-1] if host.startswith("[") and host.endswith("]") else host


def _put(out: dict[str, Any], path: str, value: object) -> None:
    *way, last = path.split(".")
    for step in way:
        out = out.setdefault(step, {})
    out[last] = value


@dataclass(frozen=True, slots=True)
class Xhttp:
    """The XHTTP side of a VLESS key. *settings*: what else its client is told, by the names of
    services/key_types.SETTINGS (what stands under ``extra`` in a link)."""

    path: str
    mode: str
    settings: Mapping[str, Value] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class VlessNode:
    """A VLESS REALITY key. *xhttp*: None — over TCP. *flow*: "" — none, as always over XHTTP."""

    name: str
    host: str
    port: int
    uuid: str
    public_key: str
    short_id: str
    sni: str
    fingerprint: str
    flow: str = ""
    spider_x: str | None = None
    xhttp: Xhttp | None = None

    @property
    def link(self) -> str:
        params = {
            # type=tcp (not raw) for the widest client compatibility; the server accepts both (raw is
            # a synonym of tcp).
            "type": "tcp" if self.xhttp is None else "xhttp",
            "security": "reality",
            "encryption": "none",
            "pbk": self.public_key,
            "fp": self.fingerprint,
            "sni": self.sni,
            "sid": self.short_id,
        }
        if self.xhttp is not None:
            params |= {"path": self.xhttp.path, "mode": self.xhttp.mode}
            # One percent-encoded JSON value; compact, so that there is no `+`/space ambiguity in it.
            extra = link_extra(self.xhttp.settings)
            if extra is not None:
                params["extra"] = json.dumps(extra, separators=(",", ":"), ensure_ascii=False)
        elif self.flow:
            params["flow"] = self.flow
        # The client's spiderX, encoded with safe="" per the XTLS convention (path separators become %2F).
        # Without one the parameter is left out, never a bare ``&spx=``.
        spx = f"&spx={quote(self.spider_x, safe='')}" if self.spider_x else ""
        return f"vless://{self.uuid}@{_uri_host(self.host)}:{self.port}?{urlencode(params)}{spx}#{quote(self.name or 'xray')}"

    @property
    def settings(self) -> dict[str, Value]:
        """What this key has of services/key_types.SETTINGS, whether its type is the admin's own or not."""
        own: dict[str, Value] = {FINGERPRINT: self.fingerprint}
        if self.spider_x:
            own[SPIDER_X] = self.spider_x
        return own if self.xhttp is None else {**own, MODE: self.xhttp.mode, **self.xhttp.settings}

    def _written(self, out: dict[str, Any], fields: Mapping[str, str | None], *, ranges_as_text: bool = False) -> dict[str, Any]:
        for name, value in self.settings.items():
            path = fields.get(name)
            if path is not None:
                _put(out, path, str(value) if ranges_as_text and SETTINGS[name].kind == "range" else value)
        return out

    def mihomo(self, *, stash: bool = False) -> dict[str, Any] | None:
        """A proxy of Mihomo (Clash Verge, FlClash and the like), or of *stash*, which names the server name
        its own way and is given no XHTTP."""
        if stash and self.xhttp is not None:
            return None
        out: dict[str, Any] = {
            "name": self.name, "type": "vless", "server": _address(self.host), "port": self.port, "uuid": self.uuid,
            "udp": True, "packet-encoding": "xudp", "tls": True, "sni" if stash else "servername": self.sni,
            # The last one: without it the app sends no key share X25519MLKEM768, and the REALITY of Xray 26.9.9
            # and newer turns away whoever does not.
            "reality-opts": {"public-key": self.public_key, "short-id": self.short_id, "support-x25519mlkem768": True},
            "network": "tcp" if self.xhttp is None else "xhttp",
        }
        if self.xhttp is not None:
            out["xhttp-opts"] = {"path": self.xhttp.path}
        elif self.flow:
            out["flow"] = self.flow
        return self._written(out, MIHOMO_FIELDS, ranges_as_text=True)

    def singbox(self) -> dict[str, Any] | None:
        """An outbound of sing-box; None over XHTTP, which it does not have."""
        if self.xhttp is not None:
            return None
        out: dict[str, Any] = {
            "type": "vless", "tag": self.name, "server": _address(self.host), "server_port": self.port, "uuid": self.uuid,
            "packet_encoding": "xudp",
            "tls": {"enabled": True, "server_name": self.sni, "utls": {"enabled": True},
                    "reality": {"enabled": True, "public_key": self.public_key, "short_id": self.short_id}},
        }
        if self.flow:
            out["flow"] = self.flow
        return self._written(out, SINGBOX_FIELDS)

    def xray(self) -> dict[str, Any]:
        """An outbound of Xray, without a tag. ``settings`` are flat: 26.12.22 refuses the ``vnext`` they used to
        stand in, and 25.10.15 takes both."""
        settings: dict[str, Any] = {"address": _address(self.host), "port": self.port, "id": self.uuid, "encryption": "none"}
        stream: dict[str, Any] = {
            "network": "tcp" if self.xhttp is None else "xhttp", "security": "reality",
            "realitySettings": {"serverName": self.sni, "publicKey": self.public_key, "shortId": self.short_id},
        }
        if self.xhttp is not None:
            stream["xhttpSettings"] = {"path": self.xhttp.path}
        elif self.flow:
            settings["flow"] = self.flow
        return self._written({"protocol": "vless", "settings": settings, "streamSettings": stream}, XRAY_FIELDS)


@dataclass(frozen=True, slots=True)
class Hysteria2Node:
    """A Hysteria2 key: plain QUIC, no obfuscation. *secret*: its one auth token, not a ``user:pass`` pair."""

    name: str
    host: str
    port: int
    secret: str
    sni: str
    insecure: bool = False

    @property
    def link(self) -> str:
        """Every value is percent-encoded, so a name with the metacharacters of a URL cannot break it.
        ``insecure`` is there only when it is asked for: the server has a valid certificate for the SNI."""
        query = f"sni={quote(self.sni, safe='')}"
        if self.insecure:
            query += "&insecure=1"
        return f"hysteria2://{quote(self.secret, safe='')}@{_uri_host(self.host)}:{self.port}/?{query}#{quote(self.name, safe='')}"

    def mihomo(self, *, stash: bool = False) -> dict[str, Any]:
        out: dict[str, Any] = {"name": self.name, "type": "hysteria2", "server": _address(self.host), "port": self.port,
                               "auth" if stash else "password": self.secret, "sni": self.sni}
        if self.insecure:
            out["skip-cert-verify"] = True
        return out

    def singbox(self) -> dict[str, Any]:
        tls: dict[str, Any] = {"enabled": True, "server_name": self.sni}
        if self.insecure:
            tls["insecure"] = True
        return {"type": "hysteria2", "tag": self.name, "server": _address(self.host), "server_port": self.port,
                "password": self.secret, "tls": tls}

    def xray(self) -> dict[str, Any] | None:
        """An outbound of Xray, without a tag; the core has it since 26. None for a server whose certificate is
        not to be checked: the core cannot be told so any more."""
        if self.insecure:
            return None
        return {"protocol": "hysteria", "settings": {"version": 2, "address": _address(self.host), "port": self.port},
                "streamSettings": {"network": "hysteria", "security": "tls", "tlsSettings": {"serverName": self.sni, "alpn": ["h3"]},
                                   "hysteriaSettings": {"version": 2, "auth": self.secret}}}


ClientNode = VlessNode | Hysteria2Node


def hysteria2_node(
    key: VpnKey, settings: Settings, relays: RelaySnapshot, *, style: NameStyle = NameStyle.SINGLE, name: str | None = None,
) -> Hysteria2Node:
    """The connection of a Hysteria2 key — what every hy2 entry point is written from.

    The host is chosen BY THE KEY: a direct key keeps ``HYSTERIA2_HOST``, a relay key gets its relay's
    ``host`` from *relays* (or :class:`services.relay.RelayUnavailable` when that relay is switched off or
    gone — never a silent fallback). Port, SNI and ``insecure`` are the server's own values either way: the
    relay forwards UDP/443 1:1, so ``sni`` stays ``HYSTERIA2_SNI`` and the certificate matches. The name
    comes from :func:`services.key_naming.key_display_name` unless *name* gives one.
    """
    return Hysteria2Node(
        name=name if name is not None else key_display_name(key, style, settings, relays),
        host=relay_link_host(relays, key.relay, direct_host=settings.hysteria2_host),
        port=settings.hysteria2_port,
        secret=str(key.payload.get("secret") or ""),
        sni=settings.hysteria2_sni,
        insecure=settings.hysteria2_insecure,
    )
