"""«🧪 Учебная проверка» (services/relay_drill.py, bot/handlers/admin_resilience.py): two minutes
through a spare on purpose. The relay's own side: tests/test_relay_failover.py.

Driven against the simulated relays of tests/relay_world.py with a clock that costs nothing: a
drill that passes, every way it can go wrong — the relay is brought back in each of them — and
the bot's restart in the middle.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from relay_world import AT, HE2, HE3, RU1, DrillTimer, Roles, drills, roles_world
from test_admin_fallback_ui import FakeCallback, _callbacks, _fsm
from test_fallback_mode import MAIN, ORIGIN, ZONE
from test_relay import ADMIN
from test_relay_admin import MODERATOR

from bot.handlers import admin_resilience as ui
from bot.resilience import drill_report_text
from i18n import t
from models.dto import Relay
from services import relay_drill
from services.errors import AccessDenied, InvalidOperation
from services.relay_drill import DrillReport, DrillRun
from services.relays import RelayFailoverRefused
from services.tracked_ops import TrackedOp, TrackedOps

pytestmark = pytest.mark.timeout(60)


class World:
    """ru1 in Russia, he2 abroad, the failover on; *timer* moves the time."""

    def __init__(self, world: Roles, ru1: Relay, he2: Relay) -> None:
        self.world, self.ru1, self.he2 = world, ru1, he2
        self.sim = world.sim.hosts[RU1]
        self.timer = DrillTimer(world)
        self.service = drills(world, self.timer)

    def cut_seen_from_abroad(self) -> None:
        """he2, asked to look at ru1 from its side, finds the same: no traffic."""
        self.world.sim.hosts[HE2].bad[f"{RU1}:443/{ZONE}"] = "cut"

    async def begin(self) -> DrillRun:
        return await self.service.begin(ADMIN, self.ru1.id, self.he2.id)

    async def drill(self, **more: Any) -> DrillReport:
        return await self.service.run(ADMIN, await self.begin(), timer=self.timer, **more)

    @property
    def current(self) -> str:
        return str(self.sim.failover["state"]["current"])

    def asked(self, word: str) -> list[str]:
        return self.world.sim.requests(RU1, word)


@pytest.fixture
async def drill(tmp_path: Path) -> Any:
    world = await roles_world(tmp_path)
    he2 = await world.add("he2", HE2, "external", agent="18")
    ru1 = await world.add("ru1", RU1, "internal", agent="18")
    await world.failover.enable(ADMIN)
    yield World(world, await world.get(ru1.id), he2)
    await world.close()


async def test_there_and_back(drill: World) -> None:
    seen: list[tuple[str, str]] = []

    async def on_progress(step: str, state: str, percent: int | None) -> None:
        seen.append((step, state))

    report = await drill.drill(on_progress=on_progress)
    assert report.ok and (report.relay, report.spare, report.ms, report.udp, report.seconds) == ("ru1", "he2", 90, True, 120)
    assert drill.current == "main" and drill.asked("failover-drill") == ["failover-drill to=he2 seconds=120"]
    assert drill.asked("failover-return") == [], "the relay came back by itself"
    assert [step for step, state in seen if state == "ok"] == ["switch", "traffic", "wait", "back"]
    assert await drill.service.last() == report
    text = drill_report_text(report)
    assert t("drill_ok", name="ru1", spare="he2") in text and "❌" not in text


async def test_a_spare_that_dies_brings_the_relay_back_at_once(drill: World) -> None:
    drill.sim.spare_dies = AT + 40
    report = await drill.drill()
    assert (report.trouble, report.stage, report.returned) == ("backup", "cut", True) and not report.ok
    assert drill.current == "main" and drill.timer.t < relay_drill.DRILL_SECONDS
    text = drill_report_text(report)
    assert t("rf_stage_cut") in text and t("drill_means_bad", name="ru1", spare="he2") in text


async def test_traffic_that_does_not_pass_brings_it_back_early(drill: World) -> None:
    drill.sim.cut_through = {"he2"}
    drill.cut_seen_from_abroad()
    report = await drill.drill()
    assert (report.switched, report.traffic, report.trouble, report.returned) == (True, False, "traffic", True)
    assert drill.asked("failover-return") and drill.timer.t < relay_drill.DRILL_SECONDS and drill.current == "main"
    assert t("drill_no_traffic", name="ru1", spare="he2") in drill_report_text(report)


async def test_a_relay_that_does_not_come_back_is_returned_by_the_bot(drill: World) -> None:
    drill.sim.stuck = True
    report = await drill.drill()
    assert report.ok and drill.asked("failover-return") and drill.current == "main"


async def test_main_dies_meanwhile(drill: World) -> None:
    drill.timer.at = {60: lambda: setattr(drill.sim, "main_dead", "cut")}
    report = await drill.drill()
    assert (report.trouble, report.returned) == ("main_dead", False) and drill.current == "he2", "the spare is the real way now"
    text = drill_report_text(report)
    assert t("drill_trouble_main_dead", name="ru1", spare="he2") in text and t("drill_means_away", name="ru1", spare="he2") in text


async def test_the_answer_to_the_command_is_lost(drill: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The ssh session died after the relay had begun: its status says so."""
    call = drill.world.sim.call

    async def lossy(host: str, port: int, request: str, **more: Any) -> Any:
        reply = await call(host, port, request, **more)
        if request.startswith("failover-drill"):
            from services.relay_ssh import RelaySshError

            raise RelaySshError("connection reset", key="relay_ssh_failed")
        return reply

    monkeypatch.setattr(drill.world.sim, "call", lossy)
    assert (await drill.drill()).ok


