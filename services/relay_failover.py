"""Relays in Russia and abroad («internal», «external»), and the failover that needs both — the
bot's half (docs/failover.md; the relay's half is scripts/vpn-relay-failover).

WHO DECIDES. A relay in Russia itself: it probes main and the external relays and moves its
forward, without the bot. This service only says WITH WHAT it works — the upstreams by
priority, the thresholds, the ports — and keeps it so: every kept status of a relay is
compared with what is wanted (:meth:`RelayFailoverService.relay_status`), and a relay that
differs (added later, repaired, unreachable when the admin pressed the button, a bot
restarted half-way) is brought there in the background. So switching the feature on is one
write to the database; a run cut short finishes by itself.

THE SWITCHES (:class:`models.failover_settings.FailoverSettings`, one JSON in schema_meta):

* ``enabled`` and ``dns`` — the two halves of the failover, one switch for the admin: the
  relays in Russia choose their upstream; the bot moves the DNS names (services/fallback_auto.py);
* ``proxy`` — SOCKS5 links go through a relay in Russia, by a DNS name;
* ``backup`` — subscriptions carry a second update URL, through a relay in Russia;
* ``off`` — the admin switched it off by hand: the bot, which switches the failover on by itself
  (services/failover_start.py), leaves it alone.

WHERE A RELAY FORWARDS (services/relay_topology.py checks every change). While the failover is
in use, every EXTERNAL relay is ready to be the spare server: it forwards to the origin name —
straight to main, never through another relay — the VPN ports (443 and the subscription's) and
the proxies' ports, those as OPTIONAL ones: a stopped danted is a warning in the relay's check,
never a failed one. A relay in RUSSIA that chooses its upstream has the origin as its main one
too: with a name of the failover set it would say «main» while the bot has pointed that name at
a spare. One that is on a spare by such a name is first told what that upstream is called
(``failover-pin``): its traffic stays where it is and goes back to main by the ordinary rule.

THE NAMES (table ``relay_names``). The proxies' name, and an internal relay's own host while
it is dead: the bot points them at an internal relay that lives
(services/relay_failover_monitor.py decides when). Written through the DNS service,
proxied=false, TTL 60; a record that points anywhere the bot does not know is not touched.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from typing import Any

from adapters.clock import ClockProvider
from adapters.ip_asn import lookup_country
from config.settings import Settings
from models.dto import RELAY_EXTERNAL, RELAY_INTERNAL, RELAY_LOCATIONS, Relay, RelayName, WizardRun
from models.enums import AuditEntityType
from models.failover_settings import NUMBERS, FailoverSettings, least_window
from repositories.failover import META_DOMAIN_JOURNAL, META_RELAY_FAILOVER, META_SUB_BACKUP_HOST
from repositories.relays import RelayRepository
from services.audit import AuditService
from services.cert_coverage import CertCoverage
from services.dns import DnsService
from services.errors import InvalidOperation, ServiceError
from services.fallback import FallbackService, Origin, port_reached
from services.proxy_endpoint import SOCKS5
from services.relay_pairing import format_ports, valid_dns_name
from services.relay_topology import path_of, refusal
from services.relay import relay_ipv4
from services.relays import (
    AGENT_FAILOVER,
    AGENT_PIN,
    FailoverConfig,
    RelayService,
    agent_older_than,
    agent_uninstalled,
    host_is_ipv4,
)
from services.service_text import service_text
from services.users import UserService
from utils.stages import OnStage, nobody

logger = logging.getLogger(__name__)

# The relay's own upstream (what its .env names): always the first one.
MAIN = "main"
MAX_UPSTREAMS = 4
# The names tried for the proxies, in this order: the first one that is free in the zone.
PROXY_LABELS = ("px", "proxy", "relay-px")
# A relay whose change failed is not tried again by the bot itself for this long.
SYNC_BACKOFF_SECONDS = 1800.0
MAX_TRACKED = 64
# «⏹ Выключить подписку» (:meth:`RelayFailoverService.subscription_leaves`): how long the relays may
# do without its port before it is a required one again (a run that was refused; one that went on
# restarts the bot): its plan may wait half an hour for «Применить», the run itself takes as long at
# most. And how long the run waits for one pass over the relays.
SUB_LEAVES_SECONDS = 3600.0
SUB_LEAVES_WAIT = 60.0
# What the audit calls the two sides of the switch (:meth:`RelayFailoverService.decided`).
ON_ACTION = "relay_failover_enabled"
OFF_ACTION = "relay_failover_disabled"

Progress = Callable[[str, str], Awaitable[None]]


async def _no_progress(step: str, state: str) -> None:
    return None


def upstream_id(external: Relay, relays: Sequence[Relay]) -> str:
    """What an internal relay calls *external* among its upstreams: its name. ``main`` is the
    main server there (the helper refuses a list with another one), so a relay of that name
    goes by one that no relay has."""
    if external.name != MAIN:
        return external.name
    names = {r.name for r in relays}
    return next(ident for ident in (f"relay-main{n or ''}" for n in range(len(names) + 1)) if ident not in names)


@dataclass(frozen=True, slots=True)
class Drill:
    """A drill as the relay reports it (agent 18+, services/relay_drill.py)."""

    to: str
    # By the relay's clock.
    at: int
    until: int
    ended: int | None = None
    why: str = ""  # time | backup | main_dead | stopped | not_started
    ms: int | None = None
    udp: bool | None = None
    stage: str = ""
    error: str = ""

    @classmethod
    def parse(cls, raw: object) -> Drill | None:
        if not isinstance(raw, Mapping):
            return None

        def number(key: str) -> int | None:
            value = raw.get(key)
            return value if type(value) is int else None

        to, at, until, udp = raw.get("to"), number("at"), number("until"), raw.get("udp")
        if not isinstance(to, str) or not to or at is None or until is None:
            return None
        return cls(to=to[:32], at=at, until=until, ended=number("ended"), why=str(raw.get("why") or "")[:32], ms=number("ms"),
                   udp=udp if isinstance(udp, bool) else None, stage=str(raw.get("stage") or "")[:32],
                   error=service_text(raw, "error")[:200])


@dataclass(frozen=True, slots=True)
class FailoverState:
    """What an internal relay reported last, checked (it comes from another host)."""

    current: str = MAIN
    status: str = ""
    at: int | None = None
    error: str = ""
    conntrack: bool = True
    # upstream → (alive or None for not probed, the stage that failed)
    upstreams: tuple[tuple[str, bool | None, str], ...] = ()
    switched_at: int | None = None
    switched_from: str = ""
    switched_to: str = ""
    switched_reason: str = ""
    switched_auto: bool = False
    switched_stage: str = ""
    ip: str = ""
    # Since when its own probes find main good, without a break.
    main_ok_since: int | None = None
    # The last drill, running or over.
    drill: Drill | None = None

    @property
    def on_main(self) -> bool:
        return self.current == MAIN

    def alive(self, upstream: str) -> bool | None:
        return next((ok for name, ok, _ in self.upstreams if name == upstream), None)


def failover_report(relay: Relay) -> Mapping[str, Any] | None:
    """The ``failover`` of the relay's last status; None from an agent before 15."""
    raw = (relay.agent.last_status or {}).get("failover") if relay.agent is not None else None
    return raw if isinstance(raw, Mapping) else None


