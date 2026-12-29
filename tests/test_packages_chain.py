"""The relays' packages: the queue, a systemd that does not answer, a verdict that comes late,
the summary in the database (services/packages.py, services/tracked_ops.py, bot/packages_report.py).

* `steady`: a run whose unit is gone is over only after GONE_POLLS answers in a row over
  GONE_SECONDS; `swap`: one operation gives its place to the next in one write.
* The queue lives in the watched operation: no relay twice, the one that carries the others last, taken up by a
  restarted bot wherever it stopped (between two relays included).
* «failed: its unit is gone» is asked about a while longer: the verdict that comes corrects the
  same message and is audited.
* After a run, and after «🔄 Проверить сейчас», the summary goes to the database at once.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from test_packages_service import ADMIN, CHECK, IN_WINDOW, STARTED, Meta, World, managed, run_status, summary

from aiogram.exceptions import TelegramNetworkError, TelegramRetryAfter
from aiogram.methods import GetMe
from bot.packages_report import PackagesReporter
from bot.packages_views import progress_parts
from bot.progress import render_steps
from fake_timer import FakeTimer
from i18n import t
from services.errors import InvalidOperation, ServiceError
from services.packages import (
    LATE_LIMIT,
    QUEUE_MAX,
    TRACK_KIND,
    TRACK_LATE,
    Queued,
    RelayRunReport,
    relay_packages,
    relay_summary,
    stopped_lines,
    unit_gone_run,
)
from services.relay_ssh import RelaySshError
from services.tracked_ops import FINISHED, GONE_POLLS, GONE_SECONDS, RUNNING, TrackedOp, TrackedOps, steady

pytestmark = pytest.mark.timeout(60)


def three(tmp_path: Path, *, carrying: int | None = None) -> World:
    relays = [managed(i, f"ru{i}", summary()) for i in (3, 5, 6)]
    world = World(tmp_path, relays)
    world.relays.carrying = {carrying} if carrying is not None else set()
    world.relays.statuses = {i: [run_status("ok", installed=["openssl"])] for i in (3, 5, 6)}
    return world


def upgraded(world: World) -> list[str]:
    return [c.split()[1] for c in world.relays.calls if c.startswith("upgrade")]


def ends(world: World) -> list[tuple[str, int]]:
    return [(r.kind, r.relay_id) for r in world.reports if r.kind != "progress"]


def held(world: World) -> asyncio.Event:
    """The first relay's upgrade goes on until the returned event is set."""
    gate = asyncio.Event()
    plain = world.relays.packages_status

    async def status(relay_id: int) -> dict[str, Any] | None:
        answer = await plain(relay_id)
        watched = {op.target for op in await world.tracked.all() if op.kind == TRACK_KIND and not op.data.get("pending")}
        return run_status("running", step="upgrade") if str(relay_id) in watched and not gate.is_set() else answer

    world.relays.packages_status = status  # type: ignore[method-assign]
    return gate


# ── steady / swap ────────────────────────────────────────────────────────────
def test_a_unit_gone_is_believed_after_a_few_answers_over_a_minute() -> None:
    now = [0.0]
    judged = steady(lambda s: str(s["v"]), lambda s: bool(s["gone"]), now=lambda: now[0])
    gone = {"v": FINISHED, "gone": True}
    seen = []
    for _ in range(GONE_POLLS + 2):
        seen.append(judged(gone))
        now[0] += 15
    assert seen == [RUNNING] * 4 + [FINISHED], f"{GONE_POLLS} answers were there after 30 s, {GONE_SECONDS:.0f} s were not"


def test_an_answer_that_is_not_gone_starts_the_count_again() -> None:
    now = [0.0]
    judged = steady(lambda s: str(s["v"]), lambda s: bool(s["gone"]), now=lambda: now[0])
    gone = {"v": FINISHED, "gone": True}
    for _ in range(2):
        assert judged(gone) == RUNNING
        now[0] += 40
    assert judged({"v": RUNNING, "gone": False}) == RUNNING
    now[0] += 40
    assert judged(gone) == RUNNING, "the two answers before do not count any more"
    assert judged({"v": FINISHED, "gone": False}) == FINISHED, "a verdict needs no confirmation"


