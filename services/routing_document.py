"""A routing profile as TEXT (docs/routing.md): the one writer and the one reader of the format.

    маршрутизация: RU без VPN
    версия: 3f9a1c0e
    остальное: через VPN
    порядок: блокировать, напрямую, через VPN
    стратегия: IPIfNonMatch
    fakedns: да
    dns vpn: DoH https://cloudflare-dns.com/dns-query 1.1.1.1
    dns напрямую: DoU 77.88.8.8
    dns адреса: cloudflare-dns.com = 1.1.1.1
    geoip: https://…/geoip.dat
    geosite: https://…/geosite.dat

    напрямую    | geosite:category-ru
    напрямую    | geoip:ru
    блокировать | domain:ads.example.net

* The words are Russian or English (``rt_doc_*`` of the catalogues, services/document_text.py).
* Sites and addresses are told apart by what they are; an entry that was there stays in the list
  it was in. The lines are the whole of the rules: one that is gone is deleted.
* The first field must be there: without it this is a part of a document. Any other field that is
  not there stays as it is — and so does every field of the profile the bot does not know, named
  in a comment.
* The name of a profile never changes: the apps know it by that. Only a new one is named here.

What is not changed in the text is not touched in the profile, whatever form the app gave it.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from services import routing_profiles as rp
from services.document_text import Problem, Reader, comments, head, lines_of, norm, reading, shown, word

_FIELDS = ("name", "version", "rest", "order", "strategy", "fakedns", "dns_remote", "dns_domestic", "hosts", "geoip", "geosite")
_WAY_WORDS = {way: way for way in rp.WAYS}
_BOOL_WORDS = {"yes": "yes", "no": "no"}
_GEO = {"geoip": rp.GEO_IP, "geosite": rp.GEO_SITE}
_HOST_RE = re.compile(r"^(\S+)\s*=\s*(\S+)$")


@dataclass(frozen=True, slots=True)
class RoutingDoc:
    """What a text says. *data*: the whole profile it makes of the one it was made from."""

    data: dict[str, Any]
    version: str | None = None
    lines: Mapping[str, int] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Change:
    """One difference of two profiles. *what*: ``field`` (*name* of _FIELDS, *old* → *new*), or
    ``added`` / ``removed`` (*name*: the way, *new* / *old*: the entry)."""

    what: str
    name: str
    old: str = ""
    new: str = ""


def way_word(way: str) -> str:
    return word(f"rt_doc_way_{way}")


def field_word(name: str) -> str:
    return word(f"rt_doc_field_{name}")


# ── writing ──────────────────────────────────────────────────────────────────


def _bool_word(value: object) -> str:
    return word(f"rt_doc_{'yes' if rp.is_true(value) else 'no'}")


def _dns(side: str) -> Callable[[Mapping[str, Any]], str]:
    return lambda data: " ".join(part for part in rp.dns_of(data, side) if part)


# {field: how the profile says it}
_SAID: dict[str, Callable[[Mapping[str, Any]], str]] = {
    "rest": lambda data: way_word(rp.everything_else(data)),
    "order": lambda data: ", ".join(way_word(way) for way in rp.order_of(data)),
    "strategy": rp.strategy_of,
    "fakedns": lambda data: _bool_word(data.get(rp.FAKE_DNS)),
    "dns_remote": _dns("remote"),
    "dns_domestic": _dns("domestic"),
    "hosts": lambda data: ", ".join(f"{name} = {address}" for name, address in rp.hosts_of(data).items()),
    "geoip": lambda data: str(data.get(rp.GEO_IP) or ""),
    "geosite": lambda data: str(data.get(rp.GEO_SITE) or ""),
}


def rules_of(data: Mapping[str, Any]) -> list[tuple[str, str]]:
    """(way, entry) of every rule, the ways in the order they are tried, the sites first."""
    return [(way, entry) for way in rp.order_of(data) for kind in rp.KINDS for entry in rp.entries(data, way, kind)]


def write_profile(data: Mapping[str, Any], *, version: bool = True) -> str:
    unknown = rp.unknown_fields(data)
    width = max(len(way_word(way)) for way in rp.WAYS)
    lines = [
        *comments("rt_doc_help", ways=", ".join(way_word(way) for way in rp.WAYS)),
        *(comments("rt_doc_unknown", fields=", ".join(shown(name) for name in unknown[:20])) if unknown else []),
        f"{field_word('name')}: {data.get(rp.NAME) or ''}".rstrip(),
        *([f"{field_word('version')}: {rp.version(data)}"] if version else []),
        *(f"{field_word(name)}: {say(data)}".rstrip() for name, say in _SAID.items()),
        "",
        *(f"{way_word(way):<{width}} | {entry}" for way, entry in rules_of(data)),
    ]
    return "\n".join(lines).rstrip() + "\n"


# ── reading ──────────────────────────────────────────────────────────────────


class _Reader(Reader):
    """The fields of one profile, each into the changes of the JSON."""

    def __init__(self) -> None:
        super().__init__()
        self.ways = reading("rt_doc_way_", _WAY_WORDS)
        self.fields = reading("rt_doc_field_", {name: name for name in _FIELDS})
        self.bools = reading("rt_doc_", _BOOL_WORDS)

    def way(self, line: int, name: str, value: str) -> str | None:
        return self.choice(line, name, value, self.ways, [way_word(way) for way in rp.WAYS])

    def rest(self, line: int, value: str) -> dict[str, Any]:
        way = self.way(line, field_word("rest"), value)
        if way == rp.BLOCK:
            self.wrong(line, "tpl_doc_err_value", field=field_word("rest"), value=shown(value),
                       known=", ".join(way_word(w) for w in (rp.PROXY, rp.DIRECT)))
            return {}
        return {rp.GLOBAL: "true" if way == rp.PROXY else "false"} if way is not None else {}

    def order(self, line: int, value: str) -> dict[str, Any]:
        ways = [self.ways.get(norm(part)) for part in re.split(r"[,→>]", value)]
        order = "-".join(way or "?" for way in ways)
        if order in rp.ORDERS:
            return {rp.ORDER: order}
        self.wrong(line, "rt_doc_err_order", value=shown(value), ways=", ".join(way_word(way) for way in rp.WAYS))
        return {}

    def strategy(self, line: int, value: str) -> dict[str, Any]:
        found = self.choice(line, field_word("strategy"), value, {norm(s): s for s in rp.STRATEGIES}, rp.STRATEGIES)
        return {rp.STRATEGY: found} if found is not None else {}

    def fakedns(self, line: int, value: str) -> dict[str, Any]:
        found = self.choice(line, field_word("fakedns"), value, self.bools, [word("rt_doc_yes"), word("rt_doc_no")])
        return {rp.FAKE_DNS: "true" if found == "yes" else "false"} if found is not None else {}

    def dns(self, line: int, name: str, value: str) -> dict[str, Any]:
        """``DoH https://… 1.1.1.1`` — the kind, the URL and the address, any of them."""
        prefix = rp.DNS_SIDES[name.removeprefix("dns_")]
        said = {"Type": "", "Domain": "", "IP": ""}
        kinds = {kind.casefold(): kind for kind in rp.DNS_TYPES}
        for part in value.split():
            place = ("Type" if part.casefold() in kinds else "Domain" if "://" in part else "IP")
            if said[place]:
                self.wrong(line, "rt_doc_err_dns", value=shown(value))
                return {}
            said[place] = kinds.get(part.casefold(), part)
        # The older spelling of the address must not outlive a new one.
        return {**{f"{prefix}DNS{place}": text for place, text in said.items()}, f"{prefix}Dns": None}

    def hosts(self, line: int, value: str) -> dict[str, Any]:
        out: dict[str, str] = {}
        for part in filter(None, (p.strip() for p in value.split(","))):
            match = _HOST_RE.match(part)
            if match is None:
                self.wrong(line, "rt_doc_err_host", value=shown(part))
                return {}
            out[match.group(1)] = match.group(2)
        return {rp.HOSTS: out}

    def field(self, line: int, name: str, value: str) -> dict[str, Any]:
        if name in _GEO:
            return {_GEO[name]: value}
        if name.startswith("dns_"):
            return self.dns(line, name, value)
        read: Callable[[int, str], dict[str, Any]] = getattr(self, name)
        return read(line, value)

    def rule(self, line: int, text: str, base: Mapping[str, Any]) -> tuple[str, str, str] | None:
        """(way, kind, entry) of a line."""
        first, _, entry = text.partition("|")
        way, entry = self.way(line, word("rt_doc_way"), first), entry.strip()
        if way is None:
            return None
        for kind in rp.KINDS:  # what was there stays where, and as, it was
            if entry in rp.entries(base, way, kind):
                return way, kind, entry
        try:
            return (way, *rp.read_entry(entry))
        except rp.RoutingError as exc:
            self.failed(line, exc)
            return None


