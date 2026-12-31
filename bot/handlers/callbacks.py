
from aiogram import Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup

from bot.bundles import require_subscription_ui
from bot.container import Services
from bot.handlers.admin import group_view_for_actor, staff_panel_view, user_card_view, users_list_view
from bot.handlers.common import parse_int_callback
from bot.handlers.key_bundles import bundle_card_view
from bot.handlers.keys import create_key_menu_view, key_card_view
from bot.keyboards.common import back_to_menu
from bot.messages import safe_callback_answer, safe_edit_message_text
from bot.private_chat import ensure_private_callback
from bot.rate_limit import RateLimiter
from i18n import t

router = Router()


async def admin_cancel_view(
    services: Services | None, user_id: int | None, target: str
) -> tuple[str, InlineKeyboardMarkup] | None:
    """The screen an admin «Отмена» returns to, or None if *target* is not an admin one.

    ``admin:panel`` is the panel of the actor's role, ``admin:grp:<g>`` a section
    of it, ``admin:user:<id>`` a user's card and ``admin:users`` the user list —
    each wizard stores the screen it was started from. Every one of them checks
    the role again: FSM data is not proof of it.
    """
    if services is None or user_id is None:
        return None
    if target == "admin:panel":
        return await staff_panel_view(services, user_id)
    if target.startswith("admin:grp:"):
        return await group_view_for_actor(services, user_id, target.rsplit(":", 1)[-1])
    if target.startswith("admin:user:"):
        target_id = parse_int_callback(target.rsplit(":", 1)[-1])
        if target_id is None:
            return None
        return await user_card_view(services, user_id, target_id)
    if target == "admin:users":
        return await users_list_view(services, user_id, 0)
    return None


@router.callback_query(lambda callback: callback.data == "cancel")
async def cancel_callback(
    callback: CallbackQuery,
    state: FSMContext,
    rate_limiter: RateLimiter,
    services: Services | None = None,
) -> None:
    """Cancel the current FSM flow and return the user to the relevant screen."""
    if not await ensure_private_callback(callback):
        return
    data = await state.get_data()
    cancel_target = data.get("cancel_target", "menu:main")
    await state.clear()
    await safe_callback_answer(callback, t("cancel_done"))
    if callback.message is None:
        return
    if cancel_target.startswith("admin:"):
        try:
            view = await admin_cancel_view(
                services, callback.from_user.id if callback.from_user else None, cancel_target
            )
        except Exception:
            view = None
        if view is None:
            await safe_edit_message_text(callback.message, t("cancel_done"), reply_markup=back_to_menu())
        else:
            await safe_edit_message_text(callback.message, view[0], reply_markup=view[1])
    elif cancel_target == "keys:create" and services is not None:
        # The very same screen «Создать ключ» renders, built from availability read
        # now — so cancelling out of the wizard never brings back a protocol that
        # was switched off (this branch used to show Xray/AWG unconditionally).
        text, markup = await create_key_menu_view(
            services, user_id=callback.from_user.id if callback.from_user else None
        )
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    elif cancel_target and cancel_target.startswith(("bundle:open:", "key:open:")):
        # The card the wizard was started from: the very one its button opens.
        try:
            if services is None:
                raise ValueError
            actor, target_id = callback.from_user.id, int(cancel_target.rsplit(":", 1)[-1])
            if cancel_target.startswith("bundle:"):
                require_subscription_ui(services)
                text, markup = await bundle_card_view(services, rate_limiter, actor, target_id, screen=callback.message)
            else:
                key = await services.vpn_keys.get_for_actor(actor, target_id)
                text, markup = await key_card_view(services, rate_limiter, actor, key, screen=callback.message)
            await safe_edit_message_text(callback.message, text, reply_markup=markup)
        except Exception:
            await safe_edit_message_text(callback.message, t("cancel_done"), reply_markup=back_to_menu())
    else:
        await safe_edit_message_text(callback.message, t("cancel_done"), reply_markup=back_to_menu())


@router.callback_query()
async def unknown_callback(callback: CallbackQuery) -> None:
    """Reject any unrecognized callback as stale."""
    if not await ensure_private_callback(callback):
        return
    await safe_callback_answer(callback, t("action_stale"), show_alert=True)
