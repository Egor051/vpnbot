"""«Проверить домен или IP» (docs/geo-files.md): which rule of a profile takes a site or an address, and
which categories of the originals name it.

The app decides on the phone; this goes through the same rules in the same order. A name is tried
first; when no rule takes it, and the profile says so (``DomainStrategy``), the addresses the name
has are — here as the main server's DNS gives them, which may differ from the phone's.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from services import routing_profiles as rp
from services.geo_files import (
    DOMAIN,
    FULL,
    GEOIP,
    GEOSITE,
    KEYWORD,
    TYPES,
    Domain,
    Span,
    category_of,
    domains,
    suffixes,
    with_domain,
    with_ip,
)

Address = ipaddress.IPv4Address | ipaddress.IPv6Address
_REGEXP_MAX = 500


@dataclass(frozen=True, slots=True)
class Geo:
    """What a rule may name: the originals (kind → file and its categories) and the admin's own ones
    (kind → category → entries). Either may be empty."""

    originals: Mapping[str, tuple[Path, Mapping[str, Span]]]
    own: Mapping[str, Mapping[str, Sequence[str]]]


@dataclass(frozen=True, slots=True)
class Taken:
    """*way*: direct / proxy / block. *rule*: the entry that took it, "" — none did: the rest."""

    way: str
    rule: str = ""


@dataclass(frozen=True, slots=True)
class Verdict:
    target: str
    # By its name, and by each of the addresses; what an app does with *target* is :attr:`taken`.
    taken: Taken
    address: str = ""
    addresses: tuple[str, ...] = ()
    # The categories of the originals that name it; the admin's own first.
    categories: tuple[str, ...] = ()


def _matches(domain: Domain, name: str) -> bool:
    if domain.kind == FULL:
        return name == domain.value
    if domain.kind == DOMAIN:
        return name == domain.value or name.endswith("." + domain.value)
    if domain.kind == KEYWORD:
        return bool(domain.value) and domain.value in name
    if len(domain.value) > _REGEXP_MAX:
        return False
    try:
        return re.search(domain.value, name) is not None
    except re.error:  # Go's syntax has things Python's has not
        return False


def _site(entry: str) -> Domain:
    prefix, colon, value = entry.partition(":")
    return Domain(TYPES[prefix.lower()], value, ()) if colon and prefix.lower() in TYPES else Domain(KEYWORD, entry, ())


def _in_category(entry: str, name: str, geo: Geo) -> bool:
    """``geosite:<category>[@<attribute>]`` takes in *name*."""
    named = category_of(entry)
    if named is None:
        return False
    code = named[1]
    own = geo.own.get(GEOSITE, {}).get(code)
    if own is not None:
        return any(_matches(_site(item), name) for item in own)
    path, spans = geo.originals.get(GEOSITE, (None, {}))
    span = spans.get(code)
    if path is None or span is None:
        return False
    wanted = entry.partition("@")[2].lower()
    if not wanted and with_domain(path, [span], name):
        return True
    ends = set(suffixes(name))
    for domain in domains(path, span):
        if domain.kind in (DOMAIN, FULL) and domain.value not in ends:
            continue  # the usual case, decided without a look at the rest
        if wanted and (wanted.removeprefix("!") in domain.attributes) == wanted.startswith("!"):
            continue
        if _matches(domain, name):
            return True
    return False


def _takes_site(entry: str, name: str, geo: Geo) -> bool:
    return _in_category(entry, name, geo) if entry.lower().startswith("geosite:") else _matches(_site(entry), name)


def _takes_ip(entry: str, address: Address, geo: Geo) -> bool:
    if not entry.lower().startswith("geoip:"):
        return _holds(entry, address)
    code = entry.partition(":")[2].lower()
    other = code.startswith("!")  # every address but the country's
    code = code.removeprefix("!")
    own = geo.own.get(GEOIP, {}).get(code)
    if own is not None:
        return any(_holds(item, address) for item in own) != other
    path, spans = geo.originals.get(GEOIP, (None, {}))
    span = spans.get(code)
    return path is not None and span is not None and bool(with_ip(path, [span], address)) != other


def _holds(network: str, address: Address) -> bool:
    try:
        return address in ipaddress.ip_network(network, strict=False)
    except ValueError:
        return False


def by_name(data: Mapping[str, Any], name: str, geo: Geo) -> Taken | None:
    """The first rule for sites that takes *name*, in the profile's order."""
    for way in rp.order_of(data):
        for entry in rp.entries(data, way, rp.SITES):
            if _takes_site(entry, name, geo):
                return Taken(way, entry)
    return None


def by_address(data: Mapping[str, Any], address: Address, geo: Geo) -> Taken | None:
    for way in rp.order_of(data):
        for entry in rp.entries(data, way, rp.IPS):
            if _takes_ip(entry, address, geo):
                return Taken(way, entry)
    return None


def categories_with(target: str | Address, geo: Geo) -> tuple[str, ...]:
    """Every category that names the site or holds the address."""
    if isinstance(target, str):
        kind = GEOSITE
        own = [code for code, items in geo.own.get(kind, {}).items() if any(_matches(_site(item), target) for item in items)]
    else:
        kind = GEOIP
        own = [code for code, items in geo.own.get(kind, {}).items() if any(_holds(item, target) for item in items)]
    path, spans = geo.originals.get(kind, (None, {}))
    if path is None:
        return tuple(f"{kind}:{code}" for code in own)
    found = with_domain(path, spans.values(), target) if isinstance(target, str) else with_ip(path, spans.values(), target)
    return tuple(f"{kind}:{code}" for code in (*own, *found))
