"""The routing rules as a person meets them (docs/routing.md): the switch on the card of their
subscription (``bundle:rt:*``) and the rules for a single key, as a link and a QR code
(``key:rules:*``). Whose subscription or key it is, the service checks."""

from __future__ import annotations

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery

from bot.bundles import require_subscription_ui
from bot.container import Services
from bot.handlers.common import answer_callback_error
from bot.handlers.key_bundles import show_bundle_card
from bot.keyboards.routing import key_rules_keyboard
from bot.messages import CONFIG_DOC_KIND_ROUTING, discard_config_document, safe_callback_answer, safe_edit_message_text, send_config_with_qr
from bot.private_chat import ensure_private_callback
from bot.rate_limit import RateLimiter
from i18n import t
from services.errors import InvalidOperation
from services.routing_admin import RoutingService
from services.user_texts import user_text
from utils.formatting import code

router = Router()


def _service(services: Services) -> RoutingService:
    require_subscription_ui(services)
    if services.routing is None:
        raise InvalidOperation("routing is not available", key="rt_err_not_offered")
    return services.routing


@router.callback_query(F.data.regexp(r"^bundle:rt:\d{1,9}:[01]$"))
async def person_routing(callback: CallbackQuery, services: Services, rate_limiter: RateLimiter) -> None:
    """The rules of one's own subscription, on or off."""
    if not await ensure_private_callback(callback):
        return
    if callback.from_user is None or callback.message is None or callback.data is None:
        return
    try:
        svc = _service(services)
        rate_limiter.check(callback.from_user.id, "bundle_routing", 3)
        raw_id, value = callback.data.removeprefix("bundle:rt:").split(":")
        bundle = await svc.switch_person(callback.from_user.id, int(raw_id), value == "1")
        await safe_callback_answer(callback, t("rt_person_now_on") if value == "1" else t("rt_person_now_off"), show_alert=True)
        await show_bundle_card(callback, services, rate_limiter, bundle.id)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^key:rules:\d{1,18}(:(happ|incy))?$"))
async def key_rules(callback: CallbackQuery, state: FSMContext, services: Services, rate_limiter: RateLimiter, bot: Bot) -> None:
    """«📋 Правила маршрутизации»: for which app, then its link and QR code."""
    if not await ensure_private_callback(callback):
        return
    if callback.from_user is None or callback.message is None or callback.data is None:
        return
    try:
        svc = _service(services)
        raw_id, _, client = callback.data.removeprefix("key:rules:").partition(":")
        key_id, actor = int(raw_id), callback.from_user.id
        if not client:
            await svc.key_link(actor, key_id, "happ")  # whose key it is, and that there are rules for it
            await safe_callback_answer(callback)
            await safe_edit_message_text(callback.message, user_text("rt_key_text"), reply_markup=key_rules_keyboard(key_id))
            return
        rate_limiter.check(actor, "key_rules", 3)
        link = await svc.key_link(actor, key_id, client)
        await safe_callback_answer(callback)
        app = {"happ": "Happ", "incy": "INCY"}[client]
        await safe_edit_message_text(callback.message, f"{t('rt_key_link', app=app)}\n\n{code(link)}\n\n{t('rt_key_warning')}",
                                     reply_markup=key_rules_keyboard(key_id))
        await discard_config_document(state, bot, callback.message.chat.id)
        await send_config_with_qr(callback.message, state, entity_id=key_id, qr_content=link, kind=CONFIG_DOC_KIND_ROUTING)
    except Exception as exc:
        await answer_callback_error(callback, exc)
