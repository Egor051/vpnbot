"""bot/progress.py — the progress of a long operation in one Telegram message (D).

The step icons (⚪ 🔄 ✅ ❌ ⏭), what moves under them (stars 1 → 6, then 1; the percentage of a
measurable step on the line below), at most one edit per PROGRESS_EDIT_INTERVAL_SECONDS, the plan
first (all ⚪) and the result always sent. A frame never sends a message, a 429 is waited out
in full, no late frame lands on the result, a failing edit never fails the operation. A short
operation (``working``) shows nothing in its first second.

Time is the fake one of tests/fake_timer.py (the autouse ``fake_timer`` fixture): the
throttle and the animation move only when a test advances it — nothing here sleeps.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any

import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError, TelegramRetryAfter
from aiogram.methods import EditMessageText

from bot.handlers.admin_bundles import PROGRESS_EDIT_INTERVAL_SECONDS
from bot.progress import PROGRESS_EDIT_INTERVAL_SECONDS as INTERVAL
from bot.progress import SHOW_AFTER_SECONDS, ProgressMessage, Step, Timer, render_steps, stars, steps_of, working
from fake_timer import FakeTimer

pytestmark = pytest.mark.timeout(30)


class _Message:
    """*raises*: what the next edits answer with, in turn (None: the edit goes through)."""

    def __init__(self, *raises: Exception | None, html_text: str = "") -> None:
        self.edits: list[tuple[str, Any]] = []
        self.answers: list[_Message] = []
        self.tried = 0
        self.raises = list(raises)
        self.html_text = html_text
        self.reply_markup = "BUTTONS"

    async def edit_text(self, text: str, reply_markup: Any = None, **_: Any) -> None:
        self.tried += 1
        if self.raises and (exc := self.raises.pop(0)) is not None:
            raise exc
        self.edits.append((text, reply_markup))

    async def answer(self, text: str, reply_markup: Any = None, **_: Any) -> _Message:
        sent = _Message()
        self.answers.append(sent)
        if self.raises and (exc := self.raises.pop(0)) is not None:
            raise exc
        sent.edits.append((text, reply_markup))
        return sent


def _flood(seconds: int) -> TelegramRetryAfter:
    return TelegramRetryAfter(method=EditMessageText(text="x"), message="flood", retry_after=seconds)


def _gone() -> TelegramBadRequest:
    return TelegramBadRequest(method=EditMessageText(text="x"), message="Bad Request: message to edit not found")


def _no_network() -> TelegramNetworkError:
    return TelegramNetworkError(method=EditMessageText(text="x"), message="timed out")


def test_one_interval_everywhere() -> None:
    assert INTERVAL is PROGRESS_EDIT_INTERVAL_SECONDS
    assert PROGRESS_EDIT_INTERVAL_SECONDS == pytest.approx(3.0)


def test_stars_grow_to_six_and_start_over() -> None:
    assert [stars(i) for i in range(8)] == ["*", "**", "***", "****", "*****", "******", "*", "**"]


def test_render_icons_counts_and_activity() -> None:
    steps = [Step("a", "Alpha", "ok"), Step("b", "<B>", "run", done=42, total=100), Step("c", "C", "wait"),
             Step("d", "D", "skip"), Step("e", "E", "fail", note="boom")]
    text = render_steps("<b>T</b>", steps, tick=3)
    assert text.splitlines()[:7] == ["<b>T</b>", "", "✅ Alpha", "🔄 &lt;B&gt; — 42/100", "⚪ C", "⏭ D", "❌ E — boom"]
    assert text.endswith("\n\n****\n42%"), "a measurable step: its percentage right under the stars"
    footed = render_steps("T", steps, tick=3, footer="<i>F</i>")
    assert footed.endswith("❌ E — boom\n\n****\n42%\n\n<i>F</i>"), "the footer stays below, after an empty line"
    steps[1].total = None
    assert render_steps("T", steps, tick=3).endswith("\n\n****"), "no percentage: no line for it"
    assert render_steps("T", steps, tick=3, footer="F").endswith("\n\n****\n\nF")
    steps[1].share = 7  # a download: only its percentage is known
    assert "🔄 &lt;B&gt;\n" in render_steps("T", steps, tick=0) and render_steps("T", steps, tick=0).endswith("\n\n*\n7%")
    steps[1].state = "ok"
    assert render_steps("T", steps, tick=1).endswith("\n\n**"), "between two steps the work goes on: so do the stars"
    steps[1].state = "run"
    still = render_steps("T", steps, tick=None, footer="F")
    assert "*" not in still and "%" not in still, "the plan and the result: neither stars nor a percentage"


async def test_edits_at_most_every_three_seconds_and_never_the_same_text(fake_timer: FakeTimer) -> None:
    message = _Message()
    view = ProgressMessage(message, "T", steps_of([("a", "A"), ("b", "B")]))  # type: ignore[arg-type]
    assert view.timer is fake_timer, "a view built without a timer takes bot.progress.TIMER"
    view.start("a")
    assert await view.push(force=True)
    for _ in range(5):
        await fake_timer.advance(1.0)
        await view.push()
    assert len(message.edits) == 2, "t=0 and t=3"
    view.edit = None
    view.complete()
    await view.finish("done")
    assert message.edits[-1][0].startswith("T\n\n✅ A\n✅ B") and message.edits[-1][0].endswith("done")


async def test_the_first_screen_waits_out_a_flood() -> None:
    message = _Message(_flood(2))
    slept: list[float] = []

    async def edit(msg: Any, text: str, *, reply_markup: Any = None) -> bool:
        from bot.messages import safe_edit_message_text

        async def sleep(seconds: float) -> None:
            slept.append(seconds)

        return await safe_edit_message_text(msg, text, reply_markup=reply_markup, sleep=sleep)

    view = ProgressMessage(message, "T", steps_of([("a", "A")]), edit=edit)  # type: ignore[arg-type]
    assert await view.open()
    assert slept == [2] and len(message.edits) == 1


def _animated(message: _Message) -> ProgressMessage:
    view = ProgressMessage(message, "T", steps_of([("a", "A")]))  # type: ignore[arg-type]
    view.start("a")
    return view


async def test_a_long_step_without_news_keeps_moving(fake_timer: FakeTimer) -> None:
    message = _Message()
    view = _animated(message)
    view.begin()
    await fake_timer.parked(1)
    for _ in range(7):
        await fake_timer.advance(view.interval)
    assert [text.rsplit("\n", 1)[1] for text, _ in message.edits] == [stars(i) for i in range(8)]
    await view.end()
    assert message.answers == []


async def test_a_flooded_frame_sends_nothing_and_waits_as_long_as_asked(fake_timer: FakeTimer) -> None:
    message = _Message(None, _flood(10))
    view = _animated(message)
    view.begin()
    await fake_timer.parked(1)
    for _ in range(4):  # t = 3 (429), 6, 9, 12
        await fake_timer.advance(view.interval)
    assert message.tried == 2, "nothing is sent for the 10 s Telegram named"
    await fake_timer.advance(view.interval)
    assert message.tried == 3 and len(message.edits) == 2 and message.answers == []
    await view.end()


async def test_the_result_waits_out_the_flood_its_frames_ran_into(fake_timer: FakeTimer) -> None:
    message = _Message(_flood(40))
    view = _animated(message)
    view.begin()
    await fake_timer.parked(1)
    ending = asyncio.create_task(view.finish("done"))
    await fake_timer.parked(2)
    assert message.tried == 1 and not ending.done()
    await fake_timer.advance(39.0)
    assert not ending.done()
    await fake_timer.advance(1.0, settle=False)
    assert await ending and message.edits[-1][0].endswith("done")


async def test_a_message_that_is_gone_ends_the_frames_and_the_result_is_sent_anew(fake_timer: FakeTimer) -> None:
    message = _Message(_gone(), _gone())
    view = _animated(message)
    view.begin()
    await fake_timer.parked(1)
    for _ in range(5):
        await fake_timer.advance(view.interval)
    assert message.tried == 1 and message.answers == [], "no frame brings a deleted message back"
    await view.finish("done")
    assert len(message.answers) == 1 and message.answers[0].edits[0][0].endswith("done")


async def test_a_lost_network_skips_the_frame_only(fake_timer: FakeTimer) -> None:
    message = _Message(None, _no_network(), None)
    view = _animated(message)
    view.begin()
    await fake_timer.parked(1)
    await fake_timer.advance(view.interval)
    await fake_timer.advance(view.interval)
    assert message.tried == 3 and len(message.edits) == 2 and message.answers == []
    await view.end()


async def test_a_late_frame_never_lands_on_the_result(fake_timer: FakeTimer) -> None:
    """The frame is on its way to Telegram when the work ends: the result waits for it."""
    order: list[str] = []
    sending, arrived = asyncio.Event(), asyncio.Event()

    async def slow_frame(text: str, _markup: Any) -> bool:
        sending.set()
        await arrived.wait()
        order.append("frame")
        return True

    async def edit(_message: Any, text: str, *, reply_markup: Any = None) -> bool:
        order.append(text.rsplit("\n", 1)[1])
        return True

    view = ProgressMessage(None, "T", steps_of([("a", "A")]), edit=edit, frame=slow_frame)
    view.begin()
    await sending.wait()
    ending = asyncio.create_task(view.finish("result"))
    for _ in range(5):
        await asyncio.sleep(0)
    assert order == [], "nothing is written over a frame that has not landed"
    arrived.set()
    await ending
    assert order == ["frame", "result"]
    assert not await view.push(force=True), "and nothing is drawn after the result"


async def test_quick_work_shows_nothing(fake_timer: FakeTimer) -> None:
    message = _Message()
    async with working(message, "T", "A"):  # type: ignore[arg-type]
        await fake_timer.parked(1)
        await fake_timer.advance(SHOW_AFTER_SECONDS - 0.01)
    assert message.tried == 0 and fake_timer.waiting == 0


async def test_work_longer_than_a_second_is_shown_with_its_stages(fake_timer: FakeTimer) -> None:
    message = _Message()
    async with working(message, "T", [("a", "A"), ("b", "B")]) as view:  # type: ignore[arg-type]
        await fake_timer.parked(1)
        await fake_timer.advance(SHOW_AFTER_SECONDS)
        assert message.edits == [("T\n\n🔄 A\n⚪ B\n\n*", None)]
        view.start("b")
        await fake_timer.advance(view.interval)
        assert message.edits[-1][0] == "T\n\n✅ A\n🔄 B\n\n**"
    assert len(message.edits) == 2, "the result is the caller's"


class _Refused(Exception):
    pass


@pytest.mark.parametrize("shown", [True, False])
async def test_a_failure_gives_the_screen_back(fake_timer: FakeTimer, shown: bool) -> None:
    message = _Message(html_text="<b>the screen</b>")
    with pytest.raises(_Refused):
        async with working(message, "T", "A"):  # type: ignore[arg-type]
            await fake_timer.parked(1)
            if shown:
                await fake_timer.advance(SHOW_AFTER_SECONDS)
            raise _Refused
    assert message.edits[1:] == ([("<b>the screen</b>", "BUTTONS")] if shown else [])


async def test_a_failure_the_caller_shows_itself_is_left_to_it(fake_timer: FakeTimer) -> None:
    message = _Message(html_text="the screen")
    with pytest.raises(_Refused):
        async with working(message, "T", "A", handled=(_Refused,)):  # type: ignore[arg-type]
            await fake_timer.parked(1)
            await fake_timer.advance(SHOW_AFTER_SECONDS)
            raise _Refused
    assert len(message.edits) == 1


async def test_typed_input_gets_one_message_for_the_progress_and_the_result(fake_timer: FakeTimer) -> None:
    typed = _Message()
    async with working(typed, "T", "A", reply=True) as view:  # type: ignore[arg-type]
        await fake_timer.parked(1)
        await fake_timer.advance(SHOW_AFTER_SECONDS)
        await fake_timer.advance(view.interval)
    await view.result("done", "BACK")  # type: ignore[arg-type]
    assert typed.edits == [] and len(typed.answers) == 1
    assert [text for text, _ in typed.answers[0].edits] == ["T\n\n🔄 A\n\n*", "T\n\n🔄 A\n\n**", "done"]


async def test_a_progress_message_that_was_not_sent_is_not_tried_again(fake_timer: FakeTimer) -> None:
    """Its answer may have been lost on the way back: a second try would leave two of them."""
    typed = _Message(_no_network())
    async with working(typed, "T", "A", reply=True) as view:  # type: ignore[arg-type]
        await fake_timer.parked(1)
        await fake_timer.advance(SHOW_AFTER_SECONDS)
        for _ in range(3):
            await fake_timer.advance(view.interval)
        assert len(typed.answers) == 1
    await view.result("done")
    assert len(typed.answers) == 2 and typed.answers[1].edits == [("done", None)]


async def test_the_bots_stop_waits_for_nothing(fake_timer: FakeTimer) -> None:
    async def hangs(*_: Any) -> bool:
        await asyncio.Event().wait()
        return True

    view = ProgressMessage(None, "T", steps_of([("a", "A")]), frame=hangs)
    running = asyncio.create_task(view.run(asyncio.Event().wait()))
    for _ in range(3):
        await asyncio.sleep(0)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running


async def test_an_edit_that_fails_never_fails_the_operation() -> None:
    async def broken(*_: Any, **__: Any) -> bool:
        raise RuntimeError("telegram is down")

    view = ProgressMessage(None, "T", steps_of([("a", "A")]), edit=broken, frame=broken)
    assert not await view.open() and not await view.push(force=True)
    assert await view.run(asyncio.sleep(0, result=7)) == 7


async def test_the_plan_waits_then_run_animates_until_the_work_is_done(fake_timer: FakeTimer) -> None:
    """Explicit steps, no sleeps: the work waits on events the test sets, the animation
    ticks when the test moves the fake clock by one interval."""
    message = _Message()
    view = ProgressMessage(message, "T", steps_of([("a", "A"), ("b", "B")]))  # type: ignore[arg-type]
    await view.show_plan("MARKUP")  # type: ignore[arg-type]
    assert message.edits[-1] == ("T\n\n⚪ A\n⚪ B", "MARKUP")
    view.start("a")
    to_b, at_b, done = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def work() -> str:
        await to_b.wait()
        view.start("b")
        at_b.set()
        await done.wait()
        return "ok"

    running = asyncio.create_task(view.run(work()))
    await fake_timer.parked(1)  # the animation's tick waits
    assert message.edits[-1][0] == "T\n\n⚪ A\n⚪ B", "the plan went out just now: no frame inside the interval"
    assert await fake_timer.advance(view.interval) == 1
    assert message.edits[-1][0] == "T\n\n🔄 A\n⚪ B\n\n*"
    assert await fake_timer.advance(view.interval - 0.5) == 0, "no tick before the interval"
    assert await fake_timer.advance(0.5) == 1
    assert message.edits[-1][0] == "T\n\n🔄 A\n⚪ B\n\n**", "the activity line moves"
    to_b.set()
    await at_b.wait()  # the work moved to B (no clock involved)
    await fake_timer.advance(view.interval)
    assert message.edits[-1][0] == "T\n\n✅ A\n🔄 B\n\n***"
    edits = len(message.edits)
    done.set()
    assert await running == "ok"
    assert len(message.edits) == edits, "the animation stopped with the work: no frame after it"
    assert fake_timer.waiting == 0


async def test_a_step_change_waits_for_the_next_tick(fake_timer: FakeTimer) -> None:
    """The throttle on the fake clock: a change inside the interval is not sent, the
    next push after it is."""
    message = _Message()
    view = ProgressMessage(message, "T", steps_of([("a", "A"), ("b", "B")]))  # type: ignore[arg-type]
    view.start("a")
    assert await view.push()
    view.start("b")
    await fake_timer.advance(view.interval - 0.001)
    assert not await view.push(), "inside the interval: no edit"
    await fake_timer.advance(0.001)
    assert await view.push()
    assert message.edits[-1][0].startswith("T\n\n✅ A\n🔄 B")


async def test_the_real_timer_waits_for_the_event_or_the_timeout() -> None:
    timer = Timer()
    event = asyncio.Event()
    event.set()
    assert await timer.wait(event, 60.0) is True, "a set event answers at once"
    assert await timer.wait(asyncio.Event(), 0.0) is False, "a timeout says so"
    assert timer.now() <= timer.now()


def test_fail_at_closes_the_steps_before_and_reopens_the_ones_after() -> None:
    view = ProgressMessage(None, "T", steps_of([("a", "A"), ("b", "B"), ("c", "C"), ("d", "D")], b="skip"))
    view.set("d", "run")
    view.fail_at("c", "boom")
    assert [s.state for s in view.steps] == ["ok", "skip", "fail", "wait"] and view.step("c").note == "boom"
    with pytest.raises(KeyError):
        view.fail_at("zzz")


def test_fail_running_marks_the_running_step_and_keeps_the_rest() -> None:
    view = ProgressMessage(None, "T", steps_of([("a", "A"), ("b", "B"), ("c", "C")]))
    view.start("b")
    view.fail_running("x")
    assert [s.state for s in view.steps] == ["ok", "fail", "wait"] and view.step("b").note == "x"
    with pytest.raises(ValueError):
        view.set("a", "bogus")


async def test_a_stage_the_list_does_not_have_changes_nothing(fake_timer: FakeTimer) -> None:
    message = _Message()
    async with working(message, "T", [("a", "A"), ("b", "B")]) as view:  # type: ignore[arg-type]
        view.stage("nobody", 1, 2)
        view.stage("b", 3, 7)
        await fake_timer.parked(1)
        await fake_timer.advance(SHOW_AFTER_SECONDS)
        assert message.edits == [("T\n\n✅ A\n🔄 B — 3/7\n\n*\n42%", None)]


async def test_a_result_of_its_own_takes_the_progress_away(fake_timer: FakeTimer) -> None:
    deleted: list[bool] = []

    class Sent(_Message):
        async def delete(self) -> None:
            deleted.append(True)

    class Typed(_Message):
        async def answer(self, text: str, reply_markup: Any = None, **_: Any) -> _Message:
            self.answers.append(Sent())
            return self.answers[-1]

    typed = Typed()
    async with working(typed, "T", "A", reply=True) as view:  # type: ignore[arg-type]
        await fake_timer.parked(1)
        await fake_timer.advance(SHOW_AFTER_SECONDS)
    await view.withdraw()
    assert deleted == [True] and not await view.push(force=True)


@pytest.mark.parametrize("fails", [False, True], ids=["done", "refused"])
async def test_beside_a_card_the_card_keeps_its_buttons(fake_timer: FakeTimer, fails: bool) -> None:
    """A decision that failed can be made again: the card is not touched, the progress goes away."""
    gone: list[_Message] = []

    class Sent(_Message):
        async def delete(self) -> None:
            gone.append(self)

    class Card(_Message):
        async def answer(self, text: str, reply_markup: Any = None, **_: Any) -> _Message:
            self.answers.append(Sent())
            self.answers[-1].edits.append((text, reply_markup))
            return self.answers[-1]

    card = Card(html_text="the card")
    with pytest.raises(_Refused) if fails else contextlib.nullcontext():
        async with working(card, "T", "A", beside=True):  # type: ignore[arg-type]
            await fake_timer.parked(1)
            await fake_timer.advance(SHOW_AFTER_SECONDS)
            if fails:
                raise _Refused
    assert card.edits == [] and gone == card.answers and len(gone) == 1
    assert gone[0].edits == [("T\n\n🔄 A\n\n*", None)], "nothing is written in it any more"
