"""«⬆️ Обновить все серверы»: the relays one after another, the main server last (docs/fleet-update.md).

A relay moves to the highest release tag, the main server to ``origin/main``; the plan says both. The
run is one JSON value in ``schema_meta`` (``fleet_run``), written before and after every step, so a
restart of the bot goes on with it: the main server's own step restarts the bot.

* A relay's step is the update of its card (bot/handlers/admin_relays.py, handed in as
  :attr:`FleetService.update_relay`) and then the traffic through it, when it passed before.
* The main server's step is the wizard's ``update``. A run that a check stopped is shown by the
  wizard in a message of its own, with «⚠️ Что разошлось»; an update that goes through after that
  closes the step here.
* A failure stops the run; nothing else is touched. The owner tries again, leaves that server out or
  ends the run. Its one confirmation holds for RUN_TTL.

The notice of a new release (:meth:`FleetService.tick`): once per version, on by default.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import json
import logging
import time
import tomllib
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Mapping
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from adapters.bot_releases import BotRelease, BotReleases, relay_takes, version_of
from adapters.github_releases import GithubError
from i18n import use_locale
from models.dto import Relay, WizardRun
from models.enums import AuditEntityType
from services.audit import AuditService
from services.errors import InvalidOperation, ServiceError
from services.relay_pairing import checkout_of
from services.relay_topology import safest_first
from services.relays import agent_release
from services.tracked_ops import TrackedOps, Waiter

logger = logging.getLogger(__name__)

META_RUN = "fleet_run"
# A relay's watched update (bot/handlers/admin_relays.py DEPLOY_OP_KIND, services/tracked_ops.py).
RELAY_UPDATE = "relay_deploy"
META_NOTICE = "fleet_notice"
META_NOTIFY = "fleet_notify"
MAIN_ID = 0
UPDATE_MODE = "update"
NOTICE_EVERY_SECONDS = 6 * 3600
RUN_TTL = 24 * 3600
SERVERS_MAX = 64
# Nothing is known of a server's earlier updates: about as long as one takes on 1 vCPU when CI is
# green for the version. Without CI's verdict the tests run on the server, for 40 minutes and more.
DEFAULT_MINUTES = 15
# Quicker than this it was no update («already at vX»).
SHORTEST_UPDATE = 120
TRAFFIC_TRIES = 6
TRAFFIC_INTERVAL = 30.0
# The wizard may be busy with something of its own (the daily self-check) when main's turn comes.
WIZARD_WAIT = 1800.0
WIZARD_INTERVAL = 30.0
DETAIL_MAX = 1800
PICKED_MAX = 32

WAIT, RUN, CHECK, OK, NOOP, SKIP, FAIL = "wait", "run", "check", "ok", "noop", "skip", "fail"
OVER = frozenset({OK, NOOP, SKIP})
RUNNING, STOPPED, PAUSED, DONE, ENDED = "running", "stopped", "paused", "done", "ended"


class FleetError(InvalidOperation):
    """A refusal the admin must see (``key`` is the i18n message)."""


class _Meta(Protocol):
    async def get_meta(self, key: str) -> str | None: ...

    async def set_meta(self, key: str, value: str) -> None: ...


class _Users(Protocol):
    async def require_superadmin(self, telegram_user_id: int) -> object: ...


class _Relays(Protocol):
    async def managed_relays(self) -> list[Relay]: ...

    async def carrying_relays(self) -> set[int]: ...

    async def packages_traffic(self, relay_id: int) -> bool | None: ...


class _Wizard(Protocol):
    async def start(self, actor_user_id: int | None, mode_key: str, raw_params: dict[str, object] | None = None, *,
                    chat_id: int | None = None, message_id: int | None = None, origin: str = "manual",
                    confirmed: bool = False) -> WizardRun: ...

    async def active(self) -> WizardRun | None: ...

    async def get(self, run_id: int) -> WizardRun: ...

    async def history(self, limit: int = 8, offset: int = 0) -> tuple[list[WizardRun], int]: ...


class _Packages(Protocol):
    async def busy(self) -> bool: ...


@dataclass(frozen=True, slots=True)
class RelayEnd:
    """How a relay's update ended: ok · noop · failed · busy. *detail*: the reason as the relay's
    own screen says it (HTML), or what an update that went well warns of."""

    state: str
    release: str = ""
    detail: str = ""


# The step that runs on a server now: its title, done, total.
Doing = tuple[str, int | None, int | None]


# The chat and the message of a button.
Place = tuple[int, int]


class Tell(Protocol):
    async def __call__(self, title: str, done: int | None = None, total: int | None = None) -> None: ...


# (admin, relay id, whom to tell the step that runs) → how it ended.
RelayUpdater = Callable[[int, int, Tell], Awaitable[RelayEnd]]


@dataclass(slots=True)
class Server:
    id: int
    name: str
    now: str
    then: str
    minutes: int = DEFAULT_MINUTES
    state: str = WAIT
    started: int | None = None
    finished: int | None = None
    # Traffic passed through the relay before its update: it must after it too.
    passed: bool | None = None
    wizard_run: int | None = None
    # Why it failed: update · traffic · busy · other · one of NOT_CONFIRMED; and the words. The words alone: warnings of an update
    # that went well.
    why: str = ""
    detail: str = ""

    @property
    def main(self) -> bool:
        return self.id == MAIN_ID


@dataclass(slots=True)
class FleetRun:
    id: int
    actor: int
    chat_id: int | None
    message_id: int | None
    target: str
    servers: list[Server]
    state: str = RUNNING
    stop_after: bool = False
    # The commit of main at the confirmation; "": GitHub did not say.
    head: str = ""
    # What the release's tag pointed at then; "": as well.
    tag: str = ""
    # What runs on the current server now; not kept.
    doing: Doing | None = field(default=None, compare=False)

    @property
    def open(self) -> bool:
        return self.state in (RUNNING, STOPPED, PAUSED)

    @property
    def current(self) -> Server | None:
        """The server being updated, or that failed, or the next one."""
        return next((s for s in self.servers if s.state not in OVER), None)

    @property
    def left(self) -> int:
        return sum(s.state == WAIT for s in self.servers)

    def dump(self) -> str:
        data = asdict(self)
        del data["doing"]
        return json.dumps(data, ensure_ascii=False, sort_keys=True)

    @classmethod
    def parse(cls, raw: str | None) -> FleetRun | None:
        try:
            data = json.loads(raw or "null")
            if not isinstance(data, dict):
                return None
            return cls(**{**data, "servers": [Server(**one) for one in data["servers"][:SERVERS_MAX]]})
        except (ValueError, TypeError, KeyError):
            logger.warning("schema_meta %s is damaged: no run of an update of all servers", META_RUN)
            return None


@dataclass(frozen=True, slots=True)
class Plan:
    """*after_tag*: how many commits main gets on top of the release (None: GitHub did not say);
    *head*: the commit of main, *tag*: what the release's tag points at ("": as well, GONE: not there)."""

    target: str
    servers: tuple[Server, ...]
    after_tag: int | None
    head: str = ""
    tag: str = ""

    @property
    def code(self) -> str:
        """The two commits that this plan showed, for the data of its button."""
        return code_of(self.head, self.tag)

    @property
    def due(self) -> tuple[Server, ...]:
        return tuple(s for s in self.servers if s.state == WAIT)

    @property
    def minutes(self) -> int:
        return sum(s.minutes for s in self.due)


