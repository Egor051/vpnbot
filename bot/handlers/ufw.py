"""«Подтвердить» under the UFW dead-man message (services/ufw.py).

SUPERADMIN only, in a private chat: the button is sent to the superadmins, but a
callback can be fired by anyone who can see the message (a forward into a group too), so
the handler checks both, never the keyboard.
The change's arming time travels in the callback data; the helper refuses a button
of any other change (docs/host-state.md#the-firewall-ufw).
"""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery

from bot.container import Services
from bot.guards import require_superadmin
from bot.handlers.common import answer_callback_error
from bot.messages import safe_callback_answer
from bot.private_chat import ensure_private_callback
from bot.progress import working
from bot.totp_gate import require_totp
from i18n import t
from services.ufw import CALLBACK_PREFIX, parse_callback_data
from utils.formatting import h

router = Router()
logger = logging.getLogger(__name__)


@router.callback_query(F.data.startswith(CALLBACK_PREFIX))
async def ufw_deadman_confirm(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    """Keep the armed UFW policy change: the dead-man is disarmed. Dangerous (TOTP,
    ``ufw_confirm``); unconfirmed, the dead-man rolls the change back by itself."""
    if callback.from_user is None or callback.data is None:
        return
    try:
        # Private chats only: the TOTP code the gate asks for is typed into this chat.
        if not await ensure_private_callback(callback, t("admin_private_only_text")):
            return
        await require_superadmin(services, callback.from_user.id)
        armed_at = parse_callback_data(callback.data)
        if armed_at is None or services.ufw_deadman is None:
            await safe_callback_answer(callback, t("ufw_confirm_stale"), show_alert=True)
            return
        if not await require_totp(callback, state, services, action="ufw_confirm"):
            return
        async with working(callback.message, t("ufw_confirm_title"), t("ufw_confirm_step"), reply=True) as view:
            line = await services.ufw_deadman.confirm(callback.from_user.id, armed_at)
        logger.info("UFW policy change of %d confirmed by superadmin %d: %s", armed_at, callback.from_user.id, line)
        await safe_callback_answer(callback, t("ufw_confirmed_alert"), show_alert=True)
        await view.result(t("ufw_confirmed", line=h(line)))
    except Exception as exc:
        await answer_callback_error(callback, exc)
