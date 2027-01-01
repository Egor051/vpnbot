"""Subscription and key templates — what a subscription holds and what its keys are called.

docs/key-templates.md. Pure logic (no database, no I/O): the bot's service, the
subscription process and the tests all use it.

* A **subscription template** is a name, a description, a kind and an ORDERED list of
  members. A member is (protocol member x route) plus an optional **name template**:
  * member — ``xray_tcp`` / ``xray_http_<base|multi|antisib>`` / ``hysteria2`` (the
    composition seam's vocabulary, services/key_bundles.member_name), or ``own:<code>``: a
    key type of the admin's own on one of these five (services/key_types.py);
  * route, «Серверы» — ``all`` (main and every relay enabled and «в подписках»), ``direct``
    (main), ``relay:<name>`` (that relay), ``relays`` (every such relay without main),
    ``relays:internal`` / ``relays:external`` (the same, only the relays of that role,
    docs/failover.md) or ``servers:<list>`` (the servers it names, written as ``direct`` and
    ``relay:<name>``: a relay may be called ``main``). A list has ONE form, the canonical one
    of :func:`servers_route`;
  * name — a name template, or ``None``: the kind's own naming rule
    (services/key_naming.py), byte for byte what a subscription served before templates.
* The **order** of a template says how members on several servers stand
  (:func:`expand`): ``server`` — the members of one route together, a group per server, at
  the place of the first of them; ``protocol`` — each member through all its servers at its
  own place. The keys are the same either way.
* Every template can be renamed, changed and deleted. Two were seeded (``basic`` /
  ``extended``, :data:`FACTORY_MEMBERS`): as long as such a template keeps the factory
  members, its subscriptions are ordered and named by the kind's own rule, byte for byte
  what they were before templates (:attr:`BundleTemplate.factory`). The factory lists live
  here, so a template can be made from them whatever became of those two.
* Which servers a template's subscriptions leave out is each server's policy
  (docs/servers.md), whatever the kind.
* A **name template** is text with placeholders — :data:`BUILTIN_PLACEHOLDERS` plus the
  admin's own (:class:`Placeholder`). An unknown placeholder is an error when the
  template is SAVED (:func:`check_name_template`), never when a key is served.
* The name is display only: the ``#fragment`` of the link. ``email_label`` (Xray's
  email, the hy2 auth id — what reconcile, the stats and anomaly detection match on)
  is never touched. ``{rand}`` is the key's stored ``name_rand``, drawn once when the
  key was created, so a name never changes between two fetches.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from urllib.parse import quote

from services.routing_profiles import DEFAULT_ROUTING, RoutingChoice
from services.errors import InvalidOperation

MEMBERS: tuple[str, ...] = ("xray_tcp", "hysteria2", "xray_http_base", "xray_http_multi", "xray_http_antisib")
# «⚡️ Авто» (:attr:`BundleTemplate.auto`) chooses from the keys of these types, no more than so many of them.
# Not from Hysteria2: an Xray core older than 26 refuses the whole config for one. The other two XHTTP types
# reach the same servers.
AUTO_MEMBERS: frozenset[str] = frozenset({"xray_tcp", "xray_http_base"})
AUTO_MAX = 8
# A key type of the admin's own (services/key_types.py): ``own:<code>``. Its code is the only
# thing a template and a key remember about it.
OWN_PREFIX = "own:"
OWN_CODE_MAX = 20
OWN_CODE_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,19}$")
KINDS: tuple[str, ...] = ("basic", "extended")
VISIBILITIES: tuple[str, ...] = ("approved", "admins")
ORDER_SERVER = "server"
ORDER_PROTOCOL = "protocol"
ORDERS: tuple[str, ...] = (ORDER_SERVER, ORDER_PROTOCOL)
# Main and every relay «в подписках».
ROUTE_ALL = "all"
ROUTE_DIRECT = "direct"
ROUTE_RELAYS = "relays"
# The same for the relays of one role; the key is ``relays.location``.
ROUTE_INTERNAL = "relays:internal"
ROUTE_EXTERNAL = "relays:external"
# A route of a GROUP of relays → the role it takes (None: any).
GROUP_ROUTES: dict[str, str | None] = {ROUTE_RELAYS: None, ROUTE_INTERNAL: "internal", ROUTE_EXTERNAL: "external"}
ROUTE_RELAY_PREFIX = "relay:"
# The servers chosen one by one: ``servers:direct,relay:ru1``.
ROUTE_SERVERS_PREFIX = "servers:"
SERVERS_MAX = 64
_RELAY_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")

# The placeholders every name template may use. {n} only in a subscription's members. {type}, the
# name of a key type of the admin's own, came last: a placeholder of that name the admin made
# before it keeps its value and wins (:func:`render_name`).
BUILTIN_PLACEHOLDERS: tuple[str, ...] = (
    "rand", "proto", "profile", "route", "relay", "flag", "mark", "n", "label", "type",
)
LATE_PLACEHOLDERS: frozenset[str] = frozenset({"type"})
SINGLE_ONLY_REFUSED: frozenset[str] = frozenset({"n"})
# {rand:N}: 1..RAND_MAX characters of the stored random tag.
RAND_DEFAULT = 5
RAND_MAX = 12
PLACEHOLDER_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,23}$")
_TOKEN_RE = re.compile(r"\{([^{}]*)\}")
_RAND_N_RE = re.compile(r"^rand:(\d{1,2})$")

# What a client shows: a name longer than this is cut by most clients, a fragment longer than
# FRAGMENT_MAX_BYTES (percent-encoded) bloats every link of the subscription.
NAME_MAX_CHARS = 64
FRAGMENT_MAX_BYTES = 256
TEMPLATE_MAX_CHARS = 120
MEMBERS_MAX = 40
PLACEHOLDERS_MAX = 30
PLACEHOLDER_VALUE_MAX = 32

PROTO_NAMES: dict[str, str] = {
    "xray_tcp": "VLESS",
    "xray_http_base": "XHTTP",
    "xray_http_multi": "XHTTP",
    "xray_http_antisib": "XHTTP",
    "hysteria2": "HY2",
}


class TemplateError(InvalidOperation):
    """A template or a placeholder the admin cannot save; *key* is its i18n text."""

    def __init__(self, message: str, *, key: str, params: Mapping[str, object] | None = None) -> None:
        super().__init__(message, key=key, params=dict(params or {}))


@dataclass(frozen=True, slots=True)
class TemplateMember:
    member: str
    route: str = ROUTE_DIRECT
    name: str | None = None

    @property
    def relay(self) -> str | None:
        """The relay of a ``relay:<name>`` route, else None."""
        return self.route[len(ROUTE_RELAY_PREFIX):] if self.route.startswith(ROUTE_RELAY_PREFIX) else None


def _factory(kind: str, routes: Sequence[str]) -> tuple[TemplateMember, ...]:
    members = ("xray_tcp", "hysteria2") if kind == "basic" else MEMBERS
    return tuple(TemplateMember(member, route) for route in routes for member in members)


# The two compositions every installation starts with, by kind: every member on all the
# servers, under the kind's own names.
FACTORY_MEMBERS: dict[str, tuple[TemplateMember, ...]] = {kind: _factory(kind, (ROUTE_ALL,)) for kind in KINDS}
# The same as they were written before there was a route for all the servers (up to v3.9.0): the
# direct members, then the same through the relays. By server they expand to the same keys in
# the same order (tests/test_key_templates.py), so :func:`modern_members` reads one as the other.
OLD_FACTORY_MEMBERS: dict[str, tuple[TemplateMember, ...]] = {
    kind: _factory(kind, (ROUTE_DIRECT, ROUTE_RELAYS)) for kind in KINDS}


def modern_members(members: tuple[TemplateMember, ...], order: str) -> tuple[TemplateMember, ...]:
    """*members*, or today's factory list when they are the old one of :data:`OLD_FACTORY_MEMBERS`."""
    if order == ORDER_SERVER:
        for kind, old in OLD_FACTORY_MEMBERS.items():
            if members == old:
                return FACTORY_MEMBERS[kind]
    return members