# Instead of a commit: GitHub answered that there is no such branch or tag.
GONE = "gone"

# A server that was left alone because this is not what was confirmed: only a new plan helps.
NOT_CONFIRMED = ("release", "branch", "tag", "newtag")


def code_of(head: str, tag: str) -> str:
    """Main's commit and the tag's in the 28 characters a button has left for them: which of the two are
    known (1 main's, 2 the tag's), then 162 bits of a digest of both whole. Not how the commits begin:
    somebody who may push can make two objects that begin alike, and show one and install the other."""
    digest = base64.urlsafe_b64encode(hashlib.sha256(f"{head}.{tag}".encode()).digest()).decode()
    return f"{(1 if head else 0) + (2 if tag else 0)}{digest[:27]}"


def choice_of(ids: Collection[int]) -> str:
    """The servers of a plan, for the data of its button."""
    return hashlib.sha256(",".join(map(str, sorted(ids))).encode()).hexdigest()[:12]


def update_minutes(relay: Relay) -> int | None:
    """How long the relay's last real update took, by its own update.json."""
    update = (relay.agent.last_status or {}).get("update") if relay.agent is not None else None
    if not isinstance(update, Mapping):
        return None
    past = update.get("past")
    for run in (update, *(past if isinstance(past, list) else ())):
        if not isinstance(run, Mapping) or run.get("state") != "succeeded":
            continue
        began, ended = run.get("started_at"), run.get("finished_at")
        if type(began) is int and type(ended) is int and ended - began >= SHORTEST_UPDATE:
            return max(1, (ended - began) // 60)
    return None


class FleetService:
    def __init__(
        self, *, store: _Meta, users: _Users, relays: _Relays, wizard: _Wizard, packages: _Packages, releases: BotReleases,
        tracked: TrackedOps, audit: AuditService, root: Path, timer: Waiter, language: Callable[[int], Awaitable[str | None]],
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.store = store
        self.users = users
        self.relays = relays
        self.wizard = wizard
        self.packages = packages
        self.releases = releases
        self.tracked = tracked
        self.audit = audit
        self.root = root
        self.timer = timer
        self.language = language
        self.clock = clock
        # The bot layer's: how a relay is updated, the run's message (*now*: do not wait for its next
        # frame; its new id when it had to be sent anew), the notice of a release.
        self.update_relay: RelayUpdater | None = None
        self.screen: Callable[[FleetRun, bool], Awaitable[int | None]] | None = None
        self.notify: Callable[[BotRelease, list[Server]], Awaitable[None]] | None = None
        self._run: FleetRun | None = None
        self._loaded = False
        self._lock = asyncio.Lock()
        self._starting = False
        self._task: asyncio.Task[None] | None = None
        # A message that did not arrive is tried again with the next tick.
        self._owed = False
        self._picked: dict[int, frozenset[int]] = {}

    # ---------------------------------------------------------------- what there is
    async def run(self) -> FleetRun | None:
        if not self._loaded:
            self._run, self._loaded = FleetRun.parse(await self.store.get_meta(META_RUN)), True
        return self._run

    async def busy(self) -> bool:
        """A server is being updated now, or is about to be (no OS packages, no second run meanwhile)."""
        run = await self.run()
        return self._starting or (run is not None and run.state == RUNNING)

    async def locale(self) -> str | None:
        """The language of whoever started the run."""
        run = await self.run()
        return await self.language(run.actor) if run is not None else None

    async def _save(self) -> None:
        if self._run is not None:
            await self.store.set_meta(META_RUN, self._run.dump())

    def _main_version(self) -> str:
        try:
            with (self.root / "pyproject.toml").open("rb") as fh:
                return f"v{tomllib.load(fh)['project']['version']}"
        except (OSError, tomllib.TOMLDecodeError, KeyError, TypeError):
            return "?"

    async def _main_minutes(self) -> int | None:
        for run in (await self.wizard.history(50))[0]:
            if run.mode == UPDATE_MODE and run.state == "succeeded" and run.finished_at:
                try:
                    took = (datetime.fromisoformat(run.finished_at) - datetime.fromisoformat(run.created_at)).total_seconds()
                except (ValueError, TypeError):
                    continue
                if took >= SHORTEST_UPDATE:
                    return max(1, int(took // 60))
        return None

    async def servers(self) -> list[Server]:
        """Every server with its version, in the order they are updated in."""
        relays = {relay.id: relay for relay in await self.relays.managed_relays()}
        order = (await safest_first(self.relays, relays))[: SERVERS_MAX - 1]
        known = {i: update_minutes(relays[i]) for i in order} | {MAIN_ID: await self._main_minutes()}
        # A server never timed is taken for the slowest of the others.
        guess = max((m for m in known.values() if m is not None), default=DEFAULT_MINUTES)
        found = [Server(i, relays[i].name, agent_release(relays[i].agent), "", known[i] or guess) for i in order]
        return [*found, Server(MAIN_ID, "main", self._main_version(), "", known[MAIN_ID] or guess)]

    async def latest(self, *, fresh: bool = False) -> BotRelease:
        try:
            release = await self.releases.latest(fresh=fresh)
        except GithubError as exc:
            logger.info("The releases of the bot are not known: %s", exc)
            raise FleetError("GitHub не ответил", key="fleet_err_github") from None
        if release is None:
            raise FleetError("нет релизов", key="fleet_err_github")
        return release

    async def _head(self, *, fresh: bool = False) -> str:
        try:
            return await self.releases.head(fresh=fresh)
        except GithubError as exc:
            logger.info("The commit of main is not known: %s", exc)
            return GONE if exc.status == 404 else ""

    async def _tags(self, *, fresh: bool = False) -> dict[str, str] | None:
        """None: GitHub is silent. An answer that cannot be read has no tag that was confirmed."""
        try:
            return await self.releases.tags(fresh=fresh)
        except GithubError as exc:
            logger.info("The tags are not known: %s", exc)
            return {} if exc.status == 200 else None

    async def _ahead(self, base: str, *, fresh: bool = False) -> int | None:
        try:
            return await self.releases.ahead(base, fresh=fresh)
        except GithubError as exc:
            logger.info("main was not compared with %s: %s", base[:12], exc)
            return None

    async def plan(self, actor: int, ids: Collection[int] | None = None, *, fresh: bool = False) -> Plan:
        """The servers *ids* (None: all): now → then; one that is there already is left out."""
        await self.users.require_superadmin(actor)
        release = await self.latest(fresh=fresh)
        # The commit first: when main moves right after it, what follows sees the newer one and the run
        # stops before its first server. The other way round the main server would pass for up to date.
        head, tags = await self._head(fresh=fresh), await self._tags(fresh=fresh)
        tag = "" if tags is None else tags.get(release.tag, GONE)
        after = await self._ahead(release.tag, fresh=fresh)
        try:
            commit = (await asyncio.to_thread(checkout_of, self.root))[2]
        except ServiceError:
            commit = ""
        rows = []
        for server in await self.servers():
            if ids is not None and server.id not in ids:
                continue
            server.then = f"{release.tag}+{after}" if server.main and after else release.tag
            there = await self._ahead(commit, fresh=fresh) == 0 if server.main and commit else version_of(server.now) == version_of(release.tag)
            if there and (server.main or "-" not in server.now):
                server.state = NOOP
            rows.append(server)
        taken = relay_takes(tags or ())
        if tag != GONE and taken not in ("", release.tag) and any(not row.main and row.state == WAIT for row in rows):
            raise FleetError("relay взял бы другой тег", key="fleet_err_tag", params={"tag": taken, "release": release.tag})
        return Plan(release.tag, tuple(rows), after, head, tag)

    # ---------------------------------------------------------------- «Выбрать серверы»
    def picked(self, actor: int) -> frozenset[int]:
        return self._picked.get(actor, frozenset())

    def pick(self, actor: int, ids: Collection[int]) -> None:
        self._picked.pop(actor, None)
        while len(self._picked) >= PICKED_MAX:
            self._picked.pop(next(iter(self._picked)))
        self._picked[actor] = frozenset(ids)

    # ---------------------------------------------------------------- the superadmin's buttons
    async def start(self, actor: int, ids: Collection[int], target: str, at: Place, *, choice: str, code: str = "") -> None:
        """The plan the admin confirmed (with the code, when TOTP is on) runs. *choice*:
        :func:`choice_of` the servers that plan showed — *ids* may have changed in another message;
        *code*: the commits it showed (:attr:`Plan.code`; nothing: none)."""
        await self.users.require_superadmin(actor)
        async with self._lock, self._alone():
            run = await self.run()
            if run is not None and run.open:
                raise FleetError("уже идёт", key="fleet_err_open")
            if choice_of(ids) != choice:
                raise FleetError("выбраны другие серверы", key="fleet_err_choice")
            plan = await self.plan(actor, ids, fresh=True)   # a relay takes the newest tag there is
            if plan.target != target:
                raise FleetError("вышел новый релиз", key="fleet_err_changed", params={"tag": plan.target})
            code = code or code_of("", "")
            # What the plan did not know does not count against what is known now.
            head, tag = (now if code[0] in known else "" for now, known in ((plan.head, "13"), (plan.tag, "23")))
            if GONE in (plan.head, plan.tag):
                raise FleetError("код изменился", key="fleet_err_moved")
            if code_of(head, tag)[0] != code[0]:
                # Without it the run would go on for hours with nothing to compare the code with.
                raise FleetError("GitHub не подтвердил код", key="fleet_err_unsure")
            if code_of(head, tag) != code:
                raise FleetError("код изменился", key="fleet_err_moved")
            if not plan.due:
                raise FleetError("нечего обновлять", key="fleet_err_nothing", params={"tag": plan.target})
            self._run = FleetRun(int(self.clock()), actor, *at, plan.target, list(plan.servers), head=plan.head, tag=plan.tag)
            await self._save()
        await self._audit("fleet_update_started", servers=[s.name for s in plan.due], target=plan.target)
        await self._show()
        self._go()

    @contextlib.asynccontextmanager
    async def _alone(self) -> AsyncIterator[None]:
        """Nothing else works on the servers: a run neither starts nor goes on beside it. The place is
        taken (:meth:`busy`) before the question and kept until the run is written, and the packages do the
        same (services/packages.py ``_free``): of two starts at once one sees the other. Theirs is asked
        first: a start of main's own packages that is over has left the wizard's run."""
        self._starting = True
        try:
            if await self.packages.busy():
                raise FleetError("идёт обновление пакетов", key="fleet_err_packages")
            active = await self.wizard.active()
            if active is not None:
                raise FleetError("мастер занят", key="wizard_busy", params={"id": active.id, "mode": active.mode})
            yield
        finally:
            self._starting = False

    async def _mine(self, actor: int, run_id: int, at: Place, *states: str) -> FleetRun:
        """The run of a button; its message is the one the button was pressed in."""
        await self.users.require_superadmin(actor)
        run = await self.run()
        if run is None or run.id != run_id or run.state not in states:
            raise FleetError("этот прогон закончен", key="fleet_err_over")
        run.chat_id, run.message_id = at
        return run

    async def watch(self, actor: int, at: Place) -> bool:
        """The run that is not over goes on in this message; False when there is none."""
        run = await self.run()
        if run is None or not run.open:
            return False
        await self._mine(actor, run.id, at, run.state)
        await self._save()
        await self._show()
        return True

    async def stop_after(self, actor: int, run_id: int, on: bool, at: Place) -> None:
        """«⏸ Остановить после текущего», or not after all."""
        run = await self._mine(actor, run_id, at, RUNNING)
        run.stop_after = on
        await self._save()
        await self._show()

    async def go_on(self, actor: int, run_id: int, at: Place, *, skip: bool = False) -> None:
        """«🔁 Повторить», «⏭ Пропустить этот», «▶️ Продолжить»."""
        async with self._lock:
            run = await self._mine(actor, run_id, at, STOPPED, PAUSED)
            if self.clock() - run.id > RUN_TTL:
                run.state = ENDED
                await self._save()
                await self._show()
                raise FleetError("подтверждение устарело", key="fleet_err_old")
            async with self._alone():
                server = run.current
                if server is not None and server.state == FAIL:
                    server.state = SKIP if skip else WAIT
                    if not skip:
                        server.why, server.detail, server.wizard_run, server.started, server.finished = "", "", None, None, None
                run.state, run.stop_after = RUNNING, False
                await self._save()
        await self._audit("fleet_update_resumed", skip=skip, server=server.name if server is not None else "")
        await self._show()
        self._go()

    async def end(self, actor: int, run_id: int, at: Place) -> None:
        async with self._lock:
            run = await self._mine(actor, run_id, at, STOPPED, PAUSED)
            run.state = ENDED
            await self._save()
        await self._audit("fleet_update_ended", left=[s.name for s in run.servers if s.state not in OVER])
        await self._show()

    # ---------------------------------------------------------------- the run
    def _go(self) -> None:
        if self._task is None or self._task.done():
            self._task = self.tracked.spawn(self._work(), name="fleet-update")

    async def resume(self) -> None:
        """After the bot's start: on with the run it was in the middle of."""
        run = await self.run()
        if run is not None and run.state == RUNNING:
            logger.info("The update of all servers goes on after a restart (%s)", run.current.name if run.current else "over")
            self._go()

    async def _work(self) -> None:
        """Until nothing runs: a run confirmed while this one still sends the last one's report has
        no other worker (:meth:`_go`)."""
        while (run := self._run) is not None and run.state == RUNNING:
            with use_locale(await self.locale()):
                server = run.current
                if server is None:
                    await self._over(DONE)
                elif server.state == WAIT and run.stop_after:
                    await self._over(PAUSED)
                elif server.main:
                    if not await self._main(run, server):
                        return   # the wizard tells when it is over (wizard_finished)
                else:
                    await self._relay(run, server)

    async def _over(self, state: str) -> None:
        run = self._run
        assert run is not None
        run.state, run.stop_after, run.doing = state, False, None
        await self._save()
        if state == DONE:
            await self._audit("fleet_update_finished", servers={s.name: s.state for s in run.servers})
        await self._show()

    async def _failed(self, server: Server, why: str, detail: str = "") -> None:
        server.state, server.why, server.detail, server.finished = FAIL, why, detail if len(detail) <= DETAIL_MAX else "", int(self.clock())
        await self._audit("fleet_update_stopped", server=server.name, reason=why)
        await self._over(STOPPED)

    async def _begin(self, server: Server) -> None:
        server.state, server.started, server.finished = RUN, int(self.clock()), None
        await self._save()
        await self._show()

    async def _done(self, server: Server, state: str) -> None:
        server.state, server.finished = state, int(self.clock())
        if self._run is not None:
            self._run.doing = None
        await self._save()
        await self._show()

    async def _followed(self, server: Server) -> bool:
        """The run's update of this relay is there to be followed on."""
        op = await self.tracked.get(RELAY_UPDATE, str(server.id))
        return op is not None and op.data.get("fleet") is True

    async def _relay(self, run: FleetRun, server: Server) -> None:
        if server.state == RUN and not await self._followed(server):
            # The bot stopped before the update began: the relay's turn comes anew, with its checks.
            server.state = WAIT
        if server.state == WAIT:
            if moved := await self._moved(run, server):
                await self._failed(server, moved)
                return
            # Tried again: what passed before its first update is still owed.
            server.passed = server.passed or await self._traffic(server.id)
            await self._begin(server)
        if server.state == RUN:
            assert self.update_relay is not None
            try:
                end = await self.update_relay(run.actor, server.id, self.progress)
            except ServiceError as exc:
                logger.warning("Relay %s was not updated: %s", server.name, exc)
                end = RelayEnd("gone")
            except Exception:
                logger.exception("The update of relay %s broke off", server.name)
                end = RelayEnd("failed")
            if end.state not in (OK, NOOP):
                await self._failed(server, end.state, end.detail)
                return
            # A deploy that ran there already is followed on: it may have been a rollback.
            if version_of(end.release) != version_of(run.target) if end.release else end.state == NOOP:
                server.now = end.release or server.now
                await self._failed(server, "other")
                return
            server.then = end.release or server.then
            server.detail = end.detail if len(end.detail) <= DETAIL_MAX else ""
            if server.passed is not True:
                await self._done(server, end.state)
                return
            run.doing = None
            if end.state == OK:
                server.state = CHECK
                await self._save()
            await self._show()
        # Its services may still restart: a failure is believed after TRAFFIC_TRIES.
        for left in reversed(range(TRAFFIC_TRIES)):
            if await self._traffic(server.id) is not False:
                await self._done(server, OK if server.state == CHECK else NOOP)
                return
            if left and await self.timer.wait(self.tracked.stop_event, TRAFFIC_INTERVAL):
                raise asyncio.CancelledError
        server.detail = ""
        await self._failed(server, "traffic")

    async def _moved(self, run: FleetRun, server: Server) -> str:
        """What came out after the confirmation: "release", "branch", "tag" (moved to another commit, or
        deleted), "newtag" (a relay would take another one, with a release or without) or nothing. A run
        takes hours; a relay takes the newest tag there is when its turn comes, wherever it points then,
        and its redeploy.sh, like all of the main server's update, is main's. GitHub that does not answer
        stops nothing: the servers ask it themselves."""
        try:
            if (await self.latest(fresh=True)).tag != run.target:
                return "release"
        except FleetError:
            pass   # what it does say about the code still counts
        tags = await self._tags(fresh=True)
        if tags is not None and run.tag and tags.get(run.target, GONE) != run.tag:
            return "tag"
        if not server.main and relay_takes(tags or ()) not in ("", run.target):
            return "newtag"
        head = await self._head(fresh=True) if run.head else ""
        return "branch" if head and head != run.head else ""

    async def _traffic(self, relay_id: int) -> bool | None:
        try:
            return await self.relays.packages_traffic(relay_id)
        except Exception:
            logger.warning("The traffic through relay %d was not checked", relay_id, exc_info=True)
            return None

    async def _main(self, run: FleetRun, server: Server) -> bool:
        """The wizard's ``update``. True: the step is over already."""
        if server.wizard_run is None:
            # Started right before the bot stopped, its number not kept yet: that run is this one.
            active = await self.wizard.active()
            if server.state == RUN and active is not None and active.mode == UPDATE_MODE and active.started_by == run.actor:
                server.wizard_run = active.id
            else:
                if server.state == WAIT:
                    await self._begin(server)
                waited = 0.0
                while active is not None:
                    if waited >= WIZARD_WAIT:
                        await self._failed(server, "busy")
                        return True
                    if await self.timer.wait(self.tracked.stop_event, WIZARD_INTERVAL):
                        raise asyncio.CancelledError
                    waited += WIZARD_INTERVAL
                    active = await self.wizard.active()
                # Right before the start, not before the wait.
                if moved := await self._moved(run, server):
                    await self._failed(server, moved)
                    return True
                try:
                    server.wizard_run = (await self.wizard.start(run.actor, UPDATE_MODE, chat_id=run.chat_id, confirmed=True)).id
                except ServiceError as exc:
                    logger.warning("The main server's update did not start: %s", exc)
                    await self._failed(server, "busy" if exc.key == "wizard_busy" else "update")
                    return True
            await self._save()
            await self._show()
        try:
            found = await self.wizard.get(server.wizard_run)
        except ServiceError:
            await self._failed(server, "update")
            return True
        if found.active or found.reported_at is None:
            return False
        await self._main_over(server, found)
        return True

    async def owns(self, wizard_run: int) -> bool:
        """The wizard's run is the main server's step of the run here."""
        run = await self.run()
        server = run.current if run is not None and run.state == RUNNING else None
        return server is not None and server.main and server.state == RUN and server.wizard_run == wizard_run

    async def _main_over(self, server: Server, wizard_run: WizardRun) -> None:
        if wizard_run.state == "succeeded":
            await self._done(server, OK)
        else:
            await self._failed(server, "update")

    async def wizard_finished(self, wizard_run: WizardRun) -> None:
        """A listener of services/wizard.py: main's step ended, or an update that was started after
        this one had stopped went through."""
        if wizard_run.mode != UPDATE_MODE:
            return
        run = await self.run()
        server = run.current if run is not None else None
        if run is None or server is None or not server.main:
            return
        own = await self.owns(wizard_run.id)
        if own and self._task is not None and not self._task.done():
            await asyncio.wait({self._task})   # it is about to leave the step to this listener
            own = await self.owns(wizard_run.id)
        if not own and not (run.state == STOPPED and server.state == FAIL and wizard_run.state == "succeeded"):
            return
        with use_locale(await self.locale()):
            run.state = RUNNING
            await self._main_over(server, wizard_run)
        self._go()

    # ---------------------------------------------------------------- the message
    async def progress(self, title: str, done: int | None = None, total: int | None = None) -> None:
        """What runs on the current server now."""
        run = self._run
        if run is not None and run.state == RUNNING and run.doing != (title, done, total):
            run.doing = (title, done, total)
            await self._show(now=False)

    async def _show(self, *, now: bool = True) -> None:
        run = self._run
        if run is None or self.screen is None:
            return
        try:
            moved = await self.screen(run, now)
        except Exception as exc:
            logger.warning("The message of the update of all servers was not shown (%s: %s)", type(exc).__name__, exc)
            self._owed = True
            return
        self._owed = False
        if moved is not None and moved != run.message_id:
            run.message_id = moved
            await self._save()

    async def _audit(self, action: str, **details: Any) -> None:
        run = self._run
        await self.audit.write_best_effort(actor_user_id=run.actor if run is not None else None, action=action,
                                           entity_type=AuditEntityType.WIZARD, entity_id=run.id if run is not None else None, details=details)

    # ---------------------------------------------------------------- a new release
    async def notices_on(self) -> bool:
        return await self.store.get_meta(META_NOTIFY) != "0"

    async def set_notices(self, actor: int, on: bool) -> None:
        await self.users.require_superadmin(actor)
        await self.store.set_meta(META_NOTIFY, "1" if on else "0")
        await self.audit.write_best_effort(actor_user_id=actor, action="fleet_notice_changed", entity_type=AuditEntityType.WIZARD,
                                           entity_id=None, details={"on": on})

    async def tick(self) -> bool:
        """The wizard loop's hook; never a reason to poll faster (False)."""
        if self._owed:
            await self._show()
        try:
            await self.check_release()
        except Exception:
            logger.warning("The check for a new release of the bot failed", exc_info=True)
        return False

    async def check_release(self) -> bool:
        """Every NOTICE_EVERY_SECONDS: a release some server does not have yet is told once."""
        if self.notify is None or not await self.notices_on() or await self.busy():
            return False
        try:
            data = json.loads(await self.store.get_meta(META_NOTICE) or "{}")
        except ValueError:
            data = {}
        kept: dict[str, Any] = data if isinstance(data, dict) else {}
        checked, now = kept.get("checked"), int(self.clock())
        if type(checked) is int and 0 <= now - checked < NOTICE_EVERY_SECONDS:
            return False
        told = str(kept.get("told") or "")
        try:
            release = await self.latest(fresh=True)
        except FleetError:
            release = None   # tried again in NOTICE_EVERY_SECONDS, nobody is bothered with it
        if release is not None and release.tag != told:
            behind = [s for s in await self.servers() if is_behind(s.now, release.tag)]
            if behind:
                await self.notify(release, behind)
            told = release.tag
        await self.store.set_meta(META_NOTICE, json.dumps({"checked": now, "told": told}))
        return True


def is_behind(version: str, tag: str) -> bool:
    """An older release; an agent too old to name one («#2») as well."""
    have, latest = version_of(version), version_of(tag)
    if have is None or latest is None:
        return version.startswith("#")
    return have < latest
