"""The live refresh loop of the server-status card (services/auto_refresh.py).

It used to end after an hour (``DEFAULT_DURATION_SECONDS = 3600``) and then put the
admin panel over the card — «Мониторинг» threw the admin out by itself. Now no timer
ends it; it ends when the user leaves the card. Pinned here, all on a fake clock (no
real waiting anywhere — only ``asyncio.sleep(0)`` to let the loop's task run):

* hours of ticks (2.5 h at 3 s): the loop is still running and still refreshing;
* it stops when the user presses any other button or opens another screen
  (bot/middlewares/live_refresh.py), when the message is deleted, when an edit
  fails for good — and NOT on «message is not modified»;
* a RetryAfter / flood control is waited out in full and the loop goes on;
* one message, one loop: opening the card again replaces the old loop;
* the interval stays 3 s; no burst of catch-up edits after a long wait.
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Callable
from itertools import pairwise
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any

import pytest
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramRetryAfter,
)
from aiogram.types import CallbackQuery, Chat, Message
from aiogram.types import User as TgUser

from bot.handlers import admin_dashboard as dash
from bot.messages import edit_message_for_refresh
from bot.middlewares.live_refresh import LiveRefreshStopMiddleware
from services.auto_refresh import DEFAULT_INTERVAL_SECONDS, LiveRefreshManager, RefreshBackoff

pytestmark = pytest.mark.timeout(60)

TWO_AND_A_HALF_HOURS = 2.5 * 3600


class FakeClock:
    """The time of the test: it moves only when the loop "sleeps"."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    async def sleep(self, delay: float) -> None:
        self.sleeps.append(delay)
        self.now += delay
        await asyncio.sleep(0)  # let the other tasks run; no real waiting


async def _until(predicate: Callable[[], bool], limit: int = 200_000) -> None:
    for _ in range(limit):
        if predicate():
            return
        await asyncio.sleep(0)
    raise AssertionError("never happened")


async def _settle() -> None:
    for _ in range(10):
        await asyncio.sleep(0)


def _bad_request(text: str) -> TelegramBadRequest:
    return TelegramBadRequest(method=SimpleNamespace(), message=text)  # type: ignore[arg-type]


def _retry_after(seconds: int) -> TelegramRetryAfter:
    return TelegramRetryAfter(
        method=SimpleNamespace(), message=f"Too Many Requests: retry after {seconds}", retry_after=seconds,  # type: ignore[arg-type]
    )


class Card:
    """A Telegram message whose edits replay a script (None: the edit works)."""

    def __init__(self, *script: BaseException | None) -> None:
        self.script = list(script)
        self.edits = 0

    async def edit_text(self, text: str, reply_markup: object = None) -> None:
        self.edits += 1
        outcome = self.script.pop(0) if self.script else None
        if outcome is not None:
            raise outcome


def _card_refresh(card: Card) -> Callable[[], Any]:
    async def refresh() -> bool:
        return await edit_message_for_refresh(card, "status")  # type: ignore[arg-type]

    return refresh


# ── no timer ───────────────────────────────────────────────────────────────────


def test_there_is_no_lifetime_to_configure() -> None:
    assert set(inspect.signature(LiveRefreshManager).parameters) == {"interval", "sleep"}
    assert "on_expire" not in inspect.signature(LiveRefreshManager.start).parameters


async def test_hours_of_ticks_do_not_end_the_loop() -> None:
    clock = FakeClock()
    card = Card()
    mgr = LiveRefreshManager(sleep=clock.sleep)
    mgr.start("card", refresh=_card_refresh(card), owner=7)
    await _until(lambda: clock.now >= TWO_AND_A_HALF_HOURS)
    assert mgr.active("card"), "the loop ended by itself"
    assert card.edits >= int(TWO_AND_A_HALF_HOURS / DEFAULT_INTERVAL_SECONDS) - 1
    assert set(clock.sleeps) == {DEFAULT_INTERVAL_SECONDS}, "the interval stays 3 s"
    mgr.cancel_all()
    await _settle()
    assert not mgr.active("card")


