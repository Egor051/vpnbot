"""The DNS half of the failover (docs/failover.md): the names of the failover set point at
main, or at a spare relay abroad when main is cut off from Russia.

WHY. The TSPU drops the main server's address at the Russian border in both directions:
clients in Russia, the relays in Russia and main cannot reach each other, and main's address
cannot change. A relay outside Russia still reaches main. So every name of the set is pointed
at such a relay — the **spare server** — and it forwards to main:

    client with a key for the name ──► main                    (main reachable)
    client with a key for the name ──► spare relay ──► main    (main cut off)

The relays in Russia do not depend on this: they forward to main by its origin name and
choose a spare themselves (services/relay_failover.py, scripts/vpn-relay-failover).

THE SPARE is no role. It is the first external relay by the admin's order that is alive and
passes the preflight (:func:`services.relay.spare_order`); the one in use stays while it can
serve. When it dies the names go to the next one. Every external relay is kept ready for it
(services/relay_failover.py: it forwards the VPN ports to the origin).

THE ORIGIN. A name that ALWAYS points at main and is NEVER in the set (schema_meta
``failover_origin``). Every relay forwards to it. With a name of the set instead, a spare
would forward to a name that points at itself: a loop, and every client loses everything. The
loop is checked before every switch.

THE SWITCH (:meth:`FallbackService._switch`): preflight (the token, every name has exactly one
A record that is not proxied and points at main, a relay of ours or what the bot wrote last;
the spare's agent answers, its own check reaches main on every VPN port, no loop) → where the
names go is written down → every A record (``proxied=false``, TTL 60) → what public resolvers
answer, over DoH → the report. What each write did is kept per name: a partial switch is
visible name by name, «Повторить» finishes it, and so does the bot after a restart
(:meth:`FallbackService.resume`). Everything is audited; the DNS API token is never in a log,
the audit or the chat (adapters.cloudflare_dns).

WHO SWITCHES: an admin, or the bot itself (services/fallback_auto.py, ``actor_user_id=None``).
The bot says what it saw when it decided (*expect*): if somebody switched meanwhile, its
decision is void.

MANAGING the relays in Russia meanwhile: main may not reach them over SSH either, so the relay
service goes through an external relay (services/relays.py); the switch rewrites the jump lines.

THE PROXIES (docs/proxy.md). SOCKS5 (and MTProto, when on) are handed out as
SOCKS5_HOST:SOCKS5_PORT — main's address, dead for users in Russia while main is cut off. The
spare forwards their ports too, as OPTIONAL ones (a stopped danted fails nothing), and while
the names point at it the «Прокси» section shows its IPv4 with the same port
(services/proxy_endpoint.py, ONE source). Logins and passwords do not change; only TCP CONNECT
works through a relay (danted answers UDP ASSOCIATE with its own address). Links users already
saved still carry main's address: after a switch that moved a proxy the screen offers «📣
Разослать новую ссылку» — never sent by itself.

SETTING IT UP (bot/handlers/admin_fallback.py): the token (checked against the zone right
away), the origin (``origin.<zone>`` suggested, :meth:`FallbackService.prepare_origin`), the
set from :meth:`FallbackService.explained_candidates` — every name with WHY it belongs there —
and the preflight.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import time
from collections.abc import Awaitable, Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from adapters.clock import ClockProvider
from adapters.cloudflare_dns import (
    CloudflareTokenFile,
    DnsTokenMissing,
    DnsZone,
    DohAnswer,
    fingerprint,
)
from config import validators
from config.settings import Settings
from models.dto import FailoverName, Relay
from models.enums import AuditEntityType
from models.failover_settings import FailoverView
from repositories.failover import (
    META_DIRECT_HOST,
    META_DIRECT_HOST_AT,
    META_MAIN_IPV4,
    META_ORIGIN,
    META_SPARE_IPV4,
    META_SUB_FALLBACK_URL,
    FailoverRepository,
)
from repositories.relays import RelayRepository
from services.audit import AuditService
from services.dns import DnsService
from services.errors import InvalidOperation, NotFound, ServiceError
from services.proxy_endpoint import MTPROTO, PROXY_KINDS, SOCKS5, ProxyEndpoint, ProxyEndpoints
from services.relay import relay_ipv4, spare_order
from services.relay_pairing import format_ports, valid_dns_name
from services.relays import CHECK_OK_CODES, RelayService, only_input_filter_failures
from services.users import UserService
from utils.dns_names import covers
from utils.stages import OnStage, nobody

logger = logging.getLogger(__name__)

NORMAL = "normal"
FAILOVER = "failover"
# `vpn-relay-apply check` exit codes a spare may report and still be fit: 0, or only
# the input filter's own complaints (16-18) — not the forward, not the upstream.
_CHECK_OK = CHECK_OK_CODES
# `vpn-relay-apply check`: TCP connect to the upstream failed (on a forwarded TCP port).
_E_TCP = 13
# How long the switch waits for public resolvers to agree, and how often it asks.
VERIFY_TIMEOUT_SECONDS = 30.0
VERIFY_INTERVAL_SECONDS = 5.0
# The switch's steps, for the progress message (bot/progress.py): on_progress(step,
# state, done, total).
SWITCH_STEPS = ("preflight", "jump", "dns", "verify")
# Spares one switch tries, and overrides of their addresses that are kept.
MAX_SPARES_TRIED = 4
MAX_OVERRIDES = 64
# schema_meta: the proxies a switch moved, whose users may want the new address
# («📣 Разослать новую ссылку»): the kinds, comma-separated; "" when none.
META_PROXY_NOTICE = "fallback_proxy_notice"

# services/dns.py's refusals, as this screen names them (bot/keyboards/admin_fallback.py
# offers the fix for each).
_DNS_KEYS = {
    "dns_err_record_count": "fb_err_record_count",
    "dns_err_record_foreign": "fb_err_record_foreign",
    "dns_err_no_token": "fb_err_no_token",
}

Doh = Callable[[str], Awaitable[list[DohAnswer]]]
Progress = Callable[[str, str, int | None, int | None], Awaitable[None]]


async def _noop_progress(step: str, state: str, done: int | None, total: int | None) -> None:
    return None


@dataclass(frozen=True, slots=True)
class Candidate:
    """A name the failover set likely wants, and why: i18n keys (``fb_cand_why_*``)
    and, for a relay's upstream, the relays that forward to it."""

    name: str
    reasons: tuple[str, ...]
    relays: tuple[str, ...] = ()


# ── results ───────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class PreflightItem:
    """One line of the preflight: an i18n key with its params, and the verdict."""

    key: str
    ok: bool
    params: dict[str, object] = field(default_factory=dict, hash=False, compare=False)
    # True: shown, but does not block the switch.
    warning: bool = False
    # True: neither good nor bad — what will happen (an info icon); never blocks.
    info: bool = False