async def test_swap_is_one_write() -> None:
    meta = Meta()
    writes: list[str] = []
    plain = meta.set_meta

    async def set_meta(key: str, value: str) -> None:
        writes.append(value)
        await plain(key, value)

    meta.set_meta = set_meta  # type: ignore[method-assign]
    ops = TrackedOps(meta, clock=lambda: 1000.0)
    old, new, other = (TrackedOp(kind="k", target=x, started_at=1000, initiator=1) for x in ("3", "5", "9"))
    await ops.put(old)
    await ops.put(other)
    writes.clear()
    await ops.swap(old, new)
    assert len(writes) == 1 and {op.target for op in await ops.all()} == {"5", "9"}
    await ops.swap(new, None)
    assert {op.target for op in await ops.all()} == {"9"}


# ── a systemd that does not answer ───────────────────────────────────────────
async def test_a_systemd_silent_for_a_while_is_not_a_failure(tmp_path: Path) -> None:
    """2026-12-23, ru1: systemd was in the set; for half a minute `is-active` had nothing to
    say, the bot said «failed», and 33 seconds later the run ended well."""
    world = World(tmp_path, [managed(3, "ru3", summary())])
    dead = {**run_status("running", step="upgrade", unit="inactive"), "alive": False}
    world.relays.statuses[3] = [
        run_status("running", step="upgrade"), run_status("running", unit="unknown"), run_status("running", unit=""),
        dead, dead, dead, run_status("running", unit="active"), dead, dead, run_status("ok", installed=["systemd"] * 42)]
    await world.svc.start_relays(ADMIN, [3], "all")
    await world.settle()
    assert ends(world) == [("done", 3)] and world.reports[-1].run["state"] == "ok"
    assert await world.tracked.all() == []


async def test_a_living_process_is_followed_whatever_systemd_says(tmp_path: Path) -> None:
    world = World(tmp_path, [managed(3, "ru3", summary())])
    alive = {**run_status("running", unit="inactive"), "alive": True}
    world.relays.statuses[3] = [alive] * 12 + [run_status("ok")]
    await world.svc.start_relays(ADMIN, [3], "all")
    await world.settle()
    assert world.reports[-1].run["state"] == "ok"


async def test_a_broken_run_says_where_and_why(tmp_path: Path) -> None:
    world = World(tmp_path, [managed(3, "ru3", summary())])
    world.relays.statuses[3] = [{**run_status("running", step="upgrade", done=7, planned=42, unit="failed", tail=["Unpacking libc6"]),
                                 "alive": False, "end": {"result": "oom-kill", "line": "killed by the OOM killer"}}]
    await world.svc.start_relays(ADMIN, [3], "all")
    await world.settle()
    run = next(r for r in world.reports if r.kind == "done").run
    assert (run["state"], run["reason"], run["failed_step"]) == ("failed", "unit", "upgrade")
    text = "\n".join(stopped_lines(run))
    assert "7" in text and "42" in text and "Unpacking libc6" in text and "killed by the OOM killer" in text
    assert t("say_packages_end_oom_kill") in text and "journalctl" not in text


async def test_a_verdict_after_failed_corrects_the_same_message(tmp_path: Path) -> None:
    world = World(tmp_path, [managed(3, "ru3", summary())])
    gone = run_status("running", step="upgrade", unit="inactive")
    world.relays.statuses[3] = [gone] * 5
    late = [run_status("running", unit="unknown"), run_status("ok", installed=["a"] * 42)]
    plain = world.relays.packages_status

    async def status(relay_id: int) -> dict[str, Any] | None:
        if any(op.kind == TRACK_LATE for op in await world.tracked.all()):
            return late.pop(0) if len(late) > 1 else late[0]
        return await plain(relay_id)

    world.relays.packages_status = status  # type: ignore[method-assign]
    reports: list[RelayRunReport] = []

    async def report(rep: RelayRunReport) -> tuple[int, int] | None:
        if rep.kind != "progress":
            reports.append(rep)
        return 10, 555

    world.svc.report = report
    await world.svc.start_relays(ADMIN, [3], "all", chat_id=10, message_id=20)
    await world.settle()
    assert [(r.kind, r.run["state"], r.message_id) for r in reports] == [("done", "failed", 20), ("corrected", "ok", 555)]
    done = [r["details"] for r in world.audit.rows if r["action"] == "relay_packages_done"]
    assert [(d["state"], d.get("corrected"), d["installed"]) for d in done] == [("failed", None, 0), ("ok", True, 42)]
    assert await world.tracked.all() == []