# ── it ends when the user leaves ───────────────────────────────────────────────


def _callback(user_id: int, data: str = "admin:grp:mon") -> CallbackQuery:
    return CallbackQuery(
        id="1", from_user=TgUser(id=user_id, is_bot=False, first_name="a"), chat_instance="x", data=data
    )


def _message(user_id: int, text: str = "/start") -> Message:
    return Message(
        message_id=5, date=datetime.now(timezone.utc), chat=Chat(id=user_id, type="private"),
        from_user=TgUser(id=user_id, is_bot=False, first_name="a"), text=text,
    )


@pytest.mark.parametrize("event", ["another button", "another screen (a command)"])
async def test_any_other_button_or_screen_of_the_user_stops_it(event: str) -> None:
    clock = FakeClock()
    mgr = LiveRefreshManager(sleep=clock.sleep)
    mgr.start((7, 10), refresh=_card_refresh(Card()), owner=7)
    mgr.start((8, 20), refresh=_card_refresh(Card()), owner=8)  # another superadmin's card
    await _until(lambda: clock.now >= 30)
    handled: list[str] = []

    async def handler(update: Any, data: dict[str, Any]) -> None:
        handled.append("handler")

    update = _callback(7) if event == "another button" else _message(7)
    user = update.from_user
    await LiveRefreshStopMiddleware()(handler, update, {"event_from_user": user, "services": SimpleNamespace(auto_refresh=mgr)})
    await _settle()
    assert handled == ["handler"]
    assert not mgr.active((7, 10)), "the user left the card: its loop goes on"
    assert mgr.active((8, 20)), "another user's card is not theirs to stop"
    mgr.cancel_all()


async def test_a_deleted_message_stops_it() -> None:
    clock = FakeClock()
    card = Card(None, None, _bad_request("Bad Request: message to edit not found"))
    mgr = LiveRefreshManager(sleep=clock.sleep)
    mgr.start("card", refresh=_card_refresh(card), owner=7)
    await _until(lambda: not mgr.active("card"))
    assert card.edits == 3
    clock_after = clock.now
    await _settle()
    assert clock.now == clock_after, "nothing more after the stop"


@pytest.mark.parametrize(
    "error",
    [
        _bad_request("Bad Request: message can't be edited"),
        _bad_request("Bad Request: MESSAGE_ID_INVALID"),
        TelegramForbiddenError(method=SimpleNamespace(), message="Forbidden: bot was blocked by the user"),  # type: ignore[arg-type]
    ],
    ids=["cannot be edited", "another bad request", "bot blocked"],
)
async def test_an_edit_that_fails_for_good_stops_it(error: BaseException) -> None:
    clock = FakeClock()
    card = Card(error)
    mgr = LiveRefreshManager(sleep=clock.sleep)
    mgr.start("card", refresh=_card_refresh(card), owner=7)
    await _until(lambda: not mgr.active("card"))
    assert card.edits == 1


async def test_message_is_not_modified_is_no_error() -> None:
    clock = FakeClock()
    card = Card(*[_bad_request("Bad Request: message is not modified")] * 5)
    mgr = LiveRefreshManager(sleep=clock.sleep)
    mgr.start("card", refresh=_card_refresh(card), owner=7)
    await _until(lambda: card.edits >= 8)
    assert mgr.active("card")
    mgr.cancel_all()


async def test_a_network_failure_is_skipped() -> None:
    clock = FakeClock()
    card = Card(TelegramNetworkError(method=SimpleNamespace(), message="timeout"), None)  # type: ignore[arg-type]
    mgr = LiveRefreshManager(sleep=clock.sleep)
    mgr.start("card", refresh=_card_refresh(card), owner=7)
    await _until(lambda: card.edits >= 3)
    assert mgr.active("card")
    mgr.cancel_all()


# ── flood control is waited out ────────────────────────────────────────────────


