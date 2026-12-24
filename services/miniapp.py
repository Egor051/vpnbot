"""Where the page of the template editor is, and whether it can be opened (docs/miniapp.md).

The page is static and stands on GitHub Pages of this repository; nothing is served by the bot's own
server. The bot opens it only after it has seen for itself that the address answers over a valid
certificate, that the page is this one and that it speaks the bot's version of the exchange
(services/miniapp_state.py). Whatever is wrong is kept with its reason; the template's text and file
work without the page.

An own domain is optional and led by a wizard, whose place is kept in the database:

    github   the owner adds the name in the repository's settings (a token that could do it is neither
             asked for nor kept). FIRST there, then in DNS: a name that points at GitHub Pages before
             anybody took it there can be taken by somebody else's repository;
    dns      the bot's Cloudflare token sees the zone: a CNAME is written through DnsService (plan,
             TOTP), never over another record. Otherwise the owner writes it;
    wait     DNS, the certificate and the page are looked at in the background, rarer with time, for
             up to a day; all of it there: the bot uses the new address;
    leave    the way back: the bot's own record first, the domain in the settings after it; then the
             free address is looked at until it answers itself.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import asdict, dataclass, replace
from typing import Any, Protocol
from urllib.parse import urlsplit

from adapters.cloudflare_dns import DnsRecord, DnsZone, DohAnswer, RecordSpec
from adapters.https_probe import Answer, ask
from models.enums import AuditEntityType
from services.audit import AuditService
from services.dns import DnsService, RecordPlan
from services.errors import InvalidOperation, NotFound, ServiceError
from services.miniapp_state import PROTOCOL, URL_MAX, page_url
from services.users import UserService
from utils.dns_names import is_dns_name

logger = logging.getLogger(__name__)

# The repository the page is published from (.github/workflows/pages.yml), as in scripts/install.sh.
REPO = "Egor051/vpnbot"
_OWNER, _, _NAME = REPO.lower().partition("/")
PAGES_HOST = f"{_OWNER}.github.io"
FREE_ADDRESS = f"https://{PAGES_HOST}/{_NAME}/"
PAGES_SETTINGS = f"https://github.com/{REPO}/settings/pages"

META_STATE = "miniapp"
MARKER = "miniapp.json"
APP = "vpnbot-template-editor"
USER_AGENT = "vpnbot-miniapp-check"
ASK_SECONDS = 15.0
ASK_BYTES = 4096

# The next look at an address that answers, and at one that does not.
GOOD_SECONDS = 6 * 3600
BAD_SECONDS = 1800
# Older than this, the page is looked at again before it is opened.
FRESH_SECONDS = 600
WAIT_SECONDS = 86400
# (the wait is younger than, look every): the last one holds to the end.
PACE = ((600, 60), (3600, 300), (WAIT_SECONDS, 900))

GITHUB, DNS, WAIT, LEAVE = STEPS = ("github", "dns", "wait", "leave")
# Why a page cannot be opened (i18n ``mapp_off_<fault>``).
REASONS = ("off", "moved", "tls", "network", "status", "foreign", "protocol")
# What the wait for an own domain still lacks before that (i18n ``mapp_wait_<found>``).
DNS_NONE, DNS_OTHER = "dns", "dns_other"
RECORD_TYPES = ("A", "AAAA", "CNAME", "MX", "TXT")


class MetaStore(Protocol):
    async def get_meta(self, key: str) -> str | None: ...

    async def set_meta(self, key: str, value: str) -> None: ...


class MiniAppError(InvalidOperation):
    """The page cannot be opened or its address changed: the key and its arguments say why."""


def _bad(key: str, **params: object) -> MiniAppError:
    return MiniAppError(key, key=key, params=params)


# ── what is kept ─────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class PageCheck:
    """The last look at the address in use. *fault*: ``""`` — it can be opened, else of :data:`REASONS`."""

    at: int = 0
    fault: str = "off"
    seen: str = ""

    @property
    def ok(self) -> bool:
        return self.at > 0 and not self.fault


@dataclass(frozen=True, slots=True)
class Wizard:
    """*since*: when this step began; *at*, *found*: the last look and what it lacked; *over*: the day
    is up, nothing is looked at any more. *chat_id*, *message_id*: where the wait is shown."""

    step: str
    name: str
    actor: int
    since: int
    at: int = 0
    found: str = ""
    seen: str = ""
    over: bool = False
    chat_id: int = 0
    message_id: int = 0


@dataclass(frozen=True, slots=True)
class OwnRecord:
    """The CNAME the bot wrote, and nobody else: the only one it may delete."""

    zone_id: str
    zone: str
    id: str
    name: str


@dataclass(frozen=True, slots=True)
class MiniAppState:
    """``schema_meta`` ``miniapp``. *host*: the own domain in use, ``""`` — the free address."""

    host: str = ""
    check: PageCheck = PageCheck()
    wizard: Wizard | None = None
    record: OwnRecord | None = None

    @property
    def address(self) -> str:
        return f"https://{self.host}/" if self.host else FREE_ADDRESS

    @property
    def name(self) -> str:
        """The own domain: in use, on the way in or out; ``""`` — there is none."""
        return self.host or (self.wizard.name if self.wizard is not None else self.record.name if self.record is not None else "")

    @property
    def moving(self) -> bool:
        """An own domain is being connected: GitHub may already send the free address to it, and its
        certificate is not there yet."""
        return self.wizard is not None and self.wizard.step in (DNS, WAIT)

    @property
    def ready(self) -> bool:
        return self.check.ok and not self.moving

    def as_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True)


def read_state(raw: str | None) -> MiniAppState:
    """The stored state; one that cannot be read is the free address, not looked at yet."""
    try:
        data = json.loads(raw) if raw else {}
        wizard = Wizard(**data["wizard"]) if data.get("wizard") else None
        if wizard is not None and (wizard.step not in STEPS or not is_dns_name(wizard.name)):
            raise ValueError("the wizard")
        host = str(data.get("host") or "")
        if host and not is_dns_name(host):
            raise ValueError("the host")
        return MiniAppState(host, PageCheck(**data.get("check") or {}), wizard, OwnRecord(**data["record"]) if data.get("record") else None)
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        logger.warning("schema_meta %s cannot be read (%s): the free address", META_STATE, type(exc).__name__)
        return MiniAppState()


# ── looking ──────────────────────────────────────────────────────────────────


Ask = Callable[..., Awaitable[Answer]]


def judge(answer: Answer) -> tuple[str, str]:
    """What the answer for :data:`MARKER` says of the page: (one of :data:`REASONS` or ``""``, what was seen: a host, a status, versions)."""
    if answer.failed == "size":
        return "foreign", ""
    if answer.failed:
        return ("tls" if answer.failed == "tls" else "network"), answer.failed
    if 300 <= answer.status < 400:
        return "moved", (urlsplit(answer.location).hostname or "")[:253]
    if answer.status == 404:
        return "off", ""
    if answer.status != 200:
        return "status", str(answer.status)
    try:
        said = json.loads(answer.body)
        app, protocols = said["app"], [p for p in said["protocols"] if type(p) is int]
    except (ValueError, TypeError, KeyError):
        return "foreign", ""
    if app != APP:
        return "foreign", ""
    return ("", "") if PROTOCOL in protocols else ("protocol", ", ".join(map(str, protocols[:5])))


def pace(age: int) -> int:
    """How long to wait for the next look, *age* seconds into a wait."""
    return next((every for younger, every in PACE if age < younger), PACE[-1][1])


@dataclass(frozen=True, slots=True)
class NameCheck:
    """*related*: a name the VPN is reached by whose domain it shares, if any."""

    name: str
    related: str = ""


@dataclass(frozen=True, slots=True)
class DnsStep:
    """*plan*: the record to write; None with *there*: it is there already; None without: the token
    sees no such zone (or there is none), the owner writes the record."""

    plan: RecordPlan | None = None
    there: bool = False


class MiniAppService:
    def __init__(
        self, *, store: MetaStore, users: UserService, audit: AuditService, dns: DnsService | None,
        doh: Callable[[str], Awaitable[list[DohAnswer]]], sni: str = "", enabled: bool = True,
        cert_names: Callable[[], Sequence[str] | None] = lambda: None,
        site_domain: Callable[[], Awaitable[str | None]] | None = None,
        ask: Ask = ask, clock: Callable[[], float] = time.time,
    ) -> None:
        self.store = store
        self.users = users
        self.audit = audit
        self.dns = dns
        self.doh = doh
        self.sni = sni.strip().lower()
        self.enabled = enabled
        self.cert_names = cert_names
        self.site_domain = site_domain
        self.ask = ask
        self.clock = clock
        # Runs a look in the background; shows the wait in its message; says how it ended (bot/app.py).
        self.spawn: Callable[[Awaitable[None]], object] | None = None
        self.show: Callable[[MiniAppState], Awaitable[None]] | None = None
        self.tell: Callable[[str, Wizard], Awaitable[None]] | None = None
        self._writing = asyncio.Lock()
        self._looking = asyncio.Lock()

    def _now(self) -> int:
        return int(self.clock())

    async def state(self) -> MiniAppState:
        return read_state(await self.store.get_meta(META_STATE))

    async def _change(self, change: Callable[[MiniAppState], MiniAppState]) -> MiniAppState:
        """*change* applied to what is stored NOW: a look takes seconds, the owner may have pressed something."""
        async with self._writing:
            old = await self.state()
            new = change(old)
            if new != old:
                await self.store.set_meta(META_STATE, new.as_json())
            return new

    async def _audit(self, actor: int, action: str, **details: object) -> None:
        await self.audit.write_best_effort(actor_user_id=actor, action=action, entity_type=AuditEntityType.SYSTEM, entity_id=None,
                                           details=details)

    # ── the page ─────────────────────────────────────────────────────────────

    async def _look(self, address: str) -> tuple[str, str]:
        return judge(await self.ask(address + MARKER, seconds=ASK_SECONDS, max_bytes=ASK_BYTES, user_agent=USER_AGENT))

    async def _check(self) -> MiniAppState:
        address = (await self.state()).address
        fault, seen = await self._look(address)
        check = PageCheck(self._now(), fault, seen)
        return await self._change(lambda state: replace(state, check=check) if state.address == address else state)

    async def ready(self) -> bool:
        """The editor's button is shown."""
        return self.enabled and (await self.state()).ready

    async def recheck(self, actor_user_id: int) -> MiniAppState:
        """«Проверить сейчас»: the page, or what the wizard waits for."""
        await self.users.require_superadmin(actor_user_id)
        state = await self.state()
        if state.wizard is not None and state.wizard.step in (WAIT, LEAVE) and not state.wizard.over:
            async with self._looking:
                return await self._wait_round(state.wizard)
        return await self._check()

    async def open_url(self, actor_user_id: int, page: dict[str, Any]) -> str:
        """The address the editor opens with *page* (services/miniapp_state.py ``page_state``)."""
        await self.users.require_superadmin(actor_user_id)
        state = await self.state()
        if state.moving:
            raise _bad("mapp_err_moving")
        if not state.check.ok or self._now() - state.check.at > FRESH_SECONDS:
            state = await self._check()
        if not state.ready:
            raise _bad(f"mapp_off_{state.check.fault}", seen=state.check.seen)
        url = page_url(state.address, page)
        if len(url) > URL_MAX:
            raise _bad("mapp_err_long")
        return url

    # ── the background ───────────────────────────────────────────────────────

    def _due(self, state: MiniAppState) -> bool:
        now, wizard = self._now(), state.wizard
        if wizard is not None and wizard.step in (WAIT, LEAVE) and not wizard.over:
            return now - wizard.at >= pace(now - wizard.since)
        if state.moving:
            return False
        return now - state.check.at >= (GOOD_SECONDS if state.check.ok else BAD_SECONDS)

    async def tick(self) -> bool:
        """A tick hook of the wizard's monitor; it never asks for the short interval."""
        if self.enabled and not self._looking.locked() and self._due(await self.state()):
            work = self.run_due()
            if self.spawn is not None:
                self.spawn(work)
            else:
                await work
        return False

    async def run_due(self) -> None:
        if self._looking.locked():
            return
        async with self._looking:
            state = await self.state()
            if not self._due(state):
                return
            if state.wizard is not None and state.wizard.step in (WAIT, LEAVE) and not state.wizard.over:
                await self._wait_round(state.wizard)
            else:
                await self._check()

    async def _wait_round(self, wizard: Wizard) -> MiniAppState:
        """One look at what *wizard* waits for: kept, shown in its message, and the end of the wait."""
        found, seen = await (self._own_ready(wizard.name) if wizard.step == WAIT else self._look(FREE_ADDRESS))
        now = self._now()
        over = bool(found) and now - wizard.since >= WAIT_SECONDS
        ended = "" if found and not over else "over" if over else "done" if wizard.step == WAIT else "back"

        def looked(state: MiniAppState) -> MiniAppState:
            if not _same(state.wizard, wizard):
                return state  # cancelled or begun anew meanwhile
            assert state.wizard is not None
            if found:
                return replace(state, wizard=replace(state.wizard, at=now, found=found, seen=seen, over=over))
            return replace(state, host=wizard.name if wizard.step == WAIT else "", check=PageCheck(now, ""), wizard=None)

        before = await self.state()
        after = await self._change(looked)
        if not _same(before.wizard, wizard) or before.wizard is None:
            return after
        if ended == "done":
            await self._audit(wizard.actor, "miniapp_domain_on", name=wizard.name)
        if self.show is not None and after.wizard is not None:
            await self.show(after)
        if ended and self.tell is not None:
            await self.tell(ended, after.wizard or before.wizard)
        return after

    async def _own_ready(self, name: str) -> tuple[str, str]:
        """What the own domain still lacks: DNS, then the certificate, then the page."""
        here, there = await self._addresses(name), await self._addresses(PAGES_HOST)
        if not here:
            return DNS_NONE, ""
        if there and not here & there:
            return DNS_OTHER, ""
        return await self._look(f"https://{name}/")

    async def _addresses(self, name: str) -> set[str]:
        return {address for answer in await self.doh(name) for address in answer.addresses}

    async def shown_at(self, chat_id: int, message_id: int) -> None:
        """The message the wait is shown in from now on."""
        await self._change(lambda state: state if state.wizard is None else replace(
            state, wizard=replace(state.wizard, chat_id=chat_id, message_id=message_id)))

    # ── an own domain: the name ──────────────────────────────────────────────

    async def check_name(self, actor_user_id: int, typed: str) -> NameCheck:
        """Whether the page may stand at the name *typed*; :class:`MiniAppError` says why not."""
        await self.users.require_superadmin(actor_user_id)
        name = typed.strip().lower().removeprefix("https://").rstrip("/.")
        if not is_dns_name(name) or len(name) > 200:
            raise _bad("mapp_err_name")
        if name == PAGES_HOST or name.endswith(".github.io"):
            raise _bad("mapp_err_name_github")
        if name.count(".") < 2:
            raise _bad("mapp_err_name_apex", name=name)
        index = await self.dns.impact_index() if self.dns is not None else None
        ours = {self.sni, *(index.owners if index else ()), *(index.dependents if index else ())} - {""}
        site = await self._site()
        if name in ours:
            raise _bad("mapp_err_name_bot", name=name)
        if name in (self.cert_names() or ()):
            raise _bad("mapp_err_name_cert", name=name)
        if site and name in (site, f"www.{site}"):
            raise _bad("mapp_err_name_site", name=name)
        await self._free(name)
        family = name.split(".")[-2:]
        related = sorted(other for other in {*ours, site or ""} if other and other.split(".")[-2:] == family)
        return NameCheck(name, related[0] if related else "")

    async def _site(self) -> str | None:
        if self.site_domain is None:
            return None
        try:
            return (await self.site_domain() or "").strip().lower() or None
        except ServiceError:
            return None  # not installed, or it does not know: DNS says whether the name is taken

    async def _zone(self, name: str) -> DnsZone | None:
        """The zone of *name*; None when there is no token or it does not see the zone."""
        if self.dns is None or not self.dns.token_set():
            return None
        try:
            return await self.dns.zone(name)
        except InvalidOperation as exc:
            if exc.key in ("dns_err_no_zone", "dns_err_no_token"):
                return None
            raise

    async def _records(self, name: str) -> list[DnsRecord]:
        assert self.dns is not None
        return [record for rtype in RECORD_TYPES for record in await self.dns.records(name, rtype)]

    async def _free(self, name: str) -> bool:
        """Whether the record is still to be written. Another record of the name is never replaced."""
        zone = await self._zone(name)
        if zone is None:
            here, there = await self._addresses(name), await self._addresses(PAGES_HOST)
            if here and not here & there:
                raise _bad("mapp_err_name_taken", name=name, record=", ".join(sorted(here)[:3]))
            return not here
        if zone.name == name:
            raise _bad("mapp_err_name_apex", name=name)
        held = await self._records(name)
        if not held:
            return True
        if len(held) == 1 and _points_at_pages(held[0]):
            return False
        first = next(record for record in held if not _points_at_pages(record))
        raise _bad("mapp_err_name_taken", name=name, record=f"{first.type} {first.content}"[:120])

    # ── an own domain: the steps ─────────────────────────────────────────────

    async def begin(self, actor_user_id: int, name: str) -> MiniAppState:
        """The name is fine: the owner's step at GitHub."""
        checked = (await self.check_name(actor_user_id, name)).name
        now = self._now()

        def begun(state: MiniAppState) -> MiniAppState:
            if state.host or state.record is not None or (state.wizard is not None and state.wizard.step != GITHUB):
                raise _bad("mapp_err_busy")
            return replace(state, wizard=Wizard(GITHUB, checked, actor_user_id, now))

        return await self._change(begun)

    async def _at(self, *steps: str) -> Wizard:
        wizard = (await self.state()).wizard
        if wizard is None or wizard.step not in steps:
            raise _bad("mapp_err_step")
        return wizard

    async def at_github(self, name: str) -> bool:
        """Whether GitHub Pages knows *name*: the free address leads to it, or GitHub's own server
        answers for it — asked directly, the name is not in DNS yet."""
        answer = await self.ask(FREE_ADDRESS + MARKER, seconds=ASK_SECONDS, max_bytes=ASK_BYTES, user_agent=USER_AGENT)
        if 300 <= answer.status < 400 and urlsplit(answer.location).hostname == name:
            return True
        answer = await self.ask(f"http://{name}/{MARKER}", via=PAGES_HOST, seconds=ASK_SECONDS, max_bytes=ASK_BYTES, user_agent=USER_AGENT)
        if 300 <= answer.status < 400:
            return urlsplit(answer.location).hostname == name
        return not answer.failed and not judge(answer)[0]

    async def github_done(self, actor_user_id: int, *, sure: bool = False) -> DnsStep:
        """«Готово»: the domain is added at GitHub. *sure*: go on although the bot does not see it."""
        await self.users.require_superadmin(actor_user_id)
        wizard = await self._at(GITHUB, DNS)
        if wizard.step == GITHUB and not sure and not await self.at_github(wizard.name):
            raise _bad("mapp_err_github", name=wizard.name)
        step = await self._dns_step(actor_user_id, wizard.name)
        await self._step(wizard, WAIT if step.plan is None else DNS)
        return step

    async def _dns_step(self, actor_user_id: int, name: str) -> DnsStep:
        if not await self._free(name):
            return DnsStep(there=True)
        zone = await self._zone(name)
        if zone is None or self.dns is None:
            return DnsStep()
        return DnsStep(await self.dns.plan_create(actor_user_id, zone, RecordSpec("CNAME", name, PAGES_HOST)))

    async def _step(self, wizard: Wizard, step: str) -> MiniAppState:
        now = self._now()

        def moved(state: MiniAppState) -> MiniAppState:
            if not _same(state.wizard, wizard):
                raise _bad("mapp_err_step")
            return replace(state, wizard=Wizard(step, wizard.name, wizard.actor, now))

        return await self._change(moved)

    async def write_record(self, actor_user_id: int) -> MiniAppState:
        """The CNAME, as the plan showed it (the TOTP is the handler's); then the wait."""
        await self.users.require_superadmin(actor_user_id)
        wizard = await self._at(DNS)
        step = await self._dns_step(actor_user_id, wizard.name)
        if step.plan is None:
            return await self._step(wizard, WAIT)
        assert self.dns is not None
        change = await self.dns.apply(actor_user_id, step.plan)
        if change.record is not None:
            # Kept before anything else: only a record that is known to be the bot's can be taken back.
            own = OwnRecord(step.plan.zone.id, step.plan.zone.name, change.record.id, wizard.name)
            await self._change(lambda state: replace(state, record=own))
        if not change.verified:
            raise _bad("mapp_err_record", name=wizard.name)
        return await self._step(wizard, WAIT)

    async def repeat(self, actor_user_id: int) -> MiniAppState:
        """The day was up: another one."""
        await self.users.require_superadmin(actor_user_id)
        wizard = await self._at(WAIT, LEAVE)
        return await self._step(wizard, wizard.step)

    async def cancel(self, actor_user_id: int) -> bool:
        """Before anything was written. False: there is a record or a wait, :meth:`leave` it is."""
        await self.users.require_superadmin(actor_user_id)
        state = await self.state()
        if state.record is not None or state.host or (state.wizard is not None and state.wizard.step == WAIT):
            return False
        await self._change(lambda now: replace(now, wizard=None) if now.record is None and not now.host else now)
        return True

    # ── the way back ─────────────────────────────────────────────────────────

    async def leave_plan(self, actor_user_id: int) -> RecordPlan | None:
        """What is deleted in DNS: the bot's own record while it is as the bot wrote it, else nothing."""
        await self.users.require_superadmin(actor_user_id)
        state = await self.state()
        if not state.name:
            raise _bad("mapp_err_step")
        own = state.record
        if own is None or self.dns is None or not self.dns.token_set():
            return None
        try:
            plan = await self.dns.plan_delete(actor_user_id, DnsZone(own.zone_id, own.zone), own.id)
        except NotFound:
            return None
        return plan if plan.before is not None and plan.before.name == own.name and _points_at_pages(plan.before) else None

    async def leave(self, actor_user_id: int) -> MiniAppState:
        """The bot's record goes (the TOTP is the handler's), then the free address is waited for."""
        plan = await self.leave_plan(actor_user_id)
        name = (await self.state()).name
        if plan is not None:
            assert self.dns is not None
            change = await self.dns.apply(actor_user_id, plan)
            if not change.verified:
                raise _bad("mapp_err_record_left", name=name)
        now = self._now()
        state = await self._change(lambda _: MiniAppState(wizard=Wizard(LEAVE, name, actor_user_id, now)))
        await self._audit(actor_user_id, "miniapp_domain_off", name=name, record_deleted=plan is not None)
        return state


def _points_at_pages(record: DnsRecord) -> bool:
    return record.type == "CNAME" and record.content.lower().rstrip(".") == PAGES_HOST


def _same(stored: Wizard | None, known: Wizard) -> bool:
    return stored is not None and (stored.step, stored.name, stored.since) == (known.step, known.name, known.since)