@pytest.mark.parametrize("how", ["another_run", "silence"])
async def test_a_late_verdict_is_not_waited_for_forever(tmp_path: Path, how: str) -> None:
    world = World(tmp_path, [managed(3, "ru3", summary())])
    since = int(IN_WINDOW)
    await world.tracked.put(TrackedOp(kind=TRACK_LATE, target="3", started_at=STARTED, initiator=ADMIN, chat_id=1, message_id=2,
                                      data={"scope": "all", "name": "ru3", "actor": ADMIN, "since": since}))
    world.relays.statuses[3] = [run_status("ok", started_at=STARTED + 900) if how == "another_run"
                                else RelaySshError("нет связи", key="relay_ssh_timeout")]
    assert await world.tracked.resume_on_startup() == 1
    await world.settle()
    assert world.reports == [] and await world.tracked.all() == []
    if how == "silence":
        assert len([c for c in world.relays.calls if c == "status 3"]) == int(LATE_LIMIT) // 60


# ── the queue ────────────────────────────────────────────────────────────────
async def test_enqueue_waits_its_turn_without_duplicates_and_the_carrying_one_is_last(tmp_path: Path) -> None:
    world = three(tmp_path, carrying=5)
    gate = held(world)
    await world.svc.start_relays(ADMIN, [3], "security", chat_id=10, message_id=20)
    with pytest.raises(InvalidOperation) as caught:
        await world.svc.start_relays(ADMIN, [5], "security")
    assert caught.value.key == "packages_relay_busy" and caught.value.params == {"name": "ru3"}
    assert await world.svc.enqueue(ADMIN, [5], "security", chat_id=10, message_id=21) == Queued("ru3", ("ru5",), 0)
    again = await world.svc.enqueue(ADMIN, [5, 5, 3], "all", chat_id=10, message_id=22)
    assert again.added == () and again.changed == ("ru5",), "one place each, the wider set"
    assert await world.svc.enqueue(ADMIN, [6], "security", chat_id=10, message_id=23) == Queued("ru3", ("ru6",), 0)
    chain = await world.svc.running_chain()
    assert chain is not None and [(e.relay_id, e.scope) for e in chain.queue] == [(6, "security"), (5, "all")]
    assert chain.covers(5, "security") and chain.covers(6, "security") and not chain.covers(6, "all")
    gate.set()
    await world.settle()
    assert upgraded(world) == ["3", "6", "5"], "it carries the others' traffic: last"
    assert [(r.relay_id, r.message_id) for r in world.reports if r.kind == "done"] == [(3, 20), (6, 23), (5, 21)]
    assert [r["details"]["names"] for r in world.audit.rows if r["action"] == "relay_packages_queued"] == [["ru5"], ["ru5"], ["ru6"]]


async def test_a_queue_is_for_a_superadmin_and_known_relays(tmp_path: Path) -> None:
    world = three(tmp_path)
    for actor, ids, scope in ((2, [3], "all"), (ADMIN, [99], "all"), (ADMIN, [3], "dist-upgrade")):
        with pytest.raises(ServiceError):
            await world.svc.enqueue(actor, ids, scope)
    assert upgraded(world) == [] and await world.tracked.all() == []


async def test_enqueue_after_the_chain_ended_starts_at_once(tmp_path: Path) -> None:
    world = three(tmp_path)
    assert await world.svc.enqueue(ADMIN, [5], "all") == Queued("", ("ru5",))
    await world.settle()
    assert ends(world) == [("done", 5)]


@pytest.mark.parametrize("flag", ["pending", "reported"])
async def test_a_restart_between_two_relays_goes_on(tmp_path: Path, flag: str) -> None:
    """``pending``: the bot stopped before it asked this relay to start — it is started (once);
    ``reported``: after this one's report — the next one is."""
    world = three(tmp_path)
    queue = [{"id": 5, "scope": "all", "actor": ADMIN, "chat_id": 10, "message_id": 21, "repair": True}, 6]
    await world.tracked.put(TrackedOp(
        kind=TRACK_KIND, target="3", started_at=STARTED, initiator=ADMIN, chat_id=10, message_id=20,
        data={"scope": "security", "name": "ru3", "actor": ADMIN, "queue": queue, flag: True}))
    assert await world.tracked.resume_on_startup() == 1
    await world.settle()
    starts = [c for c in world.relays.calls if c.startswith("upgrade")]
    first = [f"upgrade 3 security {ADMIN}"] if flag == "pending" else []
    assert starts == [*first, f"upgrade 5 all {ADMIN} repair", f"upgrade 6 security {ADMIN}"]
    assert ends(world) == ([("done", 3)] if first else []) + [("done", 5), ("done", 6)]
    assert await world.tracked.all() == []


