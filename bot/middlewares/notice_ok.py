"""«✅ Ок» (services/notices.py): the message it stands under goes away, and nothing else happens.

An outer middleware of the callbacks right after the language one, not a handler. A handler runs
behind the whole chain of bot/app.py, and every link of it would do something to a press that only
closes a message: the maintenance banner instead of the closing, an alert for a blocked user, a
stopped live panel, a deleted config. The dialog in progress is not touched for the same reason.

No role and no TOTP: only the message the button stands under is deleted, in a private chat.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

try:
    from typing import override
except ImportError:  # pragma: no cover - Python < 3.12
    from typing_extensions import override

from aiogram import BaseMiddleware, Bot
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramAPIError
from aiogram.types import CallbackQuery, TelegramObject

from bot.messages import safe_callback_answer
from i18n import t
from services.notices import OK_CALLBACKS

logger = logging.getLogger(__name__)

# The message is not there any more (a second press, deleted by hand), or already says it was read.
_NOTHING_TO_DO = ("message to delete not found", "message to edit not found", "message_id_invalid", "message is not modified")


class NoticeOkMiddleware(BaseMiddleware):
    @override
    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if not isinstance(event, CallbackQuery) or event.data not in OK_CALLBACKS:
            return await handler(event, data)
        await _close(event, data["bot"])
        return None


async def _close(callback: CallbackQuery, bot: Bot) -> None:
    # An InaccessibleMessage — Telegram's stand-in for an old one — has both ids too.
    message = callback.message
    if message is not None and message.chat.type != ChatType.PRIVATE:
        await safe_callback_answer(callback, t("private_only_text"), show_alert=True)
    elif message is not None and await put_away(bot, message.chat.id, message.message_id):
        await safe_callback_answer(callback)
    else:
        await safe_callback_answer(callback, t("notice_delete_by_hand"), show_alert=True)


async def put_away(bot: Bot, chat_id: int, message_id: int) -> bool:
    """Delete the message; what Telegram does not let a bot delete (older than 48 hours) becomes
    «✅ Прочитано», and what has no text to replace (a photo) loses its buttons. False: nothing worked."""
    attempts: tuple[Callable[[], Awaitable[Any]], ...] = (
        lambda: bot.delete_message(chat_id=chat_id, message_id=message_id),
        lambda: bot.edit_message_text(t("notice_read"), chat_id=chat_id, message_id=message_id, reply_markup=None),
        lambda: bot.edit_message_reply_markup(chat_id=chat_id, message_id=message_id, reply_markup=None),
    )
    for attempt in attempts:
        try:
            await attempt()
            return True
        except TelegramAPIError as exc:
            if any(said in str(exc).lower() for said in _NOTHING_TO_DO):
                return True
            logger.debug("A read notice (chat %d, message %d): %s", chat_id, message_id, exc)
    return False
