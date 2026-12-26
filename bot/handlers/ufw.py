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
from bot.decision_card import DecisionCard
from bot.guards import require_superadmin
from bot.handlers.common import answer_callback_error
from bot.messages import safe_callback_answer
from bot.private_chat import ensure_private_chat
from bot.progress import working
from bot.totp_gate import require_totp
from i18n import t
from services.notices import with_ok
from services.ufw import CALLBACK_PREFIX, parse_callback_data
from utils.formatting import h

router = Router()
logger = logging.getLogger(__name__)


@router.callback_query(F.data.startswith(CALLBACK_PREFIX))
async def ufw_deadman_confirm(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    """Keep the armed UFW policy change: the dead-man is disarmed. Dangerous (TOTP,
    ``ufw_confirm``); unconfirmed, the dead-man rolls the change back by itself. The card
    becomes the result; one that nothing waits for any more is left with «✅ Ок»."""
    if callback.from_user is None or callback.data is None:
        return
    try:
        # Private chats only: the TOTP code the gate asks for is typed into this chat.
        if not await ensure_private_chat(callback, t("admin_private_only_text")) or callback.message is None:
            return
        await require_superadmin(services, callback.from_user.id)
        card = DecisionCard(callback, callback.message)
        armed_at = parse_callback_data(card.data)
        if armed_at is None or services.ufw_deadman is None or await services.ufw_deadman.outdated(armed_at):
            await safe_callback_answer(callback, t("ufw_confirm_stale"), show_alert=True)
            await card.outdated()
            return
        if not await require_totp(callback, state, services, action="ufw_confirm", resume=card.resume):
            return
        await card.drop_prompt()
        async with working(callback.message, t("ufw_confirm_title"), t("ufw_confirm_step"), beside=True):
            line = await services.ufw_deadman.confirm(callback.from_user.id, armed_at)
        logger.info("UFW policy change of %d confirmed by superadmin %d: %s", armed_at, callback.from_user.id, line)
        await safe_callback_answer(callback, t("ufw_confirmed_alert"), show_alert=True)
        await card.edit(None, t("ufw_confirmed", line=h(line)), reply_markup=with_ok())
    except Exception as exc:
        await answer_callback_error(callback, exc)
