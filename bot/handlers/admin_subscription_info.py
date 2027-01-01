"""«🔗 All-in-One» → «💬 Поддержка и объявление» (``admin:aio:say*``): what the apps show of a subscription besides its
servers, and whether they get the address of its page (docs/subscription.md).

services/subscription_info.SubscriptionInfoService checks what is typed and writes it. Superadmin only, private chat only.
"""

from __future__ import annotations

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.bundles import require_subscription_ui
from bot.container import Services
from bot.fsm.states import SubscriptionInfoStates
from bot.guards import require_superadmin
from bot.handlers.common import answer_callback_error, answer_message_error, service_error_text
from bot.keyboards.subscription_info import SAY, info_cancel_keyboard, info_keyboard
from bot.messages import safe_callback_answer, safe_edit_message_text
from bot.private_chat import ensure_private_callback, ensure_private_message
from i18n import t
from services.errors import InvalidOperation
from services.subscription_info import ANNOUNCE_LINES, ANNOUNCE_MAX, SubscriptionInfo, SubscriptionInfoService
from utils.formatting import code, h

router = Router()


def _service(services: Services) -> SubscriptionInfoService:
    require_subscription_ui(services)
    if services.subscription_info is None:
        raise InvalidOperation("not available", key="tpl_unavailable")
    return services.subscription_info


async def _enter(callback: CallbackQuery, services: Services) -> SubscriptionInfoService | None:
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return None
    if callback.from_user is None or callback.message is None or callback.data is None:
        return None
    await require_superadmin(services, callback.from_user.id)
    return _service(services)


async def _end_typing(state: FSMContext) -> None:
    if (await state.get_state() or "").startswith(SubscriptionInfoStates.__name__):
        await state.set_state(None)


def info_text(info: SubscriptionInfo) -> str:
    return "\n".join([
        t("say_title"), "",
        t("say_support", value=h(info.support) or t("say_none")),
        t("say_announce", value=h(info.announce) or t("say_none")),
        t("say_page_on" if info.page else "say_page_off"), "",
        t("say_help"),
    ])


@router.callback_query(F.data == SAY)
async def info_menu(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        service = await _enter(callback, services)
        if service is None:
            return
        await _end_typing(state)
        await safe_callback_answer(callback)
        info = await service.get()
        await safe_edit_message_text(callback.message, info_text(info), reply_markup=info_keyboard(info))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.in_({f"{SAY}:support:off", f"{SAY}:announce:off", f"{SAY}:page:0", f"{SAY}:page:1"}))
async def info_set(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """A text taken away, or the switch of the page's address."""
    try:
        service = await _enter(callback, services)
        if service is None or callback.data is None:
            return
        await _end_typing(state)
        _, what, how = callback.data.rsplit(":", 2)
        if what == "support":
            info = await service.set_support(callback.from_user.id, None)
        elif what == "announce":
            info = await service.set_announce(callback.from_user.id, None)
        else:
            info = await service.set_page(callback.from_user.id, how == "1")
        await safe_callback_answer(callback, t("tpl_saved"))
        await safe_edit_message_text(callback.message, info_text(info), reply_markup=info_keyboard(info))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.in_({f"{SAY}:support", f"{SAY}:announce"}))
async def info_ask(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """The question; the announcement there is stands under it, to be changed and sent back."""
    try:
        service = await _enter(callback, services)
        if service is None:
            return
        if callback.data == f"{SAY}:support":
            ask, step = t("say_ask_support"), SubscriptionInfoStates.support
        else:
            now = (await service.get()).announce
            ask, step = t("say_ask_announce", max=ANNOUNCE_MAX, lines=ANNOUNCE_LINES), SubscriptionInfoStates.announce
            ask += f"\n\n{code(now)}" if now else ""
        await state.set_state(step)
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, ask, reply_markup=info_cancel_keyboard())
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.message(SubscriptionInfoStates.support)
@router.message(SubscriptionInfoStates.announce)
async def info_input(message: Message, state: FSMContext, services: Services) -> None:
    try:
        if message.from_user is None or not await ensure_private_message(message, t("admin_private_only_text")):
            return
        await require_superadmin(services, message.from_user.id)
        service, text = _service(services), message.text or ""
        try:
            if await state.get_state() == SubscriptionInfoStates.support.state:
                info = await service.set_support(message.from_user.id, text)
            else:
                info = await service.set_announce(message.from_user.id, text)
        except InvalidOperation as exc:
            await message.answer(f"{h(service_error_text(exc))}\n{t('tpl_try_again')}", reply_markup=info_cancel_keyboard())
            return
        await state.set_state(None)
        await message.answer(info_text(info), reply_markup=info_keyboard(info))
    except Exception as exc:
        await answer_message_error(message, exc)