async def test_a_stopped_bot_never_loses_the_queue(tmp_path: Path) -> None:
    """At every write of a chain of three the stored operation holds whatever is still to do."""
    world = three(tmp_path)
    plain = world.meta.set_meta
    kept: list[set[str]] = []

    async def set_meta(key: str, value: str) -> None:
        await plain(key, value)
        ops = [op for op in stored_ops(value) if op["kind"] == TRACK_KIND]
        for op in ops:
            kept.append({op["target"], *(str(e["id"]) for e in op["data"].get("queue", []))})

    def stored_ops(value: str) -> list[dict[str, Any]]:
        data = json.loads(value)
        return data if isinstance(data, list) else data.get("ops", []) if isinstance(data, dict) else []

    world.meta.set_meta = set_meta  # type: ignore[method-assign]
    await world.svc.start_relays(ADMIN, [3, 5, 6], "security")
    await world.settle()
    assert kept[0] == {"3", "5", "6"}
    assert [k for i, k in enumerate(kept) if i == 0 or k != kept[i - 1]] == [{"3", "5", "6"}, {"5", "6"}, {"6"}]


async def test_a_refused_start_in_the_queue_lets_the_next_go(tmp_path: Path) -> None:
    world = three(tmp_path)
    world.relays.upgrade[5] = RelaySshError("нет связи", key="relay_ssh_timeout")
    await world.svc.start_relays(ADMIN, [3, 5, 6], "security", repair=True)
    await world.settle()
    assert ends(world) == [("done", 3), ("refused", 5), ("done", 6)]
    assert all(c.endswith("repair") for c in world.relays.calls if c.startswith("upgrade"))


async def test_the_queue_is_bounded(tmp_path: Path) -> None:
    world = three(tmp_path)
    world.relays.relays = [managed(i, f"r{i}", summary()) for i in range(1, QUEUE_MAX + 20)]
    gate = held(world)
    await world.svc.start_relays(ADMIN, [1], "all")
    await world.svc.enqueue(ADMIN, list(range(2, QUEUE_MAX + 20)), "all")
    chain = await world.svc.running_chain()
    assert chain is not None and len(chain.queue) == QUEUE_MAX
    await world.tracked.annotate(TRACK_KIND, "1", {"queue": []})
    gate.set()
    world.relays.statuses[1] = [run_status("ok")]
    await world.settle()


# ── the summary in the database ──────────────────────────────────────────────
async def test_the_summary_is_written_after_a_check_and_after_a_run(tmp_path: Path) -> None:
    world = three(tmp_path)
    world.relays.checks[3] = {**CHECK, "checked_at": STARTED + 500}
    shown = await world.svc.refresh_relay(ADMIN, 3, "ru3")
    assert shown is not None and [p.name for p in shown.packages if p.security and not p.kernel] == ["openssl"]
    kept = world.relays.recorded[3]
    assert kept["checked_at"] == STARTED + 500 and kept["counts"]["security"] == 1 and "names" not in kept
    menu = relay_packages(managed(3, "ru3", kept))
    assert menu is not None and (menu.security_total, menu.kernel, menu.broken_count) == (2, 1, 1)
    world.relays.recorded.clear()
    world.relays.calls.clear()
    await world.svc.start_relays(ADMIN, [3], "security")
    await world.settle()
    assert world.relays.recorded[3]["checked_at"] == STARTED + 500
    assert [c for c in world.relays.calls if c.startswith("check")] == ["check 3 False"], "the run's own check: no apt again"


async def test_a_run_without_its_own_check_is_checked_anew(tmp_path: Path) -> None:
    """An engine before this one, or a run that broke off: its check.json is older than it."""
    world = three(tmp_path)
    world.relays.checks[3] = {**CHECK, "checked_at": STARTED - 500}
    await world.svc.start_relays(ADMIN, [3], "security")
    await world.settle()
    assert [c for c in world.relays.calls if c.startswith("check")] == ["check 3 False", "check 3 True"]