def read_field(name: str, value: str) -> tuple[dict[str, Any], tuple[Problem, ...]]:
    """One field as the text would have it: what it changes in the JSON (None: the field goes)."""
    reader = _Reader()
    return reader.field(1, name, value.strip()), tuple(Problem(problem.error) for problem in reader.problems)


def with_fields(data: Mapping[str, Any], said: Mapping[str, Any]) -> dict[str, Any]:
    """*data* with what :func:`read_field` said."""
    kept = {key: value for key, value in data.items() if not (key in said and said[key] is None)}
    return {**kept, **{key: value for key, value in said.items() if value is not None}}


# The field of the JSON → the field of the text.
_PLACE = {rp.NAME: "name", rp.GLOBAL: "rest", rp.ORDER: "order", rp.STRATEGY: "strategy", rp.FAKE_DNS: "fakedns",
          rp.HOSTS: "hosts", rp.GEO_IP: "geoip", rp.GEO_SITE: "geosite",
          **{f"{prefix}DNS{part}": f"dns_{side}" for side, prefix in rp.DNS_SIDES.items() for part in ("Type", "Domain", "IP")}}


def parse_profile(text: str, base: Mapping[str, Any], *, named: bool) -> tuple[RoutingDoc, tuple[Problem, ...]]:
    """What *text* makes of *base* — the profile it was written from, or an empty new one. *named*:
    the profile is there already, and keeps its name."""
    reader = _Reader()
    lines: dict[str, int] = {}
    said: dict[str, Any] = {}
    version: str | None = None
    rules: dict[tuple[str, str, str], int] = {}
    for number, raw in enumerate(lines_of(text), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "|" in line:
            rule = reader.rule(number, line, base)
            if rule is not None and rule in rules:
                reader.wrong(number, "tpl_doc_err_twice", field=shown(rule[2]), first=rules[rule])
            elif rule is not None:
                rules[rule] = number
            continue
        found = head(line)
        name = reader.fields.get(found[0]) if found is not None else None
        if found is None or found[0] in ("domain", "full", "keyword", "regexp") or (
                name in _GEO and found[1] and "://" not in found[1]):  # a rule without its way
            reader.wrong(number, "rt_doc_err_line", value=shown(line))
            continue
        if name is None:
            reader.wrong(number, "tpl_doc_err_field", value=shown(found[0]), known=", ".join(map(field_word, _FIELDS)))
            continue
        if name in lines:
            reader.wrong(number, "tpl_doc_err_twice", field=field_word(name), first=lines[name])
            continue
        lines[name] = number
        value = found[1]
        if name == "version":
            version = value
        elif name == "name":
            if named and value != base.get(rp.NAME):
                reader.wrong(number, "rt_doc_err_name", name=shown(str(base.get(rp.NAME) or "")))
            said[rp.NAME] = value
        elif norm(value) != norm(_SAID[name](base)):
            change = reader.field(number, name, value)
            if _SAID[name](with_fields(base, change)) != _SAID[name](base):  # the same in other words: left in its form
                said.update(change)
    if "name" not in lines:
        reader.wrong(None, "tpl_doc_err_whole", field=field_word("name"))
    data = with_fields(base, said)
    for (way, kind), field_name in rp.LISTS.items():
        entries = [entry for (w, k, entry) in rules if (w, k) == (way, kind)]
        if entries or field_name in base:
            data[field_name] = entries
    if not reader.problems:
        for problem in rp.check(data):
            reader.failed(lines.get(_PLACE.get(problem.field, "")), problem.error)
    return RoutingDoc(data, version, lines), tuple(sorted(reader.problems, key=lambda p: (p.line is None, p.line or 0)))


# ── differences ──────────────────────────────────────────────────────────────


def profile_changes(old: Mapping[str, Any], new: Mapping[str, Any]) -> list[Change]:
    """What saving *new* over *old* changes, in words; LastUpdated is the bot's own."""
    out = [Change("field", name, say(old), say(new)) for name, say in _SAID.items() if say(old) != say(new)]
    for way in rp.WAYS:
        for kind in rp.KINDS:
            before, after = rp.entries(old, way, kind), rp.entries(new, way, kind)
            out += [Change("added", way, new=entry) for entry in after if entry not in before]
            out += [Change("removed", way, old=entry) for entry in before if entry not in after]
            if before != after and sorted(before) == sorted(after):
                out.append(Change("order", way, new="\n".join(after)))
    names = [n for n in dict.fromkeys((*old, *new)) if n not in rp.KNOWN and old.get(n) != new.get(n)]
    out += [Change("other", name) for name in names]
    return out