def test_retry_after_becomes_the_loops_wait() -> None:
    async def run() -> None:
        await edit_message_for_refresh(Card(_retry_after(42)), "status")  # type: ignore[arg-type]

    with pytest.raises(RefreshBackoff) as exc:
        asyncio.run(run())
    assert exc.value.seconds == pytest.approx(42.0)


async def test_retry_after_is_waited_in_full_and_the_loop_goes_on() -> None:
    clock = FakeClock()
    card = Card(None, _retry_after(1800), None, _retry_after(1), None)
    mgr = LiveRefreshManager(sleep=clock.sleep)
    mgr.start("card", refresh=_card_refresh(card), owner=7)
    await _until(lambda: card.edits >= 7)
    assert mgr.active("card"), "flood control does not end the card"
    # 3 s ticks; after the 429 the loop waited what Telegram said, in full (never less
    # than its interval), then went on at 3 s again.
    assert clock.sleeps[:6] == [3.0, 3.0, 1800.0, 3.0, 3.0, 3.0]
    mgr.cancel_all()


async def test_no_burst_of_edits_after_a_long_wait() -> None:
    clock = FakeClock()
    seen: list[float] = []

    async def refresh() -> bool:
        seen.append(clock.now)
        if len(seen) == 2:
            raise RefreshBackoff(600)
        return True

    mgr = LiveRefreshManager(sleep=clock.sleep)
    mgr.start("card", refresh=refresh, owner=7)
    await _until(lambda: len(seen) >= 6)
    mgr.cancel_all()
    gaps = [later - earlier for earlier, later in pairwise(seen)]
    assert gaps[1] == pytest.approx(600.0) and all(gap >= DEFAULT_INTERVAL_SECONDS for gap in gaps)


# ── one message, one loop ──────────────────────────────────────────────────────


async def test_opening_again_keeps_one_loop() -> None:
    clock = FakeClock()
    first, second = Card(), Card()
    mgr = LiveRefreshManager(sleep=clock.sleep)
    mgr.start("card", refresh=_card_refresh(first), owner=7)
    await _until(lambda: first.edits >= 2)
    mgr.start("card", refresh=_card_refresh(second), owner=7)
    await _settle()
    frozen = first.edits
    await _until(lambda: second.edits >= 5)
    assert first.edits == frozen, "the old loop still edits"
    assert mgr.active_keys() == ["card"]
    mgr.cancel_all()


class _Status:
    detailed = False

    async def snapshot_averaged(self) -> Any:
        return SimpleNamespace()


async def test_the_card_opened_twice_has_one_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    """Through the real handler: two opens of the server-status card on one message."""
    clock = FakeClock()
    mgr = LiveRefreshManager(sleep=clock.sleep)
    edits: list[str] = []

    async def ok(*_: Any) -> None:
        return None

    async def edit(message: Any, text: str, **_: Any) -> bool:
        edits.append(text)
        return True

    async def online() -> Any:
        return SimpleNamespace()

    monkeypatch.setattr(dash, "require_superadmin", ok)
    monkeypatch.setattr(dash, "edit_message_for_refresh", edit)
    monkeypatch.setattr(dash, "server_status_text", lambda *_: "status")
    services = SimpleNamespace(
        auto_refresh=mgr, server_status=_Status(), online_clients=SimpleNamespace(get=online),
    )
    message = SimpleNamespace(chat=SimpleNamespace(id=7), message_id=10)
    for _ in range(2):
        dash._start_server_status_auto_refresh(SimpleNamespace(from_user=SimpleNamespace(id=7), message=message), services)  # type: ignore[arg-type]
    await _until(lambda: len(edits) >= 5)
    assert mgr.active_keys() == [(7, 10)]
    before = len(edits)
    await _until(lambda: clock.now >= 30)
    # One loop: one edit per 3 s tick, not two.
    assert len(edits) - before <= int(30 / DEFAULT_INTERVAL_SECONDS) + 1
    mgr.cancel_owner(7)
    await _settle()
    assert mgr.active_keys() == []


