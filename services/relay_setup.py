"""The bot installs a relay itself, by the root password or by its own key (docs/relay.md «The bot
installs a relay»).

One installation at a time, kept as one JSON value in ``schema_meta`` (:data:`META_SETUP`), so its
message, its buttons and its work outlive the bot's restart:

* before «✅ Установить» — what the admin said: the address, the way in, the host key they confirmed;
* the run (:data:`STEPS`): log in and look at everything that stands in the way, leave the bot's key
  ONE restricted line, install in a unit of the server's own, pair the agent, close the login by
  password, bring the relay to the norm. A step that is done is never done twice;
* a stop: why, what the server is like now, and the button that goes on from the same step.

THE PASSWORD of the way :data:`PASSWORD` is not in it. It is in this process's memory for
:data:`PASSWORD_SECONDS` at most, and gone as soon as the bot's own key works on the server: from
there on nothing needs it. A restart before that asks for it again.

What talks to the server is services/relay_setup_ssh.py; what it runs there — scripts/vpn-relay-setup.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any, Protocol

from i18n import use_locale
from models.dto import RELAY_LOCATIONS, Relay
from models.enums import AuditEntityType
from services.audit import AuditService
from services.errors import InvalidOperation, NotFound, ServiceError
from services.relay_access import AccessReport
from services.relay_operator_keys import OperatorKey, kept_keys, keys_tag
from services.relay_pairing import SETUP_TTL_SECONDS
from services.relay_setup_ssh import RelaySetupClient, SetupReply, valid_password
from services.relay_ssh import JumpHost, host_key_fingerprint
from services.relays import CheckResult, HostKeyProbe, RelayService, agent_uninstalled, host_is_ipv4, parse_address, parse_relay_host
from services.service_text import said_error
from services.tracked_ops import TrackedOps, Waiter
from utils.stages import OnStage, nobody

logger = logging.getLogger(__name__)

META_SETUP = "relay_setup"
META_PLACES = "relay_pairing_places"
PLACES_MAX = 8
PASSWORD_SECONDS = 900.0
POLL_SECONDS = 4.0
# How long the server may be silent while it installs: a dropped session, a reboot.
LOST_SECONDS = 900.0
# The installer takes a code from a clock five minutes off at most.
CLOCK_SKEW_SECONDS = 240
PROBLEMS_MAX = 20

PASSWORD, KEY = "password", "key"
WAYS = (PASSWORD, KEY)
# What is asked now, and the run.
ADDRESS, OPERATOR, HOST_KEY, SECRET, PLAN = "address", "operator", "host_key", "secret", "plan"
RUN, STOPPED, DONE, ENDED = "run", "stopped", "done", "ended"
OVER = frozenset({DONE, ENDED})
STEPS = ("login", "prepare", "install", "pair", "keyonly", "harden")
# What the server is like after a stop.
UNTOUCHED, ROLLED_BACK, NOT_ROLLED_BACK, INSTALLED, UNKNOWN = "untouched", "rolled_back", "not_rolled_back", "installed", "unknown"
NO_UFW = "no_ufw"   # ufw was switched off for the installation and does not come back
_LEFT = {"nothing": UNTOUCHED, "yes": ROLLED_BACK, "no": NOT_ROLLED_BACK}
# ssh errors that say nothing of the installation: the server is asked again.
_AWAY = frozenset({
    "relay_ssh_timeout", "relay_ssh_tcp_timeout", "relay_ssh_banner_timeout", "relay_ssh_banner_cut", "relay_ssh_refused",
    "relay_ssh_no_route", "relay_ssh_dns", "relay_ssh_dropped", "relay_ssh_failed", "relay_ssh_hub_down", "relay_ssh_jump_connect",
    "relay_hub_route_no_hub",
})
# ssh errors after which the command may have run all the same: only its answer is missing.
_MAYBE = frozenset({"relay_ssh_timeout", "relay_ssh_dropped", "relay_ssh_failed", "rsetup_err_answer"})
# The bot's key has no line of `prepare` there: sshd does not take the key, or it opens root's
# shell, which knows no such command.
_NO_LINE = frozenset({"relay_ssh_key_refused", "rsetup_err_answer"})


class SetupError(InvalidOperation):
    """A refusal the admin must see (``key`` is the i18n message)."""


class _Stop(Exception):
    """The run stops here. *why*: i18n ``rsetup_<why>``, or an ssh error's own key."""

    def __init__(self, why: str, left: str, *, args: Mapping[str, str] | None = None, detail: str = "") -> None:
        super().__init__(why)
        self.why, self.left, self.said, self.detail = why, left, dict(args or {}), detail


class _Meta(Protocol):
    async def get_meta(self, key: str) -> str | None: ...

    async def set_meta(self, key: str, value: str) -> None: ...


class _Users(Protocol):
    async def require_superadmin(self, telegram_user_id: int) -> object: ...


class _Access(Protocol):
    async def who_reaches(self, actor_user_id: int, host: str, port: int, *, relay_id: int | None = None, everybody: bool = False,
                          on_stage: OnStage = nobody) -> AccessReport: ...


