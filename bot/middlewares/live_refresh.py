"""A user who does anything else has left their live panel: its refresh loop stops.

The server-status card (bot/handlers/admin_dashboard.py) refreshes itself for as long
as it is on screen — no timer ends it (services/auto_refresh.py). "On screen" ends the
moment its user presses any button (of this message or any other) or sends anything:
this middleware stops every loop of that user BEFORE the handler runs. The card's own
buttons («Подробно», re-opening it) start a fresh loop in their handler, so the panel
they leave on screen goes on refreshing — with one loop, never two.

«✅ Ок» under a message of the bot is no exception to be listed here: its press never gets this far
(bot/middlewares/notice_ok.py).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

try:
    from typing import override
except ImportError:  # pragma: no cover - Python < 3.12
    from typing_extensions import override

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject, User


class LiveRefreshStopMiddleware(BaseMiddleware):
    """Stop the live-refresh loops of the user behind a callback or a message."""

    @override
    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if isinstance(event, (CallbackQuery, Message)):
            user = data.get("event_from_user")
            manager = getattr(data.get("services"), "auto_refresh", None)
            if isinstance(user, User) and manager is not None:
                manager.cancel_owner(user.id)
        return await handler(event, data)