async def test_a_command_that_never_arrived(drill: World, monkeypatch: pytest.MonkeyPatch) -> None:
    run = await drill.begin()
    drill.sim.down = True
    drill.timer.at = {20: lambda: setattr(drill.sim, "down", False)}
    report = await drill.service.run(ADMIN, run, timer=drill.timer)
    assert report.trouble == "not_started" and not report.switched and drill.current == "main"
    assert t("drill_not_started", name="ru1") in drill_report_text(report)


async def test_a_relay_that_falls_silent_is_not_followed_for_ever(drill: World) -> None:
    run = await drill.begin()
    drill.timer.at = {20: lambda: setattr(drill.sim, "down", True)}
    report = await drill.service.run(ADMIN, run, timer=drill.timer)
    assert report.trouble == "lost" and drill.timer.t < relay_drill.FOLLOW_SECONDS + 60
    assert t("drill_means_away", name="ru1", spare="he2") in drill_report_text(report)


async def test_the_relays_refusal_is_shown_and_nothing_moved(drill: World) -> None:
    drill.sim.bad["he2"] = "cut"
    with pytest.raises(RelayFailoverRefused) as caught:
        await drill.drill()
    assert caught.value.key == "relay_failover_backup_dead" and caught.value.params["upstream"] == "he2"
    assert drill.current == "main" and not drill.service.running


async def test_what_refuses_a_drill_before_the_relay_is_asked(drill: World) -> None:
    world = drill.world

    async def refused() -> str:
        with pytest.raises(InvalidOperation) as caught:
            await drill.begin()
        assert drill.asked("failover-drill") == []
        return str(caught.value.key)

    with pytest.raises(AccessDenied):
        await drill.service.begin(MODERATOR, drill.ru1.id, drill.he2.id)
    drill.sim.main_dead = "cut"
    drill.cut_seen_from_abroad()
    assert await refused() == "drill_err_no_traffic", "a cut that is there already is no drill's fault"
    drill.sim.main_dead = ""
    await world.service.prepare_origin(ADMIN, ORIGIN)
    world.cf.add(ZONE, MAIN)
    await world.service.add_name(ADMIN, ZONE)
    await world.failover.refresh()
    assert (await world.service.enable(ADMIN)).complete
    assert await refused() == "drill_err_names_away"
    await world.service.disable(ADMIN)
    drill.sim.switch("he2")
    await world.status(drill.ru1.id)
    assert await refused() == "drill_block_away"
    await world.failover.disable(ADMIN)
    assert await refused() == "drill_block_not_ready"


async def test_the_options_name_every_pair_and_every_obstacle(drill: World) -> None:
    world = drill.world
    await world.add("he3", HE3, "external", agent="18")
    await world.failover.enable(ADMIN)
    old = await world.add("ru2", "203.0.113.12", "internal", agent="17")
    options = await drill.service.options(ADMIN)
    assert [(o.relay.name, o.spare.name) for o in options if o.spare is not None] == [("ru1", "he2"), ("ru1", "he3")]
    [blocked] = [o for o in options if o.block is not None]
    assert blocked.relay.id == old.id and blocked.block is not None and blocked.block.key == "rf_block_old_agent"


async def test_a_relay_main_itself_cannot_reach_is_checked_from_abroad(drill: World) -> None:
    """Main's own way to the relay in Russia may be the one that is blocked."""
    async def blocked(*_: Any) -> bool:
        return False

    drill.service._probe = blocked
    assert (await drill.drill()).ok
    assert drill.world.sim.requests(HE2, "probe")


async def test_one_drill_at_a_time(drill: World) -> None:
    run = await drill.begin()
    first = asyncio.create_task(drill.service.run(ADMIN, run, timer=drill.timer))
    await asyncio.sleep(0)
    with pytest.raises(InvalidOperation) as caught:
        await drill.service.run(ADMIN, run, timer=drill.timer)
    assert caught.value.key == "drill_err_running"
    assert (await first).ok and not drill.service.running


async def test_a_new_drill_is_not_taken_for_the_last_one(drill: World) -> None:
    assert (await drill.drill()).ok
    drill.sim.now = int(drill.timer.clock())
    drill.sim.spare_dies = drill.sim.now + 20
    assert (await drill.drill()).trouble == "backup"


# ── the message, the restart ──────────────────────────────────────────────────