@dataclass(frozen=True, slots=True)
class BundleTemplate:
    """*description* / *description_en*: the admin's text of the choice screen in Russian /
    English, '' for the automatic one (services/template_text.py)."""

    id: int
    name: str
    kind: str
    members: tuple[TemplateMember, ...]
    slug: str | None = None
    description: str = ""
    is_default: bool = False
    visibility: str = "approved"
    description_en: str = ""
    # The routing rules of its subscriptions (docs/routing.md).
    routing: RoutingChoice = DEFAULT_ROUTING
    # How the keys on several servers stand, one of ORDERS.
    order: str = ORDER_SERVER
    # Happ and INCY get configs with «⚡️ Авто» instead of links (docs/subscription.md).
    auto: bool = False

    @property
    def factory_members(self) -> str | None:
        """The kind of a seeded template with its factory members, in whatever order, else None."""
        return self.slug if self.slug == self.kind and self.members == FACTORY_MEMBERS.get(self.kind) else None

    @property
    def factory(self) -> str | None:
        """The kind of an UNTOUCHED seeded template, else None.

        Its subscriptions are served by the kind's rule (services/key_bundles.template_order),
        which knows one order only: with another one the template is served by its list.
        Not the same as a template that happens to list the same members: that one has always
        been served by its own list, which orders a relay taken out of «в подписках» last."""
        return self.factory_members if self.order == ORDER_SERVER else None

    @property
    def order_matters(self) -> bool:
        """Whether any member is on several servers: the others stand where the list puts them."""
        return any(several_servers(m.route) for m in self.members)

    @property
    def unnamed(self) -> bool:
        """A seeded template the admin has not named: «Базовая» / "Basic" in the reader's language."""
        return self.slug is not None and self.name == self.slug

    @property
    def named(self) -> bool:
        """Whether any member has a name template of its own (else the kind's rule names all)."""
        return any(m.name is not None for m in self.members)


