"""A relay's deploy outlives the ssh session that started it (docs/relay.md, «When the
connection drops during an update»).

The deploy runs on the relay in the agent's transient unit ``vpn-relay-update``; the ssh
session that asked for it can die — the bot restarting under redeploy.sh, the network, the
relay's sshd — while the deploy goes on. The bot then follows ``update-status`` to the
deploy's real verdict (services/tracked_ops.py, services/relays.py RelayDeployDetached,
bot/handlers/admin_relays.py ``_follow_deploy``) instead of drawing ❌:

* a drop mid-tests, then succeeded / failed; an update.json of a previous run (or of the
  other kind) is never taken as this run's; a drop before the deploy started, a relay
  that never answers again, a deploy that never ends;
* a connection that never opened is a failure at once, as before;
* the bot restarting while it runs / after it ended (ok and failed): the same message, or
  a new one when it cannot be edited;
* the bot's own SIGTERM draws nothing; an old agent without ``update-status`` keeps the
  old answer with the new text;
* «Обновить» / «Откатить» attach to a deploy already running on the relay;
* a relay behind the hub is followed through the hub;
* every outcome is audited exactly once;
* a second run right after this one («already at vX») never takes its verdict: the followed run
  is pinned by its ``started_at`` and found in ``past`` — or, from an agent before 16, by the
  commit the later run began from; a noop shows no steps.

Everything runs on the fake clock (tests/fake_timer.py) against the fake ssh client.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from test_relay_unified import (  # noqa: F401 — _patch: the autouse UI patches
    ADMIN,
    PROGRESS,
    Callback,
    Env,
    _agent_v,
    _buttons,
    _patch,
    _services,
    fsm,
)

from bot.handlers import admin_relays as ui
from bot.handlers.common import service_error_text
from bot.progress import PROGRESS_EDIT_INTERVAL_SECONDS
from i18n import t, use_locale
from services.errors import ServiceError
from services.relay_ssh import AgentReply, RelaySshError, _ssh_failure
from services.relays import (
    UPDATE_FOLLOW_LIMIT_SECONDS,
    UPDATE_START_GRACE_SECONDS,
    UPDATE_UNREACHABLE_LIMIT_SECONDS,
    RelayDeployDetached,
    judge_update,
    own_update,
    unit_gone_update,
)
from services.tracked_ops import (
    FINISHED,
    GONE_POLLS,
    MAX_AGE_SECONDS,
    MAX_OPS,
    META_KEY,
    OUTCOME_FINISHED,
    OUTCOME_TIMEOUT,
    OUTCOME_UNCONFIRMED,
    RUNNING,
    STALE,
    TrackedOp,
    TrackedOps,
    follow,
    fresh,
)
from utils.display_time import TIME, when

pytestmark = pytest.mark.timeout(60)

POLL = ui.UPDATE_POLL_SECONDS
DROPPED = RelaySshError("ssh-соединение оборвалось", key="relay_ssh_dropped", params={"error": ""})
REFUSED = RelaySshError("ssh: connect refused", key="relay_ssh_failed",
                        params={"error": "ssh: connect to host 198.51.100.7 port 22: Connection refused"})
Answer = Callable[[], AgentReply]


_epoch = 0


@pytest.fixture(autouse=True)
def _one_moment() -> None:
    """The test's «now»: a relay writes a run's ``started_at`` once, so every answer about it has
    the same one. Read from the clock at each answer it moved with the second — another run."""
    global _epoch
    _epoch = int(time.time())


def _now() -> int:
    return _epoch


# ── the relay: a deploy that goes on after its session died ──────────────────


def status(state: str, *, age: int = 0, kind: str = "update", unit: str | None = "active", **extra: Any) -> Answer:
    """An ``update-status`` answer, built when it is asked: update.json of a deploy that
    started *age* seconds ago (the relay's clock), the unit's state (None: an agent
    before 12, which does not say)."""

    def make() -> AgentReply:
        update = {"state": state, "kind": kind, "started_at": _now() - age, **extra}
        payload: dict[str, Any] = {"ok": True, "update": update}
        if unit is not None:
            payload["unit"] = unit
        return AgentReply(0, payload)

    return make


def _idle() -> AgentReply:
    return AgentReply(0, {"ok": True, "update": {}, "unit": "inactive"})


class Relay:
    """The relay's side. ``update`` / ``rollback`` starts and waits for :meth:`cut`, then
    ends with *ends_with* (an ssh error — the session died — or a reply). Every
    ``update-status`` once the deploy started answers the next of *statuses* (the last
    one repeats; a ServiceError is raised: the relay cannot be reached); before it —
    *before* (default: nothing runs). *running*: the deploy already runs (started before
    the bot restarted). *status_gate*: ``status`` waits for it (the bot stops meanwhile)."""

    def __init__(self, world: Env, statuses: list[Answer | ServiceError], *,
                 ends_with: ServiceError | AgentReply = DROPPED, running: bool = False,
                 before: Answer | None = None) -> None:
        self.world = world
        self.statuses = list(statuses)
        self.ends_with = ends_with
        self.before = before or _idle
        self.started = asyncio.Event()
        self._cut = asyncio.Event()
        self.status_gate: asyncio.Event | None = None
        self.status_asked = asyncio.Event()
        if running:
            self.started.set()
        self.original = world.client.call
        world.client.call = self.call  # type: ignore[method-assign]

    def cut(self) -> None:
        self._cut.set()

    def requests(self) -> list[str]:
        return [c["request"] for c in self.world.client.calls]

    async def call(self, *args: Any, **kwargs: Any) -> AgentReply:
        request = args[2]
        if request in ("update", "rollback"):
            await self.original(*args, **kwargs)  # recorded
            self.started.set()
            await self._cut.wait()
            if isinstance(self.ends_with, ServiceError):
                raise self.ends_with
            return self.ends_with
        if request == "update-status":
            await self.original(*args, **kwargs)
            if not self.started.is_set():
                return self.before()
            answer = self.statuses[0] if len(self.statuses) == 1 else self.statuses.pop(0)
            if isinstance(answer, ServiceError):
                raise answer
            return answer()
        if request == "status" and self.status_gate is not None:
            self.status_asked.set()
            await self.status_gate.wait()
        return await self.original(*args, **kwargs)


@pytest.fixture
async def prod(tmp_path: Path) -> Any:
    """The production snapshot's world (test_relay_unified.py): ru1 with its keys."""
    world = await Env(tmp_path).start(production=True)
    yield world
    await world.close()


def _svc(world: Env) -> Any:
    services = _services(world)
    services.tracked_ops = TrackedOps(world.db)
    return services


def _deploy_audits(world: Env, action: str = "relay_agent_update") -> list[dict[str, Any]]:
    return [row["details"] for row in world.audit.rows if row["action"] == action]


async def _stored(services: Any) -> TrackedOp | None:
    return await services.tracked_ops.get(ui.DEPLOY_OP_KIND, "1")


async def _start(world: Env, services: Any, relay: Relay, fake_timer: Any, *, data: str = "admin:relay:1:ag:up:ok",
                 handler: Any = None) -> tuple[Callback, asyncio.Task[Any]]:
    """The update confirmed in the chat; returns once it runs on the relay and the
    animation and the poller wait on the clock."""
    run = Callback(data)
    task = asyncio.create_task((handler or ui.relay_agent_update_run)(run, fsm(), services))
    await relay.started.wait()
    await fake_timer.parked(2)
    return run, task


async def _cut(relay: Relay, fake_timer: Any) -> None:
    """The ssh session dies; returns once the follower and its animation wait on the clock."""
    parks = fake_timer.parks
    relay.cut()
    await fake_timer.parked(parks + 2)


# ── a drop while it runs ──────────────────────────────────────────────────────


async def test_a_drop_mid_tests_follows_the_deploy_to_its_success(prod: Env, fake_timer: Any) -> None:
    """THE bug: the bot restarted under redeploy.sh, ssh exited 255 with nothing on stderr,
    and the screen said «❌ SSH: —» while the relay finished its deploy fine. Now:
    relay_update_detached (the deploy goes on, the bot follows it), then its own verdict."""
    await _agent_v(prod, "12")
    services = _svc(prod)
    relay = Relay(prod, [status("running", progress=PROGRESS), status("running", progress=PROGRESS),
                         status("succeeded", message="updated to v9.1.0")])
    run, task = await _start(prod, services, relay, fake_timer)
    stored = await _stored(services)
    assert stored is not None and (stored.chat_id, stored.message_id, stored.initiator) == (ADMIN, 10, ADMIN)
    assert stored.data == {"command": "update"}
    await fake_timer.advance(POLL)  # the poller reads THIS run's update.json: it runs

    await _cut(relay, fake_timer)
    shown = run.message.edits[-1]
    assert t("relay_update_detached") in shown and "❌" not in shown
    assert "🔄 " + t("deploy_step_tests") in shown, "the steps stay where the deploy is"
    assert _deploy_audits(prod) == [], "nothing is decided yet"

    await fake_timer.drive(task, POLL)
    final = run.message.edits[-1]
    assert "updated to v9.1.0" in final and t("relay_update_followed") in final
    assert "❌" not in final and final.count("✅") >= 8
    assert _buttons(run.message.markups[-1]) == ["admin:relay:1:ag:log", "admin:relay:1"]
    [audit] = _deploy_audits(prod)
    assert audit["ok"] is True and audit["followed"] is True and audit["result"]["state"] == "succeeded"
    requests = relay.requests()
    assert requests[-1] == "status", "after the verdict: the relay's status, as after a live session"
    assert requests.count("update") == 1
    assert await _stored(services) is None and ui.UPDATE_RUNS.running(1) is None


async def test_a_drop_then_a_failed_deploy_shows_its_cause(prod: Env, fake_timer: Any) -> None:
    await _agent_v(prod, "12")
    services = _svc(prod)
    relay = Relay(prod, [status("running", progress=PROGRESS),
                         status("failed", reason="tests", step="tests", message="Phase 1 gate: pytest failed")])
    run, task = await _start(prod, services, relay, fake_timer)
    await fake_timer.advance(POLL)
    await _cut(relay, fake_timer)
    await fake_timer.drive(task, POLL)
    final = run.message.edits[-1]
    assert t("relay_agent_update_failed_cause") in final and "❌ " + t("deploy_step_tests") in final
    assert t("deploy_reason_tests") in final and t("relay_update_followed") in final
    [audit] = _deploy_audits(prod)
    assert audit["ok"] is False and audit["followed"] is True and audit["result"]["reason"] == "tests"
    assert "status" not in relay.requests()[-1:], "no status refresh after a failed deploy"
    assert await _stored(services) is None


async def test_an_old_update_json_is_never_taken_for_this_run(prod: Env, fake_timer: Any) -> None:
    """The session dies before the poller saw anything: update.json still holds the
    previous run's «failed» (an hour old), then a fresh «rollback» (the other kind) — both
    ignored; this run's «running», then its «succeeded», decide."""
    await _agent_v(prod, "12")
    services = _svc(prod)
    relay = Relay(prod, [status("failed", age=3600, reason="tests", step="tests"),
                         status("running", kind="rollback"),
                         status("running", progress=PROGRESS),
                         status("succeeded", message="updated to v9.1.0")])
    run, task = await _start(prod, services, relay, fake_timer)
    await _cut(relay, fake_timer)
    assert t("relay_update_detached_checking") in run.message.edits[-1], "not confirmed yet: «проверяю»"
    await fake_timer.advance(POLL)  # the previous run's «failed»
    await fake_timer.advance(POLL)  # a rollback's «running»
    assert "❌" not in run.message.edits[-1] and _deploy_audits(prod) == []
    await fake_timer.advance(POLL)  # this run: running
    await fake_timer.advance(PROGRESS_EDIT_INTERVAL_SECONDS)  # the animation shows it
    assert t("relay_update_detached") in run.message.edits[-1]
    await fake_timer.drive(task, POLL)
    final = run.message.edits[-1]
    assert "updated to v9.1.0" in final and "❌" not in final
    assert [a["ok"] for a in _deploy_audits(prod)] == [True]


async def test_a_drop_before_the_deploy_started_reports_the_ssh_error(prod: Env, fake_timer: Any) -> None:
    """Only the previous run's update.json, for the whole grace: this deploy never
    started — the answer is the ssh error, «ssh-соединение оборвалось»."""
    await _agent_v(prod, "12")
    services = _svc(prod)
    relay = Relay(prod, [status("succeeded", age=3600, message="updated to v9.0.0")])
    run, task = await _start(prod, services, relay, fake_timer)
    await _cut(relay, fake_timer)
    steps = await fake_timer.drive(task, POLL)
    assert steps * POLL >= UPDATE_START_GRACE_SECONDS, "not before the grace is over"
    assert steps * POLL < UPDATE_START_GRACE_SECONDS + 3 * POLL
    final = run.message.edits[-1]
    assert t("relay_update_unconfirmed", error=t("relay_ssh_dropped")) in final
    assert "updated to v9.0.0" not in final
    [audit] = _deploy_audits(prod)
    assert audit == {"name": "ru1", "ok": False, "result": "relay_ssh_dropped", "followed": True}
    assert await _stored(services) is None


async def test_a_relay_that_never_answers_again_gives_the_ssh_error_after_its_limit(prod: Env, fake_timer: Any) -> None:
    await _agent_v(prod, "12")
    services = _svc(prod)
    relay = Relay(prod, [REFUSED])
    run, task = await _start(prod, services, relay, fake_timer)
    await _cut(relay, fake_timer)
    steps = await fake_timer.drive(task, 600)
    assert UPDATE_UNREACHABLE_LIMIT_SECONDS <= steps * 600 < UPDATE_UNREACHABLE_LIMIT_SECONDS + 1200
    assert t("relay_update_unconfirmed", error=t("relay_ssh_dropped")) in run.message.edits[-1]
    assert [a["ok"] for a in _deploy_audits(prod)] == [False]


async def test_a_deploy_that_never_ends_is_reported_unknown_once(prod: Env, fake_timer: Any) -> None:
    await _agent_v(prod, "12")
    services = _svc(prod)
    relay = Relay(prod, [status("running", progress=PROGRESS)])
    run, task = await _start(prod, services, relay, fake_timer)
    await fake_timer.advance(POLL)
    await _cut(relay, fake_timer)
    await fake_timer.drive(task, UPDATE_FOLLOW_LIMIT_SECONDS)
    final = run.message.edits[-1]
    assert t("relay_update_follow_timeout", minutes=UPDATE_FOLLOW_LIMIT_SECONDS // 60) in final
    assert "❌" not in final and "✅ " + t("deploy_step_verify") not in final
    assert _deploy_audits(prod) == [{"name": "ru1", "ok": None, "result": "unknown", "followed": True}]


@pytest.mark.parametrize("ends_with", [
    pytest.param(DROPPED, id="dropped"),
    pytest.param(RelaySshError("Relay не ответил вовремя", key="relay_ssh_timeout"), id="timeout"),
    pytest.param(AgentReply(-15, {}), id="killed_by_a_signal"),
])
async def test_every_cut_session_is_followed(prod: Env, fake_timer: Any, ends_with: Any) -> None:
    await _agent_v(prod, "12")
    services = _svc(prod)
    relay = Relay(prod, [status("running"), status("succeeded", message="updated to v9.1.0")], ends_with=ends_with)
    run, task = await _start(prod, services, relay, fake_timer)
    await _cut(relay, fake_timer)
    await fake_timer.drive(task, POLL)
    assert "updated to v9.1.0" in run.message.edits[-1]
    assert [a["ok"] for a in _deploy_audits(prod)] == [True]


async def test_a_connection_that_never_opened_fails_at_once(prod: Env, fake_timer: Any) -> None:
    """Refused, no route, a host key, auth: nothing started on the relay — no following."""
    await _agent_v(prod, "12")
    services = _svc(prod)
    relay = Relay(prod, [status("running")], ends_with=REFUSED)
    run, task = await _start(prod, services, relay, fake_timer)
    relay.cut()
    await task
    final = run.message.edits[-1]
    assert t("relay_agent_update_failed", error=service_error_text(REFUSED)) in final
    assert t("relay_update_detached") not in final
    assert relay.requests().count("update-status") == 1, "only the check for a running deploy before the start"
    assert _deploy_audits(prod) == [{"name": "ru1", "ok": False, "result": "relay_ssh_failed"}]
    assert await _stored(services) is None


async def test_an_agent_without_update_status_keeps_the_old_answer_with_the_new_text(prod: Env,
                                                                                     fake_timer: Any) -> None:
    """Agent v2 (no update-status): it cannot be followed — the ssh error at once, as
    before, but said as «SSH-соединение оборвалось», not «SSH: —»."""
    await _agent_v(prod, "2", describe="v3.2.0")
    services = _svc(prod)
    relay = Relay(prod, [status("running")])
    run = Callback("admin:relay:1:ag:up:ok")
    task = asyncio.create_task(ui.relay_agent_update_run(run, fsm(), services))
    await relay.started.wait()
    await fake_timer.parked(1)  # the animation only: no poller for this agent
    relay.cut()
    await task
    final = run.message.edits[-1]
    assert t("relay_agent_update_failed", error=t("relay_ssh_dropped")) in final
    assert "SSH: —" not in final and "update-status" not in relay.requests()
    assert _deploy_audits(prod) == [{"name": "ru1", "ok": False, "result": "relay_ssh_dropped"}]


async def test_an_unknown_agent_refusing_update_status_after_the_drop_gets_the_ssh_error(prod: Env,
                                                                                        fake_timer: Any) -> None:
    """The version was not known: the follower's first ``update-status`` is refused as
    unknown — the ssh error, audited once."""
    await _agent_v(prod, "12")
    await prod.repo.record_agent_status(1, {}, now="t", agent_version="")
    services = _svc(prod)
    relay = Relay(prod, [lambda: AgentReply(2, {"ok": False, "error": "refused: not an agent command"})])
    run, task = await _start(prod, services, relay, fake_timer)
    await _cut(relay, fake_timer)
    await fake_timer.drive(task, POLL)
    assert t("relay_agent_update_failed", error=t("relay_ssh_dropped")) in run.message.edits[-1]
    assert _deploy_audits(prod) == [{"name": "ru1", "ok": False, "result": "relay_ssh_dropped", "followed": True}]


async def test_a_quick_retry_never_takes_the_previous_runs_verdict(prod: Env, fake_timer: Any) -> None:
    """The previous run ended 30 s ago — inside the clocks' 120 s skew — and the new
    session drops before the new deploy writes anything: its «succeeded … v9.0.0» is the
    very file read before the start (the same started_at), so it is not this run's
    verdict (Codex review of PR #411); this run's «running», then its «succeeded», are."""
    await _agent_v(prod, "12")
    services = _svc(prod)
    old = {"state": "succeeded", "kind": "update", "started_at": _now() - 30, "message": "updated to v9.0.0"}

    def previous() -> AgentReply:
        return AgentReply(0, {"ok": True, "update": dict(old), "unit": "inactive"})

    relay = Relay(prod, [previous, previous, status("running"), status("succeeded", message="updated to v9.1.0")],
                  before=previous)
    run, task = await _start(prod, services, relay, fake_timer)
    stored = await _stored(services)
    await _cut(relay, fake_timer)
    await fake_timer.drive(task, POLL)
    final = run.message.edits[-1]
    assert "updated to v9.0.0" not in final and "updated to v9.1.0" in final
    [audit] = _deploy_audits(prod)
    assert audit["result"]["message"] == "updated to v9.1.0"
    assert stored is not None and stored.data.get("previous") == old["started_at"], "kept for a restart too"


async def test_a_restart_after_the_audit_never_audits_the_run_again(prod: Env, fake_timer: Any) -> None:
    """The session lived and the deploy's verdict is audited; the bot stops while the
    status after it is asked (Codex review of PR #411). The stored run is marked audited,
    so the next start shows the verdict without a second row."""
    await _agent_v(prod, "12")
    services = _svc(prod)
    done = AgentReply(0, {"ok": True, "update": {"state": "succeeded", "kind": "update",
                                                 "started_at": _now(), "message": "updated to v9.1.0"}})
    relay = Relay(prod, [status("running")], ends_with=done)
    relay.status_gate = asyncio.Event()
    _run, task = await _start(prod, services, relay, fake_timer)
    relay.cut()
    await relay.status_asked.wait()  # audited; the status after the deploy hangs
    stored = await _stored(services)
    assert stored is not None and stored.data.get("audited") is True
    assert [a["ok"] for a in _deploy_audits(prod)] == [True]
    await services.tracked_ops.shutdown()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    relay.status_gate.set()

    restarted = _svc(prod)
    bot = FakeBot()
    relay.statuses = [status("succeeded", message="updated to v9.1.0", unit="inactive")]
    resumed = await _resumed(restarted, bot, stored)
    await resumed
    assert "updated to v9.1.0" in bot.edits[-1][2]
    assert [a["ok"] for a in _deploy_audits(prod)] == [True], "one row for one deploy"
    assert await _stored(restarted) is None


async def test_a_result_telegram_refused_keeps_the_run_for_the_next_start(prod: Env, fake_timer: Any,
                                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    """Telegram refuses the final edit (rate limits on both tries: safe_edit_message_text
    answers False): the run is not forgotten with its message still showing the steps
    (Codex review of PR #411) — the next start shows the verdict, audited once."""
    await _agent_v(prod, "12")
    services = _svc(prod)
    relay = Relay(prod, [status("running"), status("succeeded", message="updated to v9.1.0")])
    shown: list[str] = []

    async def refusing(message: Any, text: str, reply_markup: Any = None, **_: Any) -> bool:
        if "updated to v9.1.0" in text:
            return False
        shown.append(text)
        return True

    monkeypatch.setattr(ui, "safe_edit_message_text", refusing)
    run = Callback("admin:relay:1:ag:up:ok")
    task = asyncio.create_task(ui.relay_agent_update_run(run, fsm(), services))
    await relay.started.wait()
    await fake_timer.parked(2)
    await _cut(relay, fake_timer)
    await fake_timer.drive(task, POLL)
    stored = await _stored(services)
    assert stored is not None and stored.data.get("audited") is True, "kept, and marked audited"
    assert ui.UPDATE_RUNS.running(1) is None

    bot = FakeBot()
    restarted = _svc(prod)
    resumed = await _resumed(restarted, bot, stored)
    await resumed
    assert "updated to v9.1.0" in bot.edits[-1][2]
    assert [a["ok"] for a in _deploy_audits(prod)] == [True]
    assert await _stored(restarted) is None


# ── the bot's own stop ────────────────────────────────────────────────────────


async def test_the_bots_sigterm_draws_no_failure_and_keeps_the_watch(prod: Env, fake_timer: Any) -> None:
    """redeploy.sh restarts the bot: systemd's SIGTERM kills ssh too («Killed by signal
    15.», exit 255). The message keeps the running steps — no ❌, no «связь потеряна» — and
    the deploy stays stored for the next start."""
    await _agent_v(prod, "12")
    services = _svc(prod)
    relay = Relay(prod, [status("running", progress=PROGRESS)])
    run, task = await _start(prod, services, relay, fake_timer)
    await fake_timer.advance(POLL)
    edits = len(run.message.edits)
    await services.tracked_ops.shutdown()  # main.py's finally, before the loop stops
    relay.cut()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(run.message.edits) == edits, "nothing was drawn after the stop"
    assert "❌" not in run.message.edits[-1]
    assert _deploy_audits(prod) == []
    assert await _stored(services) is not None, "the next start follows it again"
    assert ui.UPDATE_RUNS.running(1) is None


async def test_the_bots_stop_while_following_draws_nothing(prod: Env, fake_timer: Any) -> None:
    await _agent_v(prod, "12")
    services = _svc(prod)
    relay = Relay(prod, [status("running")])
    run, task = await _start(prod, services, relay, fake_timer)
    await _cut(relay, fake_timer)
    await fake_timer.advance(POLL)
    edits = len(run.message.edits)
    await services.tracked_ops.shutdown()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(run.message.edits) == edits and "❌" not in run.message.edits[-1]
    assert _deploy_audits(prod) == [] and await _stored(services) is not None


async def test_an_old_agents_session_killed_by_the_stop_draws_no_failure(prod: Env, fake_timer: Any) -> None:
    await _agent_v(prod, "2", describe="v3.2.0")
    services = _svc(prod)
    relay = Relay(prod, [status("running")])
    run = Callback("admin:relay:1:ag:up:ok")
    task = asyncio.create_task(ui.relay_agent_update_run(run, fsm(), services))
    await relay.started.wait()
    await fake_timer.parked(1)
    edits = len(run.message.edits)
    await services.tracked_ops.shutdown()
    relay.cut()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(run.message.edits) == edits and "❌" not in run.message.edits[-1]


# ── the bot restarted while it ran ────────────────────────────────────────────


class FakeBot:
    """Telegram for a run resumed after the restart: edits by chat and message id."""

    def __init__(self, *, gone: frozenset[int] = frozenset()) -> None:
        self.gone = gone  # messages that can no longer be edited (deleted, too old)
        self.edits: list[tuple[int, int, str, Any]] = []
        self.sent: list[tuple[int, str, Any]] = []

    async def edit_message_text(self, text: str, *, chat_id: int, message_id: int, reply_markup: Any = None,
                                **_: Any) -> None:
        if message_id in self.gone:
            from aiogram.exceptions import TelegramBadRequest
            from aiogram.methods import EditMessageText

            raise TelegramBadRequest(method=EditMessageText(text=text, chat_id=chat_id, message_id=message_id),
                                     message="Bad Request: message to edit not found")
        self.edits.append((chat_id, message_id, text, reply_markup))

    async def send_message(self, chat_id: int, text: str, reply_markup: Any = None, **_: Any) -> Any:
        from types import SimpleNamespace

        self.sent.append((chat_id, text, reply_markup))
        return SimpleNamespace(message_id=500 + len(self.sent))

    def texts(self) -> list[str]:
        return [edit[2] for edit in self.edits] + [sent[1] for sent in self.sent]


def _op(*, age: int = 60, command: str = "update", message_id: int | None = 77) -> TrackedOp:
    return TrackedOp(kind=ui.DEPLOY_OP_KIND, target="1", started_at=_now() - age, initiator=ADMIN,
                     chat_id=ADMIN, message_id=message_id, data={"command": command})


async def _resumed(services: Any, bot: FakeBot, op: TrackedOp) -> asyncio.Task[Any]:
    """main.py's startup: the stored deploy is handed to its resumer (bot/app.py)."""
    await services.tracked_ops.put(op)
    ui.install_relay_deploy_resumer(bot, services)
    assert await services.tracked_ops.resume_on_startup() == 1
    [task] = [task for task in asyncio.all_tasks() if task.get_name() == f"tracked-{ui.DEPLOY_OP_KIND}-1"]
    return task


async def test_a_restart_while_it_runs_follows_it_in_the_same_message(prod: Env, fake_timer: Any) -> None:
    await _agent_v(prod, "12")
    services = _svc(prod)
    bot = FakeBot()
    relay = Relay(prod, [status("running", age=60, progress=PROGRESS), status("running", age=60, progress=PROGRESS),
                         status("succeeded", age=60, message="updated to v9.1.0")], running=True)
    task = await _resumed(services, bot, _op())
    await fake_timer.parked(2)  # asked at once, then the follower and its animation wait
    chat, message, first, _ = bot.edits[0]
    assert (chat, message) == (ADMIN, 77) and t("relay_update_resumed") in first
    await fake_timer.drive(task, POLL)
    assert bot.sent == [] and {(c, m) for c, m, _, _ in bot.edits} == {(ADMIN, 77)}
    final = bot.edits[-1][2]
    assert "updated to v9.1.0" in final and t("relay_update_followed") in final and "❌" not in final
    assert _buttons(bot.edits[-1][3]) == ["admin:relay:1:ag:log", "admin:relay:1"]
    assert relay.requests().count("update") == 0, "nothing new was started"
    assert [a["ok"] for a in _deploy_audits(prod)] == [True]
    assert await _stored(services) is None and ui.UPDATE_RUNS.running(1) is None


async def test_a_restart_after_it_succeeded_shows_the_verdict(prod: Env, fake_timer: Any) -> None:
    await _agent_v(prod, "12")
    services = _svc(prod)
    bot = FakeBot()
    Relay(prod, [status("succeeded", age=50, message="updated to v9.1.0", unit="inactive")], running=True)
    task = await _resumed(services, bot, _op())
    await task
    final = bot.edits[-1][2]
    assert "updated to v9.1.0" in final and t("relay_update_followed") in final
    assert [a["ok"] for a in _deploy_audits(prod)] == [True]
    assert await _stored(services) is None


async def test_a_restart_after_it_failed_shows_the_failure(prod: Env, fake_timer: Any) -> None:
    await _agent_v(prod, "12")
    services = _svc(prod)
    bot = FakeBot()
    Relay(prod, [status("failed", age=50, reason="tests", step="tests", unit="failed",
                        message="Phase 1 gate: pytest failed")], running=True)
    task = await _resumed(services, bot, _op())
    await task
    final = bot.edits[-1][2]
    assert "❌ " + t("deploy_step_tests") in final and t("deploy_reason_tests") in final
    assert [a["ok"] for a in _deploy_audits(prod)] == [False]
    assert await _stored(services) is None


async def test_a_unit_killed_without_a_verdict_is_a_failure(prod: Env, fake_timer: Any) -> None:
    """update.json still «running» but the agent (12) says its unit is gone (killed, the
    relay rebooted): the failure ``update`` itself reports then — not a wait of 4 hours.
    Believed after three answers in a row over a minute (services/tracked_ops.py steady)."""
    await _agent_v(prod, "12")
    services = _svc(prod)
    bot = FakeBot()
    relay = Relay(prod, [status("running", age=50, progress=PROGRESS, unit="inactive")], running=True)
    task = await _resumed(services, bot, _op())
    await fake_timer.parked(2)
    assert not task.done() and _deploy_audits(prod) == [], "one answer is not believed"
    await fake_timer.drive(task, POLL)
    assert relay.requests().count("update-status") >= GONE_POLLS
    final = bot.edits[-1][2]
    assert t("relay_agent_update_failed_cause") in final and t("svc_update_unit_ended_without_result_update") in final
    [audit] = _deploy_audits(prod)
    assert audit["ok"] is False and audit["result"]["state"] == "failed"


async def test_a_message_that_cannot_be_edited_is_replaced_by_a_new_one(prod: Env, fake_timer: Any) -> None:
    await _agent_v(prod, "12")
    services = _svc(prod)
    bot = FakeBot(gone=frozenset({77}))
    relay = Relay(prod, [status("running", age=60), status("succeeded", age=60, message="updated to v9.1.0")],
                  running=True)
    task = await _resumed(services, bot, _op())
    await fake_timer.parked(2)
    assert [chat for chat, _, _ in bot.sent] == [ADMIN] and t("relay_update_resumed") in bot.sent[0][1]
    stored = await _stored(services)
    assert stored is not None and stored.message_id == 501, "a next restart finds the new message"
    await fake_timer.drive(task, POLL)
    assert len(bot.sent) == 1 and {m for _, m, _, _ in bot.edits} == {501}, "then the new message is edited"
    assert "updated to v9.1.0" in bot.edits[-1][2]
    assert relay.requests().count("update") == 0


async def test_a_restart_follows_a_rollback_as_a_rollback(prod: Env, fake_timer: Any) -> None:
    await _agent_v(prod, "12")
    services = _svc(prod)
    bot = FakeBot()
    Relay(prod, [status("running", age=60, kind="rollback"),
                 status("succeeded", age=60, kind="rollback", message="rolled back to v9.0.0")], running=True)
    task = await _resumed(services, bot, _op(command="rollback"))
    await fake_timer.parked(2)
    await fake_timer.drive(task, POLL)
    final = bot.edits[-1][2]
    assert final.startswith(t("relay_rollback_title", name="ru1")) and "rolled back to v9.0.0" in final
    assert _deploy_audits(prod) == [] and [a["ok"] for a in _deploy_audits(prod, "relay_agent_rollback")] == [True]


async def test_a_relay_deleted_meanwhile_drops_the_watch(prod: Env, fake_timer: Any) -> None:
    services = _svc(prod)
    bot = FakeBot()
    op = TrackedOp(kind=ui.DEPLOY_OP_KIND, target="999", started_at=_now(), initiator=ADMIN,
                   chat_id=ADMIN, message_id=77, data={"command": "update"})
    await services.tracked_ops.put(op)
    await ui.resume_relay_deploy(bot, services, op)
    assert await services.tracked_ops.all() == []


# ── «Обновить» / «Откатить» while a deploy runs on the relay ───────────────────


async def test_update_attaches_to_a_deploy_already_running(prod: Env, fake_timer: Any) -> None:
    """Started before the bot restarted (or from another chat): «⬆️ Обновить» shows THAT
    deploy — no plan, no confirmation, no second update."""
    await _agent_v(prod, "12")
    services = _svc(prod)
    relay = Relay(prod, [status("running", age=300, progress=PROGRESS), status("running", age=300),
                         status("succeeded", age=300, message="updated to v9.1.0")], running=True)
    plan = Callback("admin:relay:1:ag:up")
    task = asyncio.create_task(ui.relay_agent_update(plan, fsm(), services))
    await fake_timer.parked(2)
    assert plan.alerts[0][0] == t("relay_update_attaching")
    attached = plan.message.edits[-1]
    assert "🔄 " + t("deploy_step_tests") in attached and t("relay_update_confirm_code") not in attached
    started = when(_now() - 300, TIME)
    assert t("relay_update_attached", time=started) in attached
    stored = await _stored(services)
    assert stored is not None and stored.data == {"command": "update"}
    again = Callback("admin:relay:1:ag:up")
    await ui.relay_agent_update(again, fsm(), services)
    assert again.alerts[-1] == (t("relay_update_already_running", id=ui.UPDATE_RUNS.running(1)), True)
    await fake_timer.drive(task, POLL)
    assert "updated to v9.1.0" in plan.message.edits[-1]
    assert relay.requests().count("update") == 0
    assert [a["ok"] for a in _deploy_audits(prod)] == [True]


async def test_rollback_attaches_to_a_running_rollback(prod: Env, fake_timer: Any) -> None:
    await _agent_v(prod, "12")
    services = _svc(prod)
    relay = Relay(prod, [status("running", age=30, kind="rollback"),
                         status("succeeded", age=30, kind="rollback", message="rolled back to v9.0.0")], running=True)
    press = Callback("admin:relay:1:ag:rb")
    task = asyncio.create_task(ui.relay_agent_rollback(press, fsm(), services))
    await fake_timer.parked(2)
    assert press.message.edits[-1].startswith(t("relay_rollback_title", name="ru1"))
    await fake_timer.drive(task, POLL)
    assert "rolled back to v9.0.0" in press.message.edits[-1]
    assert relay.requests().count("rollback") == 0
    assert [a["ok"] for a in _deploy_audits(prod, "relay_agent_rollback")] == [True]


async def test_update_pressed_while_a_rollback_runs_follows_the_rollback(prod: Env, fake_timer: Any) -> None:
    await _agent_v(prod, "12")
    services = _svc(prod)
    Relay(prod, [status("running", age=30, kind="rollback"),
                 status("succeeded", age=30, kind="rollback", message="rolled back")], running=True)
    plan = Callback("admin:relay:1:ag:up")
    task = asyncio.create_task(ui.relay_agent_update(plan, fsm(), services))
    await fake_timer.parked(2)
    await fake_timer.drive(task, POLL)
    assert plan.message.edits[-1].startswith(t("relay_rollback_title", name="ru1"))
    assert [a["ok"] for a in _deploy_audits(prod, "relay_agent_rollback")] == [True]
    assert _deploy_audits(prod) == []


async def test_a_dead_unit_with_a_stale_running_file_is_not_attached(prod: Env, fake_timer: Any) -> None:
    """update.json «running» from a deploy whose unit died: nothing to attach to — the plan."""
    await _agent_v(prod, "12")
    services = _svc(prod)
    Relay(prod, [status("running", age=300, unit="failed")], running=True)
    plan = Callback("admin:relay:1:ag:up")
    await ui.relay_agent_update(plan, fsm(), services)
    assert plan.message.edits[-1].count("⚪") == 8 and "admin:relay:1:ag:up:ok" in _buttons(plan.message.markups[-1])


async def test_a_deploy_started_between_the_plan_and_the_confirmation_is_followed_to_its_end(
    prod: Env, fake_timer: Any,
) -> None:
    """The plan showed nothing running; by «✅ Подтвердить» a deploy had started (another chat):
    the run attaches to it — and its own update.json is never taken for «the previous run»."""
    await _agent_v(prod, "12")
    services = _svc(prod)
    began = _now() - 30
    relay = Relay(prod, [status("running", started_at=began), status("running", started_at=began),
                         status("succeeded", started_at=began, message="updated to v9.1.0")], running=True)
    run = Callback("admin:relay:1:ag:up:ok")
    task = asyncio.create_task(ui.relay_agent_update_run(run, fsm(), services))
    try:
        await fake_timer.parked(2)
        await fake_timer.drive(task, POLL, steps=40)
        assert task.done(), "still waiting: the attached deploy's own status was taken for a stale one"
        assert "updated to v9.1.0" in run.message.edits[-1]
        assert relay.requests().count("update") == 0
        assert [a["ok"] for a in _deploy_audits(prod)] == [True]
    finally:
        if not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task


async def test_a_unit_state_the_agent_could_not_read_keeps_the_deploy_followed(prod: Env, fake_timer: Any) -> None:
    """``unit: unknown`` (the agent's 10 s probe of the unit timed out) proves nothing: the
    bot keeps following and shows the deploy's real result, not a made-up failure."""
    await _agent_v(prod, "12")
    services = _svc(prod)
    relay = Relay(prod, [status("running", unit="unknown"), status("running", unit="unknown"),
                         status("succeeded", message="updated to v9.1.0")])
    run, task = await _start(prod, services, relay, fake_timer)
    await _cut(relay, fake_timer)
    await fake_timer.drive(task, POLL)
    assert "updated to v9.1.0" in run.message.edits[-1]
    assert [a["ok"] for a in _deploy_audits(prod)] == [True]


async def test_a_drop_during_a_rollback_follows_the_rollback(prod: Env, fake_timer: Any) -> None:
    await _agent_v(prod, "12")
    services = _svc(prod)
    relay = Relay(prod, [status("running", kind="update"), status("running", kind="rollback"),
                         status("succeeded", kind="rollback", message="rolled back to v9.0.0")])
    run, task = await _start(prod, services, relay, fake_timer, data="admin:relay:1:ag:rb:ok",
                             handler=ui.relay_agent_rollback_run)
    await _cut(relay, fake_timer)
    await fake_timer.drive(task, POLL)
    final = run.message.edits[-1]
    assert "rolled back to v9.0.0" in final and t("relay_update_followed") in final
    assert [a["ok"] for a in _deploy_audits(prod, "relay_agent_rollback")] == [True]
    stored = await services.tracked_ops.all()
    assert stored == []


# ── a second run right after this one (2026-12-23) ───────────────────────────
OLD, NEW = "a" * 40, "b" * 40
STEP_TITLES = ("deploy_step_tests", "deploy_step_verify")


def _noop_after(began: int, **extra: Any) -> dict[str, Any]:
    """update.json of a second ``update``: a second long, a minute later."""
    return {"state": "noop", "kind": "update", "started_at": began + 60, "finished_at": began + 61, "from_commit": NEW,
            "release": "v9.1.0", "message": "already at or past v9.1.0", "msg": "already_past", "args": {"latest": "v9.1.0"},
            **extra}


def _was(began: int, state: str = "succeeded", **extra: Any) -> dict[str, Any]:
    return {"state": state, "kind": "update", "started_at": began, "from_commit": OLD, "release": "v9.1.0",
            **({"to_commit": NEW, "message": "updated to v9.1.0"} if state == "succeeded" else {}), **extra}


def _answers(update: dict[str, Any], unit: str = "inactive") -> Answer:
    return lambda: AgentReply(0, {"ok": True, "update": dict(update), "unit": unit})


@pytest.mark.parametrize("agent", ["16", "15"], ids=["past", "agent_before_past"])
async def test_a_later_noop_never_takes_the_place_of_this_runs_success(prod: Env, fake_timer: Any, agent: str) -> None:
    """THE bug of 2026-12-23: the session died, a second ``update`` («already at vX», a second
    long) replaced update.json before the bot asked again — the screen said «noop» over green
    steps and nobody ever audited the deploy that had succeeded."""
    await _agent_v(prod, agent)
    services = _svc(prod)
    began = _now()
    later = _noop_after(began, **({"past": [_was(began)]} if agent == "16" else {}))
    relay = Relay(prod, [_answers(_was(began, "running", progress=PROGRESS), "active"), _answers(later)])
    run, task = await _start(prod, services, relay, fake_timer)
    await fake_timer.advance(POLL)  # seen running: pinned
    stored = await _stored(services)
    assert stored is not None and stored.data["run"]["started_at"] == began and stored.data["run"]["from_commit"] == OLD
    await _cut(relay, fake_timer)
    await fake_timer.drive(task, POLL)
    final = run.message.edits[-1]
    assert "✅" in final and "already at" not in final and "❌" not in final
    [audit] = _deploy_audits(prod)
    assert audit["ok"] is True and audit["result"]["state"] == "succeeded" and audit["result"]["to_commit"] == NEW
    assert audit["result"]["started_at"] == began


async def test_a_live_sessions_answer_about_another_run_gives_way_to_its_own(prod: Env, fake_timer: Any) -> None:
    await _agent_v(prod, "16")
    services = _svc(prod)
    began = _now()
    answer = AgentReply(0, {"ok": True, "update": _noop_after(began, past=[_was(began)])})
    relay = Relay(prod, [_answers(_was(began, "running", progress=PROGRESS), "active")], ends_with=answer)
    run, task = await _start(prod, services, relay, fake_timer)
    await fake_timer.advance(POLL)
    relay.cut()
    await task
    assert "updated to v9.1.0" in run.message.edits[-1]
    assert [a["result"]["state"] for a in _deploy_audits(prod)] == ["succeeded"]


@pytest.mark.parametrize("agent", ["16", "15"], ids=["past", "agent_before_past"])
async def test_a_restarted_bot_still_finds_the_run_it_followed(prod: Env, fake_timer: Any, agent: str) -> None:
    await _agent_v(prod, agent)
    services = _svc(prod)
    bot = FakeBot()
    began = _now() - 90
    later = _noop_after(began, **({"past": [_was(began)]} if agent == "16" else {}))
    Relay(prod, [_answers(later)], running=True)
    op = TrackedOp(kind=ui.DEPLOY_OP_KIND, target="1", started_at=began, initiator=ADMIN, chat_id=ADMIN, message_id=77,
                   data={"command": "update", "run": {"started_at": began, "kind": "update", "from_commit": OLD, "release": "v9.1.0"}})
    task = await _resumed(services, bot, op)
    await task
    assert [(a["ok"], a["result"]["state"]) for a in _deploy_audits(prod)] == [(True, "succeeded")]
    assert "already at" not in bot.edits[-1][2]


async def test_nothing_to_update_shows_no_steps(prod: Env, fake_timer: Any) -> None:
    await _agent_v(prod, "16")
    services = _svc(prod)
    noop = _noop_after(_now() - 60)
    relay = Relay(prod, [_answers(noop)], ends_with=AgentReply(0, {"ok": True, "update": noop}))
    with use_locale("ru"):
        run, task = await _start(prod, services, relay, fake_timer)
        relay.cut()
        await task
        final = run.message.edits[-1]
        assert "✅ Уже стоит последняя версия (v9.1.0)" in final
        assert not [key for key in STEP_TITLES if t(key) in final], "no deploy ran: there are no steps to show"
    assert [a["result"]["state"] for a in _deploy_audits(prod)] == ["noop"]


async def test_the_success_reads_updated_to_the_release(prod: Env, fake_timer: Any) -> None:
    await _agent_v(prod, "16")
    services = _svc(prod)
    said = {"rollback": {"text": "updated", "msg": "updated", "args": {}}, "latest": "v9.1.0"}
    done = _was(_now(), msg="to", args=said)
    relay = Relay(prod, [_answers(_was(done["started_at"], "running"), "active")],
                  ends_with=AgentReply(0, {"ok": True, "update": done}))
    with use_locale("ru"):
        run, task = await _start(prod, services, relay, fake_timer)
        relay.cut()
        await task
    assert "✅ Обновлено до v9.1.0" in run.message.edits[-1]


def test_own_update() -> None:
    run = {"started_at": 100, "kind": "update", "from_commit": OLD, "release": "v9.1.0"}
    mine = _was(100)
    assert own_update(mine, run) == mine
    assert own_update(_noop_after(100, past=[mine]), run) == mine
    assert (own_update(_noop_after(100, past=[_was(100, "running")]), run) or {})["state"] == "failed", "it wrote no verdict"
    guessed = own_update(_noop_after(100), run)
    assert guessed is not None and (guessed["state"], guessed["to_commit"]) == ("succeeded", NEW)
    unmoved = own_update(_noop_after(100, from_commit=OLD), run)
    assert unmoved is not None and unmoved["state"] == "failed", "the checkout never moved"
    begins = {"state": "running", "started_at": 160}
    assert own_update(begins, run) is None, "the later run has not said yet where it began"
    # Not seen running: the first run after the one before the start.
    before = _was(10)
    assert own_update(_noop_after(100, past=[mine, before]), None, started_at=100, previous=10) == mine
    assert (own_update(_noop_after(100, past=[before]), None, started_at=100, previous=10) or {})["state"] == "noop"


async def test_a_systemd_silent_for_a_moment_is_not_a_failed_deploy(prod: Env, fake_timer: Any) -> None:
    await _agent_v(prod, "16")
    services = _svc(prod)
    bot = FakeBot()
    began = _now() - 60
    going = _was(began, "running", progress=PROGRESS)
    Relay(prod, [_answers(going, "inactive"), _answers(going, "inactive"), _answers(going, "active"),
                 _answers(_was(began))], running=True)
    task = await _resumed(services, bot, _op())
    await fake_timer.parked(2)
    await fake_timer.drive(task, POLL)
    assert [a["ok"] for a in _deploy_audits(prod)] == [True]


# ── the packages summary in the relay's status ───────────────────────────────
async def test_a_fresh_packages_summary_is_kept_and_an_older_poll_never_replaces_it(prod: Env) -> None:
    await _agent_v(prod, "16")

    async def kept() -> dict[str, Any]:
        agent = (await prod.relay()).agent
        assert agent is not None
        return dict(agent.last_status or {})

    async def poll(checked_at: int) -> None:
        prod.client.replies["status"] = AgentReply(0, {"ok": True, "agent": "16", "check": {"rc": 0}, "packages": {
            "checked_at": checked_at, "digest": str(checked_at), "reboot_skip": {"at": 5, "keys": ["dpkg_audit"]}}})
        await prod.service.agent_status(ADMIN, 1)

    await poll(100)
    assert await prod.service.record_packages(1, {"checked_at": 200, "digest": "200"}) is True
    status = await kept()
    assert status["packages"] == {"checked_at": 200, "digest": "200", "reboot_skip": {"at": 5, "keys": ["dpkg_audit"]}}
    assert status["check"] == {"rc": 0} and status["agent"] == "16", "nothing else of the status changed"
    await poll(100)
    assert (await kept())["packages"]["digest"] == "200", "a poll that left before the check"
    assert await prod.service.record_packages(1, {"checked_at": 150, "digest": "150"}) is False
    await poll(300)
    assert (await kept())["packages"]["digest"] == "300"
    assert await prod.service.record_packages(99, {"checked_at": 400}) is False


# ── a relay behind the hub ────────────────────────────────────────────────────


async def test_a_followed_success_confirms_the_input_filter_and_records_the_status(tmp_path: Path) -> None:
    """The same as after a session that lived: the status, input-confirm, the record."""
    from test_relay_jump import PENDING, World

    world = await World().start(tmp_path)
    try:
        world.client.answer("status", AgentReply(0, {"ok": True, "agent": "16", "input_status": PENDING}))
        world.client.answer("input-confirm", AgentReply(0, {"ok": True, "input_status": "CONFIRMED by ssh-session"}))
        await world.service.finish_followed(ADMIN, world.ru1.id, "update", _was(100))
        assert [request for _, request, *_ in world.client.requests()][:2] == ["status", "input-confirm"]
        relay = await world.repo.get_by_id(world.ru1.id)
        assert relay is not None and relay.agent is not None and relay.agent.agent_version == "16"
    finally:
        await world.close()


async def test_the_packages_of_a_relay_behind_the_hub_are_followed_through_it(tmp_path: Path) -> None:
    from test_relay_jump import HUB_IP, NOW, RU_IP, World

    world = await World().start(tmp_path)
    try:
        await world.repo.record_agent_status(world.ru1.id, {"agent": "16"}, now=NOW, agent_version="16")
        await world.service.set_via_hub(ADMIN, world.ru1.id, True)
        world.client.calls.clear()
        world.client.errors = [DROPPED]
        with pytest.raises(RelayDeployDetached):
            await world.service.packages_upgrade(ADMIN, world.ru1.id, "all", repair=True)
        said = {"run": {"state": "running", "started_at": 5}, "unit": "unknown", "alive": True}
        world.client.answer("pkg-status", AgentReply(0, {"ok": True, **said}))
        assert await world.service.packages_status(world.ru1.id) == said
        assert world.client.requests() == [(RU_IP, "pkg-upgrade scope=all repair=1", HUB_IP), (RU_IP, "pkg-status", HUB_IP)]
    finally:
        await world.close()


async def test_a_repair_needs_an_agent_that_knows_it(tmp_path: Path) -> None:
    from test_relay_jump import NOW, World

    world = await World().start(tmp_path)
    try:
        await world.repo.record_agent_status(world.ru1.id, {"agent": "15"}, now=NOW, agent_version="15")
        for _ in range(2):
            with pytest.raises(ServiceError) as caught:
                await world.service.packages_upgrade(ADMIN, world.ru1.id, "all", repair=True)
            assert caught.value.key == "relay_agent_outdated", "refused before the relay is asked, and not left busy"
        assert world.client.calls == []
    finally:
        await world.close()


async def test_a_relay_behind_the_hub_is_followed_through_the_hub(tmp_path: Path) -> None:
    from test_relay_jump import HUB_IP, NOW, RU_IP, World

    world = await World().start(tmp_path)
    try:
        await world.repo.record_agent_status(world.ru1.id, {"agent": "12"}, now=NOW, agent_version="12")
        await world.service.set_via_hub(ADMIN, world.ru1.id, True)
        world.client.calls.clear()
        world.client.errors = [DROPPED]
        with pytest.raises(RelayDeployDetached) as exc:
            await world.service.update_agent(ADMIN, world.ru1.id, started_at=1_800_000_000)
        assert exc.value.cause is DROPPED and exc.value.started_at == 1_800_000_000
        assert "relay_agent_update" not in world.audit.actions(), "not audited before its verdict"

        update = {"state": "succeeded", "kind": "update", "started_at": 1_800_000_030, "message": "updated"}
        world.client.answer("update-status", AgentReply(0, {"ok": True, "update": update, "unit": "inactive"}))
        answer = await world.service.update_status(ADMIN, world.ru1.id)
        assert answer == (update, "inactive")
        assert judge_update(answer[0], command="update", started_at=1_800_000_000, unit=answer[1]) == FINISHED
        await world.service.finish_followed(ADMIN, world.ru1.id, "update", update)
        assert world.client.requests() == [(RU_IP, "update", HUB_IP), (RU_IP, "update-status", HUB_IP),
                                           (RU_IP, "status", HUB_IP)]
        assert world.audit.actions().count("relay_agent_update") == 1
    finally:
        await world.close()


# ── the pieces ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("stderr", "key"), [
    pytest.param("", "relay_ssh_dropped", id="nothing_on_stderr"),
    pytest.param("Killed by signal 15.\n", "relay_ssh_dropped", id="killed"),
    pytest.param("Connection to 198.51.100.7 closed by remote host.\n", "relay_ssh_dropped", id="closed_by_peer"),
    pytest.param("Timeout, server 198.51.100.7 not responding.\n", "relay_ssh_dropped", id="server_alive"),
    pytest.param("client_loop: send disconnect: Broken pipe\n", "relay_ssh_dropped", id="broken_pipe"),
    pytest.param("ssh: connect to host 198.51.100.7 port 22: Connection refused\n", "relay_ssh_refused",
                 id="refused"),
    pytest.param("kex_exchange_identification: Connection closed by remote host\n", "relay_ssh_banner_cut",
                 id="closed_at_connect"),
    pytest.param("root@198.51.100.7: Permission denied (publickey).\n", "relay_ssh_key_refused", id="auth"),
])
def test_what_an_ssh_exit_255_means(stderr: str, key: str) -> None:
    error = _ssh_failure(stderr, via=None, target="198.51.100.7")
    assert error.key == key


@pytest.mark.parametrize("lang", ["ru", "en"])
def test_a_session_cut_with_nothing_on_stderr_says_so(lang: str) -> None:
    error = _ssh_failure("", via=None, target="198.51.100.7")
    with use_locale(lang):
        text = t("relay_ssh_dropped")
        assert service_error_text(error) == text and "—" not in text and "{" not in text


def test_judge_update() -> None:
    now = 1_800_000_000

    def judged(update: dict[str, Any], command: str = "update", unit: str | None = None) -> str:
        return judge_update(update, command=command, started_at=now, unit=unit)

    assert judged({}) == STALE
    assert judged({"state": "succeeded", "started_at": now - 3600}) == STALE, "a previous run"
    assert judged({"state": "running", "started_at": now - 60}) == RUNNING, "within the clocks' skew"
    assert judged({"state": "running", "started_at": now + 30, "kind": "rollback"}) == STALE, "the other kind"
    assert judged({"state": "running", "started_at": now + 30, "kind": "rollback"}, "rollback") == RUNNING
    assert judged({"state": "running", "started_at": now + 30}) == RUNNING, "an agent before 7: no kind is update"
    for state in ("succeeded", "noop", "failed"):
        assert judged({"state": state, "started_at": now + 5}) == FINISHED
    assert judged({"state": "running", "started_at": now + 5}, unit="active") == RUNNING
    assert judged({"state": "running", "started_at": now + 5}, unit="failed") == FINISHED
    assert judged({"state": "running", "started_at": now + 5}, unit="inactive") == FINISHED
    assert judged({"state": "running", "started_at": now + 5}, unit="unknown") == RUNNING, "the probe failed"
    assert judged({"state": "running", "started_at": now + 5}, unit="deactivating") == RUNNING
    assert judged({"state": "running", "started_at": "soon"}) == STALE
    assert judged({"state": "odd", "started_at": now + 5}) == STALE
    gone = unit_gone_update({"state": "running", "started_at": now, "progress": {"step": "tests"}})
    assert gone["state"] == "failed" and gone["progress"] == {"step": "tests"}


def test_fresh() -> None:
    assert fresh(100, 100, skew=0) and fresh(90, 100, skew=10) and not fresh(89, 100, skew=10)
    assert not fresh(True, 0, skew=0) and not fresh(None, 0, skew=0) and fresh(100.5, 100, skew=0)


class _Waiter:
    def __init__(self) -> None:
        self.t = 0.0

    def now(self) -> float:
        return self.t

    async def wait(self, event: asyncio.Event, timeout: float) -> bool:
        if event.is_set():
            return True
        self.t += timeout
        return False


async def test_follow_counts_the_grace_from_the_first_answer() -> None:
    """A relay that cannot be reached for minutes, then answers only stale: the grace
    starts at the first answer, not at the start of the following."""
    answers: list[Any] = [None] * 30 + [{"stale": 1}] * 20

    async def fetch() -> Any:
        return answers.pop(0)

    timer = _Waiter()
    result = await follow(fetch, lambda s: STALE, timer=timer, interval=10, limit=3600, start_grace=90)
    assert result.outcome == OUTCOME_UNCONFIRMED and result.reachable is True
    assert timer.t == 300 + 90, "30 answers of nothing (0…290 s), the first stale one at 300 s"


async def test_follow_raises_cancelled_when_the_bot_stops() -> None:
    stop = asyncio.Event()
    calls = 0

    async def fetch() -> Any:
        nonlocal calls
        calls += 1
        stop.set()  # the stop arrives while the status is being read
        return {"state": "running"}

    with pytest.raises(asyncio.CancelledError):
        await follow(fetch, lambda s: RUNNING, timer=_Waiter(), interval=10, limit=3600, start_grace=90, stop=stop)
    assert calls == 1


async def test_follow_keeps_asking_through_errors_and_reports_progress() -> None:
    answers: list[Any] = [ServiceError("down", key="relay_ssh_failed"), {"n": 1}, {"n": 2}, {"n": 3, "done": True}]
    seen: list[int] = []

    async def fetch() -> Any:
        answer = answers.pop(0)
        if isinstance(answer, ServiceError):
            raise answer
        return answer

    async def on_status(status: Any) -> None:
        seen.append(status["n"])

    result = await follow(fetch, lambda s: FINISHED if s.get("done") else RUNNING, timer=_Waiter(), interval=10,
                          limit=3600, start_grace=90, on_status=on_status)
    assert result.outcome == OUTCOME_FINISHED and result.status == {"n": 3, "done": True} and seen == [1, 2]


async def test_follow_times_out_once_confirmed() -> None:
    async def fetch() -> Any:
        return {"state": "running"}

    timer = _Waiter()
    result = await follow(fetch, lambda s: RUNNING, timer=timer, interval=10, limit=100, start_grace=90,
                          first_at_once=False)
    assert result.outcome == OUTCOME_TIMEOUT and result.confirmed and timer.t == 100


class _Meta:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    async def get_meta(self, key: str) -> str | None:
        return self.values.get(key)

    async def set_meta(self, key: str, value: str) -> None:
        self.values[key] = value


async def test_tracked_ops_are_bounded_and_survive_a_damaged_value() -> None:
    clock = [2_000_000_000.0]
    meta = _Meta()
    ops = TrackedOps(meta, clock=lambda: clock[0])
    for n in range(MAX_OPS + 5):
        await ops.put(TrackedOp(kind="k", target=str(n), started_at=int(clock[0]), initiator=1))
    stored = await ops.all()
    assert len(stored) == MAX_OPS and stored[0].target == "5", "the oldest go first"
    await ops.put(TrackedOp(kind="k", target="40", started_at=int(clock[0]), initiator=1, message_id=9))
    assert [op.message_id for op in await ops.all() if op.target == "40"] == [9], "replaced, not doubled"
    clock[0] += MAX_AGE_SECONDS + 1
    assert await ops.all() == [], "aged out"
    meta.values[META_KEY] = "{not json"
    assert await ops.all() == []
    meta.values[META_KEY] = json.dumps([{"kind": "k"}, 5, {"kind": "k", "target": "1", "started_at": int(clock[0]),
                                                           "initiator": 1, "chat_id": True, "data": [1]}])
    [op] = await ops.all()
    assert op.chat_id is None and op.data == {}
    await ops.drop("k", "1")
    assert await ops.all() == []


async def test_resume_on_startup_hands_each_kind_to_its_resumer() -> None:
    meta = _Meta()
    ops = TrackedOps(meta)
    now = _now()
    await ops.put(TrackedOp(kind="mine", target="1", started_at=now, initiator=1))
    await ops.put(TrackedOp(kind="nobody", target="2", started_at=now, initiator=1))
    resumed: list[str] = []
    gate = asyncio.Event()

    async def resumer(op: TrackedOp) -> None:
        resumed.append(op.target)
        await gate.wait()

    ops.register("mine", resumer)
    assert await ops.resume_on_startup() == 1
    await asyncio.sleep(0)
    assert resumed == ["1"]
    await ops.shutdown()  # cancels the follower, keeps both stored
    assert ops.stopping and {op.kind for op in await ops.all()} == {"mine", "nobody"}


# ── the OS packages: a lost answer of `pkg-upgrade` (docs/packages.md) ─────────


async def test_a_dropped_pkg_upgrade_answer_is_detached_not_a_refusal(tmp_path: Path) -> None:
    """The ssh session of ``pkg-upgrade`` died after the agent may have started the
    engine's unit: the caller follows ``pkg-status`` (RelayDeployDetached), as for an
    update — never «the relay refused». A connection that never opened stays an error."""
    from test_relay_jump import NOW, World

    world = await World().start(tmp_path)
    try:
        await world.repo.record_agent_status(world.ru1.id, {"agent": "14"}, now=NOW, agent_version="14")
        world.client.errors = [DROPPED]
        before = int(time.time())
        with pytest.raises(RelayDeployDetached) as exc:
            await world.service.packages_upgrade(ADMIN, world.ru1.id, "security")
        assert exc.value.cause is DROPPED and exc.value.command == "pkg-upgrade scope=security"
        assert before <= exc.value.started_at <= int(time.time())
        row = _deploy_audits(world, "relay_packages_upgrade")
        assert row and row[-1]["detached"] is True and row[-1]["result"] == "relay_ssh_dropped"

        world.client.errors = [REFUSED]
        with pytest.raises(RelaySshError) as refused:
            await world.service.packages_upgrade(ADMIN, world.ru1.id, "security")
        assert not isinstance(refused.value, RelayDeployDetached)
    finally:
        await world.db.close()


# ── who installs the security updates (agent 20, docs/packages.md) ─────────────
def _summary(owner: str, *, at: int = 100, choice: int = 90, checked: int = 50) -> dict[str, Any]:
    return {"checked_at": checked, "security": {"owner": owner, "choice": choice, "enabled": owner == "ubuntu", "at": at},
            "unattended": owner == "ubuntu"}


async def _security_world(tmp_path: Path, agent: str = "20", packages: dict[str, Any] | None = None) -> Any:
    from test_relay_jump import NOW, World

    world = await World().start(tmp_path)
    status: dict[str, Any] = {"agent": agent, **({"packages": packages} if packages else {})}
    await world.repo.record_agent_status(world.ru1.id, status, now=NOW, agent_version=agent)
    world.client.calls.clear()
    return world


async def test_who_installs_goes_to_the_relay_and_comes_back(tmp_path: Path) -> None:
    from test_relay_jump import RU_IP

    world = await _security_world(tmp_path)
    try:
        world.client.answer("pkg-security", AgentReply(0, {"ok": True, "packages": _summary("bot")}))
        assert await world.service.packages_security(ADMIN, world.ru1.id, "bot", 90) == _summary("bot")
        assert [call[:2] for call in world.client.requests()] == [(RU_IP, "pkg-security owner=bot choice=90")]
        assert _deploy_audits(world, "relay_packages_security")[-1] == {"name": "ru1", "owner": "bot", "ok": True}

        world.client.answer("pkg-security", AgentReply(4, {"ok": False, "error": "no effect"}))
        with pytest.raises(ServiceError):
            await world.service.packages_security(None, world.ru1.id, "ubuntu", 91)  # the bot itself, later
        assert _deploy_audits(world, "relay_packages_security")[-1]["ok"] is False
        for owner, choice in (("root", 1), ("bot", 0), ("bot", -5)):
            with pytest.raises(ServiceError) as bad:
                await world.service.packages_security(ADMIN, world.ru1.id, owner, choice)
            assert bad.value.key == "packages_security_bad"
    finally:
        await world.close()


async def test_an_older_agent_is_not_asked_who_installs(tmp_path: Path) -> None:
    world = await _security_world(tmp_path, "19")
    try:
        for ask in (world.service.packages_security(ADMIN, world.ru1.id, "bot", 90),
                    world.service.packages_upgrade(ADMIN, world.ru1.id, "security-nored")):
            with pytest.raises(ServiceError) as old:
                await ask
            assert old.value.key == "relay_agent_outdated"
        assert world.client.calls == []
    finally:
        await world.close()


async def test_the_automatic_scopes_reach_a_new_agent(tmp_path: Path) -> None:
    world = await _security_world(tmp_path)
    try:
        world.client.answer("pkg-upgrade", AgentReply(0, {"ok": True, "started": {"run": {"started_at": 5}}}))
        await world.service.packages_upgrade(None, world.ru1.id, "security-green")
        assert world.client.requests()[-1][1].startswith("pkg-upgrade scope=security-green")
    finally:
        await world.close()


@pytest.mark.parametrize(("owner", "asked"), [("bot", True), ("ubuntu", False), ("", False)])
async def test_a_relay_the_bot_forgets_gets_ubuntu_back(tmp_path: Path, owner: str, asked: bool) -> None:
    ahead = 4_000_000_000  # chosen by a clock ahead of this one: the way back is never older
    world = await _security_world(tmp_path, packages=_summary(owner, choice=ahead) if owner else None)
    try:
        world.client.answer("pkg-security", AgentReply(0, {"ok": True, "packages": _summary("ubuntu")}))
        await world.service.detach_agent(ADMIN, world.ru1.id, uninstall=False)
        said = [request for _, request, *_ in world.client.requests() if request.startswith("pkg-security")]
        assert said == ([f"pkg-security owner=ubuntu choice={ahead}"] if asked else [])
        assert (await world.repo.get_by_id(world.ru1.id)).agent is None
    finally:
        await world.close()


async def test_a_relay_that_does_not_answer_is_forgotten_all_the_same(tmp_path: Path) -> None:
    world = await _security_world(tmp_path, packages=_summary("bot"))
    try:
        world.client.errors = [REFUSED, REFUSED, REFUSED]
        await world.service.detach_agent(ADMIN, world.ru1.id, uninstall=False)
        assert (await world.repo.get_by_id(world.ru1.id)).agent is None, "its own guard gives them back within a week"
    finally:
        await world.close()


async def test_a_check_older_than_the_change_does_not_undo_what_it_says(tmp_path: Path) -> None:
    world = await _security_world(tmp_path, packages=_summary("bot", at=100, checked=50))
    try:
        await world.service.record_packages(world.ru1.id, {"checked_at": 80, "unattended": True, "total": 3})
        kept = (await world.repo.get_by_id(world.ru1.id)).agent.last_status["packages"]
        assert kept["security"]["owner"] == "bot" and kept["total"] == 3
        await world.service.record_packages(world.ru1.id, {"checked_at": 200, "unattended": True, "total": 4})
        kept = (await world.repo.get_by_id(world.ru1.id)).agent.last_status["packages"]
        assert kept["unattended"] is True and kept["security"]["owner"] == "bot", "a later check knows better"
    finally:
        await world.close()
