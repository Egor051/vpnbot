"""Routing profiles: which sites and addresses a client app sends past the VPN (docs/routing.md).

A profile is the JSON the apps themselves use (Happ's format, which INCY reads as well). It is kept
as it came, every field in its place, the unknown ones too: an import followed by an export
gives the same object. This module knows the fields the bot can change, checks them, and builds
what the subscription's ``routing`` header says to each app. Pure logic, no database.

    Happ       happ://routing/onadd/<base64 of the JSON>
    INCY       <base64 of the same JSON>
    v2rayTun   <base64 of an object of ITS OWN format>, made from the same rules after an example
               of the app's export — the fields are not documented, so it is off until the admin
               switches it on, or gives the export of a real app
    another    no header: an app the bot does not know gets nothing it could misread

``onadd`` switches the profile on by itself and wins over the person's own one.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import ipaddress
import json
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from db.database import ROUTING_STARTER
from services.errors import ServiceError

DIRECT, PROXY, BLOCK = WAYS = ("direct", "proxy", "block")
SITES, IPS = KINDS = ("sites", "ip")
# (way, kind) → the field of the profile.
LISTS: dict[tuple[str, str], str] = {
    (DIRECT, SITES): "DirectSites", (DIRECT, IPS): "DirectIp",
    (PROXY, SITES): "ProxySites", (PROXY, IPS): "ProxyIp",
    (BLOCK, SITES): "BlockSites", (BLOCK, IPS): "BlockIp",
}
ORDERS = ("block-direct-proxy", "block-proxy-direct", "direct-block-proxy", "direct-proxy-block",
          "proxy-block-direct", "proxy-direct-block")
STRATEGIES = ("AsIs", "IPIfNonMatch", "IPOnDemand")
DNS_TYPES = ("DoH", "DoU")
# remote: names of what goes through the VPN; domestic: of what goes past it.
DNS_SIDES = {"remote": "Remote", "domestic": "Domestic"}
GEO_IP, GEO_SITE = GEO_URLS = ("Geoipurl", "Geositeurl")
# The categories of the admin's own (docs/geo-files.md) begin like this; none of the originals' does.
OWN_PREFIX = "my-"
NAME, LAST_UPDATED, GLOBAL, ORDER, STRATEGY, FAKE_DNS, HOSTS = (
    "Name", "LastUpdated", "GlobalProxy", "RouteOrder", "DomainStrategy", "FakeDNS", "DnsHosts")

# The whole header value, in bytes: a longer one is cut or refused by proxies and by the apps.
HEADER_MAX = 2048
NAME_MAX = 40
ENTRY_MAX = 200
ENTRIES_MAX = 200
HOSTS_MAX = 20
URL_MAX = 300
# What an import may weigh, as a link or as JSON. (A profile that fits the header is far smaller.)
SOURCE_MAX = 64 * 1024
_DEPTH_MAX = 8

HAPP, INCY, V2RAYTUN = CLIENTS = ("happ", "incy", "v2raytun")
_CLIENT_RE = re.compile(r"^(happ|incy|v2raytun)(?:/|\s|$)", re.IGNORECASE)
_LINK_RE = re.compile(r"^(?:(?:happ|incy)?://)routing/(?:(?:add|onadd)/)?([A-Za-z0-9+/_=%-]+)$", re.IGNORECASE)
_OFF_RE = re.compile(r"^(?:(?:happ|incy)?://)routing/off/?$", re.IGNORECASE)
_BASE64_RE = re.compile(r"^[A-Za-z0-9+/_-]{8,}={0,2}$")
HAPP_OFF, INCY_OFF = "happ://routing/off", "off"

_CATEGORY = r"[a-z0-9][a-z0-9!_.-]{0,63}"
_GEOSITE_RE = re.compile(rf"^geosite:{_CATEGORY}(?:@!?[a-z0-9_-]{{1,32}})?$", re.IGNORECASE)
_GEOIP_RE = re.compile(rf"^geoip:!?{_CATEGORY}$", re.IGNORECASE)
_HOST_RE = re.compile(r"^(?=.{1,253}$)[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?(?:\.[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?)*$")
_KEYWORD_RE = re.compile(r"^[a-z0-9._-]{1,64}$")
_URL_RE = re.compile(r"^https://[^\s\"'<>\\]+$")

# The profile the owner already uses in Happ. The migration v54 stores it once, switched off; a new
# profile can start from it.
STARTER: dict[str, Any] = json.loads(ROUTING_STARTER)


class RoutingError(ServiceError):
    """A profile, or what was sent as one, cannot be used: the key and its arguments say why."""


@dataclass(frozen=True, slots=True)
class RoutingProfile:
    id: int
    data: Mapping[str, Any]
    # The export of a real v2rayTun (base64), sent instead of the one made from the rules.
    v2raytun: str = ""

    @property
    def name(self) -> str:
        return str(self.data.get(NAME) or "")


@dataclass(frozen=True, slots=True)
class Problem:
    """What is wrong with a profile. *field*: where (a field of the JSON)."""

    error: RoutingError
    field: str = ""


def _bad(key: str, **params: object) -> RoutingError:
    return RoutingError(key, key=key, params=params)


# ── reading ──────────────────────────────────────────────────────────────────


def _no_constant(name: str) -> object:
    raise ValueError(name)


def _depth(value: object, left: int = _DEPTH_MAX) -> bool:
    if left == 0:
        return False
    if isinstance(value, dict):
        return all(_depth(v, left - 1) for v in value.values())
    if isinstance(value, list):
        return all(_depth(v, left - 1) for v in value)
    return True


def read_json(text: str) -> dict[str, Any]:
    """The JSON object *text* is, every field in its order."""
    if len(text) > SOURCE_MAX:
        raise _bad("rt_err_too_large", max=SOURCE_MAX // 1024)
    try:
        data = json.loads(text, parse_constant=_no_constant)
    except (ValueError, RecursionError):
        raise _bad("rt_err_json") from None
    if not isinstance(data, dict) or not data or not _depth(data):
        raise _bad("rt_err_json")
    return data


def _from_base64(text: str) -> str:
    packed = text.replace("-", "+").replace("_", "/").rstrip("=")
    try:
        return base64.b64decode(packed + "=" * (-len(packed) % 4), validate=True).decode("utf-8")
    except (binascii.Error, ValueError):
        raise _bad("rt_err_base64") from None


def read_import(text: str) -> dict[str, Any]:
    """What was sent: a ``happ://routing/…`` (or ``incy://…``) link, its base64 alone, or the JSON."""
    text = text.strip()
    if len(text) > SOURCE_MAX:
        raise _bad("rt_err_too_large", max=SOURCE_MAX // 1024)
    if text.startswith("{"):
        return read_json(text)
    joined = "".join(text.split())  # a link copied out of a wrapped text
    if _OFF_RE.match(joined):
        raise _bad("rt_err_link_off")
    match = _LINK_RE.match(joined)
    if match is None and not _BASE64_RE.match(joined):
        raise _bad("rt_err_link")
    data = read_json(_from_base64((match.group(1) if match is not None else joined).replace("%3D", "=").replace("%3d", "=")))
    if not isinstance(data.get(NAME), str) and not any(name in data for name in LISTS.values()):
        raise _bad("rt_err_not_profile")
    return data


# ── fields ───────────────────────────────────────────────────────────────────


def entries(data: Mapping[str, Any], way: str, kind: str) -> tuple[str, ...]:
    value = data.get(LISTS[way, kind])
    return tuple(str(v) for v in value) if isinstance(value, list) else ()


def is_true(value: object) -> bool:
    """The apps write their booleans as text."""
    return value is True or (isinstance(value, str) and value.strip().lower() == "true")


def everything_else(data: Mapping[str, Any]) -> str:
    """Where what no rule names goes: through the VPN (the default) or past it."""
    return PROXY if GLOBAL not in data or is_true(data[GLOBAL]) else DIRECT


def order_of(data: Mapping[str, Any]) -> tuple[str, ...]:
    """The ways in the order their rules are tried."""
    value = str(data.get(ORDER) or "").strip().lower()
    return tuple(value.split("-")) if value in ORDERS else tuple(ORDERS[0].split("-"))


def strategy_of(data: Mapping[str, Any]) -> str:
    return str(data.get(STRATEGY) or "AsIs")


def dns_of(data: Mapping[str, Any], side: str) -> tuple[str, str, str]:
    """(DoH / DoU, the server's URL, its address) for *side* of DNS_SIDES."""
    prefix = DNS_SIDES[side] + "DNS"
    old = data.get(DNS_SIDES[side] + "Dns")
    return (str(data.get(prefix + "Type") or ""), str(data.get(prefix + "Domain") or ""),
            str(data.get(prefix + "IP") or old or ""))


def hosts_of(data: Mapping[str, Any]) -> dict[str, str]:
    value = data.get(HOSTS)
    return {str(k): str(v) for k, v in value.items()} if isinstance(value, dict) else {}


KNOWN = frozenset({NAME, LAST_UPDATED, GLOBAL, ORDER, STRATEGY, FAKE_DNS, HOSTS, *GEO_URLS, *LISTS.values(),
                   *(f"{p}DNS{part}" for p in DNS_SIDES.values() for part in ("Type", "Domain", "IP")),
                   *(f"{p}Dns" for p in DNS_SIDES.values())})


def unknown_fields(data: Mapping[str, Any]) -> tuple[str, ...]:
    """The fields the bot keeps and does not understand."""
    return tuple(name for name in data if name not in KNOWN)


def is_own(category: str) -> bool:
    """A category of the admin's own: only the geo files the bot gives itself have it."""
    return category.lower().startswith(OWN_PREFIX)


def _named_own(entry: str) -> bool:
    prefix, colon, rest = entry.partition(":")
    return bool(colon) and prefix.lower() in ("geosite", "geoip") and is_own(rest.removeprefix("!"))


def straight_to_russia(data: Mapping[str, Any]) -> bool:
    """The profile sends Russian sites past the VPN — what the person's switch is called after."""
    sites = {e.lower().partition("@")[0] for e in entries(data, DIRECT, SITES)}
    return "geoip:ru" in {e.lower() for e in entries(data, DIRECT, IPS)} or bool(
        sites & {"geosite:category-ru", "geosite:ru", "domain:ru"})


def changed(data: Mapping[str, Any], **fields: Any) -> dict[str, Any]:
    """*data* with *fields* set where they stand; a new one goes to the end."""
    return {**data, **fields}


# ── entries ──────────────────────────────────────────────────────────────────


def _host(text: str) -> str | None:
    """A domain name as the apps match it: lower case, punycode."""
    name = text.strip().strip(".").lower()
    if not name.isascii():
        try:
            name = name.encode("idna").decode("ascii")
        except UnicodeError:
            return None
    return name if _HOST_RE.match(name) and not name.rpartition(".")[2].isdigit() else None


def _network(text: str) -> str | None:
    try:
        if "/" in text:
            return str(ipaddress.ip_network(text, strict=False))
        return str(ipaddress.ip_address(text))
    except ValueError:
        return None


def read_entry(text: str) -> tuple[str, str]:
    """(sites / ip, the entry as it is stored) for one line of the admin's.

    A bare name becomes ``domain:<name>``: alone, the apps would look for it anywhere in a name.
    """
    text = text.strip()
    shown = text if len(text) <= 60 else text[:59] + "…"
    if not text or len(text) > ENTRY_MAX or any(c.isspace() for c in text):
        raise _bad("rt_err_entry", value=shown)
    head, colon, rest = text.partition(":")
    head = head.lower()
    if colon and head == "geoip" and _GEOIP_RE.match(text):
        return IPS, "geoip:" + rest.lower()
    if colon and head == "geosite" and _GEOSITE_RE.match(text):
        return SITES, "geosite:" + rest.lower()
    network = _network(text)
    if network is not None:
        return IPS, network
    if colon and head in ("domain", "full"):
        name = _host(rest)
        if name is not None:
            return SITES, f"{head}:{name}"
    elif colon and head == "keyword" and _KEYWORD_RE.match(rest.lower()):
        return SITES, "keyword:" + rest.lower()
    elif colon and head == "regexp" and rest and rest.isascii():
        return SITES, "regexp:" + rest
    elif not colon:
        name = _host(re.sub(r"^\*\.", "", text))
        if name is not None and "." in name:
            return SITES, "domain:" + name
    raise _bad("rt_err_entry", value=shown)


# ── checking ─────────────────────────────────────────────────────────────────


def _entry_ok(kind: str, value: str) -> bool:
    """An entry an app wrote itself is not made prettier; it only has to be one."""
    if kind == SITES and value and len(value) <= ENTRY_MAX and value.isascii() and ":" not in value and not any(map(str.isspace, value)):
        return True  # a bare word: looked for anywhere in a name
    try:
        return read_entry(value)[0] == kind
    except RoutingError:
        return False


def check(data: Mapping[str, Any]) -> list[Problem]:
    """Everything that is wrong with a profile; empty: it can be saved and served."""
    out: list[Problem] = []

    def wrong(where: str, key: str, **params: object) -> None:
        out.append(Problem(_bad(key, **params), where))

    name = data.get(NAME)
    if not isinstance(name, str) or not name.strip() or name != name.strip() or len(name) > NAME_MAX or not name.isprintable():
        wrong(NAME, "rt_err_name", max=NAME_MAX)
    for (_, kind), field in LISTS.items():
        value = data.get(field, [])
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            wrong(field, "rt_err_list", field=field)
            continue
        if len(value) > ENTRIES_MAX:
            wrong(field, "rt_err_many", field=field, max=ENTRIES_MAX)
            continue
        for bad in [v for v in value if not _entry_ok(kind, v)][:5]:
            wrong(field, "rt_err_entry_in", field=field, value=bad[:60])
    for field in (GLOBAL, FAKE_DNS):
        if field in data and not (isinstance(data[field], bool) or str(data[field]).lower() in ("true", "false")):
            wrong(field, "rt_err_field", field=field, known="true, false")
    if ORDER in data and str(data[ORDER]).lower() not in ORDERS:
        wrong(ORDER, "rt_err_field", field=ORDER, known=", ".join(ORDERS))
    if STRATEGY in data and data[STRATEGY] not in STRATEGIES:
        wrong(STRATEGY, "rt_err_field", field=STRATEGY, known=", ".join(STRATEGIES))
    for side, prefix in DNS_SIDES.items():
        kind, url, address = dns_of(data, side)
        if kind and kind not in DNS_TYPES:
            wrong(f"{prefix}DNSType", "rt_err_field", field=f"{prefix}DNSType", known=", ".join(DNS_TYPES))
        if url and not _url_ok(url):
            wrong(f"{prefix}DNSDomain", "rt_err_url", field=f"{prefix}DNSDomain")
        if kind == "DoH" and not url:
            wrong(f"{prefix}DNSDomain", "rt_err_doh", field=f"{prefix}DNSDomain")
        if address and _network(address) is None:
            wrong(f"{prefix}DNSIP", "rt_err_ip", field=f"{prefix}DNSIP", value=address[:60])
    hosts = data.get(HOSTS, {})
    if not isinstance(hosts, dict) or len(hosts) > HOSTS_MAX or not all(
            isinstance(v, str) and _host(k) is not None and _network(v) is not None for k, v in hosts.items()):
        wrong(HOSTS, "rt_err_hosts", max=HOSTS_MAX)
    for field in GEO_URLS:
        if data.get(field) and not _url_ok(data[field]):
            wrong(field, "rt_err_url", field=field)
    if not out and (size := len(happ_value(data))) > HEADER_MAX:
        wrong("", "rt_err_size", size=size, max=HEADER_MAX)
    return out


def _url_ok(value: object) -> bool:
    return isinstance(value, str) and len(value) <= URL_MAX and value.isascii() and _URL_RE.match(value) is not None


# ── what an app gets ─────────────────────────────────────────────────────────


def packed(data: Mapping[str, Any]) -> str:
    """The base64 of the JSON, without a space too many. (The names stay UTF-8: shorter than escapes.)"""
    return base64.b64encode(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).decode("ascii")


def link(client: str, data: Mapping[str, Any]) -> str:
    """What opens *client* (Happ, INCY) and adds the profile there, switched on."""
    if client not in (HAPP, INCY):
        raise _bad("rt_err_not_profile")
    return f"{client}://routing/onadd/{packed(data)}"


def happ_value(data: Mapping[str, Any]) -> str:
    return link(HAPP, data)


_RULE_IDS = uuid.UUID("5e0c1f0e-5a55-4d0c-9e3b-6f0f5a1c7d11")


def v2raytun_object(data: Mapping[str, Any]) -> dict[str, Any]:
    """The same rules after the example in docs.v2raytun.com. One rule per list: in Xray a rule with
    both sites and addresses needs BOTH to match. The ids are the same every time. The app has geo
    files of its own, so the admin's own categories are left out: it would refuse all the rules."""
    name = str(data.get(NAME) or "")

    def rule(way: str, what: str, **match: Any) -> dict[str, Any]:
        return {**match, "id": str(uuid.uuid5(_RULE_IDS, f"{name}:{way}:{what}")).upper(), "outboundTag": way,
                "type": "field", "__name__": f"{way} {what}"}

    rules = [rule(way, kind, **{"domain" if kind == SITES else "ip": found})
             for way in order_of(data) for kind in KINDS
             if (found := [entry for entry in entries(data, way, kind) if not _named_own(entry)])]
    if everything_else(data) == DIRECT:
        rules.append(rule(DIRECT, "rest", network="tcp,udp"))
    return {"domainStrategy": strategy_of(data), "id": str(uuid.uuid5(_RULE_IDS, name)).upper(), "balancers": [],
            "domainMatcher": "hybrid", "rules": rules, "name": name}


def v2raytun_value(profile: RoutingProfile) -> str:
    return profile.v2raytun or packed(v2raytun_object(profile.data))


def read_v2raytun(text: str) -> str:
    """The admin's own export: exactly the base64 the app gave (the JSON itself is packed as it is)."""
    text = text.strip()
    if len(text) > SOURCE_MAX:
        raise _bad("rt_err_too_large", max=SOURCE_MAX // 1024)
    raw = text if text.startswith("{") else _from_base64("".join(text.split()))
    data = read_json(raw)
    if not isinstance(data.get("rules"), list) or not data["rules"]:
        raise _bad("rt_err_not_v2raytun")
    value = base64.b64encode(raw.encode("utf-8")).decode("ascii") if text.startswith("{") else "".join(text.split())
    if len(value) > HEADER_MAX:
        raise _bad("rt_err_size", size=len(value), max=HEADER_MAX)
    return value


def client_of(user_agent: str | None) -> str | None:
    """Which app asks, by its User-Agent (``Happ/3.1.0``, ``INCY/2.0/ios``, ``v2raytun/ios``)."""
    match = _CLIENT_RE.match((user_agent or "").strip())
    return match.group(1).lower() if match is not None else None


def off_value(client: str | None) -> str | None:
    """What switches the app's routing off; v2rayTun has no such word: without the header it goes
    back to the person's own rules."""
    return {HAPP: HAPP_OFF, INCY: INCY_OFF}.get(client or "")


def header_value(client: str | None, profile: RoutingProfile, *, v2raytun: bool) -> str | None:
    """The ``routing`` header for *client*, or None: it gets none. :class:`RoutingError` for a profile
    that cannot be sent (a row changed past the bot's checks)."""
    if client == HAPP:
        value = happ_value(profile.data)
    elif client == INCY:
        value = packed(profile.data)
    elif client == V2RAYTUN and v2raytun:
        value = v2raytun_value(profile)
    else:
        return None
    if not value.isascii() or not value.isprintable() or len(value) > HEADER_MAX:
        raise _bad("rt_err_size", size=len(value), max=HEADER_MAX)
    return value


# ── a change ─────────────────────────────────────────────────────────────────


def version(data: Mapping[str, Any]) -> str:
    """A digest of what a profile holds: two equal ones are the same version."""
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=False).encode()).hexdigest()[:8]


