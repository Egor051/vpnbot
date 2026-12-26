"""«🌐 Смена домена» — the server's domain seen from the bot (docs/domain-change.md).

WHY. The domain the server is known by may have to move (the manual move duckdns →
vpn.example.net was vless-selfsteal d1-d3). Everything that names it must follow: the
certificate's SAN, REALITY's serverNames, nginx's server_name, XRAY_SNI / HYSTERIA2_SNI (the
subscription's host follows HYSTERIA2_SNI), the bot's A records, the failover set, the direct
links' name, the relays' TLS check. Clients that imported a link or a subscription keep the old
name until they import again, so the move has a GRACE: both names work until «Завершить».

THE MODE (``domain`` of the setup wizard), two runs. The root helper
scripts/wizard/vpn-bot-wizard-domain does the host's part (the certificate through
vpn-bot-cert, Xray's serverNames, nginx, .env) and ASKS the bot for its part through the
wizard's ``ask`` lines (services/wizard.py), answered here (:meth:`DomainChangeService.tick`,
a tick hook of the wizard's monitor) into ``<HELPER_STAGING_ROOT>/wizard/<run>.<nonce>.json``:

  stage=add
    plan    what the bot would change: the A records of the new names (owned, purpose
            ``host``; the relays' origin keeps ``fallback_origin``) → main's IPv4, the failover
            set's new names, the direct links' name, every relay with an agent (its forward
            to an old name, its RELAY_CHECK_SNI), and what it cannot (a relay without an
            agent, an agent too old for ``check-sni``)
    dns     the A records and the failover set's names — BEFORE the certificate: a relay's
            new forward target and DoH need them
    apply   the direct links' name, the relays (``apply target=``, then ``check-sni`` — the
            agent keeps it only when its verified TLS handshake to main with the NEW name
            passes: the outside check of the new certificate)
    verify  DoH sees the new names; a relay's agent holds the new SNI and its check passes
  stage=finish
    plan    the A records the bot owns under the old domain (deleted — an adopted one only
            loses its ownership), the failover set's old names (out of the set), a relay
            still on the old SNI; refused while anything still FORWARDS to an old name (a
            relay, the direct links)
    apply   those; verify — the relays' check with the new SNI

Each write is journaled FIRST (``schema_meta`` ``domain_journal``); when the run ends without
success :meth:`after_finish` (an after-finish hook) puts every journaled write back. On
success of ``add`` the grace starts (``domain_change``: old, new, zone — and old_zone when
the old domain is in another zone of the bot's token —, since); of
``finish`` it ends.

THE COUNTER (:meth:`refresh_counts`; hourly during the grace, and when the screen opens).
Who still comes with an old name, per day:
  * Xray's XHTTP clients — ``vpn-bot-domain-stats --json`` (root: /var/log/xray is
    nobody's 0700; sudo, the exact grant) counts the ``realName = <sni>`` lines of Xray's
    error log. Xray logs the REALITY SNI on that path only; a Vision client's SNI and a
    Hysteria2 client's are logged nowhere — the screen says so;
  * the subscriptions — the endpoint writes, per day and Host, the fingerprints of the
    subscriptions it served (subscription_server/hosts.py, ``/run/vpn-bot-subscription``):
    an imported subscription URL keeps its host;
  * from the database: the standalone keys (direct and relay — a relay key carries main's
    SNI) issued before the grace: their links carry the old SNI until re-imported;
    «📣 Разослать «обновите ключ»» tells their owners.
The bot keeps the largest count it saw per day and name, the union of fingerprints per day
and host (logs rotate, the endpoint's directory goes with its restart).
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import tempfile
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Protocol

import i18n
from adapters.clock import ClockProvider
from adapters.cloudflare_dns import DohAnswer
from adapters.privileged_helpers import PrivilegedHelperRunner
from config.settings import Settings
from models.dto import FailoverName, OwnedDnsRecord, Relay, WizardRun
from models.enums import AuditEntityType
from repositories.dns_records import DnsRecordsRepository
from repositories.failover import META_DOMAIN_JOURNAL, META_ORIGIN, FailoverRepository
from repositories.relays import RelayRepository
from services.audit import AuditService
from services.cert import CertService
from services.dns import DnsService
from services.errors import InvalidOperation, ServiceError
from services.fallback import FallbackService
from services.ip_change import IpChangeService, NoticeResult
from services.relay_pairing import format_ports, valid_dns_name
from services.relays import AGENT_CHECK_SNI, RelayService, agent_uninstalled, only_input_filter_failures
from services.wizard import Ask, WizardError, WizardService
from utils.hosts_file import HOSTS_FILE_MAX_BYTES
from utils.redact import redact_text
from utils.stages import OnStage, nobody

logger = logging.getLogger(__name__)

MODE = "domain"
META_STATE = "domain_change"
META_PLAN = "domain_plan"
META_JOURNAL = META_DOMAIN_JOURNAL
META_SNI_COUNTS = "domain_sni_counts"
META_SUB_HOSTS = "domain_sub_hosts"
STATS_HELPER = Path("/usr/local/sbin/vpn-bot-domain-stats")
SUB_HOSTS_FILE = Path("/run/vpn-bot-subscription/hosts.json")
STATS_TIMEOUT = 120.0
KEEP_DAYS = 30
KEEP_SUB_DAYS = 14
# The screen shows this many days; «Завершить» warns with the last WARN_DAYS.
SHOW_DAYS = 7
WARN_DAYS = 3
REFRESH_MIN_SECONDS = 300.0
COUNTER_INTERVAL_SECONDS = 3600
DIRECT_TYPES = ("xray", "hysteria2")
DOH_WAIT_SECONDS = 120.0
DOH_INTERVAL_SECONDS = 10.0
_ANSWER_MAX = 60_000

Doh = Callable[[str], Awaitable[list[DohAnswer]]]


class MetaStore(Protocol):
    async def get_meta(self, key: str) -> str | None: ...

    async def set_meta(self, key: str, value: str) -> None: ...


class _Users(Protocol):
    async def require_superadmin(self, user_id: int) -> object: ...


class DomainChangeError(InvalidOperation):
    """A refused «Смена домена» action (``key`` is the i18n message)."""


# ── names ─────────────────────────────────────────────────────────────────────


def under(name: str, domain: str) -> bool:
    """*name* is *domain* or below it (a wildcard counts by its base) — the root helper's."""
    base = (name or "").lower().rstrip(".")
    base = base[2:] if base.startswith("*.") else base
    return bool(domain) and (base == domain or base.endswith("." + domain))


def mapped(name: str, old: str, new: str) -> str | None:
    """The new domain's counterpart of *name*, or None (the root helper's ``mapped``)."""
    n = (name or "").lower().rstrip(".")
    wild = n.startswith("*.")
    base = n[2:] if wild else n
    if base == old:
        out = new
    elif base.endswith("." + old):
        out = base[: -len(old)] + new
    else:
        return None
    return f"*.{out}" if wild else out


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


