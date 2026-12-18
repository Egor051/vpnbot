"""A relay's deploy outlives the ssh session that started it — the failing tests first.

The bot restarted under redeploy.sh while a relay updated: ssh exited 255 with nothing on
stderr, the screen said «❌ SSH: —», though the relay finished its deploy fine (it runs in
the agent's transient unit, not in the ssh session).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from typing import Any

import pytest

from test_relay_unified import (  # noqa: F401 — prod / _patch: the production world, the UI patches
    PROGRESS,
    Callback,
    Env,
    _agent_v,
    _patch,
    _services,
    fsm,
    prod,
)

from bot.handlers import admin_relays as ui
from bot.handlers.common import service_error_text
from i18n import t, use_locale
from services.errors import ServiceError
from services.relay_ssh import AgentReply, RelaySshError, _ssh_failure

pytestmark = pytest.mark.timeout(60)

POLL = ui.UPDATE_POLL_SECONDS
DROPPED = RelaySshError("ssh-соединение оборвалось", key="relay_ssh_dropped", params={"error": ""})
Answer = Callable[[], AgentReply]


# ── the relay: a deploy that goes on after its session died ──────────────────


def status(state: str, *, age: int = 0, kind: str = "update", unit: str | None = "active", **extra: Any) -> Answer:
    """An ``update-status`` answer, built when it is asked: update.json of a deploy that
    started *age* seconds ago (the relay's clock), the unit's state (None: an agent
    before 12, which does not say)."""

    def make() -> AgentReply:
        update = {"state": state, "kind": kind, "started_at": int(time.time()) - age, **extra}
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
    nothing runs. *running*: the deploy already runs (started before the bot restarted)."""

    def __init__(self, world: Env, statuses: list[Answer | ServiceError], *,
                 ends_with: ServiceError | AgentReply = DROPPED, running: bool = False) -> None:
        self.world = world
        self.statuses = list(statuses)
        self.ends_with = ends_with
        self.started = asyncio.Event()
        self._cut = asyncio.Event()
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
                return _idle()
            answer = self.statuses[0] if len(self.statuses) == 1 else self.statuses.pop(0)
            if isinstance(answer, ServiceError):
                raise answer
            return answer()
        return await self.original(*args, **kwargs)


def _deploy_audits(world: Env, action: str = "relay_agent_update") -> list[dict[str, Any]]:
    return [row["details"] for row in world.audit.rows if row["action"] == action]


async def _start(world: Env, services: Any, relay: Relay, fake_timer: Any) -> tuple[Callback, asyncio.Task[Any]]:
    run = Callback("admin:relay:1:ag:up:ok")
    task = asyncio.create_task(ui.relay_agent_update_run(run, fsm(), services))
    await relay.started.wait()
    await fake_timer.parked(2)
    return run, task


async def test_a_drop_mid_tests_follows_the_deploy_to_its_success(prod: Env, fake_timer: Any) -> None:
    await _agent_v(prod, "12")
    services = _services(prod)
    relay = Relay(prod, [status("running", progress=PROGRESS), status("running", progress=PROGRESS),
                         status("succeeded", message="updated to v9.1.0")])
    run, task = await _start(prod, services, relay, fake_timer)
    await fake_timer.advance(POLL)  # the poller reads THIS run's update.json: it runs
    relay.cut()  # the bot's restart / the network cut the ssh session; the deploy goes on
    await fake_timer.drive(task, POLL)
    final = run.message.edits[-1]
    assert "❌" not in final, final
    assert "updated to v9.1.0" in final
    assert [a["ok"] for a in _deploy_audits(prod)] == [True]


@pytest.mark.parametrize("lang", ["ru", "en"])
def test_a_session_cut_with_nothing_on_stderr_says_so(lang: str) -> None:
    error = _ssh_failure("", via=None, target="198.51.100.7")
    with use_locale(lang):
        text = t("relay_ssh_dropped")
        assert service_error_text(error) == text and "—" not in text and "{" not in text
