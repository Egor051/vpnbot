"""Who installs the security updates: Ubuntu (unattended-upgrades, the default) or the bot
(docs/packages.md#who-installs-the-security-updates).

On every host it is one file of apt's configuration that scripts/vpn-pkg-security writes and
removes; this module keeps what the admin CHOSE (``schema_meta`` ``packages_security``) and brings
it to the hosts: main through the wizard's ``packages`` mode (``owner=``/``choice=``), a relay
through its agent (``pkg-security``, agent 20). A choice is its owner and its time. A host says in
its packages summary which choice it carries out, so what is left to do is always computed, never
remembered: a relay that could not be reached, or whose agent is too old, gets the choice later
(:meth:`SecurityOwner.tick`), across a restart of the bot.

The guard is the host's own (vpn-pkg-security.timer, without the bot): a week with security updates
waiting and none installed, and the host gives them back to Ubuntu. The bot does not take them again
— only the admin does, with a new choice — and tells about it at the first opportunity.

While the bot installs, the mode IS «auto security» (:meth:`PackagesService.settings`); the stored
one stays untouched and is in force again as soon as Ubuntu installs. ``auto``: what the bot
installs without asking — every security update, all but the 🔴 ones (the default), only the 🟢.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Protocol

from models.dto import Relay, WizardRun
from models.enums import AuditEntityType
from services.errors import InvalidOperation, ServiceError
from services.relays import AGENT_SECURITY, RelayAgentError, agent_older_than
from services.service_text import ServiceText, service_text
from utils.redact import redact_value

if TYPE_CHECKING:
    from services.packages import HostPackages, PackagesService

logger = logging.getLogger(__name__)

META_SECURITY = "packages_security"
UBUNTU, BOT = OWNERS = ("ubuntu", "bot")
# What the bot installs without asking → the scope of its run (scripts/vpn-pkg-update SCOPES).
AUTO_SCOPES = {"all": "security", "nored": "security-nored", "green": "security-green"}
AUTO = tuple(AUTO_SCOPES)
DEFAULT_AUTO = "nored"
# The guard is told of this long before it acts.
REMIND_SECONDS = 2 * 86400
# A relay that answered «no» is not asked again on its own for as long.
RETRY_SECONDS = 86400
# The report of main's run waits this long for the relays.
RELAYS_WAIT = 45.0
MAX_RELAYS = 64
STATES = ("bot", "ubuntu", "nobody", "beaten", "restored", "waits", "failed", "outdated")


class RelaySecurity(Protocol):
    async def managed_relays(self) -> list[Relay]: ...

    async def packages_security(self, actor_user_id: int | None, relay_id: int, owner: str, choice: int) -> dict[str, Any]: ...

    async def record_packages(self, relay_id: int, summary: Mapping[str, Any]) -> bool: ...


@dataclass(frozen=True, slots=True)
class HostSecurity:
    """What a host says of itself (security.json of scripts/vpn-pkg-security)."""

    owner: str
    choice: int = 0
    # When its guard gives the job back if nothing is installed (0: nothing waits), and when it did.
    due_at: int = 0
    restored_at: int = 0
    why: str = ""
    names: tuple[str, ...] = ()
    installed: bool = False
    # unattended-upgrades installs by itself, as apt said at *at*.
    enabled: bool = False
    at: int = 0


@dataclass(frozen=True, slots=True)
class SecurityChoice:
    """The admin's choice. *at* 0: nobody has chosen — the hosts are left as they are."""

    owner: str = UBUNTU
    at: int = 0
    auto: str = DEFAULT_AUTO
    # main's wizard run of this choice (0: none was started yet).
    run: int = 0
    # The relays this choice could not reach at first: told when it reaches them.
    waited: tuple[int, ...] = ()
    # The relays that answered «no» → when, and what they said.
    failed: Mapping[int, tuple[int, ServiceText]] = field(default_factory=dict)

    @property
    def scope(self) -> str:
        """What the bot's automatic run installs."""
        return AUTO_SCOPES[self.auto] if self.owner == BOT else "security"

    def as_json(self) -> str:
        return json.dumps({
            "owner": self.owner, "at": self.at, "auto": self.auto, "run": self.run, "waited": list(self.waited),
            "failed": {str(i): {"at": at, "error": str(error), "error_msg": error.msg, "error_args": dict(error.args)}
                       for i, (at, error) in self.failed.items()}}, sort_keys=True)