async def test_a_lost_superadmin_role_stops_the_card(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = FakeClock()
    mgr = LiveRefreshManager(sleep=clock.sleep)

    async def denied(*_: Any) -> None:
        raise PermissionError("no")

    monkeypatch.setattr(dash, "require_superadmin", denied)
    services = SimpleNamespace(auto_refresh=mgr, server_status=_Status())
    message = SimpleNamespace(chat=SimpleNamespace(id=7), message_id=10)
    dash._start_server_status_auto_refresh(SimpleNamespace(from_user=SimpleNamespace(id=7), message=message), services)  # type: ignore[arg-type]
    await _until(lambda: not mgr.active((7, 10)))


# ── the rest of the manager ────────────────────────────────────────────────────


async def test_cancel_stops_a_loop_mid_tick() -> None:
    started, release = asyncio.Event(), asyncio.Event()

    async def refresh() -> bool:
        started.set()
        await release.wait()
        return True

    mgr = LiveRefreshManager(interval=0.0, sleep=FakeClock().sleep)
    mgr.start("k", refresh=refresh, owner=1)
    await _until(started.is_set)
    assert mgr.active("k")
    mgr.cancel("k")
    await _settle()
    assert not mgr.active("k") and mgr.cancel_owner(1) == 0


async def test_a_failed_tick_does_not_end_the_loop() -> None:
    clock = FakeClock()
    calls = 0

    async def refresh() -> bool:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("snapshot failed")
        return True

    mgr = LiveRefreshManager(sleep=clock.sleep)
    mgr.start("k", refresh=refresh)
    await _until(lambda: calls >= 3)
    assert mgr.active("k")
    mgr.cancel_all()


def test_active_false_for_unknown_key() -> None:
    assert LiveRefreshManager().active("never-started") is False


def test_default_interval_is_three_seconds() -> None:
    # A 1s cadence trips Telegram's per-message edit flood control; the panel is
    # served from a cached snapshot, so a slower 3s edit cadence stays "live" for
    # a human while staying well clear of the flood zone.
    assert DEFAULT_INTERVAL_SECONDS == pytest.approx(3.0)
    assert LiveRefreshManager()._interval == pytest.approx(3.0)


# ── shutdown (audit Z04-043) ──────────────────────────────────────────────────


async def test_shutdown_waits_for_the_loops_to_finish() -> None:
    """cancel_all only asked; shutdown also waits, so no loop edits a message while
    the bot session and the database close under it."""
    async def sleep(_seconds: float) -> None:
        await asyncio.sleep(0)

    async def refresh() -> bool:
        await asyncio.sleep(0)
        return True

    mgr = LiveRefreshManager(sleep=sleep)
    mgr.start("a", refresh=refresh, owner=1)
    mgr.start("b", refresh=refresh, owner=2)
    await _settle()
    tasks = list(mgr._tasks.values())
    assert len(tasks) == 2 and not any(task.done() for task in tasks)

    await mgr.shutdown(timeout=5)

    # Finished when shutdown returns, not merely asked to stop.
    assert all(task.done() for task in tasks)
    assert mgr.active_keys() == []


async def test_shutdown_gives_up_after_the_timeout(caplog: pytest.LogCaptureFixture) -> None:
    release = asyncio.Event()

    async def stubborn_sleep(_seconds: float) -> None:
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            await release.wait()  # ignores the first cancel, like a stuck edit

    async def refresh() -> bool:
        return True

    mgr = LiveRefreshManager(sleep=stubborn_sleep)
    mgr.start("stuck", refresh=refresh, owner=1)
    await _settle()
    tasks = list(mgr._tasks.values())

    with caplog.at_level("WARNING", logger="services.auto_refresh"):
        await mgr.shutdown(timeout=0.01)

    assert any("still running" in r.getMessage() for r in caplog.records)
    # Free what the test made.
    release.set()
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


async def test_shutdown_with_no_loop_returns_at_once() -> None:
    await LiveRefreshManager().shutdown(timeout=0)