@dataclass(frozen=True, slots=True)
class Placeholder:
    """The admin's own placeholder: ``{name}`` → *value*, or a server's own value
    (``main`` or a relay's name) from *per_server*."""

    name: str
    value: str = ""
    per_server: Mapping[str, str] = field(default_factory=dict)

    def value_for(self, server: str) -> str:
        return self.per_server.get(server, self.value)


@dataclass(frozen=True, slots=True)
class Expanded:
    """One slot of a subscription a template asks for: (member, relay or None) and its name template."""

    member: str
    relay: str | None
    name: str | None


# ── parsing and validation ───────────────────────────────────────────────────


def own_member(code: str) -> str:
    return OWN_PREFIX + code


def own_code(member: str) -> str | None:
    """The code of an ``own:<code>`` member; None: a factory key type, or not a member at all."""
    code = member[len(OWN_PREFIX):] if member.startswith(OWN_PREFIX) else ""
    return code if OWN_CODE_RE.fullmatch(code) else None


def member_ok(member: object) -> bool:
    """Whether *member* is written as one. That a type of the admin's own exists is asked where a
    template is saved (services/key_templates_admin.py)."""
    return isinstance(member, str) and (member in MEMBERS or own_code(member) is not None)


def parse_members(raw: str | Sequence[Mapping[str, object]]) -> tuple[TemplateMember, ...]:
    """The members of a template, from its stored JSON. TemplateError on anything off."""
    try:
        data = json.loads(raw) if isinstance(raw, str) else list(raw)
    except ValueError:
        raise TemplateError("members are not JSON", key="tpl_err_members") from None
    if not isinstance(data, list) or len(data) > MEMBERS_MAX:
        raise TemplateError("members are not a list", key="tpl_err_members")
    members: list[TemplateMember] = []
    for item in data:
        if not isinstance(item, dict):
            raise TemplateError("a member is not an object", key="tpl_err_members")
        member, route, name = item.get("member"), item.get("route", ROUTE_DIRECT), item.get("name")
        if not member_ok(member):
            raise TemplateError(f"unknown member {member!r}", key="tpl_err_member", params={"member": str(member)})
        canonical = canonical_route(route) if isinstance(route, str) else None
        if canonical is None:
            raise TemplateError(f"unknown route {route!r}", key="tpl_err_route", params={"route": str(route)})
        if name is not None and not isinstance(name, str):
            raise TemplateError("a name template is not text", key="tpl_err_members")
        members.append(TemplateMember(str(member), canonical, name))
    return tuple(members)