def failover_state(report: Mapping[str, Any] | None) -> FailoverState | None:
    """The state of a relay that chooses its upstream; None for one that does not."""
    if report is None or report.get("enabled") is not True or not isinstance(report.get("state"), Mapping):
        return None
    state: Mapping[str, Any] = report["state"]

    def text(raw: object, limit: int = 200) -> str:
        return str(raw)[:limit] if isinstance(raw, str) else ""

    def when(raw: object) -> int | None:
        return raw if type(raw) is int and raw > 0 else None

    rows = state.get("upstreams")
    upstreams: list[tuple[str, bool | None, str]] = []
    for name, row in list(rows.items())[:MAX_UPSTREAMS + 1] if isinstance(rows, Mapping) else []:
        if isinstance(row, Mapping):
            ok = row.get("ok")
            upstreams.append((str(name)[:32], ok if isinstance(ok, bool) else None, text(row.get("stage"), 32)))
    raw_last = state.get("last_switch")
    last: Mapping[str, Any] = raw_last if isinstance(raw_last, Mapping) else {}
    return FailoverState(
        current=text(state.get("current"), 32) or MAIN, status=text(state.get("status"), 32), at=when(state.get("at")),
        error=service_text(state, "error")[:200] or service_text(report, "error")[:200], conntrack=state.get("conntrack") is not False,
        upstreams=tuple(upstreams), switched_at=when(last.get("at")), switched_from=text(last.get("from"), 32),
        switched_to=text(last.get("to"), 32), switched_reason=text(last.get("reason"), 32),
        switched_auto=last.get("auto") is True, switched_stage=text(last.get("stage"), 32), ip=text(state.get("ip"), 45),
        main_ok_since=when(state.get("main_ok_since")), drill=Drill.parse(state.get("drill")),
    )


def main_seen(report: object) -> tuple[str, bool] | None:
    """(main's address, whether it passed the last probe) as a relay that is on a BACKUP
    upstream sees it; None for a relay on main, or one that does not choose."""
    state = failover_state(report) if isinstance(report, Mapping) else None
    if state is None or state.on_main:
        return None
    assert isinstance(report, Mapping)
    row = (report["state"].get("upstreams") or {}).get(MAIN)
    return (str(row.get("ip") or "")[:45], row.get("ok") is True) if isinstance(row, Mapping) else ("", False)


def main_dead_for(relay: Relay) -> bool:
    """An internal relay that left main and still finds it dead: its own check passes (it
    asks the upstream in use), yet main is cut off from Russia (services/fallback_auto.py)."""
    state = failover_state(failover_report(relay))
    return state is not None and not state.on_main and state.alive(MAIN) is False


@dataclass(frozen=True, slots=True)
class Block:
    """Why a relay cannot take part: an i18n key and its params."""

    key: str
    params: dict[str, object] = field(default_factory=dict, hash=False, compare=False)


@dataclass(frozen=True, slots=True)
class Forward:
    """What a relay should forward, and where."""

    target: str
    tcp: tuple[int, ...]
    udp: tuple[int, ...]
    optional: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class _Want:
    """What the relays are compared with, read once."""

    config: FailoverSettings
    # {kind: port} of the proxies that are on.
    proxies: Mapping[str, int]
    # Others' clients may come through an external relay (models/failover_settings.py in_use).
    carrying: bool
    origin: str | None
    # A name of the failover set, for a relay in Russia that does not choose by itself.
    follow: str | None
    main: str | None


@dataclass(frozen=True, slots=True)
class RelayPlan:
    relay: Relay
    # TCP / UDP ports the relay will start to forward, TCP ports it will stop to.
    add_tcp: tuple[int, ...] = ()
    add_udp: tuple[int, ...] = ()
    drop_tcp: tuple[int, ...] = ()
    # What the internal relay will choose from, main first; empty for an external one.
    upstreams: tuple[str, ...] = ()
    # The name it will forward to instead of the one it has; None: it stays.
    target: str | None = None
    block: Block | None = None


@dataclass(frozen=True, slots=True)
class FailoverPlan:
    internal: tuple[RelayPlan, ...]
    external: tuple[RelayPlan, ...]
    # The host of the second update URL the subscriptions get with it (they have none now).
    adds_backup: str | None = None
    # The certificate does not cover that name: they get it only after a reissue.
    uncovered: str | None = None
    # The bot can move the DNS names too (the token, the origin, a relay abroad).
    dns: bool = False

    @property
    def problem(self) -> str | None:
        """Why the feature cannot be switched on at all (an i18n key), or None."""
        if not self.external:
            return "rf_err_no_external"
        if self.dns:
            return None
        if not self.internal:
            return "rf_err_no_internal"
        return None if any(p.block is None for p in self.internal) else "rf_err_all_blocked"


@dataclass(frozen=True, slots=True)
class RelayOutcome:
    relay: str
    internal: bool
    ok: bool
    error: ServiceError | None = None


@dataclass(frozen=True, slots=True)
class Overview:
    settings: FailoverSettings
    internal: tuple[Relay, ...]
    external: tuple[Relay, ...]
    # Relays whose role is not known: the admin chooses (with the country as a hint).
    unknown: tuple[tuple[Relay, str | None], ...]
    names: tuple[RelayName, ...]
    proxy_name: str | None
    backup_host: str | None
    # A relay could serve the backup address, but the certificate does not cover its name
    # (clients do not get it) or was never read (``cert_known`` False).
    uncovered: str | None
    cert_known: bool
    # The names point at a spare relay: at this one (None: at main).
    acting: Relay | None = None
    # The bot can move the DNS names (:meth:`services.fallback.FallbackService.configured`).
    dns_ready: bool = False


