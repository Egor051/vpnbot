"""The wizard's one progress message (bot/wizard_notifier.py, bot/wizard_views.py).

Every mode draws the same list — the deploy's steps, the helper's own ones (``steps`` events,
with counters) or plan → apply → verify — and the stars under it move by TIME: a step that
says nothing goes on moving. No frame ever sends a message, a 429 and a lost network included;
the plan and the report wait for the last frame; a restarted bot goes on in the same message.

Time is tests/fake_timer.py's.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from typing import Any

import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError, TelegramRetryAfter
from aiogram.methods import EditMessageText

from bot.progress import PROGRESS_EDIT_INTERVAL_SECONDS as INTERVAL
from bot.wizard_notifier import TelegramWizardNotifier
from bot.wizard_views import final_text, plan_text, progress_text, run_view
from fake_timer import FakeTimer
from i18n import t, use_locale
from models.dto import WizardRun
from services.wizard import parse_status
from services.wizard_modes import MODES
from test_wizard_views import run

pytestmark = pytest.mark.timeout(30)


def status(*records: dict[str, Any]) -> str:
    return "\n".join(json.dumps(record) for record in records)


def launched(phase: str = "execute", mode: str = "packages") -> dict[str, Any]:
    return {"event": "launched", "phase": phase, "mode": mode}


def step(name: str, state: str) -> dict[str, Any]:
    return {"event": "step", "step": name, "state": state}


def say(text: str) -> dict[str, Any]:
    return {"event": "progress", "text": text}


def steps(states: dict[str, str], **counts: list[int]) -> dict[str, Any]:
    return {"event": "steps", "steps": states, "order": list(states), **({"counts": counts} if counts else {})}


PACKAGES = ("preflight", "update", "upgrade", "restart", "after", "recheck")


def packages(running: str, **counts: list[int]) -> dict[str, Any]:
    at = PACKAGES.index(running)
    return steps({f"pkg_{name}": "ok" if i < at else "run" if i == at else "wait" for i, name in enumerate(PACKAGES)}, **counts)


class Bot:
    """Telegram: what is on the screen, what was sent, and what the next calls answer with."""

    def __init__(self) -> None:
        self.shown: dict[int, str] = {}
        self.markups: dict[int, Any] = {}
        self.edits: list[tuple[int, str]] = []
        self.sent: list[str] = []
        self.calls = 0
        self.raises: list[Exception | None] = []
        self.hold: asyncio.Event | None = None

    def _answer(self) -> None:
        self.calls += 1
        if self.raises and (exc := self.raises.pop(0)) is not None:
            raise exc

    async def edit_message_text(self, text: str, *, chat_id: int, message_id: int, reply_markup: Any = None) -> None:
        self._answer()
        if self.hold is not None:
            await self.hold.wait()
        self.shown[message_id] = text
        self.markups[message_id] = reply_markup
        self.edits.append((message_id, text))

    async def send_message(self, chat_id: int, text: str, reply_markup: Any = None) -> Any:
        self._answer()
        self.sent.append(text)
        self.shown[700 + len(self.sent)] = text
        return type("Sent", (), {"message_id": 700 + len(self.sent)})()

    def stars(self, message_id: int = 50) -> str:
        """The block after the last empty line: the stars, and the percentage under them."""
        return self.shown[message_id].rsplit("\n\n", 1)[1]


class Service:
    def __init__(self) -> None:
        self.attached: list[tuple[int, int, int]] = []

    async def attach_message(self, run_id: int, chat_id: int, message_id: int) -> None:
        self.attached.append((run_id, chat_id, message_id))


def flood(seconds: int) -> TelegramRetryAfter:
    return TelegramRetryAfter(method=EditMessageText(text="x"), message="flood", retry_after=seconds)


def no_network() -> TelegramNetworkError:
    return TelegramNetworkError(method=EditMessageText(text="x"), message="timed out")


def refused(why: str) -> TelegramBadRequest:
    return TelegramBadRequest(method=EditMessageText(text="x"), message=f"Bad Request: {why}")


def notifier(bot: Bot, service: Service | None = None) -> TelegramWizardNotifier:
    return TelegramWizardNotifier(bot=bot, service=service or Service(), admin_ids={9})  # type: ignore[arg-type]


def going(**over: Any) -> WizardRun:
    return run(mode="packages", params={"scope": "all"}, **over)


def ended(**over: Any) -> WizardRun:
    return going(state=over.pop("state", "succeeded"), active=False, **over)


# ── the animation ────────────────────────────────────────────────────────────


async def test_a_long_step_without_events_keeps_moving(fake_timer: FakeTimer) -> None:
    """apt works on one big package for minutes: the status file says nothing new, the
    monitor calls nobody — the stars move all the same, with «📄 Лог» under every frame."""
    bot, service = Bot(), Service()
    note = notifier(bot, service)
    await note.progress(going(), parse_status(status(launched(), step("apply", "start"), packages("upgrade", pkg_upgrade=[12, 46]))))
    await fake_timer.parked(1)
    seen = []
    for _ in range(7):
        await fake_timer.advance(INTERVAL)
        seen.append(bot.stars())
    assert seen == ["**\n26%", "***\n26%", "****\n26%", "*****\n26%", "******\n26%", "*\n26%", "**\n26%"]
    assert f"🔄 {t('say_packages_step_upgrade')} — 12/46" in bot.shown[50]
    assert bot.sent == [] and service.attached == []
    assert [b.callback_data for row in bot.markups[50].inline_keyboard for b in row] == ["wiz:log:3"]
    await note.finished(ended(), parse_status(""))


async def test_news_of_the_run_show_in_the_next_frame(fake_timer: FakeTimer) -> None:
    bot = Bot()
    note = notifier(bot)
    await note.progress(going(), parse_status(status(launched(), packages("update"))))
    await fake_timer.parked(1)
    await fake_timer.advance(INTERVAL)
    await note.progress(going(), parse_status(status(launched(), packages("restart"))))
    assert len(bot.edits) == 1, "an event does not edit by itself: one edit per interval"
    await fake_timer.advance(INTERVAL)
    assert f"🔄 {t('say_packages_step_restart')}" in bot.shown[50] and len(bot.edits) == 2
    assert fake_timer.waiting == 1, "one animation, whatever the events"
    await note.finished(ended(), parse_status(""))


@pytest.mark.parametrize("trouble", [
    pytest.param([flood(20)] * 3, id="flood"),
    pytest.param([no_network()] * 10, id="no_network"),
    pytest.param([refused("message to edit not found")], id="gone"),
])
async def test_no_frame_sends_a_message(fake_timer: FakeTimer, trouble: list[Exception]) -> None:
    bot, service = Bot(), Service()
    note = notifier(bot, service)
    bot.raises = list(trouble)
    await note.progress(going(), parse_status(status(launched(), packages("upgrade"))))
    await fake_timer.parked(1)
    for _ in range(9):
        await fake_timer.advance(INTERVAL)
    assert bot.sent == [] and service.attached == []
    await note._still()


async def test_a_429_is_waited_out_in_full(fake_timer: FakeTimer) -> None:
    bot = Bot()
    note = notifier(bot)
    bot.raises = [flood(20)]
    await note.progress(going(), parse_status(status(launched(), packages("upgrade"))))
    await fake_timer.parked(1)
    await fake_timer.advance(INTERVAL)  # refused: nothing before 20 s from now
    for _ in range(6):
        await fake_timer.advance(INTERVAL)
    assert bot.calls == 1
    # The report does not jump the queue: the monitor's next pass tries again.
    assert not await note.finished(ended(), parse_status(""))
    assert bot.calls == 1 and bot.sent == []
    await fake_timer.advance(2.0)
    assert await note.finished(ended(), parse_status(""))
    assert bot.calls == 2 and bot.sent == [] and t("wizard_state_succeeded") in bot.shown[50]


# ── the plan and the report ──────────────────────────────────────────────────


@pytest.mark.parametrize("what", ["plan", "report"])
async def test_a_late_frame_never_lands_on_the_plan_or_the_report(fake_timer: FakeTimer, what: str) -> None:
    bot = Bot()
    note = notifier(bot)
    snap = parse_status(status(launched(), packages("upgrade")))
    await note.progress(going(), snap)
    await fake_timer.parked(1)
    bot.hold = asyncio.Event()  # Telegram takes its time over this frame
    await fake_timer.advance(INTERVAL, settle=False)
    while not bot.calls:
        await asyncio.sleep(0)
    if what == "plan":
        last = asyncio.create_task(note.plan_ready(going(state="planned", phase="plan", plan_ready=True, summary="the plan"), snap))
    else:
        last = asyncio.create_task(note.finished(ended(), snap))
    for _ in range(5):
        await asyncio.sleep(0)
    assert bot.calls == 1, "the last text waits for the frame"
    bot.hold.set()
    assert await last
    assert len(bot.edits) == 2 and bot.shown[50] == bot.edits[-1][1]
    assert (t("wizard_plan_title") if what == "plan" else t("wizard_state_succeeded")) in bot.shown[50]
    assert fake_timer.waiting == 0, "nothing is left to draw over it"


@pytest.mark.parametrize("exc", [pytest.param(no_network(), id="network"), pytest.param(flood(5), id="flood")])
async def test_a_report_telegram_could_not_take_is_owed_not_sent_twice(fake_timer: FakeTimer, exc: Exception) -> None:
    """It used to go out as a NEW message on any error but a refused edit."""
    bot, service = Bot(), Service()
    note = notifier(bot, service)
    bot.raises = [exc]
    assert not await note.finished(ended(), parse_status(""))
    assert bot.sent == [] and service.attached == []
    await fake_timer.advance(5.0)
    assert await note.finished(ended(), parse_status(""))
    assert bot.sent == [] and t("wizard_state_succeeded") in bot.shown[50]


async def test_a_report_whose_message_is_gone_is_sent_anew(fake_timer: FakeTimer) -> None:
    bot, service = Bot(), Service()
    note = notifier(bot, service)
    bot.raises = [refused("message can't be edited")]
    assert await note.finished(ended(), parse_status(""))
    assert len(bot.sent) == 1 and service.attached == [(3, 9, 701)]


async def test_after_a_restart_the_run_goes_on_in_the_same_message(fake_timer: FakeTimer) -> None:
    bot = Bot()
    snap = parse_status(status(launched(), packages("upgrade", pkg_upgrade=[1, 4])))
    before = notifier(bot)
    await before.progress(going(), snap)
    await fake_timer.parked(1)
    await fake_timer.advance(INTERVAL)
    assert before._live is not None
    await before._live[1].abort()  # the bot stops
    after = notifier(bot)
    await after.progress(going(), snap)
    await fake_timer.parked(3)
    await fake_timer.advance(INTERVAL)
    assert {message for message, _ in bot.edits} == {50} and len(bot.edits) == 2 and bot.sent == []
    assert await after.finished(ended(), snap)
    assert bot.sent == [] and bot.edits[-1][0] == 50


async def test_a_run_opened_again_moves_to_that_message(fake_timer: FakeTimer) -> None:
    bot = Bot()
    note = notifier(bot)
    snap = parse_status(status(launched(), packages("upgrade")))
    await note.progress(going(), snap)
    await fake_timer.parked(1)
    await fake_timer.advance(INTERVAL)
    await note.progress(going(message_id=60), snap)
    assert bot.shown[50] == t("wizard_progress_moved"), "the old message does not stand still"
    await fake_timer.parked(3)
    await fake_timer.advance(INTERVAL)
    assert fake_timer.waiting == 1 and bot.edits[-1][0] == 60
    assert await note.finished(ended(message_id=60), snap)
    assert bot.shown[50] == t("wizard_progress_moved") and t("wizard_state_succeeded") in bot.shown[60]


# ── the one list ─────────────────────────────────────────────────────────────


@pytest.fixture
def english() -> Iterator[None]:
    """The helpers' own texts, as they are."""
    with use_locale("en"):
        yield