def dump_members(members: Sequence[TemplateMember]) -> str:
    return json.dumps([{"member": m.member, "route": m.route, "name": m.name} for m in members],
                      separators=(",", ":"), ensure_ascii=False)


def _one_server(route: str) -> tuple[str | None] | None:
    """The server of a route of one: (None,) — main; None: not such a route."""
    if route == ROUTE_DIRECT:
        return (None,)
    if route.startswith(ROUTE_RELAY_PREFIX) and _RELAY_NAME_RE.fullmatch(route[len(ROUTE_RELAY_PREFIX):]):
        return (route[len(ROUTE_RELAY_PREFIX):],)
    return None


def named_servers(route: str) -> tuple[str | None, ...] | None:
    """The servers *route* names one by one (None: main), else None: a group, or not a route."""
    if not route.startswith(ROUTE_SERVERS_PREFIX):
        return _one_server(route)
    servers: list[str | None] = []
    parts = route[len(ROUTE_SERVERS_PREFIX):].split(",")
    for part in parts if len(parts) <= SERVERS_MAX else ():
        one = _one_server(part)
        if one is None:
            return None
        servers += one
    return tuple(servers) or None


def servers_route(servers: Iterable[str | None]) -> str:
    """The one way a choice of servers (None: main) is written: each once, main first, the relays
    by name; one server — as its own ``direct`` or ``relay:<name>``."""
    chosen = set(servers)
    if not chosen or len(chosen) > SERVERS_MAX:
        raise TemplateError("no servers", key="tpl_err_no_servers")
    written = [ROUTE_DIRECT] if None in chosen else []
    written += [ROUTE_RELAY_PREFIX + relay for relay in sorted(relay for relay in chosen if relay is not None)]
    return written[0] if len(written) == 1 else ROUTE_SERVERS_PREFIX + ",".join(written)


def canonical_route(route: str) -> str | None:
    """*route* as it is stored; None: there is no such route."""
    if route == ROUTE_ALL or route in GROUP_ROUTES:
        return route
    servers = named_servers(route)
    return servers_route(servers) if servers is not None else None


def members_mark(members: Sequence[TemplateMember]) -> str:
    """What a button carries to say which list it was drawn from: pressed over another one, it is
    refused instead of changing a different key."""
    return hashlib.sha256(dump_members(members).encode()).hexdigest()[:8]


def route_ok(route: str) -> bool:
    return canonical_route(route) is not None


def several_servers(route: str) -> bool:
    """Whether a member on *route* is a key per server rather than one key."""
    return route == ROUTE_ALL or route in GROUP_ROUTES or route.startswith(ROUTE_SERVERS_PREFIX)


