"""Relay keys: which host a key's link points at, and when that is refused.

A relay key is an ordinary key — same inbound, same ``email_label`` prefix, same
uuid/secret mechanics — whose ``vpn_keys.relay`` column names the L4 relay its
link must point at. The relay forwards TCP+UDP/443 1:1, so the ONLY thing that
differs in the link is the host (plus the relay's marker in the display name);
the port stays the protocol's public port.

Relays live in the ``relays`` table and are managed from the admin panel
(:mod:`services.relays`). Everything that renders a link reads them
through a :class:`RelaySnapshot` — an immutable copy of that table:

* the bot keeps one in a :class:`RelayCatalog`, refreshed by every write the
  relay service makes (one process, one writer, so the cache cannot go stale);
* the subscription endpoint reads a fresh snapshot from the database on every
  request, so an admin's change is served without restarting anything.

:func:`relay_link_host` is the single place that maps a key's relay to a host,
for every link builder (VLESS and Hysteria2, bot and subscription). It never
falls back to the main host: a relay key whose relay is switched off, deleted or
unknown raises :class:`RelayUnavailable`, because a link that silently points at
the main server is a key that "works" while bypassing the relay the user chose —
the exact failure this feature exists to avoid.

Nothing here touches the database or imports a service, so the link builders and
the standalone subscription process can use it freely.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable
from dataclasses import dataclass, replace

from models.dto import SERVER_PROTOCOLS, SINGLES_ALL, SINGLES_NOBODY, Relay, ServerPolicy
from services.errors import InvalidOperation


class RelayUnavailable(InvalidOperation):
    """A key names a relay that cannot serve links right now.

    Raised when the relay is switched off, deleted or was never known. Keyed, so
    the bot shows a localized alert; the subscription renderer catches it and
    skips that one member.
    """

    def __init__(self, relay: str) -> None:
        super().__init__(
            f"Relay «{relay}» недоступен: он выключен или удалён в админке",
            key="err_relay_unavailable",
            params={"relay": relay},
        )
        self.relay = relay


def _networks_of(relays: Iterable[Relay]) -> tuple[ipaddress.IPv4Network, ...]:
    """The source IPs of *relays*, each once, in order."""
    return tuple(dict.fromkeys(network for relay in relays for network in relay.source_ips))


# A main server nobody restricted: everything is handed out, exactly as before the policies.
MAIN_POLICY = ServerPolicy()
MAIN_TITLE = "main"


@dataclass(frozen=True, slots=True)
class RelaySnapshot:
    """An immutable copy of the ``relays`` table, ordered by ``id``.

    ``id`` order is THE relay order: subscriptions list the members of relay #1
    before those of relay #2, and the create wizard offers them in that order.
    """

    relays: tuple[Relay, ...] = ()
    # The DNS name direct links point at instead of XRAY_PUBLIC_HOST /
    # HYSTERIA2_HOST (the fallback mode's «host прямых ссылок», schema_meta);
    # None — the .env value, exactly as before. Read with the table, so the bot and
    # the subscription endpoint render direct links from the same value.
    direct_host: str | None = None
    # What is handed out through the main server (a relay's is Relay.policy).
    main: ServerPolicy = MAIN_POLICY

    @classmethod
    def of(
        cls, relays: Iterable[Relay], *, direct_host: str | None = None, main: ServerPolicy = MAIN_POLICY
    ) -> RelaySnapshot:
        return cls(tuple(sorted(relays, key=lambda relay: relay.id)), direct_host=direct_host or None, main=main)

    def policy(self, server: str | None) -> ServerPolicy:
        """What is handed out through *server*: a relay's name, None — the main server. An
        unknown relay forbids nothing: its keys are not rendered anyway."""
        if server is None:
            return self.main
        relay = self.get(server)
        return relay.policy if relay is not None else MAIN_POLICY

    def with_policy(self, server: str | None, policy: ServerPolicy) -> RelaySnapshot:
        """This snapshot as it would be under *policy* of *server* — what a plan and the
        checks before a change are counted on."""
        if server is None:
            return replace(self, main=policy)
        return replace(self, relays=tuple(
            replace(relay, policy=policy) if relay.name == server else relay for relay in self.relays))

    @property
    def hubs(self) -> tuple[Relay, ...]:
        """Relays with the role 'hub' (enabled or not), in ``id`` order."""
        return tuple(relay for relay in self.relays if relay.is_hub)

    @property
    def hub_networks(self) -> tuple[ipaddress.IPv4Network, ...]:
        """The source IPs of every hub: in the fallback mode the main server sees
        EVERY relayed client — and every RU relay — come from these."""
        return _networks_of(self.hubs)

    @property
    def shared_networks(self) -> tuple[ipaddress.IPv4Network, ...]:
        """The source IPs behind which many subscribers stand: every hub, every internal
        relay (docs/relay-roles.md: the subscription's second URL goes through it) and every
        external one (an internal relay's upstream). A limit per address would be one limit
        for all of them."""
        return _networks_of(relay for relay in self.relays if relay.is_hub or relay.location is not None)

    def get(self, name: str) -> Relay | None:
        """The relay named *name*, enabled or not; None when there is none."""
        for relay in self.relays:
            if relay.name == name:
                return relay
        return None

    def by_id(self, relay_id: int) -> Relay | None:
        for relay in self.relays:
            if relay.id == relay_id:
                return relay
        return None

    @property
    def enabled(self) -> tuple[Relay, ...]:
        """Relays a key can be issued through (and rendered for) right now."""
        return tuple(relay for relay in self.relays if relay.enabled)

    @property
    def for_subscriptions(self) -> tuple[Relay, ...]:
        """Relays new all-in-one bundles get members through: enabled AND in subscriptions."""
        return tuple(relay for relay in self.relays if relay.enabled and relay.in_subscriptions)

    @property
    def subscription_servers(self) -> tuple[str | None, ...]:
        """Every server subscriptions get keys through now: the main one (None), the relays."""
        main: tuple[str | None, ...] = (None,) if self.main.in_subscriptions else ()
        return (*main, *(relay.name for relay in self.for_subscriptions))

    @property
    def locations(self) -> dict[str, str | None]:
        """{relay: 'internal' / 'external' / None} — for the routes of a template."""
        return {relay.name: relay.location for relay in self.relays}

    def group_of(self, relay: str | None) -> int:
        """Where a key's relay sorts among the subscription's groups.

        0 for a direct key; 1, 2, … for the relays in ``id`` order (switched-off
        ones keep their slot — their members are skipped when rendering, not
        reordered); after all of them for a relay this snapshot does not know.
        """
        if relay is None:
            return 0
        for index, known in enumerate(self.relays, start=1):
            if known.name == relay:
                return index
        return len(self.relays) + 1

    @property
    def source_networks(self) -> tuple[ipaddress.IPv4Network, ...]:
        """The egress networks of EVERY relay, switched-off ones included.

        A relay that was just switched off can still carry traffic from clients
        that have not reconnected yet, so its addresses stay excluded from
        anomaly detection until the relay is deleted.
        """
        return _networks_of(self.relays)


EMPTY_RELAYS = RelaySnapshot()


class RelayCatalog:
    """The bot process's current :class:`RelaySnapshot`.

    A plain holder: :class:`services.relays.RelayService` replaces the
    snapshot after every write it makes (it is the only writer of the table), and
    the link builders read :attr:`snapshot` synchronously. Starts empty, which is
    exactly "no relays": every relay key is refused until the snapshot is loaded.
    """

    def __init__(self, snapshot: RelaySnapshot = EMPTY_RELAYS) -> None:
        self._snapshot = snapshot

    @property
    def snapshot(self) -> RelaySnapshot:
        return self._snapshot

    def replace(self, snapshot: RelaySnapshot) -> None:
        self._snapshot = snapshot


def select_hub(hubs: Iterable[Relay]) -> Relay | None:
    """The hub the fallback mode uses — THE seam of a future balancer.

    The model allows several relays with the role 'hub'; today the mode works with
    exactly one ENABLED hub and this returns it (None for none or several, which
    the fallback service reports). A balancer would pick here, and the failover
    names would then carry several addresses.
    """
    enabled = [relay for relay in hubs if relay.is_hub and relay.enabled]
    return enabled[0] if len(enabled) == 1 else None


def relay_available(relays: RelaySnapshot, relay: str) -> bool:
    """Whether links for keys of *relay* can be rendered right now."""
    known = relays.get(relay)
    return bool(known is not None and known.enabled and known.host)


def relay_link_host(relays: RelaySnapshot, relay: str | None, *, direct_host: str) -> str:
    """The host a key's link points at.

    ``relay is None`` → the snapshot's :attr:`RelaySnapshot.direct_host` when the
    admin set one (a DNS name: in the fallback mode it can move with the failover
    set), else *direct_host* — exactly as before relays existed. An enabled relay →
    its ``host``. Anything else (switched off, deleted, unknown) →
    :class:`RelayUnavailable`, never a fallback.
    """
    if relay is None:
        return relays.direct_host or direct_host
    known = relays.get(relay)
    if known is not None and known.enabled and known.host:
        return known.host
    raise RelayUnavailable(relay)


def relay_marker(relays: RelaySnapshot, relay: str) -> str:
    """The relay's marker in a key's display name — its ``label``.

    A relay that is switched off still has a label (its keys merely cannot be
    rendered, which :func:`relay_link_host` reports); a deleted or unknown one
    has none, and that key cannot be rendered either, so it is refused here too.
    """
    known = relays.get(relay)
    if known is None:
        raise RelayUnavailable(relay)
    return known.label


def require_relay_for_issue(relays: RelaySnapshot, relay: str | None) -> str | None:
    """Check the relay a NEW key is about to be issued through.

    Called before anything is written, so a stale wizard (relay switched off or
    deleted while the user was on the confirm screen) fails cleanly instead of
    leaving a key whose link can never be rendered. ``None``/``""`` means a
    direct key.
    """
    if not relay:
        return None
    if not relay_available(relays, relay):
        raise RelayUnavailable(relay)
    return relay


# ── what a server's policy allows (docs/servers.md) ───────────────────────────


class ServerRefuses(InvalidOperation):
    """The policy of a server («🖥 Серверы») does not let this key be issued through it."""


def server_protocol(member: str) -> str:
    """The protocol of a server's policy (models.dto.SERVER_PROTOCOLS) a member name is of;
    any other key type (AmneziaWG) is its own, which no policy switches off."""
    if member.startswith("xray_http"):
        return "xhttp"
    return "vless" if member == "xray_tcp" else member


def server_title(relays: RelaySnapshot, server: str | None) -> str:
    """How a server is named to people: the relay's label, the main one's ``main``."""
    relay = relays.get(server) if server is not None else None
    return relay.label if relay is not None else server or MAIN_TITLE


def single_routes(relays: RelaySnapshot, member: str, *, admin: bool) -> tuple[str | None, ...]:
    """The servers this user may issue a single key of *member* through now, the direct way
    (None) first. A member no relay carries (AmneziaWG) has the direct way only."""
    servers: list[str | None] = [None]
    if server_protocol(member) in SERVER_PROTOCOLS:
        servers += [relay.name for relay in relays.enabled if relay.host]
    return tuple(server for server in servers if _single_allowed(relays.policy(server), member, admin=admin))


def _single_allowed(policy: ServerPolicy, member: str, *, admin: bool) -> bool:
    who = policy.singles_for
    return policy.issues(server_protocol(member)) and who != SINGLES_NOBODY and (admin or who == SINGLES_ALL)


def require_server_for_issue(
    relays: RelaySnapshot, relay: str | None, member: str, *, admin: bool, in_bundle: bool = False
) -> str | None:
    """:func:`require_relay_for_issue`, and the policy of the server: *in_bundle* — a
    subscription's key, else a single one, issued by an *admin* or not. Asked by the services
    under the lock the key is written under, so a server closed in the meantime issues nothing."""
    relay = require_relay_for_issue(relays, relay)
    policy = relays.policy(relay)
    allowed = (
        policy.in_subscriptions and policy.issues(server_protocol(member)) if in_bundle
        else _single_allowed(policy, member, admin=admin)
    )
    if not allowed:
        raise ServerRefuses(
            f"server {relay or MAIN_TITLE!r} does not issue {member}", key="err_srv_refuses",
            params={"server": server_title(relays, relay)},
        )
    return relay
