"""Where a long run is shown: the handler's own message or, after the bot's restart, the chat
and message ids the run stored (services/tracked_ops.py)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.types import InaccessibleMessage, InlineKeyboardMarkup, Message

from bot import messages

logger = logging.getLogger(__name__)
# The result of a run waits this long at most for Telegram's flood control.
MAX_RETRY_AFTER_SECONDS = 60.0


class StoredMessage:
    """Edited through the handler's message while there is one, by ids otherwise. A stored
    message that can no longer be edited is replaced by a new one, and the stored run
    follows it (:attr:`on_move`)."""

    def __init__(self, message: Message | InaccessibleMessage | None = None, *, bot: Any = None, chat_id: int | None = None,
                 message_id: int | None = None) -> None:
        self.message = message
        self.bot = bot
        chat = getattr(message, "chat", None)
        self.chat_id = chat_id if chat_id is not None else getattr(chat, "id", None)
        self.message_id = message_id if message_id is not None else getattr(message, "message_id", None)
        # Called once a new message replaced the old one (the stored op follows it).
        self.on_move: Callable[[], Awaitable[None]] | None = None

    async def frame(self, text: str, reply_markup: InlineKeyboardMarkup | None = None) -> bool:
        """bot/progress.py's frame: an edit in place, never a new message (False: it is gone)."""
        if self.bot is None:
            return await messages.edit_message_for_refresh(self.message, text, reply_markup=reply_markup)
        if self.chat_id is None or self.message_id is None:
            return False
        return await messages.edit_by_id_for_refresh(self.bot, self.chat_id, self.message_id, text, reply_markup=reply_markup)

    async def _edit_own(self, text: str, reply_markup: InlineKeyboardMarkup | None) -> bool:
        return await messages.safe_edit_message_text(self.message, text, reply_markup=reply_markup)

    async def edit(self, _message: object, text: str, *, reply_markup: InlineKeyboardMarkup | None = None) -> bool:
        """bot/progress.py's edit (its message argument is not needed: this object knows it)."""
        if self.bot is None:
            return await self._edit_own(text, reply_markup)
        try:
            return await self._edit_by_id(text, reply_markup)
        except TelegramRetryAfter as exc:
            await asyncio.sleep(min(exc.retry_after, MAX_RETRY_AFTER_SECONDS))
            return await self._edit_by_id(text, reply_markup)

    async def _edit_by_id(self, text: str, reply_markup: InlineKeyboardMarkup | None) -> bool:
        text = messages.cap_telegram_html(text)
        if self.chat_id is None:
            return False
        if self.message_id is not None:
            try:
                await self.bot.edit_message_text(text, chat_id=self.chat_id, message_id=self.message_id,
                                                 reply_markup=reply_markup)
                return True
            except TelegramBadRequest as exc:
                if "message is not modified" in str(exc).lower():
                    return True
                logger.info("a long run's message is not editable (%s) — sending a new one", exc)
        sent = await self.bot.send_message(self.chat_id, text, reply_markup=reply_markup)
        self.message_id = getattr(sent, "message_id", None)
        if self.on_move is not None:
            await self.on_move()
        return True
