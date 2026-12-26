"""«⚠️ Что разошлось» — the choices under an update a check stopped (docs/drift.md).

SUPERADMIN only. The screen itself is the update's report (bot/wizard_views.py «final_text»):

  drf:fix:<run>:<hash>   the PLAN of «🔧 Привести» for one finding (nothing changes; «✅ Применить»
                         under it is wiz:ok with its TOTP)
  drf:keep:<run>         what «➡️ Оставить как есть и обновить» leaves — one confirmation
  drf:kgo:<run>          … and the update that leaves it (TOTP)
  drf:ssh:<run>:<1|0>    the owner's word: SSH works / put the settings back
  drf:hc:<digest>        the plan for a row of the host check's alert
  drf:hcl                the host check's whole list as a file
"""

from __future__ import annotations

from typing import cast

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import BufferedInputFile, CallbackQuery, Message

from bot.container import Services
from bot.drift_views import keep_keyboard, keep_text
from bot.guards import require_superadmin
from bot.handlers.common import answer_callback_error, service_error_text
from bot.messages import safe_callback_answer, safe_edit_message_text
from bot.private_chat import ensure_private_callback
from bot.totp_gate import Resume, register_resume, require_totp_in_place
from bot.wizard_views import mode_title, run_view
from i18n import t
from models.dto import WizardRun
from services.drift import DriftService
from services.errors import ServiceError
from services.host_check import report_document
from services.notices import with_ok
from services.wizard import WizardService
from utils.display_time import when
from utils.formatting import h

router = Router()


def _service(services: Services) -> DriftService:
    if services.drift is None:
        raise ServiceError("мастер не подключён", key="wizard_unavailable")
    return services.drift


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


async def _already_running(callback: CallbackQuery, wizard: WizardService) -> bool:
    active = await wizard.active()
    if active is None:
        return False
    await safe_callback_answer(callback, t("wizard_already_running", id=active.id, mode=mode_title(active.mode)), show_alert=True)
    return True


async def _show(message: Message, services: Services, run: WizardRun) -> None:
    text, markup = run_view(run, await _wizard(services).snapshot(run.id))
    await safe_edit_message_text(message, text, reply_markup=markup)


@router.callback_query(F.data.regexp(r"^drf:fix:\d{1,10}:[0-9a-f]{16}$"))
async def drift_fix(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«🔧 Привести»: the plan. Nothing changes before its «✅ Применить»."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None
        _, _, run_id, digest = callback.data.split(":")
        wizard = _wizard(services)
        if await _already_running(callback, wizard):
            return
        await state.clear()
        message = cast(Message, callback.message)
        async with wizard.exclusive():
            run = await _service(services).fix(callback.from_user.id, int(run_id), digest,
                                               chat_id=message.chat.id, message_id=message.message_id)
            await safe_callback_answer(callback, t("wizard_started", id=run.id))
            await _show(message, services, run)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^drf:keep:\d{1,10}$"))
async def drift_keep(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None
        await state.clear()
        stopped = await _service(services).stopped(int(callback.data.rsplit(":", 1)[-1]))
        if stopped.accept is None:
            await safe_callback_answer(callback, t("drift_cannot_keep"), show_alert=True)
            return
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, keep_text(stopped.run, stopped.stops), reply_markup=keep_keyboard(stopped.run.id))
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def _keep(message: Message, user_id: int, services: Services, run_id: int) -> bool:
    """The update that leaves the findings, rendered on *message*; False: another run is active."""
    wizard = _wizard(services)
    async with wizard.exclusive():
        if await wizard.active() is not None:
            return False
        run = await _service(services).keep(user_id, run_id, chat_id=message.chat.id, message_id=message.message_id)
        await _show(message, services, run)
        return True


@router.callback_query(F.data.regexp(r"^drf:kgo:\d{1,10}$"))
async def drift_keep_go(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None
        run_id = int(callback.data.rsplit(":", 1)[-1])
        if await _already_running(callback, _wizard(services)):
            return
        stopped = await _service(services).stopped(run_id)
        if not await require_totp_in_place(
            callback, state, services, action="drift_keep", screen=keep_text(stopped.run, stopped.stops, needs_code=True),
            resume=f"drf:kgo:{run_id}", back=f"wiz:run:{run_id}", edit=safe_edit_message_text,
        ):
            return
        if not await _keep(cast(Message, callback.message), callback.from_user.id, services, run_id):
            await _already_running(callback, _wizard(services))
            return
        await safe_callback_answer(callback)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@register_resume(r"drf:kgo:\d{1,10}")
async def drift_keep_resume(resume: Resume) -> None:
    """A correct TOTP code on the confirmation: the update starts here."""
    try:
        await require_superadmin(resume.services, resume.user.id)
        if not await _keep(resume.message, resume.user.id, resume.services, int(resume.data.rsplit(":", 1)[-1])):
            active = await _wizard(resume.services).active()
            await safe_edit_message_text(
                resume.message,
                t("wizard_already_running", id=active.id if active else "?", mode=mode_title(active.mode) if active else "?"),
                reply_markup=with_ok(),
            )
    except ServiceError as exc:
        await safe_edit_message_text(resume.message, h(service_error_text(exc)), reply_markup=with_ok())


@router.callback_query(F.data.regexp(r"^drf:ssh:\d{1,10}:[01]$"))
async def drift_ssh_answer(callback: CallbackQuery, services: Services) -> None:
    """«✅ SSH работает» / «↩️ Вернуть как было»: the run's message goes on by itself."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None
        _, _, run_id, ok = callback.data.split(":")
        taken = await _service(services).answer_ssh(callback.from_user.id, int(run_id), ok == "1")
        await safe_callback_answer(callback, t("drift_ssh_answered" if taken else "drift_ssh_late"), show_alert=not taken)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^drf:hc:[0-9a-f]{16}$"))
async def drift_host_fix(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«🔧 Привести» under the host check's alert: the plan, in a message of its own."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None
        wizard = _wizard(services)
        if await _already_running(callback, wizard):
            return
        await state.clear()
        message = cast(Message, callback.message)
        async with wizard.exclusive():
            run = await _service(services).fix_host(callback.from_user.id, callback.data.rsplit(":", 1)[-1],
                                                    chat_id=message.chat.id, message_id=message.message_id)
            await safe_callback_answer(callback, t("wizard_started", id=run.id))
            await _show(message, services, run)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "drf:hcl")
async def drift_host_list(callback: CallbackQuery, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        report = await _service(services).host_report()
        text = report_document(report) if report is not None else ""
        if report is None or not text:
            await safe_callback_answer(callback, t("drift_host_list_none"), show_alert=True)
            return
        await safe_callback_answer(callback)
        await cast(Message, callback.message).answer_document(
            BufferedInputFile(text.encode("utf-8"), filename="host-check.txt"),
            caption=t("drift_host_list_caption", at=h(when(report.generated_at))), reply_markup=with_ok(),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)