def route_servers(
    route: str, relays: Sequence[str], locations: Mapping[str, str | None] | None = None,
) -> tuple[str | None, ...]:
    """The servers a member on *route* gives a key on now: main (None) first, then of *relays*, in
    their order, those it takes. A relay that is not in *relays* gives none, named or not."""
    if route == ROUTE_ALL:
        return (None, *relays)
    if route in GROUP_ROUTES:
        role = GROUP_ROUTES[route]
        return tuple(relay for relay in relays if role is None or (locations or {}).get(relay) == role)
    named = named_servers(route) or ()
    return (*((None,) if None in named else ()), *(relay for relay in relays if relay in named))


def placeholders_in(text: str) -> list[str]:
    """Every ``{…}`` of *text*, as written (``rand:8`` included)."""
    return _TOKEN_RE.findall(text)


def check_name_template(text: str, custom: Sequence[str], *, in_subscription: bool = True) -> None:
    """A name template the admin may save: known placeholders only (``{n}`` only in a
    subscription), balanced braces, within :data:`TEMPLATE_MAX_CHARS`."""
    if not text.strip():
        raise TemplateError("an empty name template", key="tpl_err_name_empty")
    if len(text) > TEMPLATE_MAX_CHARS:
        raise TemplateError("a name template too long", key="tpl_err_name_long", params={"max": TEMPLATE_MAX_CHARS})
    if any(ord(ch) < 32 for ch in text):
        raise TemplateError("a control character", key="tpl_err_name_control")
    if text.count("{") != text.count("}") or _TOKEN_RE.sub("", text).count("{") or _TOKEN_RE.sub("", text).count("}"):
        raise TemplateError("unbalanced braces", key="tpl_err_braces")
    known = set(BUILTIN_PLACEHOLDERS) | set(custom)
    for token in placeholders_in(text):
        rand = _RAND_N_RE.match(token)
        if rand:
            if not 1 <= int(rand.group(1)) <= RAND_MAX:
                raise TemplateError("rand length", key="tpl_err_rand_len", params={"max": RAND_MAX})
            continue
        if token not in known or (not in_subscription and token in SINGLE_ONLY_REFUSED):
            raise TemplateError(f"unknown placeholder {{{token}}}", key="tpl_err_unknown", params={"name": token})


def check_placeholder(ph: Placeholder, *, existing: bool = False) -> None:
    """*existing*: a new value of one there is — it may have the name of a late built-in one."""
    taken = ph.name in BUILTIN_PLACEHOLDERS and not (existing and ph.name in LATE_PLACEHOLDERS)
    if not PLACEHOLDER_NAME_RE.match(ph.name) or taken or ph.name.startswith("rand"):
        raise TemplateError("a placeholder name", key="tpl_err_ph_name", params={"name": ph.name})
    for value in (ph.value, *ph.per_server.values()):
        if len(value) > PLACEHOLDER_VALUE_MAX or any(ord(ch) < 32 or ch in "{}" for ch in value):
            raise TemplateError("a placeholder value", key="tpl_err_ph_value", params={"max": PLACEHOLDER_VALUE_MAX})
    for server in ph.per_server:
        if server != "main" and not _RELAY_NAME_RE.match(server):
            raise TemplateError("a server name", key="tpl_err_ph_server", params={"server": server})


def parse_placeholders(raw: str | None) -> tuple[Placeholder, ...]:
    """The admin's placeholders as stored (schema_meta); a damaged value reads as none."""
    try:
        data = json.loads(raw) if raw else []
    except ValueError:
        return ()
    out: list[Placeholder] = []
    for item in data if isinstance(data, list) else []:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            continue
        per = item.get("per_server")
        per_server = {str(k): str(v) for k, v in per.items()} if isinstance(per, dict) else {}
        out.append(Placeholder(item["name"], str(item.get("value") or ""), per_server))
    return tuple(out[:PLACEHOLDERS_MAX])


def dump_placeholders(items: Sequence[Placeholder]) -> str:
    return json.dumps([{"name": p.name, "value": p.value, "per_server": dict(p.per_server)} for p in items],
                      ensure_ascii=False, sort_keys=True)