def touched(new: Mapping[str, Any], old: Mapping[str, Any] | None, now: int) -> dict[str, Any]:
    """*new* as it is saved over *old*: LastUpdated later than before when anything else changed (an
    app replaces its geo files only then), the name — which an app knows the profile by — as it was."""
    fields = {k: v for k, v in new.items() if k != LAST_UPDATED}
    if old is not None:
        fields[NAME] = old.get(NAME, fields.get(NAME))
        if fields == {k: v for k, v in old.items() if k != LAST_UPDATED}:
            return dict(old)
    before = max((int(s) for source in (new, old or {}) if (s := str(source.get(LAST_UPDATED) or "")).isascii() and s.isdigit() and len(s) <= 12),
                 default=0)
    return changed(new, **{NAME: fields.get(NAME), LAST_UPDATED: str(max(now, before + 1))})


# ── who gets what ────────────────────────────────────────────────────────────

# «Off» is said for one update period of the subscription and an hour more: an app that is
# a little late must hear it too.
OFF_SLACK = 3600


@dataclass(frozen=True, slots=True)
class RoutingSettings:
    """``schema_meta`` ``routing``. Never switched on: nothing is served."""

    on: bool = False
    # When it was last switched on and off (0: never).
    started_at: int = 0
    stopped_at: int = 0
    default: int = 0
    # v2rayTun gets the profile too.
    v2raytun: bool = False

    def as_json(self) -> str:
        return json.dumps({"on": self.on, "started_at": self.started_at, "stopped_at": self.stopped_at,
                           "default": self.default, "v2raytun": self.v2raytun}, sort_keys=True)


