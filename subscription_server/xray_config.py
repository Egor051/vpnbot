"""A subscription as whole configs of Xray (docs/subscription.md, «⚡️ Авто»).

An array: first «⚡️ Авто», in which the core itself takes the server that answers fastest and leaves one that
stops answering, then every key in a config of its own. Happ and INCY hand such a config to the core as it is
and do not apply the rules of their routing profile to it. So what the profile of the subscription says
(docs/routing.md) is written into every config: where each site goes, and which DNS server is asked about it.

Every spelling here is one that Xray 25.10.15, 26.6.22, 26.11.9 and 26.12.22 all take. Two that suggest
themselves are not: ``settings.vnext`` is gone from the last one, and VLESS without TLS to a public address is
refused since 26.11.
"""

from __future__ import annotations

import ipaddress
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from services.routing_profiles import (
    BLOCK,
    DIRECT,
    KINDS,
    PROXY,
    SITES,
    dns_of,
    entries,
    everything_else,
    hosts_of,
    order_of,
    strategy_of,
)

# The one server of a config, the servers «⚡️ Авто» chooses from, and what chooses.
_PROXY, _AUTO_PREFIX, _BALANCER = "proxy", "auto-", "auto"
# How the servers are measured. By plain HTTP: one check takes 0.8 KB, over HTTPS 5 KB, and it is the person's
# traffic.
_PROBE_URL, _PROBE_INTERVAL = "http://www.gstatic.com/generate_204", "30s"
# How many keys one answer has at most. All of the rules stand in every config, which makes it 10 KB with long
# ones: without an end, an answer would be megabytes for the server to hold and for the phone to read.
KEYS_MAX = 200
# The home network: past the VPN, the server lets nobody to such addresses anyway.
LAN = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "fc00::/7", "fe80::/10")
_SNIFFING = {"enabled": True, "destOverride": ["http", "tls", "quic"]}
# The ports both apps look for.
_INBOUNDS: tuple[dict[str, Any], ...] = (
    {"tag": "socks", "listen": "127.0.0.1", "port": 10808, "protocol": "socks",
     "settings": {"auth": "noauth", "udp": True}, "sniffing": _SNIFFING},
    {"tag": "http", "listen": "127.0.0.1", "port": 10809, "protocol": "http", "sniffing": _SNIFFING},
)
# With the DNS of the config, so a site that goes past the VPN is looked up where its rules say.
_DIRECT = {"tag": DIRECT, "protocol": "freedom", "streamSettings": {"sockopt": {"domainStrategy": "UseIPv4v6"}}}
_BLOCK = {"tag": BLOCK, "protocol": "blackhole"}


def document(
    servers: Sequence[tuple[str, dict[str, Any]]], balanced: Sequence[dict[str, Any]], *,
    auto: str, rules: Mapping[str, Any] | None = None,
) -> str:
    """*servers*: (name, outbound) of every key; *balanced*: the outbounds «⚡️ Авто» chooses from, called
    *auto*; fewer than two leave nothing to choose. *rules*: the data of the routing profile."""
    configs = [_config(name, [outbound], rules or {}) for name, outbound in servers]
    if len(balanced) > 1:
        configs.insert(0, _config(auto, balanced, rules or {}))
    return json.dumps(configs, ensure_ascii=False, separators=(",", ":")) + "\n"


def _config(name: str, outbounds: Sequence[dict[str, Any]], data: Mapping[str, Any]) -> dict[str, Any]:
    several = len(outbounds) > 1
    tags = [f"{_AUTO_PREFIX}{n}" for n in range(1, len(outbounds) + 1)] if several else [_PROXY]
    through = {"balancerTag": _BALANCER} if several else {"outboundTag": _PROXY}
    dns, own_queries = _dns(data, through)
    routing = _routing(data, through, own_queries)
    blocks = any(entries(data, BLOCK, kind) for kind in KINDS)
    config: dict[str, Any] = {
        "remarks": name,
        "log": {"loglevel": "warning"},
        "dns": dns,
        "inbounds": _INBOUNDS,
        "outbounds": [*({"tag": tag, **outbound} for tag, outbound in zip(tags, outbounds, strict=True)),
                      _DIRECT, *([_BLOCK] if blocks else [])],
        "routing": routing,
    }
    if several:
        routing["balancers"] = [{"tag": _BALANCER, "selector": [_AUTO_PREFIX], "strategy": {"type": "leastPing"},
                                 "fallbackTag": tags[0]}]
        config["observatory"] = {"subjectSelector": [_AUTO_PREFIX], "probeURL": _PROBE_URL,
                                 "probeInterval": _PROBE_INTERVAL, "enableConcurrency": True}
    return config