class _Ops:
    """services/tracked_ops.py as far as the handler sees it."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], TrackedOp] = {}
        self.stop_event = asyncio.Event()
        self.puts: list[dict[str, Any]] = []

    async def put(self, op: TrackedOp) -> None:
        self.rows[op.kind, op.target] = op
        self.puts.append(dict(op.data))

    async def drop(self, kind: str, target: str) -> None:
        self.rows.pop((kind, target), None)


def _services(drill: World, ops: Any) -> Any:
    return SimpleNamespace(relay_failover=drill.world.failover, fallback=drill.world.service, users=drill.world.failover.users, totp=None,
                           settings=drill.world.settings, relay_drill=drill.service, tracked_ops=ops)


@pytest.fixture(autouse=True)
def _ui(monkeypatch: pytest.MonkeyPatch) -> None:
    async def yes(*_: Any) -> bool:
        return True

    monkeypatch.setattr(ui, "ensure_private_callback", yes)


async def test_through_the_buttons(drill: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ui, "current_timer", lambda: drill.timer)
    ops = _Ops()
    services = _services(drill, ops)
    data = f"admin:ft:drill:{drill.ru1.id}:{drill.he2.id}"
    panel = FakeCallback("admin:ft:drill")
    await ui.drill_panel(panel, services)  # type: ignore[arg-type]
    assert _callbacks(panel.message.edits[-1][1]) == [data, "admin:ft"]
    plan = FakeCallback(data)
    await ui.drill_plan(plan, services)  # type: ignore[arg-type]
    assert _callbacks(plan.message.edits[-1][1]) == [f"{data}:ok", "admin:ft"] and drill.asked("failover-drill") == []
    go = FakeCallback(f"{data}:ok")
    await ui.drill_start(go, _fsm(), services)  # type: ignore[arg-type]
    text, markup = go.message.edits[-1]
    assert t("drill_ok", name="ru1", spare="he2") in text and _callbacks(markup) == ["admin:ft"]
    assert ops.rows == {} and ops.puts[0]["spare"] == drill.he2.id, "stored before the relay is told, dropped at the end"
    assert {"switched": True, "traffic": True}.items() <= ops.puts[-1].items()
    panel = FakeCallback("admin:ft")
    await ui.resilience_panel(panel, _fsm(), services)  # type: ignore[arg-type]
    assert "🧪" in panel.message.edits[-1][0], "the last drill is on the main screen"


async def test_a_refusal_takes_the_place_of_the_message(drill: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ui, "current_timer", lambda: drill.timer)
    ops = _Ops()
    drill.sim.bad["he2"] = "tcp"
    go = FakeCallback(f"admin:ft:drill:{drill.ru1.id}:{drill.he2.id}:ok")
    await ui.drill_start(go, _fsm(), _services(drill, ops))  # type: ignore[arg-type]
    text, markup = go.message.edits[-1]
    assert text.startswith("❌") and t("rf_stage_tcp") in text and _callbacks(markup) == ["admin:ft"] and ops.rows == {}


async def test_the_bot_restarts_in_the_middle(drill: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The first bot is stopped at the 45th second; the second follows the drill in the same message."""
    monkeypatch.setattr(ui, "current_timer", lambda: drill.timer)
    ops = _Ops()
    drill.timer.at = {45: ops.stop_event.set}
    go = FakeCallback(f"admin:ft:drill:{drill.ru1.id}:{drill.he2.id}:ok")
    with pytest.raises(asyncio.CancelledError):
        await ui.drill_start(go, _fsm(), _services(drill, ops))  # type: ignore[arg-type]
    [op] = ops.rows.values()
    assert op.message_id == go.message.message_id and op.data["traffic"] is True and drill.current == "he2"

    ops.stop_event = asyncio.Event()
    drill.service = drills(drill.world, drill.timer)
    edits: list[str] = []

    class Bot:
        async def edit_message_text(self, text: str, **_: Any) -> Any:
            edits.append(text)
            return SimpleNamespace(message_id=op.message_id)

    await ui.resume_drill(Bot(), _services(drill, ops), op)  # type: ignore[arg-type]
    assert t("drill_ok", name="ru1", spare="he2") in edits[-1] and ops.rows == {} and drill.current == "main"
    assert len(drill.asked("failover-drill")) == 1, "it is followed, not begun again"


async def test_a_drill_that_ended_without_the_bot_is_told_at_once(drill: World) -> None:
    run = await drill.begin()
    await drill.world.relay_service.failover_drill(ADMIN, drill.ru1.id, "he2", 120)
    drill.sim.tick(AT + 130)
    before = drill.timer.t
    report = await drill.service.run(ADMIN, run, timer=drill.timer, resumed=True)
    assert (report.trouble, report.switched, report.returned) == ("unseen", True, True) and drill.timer.t == before
    text = drill_report_text(report)
    assert t("drill_half", name="ru1", spare="he2") in text and t("drill_means_half", name="ru1", spare="he2") in text


async def test_the_resumer_drops_what_it_cannot_read(drill: World) -> None:
    ops = TrackedOps(drill.world.db)
    services = _services(drill, ops)
    ui.install_drill_resumer(None, services)
    op = TrackedOp(kind=relay_drill.OP_KIND, target="x", started_at=AT, initiator=ADMIN, chat_id=1, message_id=2, data={})
    await ops.put(op)
    await ui.resume_drill(None, services, op)
    assert await ops.all() == []
