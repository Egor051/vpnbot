"""Whose a DNS record is and who looks at it — before the admin changes it (docs/dns.md).

Two different things, both read from the bot's DB and settings, never guessed from a
name's shape:

* OWNERS — the records the bot itself writes and keeps (``dns_records``: the server's
  domain of the first setup, the fallback hub's origin; ``failover_names``: the fallback
  mode's failover set, switched between main and the hub; ``relay_names``: the proxies'
  name and a dead internal relay's, docs/relay-roles.md). An owned record is changed
  in the DNS editor only after a separate «это сломает …» warning (services/dns.py
  refuses the write without it): the bot rewrites it on its next switch / IP change, or
  refuses to, if it now points somewhere the bot does not know.
* DEPENDENTS — what clients and relays reach through the name: the address and SNI in
  the keys and the subscription (XRAY_PUBLIC_HOST, HYSTERIA2_HOST / HYSTERIA2_SNI,
  SOCKS5_HOST, AWG_ENDPOINT_HOST), the relays' public hosts, the name their agents
  forward to (the upstream) and the one the bot manages them through (SSH). Shown on
  the record and in every plan that touches it.

Only the address records matter to either (A for the owners — the bot writes nothing
else —, A / AAAA / CNAME for the dependents): a TXT or MX record of the same name
moves no client.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import TypeVar

from config.settings import Settings
from repositories.dns_records import DnsRecordsRepository
from repositories.failover import FailoverRepository
from repositories.relays import RelayRepository

# The record types clients resolve an address through.
ADDRESS_TYPES = frozenset({"A", "AAAA", "CNAME"})
# The bot writes A records only (services/dns.py write_a / upsert_a, the failover switch).
OWNED_TYPES = frozenset({"A"})
# An owner kind → the i18n key of what the change breaks (i18n ``dns_owner_*``).
OWNER_KINDS = ("host", "fallback_origin", "failover", "relay_name")


@dataclass(frozen=True, slots=True)
class Owner:
    """Why the bot owns a record: ``kind`` (one of :data:`OWNER_KINDS`) and the name."""

    kind: str
    name: str


@dataclass(frozen=True, slots=True)
class Dependent:
    """One thing that reaches the server through a name: ``kind`` (i18n
    ``dns_dep_<kind>``) and its detail (a setting's name, a relay's name)."""

    kind: str
    detail: str


@dataclass(frozen=True, slots=True)
class RecordImpact:
    owners: tuple[Owner, ...] = ()
    dependents: tuple[Dependent, ...] = ()

    @property
    def owned(self) -> bool:
        return bool(self.owners)

    @property
    def empty(self) -> bool:
        return not self.owners and not self.dependents

    def merged(self, other: RecordImpact) -> RecordImpact:
        return RecordImpact(
            owners=tuple(dict.fromkeys((*self.owners, *other.owners))),
            dependents=tuple(dict.fromkeys((*self.dependents, *other.dependents))),
        )


@dataclass(frozen=True, slots=True)
class ImpactIndex:
    """Owners and dependents of every name, read once (a page of records is marked
    with one read of the DB)."""

    owners: dict[str, tuple[Owner, ...]] = field(default_factory=dict)
    dependents: dict[str, tuple[Dependent, ...]] = field(default_factory=dict)

    def of(self, name: str, rtype: str) -> RecordImpact:
        key = _key(name)
        return RecordImpact(
            owners=self.owners.get(key, ()) if rtype in OWNED_TYPES else (),
            dependents=self.dependents.get(key, ()) if rtype in ADDRESS_TYPES else (),
        )


class DnsImpact:
    def __init__(
        self,
        *,
        settings: Settings,
        records: DnsRecordsRepository,
        failover: FailoverRepository,
        relays: RelayRepository,
    ) -> None:
        self.settings = settings
        self.records = records
        self.failover = failover
        self.relays = relays

    async def index(self) -> ImpactIndex:
        owners: dict[str, list[Owner]] = {}
        for row in await self.records.list_all():
            if row.type in OWNED_TYPES and row.purpose in OWNER_KINDS:
                _add(owners, row.name, Owner(row.purpose, _key(row.name)))
        for name in await self.failover.list_names():
            _add(owners, name.name, Owner("failover", _key(name.name)))
        for held in await self.relays.list_names():
            _add(owners, held.name, Owner("relay_name", _key(held.name)))
        dependents: dict[str, list[Dependent]] = {}
        for kind, detail, value in self._settings_names():
            _add(dependents, value, Dependent(kind, detail))
        for relay in await self.relays.list_all():
            _add(dependents, relay.host, Dependent("relay_host", relay.name))
            if relay.agent is not None:
                _add(dependents, relay.agent.target_host, Dependent("relay_upstream", relay.name))
                _add(dependents, relay.agent.ssh_host, Dependent("relay_ssh", relay.name))
        return ImpactIndex(
            owners={k: tuple(v) for k, v in owners.items()},
            dependents={k: tuple(v) for k, v in dependents.items()},
        )

    async def of(self, name: str, rtype: str) -> RecordImpact:
        return (await self.index()).of(name, rtype)

    def _settings_names(self) -> Iterable[tuple[str, str, str]]:
        s = self.settings
        yield "xray_host", "XRAY_PUBLIC_HOST", s.xray_public_host
        yield "hy2_host", "HYSTERIA2_HOST", s.hysteria2_host
        yield "hy2_sni", "HYSTERIA2_SNI", s.hysteria2_sni
        if s.subscription_public_port > 0:
            # The subscription's link is built on HYSTERIA2_SNI (else HYSTERIA2_HOST) —
            # bot/bundles.py subscription_host.
            yield "subscription", "SUBSCRIPTION_PUBLIC_PORT", (s.hysteria2_sni or s.hysteria2_host)
        if s.socks5_enabled:
            yield "socks5", "SOCKS5_HOST", s.socks5_host
        yield "awg", "AWG_ENDPOINT_HOST", s.awg_endpoint_host


def _key(name: str) -> str:
    return (name or "").strip().lower().rstrip(".")


_Item = TypeVar("_Item", Owner, Dependent)


def _add(index: dict[str, list[_Item]], name: str, item: _Item) -> None:
    key = _key(name)
    if not key:
        return
    items = index.setdefault(key, [])
    if item not in items:
        items.append(item)