class _Dns(Protocol):
    async def zone(self, name: str) -> object: ...

    async def upsert_a(self, actor_user_id: int | None, name: str, ipv4: str, *, purpose: str,
                       allowed: set[str] | None = None) -> object: ...


# The chat and the message of a button (None: the admin typed something, the run gets a message of its own).
Place = tuple[int, int | None]


@dataclass(slots=True)
class Setup:
    id: int
    actor: int
    name: str
    host: str
    target: str
    location: str
    way: str
    stage: str = ADDRESS
    chat_id: int | None = None
    message_id: int | None = None
    ssh_host: str = ""
    ssh_port: int = 0
    # The relay the bot goes through (0: directly), and what the server said of itself.
    via: int = 0
    host_key: str = ""
    password_offered: bool = True
    trusted: bool = False
    # «✅ Установить» was pressed: a retry does not ask for the plan again.
    confirmed: bool = False
    # The personal keys that plan showed, their lines: no other one gets onto the server.
    keys: list[str] = field(default_factory=list)
    # The server that plan showed (Setup.server): the password goes to no other one.
    agreed: str = ""
    pairing: int | None = None
    done: list[str] = field(default_factory=list)
    # `prepare` was sent, and nobody knows yet what came of it.
    asked: bool = False
    # The bot's key works there: no password is needed any more.
    keyed: bool = False
    launched: bool = False
    # The admin agreed to `ufw disable`.
    ufw_off: bool = False
    why: str = ""
    args: dict[str, str] = field(default_factory=dict)
    detail: str = ""
    left: str = UNTOUCHED
    problems: list[dict[str, Any]] = field(default_factory=list)
    relay_id: int | None = None
    tcp: bool | None = None
    udp: bool | None = None
    # The relay's own address, what the name in the links gives instead (None: it is right), and
    # whether the bot manages its zone.
    ip: str = ""
    names: list[str] | None = None
    zone: bool = False
    # The bot's key still opens root's shell there (None: not checked).
    shell: bool | None = None
    # keyonly / harden: why it did not come out. The relay stands all the same.
    failed: dict[str, str] = field(default_factory=dict)
    renewed: str = ""
    started: int = 0
    # What runs in the current step; not kept.
    doing: str = field(default="", compare=False)

    @property
    def open(self) -> bool:
        return self.stage not in OVER

    @property
    def step(self) -> str | None:
        return next((step for step in STEPS if step not in self.done), None)

    @property
    def fingerprint(self) -> str:
        return host_key_fingerprint(self.host_key) if self.host_key else ""

    @property
    def tag(self) -> str:
        """The host key in the data of «Продолжить»: a button of another one confirms nothing."""
        return hashlib.sha256(self.host_key.encode()).hexdigest()[:16]

    @property
    def server(self) -> str:
        """Where the root password goes: the address and the key of the server behind it."""
        return f"{self.ssh_host}:{self.ssh_port} {self.host_key}"

    def plan_tag(self, keys: Sequence[str]) -> str:
        """What the plan showed, in the data of «Установить»: the server and the personal keys."""
        return keys_tag([self.server, *keys])

    def dump(self) -> str:
        data = asdict(self)
        del data["doing"]
        return json.dumps(data, ensure_ascii=False, sort_keys=True)

    @classmethod
    def parse(cls, raw: str | None) -> Setup | None:
        try:
            data = json.loads(raw or "null")
            return cls(**data) if isinstance(data, dict) else None
        except (ValueError, TypeError):
            logger.warning("schema_meta %s is damaged: no installation of a relay", META_SETUP)
            return None


