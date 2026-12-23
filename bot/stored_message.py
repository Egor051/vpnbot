"""Where a long run is shown: the handler's own message or, after the bot's restart, the chat
and message ids the run stored (services/tracked_ops.py)."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InaccessibleMessage, InlineKeyboardMarkup, Message

from bot import messages

logger = logging.getLogger(__name__)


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

    async def _edit_own(self, text: str, reply_markup: InlineKeyboardMarkup | None) -> bool:
        return await messages.safe_edit_message_text(self.message, text, reply_markup=reply_markup)

    async def edit(self, _message: object, text: str, *, reply_markup: InlineKeyboardMarkup | None = None) -> bool:
        """bot/progress.py's edit (its message argument is not needed: this object knows it)."""
        if self.bot is None:
            return await self._edit_own(text, reply_markup)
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
