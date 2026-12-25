
from aiogram.enums import ChatType
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from bot.messages import safe_callback_answer
from i18n import t
from services.notices import with_ok


def _is_private_chat(message: Message | None) -> bool:
    return message is not None and message.chat.type == ChatType.PRIVATE


def ok_in_private(message: Message) -> InlineKeyboardMarkup | None:
    """«✅ Ок» for an answer that may go to a group too: it works in a private chat only."""
    return with_ok() if _is_private_chat(message) else None


async def ensure_private_message(message: Message, text: str | None = None) -> bool:
    if _is_private_chat(message):
        return True
    await message.answer(text or t("private_only_text"))
    return False


async def ensure_private_chat(callback: CallbackQuery, text: str | None = None) -> bool:
    """The chat alone: for a handler that needs only the message's ids, which a message too old
    to be read (InaccessibleMessage) has too."""
    message = callback.message
    if message is None or message.chat.type != ChatType.PRIVATE:
        await safe_callback_answer(callback, text or t("private_only_text"), show_alert=True)
        return False
    return True


async def ensure_private_callback(callback: CallbackQuery, text: str | None = None) -> bool:
    if not await ensure_private_chat(callback, text):
        return False
    if not isinstance(callback.message, Message):
        # Private chat, but the message is no longer accessible (older than 48h
        # or deleted): we can't edit it. Tell the user instead of falsely
        # claiming the action is group-only, and stop before handlers touch it.
        await safe_callback_answer(callback, t("action_stale"), show_alert=True)
        return False
    return True