# ── composition ──────────────────────────────────────────────────────────────


def expand(
    members: Sequence[TemplateMember], relays: Sequence[str], locations: Mapping[str, str | None] | None = None,
    order: str = ORDER_SERVER,
) -> tuple[Expanded, ...]:
    """The slots a template asks for, in serving order. *relays*: the relays enabled and
    «в подписках», in relay order; *locations*: their roles (a relay without one belongs to
    neither «внутренние» nor «внешние»).

    A member gives a key on each server of its route (:func:`route_servers`): a relay switched
    off or kept out of subscriptions gives none, named or not (its page in «🖥 Серверы» switches
    them all). With *order* ``server`` the members of one route stand together at the place of
    the first of them, a group per server, each group in the members' order — so a factory list
    expands exactly to services.key_bundles.bundle_composition. With ``protocol`` each member
    stands at its own place, on all its servers in turn. A member of one server stands where the
    list puts it either way. A slot asked for twice is kept once, where — and under the name —
    it came first."""
    out: list[Expanded] = []
    seen: set[tuple[str, str | None]] = set()
    placed: set[str] = set()
    for m in members:
        group: Sequence[TemplateMember] = (m,)
        if order == ORDER_SERVER and several_servers(m.route):
            if m.route in placed:
                continue
            placed.add(m.route)
            group = [g for g in members if g.route == m.route]
        for server in route_servers(m.route, relays, locations):
            for g in group:
                if (g.member, server) not in seen:
                    seen.add((g.member, server))
                    out.append(Expanded(g.member, server, g.name))
    return tuple(out)


# ── names ────────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class NameContext:
    """What a name is rendered from (one key). *member*: its factory key type, the base of a type
    of the admin's own, whose name is *type*."""

    member: str
    label: str
    rand: str
    relay: str | None = None
    relay_marker: str = ""
    flag: str = ""
    mark: str = ""
    n: int | None = None
    type: str = ""


def render_name(text: str, ctx: NameContext, placeholders: Sequence[Placeholder] = ()) -> str:
    """*text* with its placeholders filled in. An unknown one (a placeholder deleted after the
    template was saved) renders as nothing — a key is always served."""
    custom = {p.name: p for p in placeholders}
    server = ctx.relay or "main"

    def one(match: re.Match[str]) -> str:
        word = match.group(1)
        rand = _RAND_N_RE.match(word)
        if rand:
            return ctx.rand[: max(1, min(RAND_MAX, int(rand.group(1))))]
        if word == "rand":
            return ctx.rand[:RAND_DEFAULT]
        if word == "proto":
            return PROTO_NAMES.get(ctx.member, ctx.member)
        if word == "profile":
            return ctx.member.removeprefix("xray_http_") if ctx.member.startswith("xray_http_") else ""
        if word == "route":
            return ctx.relay or "main"
        if word == "relay":
            return ctx.relay_marker
        if word == "flag":
            return ctx.flag
        if word == "mark":
            return ctx.mark
        if word == "n":
            return str(ctx.n) if ctx.n is not None else ""
        if word == "label":
            return ctx.label
        ph = custom.get(word)
        if ph is not None:
            return ph.value_for(server)
        return ctx.type if word == "type" else ""

    return _TOKEN_RE.sub(one, text).strip()


def name_problem(name: str) -> tuple[str, dict[str, object]] | None:
    """Why a rendered name cannot be a link's ``#fragment``: (i18n key, params), else None."""
    if not name:
        return "tpl_err_name_renders_empty", {}
    if len(name) > NAME_MAX_CHARS:
        return "tpl_err_name_renders_long", {"max": NAME_MAX_CHARS, "got": len(name)}
    if len(quote(name).encode()) > FRAGMENT_MAX_BYTES:
        return "tpl_err_name_renders_bytes", {"max": FRAGMENT_MAX_BYTES}
    return None
