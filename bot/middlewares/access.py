
from collections.abc import Awaitable, Callable
from typing import Any

try:
    from typing import override
except ImportError:
    from typing_extensions import override

from aiogram import BaseMiddleware
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineQuery, Message, TelegramObject

from bot.messages import safe_callback_answer
from bot.private_chat import ok_in_private
from models.access import is_blocked_user
from services.errors import NotFound
from services.user_texts import user_text
from services.users import UserService


class BlockedUserMiddleware(BaseMiddleware):
    def __init__(self, users: UserService) -> None:
        self.users = users

    @override
    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        """Block updates from blocked users before reaching the handler."""
        tg_user = data.get("event_from_user")
        if tg_user is None:
            return await handler(event, data)
        if isinstance(event, Message) and _is_start_command(event):
            return await handler(event, data)
        if isinstance(event, CallbackQuery) and _is_trial_callback(event):
            return await handler(event, data)
        try:
            user = await self.users.get_user(tg_user.id)
        except NotFound:
            return await handler(event, data)
        if not is_blocked_user(user):
            return await handler(event, data)
        await _clear_state(data)
        # Rendered in the user's active locale: the locale middleware runs ahead
        # of this gate (see bot/app.py), so user_text() resolves to their language.
        if isinstance(event, Message):
            await event.answer(user_text("blocked_message"), reply_markup=ok_in_private(event))
        elif isinstance(event, CallbackQuery):
            await safe_callback_answer(event, user_text("blocked_callback"), show_alert=True)
        elif isinstance(event, InlineQuery):
            await event.answer(results=[], cache_time=60, is_personal=True)
        return None


def _is_trial_callback(callback: CallbackQuery) -> bool:
    data = callback.data
    if data is None:
        return False
    return data == "trial:request" or data.startswith("trial:proto:")


def _is_start_command(message: Message) -> bool:
    text = message.text
    if text is None:
        return False
    stripped = text.strip()
    if not stripped:
        return False
    first = stripped.split(maxsplit=1)[0]
    command, _, _bot_username = first.partition("@")
    return command == "/start"


async def _clear_state(data: dict[str, Any]) -> None:
    state = data.get("state")
    if isinstance(state, FSMContext):
        await state.clear()
    elif state is not None and hasattr(state, "clear"):
        await state.clear()