def read_settings(raw: str | None) -> RoutingSettings:
    """The stored setting; anything damaged reads as «off»."""
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        return RoutingSettings()

    def number(name: str) -> int:
        value = data.get(name)
        return value if type(value) is int and value > 0 else 0

    return RoutingSettings(on=data.get("on") is True, started_at=number("started_at"), stopped_at=number("stopped_at"),
                           default=number("default"), v2raytun=data.get("v2raytun") is True)


@dataclass(frozen=True, slots=True)
class RoutingChoice:
    """What a template or a subscription says of the rules. *profile* 0: the default one.
    *stopped_at*: when it was left without rules (0: never)."""

    none: bool = False
    profile: int = 0
    stopped_at: int = 0


# The default profile, whichever it is.
DEFAULT_ROUTING = RoutingChoice()


def profile_of(settings: RoutingSettings, template: RoutingChoice) -> int:
    """The id of the profile a subscription of *template* gets; 0: none."""
    return 0 if not settings.on or template.none else template.profile or settings.default


def saying_off(
    settings: RoutingSettings, template: RoutingChoice, own: RoutingChoice, *, created: int, now: int, period: int,
) -> bool:
    """Whether the subscription still has to tell the apps to switch their routing off: it has no
    rules now and had some less than an update *period* ago. What left it without them FIRST
    counts: after that there was nothing left to switch off. One that was without rules before they
    were switched on, or was *created* later, never had any."""
    causes = []
    if template.none:  # chosen for the template, or the subscription came to it later
        causes.append(max(template.stopped_at, 0 if own.none else own.stopped_at))
    if own.none:
        causes.append(own.stopped_at)
    if not settings.on:
        causes.append(settings.stopped_at)
    since = min(causes, default=0)
    return since >= max(settings.started_at, created, 1) and abs(now - since) < period + OFF_SLACK


@dataclass(frozen=True, slots=True)
class RoutingView:
    """What the subscription endpoint read for one request. *profile* None: there is none to send,
    or its row cannot be read."""

    settings: RoutingSettings
    profile: RoutingProfile | None = None