@dataclass(frozen=True, slots=True)
class HostState:
    """One line of the screen: *state* is one of STATES."""

    name: str
    relay_id: int | None
    state: str
    facts: HostSecurity | None = None
    error: ServiceText = field(default_factory=lambda: ServiceText(""))


def _number(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def read_choice(raw: str | None) -> SecurityChoice:
    """The stored choice; anything damaged reads as «nobody has chosen»."""
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    at = _number(data.get("at"))
    waited, failed = data.get("waited"), data.get("failed")
    kept: dict[int, tuple[int, ServiceText]] = {}
    for key, one in list(failed.items())[:MAX_RELAYS] if isinstance(failed, dict) else ():
        if str(key).isdigit() and isinstance(one, dict):
            kept[int(key)] = (_number(one.get("at")), service_text(one, "error"))
    return SecurityChoice(
        owner=BOT if at and data.get("owner") == BOT else UBUNTU, at=at,
        auto=str(data["auto"]) if data.get("auto") in AUTO else DEFAULT_AUTO, run=_number(data.get("run")),
        waited=tuple(i for i in waited[:MAX_RELAYS] if _number(i)) if isinstance(waited, list) else (), failed=kept)


def host_security(data: object) -> HostSecurity | None:
    """security.json (main), or ``security`` of a relay's summary; None: no choice ever came there."""
    if not isinstance(data, Mapping) or not _number(data.get("at")):
        return None
    names = data.get("names")
    return HostSecurity(
        owner=BOT if data.get("owner") == BOT else UBUNTU,
        **{key: _number(data.get(key)) for key in ("choice", "due_at", "restored_at", "at")},
        why=str(data.get("why") or "")[:16],
        names=tuple(str(n)[:64] for n in names[:5]) if isinstance(names, list) else (),
        installed=data.get("installed") is True, enabled=data.get("enabled") is True)


def needs(choice: SecurityChoice, facts: HostSecurity | None) -> bool:
    """Whether the host still has to be told of *choice*. Ubuntu is what a host does by itself: only
    one the bot installs on has something to change then."""
    if not choice.at:
        return False
    if choice.owner == BOT:
        return facts is None or facts.choice < choice.at
    return facts is not None and facts.owner == BOT and facts.choice < choice.at


def state_of(choice: SecurityChoice, facts: HostSecurity | None, *, unattended: bool, outdated: bool = False,
             failed: bool = False) -> str:
    """Who installs on the host now, or why the choice is not there yet (STATES). *unattended*: what
    its last check says, for a host no choice ever came to."""
    if needs(choice, facts):
        return "outdated" if outdated else "failed" if failed else "waits"
    if facts is None:
        return "ubuntu" if unattended else "nobody"
    if facts.owner == BOT:
        return "beaten" if facts.enabled else "bot"
    if facts.restored_at and choice.owner == BOT:
        return "restored"
    return "ubuntu" if facts.enabled else "nobody"


def host_state_text(host: HostState) -> str:
    """«he2 — ставит бот» (plain text: the screen and the report of a run)."""
    from i18n import t
    from utils.display_time import when

    facts = host.facts
    return t(f"packages_security_state_{host.state}", name=host.name,
             when=when(facts.restored_at) if facts is not None and facts.restored_at else "—")


class SecurityOwner:
    """The choice of a :class:`services.packages.PackagesService` and its way to the hosts."""

    def __init__(self, packages: PackagesService) -> None:
        self.packages = packages
        self._lock = asyncio.Lock()
        # The pass over the relays that runs now, or ran last.
        self._pass: asyncio.Task[None] | None = None

    # ── the choice ───────────────────────────────────────────────────────────
    async def choice(self) -> SecurityChoice:
        return read_choice(await self.packages.store.get_meta(META_SECURITY))

    async def _store(self, choice: SecurityChoice) -> None:
        await self.packages.store.set_meta(META_SECURITY, choice.as_json())

    async def choose(self, actor_user_id: int, owner: str, seen_at: int, *, chat_id: int | None = None,
                     message_id: int | None = None) -> WizardRun:
        """*owner* installs from now on: main at once (the wizard's run, which is returned), the relays in
        the background. *seen_at*: the choice in force when the admin saw the plan — another one
        since then, and nothing happens. TOTP is the handler's."""
        packages = self.packages
        await packages.users.require_superadmin(actor_user_id)
        if owner not in OWNERS:
            raise InvalidOperation("owner: bot | ubuntu", key="packages_security_bad")
        if packages.wizard is None:
            raise ServiceError("мастер не подключён", key="wizard_not_installed")
        hosts = await self.hosts()
        async with self._lock:
            before = await self.choice()
            if seen_at != before.at:
                raise InvalidOperation("выбор уже изменился", key="packages_security_stale")
            # Later than any choice a host knows, whatever the clock says.
            known = max((h.facts.choice for h in hosts if h.facts is not None), default=0)
            choice = SecurityChoice(owner, max(int(packages.clock()), before.at + 1, known + 1), before.auto)
            await self._store(choice)
            try:
                run = await packages.wizard.start(
                    actor_user_id, "packages", {"owner": owner, "choice": str(choice.at)}, chat_id=chat_id,
                    message_id=message_id, confirmed=True)
            except BaseException:
                await self._store(before)
                raise
            await self._store(replace(choice, run=run.id))
        await packages.audit.write_best_effort(
            actor_user_id=actor_user_id, action="packages_security_changed", entity_type=AuditEntityType.WIZARD,
            entity_id=run.id, details={"owner": owner, "before": before.owner, "auto": choice.auto})
        self._bring_soon(actor_user_id)
        return run

    async def set_auto(self, actor_user_id: int, auto: str) -> SecurityChoice:
        """What the bot installs without asking. TOTP is the handler's."""
        await self.packages.users.require_superadmin(actor_user_id)
        if auto not in AUTO:
            raise InvalidOperation("auto: all | nored | green", key="packages_security_bad")
        async with self._lock:
            before = await self.choice()
            choice = replace(before, auto=auto)
            await self._store(choice)
        if before.auto != auto:
            await self.packages.audit.write_best_effort(
                actor_user_id=actor_user_id, action="packages_security_auto", entity_type=AuditEntityType.WIZARD,
                entity_id="packages", details={"auto": auto, "before": before.auto})
        return choice

    # ── the hosts ────────────────────────────────────────────────────────────
    async def hosts(self, choice: SecurityChoice | None = None) -> list[HostState]:
        """main and every managed relay, as each stands to the choice."""
        packages = self.packages
        choice = choice or await self.choice()
        main = await packages.main()
        facts = await packages.main_security()
        state = state_of(choice, facts, unattended=main is not None and main.unattended)
        if state == "waits" and choice.run and not await self._runs(choice.run):
            state = "failed"  # the wizard's report said why
        out = [HostState("main", None, state, facts)]
        for relay, host in await packages.relays_overview():
            failure = choice.failed.get(relay.id)
            state = state_of(choice, host.guard if host is not None else None, unattended=host is not None and host.unattended,
                             outdated=agent_older_than(relay.agent, AGENT_SECURITY), failed=failure is not None)
            out.append(HostState(relay.name, relay.id, state, host.guard if host is not None else None,
                                 failure[1] if failure is not None else ServiceText("")))
        return out

    async def _runs(self, run_id: int) -> bool:
        wizard = self.packages.wizard
        active = await wizard.active() if wizard is not None else None
        return active is not None and active.id == run_id

    # ── its way to the hosts ─────────────────────────────────────────────────
    def _bring_soon(self, actor_user_id: int | None) -> None:
        packages = self.packages
        if packages.tracked is None or packages.relays is None or (self._pass is not None and not self._pass.done()):
            return
        self._pass = packages.tracked.spawn(self._bring(actor_user_id), name="pkg-security")

    async def _bring(self, actor_user_id: int | None) -> None:
        """The choice in force to every relay it is still to reach, one at a time."""
        choice, before = await self.choice(), None
        while before is None or choice.at != before.at:  # a new choice meanwhile: once more, with it
            before = choice
            for relay, host in await self.packages.relays_overview():
                choice = await self.choice()
                if choice.at != before.at:
                    break
                if needs(choice, host.guard if host is not None else None) and not agent_older_than(relay.agent, AGENT_SECURITY):
                    await self._bring_one(actor_user_id, relay, choice)
                    choice = await self.choice()

    async def _bring_one(self, actor_user_id: int | None, relay: Relay, choice: SecurityChoice) -> None:
        relays, now = self.packages.relays, int(self.packages.clock())
        assert relays is not None
        failure = choice.failed.get(relay.id)
        if failure is not None and 0 <= now - failure[0] < RETRY_SECONDS:
            return
        try:
            summary = await relays.packages_security(actor_user_id, relay.id, choice.owner, choice.at)
        except RelayAgentError as exc:
            if exc.key != "relay_agent_refused":
                return  # an agent before this request: the screen says so
            said = exc.params.get("error")
            error = said if isinstance(said, ServiceText) else ServiceText(str(said or exc))
            if redact_value(error) != error:
                error = ServiceText(redact_value(error))
            await self._note(choice.at, relay.id, failed=(now, error))
            return
        except ServiceError as exc:
            logger.info("Who installs the security updates of relay %d waits: %s", relay.id, exc.key)
            await self._note(choice.at, relay.id, waited=True)
            return
        if summary:
            await relays.record_packages(relay.id, summary)
        await self._note(choice.at, relay.id)
        if relay.id in choice.waited and actor_user_id is None:
            await self.packages.tell_security("security_moved", relay.name, relay.id, choice)

    async def _note(self, at: int, relay_id: int, *, failed: tuple[int, ServiceText] | None = None, waited: bool = False) -> None:
        """What came of the choice *at* at the relay (nothing to note: it is there)."""
        async with self._lock:
            choice = await self.choice()
            if choice.at != at:
                return
            others = {i: one for i, one in choice.failed.items() if i != relay_id}
            waiting = tuple(i for i in choice.waited if i != relay_id)
            changed = replace(choice, failed={**others, **({relay_id: failed} if failed is not None else {})},
                              waited=(*waiting, relay_id)[-MAX_RELAYS:] if waited else waiting)
            if changed != choice:
                await self._store(changed)

    async def bring_main(self) -> WizardRun | None:
        """The wizard's idle scheduler: a choice whose run on main never started (the bot stopped in
        between)."""
        wizard = self.packages.wizard
        choice = await self.choice()
        if not choice.at or choice.run or wizard is None or not wizard.installed():
            return None
        if not needs(choice, await self.packages.main_security()) or await wizard.active() is not None:
            return None
        async with self._lock:
            if (current := await self.choice()).at != choice.at:
                return None
            try:
                run = await wizard.start(None, "packages", {"owner": choice.owner, "choice": str(choice.at)},
                                         origin="scheduled", confirmed=True)
            except ServiceError as exc:
                logger.warning("Who installs the security updates of the main server: the run did not start: %s", exc)
                return None
            await self._store(replace(current, run=run.id))
        return run

    async def tick(self) -> None:
        """Every pass of the packages loop: the relays that still wait for the choice."""
        choice = await self.choice()
        if choice.at and any(needs(choice, host.guard if host is not None else None)
                             for _, host in await self.packages.relays_overview()):
            self._bring_soon(None)

    async def report(self) -> str:
        """Under main's run: the relays, as far as they are done in RELAYS_WAIT."""
        if self._pass is not None and not self._pass.done():
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait({self._pass}, timeout=RELAYS_WAIT)
        return "\n".join(host_state_text(host) for host in await self.hosts() if host.relay_id is not None)


def reminder_due(host: HostPackages, now: float) -> bool:
    """The host's guard acts soon, and there is still something to install."""
    guard = host.guard
    return (guard is not None and guard.owner == BOT and guard.due_at > 0 and guard.due_at - now <= REMIND_SECONDS
            and host.security_total > 0)