@dataclass(frozen=True, slots=True)
class Preflight:
    items: tuple[PreflightItem, ...]

    @property
    def passed(self) -> bool:
        return all(item.ok or item.warning for item in self.items)

    @property
    def failures(self) -> tuple[PreflightItem, ...]:
        return tuple(item for item in self.items if not item.ok and not item.warning)


@dataclass(frozen=True, slots=True)
class NameResult:
    """What a switch did to one name."""

    name: str
    # The A record now holds the wanted address (written now or already there).
    ok: bool
    ipv4: str
    error: str | None = None
    # What public resolvers answered after the write (empty: not asked).
    doh: tuple[DohAnswer, ...] = ()

    @property
    def propagated(self) -> bool:
        answered = [a for a in self.doh if a.error is None]
        return bool(answered) and all(a.addresses == (self.ipv4,) for a in answered)


@dataclass(frozen=True, slots=True)
class ProxyRoute:
    """Where a switch left one proxying module's links."""

    kind: str
    port: int
    # Its address is the one the switch wanted: the spare's (or the proxies' own name), main's.
    ok: bool


@dataclass(frozen=True, slots=True)
class SwitchReport:
    target: str
    preflight: Preflight | None
    results: tuple[NameResult, ...] = ()
    proxies: tuple[ProxyRoute, ...] = ()
    # The relay the names were sent to; None: to main.
    spare: Relay | None = None

    @property
    def started(self) -> bool:
        """The DNS was touched (the preflight passed, or there was none)."""
        return self.preflight is None or self.preflight.passed

    @property
    def complete(self) -> bool:
        return self.started and all(result.ok for result in self.results)

    @property
    def failed_names(self) -> tuple[str, ...]:
        return tuple(result.name for result in self.results if not result.ok)


@dataclass(frozen=True, slots=True)
class Origin:
    name: str
    main_ipv4: str
    created_record: bool


@dataclass(frozen=True, slots=True)
class FallbackOverview:
    """Everything the screens and the relay list show."""

    mode_on: bool
    mode_at: str | None
    # The external relays that can be the spare, the one to use first; the one in use, or the
    # one that would be used now (None: there is none).
    spares: tuple[Relay, ...]
    spare: Relay | None
    main_ipv4: str | None
    spare_ipv4: str | None
    origin: str | None
    names: tuple[FailoverName, ...]
    token_set: bool
    token_fingerprint: str | None
    sub_fallback_url: bool
    direct_host: str | None
    # Single keys whose link carries main's IPv4: a switch of the names does not move them.
    # The keys, and the people who hold them.
    direct_keys: int
    direct_people: int
    # Where each proxying module that is on is reached now (services/proxy_endpoint.py).
    proxies: tuple[tuple[str, ProxyEndpoint], ...] = ()
    # The proxies a switch moved whose users have not been told yet.
    proxy_notice: tuple[str, ...] = ()
    # The subscription's certificate does not cover the spare's name: no `fallback-url` is sent.
    sub_header_uncovered: bool = False
    # A switch has begun and not every name is where it was sent.
    switching: bool = False

    @property
    def target(self) -> str:
        return FAILOVER if self.mode_on else NORMAL

    @property
    def pending(self) -> tuple[FailoverName, ...]:
        """Names not where they were sent (a partial switch)."""
        return tuple(name for name in self.names if not name_settled(name, self.mode_on, self.spare_ipv4))

    @property
    def state(self) -> str:
        """'off' | 'on' | 'partial' (a switch did not reach every name)."""
        if self.pending:
            return "partial"
        return "on" if self.mode_on else "off"


def name_settled(name: FailoverName, mode_on: bool, address: str | None = None) -> bool:
    """The name is where it was sent: on — the bot wrote the spare there (at *address*, when
    known); off — the bot wrote main back, or never touched it."""
    if name.last_error:
        return False
    if mode_on:
        return name.applied == FAILOVER and (address is None or name.applied_ipv4 == address)
    return name.applied in (None, NORMAL)


def _ipv4(value: str | None) -> str | None:
    address = validators.ipv4_address((value or "").strip())
    return None if address is None else str(address)


PROXY_TITLES = {SOCKS5: "SOCKS5", MTPROTO: "MTProto"}


def port_reached(status: Mapping[str, Any], address: str, port: int) -> bool:
    """The agent's own check connected to *address*:*port* (and did not fail on it)."""
    check = status.get("check")
    lines = check.get("lines") if isinstance(check, dict) else None
    text = [str(line) for line in lines] if isinstance(lines, list) else []
    return (any(f"ok: TCP connect {address}:{port}" in line for line in text)
            and not any(f"FAIL: TCP connect {address}:{port}" in line for line in text))


def check_reaches(
    status: Mapping[str, Any], address: str, ports: Iterable[int], *, tolerated: Iterable[int] = (),
) -> tuple[bool, list[int]]:
    """Whether the agent's own ``vpn-relay-apply check`` connected to *address* on
    every port of *ports* — and failed on nothing but the input filter, or a TCP connect
    on a *tolerated* port (a proxy's: a danted outage on main is not a VPN that cannot
    switch). Returns (passed, the ports that did not connect)."""
    check = status.get("check")
    lines = check.get("lines") if isinstance(check, dict) else None
    rc = check.get("rc") if isinstance(check, dict) else None
    text = [str(line) for line in lines] if isinstance(lines, list) else []
    missing = [
        port for port in ports
        if not any(f"ok: TCP connect {address}:{port}" in line for line in text)
        or any(f"FAIL: TCP connect {address}:{port}" in line for line in text)
    ]
    skip = tuple(f"TCP connect {address}:{port} " for port in tolerated)
    judged = [line for line in text if not (skip and any(mark in line for mark in skip))]
    # The exit code is the FIRST failure's: a tolerated port's TCP failure (13) may be
    # it — the FAIL lines that are left decide.
    rest_ok = only_input_filter_failures(judged)
    healthy = isinstance(rc, int) and (
        rc == 0 or (rc in _CHECK_OK and rest_ok) or (bool(skip) and rc == _E_TCP and rest_ok)
    )
    return (healthy and not missing), missing


# ── the service ───────────────────────────────────────────────────────────────


