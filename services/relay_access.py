"""«Проверка доступа»: which of the own servers reaches an SSH address, and what that says
(docs/relay.md «Which server reaches a relay»).

The main server opens a TCP connection to the address and waits for the first words of an SSH
server; the relays do the same by their agent's ``tcp-probe`` (agent 23). Nothing is sent to
the address and nothing is changed. :func:`verdict` is a pure function of what they said:

* ``direct``   the main server reaches it;
* ``through``  only a relay abroad does: the bot goes through it;
* ``ru_only``  only relays the bot cannot go through do;
* ``mute``     the port opens, SSH says nothing or is cut off;
* ``refused``  the server is there, SSH is not on this port;
* ``gone``     nobody reaches it, and the own servers do reach each other;
* ``alone``    nobody reaches it, and nothing shows that the own servers reach anybody;
* ``dns``      the name leads nowhere.

Timeouts prove no block: the texts say «похоже», and what is known of the own servers comes from
the checks that run anyway (services/relay_failover.py, services/relay_failover_monitor.py,
services/relay_health.py).
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from adapters import tcp_probe as tcp
from adapters.ip_asn import lookup_country
from adapters.tcp_probe import TcpAnswer
from models.dto import Relay
from services.errors import ServiceError
from services.fallback_auto import REPORT_SECONDS, relay_cut
from services.relay_failover import MAIN, failover_report, failover_state, upstream_id
from services.relay_failover_monitor import CHECK_SECONDS, RuReport
from services.relay_health import LEVEL_OK, ProbeResult
from services.relays import DEFAULT_SSH_PORT, RelayService, resolve_ipv4, routable
from services.users import UserService
from utils.stages import OnStage, nobody

logger = logging.getLogger(__name__)

# The main server among the relays' ids.
MAIN_ID = 0
# How many relays are asked, how many at once: each question is an ssh session of this host.
MAX_ASKED = 6
# The addresses of one name that are looked at: what an agent takes in one `tcp-probe`.
MAX_ADDRESSES = 4
# «Проверка из РФ» is made every CHECK_SECONDS; one older than that is no evidence of now.
RU_REPORT_SECONDS = CHECK_SECONDS + 300
ASK_AT_ONCE = 3

# What a server said of the address…
OK, MUTE, CUT, OTHER_PROGRAM = "ok", "mute", "cut", "not_ssh"
REFUSED, TIMEOUT, NO_ROUTE, FAILED = "refused", "timeout", "no_route", "failed"
# …or why it said nothing: it did not answer the bot itself, its agent is too old, or busy.
SILENT, OLD, BUSY = "silent", "old", "busy"
UNSAID = frozenset({SILENT, OLD, BUSY})
ANSWERS = (OK, MUTE, CUT, OTHER_PROGRAM, REFUSED, TIMEOUT, NO_ROUTE, FAILED, SILENT, OLD, BUSY)

DIRECT, THROUGH, RU_ONLY, MUTE_PORT, WRONG_PORT, GONE, ALONE, DNS = (
    "direct", "through", "ru_only", "mute", "refused", "gone", "alone", "dns")
VERDICTS = (DIRECT, THROUGH, RU_ONLY, MUTE_PORT, WRONG_PORT, GONE, ALONE, DNS)

# How an own server is, by the checks that ran before.
WORKS, CUT_OFF, DOWN, UNKNOWN = "works", "cut_off", "down", "unknown"


@dataclass(frozen=True, slots=True)
class Look:
    """What one own server says of the address."""

    server: int   # the relay's id, or MAIN_ID
    name: str
    answer: str
    ms: int = 0
    abroad: bool | None = True   # None: the admin has not said where it stands
    # The bot can go to the address through it.
    hop: bool = False
    # Whether Russia reaches it, by the last word of the relays there (None: nobody looked).
    from_ru: bool | None = None
    state: str = UNKNOWN
    # The address of the name it says it of.
    ip: str = ""


@dataclass(frozen=True, slots=True)
class AccessReport:
    host: str
    port: int
    kind: str
    ip: str = ""
    looks: tuple[Look, ...] = ()
    # The relay to go through (``through``).
    hop: Look | None = None
    # The address stands in Russia, by the GeoIP base (None: not known).
    russian: bool | None = None
    # SSH answers there instead (``refused``).
    other_port: int = 0
    # The name leads to more than one address.
    several: bool = False

    @property
    def way(self) -> int | None:
        """HostKeyProbe.via: 0 — directly, a relay's id — through it, None — nobody gets there."""
        return {DIRECT: MAIN_ID, THROUGH: self.hop.server if self.hop is not None else None}.get(self.kind)

    @property
    def target(self) -> str:
        """What to connect to: the address that answered, when the name alone could lead elsewhere:
        it has several, or a relay looks it up instead of this server."""
        return self.ip if self.ip and (self.several or self.way) else self.host


