"""A refusal that comes after the callback had its answer is still seen (docs/packages.md).

Telegram shows only a callback's first answer: «запускается…» was it, and the reason of the
refusal that followed went to nobody (2026-12-23, the packages of two relays).

* ``answer_callback_error`` — an alert, and a message when the callback was answered or is too
  old for one; ``show_callback_error`` — the reason in the place of «запускается…».
* The handlers that answer, say they start and then call what can refuse: each ends with the
  reason on the screen.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from aiogram.exceptions import TelegramBadRequest
from test_admin_fallback_ui import FakeCallback, _fsm, _private_chat, _services  # noqa: F401 — _private_chat: autouse
from test_fallback_mode import HUB, Fallback

from bot.handlers import admin_fallback
from bot.handlers.common import answer_callback_error, service_error_text, show_callback_error
from bot.keyboards.common import back_to_menu
from bot.messages import callback_answered, safe_callback_answer
from i18n import t
from services.errors import AccessDenied, InvalidOperation

pytestmark = pytest.mark.timeout(30)
REFUSED = InvalidOperation("обновление пакетов relay уже идёт", key="packages_relay_busy", params={"name": "ru<1>"})


class Message:
    def __init__(self) -> None:
        self.answers: list[str] = []
        self.edits: list[tuple[str, Any]] = []

    async def answer(self, text: str, **_: Any) -> None:
        self.answers.append(text)

    async def edit_text(self, text: str, reply_markup: Any = None, **_: Any) -> None:
        self.edits.append((text, reply_markup))


class Callback:
    def __init__(self, *, stale: bool = False) -> None:
        self.stale = stale
        self.message = Message()
        self.alerts: list[tuple[str | None, bool | None]] = []

    async def answer(self, text: str | None = None, show_alert: bool | None = None, **_: Any) -> None:
        if self.stale:
            raise TelegramBadRequest(method=SimpleNamespace(), message="Bad Request: query is too old")  # type: ignore[arg-type]
        self.alerts.append((text, show_alert))


async def test_a_refusal_is_an_alert_while_the_callback_waits() -> None:
    callback = Callback()
    await answer_callback_error(callback, REFUSED)  # type: ignore[arg-type]
    assert callback.alerts == [(service_error_text(REFUSED), True)] and callback.message.answers == []


async def test_a_refusal_after_the_answer_is_a_message() -> None:
    callback = Callback()
    await safe_callback_answer(callback, "Выполняю…")  # type: ignore[arg-type]
    assert callback_answered(callback) and not callback_answered(Callback())  # type: ignore[arg-type]
    await answer_callback_error(callback, REFUSED)  # type: ignore[arg-type]
    assert len(callback.alerts) == 1, "a second answer is seen by nobody"
    (text,) = callback.message.answers
    assert "ru&lt;1&gt;" in text


async def test_a_refusal_of_an_old_callback_is_a_message() -> None:
    callback = Callback(stale=True)
    await answer_callback_error(callback, AccessDenied("нет доступа"))  # type: ignore[arg-type]
    assert len(callback.message.answers) == 1


async def test_the_reason_takes_the_place_of_starting() -> None:
    callback = Callback()
    await show_callback_error(callback, REFUSED, back_to_menu())  # type: ignore[arg-type]
    ((text, markup),) = callback.message.edits
    assert text.startswith("❌ ") and "ru&lt;1&gt;" in text and markup is not None


# ── the handlers ─────────────────────────────────────────────────────────────
@pytest.fixture
async def world(tmp_path: Any) -> Any:
    fallback = await Fallback(tmp_path).start()
    yield fallback
    await fallback.close()


@pytest.mark.parametrize("data", ["admin:fb:setup:origin:{id}", "admin:fb:hub:{id}:sug"])
async def test_assigning_the_hub_that_breaks_never_hangs(world: Fallback, monkeypatch: pytest.MonkeyPatch, data: str) -> None:
    relay = await world.relay("he1", ssh=HUB)
    services = _services(world)

    async def broken(*_: Any) -> None:
        raise RuntimeError("the agent went away")

    monkeypatch.setattr(world.service, "assign_hub", broken)
    callback = FakeCallback(data.format(id=relay.id))
    handler = admin_fallback.fallback_setup_origin if "setup" in data else admin_fallback.fallback_hub_suggested
    await handler(callback, _fsm(), services)  # type: ignore[arg-type]
    texts = [text for text, _ in callback.message.edits]
    assert texts[0] == t("fb_hub_assigning") and texts[-1].startswith("❌ ")