def lines(text: str) -> list[str]:
    """The step lines of a message."""
    return [line for line in text.splitlines() if line.startswith(("⚪", "🔄", "✅", "❌", "⏭"))]


# A read-only mode has no plan phase.
@pytest.mark.parametrize(("mode", "phase"), [
    (mode, phase) for mode in sorted(MODES) for phase in ("plan", "execute") if phase == "execute" or not MODES[mode].read_only])
def test_every_mode_moves_as_a_list_with_stars(english: None, mode: str, phase: str) -> None:
    """No mode has a look of its own: no «Состояние: ⏳ …», no «• …» lines."""
    first = "plan" if phase == "plan" else "apply"
    records = [launched(phase, mode), step(first, "start"), say("looking <around>")]
    moving = run(mode=mode, phase=phase, state="planned" if phase == "plan" else "running")
    text = progress_text(moving, parse_status(status(*records)))
    assert len(lines(text)) >= 1 and "⏳" not in text and "•" not in text
    assert t("wizard_state_running") not in text
    assert "\n\n*" in text, "the stars, whatever the step"
    if mode != "update":
        assert sum(line.startswith("🔄") for line in lines(text)) == 1 and "looking &lt;around&gt;" in text


def test_a_line_the_bot_does_not_know_is_left_out() -> None:
    known = {"event": "progress", "text": "checking disk", "msg": "checking", "args": {"check": "disk"}}
    records = [launched(mode="selfcheck"), step("apply", "start"), steps({"checks": "run"}, checks=[2, 11])]
    with use_locale("ru"):
        assert " — 2/11 — " in progress_text(run(), parse_status(status(*records, known)))
        text = progress_text(run(), parse_status(status(*records, say("something new"))))
    assert lines(text) == ["🔄 проверки — 2/11"]