def answer_of(found: TcpAnswer) -> str:
    if found.banner:
        return OK
    if found.open:
        return {tcp.TIMEOUT: MUTE, tcp.RESET: CUT}.get(found.error, OTHER_PROGRAM)
    return {tcp.TIMEOUT: TIMEOUT, tcp.REFUSED: REFUSED, tcp.NO_ROUTE: NO_ROUTE, tcp.RESET: CUT}.get(found.error, FAILED)


def best(answers: Sequence[tuple[str, int]]) -> int:
    """Which of a name's addresses to go by: the one where SSH answers, then one that says anything."""
    return min(range(len(answers)), key=lambda i: 0 if answers[i][0] == OK else 2 if answers[i][0] in (TIMEOUT, *UNSAID) else 1)


def answer_of_agent(row: object) -> tuple[str, int]:
    """One target of the agent's answer: it comes from another host."""
    if not isinstance(row, Mapping):
        return SILENT, 0
    ms = row.get("ms")
    return (answer_of(TcpAnswer(open=row.get("tcp") is True, banner=row.get("banner") is True, error=str(row.get("error") or ""))),
            min(ms, 60_000) if type(ms) is int and ms >= 0 else 0)


def linked(looks: Sequence[Look]) -> bool:
    """Something shows that the own servers reach each other, the ones in Russia included: then
    the silence is the address's own."""
    relays = [look for look in looks if look.server != MAIN_ID]
    inside = [look for look in relays if look.abroad is False]
    if inside:
        return any(look.answer not in UNSAID for look in inside) or any(look.from_ru for look in looks)
    return any(look.answer not in UNSAID for look in relays)


def verdict(looks: Sequence[Look]) -> tuple[str, Look | None]:
    """(what to say, the relay to go through). *looks* come in the order the bot tries relays."""
    good = [look for look in looks if look.answer == OK]
    if any(look.server == MAIN_ID for look in good):
        return DIRECT, None
    hop = next((look for look in good if look.hop), None)
    if hop is not None:
        return THROUGH, hop
    if good:
        return RU_ONLY, None
    answers = {look.answer for look in looks}
    if answers & {MUTE, CUT}:
        return MUTE_PORT, None
    if answers & {REFUSED, OTHER_PROGRAM}:
        return WRONG_PORT, None
    return (GONE if linked(looks) else ALONE), None


def state_of(probe: ProbeResult | None) -> str:
    if probe is None:
        return UNKNOWN
    if relay_cut(probe):
        return CUT_OFF
    return WORKS if probe.level == LEVEL_OK else DOWN


def seen_from_russia(server: Relay | None, relays: Sequence[Relay], report: RuReport | None, *, now: float) -> bool | None:
    """Whether Russia reaches this server (None: the main one), by what is known already: the
    relays there that choose their upstream, and «Проверка из РФ» for the main server."""
    name = MAIN if server is None else upstream_id(server, relays)
    seen: list[bool] = []
    for relay in relays:
        state = failover_state(failover_report(relay)) if relay.internal else None
        if state is None or state.at is None or not 0 <= now - state.at <= REPORT_SECONDS:
            continue
        alive = state.alive(name)
        if alive is not None:
            seen.append(alive)
    if server is None and report is not None and 0 <= now - report.at <= RU_REPORT_SECONDS:
        seen += [check.ok for check in report.checks if check.key == "direct"]
    return any(seen) if seen else None


class _Health(Protocol):
    def last_probe(self, relay_id: int) -> ProbeResult | None: ...


Probe = Callable[[str, int], Awaitable[TcpAnswer]]


