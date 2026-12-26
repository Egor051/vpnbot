"""«🌐 Смена IP» — the main server's address seen from the bot (docs/ip-change.md).

WHY. The hoster may move the main server to another IPv4. Everything that names the old
address then points at nothing: links whose host is the address (XRAY_PUBLIC_HOST /
HYSTERIA2_HOST in .env), the A records the bot owns (the relays' origin, the first
setup's domain), the names of the failover set while they point at main, the WARP
anti-loop route through the old gateway. Three pieces, all here:

THE DRIFT DETECTOR (:meth:`IpChangeService.check`; startup and every
IP_DRIFT_CHECK_INTERVAL seconds). The address the bot EXPECTS is in the database
(``schema_meta`` ``ip_expected_ipv4``): the first check stores it — the
``failover_main_ipv4`` override, else XRAY_PUBLIC_HOST / HYSTERIA2_HOST when an IPv4 (what
the fallback mode calls main's address), else what the host has. Every check compares it
with two signals: the IPv4 on the WAN interface (the device of the default route; `ip`,
no privilege) and the egress (adapters/egress_ip.py). A drift — the expected address is
not on the interface (a NAT: is not the egress) — alerts every superadmin ONCE per
(expected, new) pair, with «🌐 Запустить смену IP»: at once when both signals name the
same new address, after a second check otherwise (one odd answer is no move).

THE MODE (``ipchange`` of the setup wizard). The root helper
scripts/wizard/vpn-bot-wizard-ipchange does the host's part (.env, the WARP route) and
ASKS the bot for its part — the wizard's ``ask`` lines (services/wizard.py) — through
:meth:`IpChangeService.tick`, a tick hook of the wizard's monitor. The bot answers into
``<HELPER_STAGING_ROOT>/wizard/<run>.<nonce>.json`` (0600, its RuntimeDirectory):

  plan    what it would change — the owned A records whose content is the old address,
          the failover set's names while they point at it (the mode off), the
          ``failover_main_ipv4`` override — and what nobody here manages (a direct links'
          name outside both, a relay without an agent). Kept in ``ipchange_plan``.
  apply   exactly that plan: each write journaled FIRST in ``ipchange_journal`` (a crash
          between the two leaves nothing unknown), then written through services/dns.py
          (proxied=false, TTL 60, a record that points elsewhere is refused).
  verify  DoH sees the new address; then from OUTSIDE: a relay's agent (an external one first)
          forwards to the new address (``live_target``, after vpn-relay-resolve.timer) and
          its own check reaches XRAY_PUBLIC_PORT there.

When the run ends without success, :meth:`after_finish` (an after-finish hook) writes
every journaled record back; on success the expected address becomes the new one and the
owners of the keys whose links still carry the old address get «📣 Разослать «обновите
ключ»» offered (not sent by itself).

LINKS ON A NAME (:meth:`links_switch`). Links whose host is a name survive an address
change: only its A record moves. The name must be one the bot rewrites (an owned record
or a name of the failover set — the latter also moves to the spare server when main is cut off)
and resolve to main now. The switch changes the host of every direct VLESS/Hysteria2 link
(subscriptions re-render by themselves), so it is its own confirmed step, and the owners
of standalone direct keys — imported with the address — are told at once to re-import.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import ipaddress
import json
import logging
import os
import re
import tempfile
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

import i18n
from adapters.clock import ClockProvider
from adapters.cloudflare_dns import DohAnswer
from config.settings import Settings
from models.dto import FailoverName, OwnedDnsRecord, Relay, WizardRun
from models.enums import AuditEntityType
from repositories.dns_records import DnsRecordsRepository
from repositories.failover import META_DIRECT_HOST_AT, META_MAIN_IPV4, FailoverRepository
from repositories.relays import RelayRepository
from services.audit import AuditService
from services.dns import DnsService
from services.errors import InvalidOperation, ServiceError
from services.fallback import FallbackService, check_reaches
from services.notices import with_ok
from services.relay_failover import main_seen
from services.relay_pairing import valid_dns_name
from services.relays import RelayService, agent_uninstalled
from services.wizard import Ask, WizardError, WizardService
from services.wizard_modes import ipv4_ok
from utils.formatting import code
from utils.redact import redact_text
from utils.stages import OnStage, nobody

logger = logging.getLogger(__name__)

MODE = "ipchange"
META_EXPECTED = "ip_expected_ipv4"
META_EXPECTED_AT = "ip_expected_at"
META_EXPECTED_SOURCE = "ip_expected_source"
META_ALERTED = "ip_drift_alerted"
META_PLAN = "ipchange_plan"
META_JOURNAL = "ipchange_journal"
META_NOTICE = "ipchange_notice"
DIRECT_TYPES = ("xray", "hysteria2")
NAT_NETWORKS = tuple(ipaddress.IPv4Network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10"))
# The outside check: how long a relay may take to re-resolve its upstream (its timer runs
# every 5 minutes) and how often it is asked; how long DoH may lag the write (TTL 60).
RELAY_WAIT_SECONDS = 900.0
RELAY_INTERVAL_SECONDS = 30.0
DOH_WAIT_SECONDS = 120.0
DOH_INTERVAL_SECONDS = 10.0
MAX_RELAYS_ASKED = 3
MAX_KEY_BUTTONS = 5
NOTIFY_DELAY_SECONDS = 0.07
_ANSWER_MAX = 60_000

Doh = Callable[[str], Awaitable[list[DohAnswer]]]
Egress = Callable[[], Awaitable[str | None]]
Notify = Callable[[str, InlineKeyboardMarkup | None], Awaitable[None]]


class MetaStore(Protocol):
    async def get_meta(self, key: str) -> str | None: ...

    async def set_meta(self, key: str, value: str) -> None: ...


class _Users(Protocol):
    async def require_superadmin(self, user_id: int) -> object: ...


class _Shell(Protocol):
    async def run(self, args: Sequence[str], *, timeout: float = ...) -> Any: ...


class IpChangeError(InvalidOperation):
    """A refused «Смена IP» action (``key`` is the i18n message)."""


# ── the address of the host ───────────────────────────────────────────────────


def behind_nat(address: str) -> bool:
    return any(ipaddress.IPv4Address(address) in network for network in NAT_NETWORKS)


@dataclass(frozen=True, slots=True)
class WanFacts:
    """The default route's device, its gateway and the device's global IPv4 addresses."""

    device: str | None
    gateway: str | None
    addresses: tuple[str, ...] = ()

    @property
    def public(self) -> tuple[str, ...]:
        """The addresses that are not behind a NAT (RFC 1918, CGNAT)."""
        return tuple(a for a in self.addresses if not behind_nat(a))


async def read_wan(shell: _Shell) -> WanFacts | None:
    """`ip -4 route show default` and `ip -4 -o addr show dev <it> scope global`."""
    route = await shell.run(["ip", "-4", "route", "show", "default"], timeout=10)
    if getattr(route, "returncode", 1) != 0:
        return None
    device = gateway = None
    for line in (route.stdout or "").splitlines():
        parts = line.split()
        if parts[:1] != ["default"]:
            continue
        if "dev" in parts and parts.index("dev") + 1 < len(parts):
            device = parts[parts.index("dev") + 1]
        if "via" in parts and parts.index("via") + 1 < len(parts):
            gateway = parts[parts.index("via") + 1]
        break
    if device is None:
        return WanFacts(device=None, gateway=None)
    addr = await shell.run(["ip", "-4", "-o", "addr", "show", "dev", device, "scope", "global"], timeout=10)
    if getattr(addr, "returncode", 1) != 0:
        return None
    found: set[str] = set()
    for m in re.finditer(r"\binet\s+([0-9.]+)/", addr.stdout or ""):
        with contextlib.suppress(ValueError):
            found.add(str(ipaddress.IPv4Address(m.group(1))))
    return WanFacts(device=device, gateway=gateway, addresses=tuple(sorted(found)))


@dataclass(frozen=True, slots=True)
class Observation:
    """One look at the host's address against the expected one."""

    expected: str | None
    wan: WanFacts | None
    egress: str | None
    # The address the host has NOW (the new one when *drift*), None when unknown.
    observed: str | None
    drift: bool
    # Both signals name *observed*: the WAN holds it (and not the expected one) and the
    # egress is it. One signal alone waits for a second check before an alert.
    agree: bool = False
    # Why there is no verdict: "no_expected" | "no_signal" | "".
    note: str = ""