# ── results ───────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class DayCount:
    """One day of the counter: Xray's XHTTP connections and the subscriptions, by domain."""

    day: str
    xhttp_old: int = 0
    xhttp_new: int = 0
    subs_old: int = 0
    subs_new: int = 0


@dataclass(frozen=True, slots=True)
class Counter:
    days: tuple[DayCount, ...]
    # Standalone keys (direct and relay) issued before the grace: their links carry the old SNI.
    keys_old: int
    owners_old: int
    # Xray logs no realName below loglevel info; "" when unknown.
    loglevel: str = ""
    stats_error: str = ""
    # The subscriptions fetched through each domain in the last WARN_DAYS (a union of days).
    recent_subs_old: int = 0
    recent_subs_new: int = 0

    def totals(self, last: int) -> DayCount:
        recent = self.days[-last:] if last else ()
        return DayCount(
            day="", xhttp_old=sum(d.xhttp_old for d in recent), xhttp_new=sum(d.xhttp_new for d in recent),
            subs_old=self.recent_subs_old, subs_new=self.recent_subs_new,
        )


@dataclass(frozen=True, slots=True)
class DomainOverview:
    # The grace: {"state": "grace", "old", "new", "zone", "since", "run"} or None.
    state: dict[str, Any] | None
    cert_names: tuple[str, ...]
    cert_error: str
    old: str | None
    xray_sni: str
    hysteria2_sni: str
    counter: Counter | None
    active: WizardRun | None
    last: dict[str, Any] | None = None


@dataclass(slots=True)
class _Journal:
    run: int
    stage: str
    old: str
    new: str
    created: list[dict[str, Any]] = field(default_factory=list)
    set_added: list[dict[str, Any]] = field(default_factory=list)
    direct: dict[str, Any] | None = None
    origin: dict[str, Any] | None = None
    relays: list[dict[str, Any]] = field(default_factory=list)
    deleted: list[dict[str, Any]] = field(default_factory=list)
    set_removed: list[dict[str, Any]] = field(default_factory=list)

    def empty(self) -> bool:
        return not (self.created or self.set_added or self.direct or self.origin or self.relays or self.deleted or self.set_removed)

    def dump(self) -> str:
        return json.dumps({"run": self.run, "stage": self.stage, "old": self.old, "new": self.new,
                           "created": self.created, "set_added": self.set_added, "direct": self.direct,
                           "origin": self.origin,
                           "relays": self.relays, "deleted": self.deleted, "set_removed": self.set_removed},
                          sort_keys=True)


# ── the counter: merging what the host saw ────────────────────────────────────


def merge_sni_counts(stored: Mapping[str, Any], fresh: Mapping[str, Any], *, keep: int = KEEP_DAYS) -> dict[str, dict[str, int]]:
    """The largest count per day and name of *stored* and *fresh* (a rotated-away log keeps
    what the bot saw of it), the last *keep* days."""
    out: dict[str, dict[str, int]] = {}
    for source in (stored, fresh):
        for day, names in source.items():
            if not isinstance(names, Mapping):
                continue
            per = out.setdefault(str(day), {})
            for name, value in names.items():
                if isinstance(value, int) and value >= 0:
                    per[str(name)] = max(per.get(str(name), 0), value)
    return {day: out[day] for day in sorted(out)[-keep:]}


def merge_sub_hosts(stored: Mapping[str, Any], fresh: Mapping[str, Any], *, keep: int = KEEP_SUB_DAYS) -> dict[str, dict[str, list[str]]]:
    """The union of the subscriptions' fingerprints per day and host, the last *keep* days."""
    out: dict[str, dict[str, set[str]]] = {}
    for source in (stored, fresh):
        for day, hosts in source.items():
            if not isinstance(hosts, Mapping):
                continue
            per = out.setdefault(str(day), {})
            for host, fps in hosts.items():
                if isinstance(fps, list):
                    per.setdefault(str(host), set()).update(str(fp) for fp in fps if isinstance(fp, str))
    return {day: {host: sorted(fps) for host, fps in sorted(out[day].items())} for day in sorted(out)[-keep:]}


def day_counts(sni: Mapping[str, Any], subs: Mapping[str, Any], old: str, new: str, *, since: str | None = None,
               days: int = SHOW_DAYS) -> tuple[DayCount, ...]:
    """Per day (from *since*, the last *days*): the connections and the subscriptions under
    each domain."""
    first = (since or "")[:10]
    keys = sorted({*sni, *subs})
    keys = [d for d in keys if d >= first][-days:]
    out = []
    for day in keys:
        names = sni.get(day) or {}
        hosts = subs.get(day) or {}
        old_fps: set[str] = set()
        new_fps: set[str] = set()
        for host, fps in hosts.items():
            if under(host, old):
                old_fps.update(fps)
            elif under(host, new):
                new_fps.update(fps)
        out.append(DayCount(
            day=day,
            xhttp_old=sum(int(n) for name, n in names.items() if under(name, old)),
            xhttp_new=sum(int(n) for name, n in names.items() if under(name, new)),
            subs_old=len(old_fps), subs_new=len(new_fps),
        ))
    return tuple(out)


def subs_union(subs: Mapping[str, Any], domain: str, *, last: int = WARN_DAYS) -> int:
    """How many subscriptions were fetched through *domain* in the last *last* days."""
    fps: set[str] = set()
    for day in sorted(subs)[-last:]:
        for host, seen in (subs.get(day) or {}).items():
            if under(host, domain) and isinstance(seen, list):
                fps.update(str(fp) for fp in seen)
    return len(fps)


def read_sub_hosts(path: Path, *, max_bytes: int = HOSTS_FILE_MAX_BYTES) -> dict[str, Any] | None:
    """The endpoint's hosts.json (subscription_server/hosts.py), None when absent/unreadable.

    The writer never writes more than *max_bytes* (the same constant), so a larger file is
    not the endpoint's: it is refused whole rather than cut into invalid JSON."""
    try:
        with path.open("rb") as fh:
            raw = fh.read(max_bytes + 1)
        if len(raw) > max_bytes:
            logger.warning("%s is over %d bytes: not read", path, max_bytes)
            return None
        data = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    days = data.get("days") if isinstance(data, dict) else None
    return days if isinstance(days, dict) else None


