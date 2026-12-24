"""«🛡 Отказоустойчивость»: which way everything goes now, and what happens when a server is
gone — worked out from the configuration as it is, never promised (docs/failover.md).

Pure functions over what the services know; no I/O. A line is an i18n key with its params; a
line with ``warn`` is a hole: there is no other way, or nobody would take it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from models.dto import Relay
from models.failover_settings import FailoverView
from services.fallback_auto import MIN_SECONDS as DNS_SECONDS
from services.relay import spare_order
from services.relay_failover import MAIN, failover_report, failover_state, upstream_id
from services.relay_pairing import valid_dns_name
from services.relay_topology import Path, path_of
from services.relays import AGENT_FAILOVER, agent_older_than, agent_uninstalled

# The relay probes every 30 s (deploy/relay/vpn-relay-failover.timer).
RELAY_PASS_SECONDS = 30


@dataclass(frozen=True, slots=True)
class Line:
    key: str
    params: dict[str, object] = field(default_factory=dict, hash=False, compare=False)
    warn: bool = False


@dataclass(frozen=True, slots=True)
class Outlook:
    """«Если упадёт …»: one server (None: main) and what follows."""

    relay: Relay | None
    lines: tuple[Line, ...]

    @property
    def warn(self) -> bool:
        return any(line.warn for line in self.lines)


@dataclass(frozen=True, slots=True)
class Facts:
    # The relays that are on.
    relays: tuple[Relay, ...]
    view: FailoverView
    main_ipv4: str | None
    # The DNS names the bot can move: how many, and whether it can (the token, the origin).
    names: int
    dns_ready: bool
    # relay id → can it be the spare server now (services/fallback_auto.relay_serves).
    alive: Mapping[int, bool | None]
    # Single keys with main's IPv4, and the people who hold them.
    direct_keys: int = 0
    direct_people: int = 0
    # Handed out through the relays in Russia: the SOCKS5 proxies, the subscription's address.
    proxy: bool = False
    backup: bool = False

    @property
    def internal(self) -> list[Relay]:
        return [r for r in self.relays if r.internal]

    @property
    def external(self) -> list[Relay]:
        return self.view.settings.ranked(r for r in self.relays if r.external)

    def spares(self, without: Relay | None = None) -> list[Relay]:
        """Those that can take over now, the first one first."""
        return [r for r in spare_order(self.relays, self.view)
                if self.alive.get(r.id) is not False and (without is None or r.id != without.id)]

    def chooses(self, relay: Relay) -> bool:
        """This relay in Russia moves to a spare by itself: it was told to, and it said it does."""
        return self.view.settings.enabled and failover_state(failover_report(relay)) is not None

    def path(self, relay: Relay) -> Path:
        return path_of(relay, relays=self.relays, main_ipv4=self.main_ipv4)

    def next_for(self, relay: Relay, without: Relay | None = None) -> Relay | None:
        """Where a relay in Russia goes from a dead upstream: the first of its list that works."""
        state = failover_state(failover_report(relay))
        for spare in self.spares(without):
            if state is None or state.alive(upstream_id(spare, self.relays)) is not False:
                return spare
        return None

    @property
    def watched(self) -> bool:
        """Somebody in Russia can tell that main is cut off."""
        return any(not r.external and r.agent is not None and not agent_uninstalled(r.agent) for r in self.relays)


def outlooks(facts: Facts) -> list[Outlook]:
    """Main, then the relays abroad by priority, then those in Russia."""
    return [
        Outlook(None, tuple(_main(facts))),
        *(Outlook(relay, tuple(_external(facts, relay))) for relay in facts.external),
        *(Outlook(relay, tuple(_internal(facts, relay))) for relay in facts.internal),
    ]


def _main(facts: Facts) -> list[Line]:
    view, spares = facts.view, facts.spares()
    found: list[Line] = []
    if not facts.names:
        found.append(Line("ft_if_main_no_names", warn=True))
    elif view.mode_on:
        found.append(Line("ft_if_main_names_there", {"spare": spares[0].name if spares else "?"}, warn=not spares))
    elif not spares:
        found.append(Line("ft_if_main_no_spare", warn=True))
    elif not view.settings.dns or not facts.dns_ready:
        found.append(Line("ft_if_main_names_by_hand", {"spare": spares[0].name}, warn=True))
    elif not facts.watched:
        found.append(Line("ft_if_main_unwatched", warn=True))
    else:
        found.append(Line("ft_if_main_names_move", {"spare": spares[0].name, "minutes": int(DNS_SECONDS // 60)}))
    for relay in facts.internal:
        target = facts.next_for(relay) if facts.chooses(relay) else None
        if target is None:
            found.append(Line("ft_if_main_relay_stays", {"name": relay.name}, warn=True))
        elif facts.path(relay).via is not None:
            found.append(Line("ft_if_main_relay_there", {"name": relay.name}))
        else:
            seconds = view.settings.fails * RELAY_PASS_SECONDS
            found.append(Line("ft_if_main_relay_moves", {"name": relay.name, "spare": target.name,
                                                         "minutes": max(1, round(seconds / 60))}))
    if facts.direct_keys:
        found.append(Line("ft_if_main_direct", {"keys": facts.direct_keys, "people": facts.direct_people}, warn=True))
    # Not a hole in the setup: no relay can help, whatever is switched on.
    found.append(Line("ft_if_main_off", warn=True))
    return found


def _external(facts: Facts, relay: Relay) -> list[Line]:
    view, rest = facts.view, facts.spares(relay)
    found = [Line("ft_if_keys", {"name": relay.name})]
    if view.mode_on and view.acting == relay.id:
        if not rest:
            found.append(Line("ft_if_acting_alone", warn=True))
        elif view.settings.dns:
            found.append(Line("ft_if_acting_next", {"spare": rest[0].name}))
        else:
            found.append(Line("ft_if_acting_by_hand", {"spare": rest[0].name}, warn=True))
    for user in facts.internal:
        via = facts.path(user).via
        if via is None or via.id != relay.id:
            continue
        # On the spare now: main first, when the relay finds it alive.
        state = failover_state(failover_report(user))
        back = state is not None and state.alive(MAIN) is True
        target = facts.next_for(user, relay)
        if facts.chooses(user) and (back or target is not None):
            found.append(Line("ft_if_user_main" if back or target is None else "ft_if_user_next",
                              {"name": user.name, "spare": target.name if target is not None else ""}))
        else:
            found.append(Line("ft_if_user_stays", {"name": user.name}, warn=True))
    if not (view.mode_on and view.acting == relay.id):
        found.append(Line("ft_if_spare_left", {"spare": rest[0].name}) if rest else Line("ft_if_no_spare_left", warn=True))
    return found


def _internal(facts: Facts, relay: Relay) -> list[Line]:
    """The bot moves a dead relay's names to another one in Russia (services/relay_failover_monitor.py)."""
    others = [r for r in facts.internal if r.id != relay.id and r.agent is not None and not agent_older_than(r.agent, AGENT_FAILOVER)]
    if others and valid_dns_name(relay.host.lower()) and facts.view.settings.any_on and facts.dns_ready:
        return [Line("ft_if_ru_next", {"name": relay.name, "other": others[0].name})]
    if others:
        found = [Line("ft_if_ru_stuck", {"name": relay.name}, warn=True)]
    else:
        found = [Line("ft_if_ru_alone", {"name": relay.name}, warn=True)]
    if facts.proxy:
        found.append(Line("ft_if_ru_proxy", warn=True))
    if facts.backup:
        found.append(Line("ft_if_ru_backup", warn=True))
    return found