def judge(expected: str | None, wan: WanFacts | None, egress: str | None) -> Observation:
    """The verdict of one check (pure: the tests feed it what `ip` and the probe said)."""
    if expected is None:
        return Observation(expected, wan, egress, observed=None, drift=False, note="no_expected")
    public = wan.public if wan is not None else ()
    if public:
        if expected in public:
            return Observation(expected, wan, egress, observed=expected, drift=False)
        observed = egress if egress in public else public[0]
        return Observation(expected, wan, egress, observed=observed, drift=True, agree=egress == observed)
    # Behind a NAT (or the interface unreadable): the egress is the only signal.
    if egress is None:
        return Observation(expected, wan, egress, observed=None, drift=False, note="no_signal")
    if egress == expected:
        return Observation(expected, wan, egress, observed=expected, drift=False)
    return Observation(expected, wan, egress, observed=egress, drift=True)


# ── results ───────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class LinksCandidate:
    """A name direct links may point at: why the bot manages it, what it resolves to."""

    name: str
    in_set: bool
    owned: bool
    resolves: tuple[str, ...]
    # Resolves (for public resolvers) to main — or to a relay of ours abroad.
    ok: bool


@dataclass(frozen=True, slots=True)
class LinksOverview:
    direct_host: str | None
    # The address the links carry now (XRAY_PUBLIC_HOST, else HYSTERIA2_HOST) when no name.
    link_host: str
    candidates: tuple[LinksCandidate, ...]
    standalone_keys: int
    standalone_owners: int


@dataclass(frozen=True, slots=True)
class IpOverview:
    expected: str | None
    expected_at: str | None
    expected_source: str | None
    observation: Observation
    links: str  # "name" | "ip" | "mixed"
    direct_host: str | None
    notice_owners: int
    active: WizardRun | None


@dataclass(frozen=True, slots=True)
class NoticeResult:
    owners: int
    keys: int
    sent: int
    failed: int


@dataclass(slots=True)
class _Journal:
    run: int
    old: str
    new: str
    records: list[dict[str, Any]] = field(default_factory=list)
    names: list[dict[str, Any]] = field(default_factory=list)
    meta: dict[str, str] | None = None

    def empty(self) -> bool:
        return not self.records and not self.names and self.meta is None

    def dump(self) -> str:
        return json.dumps({"run": self.run, "old": self.old, "new": self.new, "records": self.records,
                           "names": self.names, "meta": self.meta}, sort_keys=True)


def _load(raw: str | None) -> dict[str, Any] | None:
    try:
        data = json.loads(raw or "")
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _resolved(answers: Iterable[DohAnswer]) -> tuple[str, ...]:
    return tuple(sorted({a for answer in answers if answer.error is None for a in answer.addresses}))


def _item(level: str, key: str, text: str) -> dict[str, str]:
    return {"level": level, "key": key, "text": text}