class DomainChangeService:
    def __init__(
        self,
        *,
        store: MetaStore,
        settings: Settings,
        failover: FailoverRepository,
        records: DnsRecordsRepository,
        relays_repo: RelayRepository,
        users: _Users,
        audit: AuditService,
        clock: ClockProvider,
        doh: Doh,
        answer_dir: Path,
        runner: PrivilegedHelperRunner | None = None,
        cert: CertService | None = None,
        fallback: FallbackService | None = None,
        dns: DnsService | None = None,
        relays: RelayService | None = None,
        wizard: WizardService | None = None,
        ip_change: IpChangeService | None = None,
        stats_helper: Path = STATS_HELPER,
        sub_hosts_file: Path = SUB_HOSTS_FILE,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        doh_wait: float = DOH_WAIT_SECONDS,
        doh_interval: float = DOH_INTERVAL_SECONDS,
    ) -> None:
        self.store = store
        self.settings = settings
        self.failover = failover
        self.records = records
        self.relays_repo = relays_repo
        self.users = users
        self.audit = audit
        self.clock = clock
        self.doh = doh
        self.answer_dir = answer_dir
        self.runner = runner
        self.cert = cert
        self.fallback = fallback
        self.dns = dns
        self.relays = relays
        self.wizard = wizard
        self.ip_change = ip_change
        self.stats_helper = stats_helper
        self.sub_hosts_file = sub_hosts_file
        self.sleep = sleep
        self.monotonic = monotonic
        self.doh_wait = doh_wait
        self.doh_interval = doh_interval
        self._answering: set[str] = set()
        self._tasks: set[asyncio.Task[None]] = set()
        self._refreshed_at: float | None = None
        self._loglevel = ""
        self._stats_error = ""
        if wizard is not None:
            wizard.register_after_finish(MODE, self.after_finish)
            wizard.add_tick_hook(self.tick)

    # ── the state ─────────────────────────────────────────────────────────────

    async def state(self) -> dict[str, Any] | None:
        """The grace in progress (``stage=add`` succeeded, ``finish`` not yet), else None."""
        data = _load(await self.store.get_meta(META_STATE))
        if data is None or data.get("state") != "grace":
            return None
        return data

    async def last_done(self) -> dict[str, Any] | None:
        data = _load(await self.store.get_meta(META_STATE))
        return data if data is not None and data.get("state") == "done" else None

    # ── the screen ────────────────────────────────────────────────────────────

    async def overview(self, actor_user_id: int, *, refresh: bool = True) -> DomainOverview:
        await self.users.require_superadmin(actor_user_id)
        names: tuple[str, ...] = ()
        cert_error = ""
        if self.cert is not None:
            try:
                status = await self.cert.status(actor_user_id)
                names = tuple(status.names)
            except ServiceError as exc:
                cert_error = exc.key or str(exc)
        state = await self.state()
        counter = None
        if state is not None:
            if refresh:
                await self.refresh_counts()
            counter = await self.counter(state)
        return DomainOverview(
            state=state, cert_names=names, cert_error=cert_error, old=names[0] if names else None,
            xray_sni=(self.settings.xray_sni or "").strip(), hysteria2_sni=(self.settings.hysteria2_sni or "").strip(),
            counter=counter, active=await self.wizard.active() if self.wizard is not None else None,
            last=await self.last_done(),
        )

    async def start(
        self, actor_user_id: int, stage: str, new: str | None = None, *, chat_id: int | None = None,
        message_id: int | None = None,
    ) -> WizardRun:
        """A run of the ``domain`` mode (its plan first). ``add``: from the certificate's name
        to *new*; ``finish``: the grace in progress. SUPERADMIN; the TOTP is the handler's;
        the caller holds the wizard's ``exclusive()``."""
        await self.users.require_superadmin(actor_user_id)
        if self.wizard is None:
            raise ServiceError("мастер не подключён", key="wizard_unavailable")
        if stage == "finish":
            state = await self.state()
            if state is None:
                raise DomainChangeError("нет переезда", key="dom_err_no_grace")
            params = {"stage": "finish", "old": state["old"], "new": state["new"], "zone": state["zone"]}
            if state.get("old_zone"):
                params["old_zone"] = state["old_zone"]
            return await self.wizard.start(actor_user_id, MODE, params, chat_id=chat_id, message_id=message_id)
        if stage != "add":
            raise ValueError(stage)
        if await self.state() is not None:
            raise DomainChangeError("переезд уже идёт", key="dom_err_grace_active")
        target = (new or "").strip().lower().rstrip(".")
        if not valid_dns_name(target):
            raise DomainChangeError("не DNS-имя", key="dom_err_bad_name", params={"value": target[:80]})
        if self.cert is None:
            raise ServiceError("сертификат не подключён", key="cert_err_not_installed", params={"path": "vpn-bot-cert"})
        status = await self.cert.status(actor_user_id)
        if not status.adopted or not status.names:
            raise DomainChangeError("нет сертификата бота", key="dom_err_no_cert")
        old = status.names[0].removeprefix("*.").lower()
        if target == old:
            raise DomainChangeError("тот же домен", key="dom_err_same", params={"value": target})
        if under(target, old) or under(old, target):
            raise DomainChangeError("один под другим", key="dom_err_nested", params={"old": old, "new": target})
        if self.dns is None or not self.dns.token_set():
            raise DomainChangeError("нет токена", key="dns_err_no_token")
        zone = await self.dns.zone(target)
        try:
            old_zone = await self.dns.zone(old)
        except InvalidOperation as exc:
            if exc.key != "dns_err_no_zone":
                raise
            # The grace's certificate carries the old names too: their DNS-01 (and every
            # renewal's) needs a zone of THIS token — another DNS provider is not supported.
            raise DomainChangeError("старый домен вне зон токена", key="dom_err_other_zone",
                                    params={"old": old, "new": target, "zone": zone.name}) from None
        params = {"stage": "add", "old": old, "new": target, "zone": zone.name}
        if old_zone.id != zone.id:
            # Two zones of the bot's token: vpn-bot-cert validates each name in its own (its
            # DNS hook pins both ids). The token must EDIT both — DNS-01 of the old and the new
            # names, the new names' A records — proven before the plan (services/dns.py).
            await self.dns.check_stored_token([old, target])
            params["old_zone"] = old_zone.name
        return await self.wizard.start(actor_user_id, MODE, params, chat_id=chat_id, message_id=message_id)

    # ── the wizard's asks ─────────────────────────────────────────────────────

    async def tick(self) -> bool:
        """The wizard's tick hook: an ``ask`` of the active domain run gets its answer (in
        the background). True while one is pending."""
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
            elif ask.what == "dns":
                answer = await self.dns_part(run, str(ask.fields.get("digest") or ""))
            elif ask.what == "apply":
                answer = await self.apply_part(run, str(ask.fields.get("digest") or ""))
            elif ask.what == "verify":
                answer = await self.verify_part(run)
            else:
                answer = {"ok": False, "text": f"unknown ask {ask.what}"}
        except Exception as exc:
            logger.warning("domain run %d: the %s answer failed (%s: %s)", run.id, ask.what, type(exc).__name__, exc)
            answer = {"ok": False, "text": f"{type(exc).__name__}: {exc}"[:300]}
        try:
            await asyncio.to_thread(self._write_answer, run.id, ask.nonce, answer)
        except OSError as exc:
            logger.warning("domain run %d: the answer could not be written (%s)", run.id, exc)
            self._answering.discard(ask.nonce)

    def _write_answer(self, run_id: int, nonce: str, answer: Mapping[str, Any]) -> None:
        directory = self.answer_dir
        if directory.is_symlink():
            raise OSError(f"{directory} is a symlink")
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(directory, 0o700)
        body = dict(answer)
        if isinstance(body.get("text"), str):
            body["text"] = redact_text(body["text"])
        body.update({"run": run_id, "nonce": nonce})
        data = json.dumps(body, ensure_ascii=False, sort_keys=True).encode("utf-8")
        if len(data) > _ANSWER_MAX:
            # Cutting the bytes would leave invalid JSON (the helper reads 64 KiB at most):
            # an answer too large is a refusal the helper can read.
            logger.warning("domain run %d: the answer is %d bytes (max %d) — refused", run_id, len(data), _ANSWER_MAX)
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
    def _names(run: WizardRun) -> tuple[str, str, str, str]:
        p = run.params
        stage, old, new, zone = p.get("stage", ""), p.get("old", ""), p.get("new", ""), p.get("zone", "")
        if stage not in ("add", "finish") or not (valid_dns_name(old) and valid_dns_name(new)) or old == new:
            raise WizardError("плохие имена", key="dom_err_bad_name", params={"value": f"{old} → {new}"})
        return stage, old, new, zone

    def _dns(self) -> DnsService:
        if self.dns is None:
            raise ServiceError("DNS не подключён", key="dns_err_no_token")
        return self.dns

    async def _live_a(self, name: str) -> tuple[str, ...] | None:
        """The A records of *name* at Cloudflare now (None: could not be read)."""
        if self.dns is None or not self.dns.token_set():
            return None
        try:
            records = await self.dns.records(name, "A")
        except Exception as exc:
            logger.info("domain change: the A record of %s could not be read (%s)", name, type(exc).__name__)
            return None
        return tuple(sorted(str(r.content) for r in records))

    async def _cert_names(self, run: WizardRun) -> list[str]:
        if self.cert is None or run.started_by is None:
            return []
        try:
            return list((await self.cert.status(run.started_by)).names)
        except ServiceError:
            return []

    async def _agents(self) -> list[Relay]:
        return [r for r in await self.relays_repo.list_all()
                if r.agent is not None and r.enabled and not agent_uninstalled(r.agent)]

    @staticmethod
    def _check_sni_of(relay: Relay) -> str | None:
        """RELAY_CHECK_SNI as the agent's last status said (None: an agent that does not
        report it — older than check-sni)."""
        status = (relay.agent.last_status if relay.agent is not None else None) or {}
        value = status.get("check_sni")
        return str(value).lower() if isinstance(value, str) else None

    @staticmethod
    def _agent_version(relay: Relay) -> int:
        raw = (relay.agent.agent_version if relay.agent is not None else "") or ""
        try:
            return int(str(raw).split(".", 1)[0])
        except ValueError:
            return 0

    async def plan_part(self, run: WizardRun) -> dict[str, Any]:
        stage, old, new, zone = self._names(run)
        lines: list[str] = []
        warnings: list[str] = []
        blocking: list[str] = []
        if await self.failover.mode_on():
            blocking.append("the DNS names point at the spare server — return them to main first")
        owned: list[OwnedDnsRecord] = await self.records.list_all()
        set_names: list[FailoverName] = await self.failover.list_names()
        agents = await self._agents()
        plan: dict[str, Any] = {"run": run.id, "stage": stage, "old": old, "new": new}
        if stage == "add":
            dns, changes = await self._plan_add(old, new, zone, owned, set_names, agents, plan, lines, warnings, blocking,
                                                await self._cert_names(run))
        else:
            dns, changes = 0, await self._plan_finish(old, new, owned, set_names, agents, plan, lines, warnings, blocking)
        for relay in await self.relays_repo.list_all():
            if relay.agent is None and relay.enabled:
                warnings.append(f"relay {relay.name} has no agent: if its RELAY_CHECK_SNI or upstream name is "
                                f"under {old}, change it on the relay")
            if under(relay.host, old):
                warnings.append(f"relay {relay.name}'s own host {relay.host} is under {old}: its A record is not "
                                "the bot's — its keys keep working while the name resolves")
        keys = await self.failover.standalone_keys(DIRECT_TYPES, with_relays=True)
        if keys:
            owners = len({o for o, _k, _t in keys})
            if stage == "add":
                lines.append(f"standalone keys (direct and relay): {len(keys)} of {owners} user(s) carry the SNI {old} — "
                             "they keep working in the grace; «📣 Разослать «обновите ключ»» before «🏁 Завершить переезд»")
            else:
                state = await self.state()
                since = (state or {}).get("since")
                stale = await self.failover.standalone_keys(DIRECT_TYPES, issued_before=since, with_relays=True) if since else keys
                if stale:
                    warnings.append(f"{len(stale)} standalone key(s) of {len({o for o, _k, _t in stale})} user(s) were "
                                    f"issued before the grace: their links carry {old} and stop working now")
        if stage == "add":
            lines.append(f"subscriptions: their links take the new SNI on the next refresh; the subscription URL's host "
                         f"stays {old} in the clients that imported it — counted on the screen")
        plan["dns"] = dns
        plan["changes"] = changes
        digest = hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()[:16]
        plan["digest"] = digest
        await self.store.set_meta(META_PLAN, json.dumps(plan, sort_keys=True))
        return {"ok": True, "lines": lines, "warnings": warnings, "blocking": blocking, "changes": changes,
                "dns": dns, "digest": digest}

    async def _plan_add(
        self, old: str, new: str, zone: str, owned: Sequence[OwnedDnsRecord], set_names: Sequence[FailoverName],
        agents: Sequence[Relay], plan: dict[str, Any], lines: list[str], warnings: list[str], blocking: list[str],
        cert_names: Sequence[str],
    ) -> tuple[int, int]:
        main = await self.fallback.main_ipv4() if self.fallback is not None else None
        if not main:
            blocking.append("the main server's IPv4 is unknown (set it in the settings of the DNS names)")
        in_set = {n.name for n in set_names}
        set_new = sorted({m for n in set_names if (m := mapped(n.name, old, new)) and m not in in_set})
        wanted: dict[str, str] = {}
        for name in [*cert_names, self.settings.xray_sni or "", self.settings.hysteria2_sni or ""]:
            m = mapped(name, old, new)
            if m and not m.startswith("*."):
                wanted[m] = "host"
        for record in owned:
            m = mapped(record.name, old, new)
            if m:
                wanted[m] = record.purpose
        owned_names = {r.name for r in owned}
        records: list[dict[str, str]] = []
        for name, purpose in sorted(wanted.items()):
            if name in set_new or name in in_set:
                continue
            live = await self._live_a(name)
            if live is None:
                blocking.append(f"the A record of {name} cannot be read — is {zone} the bot's token's?")
            elif live and set(live) != {main}:
                blocking.append(f"{name} → {', '.join(live)}: not the main server's address — not overwritten")
            else:
                verb = "already the bot's" if name in owned_names and live else ("taken over" if live else "created")
                records.append({"name": name, "purpose": purpose})
                lines.append(f"A record (the bot's, {purpose}): {name} → {main} ({verb}, proxied=false, TTL 60)")
        set_add: list[dict[str, str]] = []
        for name in set_new:
            live = await self._live_a(name)
            if live is None:
                blocking.append(f"the A record of {name} cannot be read")
            elif live and set(live) != {main}:
                blocking.append(f"{name} → {', '.join(live)}: not the main server's address — not overwritten")
            else:
                set_add.append({"name": name})
                lines.append(f"switched names: + {name} (its A record → {main})")
        if (records or set_add) and (self.dns is None or not self.dns.token_set()):
            blocking.append("the bot has no Cloudflare token — «🔐 Сертификат и DNS» → token")
        direct = await self.failover.direct_host()
        direct_after = mapped(direct, old, new) if direct else None
        if direct_after:
            lines.append(f"direct links: {direct} → {direct_after}")
        origin = await self.failover.get_setting(META_ORIGIN)
        origin_after = mapped(origin, old, new) if origin else None
        if origin_after:
            lines.append(f"the relays' origin: {origin} → {origin_after}")
        relay_steps: list[dict[str, Any]] = []
        for relay in agents:
            assert relay.agent is not None
            target = mapped(relay.agent.target_host, old, new)
            if target and origin and relay.external and (target in in_set or target in set_new):
                # A relay abroad never forwards to a name the bot may point at a relay.
                target = origin_after or origin
            if target:
                relay_steps.append({"id": relay.id, "name": relay.name, "what": "forward", "before": relay.agent.target_host,
                                    "after": target})
                lines.append(f"relay {relay.name}: forwards to {relay.agent.target_host} → {target}")
            sni = self._check_sni_of(relay)
            if sni is None or self._agent_version(relay) < AGENT_CHECK_SNI:
                warnings.append(f"relay {relay.name}: its agent is older than check-sni — its TLS check keeps the old "
                                "name (it works in the grace); «⬆️ Обновить агент», then run «🏁 Завершить переезд» to move it")
            elif under(sni, old) and (after := mapped(sni, old, new)):
                relay_steps.append({"id": relay.id, "name": relay.name, "what": "sni", "before": sni, "after": after})
                lines.append(f"relay {relay.name}: RELAY_CHECK_SNI {sni} → {after} (its verified TLS check to main "
                             "with the new name is the outside check)")
            elif not sni:
                relay_steps.append({"id": relay.id, "name": relay.name, "what": "sni", "before": "", "after": new})
                lines.append(f"relay {relay.name}: RELAY_CHECK_SNI (not set) → {new} — the outside check of the new name")
        if not agents:
            warnings.append("no relay with an agent: verify cannot check the new name from outside (the host's own "
                            "TLS check only)")
        plan.update(records=records, set_add=set_add, direct=direct_after, main=main, relays=relay_steps, origin=origin_after)
        return len(records) + len(set_add), int(bool(direct_after)) + int(bool(origin_after)) + len(relay_steps)

    async def _plan_finish(
        self, old: str, new: str, owned: Sequence[OwnedDnsRecord], set_names: Sequence[FailoverName],
        agents: Sequence[Relay], plan: dict[str, Any], lines: list[str], warnings: list[str], blocking: list[str],
    ) -> int:
        delete = [r for r in owned if under(r.name, old)]
        for r in delete:
            lines.append(f"A record (the bot's, {r.purpose}): {r.name} — "
                         + ("deleted at Cloudflare" if not r.adopted else "adopted: the bot lets go, the record stays"))
        origin = await self.failover.get_setting(META_ORIGIN)
        if origin and under(origin, old):
            blocking.append(f"the relays' origin {origin} is still on the old domain — set another one first")
        in_set = {n.name for n in set_names}
        remove = [n for n in set_names if under(n.name, old)]
        for n in remove:
            twin = mapped(n.name, old, new)
            lines.append(f"switched names: − {n.name}" + ("" if twin in in_set else " (it has no new twin there)"))
            if n.applied == "failover":
                blocking.append(f"switched names: {n.name} points at the spare server — return the names to main first")
        direct = await self.failover.direct_host()
        if direct and under(direct, old):
            blocking.append(f"direct links are still on {direct} — «Добавить новый домен» moves them")
        relay_steps: list[dict[str, Any]] = []
        for relay in agents:
            assert relay.agent is not None
            if under(relay.agent.target_host, old):
                blocking.append(f"relay {relay.name} still forwards to {relay.agent.target_host} — re-point it first")
            sni = self._check_sni_of(relay)
            if sni is None or self._agent_version(relay) < AGENT_CHECK_SNI:
                warnings.append(f"relay {relay.name}: its agent is older than check-sni — set RELAY_CHECK_SNI={new} on "
                                "the relay by hand, or its check fails once the old name is gone")
            elif under(sni, old) and (after := mapped(sni, old, new)):
                relay_steps.append({"id": relay.id, "name": relay.name, "what": "sni", "before": sni, "after": after})
                lines.append(f"relay {relay.name}: RELAY_CHECK_SNI {sni} → {after}")
        plan.update(delete=[{"name": r.name, "purpose": r.purpose, "content": r.content, "adopted": r.adopted}
                            for r in delete],
                    remove=[{"id": n.id, "name": n.name, "applied": n.applied, "applied_ipv4": n.applied_ipv4}
                            for n in remove],
                    relays=relay_steps)
        state = await self.state()
        if state is not None:
            counter = await self.counter(state)
            total = counter.totals(WARN_DAYS)
            lines.append(f"the last {WARN_DAYS} days: {total.xhttp_old} XHTTP connection(s) with an old SNI, "
                         f"{total.subs_old} subscription(s) fetched through an old host — they stop working now")
        return len(delete) + len(remove) + len(relay_steps)

    async def _plan_of(self, run: WizardRun, digest: str) -> dict[str, Any]:
        plan = _load(await self.store.get_meta(META_PLAN))
        if plan is None or plan.get("run") != run.id:
            raise WizardError("нет плана бота", key="dom_err_no_plan")
        if digest and plan.get("digest") != digest:
            raise WizardError("план изменился", key="dom_err_plan_changed")
        return plan

    async def _journal_of(self, run_id: int) -> _Journal | None:
        data = _load(await self.store.get_meta(META_JOURNAL))
        if data is None or data.get("run") != run_id:
            return None
        return _Journal(run=run_id, stage=str(data.get("stage")), old=str(data.get("old")), new=str(data.get("new")),
                        created=list(data.get("created") or []), set_added=list(data.get("set_added") or []),
                        direct=data.get("direct") if isinstance(data.get("direct"), dict) else None,
                        origin=data.get("origin") if isinstance(data.get("origin"), dict) else None,
                        relays=list(data.get("relays") or []), deleted=list(data.get("deleted") or []),
                        set_removed=list(data.get("set_removed") or []))

    async def _journal(self, run: WizardRun) -> _Journal:
        stage, old, new, _zone = self._names(run)
        return await self._journal_of(run.id) or _Journal(run=run.id, stage=stage, old=old, new=new)

    async def _save(self, journal: _Journal) -> None:
        await self.store.set_meta(META_JOURNAL, journal.dump())

    async def dns_part(self, run: WizardRun, digest: str) -> dict[str, Any]:
        """add: the A records of the new names and the failover set's new names."""
        stage, old, new, _zone = self._names(run)
        try:
            plan = await self._plan_of(run, digest)
        except WizardError as exc:
            return {"ok": False, "text": str(exc)}
        main = str(plan.get("main") or "")
        journal = await self._journal(run)
        items: list[dict[str, str]] = []
        failed = False
        actor = run.started_by
        allowed = {main}
        done = {e["name"] for e in journal.created}
        for entry in plan.get("records") or []:
            name, purpose = str(entry["name"]), str(entry["purpose"])
            before = await self.records.get(name)
            if name not in done:
                journal.created.append({"name": name, "purpose": purpose, "owned_before": before is not None})
                await self._save(journal)
            try:
                write = await self._dns().upsert_a(actor, name, main, purpose=purpose, allowed=allowed)
            except ServiceError as exc:
                failed = True
                items.append(_item("red", "dns", f"{name}: {exc}"))
                continue
            items.append(_item("green", "dns", f"{name} → {main} ({write.change})"))
        added = {e["name"] for e in journal.set_added if e.get("id") is not None}
        for entry in plan.get("set_add") or []:
            name = str(entry["name"])
            if name in added:
                continue
            # Journaled before each step: a crash in between leaves nothing unknown.
            noted: dict[str, Any] = next((e for e in journal.set_added if e["name"] == name), {})
            if not noted:
                noted = {"name": name, "id": None, "cf_created": False, "record_id": None}
                journal.set_added.append(noted)
                await self._save(journal)
            try:
                record, change = await self._dns().write_a(name, main, allowed=allowed)
            except ServiceError as exc:
                failed = True
                items.append(_item("red", "dns", f"{name}: {exc}"))
                continue
            noted.update(cf_created=bool(noted.get("cf_created")) or change == "created", record_id=record.id)
            await self._save(journal)
            row = await self.failover.add_name(name, now=self.clock.now(), created_by=actor)
            if row is not None:
                noted["id"] = row.id
                await self._save(journal)
                await self.failover.record_applied(row.id, applied="normal", ipv4=main, now=self.clock.now())
            items.append(_item("green", "dns", f"{name} → {main} ({change}, a switched name)"))
        await self._refresh()
        await self._audit(actor, "domain_dns_applied", run.id, {"stage": stage, "old": old, "new": new,
                                                                "records": [i["text"] for i in items], "failed": failed})
        return {"ok": not failed, "items": items,
                "text": f"{sum(1 for i in items if i['level'] == 'green')} DNS change(s)" + (", some failed" if failed else "")}

    async def apply_part(self, run: WizardRun, digest: str) -> dict[str, Any]:
        stage, old, new, _zone = self._names(run)
        try:
            plan = await self._plan_of(run, digest)
        except WizardError as exc:
            return {"ok": False, "text": str(exc)}
        journal = await self._journal(run)
        items: list[dict[str, str]] = []
        actor = run.started_by
        if stage == "add" and plan.get("direct") and self.fallback is not None and actor is not None:
            before = await self.failover.direct_host()
            if journal.direct is None:
                journal.direct = {"before": before, "after": plan["direct"]}
                await self._save(journal)
            try:
                await self.fallback.set_direct_host(actor, str(plan["direct"]))
                items.append(_item("green", "links", f"direct links: {before} → {plan['direct']}"))
            except ServiceError as exc:
                items.append(_item("red", "links", f"direct links → {plan['direct']}: {exc}"))
                return {"ok": False, "items": items, "text": f"direct links: {exc}"}
        if stage == "add" and plan.get("origin"):
            before = await self.failover.get_setting(META_ORIGIN)
            if journal.origin is None:
                journal.origin = {"before": before, "after": plan["origin"]}
                await self._save(journal)
            await self.failover.set_setting(META_ORIGIN, str(plan["origin"]))
            items.append(_item("green", "relay", f"the relays' origin: {before} → {plan['origin']}"))
        for step in plan.get("relays") or []:
            ok, text = await self._relay_step(run, journal, step)
            items.append(_item("green" if ok else "red", "relay", text))
            if not ok:
                return {"ok": False, "items": items, "text": text}
        if stage == "finish":
            for entry in plan.get("remove") or []:
                if any(e["name"] == entry["name"] for e in journal.set_removed):
                    continue
                journal.set_removed.append(dict(entry))
                await self._save(journal)
                removed = await self.failover.remove_name(int(entry["id"]))
                items.append(_item("green", "dns", f"switched names: − {entry['name']}"
                                   + ("" if removed is not None else " (already gone)")))
            for entry in plan.get("delete") or []:
                if any(e["name"] == entry["name"] for e in journal.deleted):
                    continue
                journal.deleted.append(dict(entry))
                await self._save(journal)
                try:
                    if actor is None:
                        raise ServiceError("нет инициатора", key="err_insufficient_rights")
                    at_cf = await self._dns().delete_a(actor, str(entry["name"]))
                except ServiceError as exc:
                    items.append(_item("red", "dns", f"{entry['name']}: {exc}"))
                    return {"ok": False, "items": items, "text": f"{entry['name']}: {exc}"}
                items.append(_item("green", "dns", f"{entry['name']}: " + ("deleted" if at_cf else "no longer the bot's")))
        await self._refresh()
        await self._audit(actor, "domain_applied", run.id, {"stage": stage, "old": old, "new": new,
                                                            "changes": [i["text"] for i in items]})
        return {"ok": True, "items": items, "text": f"{len(items)} change(s)"}

    async def _relay_step(self, run: WizardRun, journal: _Journal, step: Mapping[str, Any]) -> tuple[bool, str]:
        if self.relays is None:
            return False, "no relay service"
        relay = await self.relays_repo.get_by_id(int(step["id"]))
        if relay is None or relay.agent is None:
            return False, f"relay {step['name']} is gone"
        key = (int(step["id"]), str(step["what"]))
        if key not in {(int(e["id"]), str(e["what"])) for e in journal.relays}:
            journal.relays.append(dict(step))
            await self._save(journal)
        try:
            if step["what"] == "forward":
                reply = await self.relays.change_forward(run.started_by, relay.id, target_host=str(step["after"]),
                                                         tcp=format_ports(relay.agent.tcp_ports),
                                                         udp=format_ports(relay.agent.udp_ports), system=run.started_by is None)
                live = reply.payload.get("live_target")
                return True, f"relay {relay.name} forwards to {step['after']} ({live or '—'})"
            reply = await self.relays.set_check_sni(None, relay.id, str(step["after"]))
            tls = reply.payload.get("tls")
            return True, f"relay {relay.name}: RELAY_CHECK_SNI={step['after']}, its TLS check " + (
                "verified main's certificate" if tls == "ok" else f"did not run ({tls or '?'}: 443 not forwarded)")
        except ServiceError as exc:
            return False, f"relay {relay.name} ({step['what']} → {step['after']}): {exc.key or exc}"

    async def _wait_doh(self, name: str, address: str) -> tuple[str, ...]:
        deadline = self.monotonic() + self.doh_wait
        while True:
            seen = _resolved(await self.doh(name))
            if seen == (address,) or self.monotonic() >= deadline:
                return seen
            await self.sleep(self.doh_interval)

    async def verify_part(self, run: WizardRun) -> dict[str, Any]:
        stage, _old, new, _zone = self._names(run)
        plan = _load(await self.store.get_meta(META_PLAN)) or {}
        journal = await self._journal_of(run.id)
        items: list[dict[str, str]] = []
        if stage == "add":
            main = str(plan.get("main") or "")
            names = [str(e["name"]) for e in (journal.created if journal else [])] + [
                str(e["name"]) for e in (journal.set_added if journal else [])]
            for name in sorted(set(names)):
                seen = await self._wait_doh(name, main)
                if seen == (main,):
                    items.append(_item("green", "doh", f"{name} → {main} for the public resolvers"))
                else:
                    items.append(_item("yellow", "doh", f"{name}: the public resolvers answer {', '.join(seen) or '—'} "
                                                        "(TTL 60: new names may lag)"))
        relays = [e for e in (journal.relays if journal else []) if e.get("what") == "sni"]
        if stage == "finish":
            # The certificate lost the old names: every relay already on the new SNI proves it.
            moved = {int(e["id"]) for e in relays}
            for relay in await self._agents():
                sni = self._check_sni_of(relay)
                if relay.id not in moved and sni and under(sni, new):
                    relays.append({"id": relay.id, "name": relay.name, "what": "sni", "after": sni})
        if not relays or self.relays is None:
            items.append(_item("yellow", "outside", "no relay checked the new name from outside: the host's own TLS "
                                                    "check only"))
            return {"ok": True, "items": items, "text": "checked on the host only — no relay with the new SNI"}
        good = 0
        for entry in relays:
            try:
                payload = (await self.relays.system_status(int(entry["id"]))).payload
            except ServiceError as exc:
                items.append(_item("red", "outside", f"relay {entry['name']}: its agent did not answer ({exc.key or exc})"))
                continue
            raw_check = payload.get("check")
            check: dict[str, Any] = raw_check if isinstance(raw_check, dict) else {}
            rc = check.get("rc")
            lines = [str(x) for x in check.get("lines") or []]
            passed = rc == 0 or (rc in (16, 17, 18) and only_input_filter_failures(lines))
            if payload.get("check_sni") == entry["after"] and passed:
                good += 1
                items.append(_item("green", "outside", f"relay {entry['name']}: its check with SNI {entry['after']} passes"))
            else:
                items.append(_item("red", "outside", f"relay {entry['name']}: SNI {payload.get('check_sni') or '—'}, "
                                                     f"check exit {rc}"))
        if not good:
            return {"ok": False, "items": items, "text": f"no relay's check passes with SNI {new}"}
        await self._audit(run.started_by, "domain_verified", run.id, {"stage": stage, "new": new, "relays": good})
        return {"ok": True, "items": items, "text": f"{good} relay(s) verify {new} from outside"}

    async def _refresh(self) -> None:
        with contextlib.suppress(Exception):
            if self.fallback is not None:
                await self.fallback.refresh_state()
        with contextlib.suppress(Exception):
            if self.relays is not None:
                await self.relays.refresh_catalog()

    # ── the end of a run ──────────────────────────────────────────────────────

    async def after_finish(self, run: WizardRun) -> str | None:
        """Success: the grace starts (add) or ends (finish). Anything else: the bot's writes
        back."""
        if run.mode != MODE:
            return None
        journal = await self._journal_of(run.id)
        plan = _load(await self.store.get_meta(META_PLAN))
        note: str | None = None
        stage, old, new, zone = (run.params.get(k, "") for k in ("stage", "old", "new", "zone"))
        old_zone = run.params.get("old_zone", "")
        if run.state == "succeeded":
            if stage == "add":
                await self.store.set_meta(META_STATE, json.dumps({
                    "state": "grace", "old": old, "new": new, "zone": zone, "since": self.clock.now(), "run": run.id,
                    **({"old_zone": old_zone} if old_zone else {}),
                }, sort_keys=True))
                note = i18n.t("dom_note_grace", old=old, new=new)
            else:
                await self.store.set_meta(META_STATE, json.dumps({
                    "state": "done", "old": old, "new": new, "zone": zone, "at": self.clock.now(), "run": run.id,
                }, sort_keys=True))
                await self.store.set_meta(META_SNI_COUNTS, "")
                await self.store.set_meta(META_SUB_HOSTS, "")
                note = i18n.t("dom_note_done", old=old, new=new)
            await self._audit(run.started_by, f"domain_{stage}_succeeded", run.id, {"old": old, "new": new})
        elif journal is not None and not journal.empty():
            note = await self._undo(journal, run.started_by)
        if journal is not None:
            await self.store.set_meta(META_JOURNAL, "")
        if plan is not None and plan.get("run") == run.id:
            await self.store.set_meta(META_PLAN, "")
        return note

    async def _undo(self, journal: _Journal, actor: int | None) -> str:
        """Every journaled write back (idempotent), in the reverse order."""
        restored: list[str] = []
        errors: list[str] = []
        if journal.origin is not None:
            await self.failover.set_setting(META_ORIGIN, str(journal.origin.get("before") or ""))
        for entry in reversed(journal.relays):
            step = {**entry, "before": entry["after"], "after": entry["before"]}
            if step["what"] == "sni" and not step["after"]:
                errors.append(f"relay {entry['name']}: RELAY_CHECK_SNI was not set before — left at {entry['after']}")
                continue
            ok, text = await self._relay_back(actor, step)
            (restored if ok else errors).append(text)
        if journal.direct is not None and self.fallback is not None and actor is not None:
            try:
                await self.fallback.set_direct_host(actor, journal.direct.get("before") or None)
                restored.append("direct links")
            except ServiceError as exc:
                errors.append(f"direct links: {exc}")
        for entry in reversed(journal.set_removed):
            if await self.failover.add_name(str(entry["name"]), now=self.clock.now(), created_by=actor) is not None:
                restored.append(str(entry["name"]))
        for entry in reversed(journal.deleted):
            try:
                if entry.get("content"):
                    await self._dns().upsert_a(actor, str(entry["name"]), str(entry["content"]),
                                               purpose=str(entry["purpose"]), allowed={str(entry["content"])})
                restored.append(str(entry["name"]))
            except ServiceError as exc:
                errors.append(f"{entry['name']}: {exc}")
        for entry in reversed(journal.set_added):
            try:
                if entry.get("id") is not None:
                    await self.failover.remove_name(int(entry["id"]))
                if entry.get("cf_created") and entry.get("record_id"):
                    dns = self._dns()
                    zone = await dns.zone(str(entry["name"]))
                    await dns.remove_record(zone.id, str(entry["record_id"]))
                restored.append(str(entry["name"]))
            except Exception as exc:
                errors.append(f"{entry['name']}: {type(exc).__name__}")
        for entry in reversed(journal.created):
            if entry.get("owned_before"):
                continue  # the bot owned it already (re-run): it stays as it is
            try:
                if actor is None:
                    raise ServiceError("нет инициатора", key="err_insufficient_rights")
                await self._dns().delete_a(actor, str(entry["name"]))
                restored.append(str(entry["name"]))
            except ServiceError as exc:
                errors.append(f"{entry['name']}: {exc}")
        await self._refresh()
        await self._audit(None, "domain_rolled_back", journal.run,
                          {"stage": journal.stage, "restored": restored, "errors": errors})
        if errors:
            return i18n.t("dom_note_undo_failed", n=len(restored), errors="; ".join(errors)[:600])
        return i18n.t("dom_note_undone", n=len(restored))

    async def _relay_back(self, actor: int | None, step: Mapping[str, Any]) -> tuple[bool, str]:
        if self.relays is None:
            return False, "no relay service"
        relay = await self.relays_repo.get_by_id(int(step["id"]))
        if relay is None or relay.agent is None:
            return False, f"relay {step['name']} is gone"
        try:
            if step["what"] == "forward":
                await self.relays.change_forward(actor, relay.id, target_host=str(step["after"]),
                                                 tcp=format_ports(relay.agent.tcp_ports),
                                                 udp=format_ports(relay.agent.udp_ports), system=actor is None)
            else:
                await self.relays.set_check_sni(None, relay.id, str(step["after"]))
        except ServiceError as exc:
            return False, f"relay {relay.name}: {exc.key or exc}"
        return True, f"relay {relay.name}"

    # ── the counter ───────────────────────────────────────────────────────────

    async def refresh_counts(self, *, force: bool = False) -> None:
        """What the host saw since the last look, into the database (throttled)."""
        now = self.monotonic()
        if not force and self._refreshed_at is not None and now - self._refreshed_at < REFRESH_MIN_SECONDS:
            return
        self._refreshed_at = now
        fresh = await self._read_stats()
        if fresh is not None:
            stored = _load(await self.store.get_meta(META_SNI_COUNTS)) or {}
            await self.store.set_meta(META_SNI_COUNTS, json.dumps(merge_sni_counts(stored, fresh), sort_keys=True))
        hosts = await asyncio.to_thread(read_sub_hosts, self.sub_hosts_file)
        if hosts is not None:
            stored_hosts = _load(await self.store.get_meta(META_SUB_HOSTS)) or {}
            await self.store.set_meta(META_SUB_HOSTS, json.dumps(merge_sub_hosts(stored_hosts, hosts), sort_keys=True))

    async def _read_stats(self) -> dict[str, Any] | None:
        if self.runner is None or not self.stats_helper.is_file():
            self._stats_error = "not_installed"
            return None
        try:
            result = await self.runner.run(self.stats_helper, ["--json"], timeout=STATS_TIMEOUT, max_output_chars=500_000)
        except Exception as exc:
            logger.info("vpn-bot-domain-stats could not run (%s)", type(exc).__name__)
            self._stats_error = type(exc).__name__
            return None
        data: dict[str, Any] | None = None
        for line in (result.stdout or "").splitlines():
            if line.startswith("{"):
                with contextlib.suppress(ValueError):
                    parsed = json.loads(line)
                    if isinstance(parsed, dict):
                        data = parsed
        if result.returncode != 0 or data is None:
            self._stats_error = f"exit {result.returncode}"
            return None
        self._stats_error = ""
        self._loglevel = str(data.get("loglevel") or "")
        days = data.get("days")
        return days if isinstance(days, dict) else {}

    async def counter(self, state: Mapping[str, Any]) -> Counter:
        old, new = str(state.get("old") or ""), str(state.get("new") or "")
        since = str(state.get("since") or "") or None
        sni = _load(await self.store.get_meta(META_SNI_COUNTS)) or {}
        subs = _load(await self.store.get_meta(META_SUB_HOSTS)) or {}
        keys = await self.failover.standalone_keys(DIRECT_TYPES, issued_before=since, with_relays=True) if since else []
        first = (since or "")[:10]
        recent = {day: hosts for day, hosts in subs.items() if day >= first}
        return Counter(days=day_counts(sni, subs, old, new, since=since), keys_old=len(keys),
                       owners_old=len({o for o, _k, _t in keys}), loglevel=self._loglevel, stats_error=self._stats_error,
                       recent_subs_old=subs_union(recent, old), recent_subs_new=subs_union(recent, new))

    # ── «обновите ключ» ───────────────────────────────────────────────────────

    async def notice_spec(self, actor_user_id: int) -> dict[str, Any] | None:
        await self.users.require_superadmin(actor_user_id)
        state = await self.state()
        if state is None:
            return None
        return {"reason": "domain", "host": state["new"], "old": state["old"], "types": list(DIRECT_TYPES),
                "issued_before": state.get("since"), "with_relays": True}

    async def send_notice(self, actor_user_id: int, *, on_stage: OnStage = nobody) -> NoticeResult:
        """«Обновите ключ» to every owner of a standalone key (direct or relay) issued before
        the grace — services/ip_change.py sends it (one message per owner, a button per key)."""
        if self.ip_change is None:
            raise ServiceError("смена IP не подключена", key="ipc_unavailable")
        spec = await self.notice_spec(actor_user_id)
        if spec is None:
            raise DomainChangeError("нет переезда", key="dom_err_no_grace")
        result = await self.ip_change.send_notice(actor_user_id, spec, on_stage=on_stage)
        await self._audit(actor_user_id, "domain_notice_sent", None, {"owners": result.owners, "keys": result.keys,
                                                                      "sent": result.sent, "failed": result.failed})
        return result

    async def _audit(self, actor: int | None, action: str, run_id: int | None, details: dict[str, object]) -> None:
        await self.audit.write_best_effort(
            actor_user_id=actor, action=action, entity_type=AuditEntityType.WIZARD if run_id else AuditEntityType.SYSTEM,
            entity_id=run_id, details=details,
        )


def grace_days(state: Mapping[str, Any] | None, now: datetime | None = None) -> int | None:
    """Whole days since the grace began (None: no grace)."""
    if not state or not state.get("since"):
        return None
    try:
        since = datetime.fromisoformat(str(state["since"]))
    except ValueError:
        return None
    if since.tzinfo is None:
        since = since.replace(tzinfo=timezone.utc)
    return max(0, ((now or datetime.now(timezone.utc)) - since) // timedelta(days=1))


async def domain_counter_loop(service: DomainChangeService, interval: int = COUNTER_INTERVAL_SECONDS) -> None:
    """During a grace: the counter refreshed every *interval* seconds."""
    while True:
        try:
            if await service.state() is not None:
                await service.refresh_counts(force=True)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Domain change counter failed (%s: %s)", type(exc).__name__, exc)
        await asyncio.sleep(interval)
