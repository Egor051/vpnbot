"""«Технические подробности»: the source text of an answer, at the end of its message.

``services/service_text.say`` puts a phrase of the reader's language in place of what a
helper or another program said. A text the bot could not translate goes with the phrase,
between two marks, through whatever builds the message (``t(...)``, ``h(...)``, a join).
``DetailsMiddleware`` sits on the bot's session, so every message passes it: the marked
texts leave their places and come together in one collapsed block at the end. An alert
(``callback.answer``) has no room for a block and loses them — ``split_details`` gives them
to the caller first (``answer_callback_error``).
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING, Any

from aiogram.client.session.middlewares.base import BaseRequestMiddleware
from aiogram.methods import AnswerCallbackQuery, TelegramMethod

from services.service_text import DETAILS_CLOSE, DETAILS_OPEN, DETAILS_SPLIT
from utils.formatting import h

if TYPE_CHECKING:
    from aiogram import Bot
    from aiogram.client.session.middlewares.base import NextRequestMiddlewareType
    from aiogram.methods.base import Response, TelegramType

logger = logging.getLogger(__name__)

MAX_TEXT = 4096
MAX_CAPTION = 1024
_MIN_SHOWN = 40
# An unclosed mark is a text that was cut to a length on its way.
_MARKED = re.compile(f"{DETAILS_OPEN}([^{DETAILS_OPEN}{DETAILS_CLOSE}]*)(?:{DETAILS_CLOSE}|$)")


def _take_out(text: str) -> tuple[str, str, list[str]]:
    """The message without its marked texts, the block's title, the texts (each once)."""
    title, sources = "", []
    for marked in _MARKED.findall(text):
        name, _, source = marked.partition(DETAILS_SPLIT)
        title = title or name
        if source.strip() and source not in sources:
            sources.append(source)
    return _MARKED.sub("", text).replace(DETAILS_CLOSE, ""), title, sources


def _tail(source: str, room: int, *, html: bool) -> str:
    """The end of *source* that fits (the cause of a failure is usually there), no half entity."""
    if len(source) <= room:
        return source
    cut = source[len(source) - room + 1:]
    return "…" + (re.sub(r"^[a-z0-9#]{0,8};", "", cut) if html else cut)


def _block(title: str, sources: list[str], room: int, *, html: bool) -> str:
    head, foot = (f"\n\n<blockquote expandable><b>{title}</b>\n", "</blockquote>") if html else (f"\n\n{title}:\n", "")
    room -= len(head) + len(foot)
    if not sources or room < _MIN_SHOWN:
        return ""
    return f"{head}{_tail(chr(10).join(sources), room, html=html)}{foot}"


def place_details(text: str, *, limit: int = MAX_TEXT, html: bool = True) -> str:
    """*text* with its marked texts moved into one collapsed block at the end."""
    if DETAILS_OPEN not in text:
        return text
    clean, title, sources = _take_out(text)
    block = _block(title, sources, limit - len(clean), html=html)
    if sources and not block:
        logger.warning("No room for the technical details of a message: %s", " | ".join(sources)[:1000])
    return clean + block


def split_details(text: str) -> tuple[str, str]:
    """A plain (not escaped) *text* as the phrase alone and the block for a message of its own ("" — none)."""
    clean, title, sources = _take_out(text)
    return clean, _block(title, [h(s) for s in sources], MAX_TEXT, html=True).lstrip()


class DetailsMiddleware(BaseRequestMiddleware):
    async def __call__(
        self,
        make_request: NextRequestMiddlewareType[TelegramType],
        bot: Bot,
        method: TelegramMethod[TelegramType],
    ) -> Response[TelegramType]:
        changes: dict[str, Any] = {}
        # parse_mode is an explicit None for a plain text, and the bot's default (HTML) otherwise.
        html = getattr(method, "parse_mode", None) is not None
        for name, limit in (("text", MAX_TEXT), ("caption", MAX_CAPTION)):
            value = getattr(method, name, None)
            if isinstance(value, str) and DETAILS_OPEN in value:
                changes[name] = _take_out(value)[0] if isinstance(method, AnswerCallbackQuery) else place_details(
                    value, limit=limit, html=html)
        return await make_request(bot, method.model_copy(update=changes) if changes else method)