class IpChangeService:
    def __init__(
        self,
        *,
        store: MetaStore,
        settings: Settings,
        shell: _Shell,
        egress: Egress,
        failover: FailoverRepository,
        records: DnsRecordsRepository,
        relays_repo: RelayRepository,
        users: _Users,
        audit: AuditService,
        clock: ClockProvider,
        doh: Doh,
        answer_dir: Path,
        fallback: FallbackService | None = None,
        dns: DnsService | None = None,
        relays: RelayService | None = None,
        wizard: WizardService | None = None,
        get_user: Callable[[int], Awaitable[Any]] | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        relay_wait: float = RELAY_WAIT_SECONDS,
        relay_interval: float = RELAY_INTERVAL_SECONDS,
        doh_wait: float = DOH_WAIT_SECONDS,
        doh_interval: float = DOH_INTERVAL_SECONDS,
    ) -> None:
        self.store = store
        self.settings = settings
        self.shell = shell
        self.egress = egress
        self.failover = failover
        self.records = records
        self.relays_repo = relays_repo
        self.users = users
        self.audit = audit
        self.clock = clock
        self.doh = doh
        self.answer_dir = answer_dir
        self.fallback = fallback
        self.dns = dns
        self.relays = relays
        self.wizard = wizard
        self.get_user = get_user
        self.sleep = sleep
        self.monotonic = monotonic
        self.relay_wait = relay_wait
        self.relay_interval = relay_interval
        self.doh_wait = doh_wait
        self.doh_interval = doh_interval
        # Set by the bot (bot/app.py): the superadmins' alert and the users' messages.
        self.notify: Notify | None = None
        self.bot: Bot | None = None
        # (expected, observed) -> consecutive checks that saw it.
        self._streak: tuple[str, int] = ("", 0)
        self._answering: set[str] = set()
        self._tasks: set[asyncio.Task[None]] = set()
        # One «обновите ключ» broadcast at a time (ipchange, REALITY rotation and the domain
        # change all send through send_notice): a second tap is refused, not sent twice.
        self._notice_lock = asyncio.Lock()
        if wizard is not None:
            wizard.register_after_finish(MODE, self.after_finish)
            wizard.add_tick_hook(self.tick)

    # ── the expected address ──────────────────────────────────────────────────

    async def expected(self) -> str | None:
        value = (await self.store.get_meta(META_EXPECTED) or "").strip()
        return value if ipv4_ok(value) else None

    async def _set_expected(self, address: str, source: str) -> None:
        await self.store.set_meta(META_EXPECTED, address)
        await self.store.set_meta(META_EXPECTED_AT, self.clock.now())
        await self.store.set_meta(META_EXPECTED_SOURCE, source)

    def _settings_ipv4(self) -> str | None:
        for value in (self.settings.xray_public_host, self.settings.hysteria2_host):
            text = (value or "").strip()
            if ipv4_ok(text):
                return text
        return None

    async def _seed(self, wan: WanFacts | None, egress: str | None) -> tuple[str, str] | None:
        """What the first check stores: main's address as the fallback mode knows it, else
        what the host has (both signals, or the one there is)."""
        override = (await self.failover.get_setting(META_MAIN_IPV4)).strip()
        if ipv4_ok(override):
            return override, "failover_main_ipv4"
        configured = self._settings_ipv4()
        if configured:
            return configured, "env"
        public = wan.public if wan is not None else ()
        if egress and (not public or egress in public):
            return egress, "observed"
        if public:
            return public[0], "observed"
        return None

    async def public_ipv4(self) -> str | None:
        """Main's public IPv4 for a new A record of the domain (first setup, audit Z05-006).

        What the first check would store (:meth:`_seed`): the address the fallback mode
        knows, XRAY_PUBLIC_HOST / HYSTERIA2_HOST when an IPv4, the egress the WAN interface
        agrees with (the egress alone behind a NAT), the interface's public address. None
        when nothing public is known — the caller falls back to the interface address."""
        try:
            wan = await read_wan(self.shell)
        except Exception as exc:
            logger.info("public IPv4: the WAN could not be read (%s)", type(exc).__name__)
            wan = None
        egress: str | None = None
        if self._settings_ipv4() is None:
            # The configured address wins anyway: no request leaves for nothing.
            try:
                egress = await self.egress()
            except Exception as exc:
                logger.info("public IPv4: the egress probe failed (%s)", type(exc).__name__)
        seeded = await self._seed(wan, egress)
        return seeded[0] if seeded is not None else None

    async def accept_observed(self, actor_user_id: int, address: str) -> None:
        """«✅ Это ожидаемый адрес»: the drift was intended, nothing names the old address."""
        await self.users.require_superadmin(actor_user_id)
        if not ipv4_ok(address):
            raise IpChangeError("не IPv4", key="ipc_err_bad_ipv4", params={"value": address})
        before = await self.expected()
        await self._set_expected(address, f"accepted by {actor_user_id}")
        await self.store.set_meta(META_ALERTED, "")
        await self._audit(actor_user_id, "ip_expected_accepted", None, {"before": before, "after": address})

    # ── the drift detector ────────────────────────────────────────────────────

    async def observe(self) -> Observation:
        try:
            wan = await read_wan(self.shell)
        except Exception as exc:
            logger.info("IP drift: the WAN could not be read (%s)", type(exc).__name__)
            wan = None
        try:
            egress = await self.egress()
        except Exception as exc:
            logger.info("IP drift: the egress probe failed (%s)", type(exc).__name__)
            egress = None
        expected = await self.expected()
        if expected is None:
            seed = await self._seed(wan, egress)
            if seed is not None:
                await self._set_expected(*seed)
                logger.info("IP drift: the expected address is %s (from %s)", seed[0], seed[1])
                expected = seed[0]
        return judge(expected, wan, egress)

    async def check(self) -> Observation | None:
        """One pass of the detector; alerts once per (expected, new). None: skipped — an
        ipchange run is active or owes its report (its end moves the expected address)."""
        if self.wizard is not None and await self.wizard.busy_with(MODE):
            return None
        # A restore moves the host on purpose: its own IP change follows it (services/full_backup.py).
        if self.wizard is not None and (await self.wizard.busy_with("restore") or await self.store.get_meta("restore_chain")):
            return None
        obs = await self.observe()
        if not obs.drift or obs.observed is None or obs.expected is None:
            self._streak = ("", 0)
            if not obs.drift and obs.note == "" and await self.store.get_meta(META_ALERTED):
                await self.store.set_meta(META_ALERTED, "")
            return obs
        key = f"{obs.expected}>{obs.observed}"
        self._streak = (key, self._streak[1] + 1 if self._streak[0] == key else 1)
        if not (obs.agree or self._streak[1] >= 2):
            return obs
        if await self.store.get_meta(META_ALERTED) == key:
            return obs
        logger.warning("IP drift: the main server's address moved %s → %s (wan %s, egress %s)", obs.expected,
                       obs.observed, ",".join(obs.wan.addresses) if obs.wan else "?", obs.egress or "?")
        await self.store.set_meta(META_ALERTED, key)
        await self._audit(None, "ip_drift_detected", None, {
            "expected": obs.expected, "observed": obs.observed, "egress": obs.egress,
            "wan": list(obs.wan.addresses) if obs.wan else None,
        })
        if self.notify is not None:
            await self.notify(drift_alert_text(obs), drift_alert_keyboard(obs.observed))
        return obs

    # ── the screen ────────────────────────────────────────────────────────────

    async def overview(self, actor_user_id: int) -> IpOverview:
        await self.users.require_superadmin(actor_user_id)
        obs = await self.observe()
        direct = await self.failover.direct_host()
        if direct:
            links = "name"
        elif self._settings_ipv4() is not None:
            links = "ip"
        else:
            links = "name" if valid_dns_name((self.settings.xray_public_host or "").lower()) else "ip"
        notice = _load(await self.store.get_meta(META_NOTICE))
        owners = 0
        if notice is not None:
            owners = len({o for o, _k, _t in await self.notice_keys(notice)})
        return IpOverview(
            expected=obs.expected,
            expected_at=await self.store.get_meta(META_EXPECTED_AT),
            expected_source=await self.store.get_meta(META_EXPECTED_SOURCE),
            observation=obs, links=links, direct_host=direct, notice_owners=owners,
            active=await self.wizard.active() if self.wizard is not None else None,
        )

    async def start(
        self, actor_user_id: int, new: str, *, chat_id: int | None = None, message_id: int | None = None
    ) -> WizardRun:
        """A run of the ``ipchange`` mode from the expected address to *new*: its plan first.
        SUPERADMIN; the TOTP is the handler's; the caller holds the wizard's ``exclusive()``."""
        await self.users.require_superadmin(actor_user_id)
        if self.wizard is None:
            raise ServiceError("мастер не подключён", key="wizard_unavailable")
        old = await self.expected() or (await self.fallback.main_ipv4() if self.fallback is not None else None)
        if not old:
            raise IpChangeError("старый адрес неизвестен", key="ipc_err_no_old")
        new = (new or "").strip()
        if not ipv4_ok(new):
            raise IpChangeError("не IPv4", key="ipc_err_bad_ipv4", params={"value": new})
        if new == old:
            raise IpChangeError("тот же адрес", key="ipc_err_same", params={"value": new})
        return await self.wizard.start(actor_user_id, MODE, {"old": old, "new": new}, chat_id=chat_id,
                                       message_id=message_id)

    # ── the wizard's asks ─────────────────────────────────────────────────────

    async def tick(self) -> bool:
        """The wizard's tick hook: an ``ask`` of the active ipchange run gets its answer (in
        the background — a verify waits minutes for a relay). True while one is pending."""
        if self.wizard is None:
            return False
        run = await self.wizard.active()
        if run is None or run.mode != MODE:
            self._answering.clear()
            return False
        ask = (await self.wizard.snapshot(run.id)).pending_ask
        if ask is None:
            self._answering.clear()
            return False
        # Only the pending ask's nonce is remembered (one ask at a time): the set does not
        # grow with every ask the bot ever answered.
        self._answering.intersection_update({ask.nonce})
        if ask.nonce not in self._answering:
            self._answering.add(ask.nonce)
            task = asyncio.create_task(self._answer(run, ask))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        return True

    async def wait_answers(self) -> None:
        """Tests and shutdown: the answers being worked on are done."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    async def shutdown(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*list(self._tasks), return_exceptions=True)

    async def _answer(self, run: WizardRun, ask: Ask) -> None:
        try:
            if ask.what == "plan":
                answer = await self.plan_part(run)
            elif ask.what == "apply":
                answer = await self.apply_part(run, str(ask.fields.get("digest") or ""))
            elif ask.what == "verify":
                answer = await self.verify_part(run)
            else:
                answer = {"ok": False, "text": f"unknown ask {ask.what}"}
        except Exception as exc:
            logger.warning("ipchange run %d: the %s answer failed (%s: %s)", run.id, ask.what, type(exc).__name__, exc)
            answer = {"ok": False, "text": f"{type(exc).__name__}: {exc}"[:300]}
        try:
            await asyncio.to_thread(self._write_answer, run.id, ask.nonce, answer)
        except OSError as exc:
            logger.warning("ipchange run %d: the answer could not be written (%s)", run.id, exc)
            self._answering.discard(ask.nonce)

    def _write_answer(self, run_id: int, nonce: str, answer: Mapping[str, Any]) -> None:
        directory = self.answer_dir
        if directory.is_symlink():
            raise OSError(f"{directory} is a symlink")
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(directory, 0o700)
        body = dict(answer)
        for key in ("text",):
            if isinstance(body.get(key), str):
                body[key] = redact_text(body[key])
        body.update({"run": run_id, "nonce": nonce})
        data = json.dumps(body, ensure_ascii=False, sort_keys=True).encode("utf-8")
        if len(data) > _ANSWER_MAX:
            # Cutting the bytes would leave invalid JSON (the helper reads 64 KiB at most):
            # an answer too large is a refusal the helper can read.
            logger.warning("ipchange run %d: the answer is %d bytes (max %d) — refused", run_id, len(data), _ANSWER_MAX)
            data = json.dumps({"ok": False, "text": f"the bot's answer was {len(data)} bytes, over {_ANSWER_MAX}",
                               "run": run_id, "nonce": nonce}, sort_keys=True).encode("utf-8")
        fd, tmp = tempfile.mkstemp(dir=str(directory), prefix=".answer.")
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, directory / f"{run_id}.{nonce}.json")
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise

    @staticmethod
    def _addresses(run: WizardRun) -> tuple[str, str]:
        old, new = run.params.get("old", ""), run.params.get("new", "")
        if not (ipv4_ok(old) and ipv4_ok(new)) or old == new:
            raise WizardError("плохие адреса", key="ipc_err_bad_ipv4", params={"value": f"{old} → {new}"})
        return old, new

    def _dns(self) -> DnsService:
        if self.dns is None:
            raise ServiceError("DNS не подключён", key="dns_err_no_token")
        return self.dns

    async def _live_a(self, name: str) -> tuple[str, ...] | None:
        """The A records of *name* at Cloudflare now (None: could not be read)."""
        if self.dns is None:
            return None
        try:
            records = await self.dns.records(name, "A")
        except Exception as exc:
            logger.info("ipchange: the A record of %s could not be read (%s)", name, type(exc).__name__)
            return None
        return tuple(sorted(str(r.content) for r in records))

    async def plan_part(self, run: WizardRun) -> dict[str, Any]:
        """The bot's part of the plan (module docstring), remembered for apply."""
        old, new = self._addresses(run)
        lines: list[str] = []
        warnings: list[str] = []
        blocking: list[str] = []
        owned: list[OwnedDnsRecord] = await self.records.list_all()
        records = [r for r in owned if r.content == old]
        for r in records:
            lines.append(f"A record (the bot's, {r.purpose}): {r.name} {old} → {new}")
        for r in owned:
            if r.content not in (old, new, None):
                lines.append(f"A record (the bot's, {r.purpose}): {r.name} → {r.content} — not main's address, not touched")
        mode_on = await self.failover.mode_on()
        names: list[FailoverName] = []
        owned_names = {r.name for r in owned}
        set_names = await self.failover.list_names()
        if mode_on and set_names:
            lines.append(f"switched names ({len(set_names)}): they point at the spare server, not touched; "
                         f"their return to main writes {new}")
        else:
            for n in set_names:
                if n.name in owned_names:
                    continue
                live = await self._live_a(n.name)
                if live is None:
                    warnings.append(f"the A record of {n.name} (a switched name) could not be read — not changed")
                elif live == (old,):
                    names.append(n)
                    lines.append(f"switched names: {n.name} {old} → {new}")
                elif live == (new,):
                    lines.append(f"switched names: {n.name} already → {new}")
                elif live:
                    warnings.append(f"switched names: {n.name} → {', '.join(live)} — not main's old address, not touched")
        meta_override = (await self.failover.get_setting(META_MAIN_IPV4)).strip() == old
        if meta_override:
            lines.append(f"main's IPv4 set by hand: {old} → {new}")
        if (records or names) and (self.dns is None or not self.dns.token_set()):
            blocking.append("the bot has no Cloudflare token: it cannot write the A records — «🔐 Сертификат и DNS» → token")
        managed = owned_names | {n.name for n in set_names}
        direct = await self.failover.direct_host()
        types: list[str] = []
        issued_before: str | None = None
        if direct:
            if direct in managed:
                lines.append(f"direct links: {direct} — a name the bot rewrites; the links themselves do not change")
            else:
                answers = _resolved(await self.doh(direct))
                if old in answers:
                    warnings.append(f"direct links point at {direct} → {old}: the bot does not manage that name — "
                                    f"change its A record to {new} by hand")
                else:
                    lines.append(f"direct links: {direct} → {', '.join(answers) or '—'} (not the bot's name)")
            issued_before = await self.failover.get_setting(META_DIRECT_HOST_AT) or None
            if issued_before:
                types = list(DIRECT_TYPES)
        elif old in (self.settings.xray_public_host, self.settings.hysteria2_host):
            types = list(DIRECT_TYPES)
            lines.append("direct links carry the address (XRAY_PUBLIC_HOST / HYSTERIA2_HOST): every link changes — "
                         "subscriptions follow by themselves, standalone keys must be re-imported "
                         "(«📣 Разослать «обновите ключ»» after the run; «🔗 Ссылки на DNS-имя» avoids it next time)")
        if (self.settings.awg_endpoint_host or "").strip() == old:
            types.append("awg")
            lines.append("AWG configs carry the address (AWG_ENDPOINT_HOST): their owners must re-import them")
        notice = {"types": types, "issued_before": issued_before}
        if types:
            keys = await self.failover.standalone_keys(types, issued_before=issued_before)
            lines.append(f"keys whose links carry {old}: {len(keys)} of {len({o for o, _k, _t in keys})} user(s) "
                         "— offered «📣 Разослать» after the run")
        relays = await self.relays_repo.list_all()
        agents = [r for r in relays if r.agent is not None and r.enabled and not agent_uninstalled(r.agent)]
        if agents:
            lines.append(f"relays: {len(agents)} with an agent forward to names and re-resolve them within 5 min "
                         "(vpn-relay-resolve.timer); verify waits for one to see the new address")
        else:
            warnings.append("no relay with an agent: verify cannot check from outside (the host's own checks only)")
        for relay in relays:
            if relay.agent is None and relay.enabled:
                warnings.append(f"relay {relay.name} has no agent: if it forwards to RELAY_UPSTREAM_IPV4={old}, "
                                f"change it on the relay")
            if any(ipaddress.IPv4Address(old) in net for net in relay.source_ips):
                warnings.append(f"relay {relay.name}'s source IPs cover {old}: anomaly detection excludes that "
                                "network — fix them on the relay's card")
        lines.append("anomaly detection: excludes only the relays' source IPs — main's address is in no list")
        obs = await self.observe()
        seen = f"WAN {','.join(obs.wan.addresses) if obs.wan and obs.wan.addresses else '—'}, egress {obs.egress or '—'}"
        lines.append(f"the bot sees: {seen}")
        if obs.egress and obs.egress != new:
            warnings.append(f"the egress probe sees {obs.egress}, not {new}")
        plan = {
            "run": run.id, "old": old, "new": new,
            "records": [{"name": r.name, "purpose": r.purpose} for r in records],
            "names": [{"id": n.id, "name": n.name} for n in names],
            "meta": meta_override, "notice": notice,
        }
        digest = hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()[:16]
        plan["digest"] = digest
        await self.store.set_meta(META_PLAN, json.dumps(plan, sort_keys=True))
        changes = len(records) + len(names) + int(meta_override)
        return {"ok": True, "lines": lines, "warnings": warnings, "blocking": blocking, "changes": changes,
                "digest": digest}

    async def _plan_of(self, run: WizardRun) -> dict[str, Any]:
        plan = _load(await self.store.get_meta(META_PLAN))
        if plan is None or plan.get("run") != run.id:
            raise WizardError("нет плана бота", key="ipc_err_no_plan")
        return plan

    async def _journal_of(self, run_id: int) -> _Journal | None:
        data = _load(await self.store.get_meta(META_JOURNAL))
        if data is None or data.get("run") != run_id:
            return None
        return _Journal(run=run_id, old=str(data.get("old")), new=str(data.get("new")),
                        records=list(data.get("records") or []), names=list(data.get("names") or []),
                        meta=data.get("meta") if isinstance(data.get("meta"), dict) else None)

    async def apply_part(self, run: WizardRun, digest: str) -> dict[str, Any]:
        """The writes of the plan the superadmin confirmed — each journaled first."""
        old, new = self._addresses(run)
        plan = await self._plan_of(run)
        if digest and plan.get("digest") != digest:
            return {"ok": False, "text": "the bot's plan changed since the confirmation — start again"}
        journal = await self._journal_of(run.id) or _Journal(run=run.id, old=old, new=new)
        items: list[dict[str, str]] = []
        failed = False
        allowed = {old, new}
        actor = run.started_by
        done_records = {r["name"] for r in journal.records}
        for entry in plan.get("records") or []:
            name, purpose = str(entry["name"]), str(entry["purpose"])
            if name not in done_records:
                journal.records.append({"name": name, "purpose": purpose, "before": old})
                await self.store.set_meta(META_JOURNAL, journal.dump())
            try:
                write = await self._dns().upsert_a(actor, name, new, purpose=purpose, allowed=allowed)
            except ServiceError as exc:
                failed = True
                items.append(_item("red", "dns", f"{name}: {exc}"))
                continue
            items.append(_item("green", "dns", f"{name} → {new} ({write.change})"))
        done_names = {n["name"] for n in journal.names}
        for entry in plan.get("names") or []:
            name, name_id = str(entry["name"]), int(entry["id"])
            current = await self.failover.get_name(name_id)
            if name not in done_names:
                journal.names.append({"id": name_id, "name": name, "before": old,
                                      "applied": current.applied if current else None,
                                      "applied_ipv4": current.applied_ipv4 if current else None})
                await self.store.set_meta(META_JOURNAL, journal.dump())
            try:
                _record, change = await self._dns().write_a(name, new, allowed=allowed)
            except ServiceError as exc:
                failed = True
                items.append(_item("red", "dns", f"{name}: {exc}"))
                continue
            await self.failover.record_applied(name_id, applied="normal", ipv4=new, now=self.clock.now())
            items.append(_item("green", "dns", f"{name} → {new} ({change}, a switched name)"))
        if plan.get("meta"):
            if journal.meta is None:
                journal.meta = {META_MAIN_IPV4: old}
                await self.store.set_meta(META_JOURNAL, journal.dump())
            await self.failover.set_setting(META_MAIN_IPV4, new)
            items.append(_item("green", "meta", f"main's IPv4 set by hand → {new}"))
        await self._refresh()
        await self._audit(actor, "ipchange_dns_applied", run.id, {
            "old": old, "new": new, "records": [i["text"] for i in items], "failed": failed,
        })
        text = f"{sum(1 for i in items if i['level'] == 'green')} change(s)" + (", some failed" if failed else "")
        return {"ok": not failed, "items": items, "text": text}

    async def _refresh(self) -> None:
        with contextlib.suppress(Exception):
            if self.fallback is not None:
                await self.fallback.refresh_state()
        with contextlib.suppress(Exception):
            if self.relays is not None:
                await self.relays.refresh_catalog()

    async def _wait_doh(self, name: str, address: str) -> tuple[str, ...]:
        deadline = self.monotonic() + self.doh_wait
        while True:
            seen = _resolved(await self.doh(name))
            if seen == (address,) or self.monotonic() >= deadline:
                return seen
            await self.sleep(self.doh_interval)

    def _relay_order(self, relays: Sequence[Relay], moved: set[str]) -> list[Relay]:
        """Who can see the new address: the relays forwarding to a name that moved (the origin
        is one of them), those abroad first — nothing cuts them off from main."""
        usable = [r for r in relays if r.agent is not None and r.enabled and not agent_uninstalled(r.agent)
                  and r.agent.target_host.lower() in moved]
        return sorted(usable, key=lambda r: not r.external)[:MAX_RELAYS_ASKED]

    async def verify_part(self, run: WizardRun) -> dict[str, Any]:
        """DoH sees the new address; a relay's agent forwards to it and reaches it."""
        old, new = self._addresses(run)
        journal = await self._journal_of(run.id)
        moved = {str(r["name"]) for r in (journal.records if journal else [])} | {
            str(n["name"]) for n in (journal.names if journal else [])}
        items: list[dict[str, str]] = []
        for name in sorted(moved):
            seen = await self._wait_doh(name, new)
            if seen == (new,):
                items.append(_item("green", "doh", f"{name} → {new} for the public resolvers"))
            else:
                items.append(_item("yellow", "doh", f"{name}: the public resolvers still answer {', '.join(seen) or '—'}"))
        if self.relays is None:
            items.append(_item("yellow", "outside", "no relay service: not checked from outside"))
            return {"ok": True, "items": items, "text": "not checked from outside (no relay service)"}
        port = self.settings.xray_public_port
        candidates = self._relay_order(await self.relays_repo.list_all(), moved)
        if not candidates:
            items.append(_item("yellow", "outside", "no relay with an agent forwards to a name that moved: "
                                                    "not checked from outside"))
            return {"ok": True, "items": items, "text": "the host's own checks only — no relay to check from outside"}
        deadline = self.monotonic() + self.relay_wait
        last: dict[str, str] = {}
        while True:
            for relay in candidates:
                try:
                    payload = (await self.relays.system_status(relay.id)).payload
                except ServiceError as exc:
                    last[relay.name] = f"its agent did not answer ({exc.key or exc})"
                    continue
                live = payload.get("live_target")
                reaches, _missing = check_reaches(payload, new, [port])
                away = main_seen(payload.get("failover"))
                if away is not None:
                    # An internal relay that left main when its address died stays on the
                    # backup (docs/failover.md) — and goes on probing main: that is the
                    # check from outside.
                    live, reaches = away
                if live == new and reaches:
                    items.append(_item("green", "outside", f"relay {relay.name} forwards to {new} and reaches {port}/tcp"))
                    await self._audit(run.started_by, "ipchange_verified", run.id, {"relay": relay.name, "new": new})
                    return {"ok": True, "items": items, "text": f"relay {relay.name} sees {new} and reaches {port}"}
                last[relay.name] = f"forwards to {live or '—'}, resolves {', '.join(payload.get('resolved') or []) or '—'}, " \
                                   f"reaches {new}:{port}: {'yes' if reaches else 'no'}"
            if self.monotonic() >= deadline:
                break
            await self.sleep(self.relay_interval)
        for name, why in last.items():
            items.append(_item("red", "outside", f"relay {name}: {why}"))
        return {"ok": False, "items": items,
                "text": f"no relay sees {new} reachable on {port} after {int(self.relay_wait // 60)} min (was {old})"}

    # ── the end of a run ──────────────────────────────────────────────────────

    async def after_finish(self, run: WizardRun) -> str | None:
        """Success: the expected address, the notice. Anything else: the bot's writes back."""
        if run.mode != MODE:
            return None
        journal = await self._journal_of(run.id)
        plan = _load(await self.store.get_meta(META_PLAN))
        note: str | None = None
        if run.state == "succeeded":
            new = run.params.get("new", "")
            if ipv4_ok(new):
                await self._set_expected(new, f"run #{run.id}")
                await self.store.set_meta(META_ALERTED, "")
            notice = plan.get("notice") if plan is not None and plan.get("run") == run.id else None
            if isinstance(notice, dict) and notice.get("types"):
                spec = {"reason": "ip", "run": run.id, "old": run.params.get("old"), "new": new,
                        "types": list(notice["types"]), "issued_before": notice.get("issued_before")}
                await self.store.set_meta(META_NOTICE, json.dumps(spec, sort_keys=True))
                owners = len({o for o, _k, _t in await self.notice_keys(spec)})
                if owners:
                    note = i18n.t("ipc_note_notice", owners=owners)
            await self._audit(run.started_by, "ipchange_succeeded", run.id, {"old": run.params.get("old"), "new": new})
        elif journal is not None and not journal.empty():
            note = await self._undo(journal)
        if journal is not None:
            await self.store.set_meta(META_JOURNAL, "")
        if plan is not None and plan.get("run") == run.id:
            await self.store.set_meta(META_PLAN, "")
        return note

    async def _undo(self, journal: _Journal) -> str:
        """Every journaled write back to what it was (idempotent: a record that already holds
        the old address is left as it is)."""
        restored: list[str] = []
        errors: list[str] = []
        allowed = {journal.old, journal.new}
        for entry in journal.records:
            try:
                await self._dns().upsert_a(None, entry["name"], entry["before"], purpose=entry["purpose"], allowed=allowed)
                restored.append(str(entry["name"]))
            except ServiceError as exc:
                errors.append(f"{entry['name']}: {exc}")
        for entry in journal.names:
            try:
                await self._dns().write_a(entry["name"], entry["before"], allowed=allowed)
                if entry.get("applied") in ("normal", "failover") and entry.get("applied_ipv4"):
                    await self.failover.record_applied(int(entry["id"]), applied=str(entry["applied"]),
                                                       ipv4=str(entry["applied_ipv4"]), now=self.clock.now())
                restored.append(str(entry["name"]))
            except ServiceError as exc:
                errors.append(f"{entry['name']}: {exc}")
        if journal.meta:
            for key, value in journal.meta.items():
                await self.failover.set_setting(key, value)
            restored.append("failover_main_ipv4")
        await self._refresh()
        await self._audit(None, "ipchange_dns_rolled_back", journal.run,
                          {"restored": restored, "errors": errors, "old": journal.old})
        if errors:
            return i18n.t("ipc_note_undo_failed", n=len(restored), errors="; ".join(errors)[:600])
        return i18n.t("ipc_note_undone", n=len(restored), old=journal.old)

    # ── links on a name ───────────────────────────────────────────────────────

    async def _link_names_owned(self) -> set[str]:
        """The bot's own A records links may use: not the origin — it always points at main,
        so links on it would die with main cut off."""
        return {r.name for r in await self.records.list_all() if r.type == "A" and r.purpose != "fallback_origin"}

    def _link_host(self) -> str:
        return (self.settings.xray_public_host or self.settings.hysteria2_host or "").strip()

    async def links_overview(self, actor_user_id: int) -> LinksOverview:
        await self.users.require_superadmin(actor_user_id)
        main = await self.fallback.main_ipv4() if self.fallback is not None else self._settings_ipv4()
        allowed = {main} if main else set()
        if self.fallback is not None:
            allowed |= await self.fallback.spare_addresses()
        owned = await self._link_names_owned()
        in_set = {n.name for n in await self.failover.list_names()}
        candidates: list[LinksCandidate] = []
        for name in sorted(in_set | owned, key=lambda n: (n not in in_set, n)):
            seen = _resolved(await self.doh(name))
            candidates.append(LinksCandidate(name=name, in_set=name in in_set, owned=name in owned, resolves=seen,
                                             ok=bool(seen) and set(seen) <= allowed))
        keys = await self.failover.standalone_keys(DIRECT_TYPES)
        return LinksOverview(
            direct_host=await self.failover.direct_host(), link_host=self._link_host(),
            candidates=tuple(candidates), standalone_keys=len(keys), standalone_owners=len({o for o, _k, _t in keys}),
        )

    async def links_switch(self, actor_user_id: int, name: str) -> dict[str, Any]:
        """Direct links on *name* (one the bot rewrites, resolving to main now). Returns the
        notice to send at once — the standalone direct keys imported with the address."""
        await self.users.require_superadmin(actor_user_id)
        if self.fallback is None:
            raise ServiceError("фолбэк не подключён", key="ipc_err_no_fallback")
        await self._refuse_during_run()
        target = (name or "").strip().lower().rstrip(".")
        owned = await self._link_names_owned()
        in_set = {n.name for n in await self.failover.list_names()}
        if target not in owned and target not in in_set:
            raise IpChangeError("бот не управляет этим именем", key="ipc_err_name_unmanaged", params={"value": target})
        before = await self.failover.direct_host()
        if before == target:
            raise IpChangeError("уже так", key="ipc_err_links_same", params={"value": target})
        # The keys imported with the address: every standalone direct key that exists NOW.
        keys = await self.failover.standalone_keys(DIRECT_TYPES)
        await self.fallback.set_direct_host(actor_user_id, target)
        spec = {"reason": "links", "host": target, "types": list(DIRECT_TYPES), "issued_before": None,
                "key_ids": [k for _o, k, _t in keys]}
        await self._audit(actor_user_id, "links_to_name", None, {
            "before": before, "after": target, "in_set": target in in_set, "owned": target in owned,
            "standalone_keys": len(keys), "owners": len({o for o, _k, _t in keys}),
        })
        return spec

    async def links_revert(self, actor_user_id: int) -> None:
        """Direct links back on the address of .env (no notice: a name keeps working)."""
        await self.users.require_superadmin(actor_user_id)
        if self.fallback is None:
            raise ServiceError("фолбэк не подключён", key="ipc_err_no_fallback")
        await self._refuse_during_run()
        await self.fallback.set_direct_host(actor_user_id, None)

    async def _refuse_during_run(self) -> None:
        """The links stay as an ipchange run planned them until its report (its notice
        counts the keys by the links' host)."""
        if self.wizard is not None and await self.wizard.busy_with(MODE):
            raise IpChangeError("идёт смена IP", key="ipc_err_run_active")

    # ── «обновите ключ» ───────────────────────────────────────────────────────

    async def notice_keys(self, spec: Mapping[str, Any]) -> list[tuple[int, int, str]]:
        types = [str(t) for t in spec.get("types") or []]
        # «🌐 Смена домена» (services/domain_change.py): relay keys too — they carry main's SNI.
        keys = await self.failover.standalone_keys(types, issued_before=spec.get("issued_before") or None,
                                                   with_relays=bool(spec.get("with_relays")))
        only = spec.get("key_ids")
        if isinstance(only, list):
            wanted = {int(k) for k in only}
            keys = [k for k in keys if k[1] in wanted]
        return keys

    async def pending_notice(self, actor_user_id: int) -> dict[str, Any] | None:
        await self.users.require_superadmin(actor_user_id)
        return _load(await self.store.get_meta(META_NOTICE))

    async def drop_notice(self, actor_user_id: int) -> None:
        await self.users.require_superadmin(actor_user_id)
        await self.store.set_meta(META_NOTICE, "")
        await self._audit(actor_user_id, "ipchange_notice_dropped", None, {})

    async def send_notice(self, actor_user_id: int, spec: Mapping[str, Any] | None = None, *,
                          on_stage: OnStage = nobody) -> NoticeResult:
        """«Обновите ключ» to every owner of a key of *spec* (default: the pending notice
        of the last run) — one message per owner, a button per key. Only standalone keys:
        a subscription follows by itself, a relay key does not carry main's host.
        *on_stage*: ``send``, the owners counted."""
        await self.users.require_superadmin(actor_user_id)
        if self._notice_lock.locked():
            raise IpChangeError("рассылка уже идёт", key="ipc_notice_busy")
        async with self._notice_lock:
            return await self._broadcast(actor_user_id, spec, on_stage)

    async def _broadcast(self, actor_user_id: int, spec: Mapping[str, Any] | None,
                         on_stage: OnStage = nobody) -> NoticeResult:
        claimed: str | None = None
        if spec is None:
            raw = await self.store.get_meta(META_NOTICE)
            spec = _load(raw)
            if spec is None:
                return NoticeResult(0, 0, 0, 0)
            # Claimed under the lock: a second broadcast finds nothing to send.
            await self.store.set_meta(META_NOTICE, "")
            claimed = raw
        try:
            keys = await self.notice_keys(spec)
        except Exception:
            if claimed is not None:
                await self.store.set_meta(META_NOTICE, claimed)  # nothing was sent: it stays pending
            raise
        by_owner: dict[int, list[tuple[int, str]]] = {}
        for owner, key_id, key_type in keys:
            by_owner.setdefault(owner, []).append((key_id, key_type))
        sent = failed = 0
        for owner, owned in by_owner.items():
            on_stage("send", sent + failed, len(by_owner))
            if owner <= 0 or self.bot is None:
                failed += 1
                continue
            user = await self._recipient(owner)
            with i18n.use_locale(getattr(user, "language", None)):
                text = notice_text(spec, owned)
                markup = with_ok(notice_keyboard(owned))
            try:
                await self.bot.send_message(owner, text, reply_markup=markup)
                sent += 1
            except Exception as exc:
                failed += 1
                logger.info("IP notice to %d failed (%s)", owner, type(exc).__name__)
            await self.sleep(NOTIFY_DELAY_SECONDS)
        result = NoticeResult(owners=len(by_owner), keys=len(keys), sent=sent, failed=failed)
        await self._audit(actor_user_id, "ipchange_notice_sent", None, {
            "reason": spec.get("reason"), "owners": result.owners, "keys": result.keys, "sent": sent, "failed": failed,
        })
        return result

    async def _recipient(self, owner: int) -> Any:
        """The owner's user row (for the language) — None when it cannot be read: a lookup
        that fails must not stop the broadcast half way."""
        if self.get_user is None:
            return None
        try:
            return await self.get_user(owner)
        except Exception as exc:
            logger.info("IP notice: user %d not read (%s) — the default language", owner, type(exc).__name__)
            return None

    async def _audit(self, actor: int | None, action: str, run_id: int | None, details: dict[str, object]) -> None:
        await self.audit.write_best_effort(
            actor_user_id=actor, action=action, entity_type=AuditEntityType.WIZARD if run_id else AuditEntityType.SYSTEM,
            entity_id=run_id, details=details,
        )


