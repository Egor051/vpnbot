"""A card that waits for a decision — the SSH port move, the change of the firewall — and what is
left of it once the decision is made: the result with «✅ Ок» in its place, not in a second message.

The TOTP gate (bot/totp_gate.py) puts a message of its own between the card and the action: the
button that comes back is «▶️ Продолжить» under the code prompt. So the button the gate resumes
carries the card's message id (``<data>@<id>``), the prompt goes, and the card is the one edited.
"""

from __future__ import annotations

import logging
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InaccessibleMessage, InlineKeyboardMarkup, Message

from bot.stored_message import StoredMessage
from bot.totp_gate import delete_quietly
from services.notices import with_ok

logger = logging.getLogger(__name__)

_MARK = "@"


class DecisionCard:
    """The card *callback* decides about: the message of the button or, after the code prompt and for
    a message too old to be read, the chat and message ids."""

    def __init__(self, callback: CallbackQuery, message: Message | InaccessibleMessage) -> None:
        data, _, raw = (callback.data or "").partition(_MARK)
        behind_code = raw.isascii() and raw.isdigit()
        # The button's own data: what the parsers of services/ssh_port.py and services/ufw.py read.
        self.data = data if behind_code else callback.data or ""
        self.message_id = int(raw) if behind_code else message.message_id
        # What «▶️ Продолжить» of the TOTP gate carries.
        self.resume = f"{self.data}{_MARK}{self.message_id}"
        self._prompt = message if self.message_id != message.message_id else None
        self._others = self._other_buttons(message)
        self._callback, self._chat_id = callback, message.chat.id
        self._screen = (StoredMessage(message) if self._prompt is None and not isinstance(message, InaccessibleMessage)
                        else StoredMessage(bot=callback.bot, chat_id=self._chat_id, message_id=self.message_id))

    def _other_buttons(self, message: Message | InaccessibleMessage) -> InlineKeyboardMarkup | None:
        """What is not about the decision: the same buttons stand on a screen with ways of its own."""
        markup = getattr(message, "reply_markup", None)
        if self._prompt is not None or markup is None:
            return None
        family = self.data.partition(":")[0] + ":"
        return InlineKeyboardMarkup(inline_keyboard=[
            row for row in markup.inline_keyboard if not any((b.callback_data or "").startswith(family) for b in row)])

    async def drop_prompt(self) -> None:
        """The code was right and «▶️ Продолжить» pressed: its message has nothing more to say."""
        if isinstance(self._prompt, Message):
            await delete_quietly(self._prompt)

    async def edit(self, _message: object, text: str, *, reply_markup: InlineKeyboardMarkup | None = None) -> bool:
        """bot/progress.py's edit. A card deleted meanwhile is replaced by a new message."""
        return await self._screen.edit(None, text, reply_markup=reply_markup)

    async def frame(self, text: str, reply_markup: InlineKeyboardMarkup | None = None) -> bool:
        """bot/progress.py's frame: the card in place, also behind the code prompt."""
        return await self._screen.frame(text, reply_markup)

    async def outdated(self) -> None:
        """Nothing waits for this decision any more: its buttons go, «✅ Ок» is left under the card."""
        await self.drop_prompt()
        if self._callback.bot is None:
            return
        try:
            await self._callback.bot.edit_message_reply_markup(
                chat_id=self._chat_id, message_id=self.message_id, reply_markup=with_ok(self._others))
        except TelegramBadRequest as exc:
            logger.debug("An outdated card keeps its buttons: %s", exc)
