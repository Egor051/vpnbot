"""«🌐 Смена домена» — the wizard's screen of the server's domain (docs/domain-change.md).

SUPERADMIN only. The screen reads the certificate's names, XRAY_SNI / HYSTERIA2_SNI and, during
a grace, the migration counter (services/domain_change.py). Every change is a run of the
wizard's ``domain`` mode — a plan with the diff, then «✅ Применить», both behind TOTP:

  «Добавить новый домен»         TOTP, then the new domain typed: the run of ``stage=add`` —
                                  the grace starts when it succeeds (both names work)
  «📣 Разослать «обновите ключ»»  during the grace: the owners of standalone keys issued
                                  before it (their links carry the old SNI)
  «🏁 Завершить»                  a SEPARATE confirmation first, with the counter (who still
                                  comes with the old name), then TOTP and the run of
                                  ``stage=finish`` — the old names go
"""

from __future__ import annotations

import asyncio
import logging
from typing import cast

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from bot.container import Services
from bot.domain_views import (
    cancel_keyboard,
    finish_confirm_keyboard,
    finish_confirm_text,
    new_domain_prompt,
    notify_confirm_keyboard,
    notify_confirm_text,
    screen_keyboard,
    screen_text,
)
from bot.fsm.states import DomainStates
from bot.guards import require_superadmin
from bot.handlers.common import answer_callback_error, answer_message_error, service_error_text
from bot.messages import safe_callback_answer, safe_edit_message_text
from bot.private_chat import ensure_private_callback, ensure_private_message
from bot.totp_gate import require_totp, still_elevated
from bot.wizard_views import mode_title, run_view
from i18n import t
from services.domain_change import DomainChangeService
from services.errors import InvalidOperation, ServiceError
from services.ip_change import NoticeResult
from services.notices import with_ok
from services.relay_pairing import valid_dns_name
from services.wizard import WizardService
from utils.formatting import code, h

router = Router()
logger = logging.getLogger(__name__)
_SENDING: set[asyncio.Task[None]] = set()


def _service(services: Services) -> DomainChangeService:
    service = getattr(services, "domain_change", None)
    if service is None:
        raise ServiceError("смена домена не подключена", key="dom_unavailable")
    return cast(DomainChangeService, service)


def _wizard(services: Services) -> WizardService:
    if services.wizard is None:
        raise ServiceError("мастер не подключён", key="wizard_unavailable")
    return services.wizard


async def _guard(callback: CallbackQuery, services: Services) -> bool:
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return False
    if callback.from_user is None or callback.message is None or callback.data is None:
        return False
    await require_superadmin(services, callback.from_user.id)
    return True


async def domain_view(services: Services, actor: int, notice: str | None = None) -> tuple[str, InlineKeyboardMarkup]:
    overview = await _service(services).overview(actor)
    return screen_text(overview, notice), screen_keyboard(overview)


async def _already_running(callback: CallbackQuery, wizard: WizardService) -> bool:
    active = await wizard.active()
    if active is None:
        return False
    await safe_callback_answer(
        callback, t("wizard_already_running", id=active.id, mode=mode_title(active.mode)), show_alert=True
    )
    return True