# ── texts the service sends itself (the screens are bot/ipchange_views.py) ────


def drift_alert_text(obs: Observation) -> str:
    wan = ", ".join(obs.wan.addresses) if obs.wan is not None and obs.wan.addresses else "—"
    return i18n.t("ipc_drift_alert", expected=code(obs.expected or "—"), observed=code(obs.observed or "—"),
                  wan=code(wan), device=code((obs.wan.device if obs.wan else None) or "—"),
                  egress=code(obs.egress or "—"))


def drift_alert_keyboard(observed: str | None) -> InlineKeyboardMarkup:
    rows = []
    if observed:
        rows.append([InlineKeyboardButton(text=i18n.t("btn_ipc_run"), callback_data=f"ipc:plan:{observed}")])
    rows.append([InlineKeyboardButton(text=i18n.t("btn_ipc_open"), callback_data="ipc:menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def notice_text(spec: Mapping[str, Any], keys: Sequence[tuple[int, str]]) -> str:
    listed = ", ".join(f"#{key_id}" for key_id, _t in keys[:10]) + (" …" if len(keys) > 10 else "")
    if spec.get("reason") == "links":
        return i18n.t("ipc_notice_links", host=code(str(spec.get("host") or "")), keys=listed)
    if spec.get("reason") == "domain":
        return i18n.t("dom_notice_keys", host=code(str(spec.get("host") or "")), old=code(str(spec.get("old") or "")),
                      keys=listed)
    if spec.get("reason") == "reality":
        # «🔑 Ротация REALITY» (services/reality_rotation.py): a new key breaks the link at once,
        # a new shortId with a grace only later — the text says which.
        return i18n.t("rea_notice_keys" if spec.get("key") else "rea_notice_keys_grace", keys=listed)
    return i18n.t("ipc_notice_ip", keys=listed)


def notice_keyboard(keys: Sequence[tuple[int, str]]) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(text=i18n.t("btn_ipc_open_key", id=key_id), callback_data=f"key:open:{key_id}")]
            for key_id, _t in keys[:MAX_KEY_BUTTONS]]
    rows.append([InlineKeyboardButton(text=i18n.t("btn_my_keys"), callback_data="keys:list")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def ip_drift_loop(service: IpChangeService, interval: int) -> None:
    """At startup, then every *interval* seconds."""
    while True:
        try:
            await service.check()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("IP drift check failed (%s: %s)", type(exc).__name__, exc)
        await asyncio.sleep(interval)