def test_a_summary_reads_back_as_the_check_says() -> None:
    data = {**CHECK, "repair": {"audit": False, "interrupted": "upgrade", "scope": "all"},
            "reboot": {"required": True, "packages": ["libc6"], "reasons": ["glibc"]}}
    host = relay_packages(managed(3, "ru3", relay_summary(data)))
    assert host is not None and host.repair and host.repair_scope == "all" and host.reboot_reasons == ("glibc",)
    assert relay_summary({}) == {}


async def test_a_skipped_reboot_is_told_once_whatever_the_mode(tmp_path: Path) -> None:
    broken = {**summary(), "repair": True, "repair_scope": "all", "reboot_skip": {"at": STARTED, "keys": ["interrupted"]}}
    world = World(tmp_path, [managed(3, "ru3", broken)])
    await world.tick()
    await world.tick()
    assert [(n.kind, n.host.host, n.host.reboot_skip) for n in world.notices] == [("reboot_skipped", "ru3", ("interrupted",))]
    broken["reboot_skip"] = {"at": STARTED + 86400, "keys": ["interrupted"]}
    await world.tick()
    assert len(world.notices) == 2, "the next skipped reboot is a new one"


async def test_mains_broken_run_is_offered_to_finish(tmp_path: Path) -> None:
    world = World(tmp_path)
    world.write_check()
    run = tmp_path / "run.json"
    for state, repair in (({"state": "running", "pid": 1, "scope": "all"}, True),
                          ({"state": "failed", "reason": "crashed", "scope": "all"}, True),
                          ({"state": "failed", "reason": "apt_failed", "scope": "all"}, False),
                          ({"state": "ok", "scope": "all"}, False)):
        run.write_text(json.dumps(state), encoding="utf-8")
        host = await world.svc.main()
        assert host is not None and host.repair is repair and host.repair_scope == ("all" if repair else "security")


# ── where a report goes ──────────────────────────────────────────────────────
class Bot:
    def __init__(self, *, can_edit: bool = True) -> None:
        self.can_edit = can_edit
        self.edits: list[tuple[int, str]] = []
        self.sent: list[tuple[int, str]] = []
        self.calls = 0
        self.raises: list[Exception] = []
        self.hold: asyncio.Event | None = None

    async def edit_message_text(self, text: str, *, chat_id: int, message_id: int, reply_markup: Any = None) -> None:
        self.calls += 1
        if not self.can_edit:
            raise RuntimeError("message to edit not found")
        if self.raises:
            raise self.raises.pop(0)
        if self.hold is not None:
            await self.hold.wait()
        self.edits.append((message_id, text))

    async def send_message(self, chat_id: int, text: str, reply_markup: Any = None, **_: Any) -> Any:
        self.sent.append((chat_id, text))
        return type("Sent", (), {"message_id": 900 + len(self.sent)})()


def rep(kind: str, **over: Any) -> RelayRunReport:
    base: dict[str, Any] = {"relay_id": 3, "relay": "ru3", "scope": "all", "chat_id": 10, "message_id": 20, "last_here": True}
    return RelayRunReport(kind=kind, **{**base, **over})


async def test_the_end_is_a_new_message_and_the_first_one_says_so(fake_timer: FakeTimer) -> None:
    bot = Bot()
    reporter = PackagesReporter(bot)  # type: ignore[arg-type]
    assert await reporter(rep("progress", run={"step": "upgrade", "done": 1, "planned": 9})) is None
    await fake_timer.parked(1)
    assert [m for m, _ in bot.edits] == [20] and bot.sent == []
    assert await reporter(rep("done", run={"state": "ok", "installed": ["a"]})) == (10, 901)
    assert bot.edits[-1] == (20, t("packages_relay_ended", name="ru3", scope=t("packages_scope_all")))
    await reporter(rep("done", run={"state": "ok"}, last_here=False))
    assert len(bot.edits) == 2, "the next relay of the queue shows its progress there"


def pictured(text: str) -> str:
    """The icons of the steps, in order."""
    return "".join(line[0] for line in text.splitlines() if line.startswith(("⚪", "🔄", "✅", "❌", "⏭")))