class FallbackService:
    """The origin, the failover set, the DNS API token, the switch. SUPERADMIN only."""

    def __init__(
        self,
        *,
        repo: FailoverRepository,
        relays_repo: RelayRepository,
        relays: RelayService,
        users: UserService,
        audit: AuditService,
        clock: ClockProvider,
        settings: Settings,
        token_file: CloudflareTokenFile,
        dns_service: DnsService,
        doh: Doh,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        verify_timeout: float = VERIFY_TIMEOUT_SECONDS,
        verify_interval: float = VERIFY_INTERVAL_SECONDS,
        endpoints: ProxyEndpoints | None = None,
        modules: Any | None = None,
    ) -> None:
        self.repo = repo
        self.relays_repo = relays_repo
        self.relays = relays
        self.users = users
        self.audit = audit
        self.clock = clock
        self.settings = settings
        self.token_file = token_file
        # The bot's DNS (services/dns.py) — THE way to Cloudflare: the ONE token check
        # (verify, zone, read, a TXT probe written and deleted), the ONE write path of an
        # A record (proxied=false, TTL 60) and the ONE list of the records the bot owns —
        # the origin is one of them.
        self.dns_service = dns_service
        self._doh = doh
        self._sleep = sleep
        self._monotonic = monotonic
        self._verify_timeout = verify_timeout
        self._verify_interval = verify_interval
        # The switch's lock IS the DNS service's lock: the token (one file for the
        # fallback, the certificate and the bot's records) is never replaced or deleted
        # while a switch writes names with it.
        self._lock = dns_service.lock
        # Shared with the DNS service (its zone_cache): a token changed from the
        # certificate screen clears the fallback's zones too.
        self._zones: dict[str, DnsZone] = dns_service.zone_cache
        # What the health loop asks synchronously (refresh_state keeps it current).
        self._mode_on = False
        self._names: frozenset[str] = frozenset()
        # THE public address of each proxy (services/proxy_endpoint.py): refresh_state
        # routes a module through the spare while the names point there and it forwards it.
        self.endpoints = endpoints or ProxyEndpoints(settings)
        # services.protocol_modules (is_enabled): a proxying module switched off is not
        # forwarded. None: .env alone decides (tests).
        self.modules = modules
        # Brings an external relay to where a spare has to be — the origin, the ports — when it
        # is not there yet (services/relay_failover.py sets it); raises when it cannot.
        self.prepare: Callable[[int | None, Relay], Awaitable[None]] | None = None
        # Told that the origin, the names or an address changed (services/failover_start.py).
        # Never blocks, never raises.
        self.listeners: list[Callable[[], None]] = []

    def _changed(self) -> None:
        for listener in self.listeners:
            listener()

    # ── state for the health loop ─────────────────────────────────────────────

    async def refresh_state(self) -> None:
        """Re-read the mode and the names (after every write, and at startup) — and where
        each proxy is reached: through the spare while the names point at it and it forwards
        the port (its stored forward, written by the agent's apply)."""
        self._mode_on = await self.repo.mode_on()
        self._names = frozenset(name.name for name in await self.repo.list_names())
        via: dict[str, str] = {}
        spare = await self.acting() if self._mode_on else None
        address = await self.spare_ipv4(spare) if spare is not None else None
        if spare is not None and spare.agent is not None and address:
            via = {kind: address for kind, port in (await self.proxy_ports()).items() if port in spare.agent.tcp_ports}
        self.endpoints.set_via_spare(via)

    # ── the proxies (module docstring, «THE PROXIES») ─────────────────────────

    async def proxy_ports(self) -> dict[str, int]:
        """{kind: port} of the proxying modules that are on (.env and the module switch),
        without a port the relays forward for the VPN anyway."""
        vpn_tcp, _ = self.vpn_ports()
        found: dict[str, int] = {}
        for kind in PROXY_KINDS:
            enabled = self.settings.socks5_enabled if kind == SOCKS5 else self.settings.mtproto_enabled
            port = self.endpoints.configured(kind).port
            if not enabled or port is None or not 0 < port < 65536 or port in vpn_tcp:
                continue
            if self.modules is not None and not await self.modules.is_enabled(kind):
                continue
            found[kind] = port
        return found

    def proxy_universe(self) -> set[int]:
        """The configured port of every proxying module, on or off, minus the VPN ports."""
        vpn_tcp, _ = self.vpn_ports()
        ports = (self.endpoints.configured(kind).port for kind in PROXY_KINDS)
        return {port for port in ports if port is not None and 0 < port < 65536 and port not in vpn_tcp}

    def proxy_snapshot(self) -> dict[str, str]:
        """{kind: the address its links carry now} — before a change that may move it."""
        return self._proxy_snapshot()

    async def note_proxy_change(self, before: Mapping[str, str]) -> None:
        """The addresses that moved since *before*: «📣 Разослать новую ссылку» is offered."""
        await self._note_proxy_change(before)

    async def resolves_to(self, name: str, address: str) -> bool:
        """The public resolvers answer *address* for *name* (asked until the verify timeout)."""
        return NameResult(name=name, ok=True, ipv4=address, doh=tuple(await self._wait_resolves(name, address))).propagated

    async def public_addresses(self, name: str) -> set[str]:
        """What the public resolvers answer for *name* now; empty when none of them does."""
        return {address for answer in await self._doh(name) if answer.error is None for address in answer.addresses}

    def _proxy_snapshot(self) -> dict[str, str]:
        return {kind: self.endpoints.endpoint(kind).address for kind in PROXY_KINDS}

    async def _note_proxy_change(self, before: Mapping[str, str]) -> None:
        """Remember the proxies whose address moved (their users may want the new one)."""
        moved = [kind for kind, address in self._proxy_snapshot().items() if before.get(kind) != address]
        if moved:
            pending = set(await self.proxy_notice())
            await self.repo.set_setting(META_PROXY_NOTICE, ",".join(sorted(pending | set(moved))))

    async def proxy_notice(self) -> tuple[str, ...]:
        """The proxies a switch moved whose users have not been told («📣 Разослать») —
        only those still on: nothing about a proxy that is off (MTPROTO_ENABLED=false)
        is ever offered or sent."""
        raw = await self.repo.get_setting(META_PROXY_NOTICE) or ""
        on = await self.proxy_ports()
        return tuple(kind for kind in raw.split(",") if kind in PROXY_KINDS and kind in on)

    async def clear_proxy_notice(self, actor_user_id: int) -> None:
        await self.users.require_superadmin(actor_user_id)
        await self.repo.set_setting(META_PROXY_NOTICE, "")

    @property
    def mode_on(self) -> bool:
        return self._mode_on

    @property
    def busy(self) -> bool:
        """A switch, or a change of the token, is running."""
        return self._lock.locked()

    def behind_hub(self, relay: Relay) -> bool:
        """While the names point at a spare, a relay main cannot be expected to reach directly:
        one in Russia, one whose place is not known that forwards to a name of the set (or was
        set up by hand — then unknown, so assumed). The health loop says so instead of alerting."""
        if not self._mode_on or relay.external:
            return False
        return relay.internal or relay.agent is None or relay.agent.target_host in self._names

    # ── the spare server ──────────────────────────────────────────────────────

    async def view(self) -> FailoverView:
        return await self.relays_repo.failover()

    async def spares(self) -> tuple[Relay, ...]:
        """The external relays that can be the spare, the one to use first."""
        return spare_order(await self.relays_repo.list_all(), await self.view())

    async def acting(self) -> Relay | None:
        """The relay the names were sent to; None while they are at main."""
        view = await self.view()
        return await self.relays_repo.get_by_id(view.acting) if view.mode_on and view.acting is not None else None

    async def spare(self) -> Relay | None:
        """The spare in use, or the one that would be used now."""
        return await self.acting() or next(iter(await self.spares()), None)

    async def origin(self) -> str | None:
        return await self.repo.get_setting(META_ORIGIN) or None

    # ── reads ─────────────────────────────────────────────────────────────────

    async def overview(self, actor_user_id: int) -> FallbackOverview:
        await self.users.require_superadmin(actor_user_id)
        return await self._overview()

    async def _overview(self) -> FallbackOverview:
        spares = await self.spares()
        spare = await self.acting() or next(iter(spares), None)
        token_fp: str | None = None
        token_set = self.token_file.exists()
        if token_set:
            try:
                token_fp = fingerprint(self.token_file.load())
            except DnsTokenMissing:
                token_fp = None
        direct_host = await self.repo.direct_host()
        cert_names = await self.repo.cert_names()
        issued_before = await self.repo.get_setting(META_DIRECT_HOST_AT) if direct_host else None
        keys, people = await self.repo.single_direct_keys(issued_before=issued_before or None)
        return FallbackOverview(
            mode_on=await self.repo.mode_on(),
            mode_at=await self.repo.mode_changed_at(),
            spares=spares,
            spare=spare,
            main_ipv4=await self.main_ipv4(),
            spare_ipv4=await self.spare_ipv4(spare),
            origin=await self.origin(),
            names=tuple(await self.repo.list_names()),
            token_set=token_set,
            token_fingerprint=token_fp,
            sub_fallback_url=await self.repo.sub_fallback_url(),
            direct_host=direct_host,
            direct_keys=keys,
            direct_people=people,
            proxies=tuple((kind, self.endpoints.endpoint(kind)) for kind in await self.proxy_ports()),
            proxy_notice=await self.proxy_notice(),
            sub_header_uncovered=spare is not None and cert_names is not None and not covers(cert_names, spare.host),
            switching=await self.repo.switching(),
        )

    async def main_ipv4(self) -> str | None:
        """The main server's IPv4: the screen's override, else XRAY_PUBLIC_HOST, else
        HYSTERIA2_HOST — whichever is an IPv4 address."""
        override = _ipv4(await self.repo.get_setting(META_MAIN_IPV4))
        if override:
            return override
        return _ipv4(self.settings.xray_public_host) or _ipv4(self.settings.hysteria2_host)

    async def _spare_overrides(self) -> dict[str, str]:
        try:
            data = json.loads(await self.repo.get_setting(META_SPARE_IPV4) or "{}")
        except ValueError:
            return {}
        rows = data.items() if isinstance(data, dict) else ()
        return {str(key): address for key, value in rows if (address := _ipv4(str(value)))}

    async def spare_ipv4(self, relay: Relay | None) -> str | None:
        """The public IPv4 the names get while they point at *relay*: the override, else what
        the bot knows of it (:func:`services.relays.relay_ipv4`)."""
        if relay is None:
            return None
        return (await self._spare_overrides()).get(str(relay.id)) or relay_ipv4(relay)

    async def spare_addresses(self) -> set[str]:
        """Every address a name may hold because a relay of ours is, or was, the spare."""
        found = {await self.spare_ipv4(r) for r in await self.relays_repo.list_all() if r.external}
        found.add(await self.spare_ipv4(await self.acting()))
        return {address for address in found if address}

    async def candidates(self, actor_user_id: int) -> list[str]:
        """Names the admin will likely want in the set (:meth:`explained_candidates`)."""
        return [c.name for c in await self.explained_candidates(actor_user_id)]

    async def explained_candidates(self, actor_user_id: int) -> list[Candidate]:
        """Names the failover set likely wants, each with WHY: HYSTERIA2_SNI (the hy2
        certificate's name), the subscription's name (HYSTERIA2_SNI, else
        HYSTERIA2_HOST — bot/bundles.py subscription_host), the names the relays that are
        not abroad forward to, a DNS-named XRAY_PUBLIC_HOST (the direct links) — minus what
        is in the set and what can never be there (the origin, an external relay's host)."""
        await self.users.require_superadmin(actor_user_id)
        taken = {name.name for name in await self.repo.list_names()}
        forbidden = await self._forbidden_names()
        reasons: dict[str, list[str]] = {}
        relays: dict[str, list[str]] = {}

        def add(value: str | None, reason: str, relay: str | None = None) -> None:
            name = (value or "").strip().lower().rstrip(".")
            if not valid_dns_name(name) or name in taken or name in forbidden:
                return
            bucket = reasons.setdefault(name, [])
            if reason not in bucket:
                bucket.append(reason)
            if relay is not None:
                relays.setdefault(name, []).append(relay)

        add(self.settings.hysteria2_sni, "fb_cand_why_sni")
        add((self.settings.hysteria2_sni or self.settings.hysteria2_host), "fb_cand_why_subscription")
        for relay in await self.relays_repo.list_all():
            if not relay.external and relay.agent is not None:
                add(relay.agent.target_host, "fb_cand_why_relay", relay.name)
        add(self.settings.xray_public_host, "fb_cand_why_direct")
        return [Candidate(name, tuple(why), tuple(relays.get(name, ()))) for name, why in reasons.items()]

    async def add_names(self, actor_user_id: int, names: Iterable[str]) -> list[FailoverName]:
        """Add several names (the setup's and «Включить»'s one confirmation); a name
        already in the set is skipped, a refused one stops with its reason."""
        added: list[FailoverName] = []
        present = {n.name for n in await self.repo.list_names()}
        for value in names:
            if value.strip().lower().rstrip(".") in present:
                continue
            added.append(await self.add_name(actor_user_id, value))
        return added

    async def configured(self) -> bool:
        """The names can be switched: a DNS API token, the origin and a relay to be the spare."""
        return self.token_file.exists() and await self.origin() is not None and bool(await self.spares())

    async def check_zone(self, actor_user_id: int, name: str | None = None) -> str:
        """The stored token can manage the zone of *name* (default: HYSTERIA2_SNI's) —
        asked right after the token is set. Returns the zone's name."""
        await self.users.require_superadmin(actor_user_id)
        target = (name or self.settings.hysteria2_sni or "").strip().lower()
        if not valid_dns_name(target):
            raise InvalidOperation("нет имени для проверки зоны", key="fb_err_bad_name", params={"value": target})
        self._token()
        try:
            zone = await self.dns_service.zone(target)
        except InvalidOperation as exc:
            raise InvalidOperation(str(exc), key="fb_err_token_zone", params={"name": target, "error": str(exc)}) from None
        return zone.name

    async def _forbidden_names(self) -> dict[str, str]:
        """Names that may never join the set → why: the origin, an external relay's own host."""
        forbidden = {r.host.lower(): "fb_err_name_is_relay_host" for r in await self.relays_repo.list_all() if r.external}
        origin = await self.origin()
        return {**forbidden, **({origin: "fb_err_name_is_origin"} if origin else {})}

    # ── the failover set ──────────────────────────────────────────────────────

    async def add_name(self, actor_user_id: int, value: str) -> FailoverName:
        await self.users.require_superadmin(actor_user_id)
        name = (value or "").strip().lower().rstrip(".")
        if not valid_dns_name(name):
            raise InvalidOperation("не DNS-имя", key="fb_err_bad_name", params={"value": name})
        async with self._lock:
            why = (await self._forbidden_names()).get(name)
            if why is not None:
                raise InvalidOperation("имя нельзя добавить", key=why, params={"value": name})
            added = await self.repo.add_name(name, now=self.clock.now(), created_by=actor_user_id)
            if added is None:
                raise InvalidOperation("имя уже в наборе", key="fb_err_name_exists", params={"value": name})
            await self._audit(actor_user_id, "failover_name_added", {"name": name})
            await self.refresh_state()
            self._changed()
            return added

    async def remove_name(self, actor_user_id: int, name_id: int) -> FailoverName:
        """Take a name out of the set. Refused while the bot's last write put a spare relay
        there — the record would be left at it."""
        await self.users.require_superadmin(actor_user_id)
        async with self._lock:
            current = await self.repo.get_name(name_id)
            if current is None:
                raise NotFound("имени нет", key="fb_err_name_not_found")
            if current.applied == FAILOVER:
                raise InvalidOperation(
                    "имя указывает на запасной relay", key="fb_err_name_at_spare", params={"value": current.name}
                )
            await self.repo.remove_name(name_id)
            await self._audit(actor_user_id, "failover_name_removed", {"name": current.name})
            await self.refresh_state()
            return current

    # ── the DNS API token ─────────────────────────────────────────────────────

    async def set_token(self, actor_user_id: int, token: str) -> str:
        """Check the token with the API, then store it (0600). Returns its status.

        THE check of services/dns.py on the zone of HYSTERIA2_SNI — verify, the zone
        visible, readable, and writable (a TXT probe created and deleted) — before
        anything is stored; the same file the certificate's DNS-01 uses (one token per bot)."""
        await self.users.require_superadmin(actor_user_id)
        target = (self.settings.hysteria2_sni or "").strip().lower()
        if not target:
            names = await self.repo.list_names()
            target = names[0].name if names else ""
        if not valid_dns_name(target):
            raise InvalidOperation("нет имени для проверки зоны", key="fb_err_bad_name", params={"value": target})
        check = await self.dns_service.set_token(
            actor_user_id, token, target, audit_action="failover_token_set", audit_rejected="failover_token_rejected",
        )
        async with self._lock:
            self._zones.clear()
            self._zones[target] = check.zone
        return check.status

    async def delete_token(self, actor_user_id: int) -> bool:
        await self.users.require_superadmin(actor_user_id)
        removed = await self.dns_service.delete_token(actor_user_id, audit_action="failover_token_deleted")
        async with self._lock:
            self._zones.clear()
        return removed

    # ── settings ──────────────────────────────────────────────────────────────

    async def set_address(self, actor_user_id: int, which: str, value: str | None) -> None:
        """Override the IPv4 of main, or of the spare server the screen shows (None / "" →
        derived again). Not while the names point at that spare."""
        await self.users.require_superadmin(actor_user_id)
        if which not in ("main", "spare"):
            raise ValueError(which)
        address = ""
        if value and value.strip() and value.strip() != "-":
            parsed = _ipv4(value)
            if parsed is None or not ipaddress.IPv4Address(parsed).is_global:
                raise InvalidOperation("не публичный IPv4", key="fb_err_bad_ipv4", params={"value": value.strip()})
            address = parsed
        async with self._lock:
            if await self.repo.mode_on():
                raise InvalidOperation("имена на запасном сервере", key="fb_err_mode_on")
            if which == "main":
                key, before = META_MAIN_IPV4, await self.repo.get_setting(META_MAIN_IPV4)
                await self.repo.set_setting(key, address)
            else:
                spare = await self.spare()
                if spare is None:
                    raise InvalidOperation("нет запасного сервера", key="fb_err_no_spare")
                key, overrides = META_SPARE_IPV4, await self._spare_overrides()
                before = overrides.pop(str(spare.id), "")
                if address:
                    overrides[str(spare.id)] = address
                await self.repo.set_setting(key, json.dumps(dict(list(overrides.items())[-MAX_OVERRIDES:])))
        await self._audit(actor_user_id, "failover_setting_changed", {"setting": key, "before": before, "after": address})
        self._changed()

    async def set_sub_fallback_url(self, actor_user_id: int, on: bool) -> bool:
        await self.users.require_superadmin(actor_user_id)
        await self.repo.set_setting(META_SUB_FALLBACK_URL, "1" if on else "0")
        await self._audit(actor_user_id, "failover_setting_changed", {"setting": META_SUB_FALLBACK_URL, "after": on})
        return on

    async def set_direct_host(self, actor_user_id: int, value: str | None) -> str | None:
        """«Host прямых ссылок»: a DNS name instead of XRAY_PUBLIC_HOST / HYSTERIA2_HOST
        (None / "" / "-" → back to .env). The name must resolve, for public resolvers,
        to the main server (or to an external relay of ours) — otherwise new direct
        links would point at nothing. Keys already imported keep their IPv4
        and keep working: the main server's address does not change."""
        await self.users.require_superadmin(actor_user_id)
        name = (value or "").strip().lower().rstrip(".")
        if name in ("", "-"):
            name = ""
        elif not valid_dns_name(name):
            raise InvalidOperation("не DNS-имя", key="fb_err_bad_name", params={"value": name})
        async with self._lock:
            if name:
                main = await self.main_ipv4()
                expected = await self.spare_addresses() | ({main} if main else set())
                seen = await self.public_addresses(name)
                if not seen or not seen <= expected:
                    raise InvalidOperation(
                        "имя указывает не на main", key="fb_err_direct_host_resolves",
                        params={"value": name, "seen": ", ".join(sorted(seen)) or "—", "main": main or "—"},
                    )
            before = await self.repo.direct_host()
            await self.repo.set_setting(META_DIRECT_HOST, name)
            await self.repo.set_setting(META_DIRECT_HOST_AT, self.clock.now() if name else "")
            await self.relays.refresh_catalog()
        await self._audit(actor_user_id, "failover_direct_host_changed", {"before": before, "after": name or None})
        return name or None

    # ── the origin ────────────────────────────────────────────────────────────

    def vpn_ports(self) -> tuple[tuple[int, ...], tuple[int, ...]]:
        """What a relay has to forward for others' clients: TCP XRAY_PUBLIC_PORT (+
        SUBSCRIPTION_PUBLIC_PORT when the subscription is on and has a public port), UDP
        HYSTERIA2_PORT. Switched off, the port stays in .env and nobody listens on it."""
        tcp = [self.settings.xray_public_port]
        subscription = self.settings.subscription_public_port if self.settings.subscription_enabled else 0
        if subscription > 0 and subscription not in tcp:
            tcp.append(subscription)
        return tuple(sorted(tcp)), (self.settings.hysteria2_port,)

    def suggest_origin(self) -> str | None:
        """``origin.<the zone of HYSTERIA2_SNI>`` — a suggestion, not a rule."""
        base = (self.settings.hysteria2_sni or "").strip().lower()
        labels = base.split(".")
        if not valid_dns_name(base):
            return None
        return "origin." + ".".join(labels[-2:])

    async def prepare_origin(self, actor_user_id: int, value: str, *, on_stage: OnStage = nobody) -> Origin:
        """The origin name: its record (→ main's IPv4, created or checked through the DNS API),
        then the public resolvers answer it. A record the bot OWNS (dns_records, purpose
        'fallback_origin'): the one list «Смена IP» and «Смена домена» rewrite. No relay is
        touched here. *on_stage*: ``dns``, ``verify``."""
        await self.users.require_superadmin(actor_user_id)
        name = (value or "").strip().lower().rstrip(".")
        if not valid_dns_name(name):
            raise InvalidOperation("не DNS-имя", key="fb_err_bad_name", params={"value": name})
        async with self._lock:
            if await self.repo.mode_on():
                raise InvalidOperation("имена на запасном сервере", key="fb_err_mode_on")
            if name in {n.name for n in await self.repo.list_names()}:
                raise InvalidOperation("origin в наборе", key="fb_err_origin_in_set", params={"value": name})
            if name in {r.host.lower() for r in await self.relays_repo.list_all()}:
                raise InvalidOperation("origin = host relay", key="fb_err_origin_is_relay_host", params={"value": name})
            main = await self.main_ipv4()
            if main is None:
                raise InvalidOperation("нет IPv4 main", key="fb_err_no_main_ipv4")
            on_stage("dns")
            written = await self.dns_service.upsert_a(actor_user_id, name, main, purpose="fallback_origin")
            on_stage("verify")
            answers = await self._wait_resolves(name, main)
            if not NameResult(name=name, ok=True, ipv4=main, doh=tuple(answers)).propagated:
                raise InvalidOperation(
                    "origin ещё не резолвится", key="fb_err_origin_not_resolving",
                    params={"value": name, "main": main, "seen": _seen(answers)},
                )
            before = await self.origin()
            await self.repo.set_setting(META_ORIGIN, name)
        created = written.change == "created"
        await self._audit(actor_user_id, "failover_origin_set",
                          {"before": before, "origin": name, "main_ipv4": main, "origin_record_created": created})
        self._changed()
        return Origin(name=name, main_ipv4=main, created_record=created)

    # ── preflight and the switch ──────────────────────────────────────────────

    async def preflight(self, actor_user_id: int) -> Preflight:
        """Every check of the switch to a spare, without touching the DNS or a relay."""
        await self.users.require_superadmin(actor_user_id)
        async with self._lock:
            return (await self._choose(actor_user_id, dry=True))[0]

    async def enable(self, actor_user_id: int, *, on_progress: Progress | None = None) -> SwitchReport:
        await self.users.require_superadmin(actor_user_id)
        return await self._switch(FAILOVER, actor_user_id, on_progress=on_progress)

    async def disable(self, actor_user_id: int, *, on_progress: Progress | None = None) -> SwitchReport:
        await self.users.require_superadmin(actor_user_id)
        return await self._switch(NORMAL, actor_user_id, on_progress=on_progress)

    async def repeat(self, actor_user_id: int, *, on_progress: Progress | None = None) -> SwitchReport:
        """«Повторить»: the names where they were sent, again — finishes a partial switch."""
        await self.users.require_superadmin(actor_user_id)
        return await self._switch(FAILOVER if await self.repo.mode_on() else NORMAL, actor_user_id,
                                  on_progress=on_progress)

    async def _switch(
        self, target: str, actor_user_id: int | None, *, on_progress: Progress | None = None,
        avoid: Collection[int] = (), expect: tuple[bool, int | None] | None = None,
    ) -> SwitchReport:
        """THE switch (no authorization here: the public methods check it — the bot itself
        calls this with ``actor_user_id=None``). *avoid*: relays seen dead, not to be the spare.
        *expect*: (the mode, the spare) the caller decided on; anything else now — refused.
        *on_progress* hears the steps (:data:`SWITCH_STEPS`)."""
        progress = on_progress or _noop_progress
        async with self._lock:
            names = await self.repo.list_names()
            if not names:
                raise InvalidOperation("набор пуст", key="fb_err_no_names")
            view = await self.view()
            if expect is not None and (view.mode_on, view.acting) != expect:
                raise InvalidOperation("уже переключено", key="fb_err_state_changed")
            await progress("preflight", "run", None, None)
            spare: Relay | None = None
            preflight: Preflight | None = None
            if target == FAILOVER:
                preflight, spare = await self._choose(actor_user_id, avoid=avoid)
                if spare is None:
                    await progress("preflight", "fail", None, None)
                    await self._audit(
                        actor_user_id, "failover_preflight_failed",
                        {"failed": [item.key for item in preflight.failures]},
                    )
                    return SwitchReport(target=target, preflight=preflight)
                address = await self.spare_ipv4(spare)
            else:
                self._token()
                if actor_user_id is None:
                    # Nobody is watching: a token that does not work would leave every name
                    # half-way. An admin sees the refusal of every write.
                    status = await self.dns_service.token_status()
                    if status != "active":
                        raise InvalidOperation("токен не активен", key="fb_err_token_inactive", params={"status": status})
                address = await self.main_ipv4()
            if address is None:
                raise InvalidOperation("нет адреса", key="fb_err_no_main_ipv4")
            await progress("preflight", "ok", None, None)
            before = self._proxy_snapshot()
            # Where the names go is written before the first of them: a bot restarted half-way
            # knows what to finish.
            await self.repo.begin_switch(spare.id if spare is not None else None, now=self.clock.now())
            await self.refresh_state()
            await self.relays.refresh_catalog()
            # The relays in Russia are managed through an external one while the names are at a
            # spare (a failure is logged, the next call writes the jump line again).
            await progress("jump", "run", None, None)
            await self.relays.sync_jumps_quietly()
            await progress("jump", "ok", None, None)
            results = await self._write_names(names, target, address, progress)
            await self.refresh_state()
            await self.relays.refresh_catalog()
            await self._note_proxy_change(before)
            moved = self._proxy_snapshot()
            proxies = tuple(
                ProxyRoute(kind, port, ok=(moved[kind] == self.endpoints.configured(kind).address) == (spare is None)
                           or self.endpoints.endpoint(kind).via_relay)
                for kind, port in (await self.proxy_ports()).items()
            )
        await self._audit(
            actor_user_id,
            "failover_enabled" if target == FAILOVER else "failover_disabled",
            {
                "address": address,
                **({"spare": spare.name} if spare is not None else {}),
                "names": {r.name: ("ok" if r.ok else f"FAIL: {r.error}") for r in results},
                "propagated": {r.name: r.propagated for r in results if r.ok},
            },
            relay_id=spare.id if spare is not None else None,
        )
        return SwitchReport(target=target, preflight=preflight, results=results, proxies=proxies, spare=spare)

    async def _write_names(
        self, names: Sequence[FailoverName], target: str, address: str, progress: Progress,
    ) -> tuple[NameResult, ...]:
        written: list[NameResult] = []
        await progress("dns", "run", 0, len(names))
        for name in names:
            written.append(await self._write_name(name, target, address))
            await progress("dns", "run", len(written), len(names))
        done = all(r.ok for r in written)
        await progress("dns", "ok" if done else "fail", len(written), len(names))
        if done:
            await self.repo.switch_done()
        await progress("verify", "run", None, None)
        results = await self._verify(written)
        await progress("verify", "ok", None, None)
        return tuple(results)

    async def resume(self) -> SwitchReport | None:
        """The bot itself finishes a switch that did not reach every name (it was restarted
        half-way, Cloudflare did not answer): the names that are not where they were sent, and
        only them. None: there is nothing to finish."""
        async with self._lock:
            if not await self.repo.switching():
                return None
            mode_on = await self.repo.mode_on()
            spare = await self.acting() if mode_on else None
            address = await self.spare_ipv4(spare) if mode_on else await self.main_ipv4()
            if address is None:
                raise InvalidOperation("нет адреса", key="fb_err_no_spare" if mode_on else "fb_err_no_main_ipv4")
            names = [n for n in await self.repo.list_names() if not name_settled(n, mode_on, address)]
            target = FAILOVER if mode_on else NORMAL
            before = self._proxy_snapshot()
            await self.relays.sync_jumps_quietly()
            results = await self._write_names(names, target, address, _noop_progress)
            await self.refresh_state()
            await self.relays.refresh_catalog()
            await self._note_proxy_change(before)
        await self._audit(None, "failover_resumed",
                          {"address": address, "names": {r.name: ("ok" if r.ok else f"FAIL: {r.error}") for r in results}},
                          relay_id=spare.id if spare is not None else None)
        return SwitchReport(target=target, preflight=None, results=results, spare=spare)

    async def _write_name(self, name: FailoverName, target: str, address: str) -> NameResult:
        # What the record may hold now and still be overwritten: the main server, a relay of
        # ours abroad — and whatever the bot itself last wrote there (a spare removed or
        # re-addressed since must not block the way back).
        allowed = await self._allowed_contents()
        if name.applied_ipv4:
            allowed.add(name.applied_ipv4)
        try:
            await self._ensure_record(name.name, address, allowed=allowed)
        except InvalidOperation as exc:
            error = str(exc)
            await self.repo.record_error(name.id, error)
            logger.warning("Fallback: %s -> %s not written: %s", name.name, address, error)
            return NameResult(name=name.name, ok=False, ipv4=address, error=error)
        await self.repo.record_applied(name.id, applied=target, ipv4=address, now=self.clock.now())
        return NameResult(name=name.name, ok=True, ipv4=address)

    async def _allowed_contents(self) -> set[str]:
        main = await self.main_ipv4()
        return await self.spare_addresses() | ({main} if main else set())

    async def _verify(self, written: list[NameResult]) -> list[NameResult]:
        """Ask public resolvers (DoH) until every written name answers with its new
        address, or the time is up — then report what they answer. Not reaching it
        is a «not yet» in the report, not a failure: resolvers may keep the old
        record up to its previous TTL."""
        deadline = self._monotonic() + self._verify_timeout
        results = list(written)
        while True:
            results = [
                result if not result.ok else NameResult(
                    name=result.name, ok=True, ipv4=result.ipv4, doh=tuple(await self._doh(result.name))
                )
                for result in results
            ]
            if all(r.propagated for r in results if r.ok) or self._monotonic() >= deadline:
                return results
            await self._sleep(self._verify_interval)

    async def _wait_resolves(self, name: str, address: str) -> list[DohAnswer]:
        deadline = self._monotonic() + self._verify_timeout
        while True:
            answers = await self._doh(name)
            if NameResult(name=name, ok=True, ipv4=address, doh=tuple(answers)).propagated:
                return answers
            if self._monotonic() >= deadline:
                return answers
            await self._sleep(self._verify_interval)

    async def _choose(
        self, actor_user_id: int | None, *, avoid: Collection[int] = (), dry: bool = False,
    ) -> tuple[Preflight, Relay | None]:
        """Every check before the names move to a spare, and the relay that passed them: the
        first by :meth:`spares` that is not in *avoid*. One that does not pass is shown and
        passed over (a warning, when another one can serve). *dry*: nothing is brought to
        order on the relays, only looked at."""
        items: list[PreflightItem] = []
        names = await self.repo.list_names()
        names_set = {n.name for n in names}
        items.append(PreflightItem("fb_pf_names", bool(names), {"count": len(names)}))
        try:
            status = await self.dns_service.token_status()
            token_ok = status == "active"
        except InvalidOperation as exc:
            status, token_ok = str(exc), False
        items.append(PreflightItem("fb_pf_token", token_ok, {"status": status}))
        main, origin = await self.main_ipv4(), await self.origin()
        if main is None:
            items.append(PreflightItem("fb_pf_main_ipv4", False))
        if origin is None:
            items.append(PreflightItem("fb_pf_origin", False))
        if token_ok and main:
            allowed = await self._allowed_contents()
            for name in names:
                items.extend(await self._preflight_name(
                    name.name, allowed | ({name.applied_ipv4} if name.applied_ipv4 else set())))
        ready = all(item.ok or item.warning for item in items)
        chosen: Relay | None = None
        spares = [r for r in await self.spares() if r.id not in avoid][:MAX_SPARES_TRIED]
        refused: list[PreflightItem] = []
        for relay in spares:
            if main is None or origin is None:
                break
            found = await self._preflight_spare(actor_user_id, relay, main, origin, names_set, dry=dry or not ready)
            if all(item.ok or item.warning for item in found):
                chosen = relay
                items.append(PreflightItem("fb_pf_spare", True, {"name": relay.name}))
                items.extend(found)
                break
            refused.append(PreflightItem("fb_pf_spare_refused", False, {"name": relay.name}))
            refused.extend(item for item in found if not item.ok and not item.warning)
        if not spares:
            items.append(PreflightItem("fb_pf_no_spare", False))
        # Another one passed: why the ones before it did not is worth knowing, no more.
        items.extend(replace(item, warning=True) if chosen is not None else item for item in refused)
        return Preflight(tuple(items)), chosen if ready else None

    async def _preflight_spare(
        self, actor_user_id: int | None, relay: Relay, main: str, origin: str, names: set[str], *, dry: bool,
    ) -> list[PreflightItem]:
        address = await self.spare_ipv4(relay)
        if address is None or address == main:
            return [PreflightItem("fb_pf_addresses", False, {"main": main, "name": relay.name, "ip": address or "—"})]
        try:
            if not dry and self.prepare is not None:
                await self.prepare(actor_user_id, relay)
                relay = await self.relays_repo.get_by_id(relay.id) or relay
            if actor_user_id is None:
                reply = await self.relays.system_status(relay.id)
            else:
                reply = await self.relays.agent_status(actor_user_id, relay.id)
        except ServiceError as exc:
            return [PreflightItem("fb_pf_agent_failed", False, {"name": relay.name, "error": str(exc)[:200]})]
        payload: Mapping[str, Any] = reply.payload
        assert relay.agent is not None
        items = [PreflightItem("fb_pf_agent", True, {"name": relay.name})]
        tcp, udp = self.vpn_ports()
        # The ports the relay forwards NOW (its fresh status), not the bot's stored
        # copy: a forward changed on the relay by hand still passes its own check,
        # which compares the ruleset with its own .env and probes TCP only.
        live_tcp, live_udp = _ports_of(payload.get("tcp")), _ports_of(payload.get("udp"))
        have_tcp = live_tcp if live_tcp is not None else tuple(relay.agent.tcp_ports)
        have_udp = live_udp if live_udp is not None else tuple(relay.agent.udp_ports)
        items.append(PreflightItem(
            "fb_pf_forward", set(tcp) <= set(have_tcp) and set(udp) <= set(have_udp),
            {"name": relay.name, "want": f"tcp={format_ports(tcp)} udp={format_ports(udp)}",
             "have": f"tcp={format_ports(have_tcp)} udp={format_ports(have_udp)}"},
        ))
        proxy = await self.proxy_ports()
        reached, missing = check_reaches(payload, main, tcp, tolerated=self.proxy_universe() & set(have_tcp))
        items.append(PreflightItem(
            "fb_pf_reach", reached,
            {"name": relay.name, "main": main, "ports": format_ports(tcp),
             "missing": format_ports(missing) if missing else "—"},
        ))
        # The proxies, one row each, never blocking: the VPN goes first.
        for kind, port in proxy.items():
            params: dict[str, object] = {"proxy": PROXY_TITLES[kind], "port": port, "main": main, "name": relay.name}
            if port in have_tcp:
                items.append(PreflightItem("fb_pf_proxy_reach", port_reached(payload, main, port), params, warning=True))
            elif port == relay.agent.ssh_port:
                items.append(PreflightItem("fb_pf_proxy_ssh", False, params, warning=True))
            else:
                items.append(PreflightItem("fb_pf_proxy_not_forwarded", False, params, warning=True))
        # The loop: the relay's upstream is outside the set and IS the main server — by public
        # resolvers and by the relay's own view. The upstream NAME is the one it reports now,
        # not the bot's stored copy: a relay re-pointed by hand to a name of the set resolves
        # to main today (so every address check agrees) and would DNAT into itself after the
        # switch.
        live, resolved = payload.get("live_target"), payload.get("resolved")
        reported = str(payload.get("target_host") or "").lower()
        own_view = live == main and (not isinstance(resolved, list) or set(map(str, resolved)) <= {main})
        answers = await self._doh(origin)
        public = NameResult(name=origin, ok=True, ipv4=main, doh=tuple(answers)).propagated
        items.append(PreflightItem(
            "fb_pf_loop", origin not in names and reported == origin and own_view and public,
            {"origin": origin, "main": main, "name": relay.name, "relay_view": f"{reported or '—'} → {live or '—'}",
             "seen": _seen(answers)},
        ))
        return items

    async def _preflight_name(self, name: str, allowed: set[str]) -> list[PreflightItem]:
        try:
            records = await self.dns_service.records(name, "A")
            aaaa = await self.dns_service.records(name, "AAAA")
        except InvalidOperation as exc:
            return [PreflightItem("fb_pf_record_error", False, {"name": name, "error": str(exc)})]
        items: list[PreflightItem] = []
        if len(records) != 1:
            items.append(PreflightItem("fb_pf_record_count", False, {"name": name, "count": len(records)}))
        else:
            record = records[0]
            if record.proxied:
                items.append(PreflightItem("fb_pf_record_proxied", False, {"name": name}))
            elif record.content not in allowed:
                items.append(PreflightItem(
                    "fb_pf_record_foreign", False, {"name": name, "value": record.content},
                ))
            else:
                items.append(PreflightItem("fb_pf_record_ok", True, {"name": name, "value": record.content}))
        if aaaa:
            items.append(PreflightItem("fb_pf_record_aaaa", False, {"name": name, "count": len(aaaa)}, warning=True))
        return items

    # ── DNS helpers ───────────────────────────────────────────────────────────

    def _token(self) -> str:
        try:
            return self.token_file.load()
        except DnsTokenMissing as exc:
            raise InvalidOperation(str(exc), key="fb_err_no_token") from None

    async def _ensure_record(self, name: str, address: str, *, allowed: set[str] | None = None) -> bool:
        """The A record of *name* holds *address* (``proxied=false``, TTL 60), through
        THE write path of every A record the bot touches (services/dns.py) — the same
        refusals, in this screen's words: several A records, a proxied one, or (with
        *allowed*) one that points at an address that is neither main's nor a relay's of
        ours. True when it had to be created."""
        self._token()
        try:
            _, change = await self.dns_service.write_a(name, address, allowed=allowed)
        except InvalidOperation as exc:
            key = _DNS_KEYS.get(exc.key or "", "fb_err_dns")
            raise InvalidOperation(
                str(exc), key=key, params=exc.params if key != "fb_err_dns" else {"error": str(exc)}
            ) from None
        return change == "created"

    # ── misc ──────────────────────────────────────────────────────────────────

    async def _audit(
        self, actor_user_id: int | None, action: str, details: dict[str, object], *, relay_id: int | None = None
    ) -> None:
        await self.audit.write_best_effort(
            actor_user_id=actor_user_id,
            action=action,
            entity_type=AuditEntityType.RELAY,
            entity_id=relay_id,
            details=details,
        )


def _ports_of(value: object) -> tuple[int, ...] | None:
    """The port list of an agent's status (``[443, 2096]``), or None when absent/malformed."""
    if not isinstance(value, list) or not all(type(port) is int for port in value):
        return None
    return tuple(sorted(value))


def _seen(answers: Iterable[DohAnswer]) -> str:
    parts = []
    for answer in answers:
        parts.append(f"{answer.resolver}: {answer.error or ', '.join(answer.addresses) or '—'}")
    return "; ".join(parts) or "—"