def test_a_mode_without_steps_of_its_own_is_plan_apply_verify(english: None) -> None:
    owner = run(mode="packages", phase="plan", state="planned", params={"owner": "bot"})
    text = progress_text(owner, parse_status(status(launched("plan"), step("plan", "start"), say("one"), say("two"))))
    assert lines(text) == [f"🔄 {t('wizard_step_plan')} — two", f"⚪ {t('wizard_step_apply')}", f"⚪ {t('wizard_step_verify')}"]
    apply = [launched("execute"), step("apply", "start")]
    owner = run(mode="packages", phase="execute", params={"owner": "bot"})
    assert lines(progress_text(owner, parse_status(status(*apply)))) == [
        f"✅ {t('wizard_step_plan')}", f"🔄 {t('wizard_step_apply')}", f"⚪ {t('wizard_step_verify')}"]
    # The rollback is there only once it began.
    back = [*apply, step("apply", "fail"), step("rollback", "start"), say("putting it back")]
    text = progress_text(owner, parse_status(status(*back)))
    assert lines(text) == [f"✅ {t('wizard_step_plan')}", f"❌ {t('wizard_step_apply')}", f"⏭ {t('wizard_step_verify')}",
                           f"🔄 {t('wizard_step_rollback')}"]
    done = run(mode="packages", phase="execute", params={"owner": "bot"}, state="rolled_back", active=False)
    assert lines(final_text(done, parse_status(status(*back, step("rollback", "ok"), {"event": "finished", "outcome": "rolled_back"})))) == [
        f"✅ {t('wizard_step_plan')}", f"❌ {t('wizard_step_apply')}", f"⏭ {t('wizard_step_verify')}", f"✅ {t('wizard_step_rollback')}"]


