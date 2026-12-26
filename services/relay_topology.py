"""The scheme of docs/failover.md «Who forwards where», in one place: what a relay may
forward to, and which way its traffic goes now. Pure functions; no I/O.

* an external relay forwards straight to main, by the origin name — never to another relay,
  never to a name of the failover set (such a name may point at the relay itself: a loop);
* a relay in Russia forwards to main or to an external relay — never to another one in Russia;
* so there is at most one relay between a relay in Russia and main.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Protocol

from models.dto import Relay
from models.failover_settings import FailoverView
from services.relay import relay_ipv4


@dataclass(frozen=True, slots=True)
class Refusal:
    """Why a relay may not forward there: an i18n key and its params."""

    key: str
    params: dict[str, object] = field(default_factory=dict, hash=False, compare=False)


def addresses_of(relay: Relay) -> set[str]:
    """Every name and address this relay answers by."""
    found = {relay.host.lower(), relay_ipv4(relay) or ""}
    if relay.agent is not None:
        found.add(relay.agent.ssh_host.lower())
    return found - {""}


def refusal(relay: Relay, target: str, *, relays: Sequence[Relay], moved: Collection[str]) -> Refusal | None:
    """Why *relay* may not forward to *target* (a name or an address), or None.
    *moved*: the names of the failover set — the bot points them at a spare relay."""
    name = target.strip().lower().rstrip(".")
    if name in addresses_of(relay):
        return Refusal("topo_self", {"name": relay.name, "target": name})
    if relay.external and name in moved:
        return Refusal("topo_moved_name", {"name": relay.name, "target": name})
    other = next((r for r in relays if r.id != relay.id and name in addresses_of(r)), None)
    if other is None:
        return None
    if relay.external:
        return Refusal("topo_external_to_relay", {"name": relay.name, "target": name, "other": other.name})
    if not other.external:
        return Refusal("topo_not_external", {"name": relay.name, "target": name, "other": other.name})
    return None


@dataclass(frozen=True, slots=True)
class Path:
    """Where a relay's traffic goes NOW, by the address it forwards to and not by a name:
    ``via`` a relay, to main (``to_main``), or to an address the bot does not know."""

    address: str | None
    to_main: bool = False
    via: Relay | None = None

    @property
    def known(self) -> bool:
        return self.to_main or self.via is not None


def live_address(relay: Relay) -> str | None:
    """The address the relay said it forwards to, in its last status."""
    live = (relay.agent.last_status or {}).get("live_target") if relay.agent is not None else None
    return live[:45] if isinstance(live, str) and live else None


def path_of(relay: Relay, *, relays: Sequence[Relay], main_ipv4: str | None) -> Path:
    address = live_address(relay)
    if address is None:
        return Path(None)
    if address == main_ipv4:
        return Path(address, to_main=True)
    return Path(address, via=next((r for r in relays if r.id != relay.id and address in addresses_of(r)), None))


def carriers(relays: Sequence[Relay], view: FailoverView) -> set[int]:
    """The relays others' traffic goes through now: the spare the DNS names point at, and every
    one a relay in Russia said it forwards to."""
    found = {view.acting} if view.mode_on and view.acting is not None else set()
    for relay in relays:
        if relay.internal:
            via = path_of(relay, relays=relays, main_ipv4=None).via
            if via is not None:
                found.add(via.id)
    return found


class _Relays(Protocol):
    async def managed_relays(self) -> list[Relay]: ...

    async def carrying_relays(self) -> set[int]: ...


async def safest_first(relays: _Relays, relay_ids: Iterable[int]) -> list[int]:
    """The order of an operation that goes from relay to relay (packages, updates): whose mistake
    costs least goes first. A relay abroad nobody goes through, the others, and last the one that
    carries their traffic. The main server comes after them all."""
    busy = await relays.carrying_relays()
    abroad = {relay.id for relay in await relays.managed_relays() if relay.external}
    return sorted(relay_ids, key=lambda i: (i in busy, i not in abroad))