async def test_between_two_answers_of_the_relay_only_the_stars_move(fake_timer: FakeTimer) -> None:
    bot = Bot()
    reporter = PackagesReporter(bot)  # type: ignore[arg-type]
    await reporter(rep("progress", run={"step": "starting"}, remaining=2))
    await fake_timer.parked(1)
    assert pictured(bot.edits[-1][1]) == "🔄⚪⚪⚪⚪⚪⚪" and bot.edits[-1][1].endswith("\n\n*\n\n" + t("packages_relay_remaining", n=2))
    await reporter(rep("progress", run={"step": "upgrade", "done": 12, "planned": 46}))
    assert len(bot.edits) == 1, "the answer shows in the next frame"
    seen = []
    for _ in range(5):  # 15 s: the service asks the relay once
        await fake_timer.advance(3.0)
        seen.append(bot.edits[-1][1].rsplit("\n\n", 1)[1])
    assert seen == ["**\n26%", "***\n26%", "****\n26%", "*****\n26%", "******\n26%"]
    assert pictured(bot.edits[-1][1]) == "✅✅✅🔄⚪⚪⚪" and " — 12/46" in bot.edits[-1][1]
    assert {m for m, _ in bot.edits} == {20} and bot.sent == [] and fake_timer.waiting == 1
    await reporter(rep("done", run={"state": "ok"}))


async def test_the_queues_relays_follow_each_other_in_one_message(fake_timer: FakeTimer) -> None:
    """A frame of the relay that is done is still on its way: neither its report nor the next relay's
    first picture overtakes it."""
    bot = Bot()
    reporter = PackagesReporter(bot)  # type: ignore[arg-type]
    await reporter(rep("progress", run={"step": "upgrade"}, remaining=1, last_here=False))
    await fake_timer.parked(1)
    bot.hold = asyncio.Event()
    await fake_timer.advance(3.0, settle=False)
    while bot.calls < 2:
        await asyncio.sleep(0)
    ended = asyncio.create_task(reporter(rep("done", run={"state": "ok"}, remaining=1, last_here=False)))
    for _ in range(5):
        await asyncio.sleep(0)
    assert bot.sent == [] and len(bot.edits) == 1
    bot.hold.set()
    await ended
    assert len(bot.edits) == 2 and len(bot.sent) == 1
    await reporter(rep("progress", relay_id=5, relay="ru5", run={"step": "starting"}))
    await fake_timer.parked(2)
    assert "ru5" in bot.edits[-1][1] and fake_timer.waiting == 1, "one animation in the message"
    await reporter(rep("done", relay_id=5, relay="ru5", run={"state": "ok"}))
    assert bot.edits[-1] == (20, t("packages_relay_ended", name="ru5", scope=t("packages_scope_all")))
    count = len(bot.edits)
    await fake_timer.advance(9.0)
    assert len(bot.edits) == count and fake_timer.waiting == 0


async def test_an_unknown_end_stops_the_stars_and_says_so_there(fake_timer: FakeTimer) -> None:
    bot = Bot()
    reporter = PackagesReporter(bot)  # type: ignore[arg-type]
    await reporter(rep("progress", run={"step": "upgrade"}))
    await fake_timer.parked(1)
    await reporter(rep("lost", outcome="timeout", waiting=True))
    text = bot.edits[-1][1]
    assert pictured(text) == "✅✅✅🔄⚪⚪⚪" and text.endswith(t("packages_relay_waiting")) and "\n*" not in text
    assert fake_timer.waiting == 0 and len(bot.sent) == 1


@pytest.mark.parametrize("exc", [
    pytest.param(TelegramNetworkError(method=GetMe(), message="timed out"), id="network"),
    pytest.param(TelegramRetryAfter(method=GetMe(), message="flood", retry_after=5), id="flood")])
async def test_no_frame_sends_a_message(fake_timer: FakeTimer, exc: Exception) -> None:
    bot = Bot()
    reporter = PackagesReporter(bot)  # type: ignore[arg-type]
    bot.raises = [exc] * 3
    await reporter(rep("progress", run={"step": "upgrade"}))
    await fake_timer.parked(1)
    for _ in range(8):
        await fake_timer.advance(3.0)
    assert bot.sent == [] and bot.edits
    await reporter(rep("done", run={"state": "ok"}))
    assert len(bot.sent) == 1


async def test_a_start_that_broke_off_leaves_the_message_to_its_caller(fake_timer: FakeTimer, tmp_path: Path) -> None:
    world = three(tmp_path)
    bot = Bot()
    world.svc.report = PackagesReporter(bot)  # type: ignore[arg-type]
    world.relays.upgrade[3] = RuntimeError("boom")
    with pytest.raises(RuntimeError, match="boom"):
        await world.svc.start_relays(ADMIN, [3], "all", chat_id=10, message_id=20)
    count = len(bot.edits)
    await fake_timer.advance(9.0)
    assert len(bot.edits) == count and fake_timer.waiting == 0 and bot.sent == []


