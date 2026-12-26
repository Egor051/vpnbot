"""«🛟 Бот-спасатель» (services/rescue.py, docs/rescue-bot.md). Superadmins only, in their private chat.

The token is typed: the message is deleted first, whatever it holds. Connecting another bot and
switching it off are dangerous actions (TOTP ``rescue_change``): the rescue bot can roll the
version back.
"""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from bot import input_prompt
from bot.container import Services
from bot.fsm.states import RescueStates
from bot.guards import require_superadmin
from bot.handlers.common import answer_callback_error, answer_message_error, service_error_text
from bot.messages import safe_callback_answer, safe_edit_message_text
from bot.private_chat import ensure_private_callback, ensure_private_message
from bot.progress import working
from bot.rescue_views import off_keyboard, prompt_keyboard, rescue_keyboard, rescue_text
from bot.servers import person
from bot.totp_gate import require_totp, still_elevated
from i18n import t
from services.errors import InvalidOperation, NotFound
from services.notices import with_ok
from services.rescue import RescueError, RescueService
from utils.formatting import h

logger = logging.getLogger(__name__)

router = Router()


def _service(services: Services) -> RescueService:
    if services.rescue is None:
        raise RescueError("no rescue service", key="rescue_err_missing")
    return services.rescue


async def _guard(callback: CallbackQuery, services: Services) -> bool:
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return False
    if callback.from_user is None or callback.message is None:
        return False
    await require_superadmin(services, callback.from_user.id)
    return True


async def _screen(services: Services, notice: str = "") -> tuple[str, InlineKeyboardMarkup]:
    service = _service(services)
    status = await service.status()
    waiting = []
    for admin in service.admin_ids:
        if admin not in status.started:
            try:
                waiting.append(person(await services.users.get_user(admin)))
            except NotFound:
                waiting.append(str(admin))
    return rescue_text(status, waiting, notice), rescue_keyboard(status)


@router.callback_query(F.data == "rsc:menu")
async def rescue_menu(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        await state.clear()
        text, markup = await _screen(services)
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "rsc:set")
async def rescue_set(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.message is not None
        if not await require_totp(callback, state, services, action="rescue_change"):
            return
        await state.set_state(RescueStates.token)
        await safe_callback_answer(callback)
        input_prompt.replaces(callback.message)
        await callback.message.answer(t("rescue_ask_token"), reply_markup=prompt_keyboard())
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.message(RescueStates.token)
async def rescue_token(message: Message, state: FSMContext, services: Services) -> None:
    raw = message.text or ""
    try:
        await message.delete()
    except Exception:
        logger.warning("Rescue bot: the message with its token could not be deleted — delete it by hand")
        input_prompt.keep(await message.answer(t("rescue_delete_by_hand"), reply_markup=with_ok()))
    try:
        if message.from_user is None or not await ensure_private_message(message, t("admin_private_only_text")):
            return
        actor = message.from_user.id
        await require_superadmin(services, actor)
        if not await still_elevated(services, actor):
            await state.clear()
            await message.answer(t("relay_reauth"), reply_markup=prompt_keyboard())
            return
        async with working(message, t("rescue_title"), t("rescue_work_connect"), reply=True) as view:
            try:
                status = await _service(services).connect(actor, raw)
            except InvalidOperation as exc:
                await view.result(h(service_error_text(exc)), prompt_keyboard())
                return
        await state.clear()
        await view.result(*await _screen(services, t("rescue_connected", bot=h(status.username))))
    except Exception as exc:
        await answer_message_error(message, exc)


@router.callback_query(F.data == "rsc:test")
async def rescue_test(callback: CallbackQuery, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        await safe_callback_answer(callback)
        async with working(callback.message, t("rescue_title"), t("rescue_work_test")):
            error = await _service(services).test(callback.from_user.id)
        text, markup = await _screen(services, t(f"rescue_test_{error or 'ok'}"))
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "rsc:start")
async def rescue_start(callback: CallbackQuery, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        await safe_callback_answer(callback)
        async with working(callback.message, t("rescue_title"), t("rescue_work_start")):
            await _service(services).start(callback.from_user.id)
        text, markup = await _screen(services)
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "rsc:off")
async def rescue_off(callback: CallbackQuery, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, t("rescue_off_ask"), reply_markup=off_keyboard())
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "rsc:off:go")
async def rescue_off_go(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        if not await require_totp(callback, state, services, action="rescue_change"):
            return
        await safe_callback_answer(callback)
        async with working(callback.message, t("rescue_title"), t("rescue_work_off")):
            await _service(services).off(callback.from_user.id)
        text, markup = await _screen(services, t("rescue_off_done"))
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)
