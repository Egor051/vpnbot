"""«🔧 Починить» — the buttons under a report of the self-check (docs/repair.md).

SUPERADMIN only. Every button of a repair starts a PLAN (nothing changes; «✅ Применить» under it
is wiz:ok with its TOTP); what may be repaired is what that report offers (services/repair.py).

  rpr:go:<run>:<action>    the plan of one action for an item of the report
  rpr:unit:<run>:<n>       a failed unit: whose it is and the last lines of its journal
  rpr:us:<run>:<n>         the plan for that unit: start ours, take the mark off somebody else's
  rpr:env:<run>            the plan of «⚙️ Параметры» that takes the old RELAY_* lines out of .env
  rpr:net:<run>            the plan of «🌐 Смена IP» from the address netplan would bring back
  rpr:opt                  … and PYTHONOPTIMIZE, which stops an update (docs/drift.md)
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import cast

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.container import Services
from bot.guards import require_superadmin
from bot.handlers.common import answer_callback_error
from bot.messages import safe_callback_answer, safe_edit_message_text
from bot.private_chat import ensure_private_callback
from bot.repair_views import unit_keyboard, unit_text
from bot.wizard_views import mode_title, run_view
from i18n import t
from models.dto import WizardRun
from services.errors import ServiceError
from services.repair import OPTIMIZE_ENV, RepairService

router = Router()


def _service(services: Services) -> RepairService:
    if services.repair is None or services.wizard is None:
        raise ServiceError("мастер не подключён", key="wizard_unavailable")
    return services.repair


async def _guard(callback: CallbackQuery, services: Services) -> bool:
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return False
    if callback.from_user is None or callback.message is None or callback.data is None:
        return False
    await require_superadmin(services, callback.from_user.id)
    return True


async def _plan(callback: CallbackQuery, state: FSMContext, services: Services,
                start: Callable[[RepairService, int, int], Awaitable[WizardRun]]) -> None:
    """The run *start* begins, on the message the button stands under."""
    service, wizard = _service(services), services.wizard
    assert wizard is not None
    active = await wizard.active()
    if active is not None:
        await safe_callback_answer(callback, t("wizard_already_running", id=active.id, mode=mode_title(active.mode)), show_alert=True)
        return
    await state.clear()
    message = cast(Message, callback.message)
    async with wizard.exclusive():
        run = await start(service, message.chat.id, message.message_id)
        await safe_callback_answer(callback, t("wizard_started", id=run.id))
        text, markup = run_view(run, await wizard.snapshot(run.id))
        await safe_edit_message_text(message, text, reply_markup=markup)


@router.callback_query(F.data.regexp(r"^rpr:go:\d{1,10}:[a-z_]{1,16}$"))
async def repair_go(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None
        _, _, run_id, action = callback.data.split(":")
        actor = callback.from_user.id
        await _plan(callback, state, services,
                    lambda service, chat, message: service.fix(actor, int(run_id), action, chat_id=chat, message_id=message))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^rpr:us:\d{1,10}:\d{1,3}$"))
async def repair_unit_go(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None
        _, _, run_id, index = callback.data.split(":")
        actor = callback.from_user.id
        await _plan(callback, state, services,
                    lambda service, chat, message: service.fix_unit(actor, int(run_id), int(index), chat_id=chat, message_id=message))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^rpr:unit:\d{1,10}:\d{1,3}$"))
async def repair_unit_why(callback: CallbackQuery, services: Services) -> None:
    """«Показать причину»: read from the report, nothing is asked of the server."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None
        _, _, run_id, index = callback.data.split(":")
        unit = await _service(services).unit(int(run_id), int(index))
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, unit_text(unit), reply_markup=unit_keyboard(int(run_id), int(index), unit))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^rpr:env:\d{1,10}$"))
async def repair_legacy_env(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        actor = callback.from_user.id
        await _plan(callback, state, services,
                    lambda service, chat, message: service.remove_legacy_env(actor, chat_id=chat, message_id=message))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^rpr:net:\d{1,10}$"))
async def repair_netplan(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None
        actor, run_id = callback.from_user.id, int(callback.data.rsplit(":", 1)[1])
        await _plan(callback, state, services,
                    lambda service, chat, message: service.fix_netplan(actor, run_id, chat_id=chat, message_id=message))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "rpr:opt")
async def repair_optimize_env(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        actor = callback.from_user.id
        await _plan(callback, state, services,
                    lambda service, chat, message: service.remove_env(actor, (OPTIMIZE_ENV,), chat_id=chat, message_id=message))
    except Exception as exc:
        await answer_callback_error(callback, exc)