async def test_after_a_restart_the_message_moves_again(fake_timer: FakeTimer, tmp_path: Path) -> None:
    """The bot restarted while a relay upgraded: the same message goes on, before the relay answers
    — which it may not do for minutes."""
    world = three(tmp_path)
    bot = Bot()
    world.svc.report = PackagesReporter(bot)  # type: ignore[arg-type]
    down = asyncio.Event()

    async def status(relay_id: int) -> dict[str, Any] | None:
        await down.wait()
        return run_status("ok", installed=["openssl"])

    world.relays.packages_status = status  # type: ignore[method-assign]
    await world.tracked.put(TrackedOp(kind=TRACK_KIND, target="3", started_at=STARTED, initiator=ADMIN, chat_id=10, message_id=20,
                                      data={"scope": "all", "name": "ru3", "actor": ADMIN, "queue": []}))
    assert await world.tracked.resume_on_startup() == 1
    await fake_timer.parked(1)
    assert bot.edits == [], "its last picture stays for a moment"
    await fake_timer.advance(3.0)
    await fake_timer.advance(3.0)
    assert [text.rsplit("\n", 1)[1] for _, text in bot.edits] == ["*", "**"]
    assert pictured(bot.edits[-1][1]) == "🔄" and {m for m, _ in bot.edits} == {20}
    down.set()
    await world.settle()
    assert len(bot.sent) == 1 and bot.edits[-1][1] == t("packages_relay_ended", name="ru3", scope=t("packages_scope_all"))


@pytest.mark.parametrize(("run", "icons"), [
    pytest.param({}, "🔄", id="nothing_known"),
    pytest.param({"state": "running", "started_at": 5}, "🔄", id="an_agent_without_steps"),
    pytest.param({"step": "polishing"}, "🔄", id="a_step_of_a_newer_agent"),
    pytest.param({"step": 7, "done": "many"}, "🔄", id="junk"),
    pytest.param({"step": "starting"}, "🔄⚪⚪⚪⚪⚪⚪", id="starting"),
    pytest.param({"step": "preflight", "repair": True}, "✅🔄⚪⚪⚪⚪⚪⚪", id="a_repair_to_come"),
    pytest.param({"step": "repair", "repair": True, "repaired": []}, "✅✅🔄⚪⚪⚪⚪⚪", id="the_repair"),
    pytest.param({"step": "preflight", "repair": True, "repaired": ["a"], "repair_rc": 0}, "✅✅🔄⚪⚪⚪⚪⚪", id="checked_again_after_it"),
    pytest.param({"step": "upgrade", "done": 9, "planned": 4}, "✅✅✅🔄⚪⚪⚪", id="more_than_planned"),
    pytest.param({"step": "recheck"}, "✅✅✅✅✅✅🔄", id="recheck"),
    pytest.param({"step": "done"}, "✅✅✅✅✅✅✅", id="done"),
])
def test_what_a_relay_says_of_its_run_is_the_one_list(run: dict[str, Any], icons: str) -> None:
    title, steps, footer = progress_parts(rep("progress", run=run))
    text = render_steps(title, steps, tick=0, footer=footer)
    assert pictured(text) == icons and "⏳" not in text
    assert ("4/4" in text) == (run.get("planned") == 4)


@pytest.mark.parametrize("can_edit", [True, False], ids=["edited", "sent_anew"])
async def test_a_correction_goes_into_the_wrong_report(can_edit: bool) -> None:
    bot = Bot(can_edit=can_edit)
    reporter = PackagesReporter(bot)  # type: ignore[arg-type]
    where = await reporter(rep("corrected", run={"state": "ok", "installed": []}, message_id=555))
    said = bot.edits if can_edit else bot.sent
    assert where == ((10, 555) if can_edit else (10, 901)) and len(said) == 1
    assert t("packages_relay_corrected") in said[0][1]


async def test_a_run_of_the_window_never_comes_here() -> None:
    """It is a notice, at the level the admin chose (tests/test_packages_notices.py)."""
    bot = Bot()
    with pytest.raises(ValueError, match="notice"):
        await PackagesReporter(bot)(rep("done", chat_id=None, message_id=None, run=unit_gone_run({"step": "upgrade"})))  # type: ignore[arg-type]
    assert bot.sent == []