@router.callback_query(F.data == "dom:menu")
async def domain_menu(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None
        # Answer first (Z06-017): the overview refreshes the old-domain counters,
        # which can take longer than Telegram waits for the answer.
        await safe_callback_answer(callback)
        await state.clear()
        text, markup = await domain_view(services, callback.from_user.id)
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def _start(message: Message, actor: int, services: Services, stage: str, new: str | None = None) -> None:
    """The run's plan on *message* (the caller checked TOTP and that nothing runs)."""
    wizard = _wizard(services)
    async with wizard.exclusive():
        busy = await wizard.active()
        if busy is not None:
            await safe_edit_message_text(message, t("wizard_already_running", id=busy.id, mode=h(mode_title(busy.mode))),
                                         reply_markup=cancel_keyboard())
            return
        run = await _service(services).start(actor, stage, new, chat_id=message.chat.id, message_id=message.message_id)
        text, markup = run_view(run, await wizard.snapshot(run.id))
        await safe_edit_message_text(message, text, reply_markup=markup)


@router.callback_query(F.data == "dom:new")
async def domain_new(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«Добавить новый домен»: TOTP, then the domain typed."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None
        if await _already_running(callback, _wizard(services)):
            return
        if not await require_totp(callback, state, services, action="wizard_domain"):
            return
        overview = await _service(services).overview(callback.from_user.id, refresh=False)
        await state.set_state(DomainStates.new_domain)
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, new_domain_prompt(overview), reply_markup=cancel_keyboard())
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.message(DomainStates.new_domain)
async def domain_new_input(message: Message, state: FSMContext, services: Services) -> None:
    try:
        if message.from_user is None:
            return
        if not await ensure_private_message(message, t("admin_private_only_text")):
            return
        await require_superadmin(services, message.from_user.id)
        if not await still_elevated(services, message.from_user.id):
            await state.clear()
            await message.answer(t("relay_reauth"), reply_markup=cancel_keyboard())
            return
        value = (message.text or "").strip().lower().rstrip(".")
        if not valid_dns_name(value):
            await message.answer(t("dom_err_bad_name", value=h(value[:80])), reply_markup=cancel_keyboard())
            return
        await state.clear()
        holder = await message.answer(t("dom_starting", new=code(value)))
        try:
            await _start(holder, message.from_user.id, services, "add", value)
        except InvalidOperation as exc:
            await safe_edit_message_text(holder, h(service_error_text(exc)), reply_markup=cancel_keyboard())
    except Exception as exc:
        await answer_message_error(message, exc)


@router.callback_query(F.data == "dom:finish")
async def domain_finish(callback: CallbackQuery, services: Services) -> None:
    """«🏁 Завершить»: the separate confirmation — the counter and what goes."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None
        service = _service(services)
        # Answer first (Z06-017): whether a grace runs is one database read; the
        # overview behind the confirmation refreshes the counters, which is slow.
        if await service.state() is None:
            await safe_callback_answer(callback, t("dom_err_no_grace"), show_alert=True)
            return
        await safe_callback_answer(callback)
        overview = await service.overview(callback.from_user.id)
        if overview.state is None:
            # Finished in between: the screen says so, the answer is spent.
            text, markup = await domain_view(services, callback.from_user.id, notice=t("dom_err_no_grace"))
            await safe_edit_message_text(callback.message, text, reply_markup=markup)
            return
        await safe_edit_message_text(callback.message, finish_confirm_text(overview), reply_markup=finish_confirm_keyboard())
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "dom:finish:go")
async def domain_finish_go(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«✅ Да, завершить» (TOTP): the run of ``stage=finish`` — its plan first."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.message is not None
        if await _already_running(callback, _wizard(services)):
            return
        if not await require_totp(callback, state, services, action="domain_finish"):
            return
        await safe_callback_answer(callback)
        await _start(cast(Message, callback.message), callback.from_user.id, services, "finish")
    except Exception as exc:
        await answer_callback_error(callback, exc)


def _send_in_background(bot: Bot, chat_id: int, service: DomainChangeService, actor: int) -> None:
    async def run() -> None:
        try:
            result: NoticeResult = await service.send_notice(actor)
            await bot.send_message(chat_id, t("ipc_notice_sent", owners=result.owners, keys=result.keys, sent=result.sent,
                                              failed=result.failed), reply_markup=with_ok())
        except Exception as exc:
            logger.warning("Domain notice failed (%s: %s)", type(exc).__name__, exc)
            try:
                # A refusal in its own words; never raised out of the task (the admin may be
                # unreachable too).
                await bot.send_message(chat_id, t("ipc_notice_failed", error=h(service_error_text(exc))), reply_markup=with_ok())
            except Exception as again:
                logger.warning("Domain notice failure not reported (%s)", type(again).__name__)

    task = asyncio.create_task(run())
    _SENDING.add(task)
    task.add_done_callback(_SENDING.discard)


@router.callback_query(F.data == "dom:notify")
async def domain_notify(callback: CallbackQuery, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None
        overview = await _service(services).overview(callback.from_user.id, refresh=False)
        counter = overview.counter
        if counter is None or not counter.keys_old:
            await safe_callback_answer(callback, t("ipc_notice_none"), show_alert=True)
            return
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, notify_confirm_text(counter.owners_old, counter.keys_old),
                                     reply_markup=notify_confirm_keyboard())
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "dom:notify:go")
async def domain_notify_go(callback: CallbackQuery, state: FSMContext, services: Services, bot: Bot) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.message is not None
        if not await require_totp(callback, state, services, action="domain_notice"):
            return
        service = _service(services)
        if await service.notice_spec(callback.from_user.id) is None:
            await safe_callback_answer(callback, t("dom_err_no_grace"), show_alert=True)
            return
        _send_in_background(bot, callback.message.chat.id, service, callback.from_user.id)
        text, markup = await domain_view(services, callback.from_user.id, t("ipc_notice_sending"))
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)
