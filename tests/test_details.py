"""«Технические подробности» at the end of a message (bot/details.py).

The marks never reach Telegram: every text and caption passes the middleware of the bot's
session, an alert loses them and its details come as a message of their own.
"""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any, cast

import pytest
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendDocument, SendMessage
from aiogram.types import CallbackQuery

from bot.details import DetailsMiddleware, place_details, split_details
from bot.messages import cap_telegram_html, safe_callback_answer
from i18n import use_locale
from services.service_text import DETAILS_CLOSE, DETAILS_OPEN, say
from utils.formatting import h

ENGLISH = "brand new phrase <of> a helper"
GENERAL = "сервер ответил ошибкой. Её текст — в технических подробностях"
BLOCK = "<blockquote expandable><b>Технические подробности</b>\nbrand new phrase &lt;of&gt; a helper</blockquote>"


@pytest.fixture(autouse=True)
def russian() -> Iterator[None]:
    with use_locale("ru"):
        yield


async def _sent(method: Any) -> Any:
    seen: list[Any] = []

    async def make_request(_bot: Any, request: Any) -> Any:
        seen.append(request)
        return SimpleNamespace(result=True)

    await DetailsMiddleware()(cast(Any, make_request), cast(Any, None), method)
    return seen[0]


async def test_the_source_text_moves_to_the_end_of_the_message() -> None:
    text = f"❌ <b>he2</b>: {h(say(ENGLISH))}\nЧто дальше"
    for method in (SendMessage(chat_id=1, text=text), EditMessageText(chat_id=1, message_id=2, text=text)):
        assert (await _sent(method)).text == f"❌ <b>he2</b>: {GENERAL}\nЧто дальше\n\n{BLOCK}"


async def test_a_message_without_details_is_not_touched() -> None:
    method = SendMessage(chat_id=1, text="обычный текст")
    assert await _sent(method) is method


async def test_several_texts_share_one_block_and_repeat_once() -> None:
    text = f"{h(say(ENGLISH))} · {h(say(ENGLISH))} · {h(say('another new phrase'))}"
    sent = (await _sent(SendMessage(chat_id=1, text=text))).text
    assert sent.count("<blockquote") == 1 and sent.count("brand new") == 1
    assert "a helper\nanother new phrase</blockquote>" in sent


async def test_a_plain_message_has_a_plain_block() -> None:
    sent = (await _sent(SendMessage(chat_id=1, text=say(ENGLISH), parse_mode=None))).text
    assert sent == f"{GENERAL}\n\nТехнические подробности:\n{ENGLISH}"


async def test_a_caption_keeps_its_own_limit() -> None:
    caption = "о" * 700 + h(say("new phrase " * 60))
    sent = (await _sent(SendDocument(chat_id=1, document="id", caption=caption))).caption
    assert len(sent) <= 1024 and sent.endswith("</blockquote>") and DETAILS_OPEN not in sent


async def test_an_alert_loses_the_marks() -> None:
    sent = await _sent(AnswerCallbackQuery(callback_query_id="1", text=say(ENGLISH)))
    assert sent.text == GENERAL


def test_the_block_fits_the_limit_and_does_not_cut_an_entity() -> None:
    source = "phrase of a helper " + "&" * 1400 + " the cause"
    shown = place_details("т" * 3900 + h(say(source)), limit=4096)
    assert len(shown) <= 4096 and shown.endswith("the cause</blockquote>")
    body = shown.partition("</b>\n")[2].removesuffix("</blockquote>")
    assert body.startswith("…&amp;") and body.replace("&amp;", "").strip("… ") == "the cause"


def test_without_room_the_message_stays_and_the_log_has_the_text(caplog: pytest.LogCaptureFixture) -> None:
    shown = place_details("т" * 4090 + h(say(ENGLISH)), limit=4096)
    assert DETAILS_OPEN not in shown and "<blockquote" not in shown
    assert "brand new phrase" in caplog.text


def test_a_cut_text_leaves_no_marks() -> None:
    cut = say(ENGLISH)[:-5]  # a caller's own limit fell inside the details
    assert DETAILS_CLOSE not in cut
    shown = place_details(cut)
    assert DETAILS_OPEN not in shown and shown.endswith("</blockquote>")


def test_a_long_message_is_capped_with_its_details() -> None:
    shown = cap_telegram_html(f"<b>{'т' * 3000}</b>" + h(say("new phrase " * 130)))
    assert len(shown) <= 4096 and shown.count("<blockquote") == shown.count("</blockquote>") == 1


def test_split_gives_the_phrase_and_the_block() -> None:
    assert split_details(say(ENGLISH)) == (GENERAL, BLOCK)
    assert split_details("обычный текст") == ("обычный текст", "")


class _Callback:
    def __init__(self) -> None:
        self.alerts: list[str | None] = []
        self.messages: list[tuple[int, str]] = []
        self.from_user = SimpleNamespace(id=7)
        self.bot = self

    async def answer(self, text: str | None = None, **_: Any) -> None:
        self.alerts.append(text)

    async def send_message(self, chat_id: int, text: str, reply_markup: object = None) -> None:
        self.messages.append((chat_id, text))


async def test_the_details_of_an_alert_come_as_a_message() -> None:
    callback = _Callback()
    assert await safe_callback_answer(cast(CallbackQuery, callback), say(ENGLISH), show_alert=True)
    assert callback.alerts == [GENERAL] and callback.messages == [(7, BLOCK)]
    await safe_callback_answer(cast(CallbackQuery, callback), "готово")
    assert len(callback.messages) == 1