def test_a_note_belongs_to_its_step(english: None) -> None:
    counted = [launched(mode="selfcheck"), step("apply", "start"), steps({"checks": "run"}, checks=[2, 11]), say("disk"),
               steps({"checks": "run"}, checks=[3, 11])]
    text = progress_text(run(), parse_status(status(*counted)))
    assert lines(text) == [f"🔄 {t('install_step_checks')} — 3/11 — disk"] and text.endswith("\n\n*\n27%")
    moved = [launched(mode="dump"), steps({"dump_versions": "run", "dump_logs": "wait"}), say("old"),
             steps({"dump_versions": "ok", "dump_logs": "run"})]
    assert "old" not in progress_text(run(mode="dump"), parse_status(status(*moved)))


@pytest.mark.parametrize("counts", [
    pytest.param("12/46", id="text"), pytest.param({"pkg_upgrade": [1]}, id="short"), pytest.param({"pkg_upgrade": [1, 0]}, id="zero"),
    pytest.param({"pkg_upgrade": [-1, 5]}, id="negative"), pytest.param({"pkg_upgrade": [True, 5]}, id="bool"),
    pytest.param({"pkg_other": [1, 5]}, id="unknown_step"), pytest.param({"pkg_upgrade": [1, 10**9]}, id="huge"), pytest.param(None, id="older_helper"),
])
def test_a_counter_that_does_not_fit_is_left_out(counts: object) -> None:
    record = {**packages("upgrade"), "counts": counts}
    text = progress_text(going(), parse_status(status(launched(), record)))
    assert f"🔄 {t('say_packages_step_upgrade')}\n" in text and "%" not in text