class RelayFailoverService:
    """The roles, the wanted state of every relay and the names. SUPERADMIN only; a None
    actor is the bot itself."""

    def __init__(
        self,
        *,
        relays_repo: RelayRepository,
        relays: RelayService,
        fallback: FallbackService,
        dns: DnsService,
        users: UserService,
        audit: AuditService,
        clock: ClockProvider,
        settings: Settings,
        coverage: CertCoverage,
        country: Callable[[str], str | None] = lookup_country,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.relays_repo = relays_repo
        self.relays = relays
        self.fallback = fallback
        self.dns = dns
        self.users = users
        self.audit = audit
        self.clock = clock
        self.settings = settings
        self.coverage = coverage
        fallback.prepare = self.prepare
        relays.forward_guard = self.guard
        self._country = country
        self._monotonic = monotonic
        # The settings are read-modify-written, the names re-pointed: one at a time.
        self._lock = asyncio.Lock()
        self._sync_task: asyncio.Task[None] | None = None
        # «SOCKS5 через relay» is between its first port and its stored setting: a sync now
        # would see a port nobody asked for yet and take it away again.
        self._held = False
        # relay id → when its last change failed (monotonic): the bot's own retry waits.
        self._failed: dict[int, float] = {}
        # The subscription is being switched off until then (monotonic).
        self._sub_leaves = 0.0
        # Told that a setting changed (services/failover_start.py). Never blocks, never raises.
        self.listeners: list[Callable[[], None]] = []
        # What the screens and the links read synchronously (:meth:`refresh`).
        self.config = FailoverSettings()
        self.backup_host: str | None = None

    # ── the settings ──────────────────────────────────────────────────────────

    async def refresh(self) -> None:
        """Re-read what others read synchronously: the settings, where the proxies are
        reached, the subscription's backup host. After every write, after every change of a
        relay (a listener of services/relays.py) or of the certificate, and at startup."""
        await self.coverage.refresh()
        self.config = FailoverSettings.parse(await self.fallback.repo.get_setting(META_RELAY_FAILOVER))
        name = await self._proxy_name() if self.config.proxy else None
        self.fallback.endpoints.set_names({SOCKS5: name.name} if name is not None else {})
        given = await self.fallback.repo.get_setting(META_SUB_BACKUP_HOST)
        host = self._backup_host(await self.relays_repo.list_all(), given) if self.config.backup else None
        if given != (host or ""):
            await self.fallback.repo.set_setting(META_SUB_BACKUP_HOST, host or "")
        self.backup_host = host
        await self.fallback.refresh_state()

    async def cert_renewed(self) -> None:
        """One health pass: a certificate that names others now changes what clients get."""
        if await self.coverage.refresh():
            await self.refresh()

    async def wizard_finished(self, run: WizardRun) -> None:
        """A certificate was issued, or put back: a finish listener of the wizard."""
        if run.mode in ("cert", "domain"):
            await self.refresh()

    async def client_hosts(self) -> list[str]:
        """The subscription's names besides its own that clients get, or would get if the
        certificate covered them: the internal relays' while the backup address is on, every
        possible spare's while subscriptions carry ``fallback-url``."""
        relays = await self.relays_repo.list_all()
        hosts = self._backup_names(relays) if self.config.backup else []
        if await self.fallback.repo.sub_fallback_url() and self.settings.subscription_public_port > 0:
            hosts += [r.host.lower() for r in await self.fallback.spares() if valid_dns_name(r.host.lower())]
        return hosts

    async def _save(self, config: FailoverSettings) -> None:
        await self.fallback.repo.set_setting(META_RELAY_FAILOVER, config.dump())
        await self.refresh()

    async def _update(self, actor_user_id: int | None, action: str, **changes: Any) -> FailoverSettings:
        """The settings as they are now. The bot itself (a None actor) changes nothing once the
        admin has pressed «⏹ Выключить», however late in its own run that came."""
        async with self._lock:
            before = FailoverSettings.parse(await self.fallback.repo.get_setting(META_RELAY_FAILOVER))
            if actor_user_id is None and before.off:
                return before
            after = replace(before, **changes)
            if after != before:
                await self._save(after)
                await self._audit(actor_user_id, action, {"before": _diff(before, after), "after": _diff(after, before)})
        self._failed.clear()
        for listener in self.listeners if after != before else ():
            listener()
        return after

    async def decided(self) -> FailoverSettings:
        """The settings with the admin's decision known. A bot before that field (or a damaged
        value) left it out: the last of «on» and «off» in the audit says, once."""
        async with self._lock:
            config = FailoverSettings.parse(await self.fallback.repo.get_setting(META_RELAY_FAILOVER))
            if config.off is not None:
                return config
            on = config.enabled or config.dns
            config = replace(config, off=not on and await self.audit.last_of((ON_ACTION, OFF_ACTION)) == OFF_ACTION)
            await self._save(config)
            return config

    def _backup_names(self, relays: Sequence[Relay], *, forwarded_only: bool = False) -> list[str]:
        """The names internal relays could serve the subscription by: an address would not
        match the certificate. *forwarded_only*: of the relays that forward its port now."""
        port = self.settings.subscription_public_port
        return [
            r.host.lower() for r in self._internal(relays)
            if port > 0 and valid_dns_name(r.host.lower())
            and (not forwarded_only or r.agent is None or port in r.agent.tcp_ports)
        ]

    def _backup_host(self, relays: Sequence[Relay], given: str | None) -> str | None:
        """The first of them the certificate covers. A certificate that was never read keeps
        the address clients have (*given*) and adds no new one."""
        for host in self._backup_names(relays, forwarded_only=True):
            covered = self.coverage.covers(host)
            if covered or (covered is None and host == given):
                return host
        return None

    def backup_candidate(self, relays: Sequence[Relay]) -> str | None:
        """The host :meth:`_backup_host` finds once the port is forwarded and the certificate
        covers it; None: no internal relay has a name, or the subscription has no public port."""
        names = self._backup_names(relays)
        return next((n for n in names if self.coverage.covers(n)), names[0] if names else None)

    def backup_uncovered(self, relays: Sequence[Relay]) -> str | None:
        """The candidate the certificate keeps from the clients; None: it does not."""
        host = self.backup_candidate(relays)
        return None if host is None or host == self.backup_host or self.coverage.covers(host) else host

    async def _proxy_name(self) -> RelayName | None:
        return next((n for n in await self.relays_repo.list_names() if n.kind == "proxy"), None)

    # ── the roles ─────────────────────────────────────────────────────────────

    @staticmethod
    def _internal(relays: Sequence[Relay]) -> list[Relay]:
        return [r for r in relays if r.enabled and r.internal]

    def _external(self, relays: Sequence[Relay], config: FailoverSettings) -> list[Relay]:
        """The upstreams after main, by priority: every enabled external relay on the VPN port."""
        return config.ranked(r for r in relays if r.enabled and r.external and not (r.agent and agent_uninstalled(r.agent)))

    async def overview(self, actor_user_id: int) -> Overview:
        await self.users.require_superadmin(actor_user_id)
        relays = await self.relays_repo.list_all()
        config = FailoverSettings.parse(await self.fallback.repo.get_setting(META_RELAY_FAILOVER))
        names = tuple(await self.relays_repo.list_names())
        unknown = tuple((r, self.country_of(r)) for r in relays if r.location is None)
        return Overview(
            settings=config, internal=tuple(self._internal(relays)), external=tuple(self._external(relays, config)),
            unknown=unknown, names=names, proxy_name=next((n.name for n in names if n.kind == "proxy"), None),
            backup_host=self._backup_host(relays, self.backup_host), uncovered=self.backup_uncovered(relays),
            cert_known=self.coverage.names is not None,
            acting=await self.fallback.acting(), dns_ready=await self.fallback.configured(),
        )

    def country_of(self, relay: Relay) -> str | None:
        """The country of the relay's address: a hint for the admin, never an answer."""
        address = relay_ipv4(relay)
        return self._country(address) if address else None

    async def set_location(self, actor_user_id: int, relay_id: int, location: str) -> Relay:
        """«внутренний» / «внешний». The relay the DNS names point at stays an external one."""
        await self.users.require_superadmin(actor_user_id)
        if location not in RELAY_LOCATIONS:
            raise InvalidOperation("unknown role", key="rf_err_role")
        relay = await self._relay(relay_id)
        acting = await self.fallback.acting()
        if acting is not None and acting.id == relay.id and location != RELAY_EXTERNAL:
            raise InvalidOperation("имена на этом relay", key="rf_err_acting_external", params={"name": relay.name})
        if relay.location == location:
            return relay
        await self.relays_repo.set_location(relay.id, location, now=self.clock.now(), updated_by=actor_user_id)
        await self.relays.refresh_catalog()
        await self.refresh()
        self._failed.pop(relay.id, None)
        await self._audit(actor_user_id, "relay_location_changed",
                          {"name": relay.name, "before": relay.location, "after": location}, relay_id=relay.id)
        self.sync_in_background()
        return await self._relay(relay_id)

    async def _relay(self, relay_id: int) -> Relay:
        relay = await self.relays_repo.get_by_id(relay_id)
        if relay is None:
            raise InvalidOperation("relay не найден", key="err_relay_not_found")
        return relay

    async def move_up(self, actor_user_id: int, relay_id: int) -> None:
        """One step up in the upstreams' order (main stays first)."""
        await self.users.require_superadmin(actor_user_id)
        relays = await self.relays_repo.list_all()
        order = [r.id for r in self._external(relays, self.config)]
        if relay_id not in order:
            raise InvalidOperation("не внешний relay", key="rf_err_not_external")
        at = order.index(relay_id)
        if at:
            order[at - 1], order[at] = order[at], order[at - 1]
        await self._update(actor_user_id, "relay_failover_order", order=tuple(order))
        self.sync_in_background()

    async def set_number(self, actor_user_id: int, key: str, value: int) -> FailoverSettings:
        """One threshold, from its choices; the window follows the number of failures."""
        await self.users.require_superadmin(actor_user_id)
        if key not in NUMBERS or value not in NUMBERS[key]:
            raise InvalidOperation("недопустимое значение", key="rf_err_number")
        changes: dict[str, int] = {key: value}
        fails = value if key == "fails" else self.config.fails
        window = value if key == "window" else self.config.window
        if window < least_window(fails):
            if key == "window":
                raise InvalidOperation("окно мало", key="rf_err_window", params={"min": least_window(fails), "fails": fails})
            changes["window"] = least_window(fails)
        after = await self._update(actor_user_id, "relay_failover_thresholds", **changes)
        self.sync_in_background()
        return after

    # ── the plan ──────────────────────────────────────────────────────────────

    async def plan(self, actor_user_id: int | None) -> FailoverPlan:
        """What switching ``enabled`` on would do, relay by relay. Changes nothing."""
        if actor_user_id is not None:
            await self.users.require_superadmin(actor_user_id)
        config = replace(self.config, enabled=True)
        relays = await self.relays_repo.list_all()
        want = replace(await self._want(), config=config, carrying=True)
        return FailoverPlan(
            internal=tuple(self._plan_of(r, relays, want) for r in self._internal(relays)),
            external=tuple(self._plan_of(r, relays, want) for r in self._external(relays, config)),
            adds_backup=None if config.backup else self.backup_candidate(relays),
            uncovered=self.backup_uncovered(relays), dns=await self.fallback.configured(),
        )

    async def _want(self) -> _Want:
        names = await self.fallback.repo.list_names()
        return _Want(
            config=self.config, proxies=await self.fallback.proxy_ports(), carrying=(await self.fallback.view()).in_use,
            origin=await self.fallback.origin(), follow=names[0].name if names else None, main=await self.fallback.main_ipv4(),
        )

    async def _proxy_port(self) -> int | None:
        return (await self.fallback.proxy_ports()).get(SOCKS5)

    def _plan_of(self, relay: Relay, relays: Sequence[Relay], want: _Want) -> RelayPlan:
        upstreams: tuple[str, ...] = ()
        if relay.internal:
            upstreams = (MAIN, *(upstream_id(r, relays) for r in self._external(relays, want.config)[:MAX_UPSTREAMS]))
        block = self._blocked(relay, want)
        if block is not None or relay.agent is None:
            return RelayPlan(relay, upstreams=upstreams, block=block)
        forward = self._forward_of(relay, want)
        have_tcp, have_udp = forwarded(relay)
        tcp, udp = set(forward.tcp), set(forward.udp)
        return RelayPlan(
            relay, add_tcp=tuple(sorted(tcp - have_tcp)), add_udp=tuple(sorted(udp - have_udp)),
            drop_tcp=tuple(sorted(have_tcp - tcp)), upstreams=upstreams,
            target=forward.target if forward.target != target_of(relay) else None,
        )

    def _blocked(self, relay: Relay, want: _Want) -> Block | None:
        agent = relay.agent
        if relay.external and agent is None:
            # Set up by hand: used as it is — the internal relay's probe says whether it serves.
            return None
        if agent is None or agent_uninstalled(agent):
            return Block("rf_block_no_agent", {"name": relay.name})
        proxy = want.proxies.get(SOCKS5) if want.config.proxy else None
        if agent_older_than(agent, AGENT_FAILOVER) and (relay.internal or proxy is not None):
            return Block("rf_block_old_agent", {"name": relay.name, "have": agent.agent_version or "?", "need": AGENT_FAILOVER})
        vpn, _ = self.fallback.vpn_ports()
        if agent.ssh_port in {*vpn, proxy}:
            return Block("rf_block_ssh_port", {"name": relay.name, "port": agent.ssh_port})
        return None

    def _forward_of(self, relay: Relay, want: _Want) -> Forward:
        """What this relay should forward and where: what it has, the VPN ports, and the
        proxies' while others may come through it. A port is only ever taken away when the bot
        put it there: the relay says it is optional, or — on an external one, where a spare had
        them as required — it is a proxy's, or it is the subscription's, which is off. As a
        required port nothing listens on any more it would fail the relay's check and roll the
        new ones back, and main would look dead to it."""
        agent, config = relay.agent, want.config
        assert agent is not None
        vpn_tcp, vpn_udp = self.fallback.vpn_ports()
        tcp, udp = forwarded(relay)
        tcp -= set(optional_ports(relay))
        target, optional = target_of(relay), set[int]()
        spare = relay.external and want.carrying
        if spare:
            tcp -= self.fallback.proxy_universe()
            if not agent_older_than(agent, AGENT_FAILOVER):
                optional = {port for port in want.proxies.values() if port != agent.ssh_port}
        elif relay.internal and config.proxy and SOCKS5 in want.proxies:
            optional = {want.proxies[SOCKS5]}
        if spare or (relay.internal and (config.enabled or config.backup)):
            subscription = self.settings.subscription_public_port
            if subscription not in vpn_tcp:
                tcp.discard(subscription)
            elif self._monotonic() < self._sub_leaves and subscription not in (443, self.settings.xray_public_port) and (
                    not agent_older_than(agent, AGENT_FAILOVER)):
                optional = optional | {subscription}
            tcp |= set(vpn_tcp)
            udp |= set(vpn_udp)
        if want.origin is not None:
            if spare or (relay.internal and config.enabled):
                target = want.origin
            elif relay.internal and want.carrying and want.follow is not None and target == want.origin:
                # It does not choose any more, and the names may be moved: it follows them.
                target = want.follow
        return Forward(target, tuple(sorted(tcp | optional)), tuple(sorted(udp)), tuple(sorted(optional)))

    async def guard(self, relay: Relay, target: str) -> None:
        """Refuses a forward that breaks the scheme (services/relay_topology.py) — of every
        change of a relay's upstream, whoever asks for it (services/relays.py forward_guard).
        A name nobody here knows is judged by the addresses it has."""
        relays = await self.relays_repo.list_all()
        moved = {n.name for n in await self.fallback.repo.list_names()} if await self.fallback.origin() else set()
        found = refusal(relay, target, relays=relays, moved=moved)
        if found is None and valid_dns_name(target):
            for address in sorted(await self.fallback.public_addresses(target)):
                found = found or refusal(relay, address, relays=relays, moved=())
        if found is not None:
            raise InvalidOperation("relay туда не форвардит", key=found.key, params=found.params)

    # ── bringing the relays there ─────────────────────────────────────────────

    async def enable(self, actor_user_id: int | None, *, on_progress: Progress = _no_progress) -> tuple[RelayOutcome, ...]:
        """«✅ Включить», both halves of the failover: the wish is written first, then every relay is brought there — the
        external ones before the internal, so an upstream is ready before it is chosen. A
        relay that failed is tried again by the bot (:meth:`relay_status`). Subscriptions
        without a second update URL get it on the way, where a relay can serve it — the plan said
        so, and what the relay can do with it.

        By the bot itself (None, services/failover_start.py) that URL is only offered: nobody has
        seen that risk yet."""
        plan = await self.plan(actor_user_id)
        if plan.problem is not None:
            raise InvalidOperation("нечего включать", key=plan.problem)
        dns, backup = plan.dns, self.config.backup or plan.adds_backup is not None
        if actor_user_id is None:
            # Nor is a half that is on taken back while it cannot work for a while (the token was deleted).
            dns, backup = dns or self.config.dns, self.config.backup
        after = await self._update(actor_user_id, ON_ACTION, enabled=True, dns=dns, off=False, backup=backup)
        if after.off:
            return ()
        return await self.apply_all(actor_user_id, on_progress=on_progress)

    async def allow(self, actor_user_id: int) -> None:
        """«▶️ Включить» while there is nothing to switch on yet: the bot does it by itself again."""
        await self.users.require_superadmin(actor_user_id)
        await self._update(actor_user_id, "relay_failover_auto_allowed", off=False)

    async def disable(self, actor_user_id: int, *, on_progress: Progress = _no_progress) -> tuple[RelayOutcome, ...]:
        """«⏹ Выключить», both halves: every internal relay back on its configured upstream,
        the bot moves no name by itself. Names that are at a spare stay there until an admin
        returns them: the internal relays then follow such a name. The bot does not switch it on
        again before «▶️ Включить»."""
        await self.users.require_superadmin(actor_user_id)
        await self._update(actor_user_id, OFF_ACTION, enabled=False, dns=False, off=True)
        return await self.apply_all(actor_user_id, on_progress=on_progress)

    async def set_backup(self, actor_user_id: int, on: bool, *, on_progress: Progress = _no_progress) -> tuple[RelayOutcome, ...]:
        """The subscription's second update URL (docs/subscription.md)."""
        await self.users.require_superadmin(actor_user_id)
        if on and self.settings.subscription_public_port <= 0:
            raise InvalidOperation("у подписки нет публичного порта", key="rf_err_no_sub_port")
        if on and self.backup_candidate(await self.relays_repo.list_all()) is None:
            raise InvalidOperation("нет внутреннего relay с DNS-именем", key="rf_err_no_named_internal")
        await self._update(actor_user_id, "relay_failover_backup_url", backup=on)
        outcomes = await self.apply_all(actor_user_id, on_progress=on_progress) if on else ()
        await self.refresh()
        return outcomes

    async def apply_all(self, actor_user_id: int | None, *, on_progress: Progress = _no_progress) -> tuple[RelayOutcome, ...]:
        relays = await self.relays_repo.list_all()
        targets = [*(r for r in relays if r.external), *(r for r in relays if r.internal)]
        outcomes: list[RelayOutcome] = []
        for relay in targets:
            if not relay.enabled:
                continue
            await on_progress(relay.name, "run")
            outcome = await self._apply(actor_user_id, relay)
            await on_progress(relay.name, "ok" if outcome.ok else "fail")
            outcomes.append(outcome)
        await self.refresh()
        return tuple(outcomes)

    async def _apply(self, actor_user_id: int | None, relay: Relay) -> RelayOutcome:
        """This relay to what the settings want. A refusal is in the outcome, never raised."""
        try:
            want = await self._want()
            block = self._blocked(relay, want)
            if block is not None and self._wants_change(relay, want):
                raise InvalidOperation(block.key, key=block.key, params=block.params)
            if relay.agent is not None and block is None:
                await self._bring(actor_user_id, relay, want)
        except ServiceError as exc:
            logger.warning("Relay %s: the failover's setup failed: %s", relay.name, exc)
            if len(self._failed) >= MAX_TRACKED:
                self._failed.pop(next(iter(self._failed)))
            self._failed[relay.id] = self._monotonic()
            return RelayOutcome(relay.name, relay.internal, ok=False, error=exc)
        self._failed.pop(relay.id, None)
        return RelayOutcome(relay.name, relay.internal, ok=True)

    async def _bring(self, actor_user_id: int | None, relay: Relay, want: _Want) -> None:
        """The ports, then what it chooses from, and where it forwards last: by then it has
        spares to stay on. One that stops choosing is given the name to follow BEFORE it goes
        back to its configured upstream."""
        chooses = relay.internal and want.config.enabled
        forward = self._forward_of(relay, want)
        if not chooses:
            await self._forward_to(actor_user_id, relay, forward, want)
            await self._apply_failover(actor_user_id, await self._relay(relay.id))
            return
        await self._forward_to(actor_user_id, relay, replace(forward, target=target_of(relay)), want)
        await self._apply_failover(actor_user_id, await self._relay(relay.id))
        await self._forward_to(actor_user_id, await self._relay(relay.id), forward, want)

    async def prepare(self, actor_user_id: int | None, relay: Relay) -> None:
        """An external relay about to be the spare (services/fallback.py): where it has to be,
        if it is not there yet. Raises why it cannot be."""
        want = replace(await self._want(), carrying=True)
        block = self._blocked(relay, want)
        if block is not None:
            raise InvalidOperation(block.key, key=block.key, params=block.params)
        if relay.agent is not None:
            await self._forward_to(actor_user_id, relay, self._forward_of(relay, want), want)

    def _wants_change(self, relay: Relay, want: _Want) -> bool:
        """Something is asked of this relay (a relay out of the feature may be blocked in peace)."""
        config = want.config
        return want.carrying if relay.external else config.enabled or config.proxy or config.backup

    async def _forward_to(self, actor_user_id: int | None, relay: Relay, forward: Forward, want: _Want) -> None:
        """The relay's forward, when it is not that one yet. Another upstream is checked before
        and after: an external relay ends on main itself, an internal one keeps its traffic
        where it is."""
        if same_forward(relay, forward):
            return
        moves = forward.target != target_of(relay)
        if moves and forward.target == want.origin:
            if want.main is None or not await self.fallback.resolves_to(forward.target, want.main):
                raise InvalidOperation("origin не указывает на main", key="rf_err_origin_not_main",
                                       params={"name": forward.target, "main": want.main or "—"})
            if relay.internal:
                await self._pin(actor_user_id, relay, want)
        before = self.fallback.proxy_snapshot()
        reply = await self._change(actor_user_id, relay, forward)
        live = str(reply.get("live_target") or "")
        if moves and relay.external and live != want.main:
            # Not main: with this relay as the spare that is a loop, or a second relay on the way.
            agent = relay.agent
            assert agent is not None
            await self._change(actor_user_id, relay, replace(forward, target=agent.target_host), undo=True)
            raise InvalidOperation("relay форвардит не на main", key="rf_err_relay_not_on_main",
                                   params={"name": relay.name, "ip": live or "—", "main": want.main or "—"})
        await self.fallback.refresh_state()
        await self.fallback.note_proxy_change(before)

    async def _change(self, actor_user_id: int | None, relay: Relay, forward: Forward, *, undo: bool = False) -> Mapping[str, Any]:
        reply = await self.relays.change_forward(
            actor_user_id, relay.id, target_host=forward.target, tcp=format_ports(forward.tcp), udp=format_ports(forward.udp),
            optional=forward.optional, system=actor_user_id is None, undo=undo,
        )
        return reply.payload

    async def _pin(self, actor_user_id: int | None, relay: Relay, want: _Want) -> None:
        """An internal relay whose upstream is about to be the origin. When its present upstream
        — a name of the failover set — points at a spare now, the relay is told to call that
        upstream by the spare's own name first: without it the change of the name alone would
        move its traffic to main, which may be dead."""
        payload = (await self.relays.system_status(relay.id)).payload
        live, state = str(payload.get("live_target") or ""), failover_state(_report_of(payload))
        if live == want.main or (state is not None and not state.on_main):
            return
        assert relay.agent is not None
        if agent_older_than(relay.agent, AGENT_PIN):
            raise InvalidOperation("агент relay устарел", key="rf_block_old_agent", params={
                "name": relay.name, "have": relay.agent.agent_version or "?", "need": AGENT_PIN})
        relays = await self.relays_repo.list_all()
        spare = None
        for external in relays:
            if external.external and live and await self.fallback.spare_ipv4(external) == live:
                spare = external
        if spare is None:
            raise InvalidOperation("relay форвардит на неизвестный адрес", key="rf_err_relay_not_on_main",
                                   params={"name": relay.name, "ip": live or "—", "main": want.main or "—"})
        await self.relays.failover_pin(actor_user_id, relay.id, upstream_id(spare, relays))

    async def set_origin(self, actor_user_id: int, name: str, *, on_stage: OnStage = nobody) -> Origin:
        """The origin (:meth:`services.fallback.FallbackService.prepare_origin`), then the relays
        that forward to it, in the background."""
        origin = await self.fallback.prepare_origin(actor_user_id, name, on_stage=on_stage)
        self._failed.clear()
        self.sync_in_background()
        return origin

    async def _apply_failover(self, actor_user_id: int | None, relay: Relay) -> None:
        report = failover_report(relay)
        if relay.internal and self.config.enabled:
            wanted = await self.config_for(relay)
            if report is None or not wanted.matches(report):
                await self.relays.failover_set(actor_user_id, relay.id, wanted)
        elif report is not None and report.get("enabled") is True:
            await self.relays.failover_off(actor_user_id, relay.id)

    async def config_for(self, relay: Relay) -> FailoverConfig:
        """What an internal relay is told: the thresholds and the external relays, by
        priority, each by its own name — by its address when the fallback mode moves that name."""
        config = self.config
        moved = {n.name for n in await self.fallback.repo.list_names()}
        relays = await self.relays_repo.list_all()
        upstreams: list[tuple[str, str]] = []
        for external in self._external(relays, config):
            host: str | None = external.host.lower()
            if external.host.lower() in moved:
                host = relay_ipv4(external)
            if host and external.id != relay.id:
                upstreams.append((upstream_id(external, relays), host))
        return FailoverConfig(sni=self.settings.xray_sni, port=self.settings.xray_public_port, fails=config.fails, window=config.window,
                              interval=config.interval, back=config.back, upstreams=tuple(upstreams[:MAX_UPSTREAMS]))

    async def differs(self, relay: Relay) -> bool:
        """The relay's last status is not what the settings want."""
        agent = relay.agent
        if agent is None or agent_uninstalled(agent) or relay.location is None or not relay.enabled:
            return False
        report, want = failover_report(relay), await self._want()
        if report is None and not self._wants_change(relay, want):
            return False  # an old agent nothing is asked of
        if self._blocked(relay, want) is not None:
            return False  # the screen names it; the update of the agent comes first
        forward = self._forward_of(relay, want)
        if not same_forward(relay, forward) and not self._waits_for_agent(relay, forward, want):
            return True
        if relay.internal and want.config.enabled:
            return report is not None and not (await self.config_for(relay)).matches(report)
        return report is not None and report.get("enabled") is True

    @staticmethod
    def _waits_for_agent(relay: Relay, forward: Forward, want: _Want) -> bool:
        """Only the upstream's name is left to change, and this relay's agent cannot do that
        without moving the traffic (:meth:`_pin`): after its update."""
        assert relay.agent is not None
        if not relay.internal or not agent_older_than(relay.agent, AGENT_PIN):
            return False
        state = failover_state(failover_report(relay))
        on_main = path_of(relay, relays=(), main_ipv4=want.main).to_main
        return same_forward(relay, replace(forward, target=target_of(relay))) and not on_main and (state is None or state.on_main)

    async def relay_status(self, relay: Relay, payload: Mapping[str, Any]) -> None:
        """A kept status (a listener of services/relays.py): a relay that is not where the
        settings want it is brought there, in the background."""
        current = await self.relays_repo.get_by_id(relay.id)
        if current is None:
            return
        failed = self._failed.get(relay.id)
        if self._held or (failed is not None and self._monotonic() - failed < SYNC_BACKOFF_SECONDS):
            return
        if await self.differs(current):
            self.sync_in_background()

    @property
    def moving_proxies(self) -> bool:
        """«SOCKS5 через relay» is being switched on."""
        return self._held

    @property
    def syncing(self) -> bool:
        """The relays that differ from the settings are being brought there."""
        return self._sync_task is not None and not self._sync_task.done()

    def sync_in_background(self) -> asyncio.Task[None]:
        """Every relay that differs, one after another; one pass at a time."""
        task = self._sync_task
        if task is None or task.done():
            task = asyncio.create_task(self._sync(), name="relay-failover-sync")
            self._sync_task = task
        return task

    async def _sync(self) -> None:
        try:
            for relay in await self.relays_repo.list_all():
                if self._held or await self.fallback.repo.get_setting(META_DOMAIN_JOURNAL):
                    return  # a domain change moves the origin and the relays itself
                failed = self._failed.get(relay.id)
                if failed is not None and self._monotonic() - failed < SYNC_BACKOFF_SECONDS:
                    continue
                if not await self.differs(relay):
                    continue
                outcome = await self._apply(None, relay)
                if outcome.ok and await self.differs(await self._relay(relay.id)):
                    # It took the change and still reports something else: not every pass.
                    logger.warning("Relay %s: still not as asked after its failover setup", relay.name)
                    self._failed[relay.id] = self._monotonic()
            await self.refresh()
            # The way to the relays in Russia is there before main is cut off, not after.
            await self.relays.sync_jumps_quietly()
        except Exception:
            logger.warning("Relay failover: the background sync failed", exc_info=True)

    async def subscription_leaves(self) -> None:
        """Before the subscription is switched off (services/subscription_switch.py): its port is
        an optional one on every relay, or a relay would take main for dead as soon as it closes.
        It is forwarded until the bot is back with the subscription off. A relay that does not
        answer now is told by the bot's own sync."""
        self._sub_leaves = self._monotonic() + SUB_LEAVES_SECONDS
        self._failed.clear()
        for _ in range(2):  # a pass that was under way may be past a relay already
            await asyncio.wait({self.sync_in_background()}, timeout=SUB_LEAVES_WAIT)

    async def shutdown(self) -> None:
        task, self._sync_task = self._sync_task, None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def return_main(self, actor_user_id: int, relay_id: int) -> Relay:
        """«↩️ Вернуть на основной»: the relay probes main first and refuses a dead one."""
        await self.relays.failover_return(actor_user_id, relay_id)
        return await self._relay(relay_id)

    # ── the proxies through an internal relay ─────────────────────────────────

    async def proxy_candidate(self, actor_user_id: int) -> str:
        """The name the proxies would get: the one they have, else the first free one."""
        await self.users.require_superadmin(actor_user_id)
        return (await self._pick_proxy_name())[0]

    async def _pick_proxy_name(self) -> tuple[str, bool]:
        """(name, whether the bot already keeps it)."""
        known = await self._proxy_name()
        if known is not None:
            return known.name, True
        base = (self.settings.hysteria2_sni or self.settings.xray_public_host or "").strip().lower()
        if not valid_dns_name(base):
            raise InvalidOperation("нет домена", key="rf_err_no_domain")
        zone = (await self.dns.zone(base)).name
        taken = {n.name for n in await self.fallback.repo.list_names()} | {r.name for r in await self.dns.owned()}
        taken |= {r.host.lower() for r in await self.relays_repo.list_all()}
        for label in PROXY_LABELS:
            name = f"{label}.{zone}"
            if name in taken or await self.dns.records(name, "A"):
                continue
            return name, False
        raise InvalidOperation("имена заняты", key="rf_err_proxy_names_taken",
                               params={"names": ", ".join(f"{label}.{zone}" for label in PROXY_LABELS)})

    async def proxy_on(self, actor_user_id: int, *, on_progress: Progress = _no_progress) -> str:
        """SOCKS5 through an internal relay: the port on the relays → the relay reaches it
        → the name → the public resolvers see it → only then the links change. Any step that
        fails leaves the links as they were. Returns the name."""
        await self.users.require_superadmin(actor_user_id)
        if self._held:
            raise InvalidOperation("уже выполняется", key="rf_err_busy")
        self._held = True
        try:
            if self._sync_task is not None:
                await asyncio.gather(self._sync_task, return_exceptions=True)
            return await self._proxy_on(actor_user_id, on_progress)
        finally:
            # The other internal relays get the port — or, after a failed step, this one loses it
            # again: by the bot's own sync.
            self._held = False
            self.sync_in_background()

    async def _proxy_on(self, actor_user_id: int, on_progress: Progress) -> str:
        port = await self._proxy_port()
        if port is None:
            raise InvalidOperation("SOCKS5 выключен", key="rf_err_no_socks")
        relays = self._internal(await self.relays_repo.list_all())
        want = await self._want()
        want = replace(want, config=replace(want.config, proxy=True))
        relay = next((r for r in relays if r.agent is not None and self._blocked(r, want) is None and relay_ipv4(r)), None)
        if relay is None:
            block = next((b for b in (self._blocked(r, want) for r in relays) if b is not None), None)
            if block is not None:
                raise InvalidOperation(block.key, key=block.key, params=block.params)
            raise InvalidOperation("нет внутреннего relay", key="rf_err_no_internal")
        address = relay_ipv4(relay)
        assert address is not None and relay.agent is not None
        name, known = await self._pick_proxy_name()
        await on_progress("ports", "run")
        if want.carrying:
            # The relay may be on one of them: they have the port before its check asks for it.
            for external in self._external(await self.relays_repo.list_all(), want.config):
                if external.agent is not None and self._blocked(external, want) is None:
                    await self._ports(actor_user_id, external, want)
        payload = await self._ports(actor_user_id, relay, want)
        live = str(payload.get("live_target") or "")
        if not port_reached(payload, live, port):
            raise InvalidOperation("SOCKS5 не отвечает relay", key="rf_err_socks_unreachable",
                                   params={"name": relay.name, "target": live or "—", "port": port})
        await on_progress("ports", "ok")
        await on_progress("dns", "run")
        allowed = {a for r in relays if (a := relay_ipv4(r))} | {await self.fallback.main_ipv4() or address}
        await self.dns.write_a(name, address, allowed=allowed if known else {address})
        await self.relays_repo.put_name(name, kind="proxy", home_relay_id=relay.id, relay_id=relay.id, ipv4=address,
                                        now=self.clock.now(), created_by=actor_user_id)
        if not await self.fallback.resolves_to(name, address):
            raise InvalidOperation("имя ещё не видно", key="rf_err_name_not_resolving", params={"name": name, "ip": address})
        await on_progress("dns", "ok")
        await on_progress("links", "run")
        before = self.fallback.proxy_snapshot()
        await self._update(actor_user_id, "relay_failover_proxy_on", proxy=True)
        await self.fallback.note_proxy_change(before)
        await on_progress("links", "ok")
        return name

    async def _ports(self, actor_user_id: int | None, relay: Relay, want: _Want) -> Mapping[str, Any]:
        """The relay's ports for *want*, then its status: ``apply`` answers without the
        relay's own check, and the check is what says whether the port got through."""
        await self._forward_to(actor_user_id, relay, replace(self._forward_of(relay, want), target=target_of(relay)), want)
        return (await self.relays.system_status(relay.id)).payload

    async def proxy_off(self, actor_user_id: int) -> None:
        """The links back on the main server. The name stays and points at main too, so a
        link handed out with it keeps working; the relays drop the port by the bot's sync."""
        await self.users.require_superadmin(actor_user_id)
        name, main = await self._proxy_name(), await self.fallback.main_ipv4()
        if name is not None and main is not None:
            allowed = {a for r in await self.relays_repo.list_all() if (a := relay_ipv4(r))} | {main, name.ipv4 or main}
            await self.dns.write_a(name.name, main, allowed=allowed)
            await self.relays_repo.put_name(name.name, kind="proxy", home_relay_id=None, relay_id=None, ipv4=main,
                                            now=self.clock.now())
        before = self.fallback.proxy_snapshot()
        await self._update(actor_user_id, "relay_failover_proxy_off", proxy=False)
        await self.fallback.note_proxy_change(before)
        self.sync_in_background()

    async def keep_names(self) -> None:
        """Every name on the address its relay has NOW (main's for the proxies' name while
        the relays do not carry them): an address change of either reaches the names."""
        for row in await self.relays_repo.list_names():
            relay = await self.relays_repo.get_by_id(row.relay_id) if row.relay_id is not None else None
            wanted = relay_ipv4(relay) if relay is not None else await self.fallback.main_ipv4()
            if wanted is None or row.ipv4 == wanted:
                continue
            try:
                async with self._lock:
                    await self.dns.write_a(row.name, wanted, allowed={wanted, row.ipv4 or wanted})
                    await self.relays_repo.put_name(row.name, kind=row.kind, home_relay_id=row.home_relay_id,
                                                    relay_id=row.relay_id, ipv4=wanted, now=self.clock.now())
            except ServiceError as exc:
                await self.relays_repo.name_error(row.name, str(exc))
                logger.warning("Relay names: %s was not moved to its relay's new address: %s", row.name, exc)
                continue
            await self._audit(None, "relay_name_followed", {"name": row.name, "before": row.ipv4, "after": wanted},
                              relay_id=row.relay_id)

    # ── a dead internal relay's names ─────────────────────────────────────────

    async def names_of(self, relay: Relay) -> list[tuple[str, str]]:
        """(name, kind) of what the bot can move away from this relay: the names that point
        there, and the relay's own host when that is a DNS name the bot did not move yet."""
        kept = await self.relays_repo.list_names()
        found = [(n.name, n.kind) for n in kept if n.relay_id == relay.id]
        host = relay.host.lower()
        if valid_dns_name(host) and not host_is_ipv4(host) and host not in {n.name for n in kept}:
            found.append((host, "host"))
        return found

    async def move_names(
        self, relay: Relay, target: Relay, *, again: bool = False,
    ) -> tuple[list[str], list[tuple[str, str]]]:
        """Every name of the dead *relay* to *target*. (moved, [(name, why not)]). *again*:
        the ones an earlier try did not move — in the audit only when some did now."""
        moved: list[str] = []
        failed: list[tuple[str, str]] = []
        old, new = relay_ipv4(relay), relay_ipv4(target)
        async with self._lock:
            known = {n.name: n for n in await self.relays_repo.list_names()}
            for name, kind in await self.names_of(relay):
                if new is None:
                    failed.append((name, f"{target.name}: ?"))
                    continue
                row = known.get(name)
                # The address the record holds now: what the bot wrote, else the relay's own.
                # Not known (a relay named by DNS only) — asked from Cloudflare by the write.
                source = {a for a in (old, row.ipv4 if row is not None else None, new) if a}
                try:
                    if kind == "host" and row is None and old is None:
                        source |= {r.content for r in await self.dns.records(name, "A")}
                    await self.dns.write_a(name, new, allowed=source)
                except ServiceError as exc:
                    failed.append((name, str(exc)[:200]))
                    if row is not None:
                        await self.relays_repo.name_error(name, str(exc))
                    continue
                home = relay.id if row is None else row.home_relay_id
                await self.relays_repo.put_name(name, kind=kind, home_relay_id=home, relay_id=target.id, ipv4=new,
                                                now=self.clock.now())
                moved.append(name)
        if moved or not again:
            await self._audit(None, "relay_names_moved",
                              {"from": relay.name, "to": target.name, "names": moved, "failed": [n for n, _ in failed]},
                              relay_id=relay.id)
        await self.refresh()
        return moved, failed

    async def return_names(self, actor_user_id: int, relay_id: int) -> tuple[list[str], list[tuple[str, str]]]:
        """«↩️ Вернуть имена»: everything whose home is this relay points at it again."""
        await self.users.require_superadmin(actor_user_id)
        relay = await self._relay(relay_id)
        address = relay_ipv4(relay)
        if address is None:
            raise InvalidOperation("адрес relay неизвестен", key="rf_err_no_ipv4", params={"name": relay.name})
        moved: list[str] = []
        failed: list[tuple[str, str]] = []
        async with self._lock:
            for row in await self.relays_repo.list_names():
                if row.home_relay_id != relay.id or not row.moved:
                    continue
                try:
                    await self.dns.write_a(row.name, address, allowed={address, row.ipv4 or address})
                except ServiceError as exc:
                    failed.append((row.name, str(exc)[:200]))
                    await self.relays_repo.name_error(row.name, str(exc))
                    continue
                if row.kind == "host":
                    # The relay's own name is only listed while the bot holds it elsewhere.
                    await self.relays_repo.drop_name(row.name)
                else:
                    await self.relays_repo.put_name(row.name, kind=row.kind, home_relay_id=relay.id, relay_id=relay.id,
                                                    ipv4=address, now=self.clock.now())
                moved.append(row.name)
        await self._audit(actor_user_id, "relay_names_returned",
                          {"name": relay.name, "names": moved, "failed": [n for n, _ in failed]}, relay_id=relay.id)
        await self.refresh()
        return moved, failed

    async def _audit(self, actor_user_id: int | None, action: str, details: dict[str, object], *,
                     relay_id: int | None = None) -> None:
        await self.audit.write_best_effort(actor_user_id=actor_user_id, action=action, entity_type=AuditEntityType.RELAY,
                                           entity_id=relay_id, details=details)


def target_of(relay: Relay) -> str:
    """The name the relay forwards to, by its last status (else what it was last told)."""
    agent = relay.agent
    assert agent is not None
    raw = (agent.last_status or {}).get("target_host")
    return (raw if isinstance(raw, str) and raw else agent.target_host).lower().rstrip(".")


def same_forward(relay: Relay, forward: Forward) -> bool:
    return (target_of(relay) == forward.target and (set(forward.tcp), set(forward.udp)) == forwarded(relay)
            and set(forward.optional) == set(optional_ports(relay)) & set(forward.tcp))


def _report_of(payload: Mapping[str, Any]) -> Mapping[str, Any] | None:
    raw = payload.get("failover")
    return raw if isinstance(raw, Mapping) else None


def forwarded(relay: Relay) -> tuple[set[int], set[int]]:
    """(TCP, UDP) the relay forwards by its last status. A set it does not name — an old
    agent, a default of its .env — is the one it was last told: that column says what the bot
    asked for, not what a restored or reconfigured relay has."""
    agent = relay.agent
    assert agent is not None

    def ports(key: str, told: Iterable[int]) -> set[int]:
        raw = (agent.last_status or {}).get(key)
        return {p for p in raw if type(p) is int} if isinstance(raw, list) and raw else set(told)

    return ports("tcp", agent.tcp_ports), ports("udp", agent.udp_ports)


def optional_ports(relay: Relay) -> tuple[int, ...]:
    """The relay's optional TCP ports by its last status (agent 15+)."""
    raw = (relay.agent.last_status or {}).get("optional_tcp") if relay.agent is not None else None
    return tuple(p for p in raw if type(p) is int) if isinstance(raw, list) else ()


def _diff(one: FailoverSettings, other: FailoverSettings) -> dict[str, object]:
    """The fields of *one* that differ from *other* (the audit)."""
    left, right = asdict(one), asdict(other)
    return {key: list(value) if isinstance(value, tuple) else value for key, value in left.items() if value != right[key]}


ROLE_ICONS = {RELAY_INTERNAL: "🏠", RELAY_EXTERNAL: "🌍", None: "❔"}
