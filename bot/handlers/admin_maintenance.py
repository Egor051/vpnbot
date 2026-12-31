
"""«🛠 Обслуживание»: the maintenance mode and its broadcasts.

SUPERADMIN only. Switching it on (with or without a typed banner) and off are
dangerous actions behind the TOTP gate (``maintenance``, bot/totp_gate.py): each
blocks or unblocks every user and messages all of them. The typed banner checks the
elevation again when it arrives.
"""

import logging

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.container import Services
from bot.fsm.states import MaintenanceStates
from bot.guards import require_superadmin
from bot.handlers.common import answer_callback_error, answer_message_error
from bot.keyboards.admin import (
    maintenance_disable_confirm_keyboard,
    maintenance_enable_skip_keyboard,
    maintenance_panel_keyboard,
)
from bot.messages import safe_callback_answer, safe_edit_message_text
from bot.private_chat import ensure_private_callback, ensure_private_message
from bot.progress import ProgressMessage, working
from bot.totp_gate import require_totp, still_elevated
from utils.display_time import when
from i18n import t
from services.maintenance import MAX_BANNER_LENGTH, banner_input_ok
from services.user_texts import user_text

router = Router()
logger = logging.getLogger(__name__)


def _panel_text(services: Services) -> str:
    """Render the maintenance panel body from the in-memory snapshot."""
    state = services.maintenance.snapshot()
    lines = [t("maintenance_panel_title"), ""]
    if state.enabled:
        lines.append(t("maintenance_status_on"))
        if state.started_at:
            lines.append(t("maintenance_started_at", time=when(state.started_at)))
        lines.append("")
        lines.append(t("maintenance_current_banner", banner=services.maintenance.banner_text()))
    else:
        lines.append(t("maintenance_status_off"))
    return "\n".join(lines)


@router.callback_query(F.data == "admin:maintenance")
async def admin_maintenance_panel(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Open the maintenance panel."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    await state.clear()
    await safe_callback_answer(callback)
    if callback.from_user is None or callback.message is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        await safe_edit_message_text(
            callback.message,
            _panel_text(services),
            reply_markup=maintenance_panel_keyboard(services.maintenance.is_enabled()),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "admin:maintenance:enable")
async def admin_maintenance_enable_start(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Ask the admin for a banner message before enabling maintenance."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    await safe_callback_answer(callback)
    if callback.from_user is None or callback.message is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        if not await require_totp(callback, state, services, action="maintenance"):
            return
        await state.clear()
        await state.set_state(MaintenanceStates.waiting_message)
        await safe_edit_message_text(
            callback.message,
            t("maintenance_enable_prompt"),
            reply_markup=maintenance_enable_skip_keyboard(),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.message(MaintenanceStates.waiting_message)
async def admin_maintenance_enable_message(message: Message, state: FSMContext, services: Services, bot: Bot) -> None:
    """Enable maintenance with the admin-typed banner and broadcast the notice."""
    if message.from_user is None:
        return
    if not await ensure_private_message(message, t("admin_private_only_text")):
        return
    if not banner_input_ok(message.text):
        # The step stays (with «Без текста» and «Отмена»): what came is not a banner.
        await message.answer(
            t("maintenance_banner_invalid", max=MAX_BANNER_LENGTH),
            reply_markup=maintenance_enable_skip_keyboard(),
        )
        return
    await state.clear()
    try:
        await require_superadmin(services, message.from_user.id)
        if not await still_elevated(services, message.from_user.id):
            await message.answer(t("relay_reauth"), reply_markup=maintenance_panel_keyboard(services.maintenance.is_enabled()))
            return
        async with working(message, t("maintenance_panel_title"), _steps(on=True), reply=True) as view:
            await _enable_and_broadcast(message.from_user.id, message.text, services, bot, view)
        await view.result(_panel_text(services), maintenance_panel_keyboard(True))
    except Exception as exc:
        await answer_message_error(message, exc)


@router.callback_query(F.data == "admin:maintenance:enable:default")
async def admin_maintenance_enable_default(callback: CallbackQuery, state: FSMContext, services: Services, bot: Bot) -> None:
    """Enable maintenance with the default banner (no custom text)."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    await state.clear()
    await safe_callback_answer(callback)
    if callback.from_user is None or callback.message is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        if not await require_totp(callback, state, services, action="maintenance"):
            return
        async with working(callback.message, t("maintenance_panel_title"), _steps(on=True)) as view:
            await _enable_and_broadcast(callback.from_user.id, None, services, bot, view)
        await safe_edit_message_text(
            callback.message,
            _panel_text(services),
            reply_markup=maintenance_panel_keyboard(True),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "admin:maintenance:disable")
async def admin_maintenance_disable_confirm(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Ask before ending maintenance: it sends a message to every user.

    The same callback used to act at once; a button of that shape left in a chat
    now opens this confirmation.
    """
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    await state.clear()
    if callback.from_user is None or callback.message is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        await safe_callback_answer(callback)
        await safe_edit_message_text(
            callback.message,
            t("maintenance_disable_confirm"),
            reply_markup=maintenance_disable_confirm_keyboard(),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "admin:maintenance:disable:ok")
async def admin_maintenance_disable(callback: CallbackQuery, state: FSMContext, services: Services, bot: Bot) -> None:
    """Disable maintenance and broadcast that works are finished (confirmed)."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    await state.clear()
    await safe_callback_answer(callback)
    if callback.from_user is None or callback.message is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        if not await require_totp(callback, state, services, action="maintenance"):
            return
        async with working(callback.message, t("maintenance_panel_title"), _steps(on=False)) as view:
            await services.maintenance.disable(callback.from_user.id)
            result = await services.announcements.send_text_to_all(
                actor_user_id=callback.from_user.id,
                bot=bot,
                text=lambda: user_text("maintenance_broadcast_off"),
                on_stage=view.stage,
            )
        await safe_edit_message_text(
            callback.message,
            _panel_text(services) + "\n\n" + t("maintenance_disabled_ok", count=result.success),
            reply_markup=maintenance_panel_keyboard(False),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


def _steps(*, on: bool) -> list[tuple[str, str]]:
    return [("mode", t("maintenance_step_on" if on else "maintenance_step_off")), ("send", t("maintenance_step_send"))]


async def _enable_and_broadcast(actor_id: int, message: str | None, services: Services, bot: Bot, view: ProgressMessage) -> None:
    """Enable maintenance, then push the on-banner to all users (best-effort)."""
    await services.maintenance.enable(actor_id, message)
    await services.announcements.send_text_to_all(
        actor_user_id=actor_id,
        bot=bot,
        text=lambda: user_text("maintenance_broadcast_on", banner=services.maintenance.banner_text()),
        on_stage=view.stage,
    )