@pytest.mark.parametrize(("state", "last", "expected"), [
    pytest.param("succeeded", "ok", "✅✅✅✅✅⏭", id="succeeded"),
    pytest.param("failed", "fail", "✅✅❌⏭⏭⏭", id="failed_named"),
    pytest.param("failed", "run", "✅✅❌⏭⏭⏭", id="died_there"),
])
def test_the_report_closes_the_same_list(state: str, last: str, expected: str) -> None:
    if state == "succeeded":
        states = dict.fromkeys((f"pkg_{name}" for name in PACKAGES), "ok") | {"pkg_recheck": "wait"}
    else:
        states = {f"pkg_{name}": "ok" if name in ("preflight", "update") else "wait" for name in PACKAGES} | {"pkg_upgrade": last}
    snap = parse_status(status(launched(), step("apply", "start"), steps(states), {"event": "finished", "outcome": state}))
    text = final_text(ended(state=state), snap)
    assert "".join(line[0] for line in lines(text)) == expected
    assert "\n\n*" not in text, "nothing moves any more"


def test_a_plan_that_failed_or_had_nothing_to_do_closes_its_list() -> None:
    failed = parse_status(status(launched("plan"), step("plan", "start"), step("plan", "fail"), {"event": "finished", "outcome": "failed"}))
    text = final_text(ended(state="failed", phase="plan"), failed)
    assert [line[0] for line in lines(text)] == ["❌", "⏭", "⏭"]
    looked = parse_status(status(launched("plan"), step("plan", "start"), step("plan", "ok"), {"event": "finished", "outcome": "planned"}))
    check = run(mode="packages", phase="plan", state="succeeded", active=False, params={"check": "1"}, summary="nothing")
    assert lines(final_text(check, looked)) == [f"✅ {t('wizard_step_plan')}"], "«🔄 Проверить сейчас» applies nothing"
    cancelled = run(mode="packages", phase="plan", state="cancelled", active=False)
    assert lines(final_text(cancelled, looked)) == []


def test_a_failed_check_after_the_steps_is_said() -> None:
    for mode, verify_apart in (("site", True), ("core", False)):
        states = {"site_stage": "ok"} if mode == "site" else {"core_swap": "ok"}
        records = [launched(mode=mode), steps(states), step("verify", "start")]
        running = progress_text(run(mode=mode), parse_status(status(*records)))
        assert (f"🔄 {t('wizard_step_verify')}" in running) is verify_apart
        broken = parse_status(status(*records, step("verify", "fail"), {"event": "finished", "outcome": "failed"}))
        assert f"❌ {t('wizard_step_verify')}" in final_text(run(mode=mode, state="failed", active=False), broken)


def test_the_plan_shows_the_steps_it_will_run() -> None:
    snap = parse_status(status(launched("plan"), steps(dict.fromkeys((f"pkg_{n}" for n in PACKAGES), "wait")), {"event": "plan", "text": "x"}))
    text = plan_text(going(state="planned", phase="plan", plan_ready=True), snap)
    assert lines(text) == [f"⚪ {t(f'say_packages_step_{name}')}" for name in PACKAGES]


def test_another_admins_look_is_a_still_picture() -> None:
    snap = parse_status(status(launched(), packages("upgrade", pkg_upgrade=[1, 4])))
    live, _ = run_view(going(), snap)
    still, markup = run_view(going(), snap, live=False)
    assert live.endswith("\n\n*\n25%") and "%" not in still and lines(still) == lines(live)
    assert [b.callback_data for row in markup.inline_keyboard for b in row] == ["wiz:log:3"]