def _rule(target: Mapping[str, str], **match: Any) -> dict[str, Any]:
    return {"type": "field", **match, **target}


def _routing(data: Mapping[str, Any], through: Mapping[str, str], first: Sequence[dict[str, Any]]) -> dict[str, Any]:
    target = {PROXY: through, DIRECT: {"outboundTag": DIRECT}, BLOCK: {"outboundTag": BLOCK}}
    strategy, ways = strategy_of(data), order_of(data)
    lists = [(way, kind) for way in ways for kind in KINDS]
    if strategy == "IPIfNonMatch":
        # The core looks for the address of a name once no rule has matched it, but the last rule here matches
        # everything. The same order written out: every list of sites, and only then the addresses.
        strategy, lists = "IPOnDemand", [(way, kind) for kind in KINDS for way in ways]
    rules = [_rule(target[way], **{"domain" if kind == SITES else "ip": list(found)})
             for way, kind in lists if (found := entries(data, way, kind))]
    return {"domainStrategy": strategy, "rules": [
        *first, *rules, _rule(target[DIRECT], ip=list(LAN)), _rule(target[everything_else(data)], network="tcp,udp")]}


# ── DNS ──────────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class _Server:
    address: str
    # What of a query to it a rule can match, and the address of its own name.
    match: Mapping[str, list[str]]
    hosts: Mapping[str, str]


# Who is asked through the VPN when no profile says it. By the name and not by the address: INCY sends what
# goes to an address of «dns.servers» past the VPN, and Happ finds the address in «dns.hosts».
_REMOTE = _Server("https://cloudflare-dns.com/dns-query", {"domain": ["full:cloudflare-dns.com"]}, {"cloudflare-dns.com": "1.1.1.1"})


def _server(data: Mapping[str, Any], side: str) -> _Server | None:
    kind, url, ip = dns_of(data, side)
    try:
        host = (urlsplit(url).hostname or "") if kind == "DoH" else ip
    except ValueError:
        host = ""
    if not host:
        return None
    try:
        ipaddress.ip_address(host)
    except ValueError:
        ip = ip or hosts_of(data).get(host, "")
        return _Server(url, {"domain": [f"full:{host}"]}, {host: ip} if ip else {})
    return _Server(url if kind == "DoH" else ip, {"ip": [host]}, {})


def _dns(data: Mapping[str, Any], through: Mapping[str, str]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The DNS of a config, and the rules for its own queries: the names of what goes past the VPN are asked
    past it, the rest through it. IPv4 alone: the servers have no way out over IPv6."""
    remote, domestic = _server(data, "remote") or _REMOTE, _server(data, "domestic")
    if domestic is not None and (domestic.address == remote.address or ("domain" in domestic.match and not domestic.hosts)):
        domestic = None  # one server cannot be asked both ways, and one nobody knows the address of cannot be asked
    main, other, listed = remote, domestic, entries(data, DIRECT, SITES)
    if domestic is not None and everything_else(data) == DIRECT:
        main, other, listed = domestic, remote, entries(data, PROXY, SITES)
    servers: list[Any] = [main.address]
    hosts = dict(main.hosts)
    rules = [_rule(through, inboundTag=["dns"])]
    if other is not None and listed:
        servers.append({"address": other.address, "domains": list(listed), "skipFallback": True})
        hosts |= other.hosts
    if domestic is not None:
        rules.insert(0, _rule({"outboundTag": DIRECT}, inboundTag=["dns"], **domestic.match))
    hosts |= hosts_of(data)
    return {"tag": "dns", "queryStrategy": "UseIPv4", "servers": servers, "hosts": hosts}, rules
