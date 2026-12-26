"""A split-list alert whose HTML Telegram cannot parse arrives as plain text.

The alert carries list and feed names and fetch errors from outside; a stray
``<`` or ``&`` made Telegram refuse the whole message (bot/app.py
``_warp_split_alert``), so the admin never learned of the fault.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from aiogram.exceptions import TelegramBadRequest

from bot.messages import send_html_or_plain
from utils.formatting import html_to_plain_text


class _Bot:
    def __init__(self, error: str | None) -> None:
        self.error = error
        self.sent: list[tuple[int, str, dict[str, Any]]] = []

    async def send_message(self, chat_id: int, text: str, **kwargs: Any) -> None:
        if self.error is not None and "parse_mode" not in kwargs:
            raise TelegramBadRequest(method=SimpleNamespace(), message=self.error)  # type: ignore[arg-type]
        self.sent.append((chat_id, text, kwargs))


async def test_broken_html_is_sent_again_as_plain_text() -> None:
    bot = _Bot("Bad Request: can't parse entities: Unsupported start tag \"x\" at byte offset 10")
    markup = SimpleNamespace(name="keyboard")
    await send_html_or_plain(bot, 7, "<b>Feed</b> a<x>b &amp; c failed", reply_markup=markup)  # type: ignore[arg-type]
    ((chat_id, text, kwargs),) = bot.sent
    assert chat_id == 7
    assert text == "Feed ab & c failed"
    assert kwargs == {"parse_mode": None, "reply_markup": markup}


async def test_good_html_goes_out_once_as_html() -> None:
    bot = _Bot(None)
    await send_html_or_plain(bot, 7, "<b>ok</b>")  # type: ignore[arg-type]
    assert bot.sent == [(7, "<b>ok</b>", {"reply_markup": None})]


async def test_any_other_bad_request_is_raised() -> None:
    bot = _Bot("Bad Request: chat not found")
    with pytest.raises(TelegramBadRequest):
        await send_html_or_plain(bot, 7, "<b>ok</b>")  # type: ignore[arg-type]
    assert bot.sent == []


def test_plain_text_keeps_the_words() -> None:
    assert html_to_plain_text('<a href="x">link</a> &lt;tag&gt; <code>1 &amp; 2</code>') == "link <tag> 1 & 2"


def test_the_split_alerts_use_it() -> None:
    from pathlib import Path

    source = (Path(__file__).resolve().parent.parent / "bot" / "app.py").read_text(encoding="utf-8")
    alert = source[source.index("async def _warp_split_alert"):source.index("async def _warp_split_card")]
    card = source[source.index("async def _warp_split_card"):]
    card = card[: card.index("\n    async def ", 1)] if "\n    async def " in card[1:] else card[:4000]
    assert "send_html_or_plain(bot, admin_id, text, reply_markup=with_ok())" in alert
    assert "send_html_or_plain(bot, admin_id, text, reply_markup=keyboard)" in card