class RelaySetup:
    def __init__(
        self, *, store: _Meta, users: _Users, relays: RelayService, access: _Access, ssh: RelaySetupClient, tracked: TrackedOps,
        audit: AuditService, timer: Waiter, locate: Callable[[int, int, str], Awaitable[object]], dns: _Dns | None,
        language: Callable[[int], Awaitable[str | None]], clock: Callable[[], float] = time.time,
    ) -> None:
        self.store = store
        self.users = users
        self.relays = relays
        self.access = access
        self.ssh = ssh
        self.tracked = tracked
        self.audit = audit
        self.timer = timer
        self.locate = locate
        self.dns = dns
        self.language = language
        self.clock = clock
        # The bot layer's: the message (*now*: do not wait for its next frame; its new id when it had to be
        # sent anew), and a password the bot set in place of an expired one, shown once.
        self.screen: Callable[[Setup, bool], Awaitable[int | None]] | None = None
        self.hand_over: Callable[[Setup, str], Awaitable[None]] | None = None
        self._setup: Setup | None = None
        self._loaded = False
        self._lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None
        # The password, whose it is, until when.
        self._password: tuple[int, str, float] | None = None
        self._wipe: asyncio.TimerHandle | None = None

    # ---------------------------------------------------------------- what there is
    async def setup(self) -> Setup | None:
        if not self._loaded:
            self._setup, self._loaded = Setup.parse(await self.store.get_meta(META_SETUP)), True
        return self._setup

    async def current(self) -> Setup | None:
        """The one that is not over."""
        setup = await self.setup()
        return setup if setup is not None and setup.open else None

    async def running(self) -> bool:
        """A server is being installed: nothing else touches the relays meanwhile (services/failover_start.py)."""
        setup = await self.setup()
        return setup is not None and setup.stage == RUN

    async def locale(self) -> str | None:
        setup = await self.setup()
        return await self.language(setup.actor) if setup is not None else None

    async def _save(self) -> None:
        if self._setup is not None:
            await self.store.set_meta(META_SETUP, self._setup.dump())

    async def _mine(self, actor: int, setup_id: int, *stages: str) -> Setup:
        await self.users.require_superadmin(actor)
        setup = await self.setup()
        if setup is None or setup.id != setup_id or (stages and setup.stage not in stages):
            raise SetupError("кнопка устарела", key="rsetup_err_stale")
        return setup

    # ---------------------------------------------------------------- the password
    def _keep(self, setup: Setup, password: str) -> None:
        self.forget()
        self._password = (setup.id, password, self.timer.now() + PASSWORD_SECONDS)
        self._wipe = asyncio.get_running_loop().call_later(PASSWORD_SECONDS, self.forget)

    def _secret(self, setup: Setup) -> str | None:
        if self._password is not None and (self._password[0] != setup.id or self.timer.now() >= self._password[2]):
            self.forget()
        return self._password[1] if self._password is not None else None

    def forget(self) -> None:
        self._password = None
        if self._wipe is not None:
            self._wipe.cancel()
            self._wipe = None

    # ---------------------------------------------------------------- before the run
    async def begin(self, actor: int, *, name: str, host: str, target: str, location: str, way: str) -> Setup:
        await self.users.require_superadmin(actor)
        if way not in WAYS or location not in RELAY_LOCATIONS:
            raise SetupError("неизвестный способ", key="rsetup_err_stale")
        name, host = await self.relays.check_new_name(actor, name), parse_relay_host(host)
        self.relays.setup_request(target)   # its key, its installer, the main server's name: refused here, not later
        async with self._lock:
            before = await self.setup()
            if before is not None and before.open:
                raise SetupError("другая установка не закончена", key="rsetup_err_other", params={"name": before.name})
            self._setup = Setup(id=(before.id if before is not None else 0) + 1, actor=actor, name=name, host=host, target=target,
                                location=location, way=way, started=int(self.clock()))
            await self._save()
            return self._setup

    async def address(self, actor: int, setup_id: int, raw: str, *, on_stage: OnStage = nobody) -> AccessReport:
        """Who gets there. Somebody: the next question. Nobody: the same one."""
        setup = await self._mine(actor, setup_id, ADDRESS)
        host, port = parse_address(raw)
        for relay in await self.relays.managed_relays():
            if relay.agent is not None and relay.agent.ssh_host.lower() == host.lower() and not agent_uninstalled(relay.agent):
                raise SetupError("это уже relay", key="rsetup_err_known", params={"name": relay.name})
        setup.ssh_host, setup.ssh_port = host, port
        await self._save()
        report = await self.access.who_reaches(actor, host, port, on_stage=on_stage)
        if report.way is not None and setup.stage == ADDRESS and (setup.ssh_host, setup.ssh_port) == (host, port):
            setup.via, setup.ip, setup.ssh_host = report.way, report.ip, report.target
            setup.stage = HOST_KEY if await self.relays.operator_keys(actor) else OPERATOR
            await self._save()
        return report

    async def operator_key(self, actor: int, setup_id: int, key: OperatorKey) -> Setup:
        """The owner's own key: without one the login by password must not be closed."""
        setup = await self._mine(actor, setup_id, OPERATOR)
        if key.blob == str(self.relays.setup_request(setup.target)["blob"]):
            raise SetupError("это ключ бота", key="rsetup_err_bot_key")
        await self.relays.keep_operator_key(actor, key)
        setup.stage = HOST_KEY
        await self._save()
        return setup

    async def look(self, actor: int, setup_id: int) -> Setup:
        """The host key, and whether the server takes passwords at all: nobody logs in."""
        setup = await self._mine(actor, setup_id, HOST_KEY)
        async with self.relays.setup_route(setup.ssh_host, setup.ssh_port, setup.via) as via:
            found = await self.ssh.host_key(setup.ssh_host, setup.ssh_port, alias=self._alias(setup), via=via)
        setup.host_key, setup.password_offered, setup.trusted = found.key, "password" in found.ways, False
        await self._save()
        await self._audit("relay_setup_host_key_seen", ssh=f"{setup.ssh_host}:{setup.ssh_port}", fingerprint=setup.fingerprint)
        return setup

    async def trust(self, actor: int, setup_id: int, tag: str) -> Setup:
        """«Продолжить» under the fingerprint: every session from here on is pinned to that key."""
        setup = await self._mine(actor, setup_id, HOST_KEY)
        if not setup.host_key or tag != setup.tag:
            raise SetupError("другой отпечаток", key="rsetup_err_stale")
        setup.trusted = True
        if setup.way == KEY:
            setup.stage = PLAN
        elif setup.password_offered:
            setup.stage = SECRET
        else:
            setup.stage, setup.why, setup.args, setup.left = STOPPED, "relay_ssh_password_disabled", self._at(setup), UNTOUCHED
        await self._save()
        return setup

    async def password(self, actor: int, setup_id: int, text: str, at: Place, *, go: bool) -> Setup:
        """Kept in memory. The plan was confirmed already (another try): the run goes on (*go*: the
        admin's code is fresh)."""
        setup = await self._mine(actor, setup_id, SECRET)
        if not valid_password(text):
            raise SetupError("не похоже на пароль", key="rsetup_err_password")
        self._keep(setup, text)
        setup.stage = PLAN
        await self._save()
        if setup.confirmed and go:
            await self._run(setup, at)
        return setup

    async def plan_keys(self, actor: int) -> list[OperatorKey]:
        """The personal keys that would get root's shell on the new server: the plan names each one."""
        return await self.relays.operator_keys(actor)

    async def _new_plan(self, setup: Setup) -> bool:
        """Not the server of the confirmed plan any more, or not its personal keys, and they are not there yet."""
        return setup.confirmed and "pair" not in setup.done and (
            setup.agreed != setup.server or setup.keys != [k.line for k in await self.plan_keys(setup.actor)])

    async def start(self, actor: int, setup_id: int, at: Place, shown: str) -> Setup:
        """«✅ Установить». *shown*: Setup.plan_tag of the plan above the button."""
        async with self._lock:
            setup = await self._mine(actor, setup_id, PLAN)
            kept = [k.line for k in await self.plan_keys(actor)]
            if setup.plan_tag(kept) != shown:
                raise SetupError("план изменился", key="rsetup_err_plan")
            setup.keys, setup.agreed = kept, setup.server
            if setup.pairing is None:
                pairing = await self.relays.issue_setup(actor, name=setup.name, host=setup.host, target_host=setup.target)
                setup.pairing = pairing.id
            setup.confirmed = True
        await self._audit("relay_setup_started", name=setup.name, host=setup.host, ssh=f"{setup.ssh_host}:{setup.ssh_port}", way=setup.way,
                          fingerprint=setup.fingerprint, keys=[k.fingerprint for k in kept_keys(setup.keys)])
        await self._run(setup, at)
        return setup

    # ---------------------------------------------------------------- after a stop
    async def go_on(self, actor: int, setup_id: int, at: Place, *, ufw_off: bool = False) -> Setup:
        """The same step again. The way by password without a password: it is asked for."""
        setup = await self._mine(actor, setup_id, STOPPED)
        if ufw_off:
            if not any(problem.get("code") == "ufw" for problem in setup.problems):
                raise SetupError("кнопка устарела", key="rsetup_err_stale")
            setup.ufw_off = True
        if not setup.trusted:
            return await self._again(setup)
        await self._run(setup, at)
        return setup

    async def another_password(self, actor: int, setup_id: int) -> Setup:
        setup = await self._mine(actor, setup_id, STOPPED)
        if setup.way != PASSWORD or setup.keyed:
            raise SetupError("кнопка устарела", key="rsetup_err_stale")
        self.forget()
        setup.stage = SECRET
        await self._save()
        return setup

    async def restart(self, actor: int, setup_id: int, way: str) -> Setup:
        """From the address on: the other way in, or a server that was installed anew."""
        setup = await self._mine(actor, setup_id, ADDRESS, OPERATOR, HOST_KEY, SECRET, PLAN, STOPPED)
        if way not in WAYS or setup.relay_id is not None:
            raise SetupError("кнопка устарела", key="rsetup_err_stale")
        setup.way = way
        return await self._again(setup)

    async def _again(self, setup: Setup) -> Setup:
        self.forget()
        setup.stage, setup.host_key, setup.trusted, setup.asked, setup.keyed = ADDRESS, "", False, False, False
        setup.launched, setup.done = False, []
        setup.why, setup.args, setup.detail, setup.problems, setup.left, setup.ufw_off = "", {}, "", [], UNTOUCHED, False
        await self._save()
        return setup

    async def end(self, actor: int, setup_id: int, *, anyway: bool = False) -> Setup:
        """«⏹ Закончить»: the bot's line goes from the server, the pairing with it. A stop instead: the
        ufw that was switched off for the installation did not come back. *anyway*: without it."""
        async with self._lock:
            setup = await self._mine(actor, setup_id, ADDRESS, OPERATOR, HOST_KEY, SECRET, PLAN, STOPPED)
            self.forget()
            if setup.relay_id is not None:
                setup.stage = DONE
            else:
                if (setup.keyed or setup.asked) and setup.left != INSTALLED:
                    left, detail = await self._clean(setup, anyway)
                    # Known to be off, and the server says nothing now: no end either.
                    if (left == NO_UFW or (left == UNKNOWN and setup.left == NO_UFW)) and not anyway:
                        setup.stage, setup.why, setup.args, setup.detail, setup.left = STOPPED, "ufw_back", {}, detail, NO_UFW
                        await self._save()
                        return setup
                    # What the stop knew already is not lost to less.
                    if left not in {NOT_ROLLED_BACK: (UNTOUCHED, UNKNOWN), NO_UFW: (UNKNOWN,)}.get(setup.left, ()):
                        setup.left = left
                if setup.pairing is not None:
                    await self.relays.cancel(actor, setup.pairing)
                setup.stage = ENDED
            await self._save()
        await self._audit("relay_setup_ended", name=setup.name, left=setup.left)
        return setup

    async def _clean(self, setup: Setup, anyway: bool) -> tuple[str, str]:
        """What the server is like after it, and the words of a refusal."""
        try:
            async with self.relays.setup_route(setup.ssh_host, setup.ssh_port, setup.via) as via:
                reply = await self._ask(setup, "setup-clean-anyway" if anyway else "setup-clean", via)
        except ServiceError as exc:
            if not setup.keyed and exc.key in _NO_LINE and setup.left != NO_UFW:
                return UNTOUCHED, ""   # `prepare` did not get that far
            logger.info("The setup's line was not taken off the server: %s", exc)
            return UNKNOWN, said_error(exc)[:600]
        if reply.code == "ufw_back" or reply.payload.get("ufw") == "off":
            return NO_UFW, reply.error[:600]
        return UNTOUCHED if reply.ok else UNKNOWN, ""

    async def log(self, actor: int, setup_id: int) -> str:
        """The end of the installation's log on the server."""
        setup = await self._mine(actor, setup_id)
        async with self.relays.setup_route(setup.ssh_host, setup.ssh_port, setup.via) as via:
            reply = await self._ask(setup, "setup-log", via)
        text = reply.payload.get("log")
        if not reply.ok or not isinstance(text, str) or not text:
            raise SetupError("лога нет", key="rsetup_err_no_log")
        return text

    async def fix_name(self, actor: int, setup_id: int) -> Setup:
        """The A record of the name in the links → the new relay."""
        setup = await self._mine(actor, setup_id, DONE)
        if self.dns is None or not setup.zone or not setup.ip or setup.names is None:
            raise SetupError("кнопка устарела", key="rsetup_err_stale")
        await self.dns.upsert_a(actor, setup.host, setup.ip, purpose="host", allowed={*setup.names, setup.ip})
        setup.names = None
        await self._save()
        return setup

    # ---------------------------------------------------------------- the run
    async def _run(self, setup: Setup, at: Place) -> None:
        self._place(setup, at)
        if await self._new_plan(setup):
            setup.stage = PLAN
            await self._save()
            return
        if setup.way == PASSWORD and not setup.keyed and self._secret(setup) is None:
            setup.stage = SECRET
            await self._save()
            return
        setup.stage, setup.why, setup.args, setup.detail, setup.problems = RUN, "", {}, "", []
        await self._save()
        await self._show()
        self._go()

    @staticmethod
    def _place(setup: Setup, at: Place) -> None:
        setup.chat_id, setup.message_id = at

    async def watch(self, actor: int, at: Place) -> None:
        """The run's message is this one from now on."""
        await self.users.require_superadmin(actor)
        setup = await self.setup()
        if setup is not None:
            self._place(setup, at)
            await self._save()
            await self._show()

    def _go(self) -> None:
        if self._task is None or self._task.done():
            self._task = self.tracked.spawn(self._runs(), name="relay-setup")

    async def resume(self) -> None:
        """After the bot's start: the run it was in the middle of. The password is gone with the
        process: before the key works there, it is asked for again."""
        setup = await self.setup()
        if setup is None or not setup.open:
            return
        if setup.stage == RUN and (setup.way != PASSWORD or setup.keyed):
            logger.info("The installation of the relay %s goes on after a restart (%s)", setup.name, setup.step or "over")
            self._go()   # its route closes the address when it ends
            return
        if setup.via:
            # A killed bot closed nothing: the relay in between may still have the address open.
            self.tracked.spawn(self.relays.close_routes(), name="relay-setup-route")
        if setup.stage == RUN:
            await self._stopped(setup, _Stop("password", self._left(setup)))

    async def _runs(self) -> None:
        """The button of a stop is there while the stop is still being written: a run it started
        meanwhile found this task busy (:meth:`_go`), so it goes on here."""
        while self._setup is not None and self._setup.stage == RUN:
            await self._work()

    async def _work(self) -> None:
        setup = self._setup
        assert setup is not None
        steps: dict[str, Callable[[Setup, JumpHost | None], Awaitable[None]]] = {
            "login": self._login, "prepare": self._prepare, "install": self._install, "pair": self._pair,
            "keyonly": self._keyonly, "harden": self._harden}
        with use_locale(await self.locale()):
            try:
                # The way through another relay is open for the whole run, and closed whatever its end is.
                async with self.relays.setup_route(setup.ssh_host, setup.ssh_port, setup.via) as via:
                    while (step := setup.step) is not None:
                        await self._show()
                        await steps[step](setup, via)
                        setup.done.append(step)
                        setup.doing = ""
                        await self._save()
            except _Stop as stop:
                await self._stopped(setup, stop)
                return
            except ServiceError as exc:
                await self._stopped(setup, _Stop(exc.key or "error", self._left(setup), args=self._said(exc), detail=said_error(exc)))
                return
            except Exception:
                logger.exception("The installation of the relay %s broke off", setup.name)
                await self._stopped(setup, _Stop("error", self._left(setup)))
                return
            setup.stage = DONE
            await self._save()
            await self._audit("relay_setup_finished", name=setup.name, relay_id=setup.relay_id, failed=sorted(setup.failed))
            await self._show()

    async def _stopped(self, setup: Setup, stop: _Stop) -> None:
        setup.stage, setup.why, setup.left, setup.args, setup.doing = STOPPED, stop.why, stop.left, stop.said, ""
        setup.detail = stop.detail[:600]
        await self._save()
        await self._audit("relay_setup_stopped", name=setup.name, step=setup.step, reason=stop.why, left=stop.left)
        await self._show()

    @staticmethod
    def _left(setup: Setup) -> str:
        """What the server is like when an ordinary error ends a step."""
        return {"login": UNTOUCHED, "prepare": UNKNOWN if setup.asked else UNTOUCHED, "install": UNKNOWN}.get(setup.step or "", INSTALLED)

    @staticmethod
    def _said(exc: ServiceError) -> dict[str, str]:
        return {str(name): str(value)[:300] for name, value in (exc.params or {}).items()}

    @staticmethod
    def _alias(setup: Setup) -> str:
        return f"vpn-relay-setup-{setup.id}"

    @staticmethod
    def _at(setup: Setup) -> dict[str, str]:
        return {"target": f"{setup.ssh_host}:{setup.ssh_port}", "source": ""}

    async def _ask(self, setup: Setup, request: str, via: JumpHost | None, *, code: str | None = None) -> SetupReply:
        return await self.ssh.request(setup.ssh_host, setup.ssh_port, request, alias=self._alias(setup), host_key=setup.host_key, via=via,
                                      stdin=None if code is None else code + "\n", sensitive=() if code is None else (code,))

    async def _root(self, setup: Setup, action: str, via: JumpHost | None, **more: object) -> SetupReply:
        """An action of the first login. An expired password is exchanged for a new one, once."""
        data = {**self.relays.setup_request(setup.target), **more}
        for renew in (True, False):
            password = self._secret(setup) if setup.way == PASSWORD else None
            if setup.way == PASSWORD and password is None:
                raise _Stop("password", UNTOUCHED)
            try:
                reply = await self.ssh.login(setup.ssh_host, setup.ssh_port, action, data, alias=self._alias(setup), host_key=setup.host_key,
                                             password=password, via=via)
            except ServiceError as exc:
                if exc.key == "relay_ssh_bad_password":
                    self.forget()   # one refusal, one question: no second try with the same one
                if exc.key != "relay_ssh_password_expired" or not renew:
                    raise
                await self._renew(setup, password, via, exc)
                continue
            if "agent" in reply.payload:
                # The bot's key is a relay agent's there already: no root shell behind it.
                raise _Stop("agent_there", UNTOUCHED)
            return reply
        raise AssertionError("unreachable")

    async def _renew(self, setup: Setup, password: str | None, via: JumpHost | None, exc: ServiceError) -> None:
        """*password* is None on the way by the bot's key: sshd wants a new one there too."""
        fresh = await self.ssh.renew_password(setup.ssh_host, setup.ssh_port, alias=self._alias(setup), host_key=setup.host_key,
                                              password=password, via=via)
        if fresh is None:
            raise exc
        if password is not None:
            self._keep(setup, fresh)
        setup.renewed = "lost"
        await self._save()
        await self._audit("relay_setup_password_renewed", name=setup.name)
        if self.hand_over is not None:
            try:
                await self.hand_over(setup, fresh)
                setup.renewed = "shown"
                await self._save()
            except Exception as failure:
                logger.warning("The new password of the relay %s was not delivered (%s)", setup.name, type(failure).__name__)

    async def _login(self, setup: Setup, via: JumpHost | None) -> None:
        """Everything that stands in the way, in one list. Changes nothing."""
        setup.problems = []
        reply = await self._root(setup, "preflight", via)
        if not reply.ok:
            raise _Stop(reply.code, UNTOUCHED, args=reply.args, detail=reply.error)
        problems = reply.payload.get("problems")
        facts = reply.payload.get("facts")
        found = [{"code": str(one.get("code"))[:40], "args": {str(k)[:40]: str(v)[:300] for k, v in (one.get("args") or {}).items()}}
                 for one in (problems if isinstance(problems, list) else [])[:PROBLEMS_MAX] if isinstance(one, Mapping)]
        now = facts.get("now") if isinstance(facts, Mapping) else None
        if type(now) is int and abs(now - self.clock()) > CLOCK_SKEW_SECONDS:
            found.append({"code": "clock", "args": {"minutes": str(round(abs(now - self.clock()) / 60))}})
        if setup.ufw_off:
            found = [one for one in found if one["code"] != "ufw"]
        if found:
            setup.problems = found
            raise _Stop("problems", UNTOUCHED)

    async def _prepare(self, setup: Setup, via: JumpHost | None) -> None:
        """The bot's key gets its ONE restricted line, and answers: the password is of no use from here on."""
        if not setup.keyed and not (setup.asked and await self._has_line(setup, via)):
            setup.asked = True
            await self._save()
            try:
                reply = await self._root(setup, "prepare", via, ufw_off=setup.ufw_off)
            except (ServiceError, _Stop) as exc:
                # Not let in: nothing was asked. An answer that was lost is looked for next time.
                setup.asked = isinstance(exc, ServiceError) and exc.key in _MAYBE
                raise
            if not reply.ok:
                # ufw is off and does not come back: the line is there, `setup-clean` tries again.
                setup.asked = reply.code == "ufw_back"
                raise _Stop(reply.code, NO_UFW if setup.asked else UNTOUCHED, args=reply.args, detail=reply.error)
        status = await self._ask(setup, "setup-status", via)
        if not status.ok:
            raise _Stop(status.code, UNTOUCHED, args=status.args, detail=status.error)
        setup.keyed, setup.asked = True, False
        self.forget()
        await self._save()

    async def _has_line(self, setup: Setup, via: JumpHost | None) -> bool:
        """A `prepare` whose answer was lost may have come to its end. The bot's key opens nothing but
        the installation then, and a second `prepare` with it would be refused for good."""
        try:
            status = await self._ask(setup, "setup-status", via)
        except ServiceError as exc:
            if exc.key in _NO_LINE:
                return False
            raise
        return status.ok and "agent" not in status.payload

    async def _install(self, setup: Setup, via: JumpHost | None) -> None:
        """scripts/vpn-relay-setup's unit: started once, followed as long as it runs — through a
        dropped session, a reboot of the server and the bot's own restart."""
        never = asyncio.Event()
        heard = self.timer.now()
        while True:
            try:
                state = await self._ask(setup, "setup-status", via)
                heard = self.timer.now()
            except ServiceError as exc:
                if exc.key not in _AWAY:
                    raise
                if self.timer.now() - heard >= LOST_SECONDS:
                    raise _Stop("lost", UNKNOWN, detail=said_error(exc)) from exc
                await self._doing("reconnect")
                await self.timer.wait(never, POLL_SECONDS)
                continue
            if not state.ok:
                raise _Stop("lost", UNKNOWN, detail=state.error)
            word = str(state.payload.get("state") or "")
            if word == "ok" or (word == "none" and "agent" in state.payload):
                return
            if word == "running":
                await self._doing(str(state.payload.get("step") or "")[:20])
                await self.timer.wait(never, POLL_SECONDS)
                continue
            if setup.launched and word != "none":
                setup.launched = False   # the next try starts it again
                if word != "failed":
                    raise _Stop("gone", UNKNOWN)
                raise _Stop(state.code, _LEFT.get(str(state.payload.get("rolled_back")), NOT_ROLLED_BACK), args=state.args, detail=state.error)
            await self._launch(setup, via)

    async def _launch(self, setup: Setup, via: JumpHost | None) -> None:
        assert setup.pairing is not None
        try:
            code = await self.relays.setup_code(setup.pairing)
        except NotFound:
            # It waited for longer than SETUP_TTL_SECONDS: another one for the same installation.
            pairing = await self.relays.issue_setup(setup.actor, name=setup.name, host=setup.host, target_host=setup.target)
            setup.pairing, code = pairing.id, await self.relays.setup_code(pairing.id)
        setup.launched = True
        await self._save()
        reply = await self._ask(setup, "setup-start", via, code=code)
        if not reply.ok:
            setup.launched = False
            raise _Stop(reply.code, UNTOUCHED, args=reply.args, detail=reply.error)

    async def _pair(self, setup: Setup, via: JumpHost | None) -> None:
        """No second question about the host key: it is the one the admin confirmed. One of TCP and
        UDP is enough for the relay to stand; the report names the other one."""
        assert setup.pairing is not None
        relay = await self.relays.setup_relay(setup.pairing)
        if relay is None:
            if await self._new_plan(setup):
                raise _Stop("keys", INSTALLED)
            probe = HostKeyProbe(pairing_id=setup.pairing, ssh_host=setup.ssh_host, ssh_port=setup.ssh_port, host_key=setup.host_key,
                                 fingerprint=setup.fingerprint, agent_version=str(await self._agent_version(setup, via)), via=setup.via)
            outcome = await self.relays.complete_setup(setup.actor, probe, via, keys=setup.keys, on_stage=self._stage)
            relay, checks, mismatch = outcome.relay, outcome.checks, outcome.host_mismatch
        elif setup.relay_id is None:
            # The bot stopped between the relay's row and the end of the pairing: the rest of it, and
            # anew what the report says of it.
            await self.relays.finish_setup(setup.actor, relay, setup.keys, through=setup.via)
            checks = CheckResult(tcp=None, udp=None) if setup.via else await self.relays.checks(setup.ssh_host)
            mismatch = await self.relays.host_mismatch(relay)
        if setup.relay_id is None:
            setup.tcp, setup.udp = checks.tcp, checks.udp
            await self._names(setup, mismatch)
            with contextlib.suppress(ServiceError):
                setup.shell = await self.ssh.opens_shell(setup.ssh_host, setup.ssh_port, alias=self._alias(setup), host_key=setup.host_key, via=via)
        setup.relay_id = relay.id
        await self._save()
        if relay.location != setup.location:
            await self.locate(setup.actor, relay.id, setup.location)

    async def _agent_version(self, setup: Setup, via: JumpHost | None) -> str:
        """The token goes on stdin for the agent this checkout brings."""
        return str((await self._ask(setup, "setup-status", via)).payload.get("agent") or "")

    async def _names(self, setup: Setup, mismatch: Sequence[str] | None) -> None:
        setup.names = None if mismatch is None else [str(one) for one in mismatch][:8]
        setup.zone = False
        if setup.names is None or self.dns is None or not setup.ip or host_is_ipv4(setup.host):
            return
        with contextlib.suppress(ServiceError):
            await self.dns.zone(setup.host)
            setup.zone = True

    async def _keyonly(self, setup: Setup, via: JumpHost | None) -> None:
        del via
        await self._beside(setup, "keyonly", lambda relay: self.relays.close_password_login(setup.actor, relay))

    async def _harden(self, setup: Setup, via: JumpHost | None) -> None:
        del via

        async def progress(step: str, state: str) -> None:
            if state == "run":
                await self._doing(step)

        async def harden(relay: int) -> None:
            try:
                await self.relays.harden(setup.actor, relay, progress)
            except InvalidOperation as exc:
                if exc.key != "relay_harden_nothing":
                    raise

        await self._beside(setup, "harden", harden)

    async def _beside(self, setup: Setup, step: str, work: Callable[[int], Awaitable[None]]) -> None:
        """A step whose failure does not take the relay back: the report shows it, with its button."""
        assert setup.relay_id is not None
        setup.failed.pop(step, None)
        try:
            await work(setup.relay_id)
        except ServiceError as exc:
            setup.failed[step] = said_error(exc)[:600]

    async def close_password(self, actor: int, setup_id: int) -> Setup:
        """«Закрыть вход по паролю» of the report."""
        setup = await self._mine(actor, setup_id, DONE)
        if "keyonly" not in setup.failed or setup.relay_id is None:
            raise SetupError("кнопка устарела", key="rsetup_err_stale")
        await self._beside(setup, "keyonly", lambda relay: self.relays.close_password_login(actor, relay))
        await self._save()
        return setup

    # ---------------------------------------------------------------- the console's way
    async def stands(self, pairing_id: int, location: str) -> None:
        """Where a relay the admin installs by hand stands: said before its code, needed after it."""
        if location in RELAY_LOCATIONS:
            places = {**await self._places(), str(pairing_id): location}
            await self.store.set_meta(META_PLACES, json.dumps(dict(list(places.items())[-PLACES_MAX:])))

    async def place(self, actor: int, pairing_id: int, relay: Relay) -> None:
        """The pairing is complete: the relay stands where it was said to."""
        location = (await self._places()).get(str(pairing_id))
        if location is not None and relay.location is None:
            await self.locate(actor, relay.id, location)

    async def _places(self) -> dict[str, str]:
        try:
            data = json.loads(await self.store.get_meta(META_PLACES) or "{}")
        except ValueError:
            return {}
        return {str(k): v for k, v in data.items() if v in RELAY_LOCATIONS} if isinstance(data, dict) else {}

    def public_key(self) -> str:
        return self.relays.bot_key()

    # ---------------------------------------------------------------- the message
    def _stage(self, key: str, done: int | None = None, total: int | None = None) -> None:
        del done, total
        self.tracked.spawn(self._doing(key), name="relay-setup-stage")

    async def _doing(self, what: str) -> None:
        setup = self._setup
        if setup is not None and setup.doing != what:
            setup.doing = what
            await self._show(now=False)

    async def _show(self, *, now: bool = True) -> None:
        setup = self._setup
        if setup is None or self.screen is None:
            return
        try:
            moved = await self.screen(setup, now)
        except Exception as exc:
            logger.warning("The message of the relay's installation was not shown (%s)", type(exc).__name__)
            return
        if moved is not None and moved != setup.message_id:
            setup.message_id = moved
            await self._save()

    async def _audit(self, action: str, **details: Any) -> None:
        setup = self._setup
        await self.audit.write_best_effort(actor_user_id=setup.actor if setup is not None else None, action=action,
                                           entity_type=AuditEntityType.RELAY, entity_id=setup.relay_id if setup is not None else None,
                                           details=details)


__all__ = ["SETUP_TTL_SECONDS", "RelaySetup", "Setup", "SetupError"]