class RelayAccess:
    def __init__(
        self,
        *,
        relays: RelayService,
        users: UserService,
        health: _Health,
        ssh_port: int,
        ru_report: Callable[[], RuReport | None] = lambda: None,
        probe: Probe = tcp.tcp_probe,
        resolve: Callable[[str], Awaitable[list[str]]] = resolve_ipv4,
        country: Callable[[str], str | None] = lookup_country,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.relays = relays
        self.users = users
        self.health = health
        # Where SSH listens on the own servers when it is not 22 (`SSH_PORT`).
        self.ssh_port = ssh_port
        self.ru_report = ru_report
        self._probe = probe
        self._resolve = resolve
        self._country = country
        self._clock = clock

    async def who_reaches(
        self, actor_user_id: int, host: str, port: int, *, relay_id: int | None = None, everybody: bool = False,
        on_stage: OnStage = nobody,
    ) -> AccessReport:
        """Who reaches *host*:*port*. *relay_id*: the relay that stands there (it is not asked about
        itself). The main server first; the relays when it does not get there, or *everybody*.
        Stages: ``main``, ``relays``."""
        await self.users.require_superadmin(actor_user_id)
        on_stage("main")
        found = await self._resolve(host)
        if not found:
            return AccessReport(host, port, DNS)
        addresses = found[:MAX_ADDRESSES]
        seen = [(answer_of(one), one.ms) for one in await asyncio.gather(*(self._probe(ip, port) for ip in addresses))]
        relays = [r for r in await self.relays.managed_relays() if r.id != relay_id]
        looks = [Look(MAIN_ID, "main", *seen[best(seen)], ip=addresses[best(seen)],
                      from_ru=seen_from_russia(None, relays, self.ru_report(), now=self._clock()))]
        if (everybody or looks[0].answer != OK) and (public := [ip for ip in addresses if routable(ip)]):
            on_stage("relays")
            looks += await self._ask_all(relays, relay_id, public, port)
        kind, hop = verdict(looks)
        # The address to go by is the one that answered to the server the bot goes through.
        ip = hop.ip if hop is not None else next((look.ip for look in looks if look.answer == OK), looks[0].ip)
        # The base of the addresses is read anew when it has changed: seconds of work.
        country = await asyncio.to_thread(self._country, ip)
        return AccessReport(host, port, kind, ip, tuple(looks), hop, None if country is None else country.upper() == "RU",
                            await self._other_port(looks, port) if kind == WRONG_PORT else 0, len(found) > 1)

    async def _ask_all(self, relays: Sequence[Relay], relay_id: int | None, addresses: Sequence[str], port: int) -> list[Look]:
        """Abroad first, in the order the bot goes through them, then those in Russia: each side
        gets its half of :data:`MAX_ASKED` while the other one needs its own."""
        hops = [r for r in await self.relays.jump_hosts() if r.id != relay_id]
        ids = {r.id for r in hops}
        inside = [r for r in relays if r.internal and r.id not in ids]
        half = MAX_ASKED // 2
        first = hops[:max(half, MAX_ASKED - len(inside))] + inside[:max(half, MAX_ASKED - len(hops))]
        taken = {r.id for r in first}
        chosen = (first + [r for r in [*hops, *relays] if r.id not in taken])[:MAX_ASKED]
        gate = asyncio.Semaphore(ASK_AT_ONCE)

        async def ask(relay: Relay) -> Look:
            async with gate:
                answers = await self._ask(relay.id, [f"{ip}:{port}" for ip in addresses])
            answer, ms = answers[best(answers)]
            return Look(
                relay.id, relay.name, answer, ms, abroad=True if relay.external else False if relay.internal else None, hop=relay.id in ids,
                from_ru=None if relay.internal else seen_from_russia(relay, relays, None, now=self._clock()),
                state=state_of(self.health.last_probe(relay.id)), ip=addresses[best(answers)],
            )

        return list(await asyncio.gather(*(ask(relay) for relay in chosen)))

    async def _ask(self, relay_id: int, targets: Sequence[str]) -> list[tuple[str, int]]:
        found: Mapping[str, Any] | None
        try:
            found = await self.relays.tcp_probe_from(relay_id, targets)
        except ServiceError as exc:
            logger.info("Relay %s was not asked for %s: %s", relay_id, targets[0], exc)
            return [(OLD if exc.key == "relay_agent_outdated" else SILENT, 0)] * len(targets)
        if found is None:
            return [(BUSY, 0)] * len(targets)
        return [answer_of_agent(found.get(target)) for target in targets]

    async def _other_port(self, looks: Sequence[Look], port: int) -> int:
        """The port SSH answers on instead of the one that refuses: 22 and the own servers' one
        are tried, from a server that saw the refusal."""
        ports = [other for other in dict.fromkeys((DEFAULT_SSH_PORT, self.ssh_port)) if other != port]
        asked, ip = next((look.server, look.ip) for look in looks if look.answer in (REFUSED, OTHER_PROGRAM))
        if asked == MAIN_ID:
            answers = [answer_of(await self._probe(ip, other)) for other in ports]
        else:
            answers = [answer for answer, _ in await self._ask(asked, [f"{ip}:{other}" for other in ports])] if ports else []
        return next((other for other, answer in zip(ports, answers, strict=True) if answer == OK), 0)
