
import logging
from contextlib import suppress
from dataclasses import replace
from typing import Any

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import BufferedInputFile, CallbackQuery, InaccessibleMessage, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot.commands import clear_moderator_commands, publish_moderator_commands
from bot.container import Services
from bot.formatters import (
    access_request_text,
    access_request_decision_confirm_text,
    access_requests_page_text,
    announcement_batches_text,
    admin_stats_page_text,
    proxy_admin_combined_text,
    audit_page_text,
    block_user_confirm_text,
    create_confirm_text,
    XHTTP_PROFILE_CHOICES,
    xhttp_profile_prompt,
    keys_page_text,
    system_diagnostics_text,
    unblock_user_confirm_text,
    unblock_user_success_text,
    user_card_text,
    users_page_text,
)
from config.settings import AWG_MTU_MAX, AWG_MTU_MIN
from services.awg import is_valid_awg_mtu
from services.health import run_bot_health
from bot.availability import current_availability
from bot.fsm.states import AdminCreateKeyStates, AdminAnnouncementStates, AdminEditUserNoteStates, AdminUserSearchStates
from bot.guards import require_superadmin, require_moderator_or_admin
from bot.handlers.admin_dashboard import stop_server_status_auto_refresh
from bot.handlers.common import (
    RELAY_PROTOCOLS,
    answer_callback_error,
    answer_message_error,
    chosen_relay,
    config_delivery,
    offered_relays,
    parse_int_callback,
    recipient_locale,
    service_error_text,
)
from bot.keyboards.admin import (
    ADMIN_GROUPS,
    ANNOUNCEMENT_PROTOCOL_OPTIONS,
    ANNOUNCEMENT_ROLE_OPTIONS,
    ANNOUNCEMENT_TRANSPORT_OPTIONS,
    access_request_detail_keyboard,
    admin_group_keyboard,
    admin_key_type_keyboard,
    admin_relay_route_keyboard,
    admin_vless_transport_keyboard,
    admin_xhttp_profile_keyboard,
    admin_panel_keyboard,
    moderator_panel_keyboard,
    announcement_batch_confirm_keyboard,
    announcement_batches_keyboard,
    announcement_cancel_keyboard,
    announcement_confirm_keyboard,
    announcement_protocols_keyboard,
    announcement_roles_keyboard,
    announcement_transports_keyboard,
    access_request_decision_confirm_keyboard,
    backup_confirm_keyboard,
    block_user_confirm_keyboard,
    pending_requests_keyboard,
    unblock_user_confirm_keyboard,
    user_action_confirm_keyboard,
    user_actions_keyboard,
    user_search_keyboard,
    users_keyboard,
)
from bot.handlers.keys import ADMIN_KEYS_PAGE_SIZE, load_list_page, protocol_offered
from bot.keyboards.common import cancel_keyboard, confirm_cancel_keyboard
from bot.keyboards.keys import VALID_FINGERPRINTS, expiry_choice_keyboard, fp_choice_keyboard, key_actions_keyboard, keys_list_keyboard, mtu_choice_keyboard
from bot.messages import awg_config_filename, safe_callback_answer, safe_edit_message_text, send_config_with_qr
from bot.pagination import MAX_PAGE, page_offset, split_page
from bot.private_chat import ensure_private_callback, ensure_private_message
from bot.rate_limit import RateLimitExceeded, RateLimiter
from bot.totp_gate import require_totp, still_elevated
import i18n
from i18n import t
from models.dto import RecipientFilter, TelegramUserProfile, User
from models.access import is_blocked_user
from models.enums import AccessRequestStatus, UserRole, VpnKeyType
from services.errors import AccessDenied
from services.notes import NoteValidationError, normalize_note
from services.protocol_availability import Protocol
from services.relay import require_relay_for_issue
from services.user_locks import UserLockManager
from utils.formatting import h

router = Router()
logger = logging.getLogger(__name__)
_announcement_confirm_locks = UserLockManager()
# Serialise a single admin's key-issue confirmations so a rapid double-tap on the
# confirm button cannot slip two creations past the early state.clear().
_key_issue_locks = UserLockManager()

ADMIN_PAGE_SIZE = 8
# Rows per page of the admin traffic monitor. Its own value: that list is one
# line per key, not a card, and it is not the per-user key list re-rendered.
ADMIN_STATS_PAGE_SIZE = 5
AUDIT_PAGE_SIZE = 12
ADMIN_PROXY_USER_LIMIT = 10


async def admin_panel_view(services: Services, actor_user_id: int) -> tuple[str, InlineKeyboardMarkup]:
    """The admin panel, with the shortcut row for the queues that are not empty.

    The counters are best-effort: a failure to count leaves the shortcut out, it
    never keeps the panel from opening.
    """
    pending_requests = pending_trials = 0
    try:
        pending_requests = await services.access.count_pending(actor_user_id)
    except Exception:
        logger.debug("admin panel: pending access requests unavailable", exc_info=True)
    try:
        pending_trials = await services.trial_access.count_pending_requests(actor_user_id)
    except Exception:
        logger.debug("admin panel: pending trial requests unavailable", exc_info=True)
    return t("admin_panel_title"), admin_panel_keyboard(
        subscription_enabled=services.settings.subscription_enabled,
        pending_requests=pending_requests,
        pending_trials=pending_trials,
    )


def admin_group_view(services: Services, group: str) -> tuple[str, InlineKeyboardMarkup]:
    """One section of the admin panel."""
    return t(f"admin_group_{group}_title"), admin_group_keyboard(
        group, subscription_enabled=services.settings.subscription_enabled
    )


async def staff_panel_view(services: Services, actor_user_id: int) -> tuple[str, InlineKeyboardMarkup]:
    """The panel of the actor's role: the admin panel, or the moderator panel.

    ``admin:panel`` and ``admin:grp:people`` are the «back» targets of screens a
    moderator sees too (requests, users). They used to require a superadmin, so a
    moderator pressing «back» got «Недостаточно прав» and had no way out.
    """
    actor = await require_moderator_or_admin(services, actor_user_id)
    if actor.role == UserRole.MODERATOR:
        return t("moderator_panel_title"), moderator_panel_keyboard()
    return await admin_panel_view(services, actor_user_id)


@router.message(Command("admin"))
async def admin_command(message: Message, state: FSMContext, services: Services) -> None:
    """Handle the /admin command by opening the admin panel.

    Like the ``admin:panel`` button it leaves any flow in progress: the two entry
    points used to differ there (the command kept a half-finished wizard alive).
    """
    if message.from_user is None:
        return
    if not await ensure_private_message(message, t("admin_private_only_text")):
        return
    try:
        await require_superadmin(services, message.from_user.id)
        await state.clear()
        text, markup = await admin_panel_view(services, message.from_user.id)
        await message.answer(text, reply_markup=markup)
    except Exception as exc:
        await answer_message_error(message, exc)


@router.callback_query(F.data == "admin:anomaly:dismiss")
async def anomaly_alert_dismiss(callback: CallbackQuery) -> None:
    """Delete the anomaly alert message for the admin who clicked the button."""
    if not await ensure_private_callback(callback):
        return
    await safe_callback_answer(callback)
    if callback.message is None or isinstance(callback.message, InaccessibleMessage):
        return
    with suppress(TelegramBadRequest):
        await callback.message.delete()


@router.callback_query(F.data == "admin:warp:alert:dismiss")
async def warp_alert_dismiss(callback: CallbackQuery) -> None:
    """Delete the WARP tunnel alert message for the admin who clicked the button."""
    if not await ensure_private_callback(callback):
        return
    await safe_callback_answer(callback)
    if callback.message is None or isinstance(callback.message, InaccessibleMessage):
        return
    with suppress(TelegramBadRequest):
        await callback.message.delete()


@router.callback_query(F.data == "admin:panel")
async def admin_panel(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Show the panel of the actor's role (the admin panel, or a moderator's)."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    await safe_callback_answer(callback)
    if callback.from_user is None or callback.message is None:
        return
    try:
        text, markup = await staff_panel_view(services, callback.from_user.id)
        # Returning to the root panel abandons any in-progress flow, so drop the FSM
        # state to avoid a stale half-finished dialog lingering across navigation.
        await state.clear()
        # Leaving the server-status card ends its live auto-refresh loop before we
        # overwrite the card, so it cannot fight us for the message.
        stop_server_status_auto_refresh(callback.message, services)
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def group_view_for_actor(services: Services, actor_user_id: int, group: str) -> tuple[str, InlineKeyboardMarkup]:
    """A section for this actor: «Люди» is the moderator panel for a moderator;
    every other section, and an unknown name, is superadmin-only."""
    if group == "people":
        actor = await require_moderator_or_admin(services, actor_user_id)
        if actor.role == UserRole.MODERATOR:
            return t("moderator_panel_title"), moderator_panel_keyboard()
        return admin_group_view(services, group)
    await require_superadmin(services, actor_user_id)
    if group not in ADMIN_GROUPS:
        return await admin_panel_view(services, actor_user_id)
    return admin_group_view(services, group)


@router.callback_query(F.data.regexp(r"^admin:grp:[a-z]+$"))
async def admin_group(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """One section of the admin panel."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    if callback.from_user is None or callback.message is None or callback.data is None:
        return
    try:
        text, markup = await group_view_for_actor(services, callback.from_user.id, callback.data.rsplit(":", 1)[-1])
        await safe_callback_answer(callback)
        await state.clear()
        stop_server_status_auto_refresh(callback.message, services)
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.message(Command("moderator"))
async def moderator_command(message: Message, services: Services) -> None:
    """Handle the /moderator command by opening the moderator panel."""
    if message.from_user is None:
        return
    if not await ensure_private_message(message, t("admin_private_only_text")):
        return
    try:
        await require_moderator_or_admin(services, message.from_user.id)
        await message.answer(t("moderator_panel_title"), reply_markup=moderator_panel_keyboard())
    except Exception as exc:
        await answer_message_error(message, exc)


@router.callback_query(F.data == "admin:moderator_panel")
async def moderator_panel_callback(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Show the moderator panel via callback."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    await safe_callback_answer(callback)
    if callback.from_user is None or callback.message is None:
        return
    # Returning to the root panel abandons any in-progress flow (see admin_panel).
    await state.clear()
    try:
        await require_moderator_or_admin(services, callback.from_user.id)
        await safe_edit_message_text(callback.message, t("moderator_panel_title"), reply_markup=moderator_panel_keyboard())
    except Exception as exc:
        await answer_callback_error(callback, exc)


_ANNOUNCEMENT_ROLE_VALUES = frozenset(value for value, _ in ANNOUNCEMENT_ROLE_OPTIONS)
_ANNOUNCEMENT_PROTOCOL_VALUES = frozenset(value for value, _ in ANNOUNCEMENT_PROTOCOL_OPTIONS)
_ANNOUNCEMENT_TRANSPORT_VALUES = frozenset(value for value, _ in ANNOUNCEMENT_TRANSPORT_OPTIONS)


def _announcement_filter_from_data(data: dict[str, Any]) -> RecipientFilter:
    """Rebuild the audience filter from the stage selections stored in FSM data."""
    return RecipientFilter.create(
        roles=tuple(data.get("sel_roles") or ()),
        protocols=tuple(data.get("sel_protocols") or ()),
        transports=tuple(data.get("sel_transports") or ()),
    )


def _format_segment(recipient_filter: RecipientFilter) -> str:
    """Build a human-readable summary of the chosen audience segment."""
    role_label_keys = dict(ANNOUNCEMENT_ROLE_OPTIONS)
    protocol_labels = dict(ANNOUNCEMENT_PROTOCOL_OPTIONS)
    transport_labels = dict(ANNOUNCEMENT_TRANSPORT_OPTIONS)
    if recipient_filter.roles:
        roles_text = ", ".join(t(role_label_keys[value]) for value in recipient_filter.roles if value in role_label_keys)
    else:
        roles_text = t("seg_all")
    if recipient_filter.protocols:
        protocols_text = ", ".join(protocol_labels.get(value, value) for value in recipient_filter.protocols)
    else:
        protocols_text = t("seg_all")
    lines = [t("seg_summary_roles", value=roles_text), t("seg_summary_protocols", value=protocols_text)]
    if recipient_filter.transports:
        transports_text = ", ".join(transport_labels.get(value, value) for value in recipient_filter.transports)
        lines.append(t("seg_summary_transports", value=transports_text))
    return "\n".join(lines)


async def _show_announcement_message_prompt(callback: CallbackQuery, state: FSMContext) -> None:
    """Advance to the message-entry stage once the audience segment is chosen."""
    await state.set_state(AdminAnnouncementStates.waiting_message)
    if callback.message is not None:
        await safe_edit_message_text(callback.message, t("announce_prompt"), reply_markup=announcement_cancel_keyboard())


# Announcement segment value → the availability protocol it stands for.
_ANNOUNCEMENT_PROTOCOL_AVAILABILITY: dict[str, Protocol] = {
    "xray": Protocol.XRAY,
    "awg": Protocol.AWG,
    "hysteria2": Protocol.HYSTERIA2,
    "socks5": Protocol.SOCKS5,
    "mtproto": Protocol.MTPROTO,
}


async def _unavailable_announcement_protocols(services: Services) -> frozenset[str]:
    """The segment protocols that are switched off right now (marked, not hidden)."""
    available = await current_availability(services)
    return frozenset(
        value for value, protocol in _ANNOUNCEMENT_PROTOCOL_AVAILABILITY.items() if protocol not in available
    )


@router.callback_query(F.data == "admin:announce")
async def admin_announcement_start(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Start the announcement flow with the audience role-selection stage."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    await safe_callback_answer(callback)
    if callback.from_user is None or callback.message is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        await state.clear()
        await state.set_state(AdminAnnouncementStates.choosing_roles)
        await state.update_data(cancel_target="admin:grp:comms", sel_roles=[], sel_protocols=[], sel_transports=[])
        await safe_edit_message_text(
            callback.message,
            t("announce_choose_roles"),
            reply_markup=announcement_roles_keyboard(set()),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(AdminAnnouncementStates.choosing_roles, F.data.startswith("admin:announce:role:"))
async def admin_announcement_toggle_role(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Toggle a role, or select all roles and advance to the protocol stage."""
    if callback.from_user is None or callback.message is None or callback.data is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        value = callback.data.rsplit(":", 1)[1]
        if value == "all":
            await state.update_data(sel_roles=[])
            await state.set_state(AdminAnnouncementStates.choosing_protocols)
            await safe_callback_answer(callback)
            data = await state.get_data()
            await safe_edit_message_text(
                callback.message,
                t("announce_choose_protocols"),
                reply_markup=announcement_protocols_keyboard(
                set(data.get("sel_protocols") or []), unavailable=await _unavailable_announcement_protocols(services)
            ),
            )
            return
        if value not in _ANNOUNCEMENT_ROLE_VALUES:
            await safe_callback_answer(callback)
            return
        data = await state.get_data()
        selected = list(data.get("sel_roles") or [])
        if value in selected:
            selected.remove(value)
        else:
            selected.append(value)
        await state.update_data(sel_roles=selected)
        await safe_callback_answer(callback)
        await safe_edit_message_text(
            callback.message,
            t("announce_choose_roles"),
            reply_markup=announcement_roles_keyboard(set(selected)),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(AdminAnnouncementStates.choosing_roles, F.data == "admin:announce:roles:done")
async def admin_announcement_roles_done(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Confirm the selected roles and advance to the protocol stage."""
    if callback.from_user is None or callback.message is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        data = await state.get_data()
        if not (data.get("sel_roles") or []):
            await safe_callback_answer(callback, t("seg_select_one"), show_alert=True)
            return
        await state.set_state(AdminAnnouncementStates.choosing_protocols)
        await safe_callback_answer(callback)
        await safe_edit_message_text(
            callback.message,
            t("announce_choose_protocols"),
            reply_markup=announcement_protocols_keyboard(
                set(data.get("sel_protocols") or []), unavailable=await _unavailable_announcement_protocols(services)
            ),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(AdminAnnouncementStates.choosing_protocols, F.data == "admin:announce:back:roles")
async def admin_announcement_back_to_roles(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Return from the protocol stage to the role stage, keeping selections."""
    if callback.from_user is None or callback.message is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        await state.set_state(AdminAnnouncementStates.choosing_roles)
        await safe_callback_answer(callback)
        data = await state.get_data()
        await safe_edit_message_text(
            callback.message,
            t("announce_choose_roles"),
            reply_markup=announcement_roles_keyboard(set(data.get("sel_roles") or [])),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(AdminAnnouncementStates.choosing_protocols, F.data.startswith("admin:announce:proto:"))
async def admin_announcement_toggle_protocol(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Toggle a protocol, or select all protocols and move past the protocol stage."""
    if callback.from_user is None or callback.message is None or callback.data is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        value = callback.data.rsplit(":", 1)[1]
        if value == "all":
            await state.update_data(sel_protocols=[], sel_transports=[])
            await safe_callback_answer(callback)
            await _show_announcement_message_prompt(callback, state)
            return
        if value not in _ANNOUNCEMENT_PROTOCOL_VALUES:
            await safe_callback_answer(callback)
            return
        data = await state.get_data()
        selected = list(data.get("sel_protocols") or [])
        if value in selected:
            selected.remove(value)
        else:
            selected.append(value)
        await state.update_data(sel_protocols=selected)
        await safe_callback_answer(callback)
        await safe_edit_message_text(
            callback.message,
            t("announce_choose_protocols"),
            reply_markup=announcement_protocols_keyboard(
                set(selected), unavailable=await _unavailable_announcement_protocols(services)
            ),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(AdminAnnouncementStates.choosing_protocols, F.data == "admin:announce:protos:done")
async def admin_announcement_protocols_done(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Confirm the protocols; ask for transport only when VLESS is selected."""
    if callback.from_user is None or callback.message is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        data = await state.get_data()
        selected = list(data.get("sel_protocols") or [])
        if not selected:
            await safe_callback_answer(callback, t("seg_select_one"), show_alert=True)
            return
        if VpnKeyType.XRAY.value in selected:
            await state.set_state(AdminAnnouncementStates.choosing_transports)
            await safe_callback_answer(callback)
            await safe_edit_message_text(
                callback.message,
                t("announce_choose_transports"),
                reply_markup=announcement_transports_keyboard(set(data.get("sel_transports") or [])),
            )
            return
        await state.update_data(sel_transports=[])
        await safe_callback_answer(callback)
        await _show_announcement_message_prompt(callback, state)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(AdminAnnouncementStates.choosing_transports, F.data == "admin:announce:back:protos")
async def admin_announcement_back_to_protocols(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Return from the transport stage to the protocol stage, keeping selections."""
    if callback.from_user is None or callback.message is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        await state.set_state(AdminAnnouncementStates.choosing_protocols)
        await safe_callback_answer(callback)
        data = await state.get_data()
        await safe_edit_message_text(
            callback.message,
            t("announce_choose_protocols"),
            reply_markup=announcement_protocols_keyboard(
                set(data.get("sel_protocols") or []), unavailable=await _unavailable_announcement_protocols(services)
            ),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(AdminAnnouncementStates.choosing_transports, F.data.startswith("admin:announce:tr:"))
async def admin_announcement_toggle_transport(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Toggle a transport, or select all transports and finish the segment stage."""
    if callback.from_user is None or callback.message is None or callback.data is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        value = callback.data.rsplit(":", 1)[1]
        if value == "all":
            await state.update_data(sel_transports=[])
            await safe_callback_answer(callback)
            await _show_announcement_message_prompt(callback, state)
            return
        if value not in _ANNOUNCEMENT_TRANSPORT_VALUES:
            await safe_callback_answer(callback)
            return
        data = await state.get_data()
        selected = list(data.get("sel_transports") or [])
        if value in selected:
            selected.remove(value)
        else:
            selected.append(value)
        await state.update_data(sel_transports=selected)
        await safe_callback_answer(callback)
        await safe_edit_message_text(
            callback.message,
            t("announce_choose_transports"),
            reply_markup=announcement_transports_keyboard(set(selected)),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(AdminAnnouncementStates.choosing_transports, F.data == "admin:announce:trs:done")
async def admin_announcement_transports_done(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Confirm the selected transports and advance to the message-entry stage."""
    if callback.from_user is None or callback.message is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        data = await state.get_data()
        if not (data.get("sel_transports") or []):
            await safe_callback_answer(callback, t("seg_select_one"), show_alert=True)
            return
        await safe_callback_answer(callback)
        await _show_announcement_message_prompt(callback, state)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.message(AdminAnnouncementStates.waiting_message)
async def admin_announcement_message(message: Message, state: FSMContext, services: Services) -> None:
    """Store the announcement message and show the send confirmation for the segment."""
    if message.from_user is None:
        return
    if not await ensure_private_message(message, t("admin_private_only_text")):
        return
    try:
        await require_superadmin(services, message.from_user.id)
        data = await state.get_data()
        recipient_filter = _announcement_filter_from_data(data)
        recipient_count = await services.announcements.count_recipients(
            message.from_user.id, recipient_filter=recipient_filter
        )
        await state.update_data(from_chat_id=message.chat.id, message_id=message.message_id)
        await state.set_state(AdminAnnouncementStates.confirming)
        await message.answer(
            t("announce_confirm_prompt_segmented", segment=_format_segment(recipient_filter), count=recipient_count),
            reply_markup=announcement_confirm_keyboard(),
        )
    except Exception as exc:
        await state.clear()
        await answer_message_error(message, exc)


@router.callback_query(AdminAnnouncementStates.confirming, F.data == "admin:announce:send")
async def admin_announcement_send(
    callback: CallbackQuery,
    state: FSMContext,
    services: Services,
    bot: Bot,
    rate_limiter: RateLimiter | None = None,
) -> None:
    """Send the confirmed announcement to all recipients."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    if callback.from_user is None or callback.message is None:
        return
    try:
        async with _announcement_confirm_locks.lock(callback.from_user.id):
            await require_superadmin(services, callback.from_user.id)
            # A broadcast to every recipient of the segment: dangerous (TOTP). The
            # dialog (its state and the message to send) is kept across the code.
            if not await require_totp(callback, state, services, action="broadcast", keep_dialog=True):
                return
            data = await state.get_data()
            if "from_chat_id" not in data or "message_id" not in data:
                await safe_callback_answer(callback, t("announce_stale"), show_alert=True)
                return
            from_chat_id = int(data["from_chat_id"])
            message_id = int(data["message_id"])
            recipient_filter = _announcement_filter_from_data(data)
            if rate_limiter is not None:
                rate_limiter.check(callback.from_user.id, "announcement_send", 20)
            await state.clear()
            await safe_callback_answer(callback, t("announce_sending"))
            result = await services.announcements.send_to_all(
                actor_user_id=callback.from_user.id,
                bot=bot,
                from_chat_id=from_chat_id,
                message_id=message_id,
                recipient_filter=recipient_filter,
            )
        await safe_edit_message_text(
            callback.message,
            t("announce_sent", total=result.total, success=result.success, failed=result.failed, blocked=result.blocked),
            reply_markup=admin_group_keyboard("comms"),
        )
    except RateLimitExceeded as exc:
        await answer_callback_error(callback, exc)
    except Exception as exc:
        await state.clear()
        await answer_callback_error(callback, exc)


@router.callback_query(AdminAnnouncementStates.confirming, F.data == "admin:announce:schedule")
async def admin_announcement_schedule_request(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Prompt the admin to enter a time to schedule the announcement."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    if callback.from_user is None or callback.message is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        if not await require_totp(callback, state, services, action="broadcast", keep_dialog=True):
            return
        await state.set_state(AdminAnnouncementStates.waiting_schedule_time)
        await safe_callback_answer(callback)
        await safe_edit_message_text(
            callback.message,
            t("announce_schedule_prompt"),
            reply_markup=announcement_cancel_keyboard(),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.message(AdminAnnouncementStates.waiting_schedule_time)
async def admin_announcement_schedule_time(message: Message, state: FSMContext, services: Services) -> None:
    """Schedule the announcement for the entered time."""
    if message.from_user is None:
        return
    if not await ensure_private_message(message, t("admin_private_only_text")):
        return
    try:
        await require_superadmin(services, message.from_user.id)
        if not await still_elevated(services, message.from_user.id):
            await state.clear()
            await message.answer(t("relay_reauth"), reply_markup=admin_group_keyboard("comms"))
            return
        scheduled_at = _parse_schedule_time(message.text or "")
        if scheduled_at is None:
            await message.answer(t("announce_invalid_time"))
            return
        data = await state.get_data()
        if "from_chat_id" not in data or "message_id" not in data:
            await state.clear()
            await message.answer(t("announce_session_expired"), reply_markup=admin_group_keyboard("comms"))
            return
        from_chat_id = int(data["from_chat_id"])
        message_id = int(data["message_id"])
        recipient_filter = _announcement_filter_from_data(data)
        await state.clear()
        batch = await services.announcements.schedule_to_all(
            actor_user_id=message.from_user.id,
            from_chat_id=from_chat_id,
            message_id=message_id,
            scheduled_at=scheduled_at,
            recipient_filter=recipient_filter,
        )
        from datetime import datetime, timezone, timedelta
        dt = datetime.fromisoformat(scheduled_at).replace(tzinfo=timezone.utc)
        msk_str = (dt + timedelta(hours=3)).strftime("%d.%m.%Y %H:%M")
        await message.answer(
            t("announce_scheduled", batch_id=batch.id, total=batch.total_count, time=msk_str),
            reply_markup=admin_group_keyboard("comms"),
        )
    except Exception as exc:
        await state.clear()
        await answer_message_error(message, exc)


@router.callback_query(F.data == "admin:announce:cancel")
async def admin_announcement_cancel(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Cancel the announcement flow (any step) and return to «Рассылки».

    Not bound to a state: every step of the wizard cancels through this callback,
    and a button left over from an expired session must still lead somewhere.
    """
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    if callback.from_user is None or callback.message is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        current = await state.get_state()
        if current is None or current in AdminAnnouncementStates.__all_states_names__:
            await state.clear()
        await safe_callback_answer(callback, t("announce_cancelled"))
        text, markup = admin_group_view(services, "comms")
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "admin:announce_batches")
async def admin_announcement_batches(callback: CallbackQuery, services: Services) -> None:
    """Show the list of incomplete announcement batches."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    await safe_callback_answer(callback, t("announce_update_list"))
    if callback.from_user is None or callback.message is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        await _show_announcement_batches(callback, services)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:announce:(resume|retry|cancelbatch):\d+$"))
async def admin_announcement_batch_confirm(callback: CallbackQuery, services: Services) -> None:
    """Ask before a batch action: each one sends a broadcast or stops one.

    The same callback used to act at once; a button of that shape still sitting
    in a chat now opens this confirmation instead.
    """
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    if callback.from_user is None or callback.message is None or callback.data is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        _admin, _announce, action, raw_batch_id = callback.data.split(":", 3)
        batch_id = int(raw_batch_id)
        await safe_callback_answer(callback)
        await safe_edit_message_text(
            callback.message,
            t(f"batch_confirm_{action}", id=batch_id),
            reply_markup=announcement_batch_confirm_keyboard(action, batch_id),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:announce:(resume|retry|cancelbatch):\d+:ok$"))
async def admin_announcement_batch_action(
    callback: CallbackQuery, services: Services, bot: Bot, rate_limiter: RateLimiter | None = None,
    state: FSMContext | None = None,
) -> None:
    """Resume, retry, or cancel the selected announcement batch (confirmed)."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    if callback.from_user is None or callback.message is None or callback.data is None:
        return
    try:
        if rate_limiter is not None:
            rate_limiter.check(callback.from_user.id, "announcement_batch_action", 30)
        await require_superadmin(services, callback.from_user.id)
        _admin, _announce, action, raw_batch_id, _ok = callback.data.split(":", 4)
        batch_id = int(raw_batch_id)
        # Resume / retry send a broadcast (TOTP); stopping one needs no code.
        if action != "cancelbatch" and not await require_totp(callback, state, services, action="broadcast"):
            return
        if action == "cancelbatch":
            await safe_callback_answer(callback, t("announce_update_list"))
            result = await services.announcements.cancel_batch(
                actor_user_id=callback.from_user.id,
                announcement_id=batch_id,
            )
            prefix = t("batch_cancelled", id=result.batch.id) if result.changed else t("batch_already_cancelled", id=result.batch.id)
        else:
            await safe_callback_answer(callback, t("batch_resume_sending"))
            resume_result = await services.announcements.resume_batch(
                actor_user_id=callback.from_user.id,
                bot=bot,
                announcement_id=batch_id,
                retry_failed=action == "retry",
            )
            prefix = t(
                "batch_processed",
                id=resume_result.announcement_id,
                total=resume_result.total,
                success=resume_result.success,
                failed=resume_result.failed,
                blocked=resume_result.blocked,
            )
        await _show_announcement_batches(callback, services, prefix=prefix)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:reqs(?::\d+)?$"))
async def admin_requests(callback: CallbackQuery, services: Services) -> None:
    """Show a page of pending access requests."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    await safe_callback_answer(callback)
    if callback.from_user is None or callback.message is None:
        return
    page = _page_from_callback(callback.data)
    try:
        await services.users.require_moderator_or_admin(callback.from_user.id)
        total = await services.access.count_pending(callback.from_user.id)
        total_pages = max(1, (total + ADMIN_PAGE_SIZE - 1) // ADMIN_PAGE_SIZE)
        items = await services.access.list_pending(
            callback.from_user.id,
            limit=ADMIN_PAGE_SIZE + 1,
            offset=page_offset(page, ADMIN_PAGE_SIZE),
        )
        requests, has_next = split_page(items, ADMIN_PAGE_SIZE)
        await safe_edit_message_text(
            callback.message,
            access_requests_page_text(requests, page),
            reply_markup=pending_requests_keyboard(requests, page=page, has_next=has_next, total_pages=total_pages),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.startswith("admin:req:"))
async def admin_request_detail(callback: CallbackQuery, services: Services) -> None:
    """Show the detail view for a single access request."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    await safe_callback_answer(callback)
    if callback.from_user is None or callback.message is None or callback.data is None:
        return
    try:
        await services.users.require_moderator_or_admin(callback.from_user.id)
        request_id = parse_int_callback(callback.data.rsplit(":", 1)[-1])
        if request_id is None:
            await safe_callback_answer(callback, t("invalid_callback_btn"), show_alert=True)
            return
        request = await services.access.get_request(callback.from_user.id, request_id)
        pending = request if request.status == AccessRequestStatus.PENDING else None
        await safe_edit_message_text(callback.message, access_request_text(request), reply_markup=access_request_detail_keyboard(pending))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:approve:\d+$"))
async def admin_approve(callback: CallbackQuery, services: Services, bot: Bot) -> None:
    """Prompt to confirm approving the selected access request."""
    if callback.from_user is None or callback.data is None:
        return
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    await safe_callback_answer(callback)
    try:
        # Checked here and again by services.access.get_request() below.
        await require_moderator_or_admin(services, callback.from_user.id)
        request_id = int(callback.data.rsplit(":", 1)[-1])
        request = await services.access.get_request(callback.from_user.id, request_id)
        if callback.message:
            if request.status != AccessRequestStatus.PENDING:
                await safe_edit_message_text(callback.message, t("request_already_processed_msg"), reply_markup=access_request_detail_keyboard(None))
                return
            await safe_edit_message_text(
                callback.message,
                access_request_decision_confirm_text(request, "approve"),
                reply_markup=access_request_decision_confirm_keyboard(request.id, "approve"),
            )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:reject:\d+$"))
async def admin_reject(callback: CallbackQuery, services: Services, bot: Bot) -> None:
    """Prompt to confirm rejecting the selected access request."""
    if callback.from_user is None or callback.data is None:
        return
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    await safe_callback_answer(callback)
    try:
        # Checked here and again by services.access.get_request() below.
        await require_moderator_or_admin(services, callback.from_user.id)
        request_id = int(callback.data.rsplit(":", 1)[-1])
        request = await services.access.get_request(callback.from_user.id, request_id)
        if callback.message:
            if request.status != AccessRequestStatus.PENDING:
                await safe_edit_message_text(callback.message, t("request_already_processed_msg"), reply_markup=access_request_detail_keyboard(None))
                return
            await safe_edit_message_text(
                callback.message,
                access_request_decision_confirm_text(request, "reject"),
                reply_markup=access_request_decision_confirm_keyboard(request.id, "reject"),
            )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:(approve|reject):confirm:\d+$"))
async def admin_access_decision_confirm(callback: CallbackQuery, services: Services, bot: Bot) -> None:
    """Apply the confirmed approve or reject decision and notify the user."""
    if callback.from_user is None or callback.data is None:
        return
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    await safe_callback_answer(callback, t("processing"))
    try:
        # Checked here and again by services.access.get_request()/approve()/reject().
        await require_moderator_or_admin(services, callback.from_user.id)
        _admin, action, _confirm, raw_request_id = callback.data.split(":", 3)
        request_id = int(raw_request_id)
        current = await services.access.get_request(callback.from_user.id, request_id)
        if current.status != AccessRequestStatus.PENDING:
            if callback.message:
                await safe_edit_message_text(callback.message, t("request_already_processed_msg"), reply_markup=access_request_detail_keyboard(None))
            return
        if action == "approve":
            request, changed = await services.access.approve(callback.from_user.id, request_id)
            if changed:
                await _safe_notify(bot, services, request.telegram_user_id, "notify_approved")
            text = t("request_approved_msg") if changed else t("request_already_processed_msg")
        else:
            request, changed = await services.access.reject(callback.from_user.id, request_id)
            if changed:
                await _safe_notify(bot, services, request.telegram_user_id, "notify_rejected")
            text = t("request_rejected_msg") if changed else t("request_already_processed_msg")
        if callback.message:
            await safe_edit_message_text(callback.message, text, reply_markup=access_request_detail_keyboard(None))
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def users_list_view(services: Services, actor_user_id: int, page: int) -> tuple[str, InlineKeyboardMarkup]:
    total = await services.users.count_users(actor_user_id)
    total_pages = max(1, (total + ADMIN_PAGE_SIZE - 1) // ADMIN_PAGE_SIZE)
    items = await services.users.list_users(
        actor_user_id,
        limit=ADMIN_PAGE_SIZE + 1,
        offset=page_offset(page, ADMIN_PAGE_SIZE),
    )
    users, has_next = split_page(items, ADMIN_PAGE_SIZE)
    key_counts = await services.users.count_keys_for_users(actor_user_id, [user.telegram_user_id for user in users])
    return (
        users_page_text(users, page, key_counts),
        users_keyboard(users, page=page, has_next=has_next, total_pages=total_pages),
    )


@router.callback_query(F.data.regexp(r"^admin:users(?::\d+)?$"))
async def admin_users(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Show a page of registered users."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    await safe_callback_answer(callback)
    if callback.from_user is None or callback.message is None:
        return
    page = _page_from_callback(callback.data)
    try:
        await require_moderator_or_admin(services, callback.from_user.id)
        if await state.get_state() == AdminUserSearchStates.waiting_query.state:
            await state.clear()
        text, markup = await users_list_view(services, callback.from_user.id, page)
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "admin:users:find")
async def admin_users_find(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«🔎 Найти»: ask for a Telegram id or a username."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    await safe_callback_answer(callback)
    if callback.from_user is None or callback.message is None:
        return
    try:
        await require_moderator_or_admin(services, callback.from_user.id)
        await state.set_state(AdminUserSearchStates.waiting_query)
        await state.update_data(cancel_target="admin:users")
        await safe_edit_message_text(callback.message, t("user_search_prompt"), reply_markup=user_search_keyboard())
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.message(AdminUserSearchStates.waiting_query)
async def admin_users_find_query(message: Message, state: FSMContext, services: Services) -> None:
    """Show the matches: the card itself for one, a list for several."""
    if message.from_user is None:
        return
    if not await ensure_private_message(message, t("admin_private_only_text")):
        return
    try:
        await require_moderator_or_admin(services, message.from_user.id)
        query = (message.text or "").strip()
        users = await services.users.search_users(message.from_user.id, query, limit=ADMIN_PAGE_SIZE)
        if not users:
            await message.answer(t("user_search_nothing", query=h(query)), reply_markup=user_search_keyboard())
            return
        await state.clear()
        if len(users) == 1:
            text, markup = await user_card_view(services, message.from_user.id, users[0].telegram_user_id)
            await message.answer(text, reply_markup=markup)
            return
        key_counts = await services.users.count_keys_for_users(message.from_user.id, [user.telegram_user_id for user in users])
        await message.answer(
            t("user_search_results", query=h(query)) + "\n\n" + users_page_text(users, 0, key_counts),
            reply_markup=users_keyboard(users),
        )
    except Exception as exc:
        await state.clear()
        await answer_message_error(message, exc)


async def user_card_view(services: Services, actor_user_id: int, user_id: int) -> tuple[str, InlineKeyboardMarkup]:
    """The user card: the target, their last keys and traffic, the actions this actor may take.

    One renderer for every way onto the card — the users list, «Отмена» of a
    wizard started from it, the note editor — so they cannot drift apart.
    """
    actor = await require_moderator_or_admin(services, actor_user_id)
    user = await services.users.get_user(user_id)
    try:
        keys = await services.vpn_keys.list_for_actor(actor_user_id, owner_user_id=user_id, limit=10)
    except AccessDenied:
        keys = []
    stats_by_key_id = await services.traffic_stats.cached_for_keys(keys)
    # Aggregated over ALL of the user's keys, not just the ten listed above —
    # the limit bounds the list, never the total.
    try:
        traffic = await services.vpn_keys.traffic_summary_for_actor(actor_user_id, user_id)
    except AccessDenied:
        traffic = None
    has_used_trial = not await services.trial_access.can_request_trial(user_id)
    return (
        user_card_text(user, keys, stats_by_key_id, viewer_user_id=actor_user_id, traffic=traffic),
        user_actions_keyboard(user, has_used_trial=has_used_trial, actor_role=actor.role, actor_user_id=actor.telegram_user_id),
    )


@router.callback_query(F.data.startswith("admin:user:"))
async def admin_user_detail(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Show the detail card for a single user with their keys."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    await safe_callback_answer(callback)
    if callback.from_user is None or callback.message is None or callback.data is None:
        return
    try:
        await require_moderator_or_admin(services, callback.from_user.id)
        user_id = parse_int_callback(callback.data.rsplit(":", 1)[-1])
        if user_id is None:
            await safe_callback_answer(callback, t("invalid_callback_btn"), show_alert=True)
            return
        # The card is also «Отмена» of the flows started from it (issue a key,
        # edit the note): arriving here leaves them.
        if await state.get_state() is not None:
            await state.clear()
        text, markup = await user_card_view(services, callback.from_user.id, user_id)
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.startswith("admin:userapprove:"))
async def admin_user_approve(callback: CallbackQuery, services: Services, rate_limiter: RateLimiter | None = None) -> None:
    """Promote the selected user to approved status."""
    if callback.from_user is None or callback.data is None:
        return
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    await safe_callback_answer(callback, t("processing"))
    try:
        actor = await require_superadmin(services, callback.from_user.id)
        if rate_limiter is not None:
            rate_limiter.check(callback.from_user.id, "admin_user_approve", 5)
        user_id = parse_int_callback(callback.data.rsplit(":", 1)[-1])
        if user_id is None:
            await safe_callback_answer(callback, t("invalid_callback_btn"), show_alert=True)
            return
        # «Одобрить» approves a PENDING user and is ungated on purpose (routine, see
        # bot/totp_policy.py). set_role(APPROVED_USER) on any other role would unblock
        # a blocked user or demote a moderator past the TOTP gates of those actions
        # (user_block / user_role) and the unblock risk check: a stale or crafted
        # button for such a user changes nothing and shows the current card.
        target = await services.users.get_user(user_id)
        if target.role != UserRole.PENDING_USER or is_blocked_user(target):
            await _show_role_changed_card(callback, services, actor, target)
            return
        await services.users.set_role(callback.from_user.id, user_id, UserRole.APPROVED_USER)
        if callback.message:
            user = await services.users.get_user(user_id)
            has_used_trial = not await services.trial_access.can_request_trial(user_id)
            await safe_edit_message_text(callback.message, t("user_approved_msg"), reply_markup=user_actions_keyboard(user, has_used_trial=has_used_trial, actor_role=actor.role, actor_user_id=actor.telegram_user_id))
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def _show_role_changed_card(callback: CallbackQuery, services: Services, actor: User, target: User) -> None:
    """A role action whose button no longer fits the user's current role: nothing
    is changed, the card is shown with the actions that do fit."""
    if not callback.message:
        return
    has_used_trial = not await services.trial_access.can_request_trial(target.telegram_user_id)
    await safe_edit_message_text(
        callback.message,
        t("user_role_changed_since"),
        reply_markup=user_actions_keyboard(
            target, has_used_trial=has_used_trial, actor_role=actor.role, actor_user_id=actor.telegram_user_id
        ),
    )


@router.callback_query(F.data.regexp(r"^admin:setmoderator:\d+$"))
async def admin_set_moderator_confirm(callback: CallbackQuery, services: Services) -> None:
    """Ask before giving or taking the moderator role."""
    if callback.from_user is None or callback.data is None:
        return
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    await safe_callback_answer(callback)
    try:
        actor = await require_superadmin(services, callback.from_user.id)
        user_id = int(callback.data.rsplit(":", 1)[-1])
        target = await services.users.get_user(user_id)
        if target.role != UserRole.MODERATOR and (target.role != UserRole.APPROVED_USER or is_blocked_user(target)):
            await _show_role_changed_card(callback, services, actor, target)
            return
        key = "moderator_remove_confirm" if target.role == UserRole.MODERATOR else "moderator_assign_confirm"
        if callback.message:
            await safe_edit_message_text(
                callback.message,
                t(key, user=h(target.username or str(target.telegram_user_id))),
                reply_markup=user_action_confirm_keyboard(f"admin:setmoderator:{user_id}:ok", user_id),
            )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:setmoderator:\d+:ok$"))
async def admin_set_moderator(
    callback: CallbackQuery, services: Services, rate_limiter: RateLimiter | None = None,
    state: FSMContext | None = None, bot: Bot | None = None,
) -> None:
    """Toggle the moderator role for the selected user (confirmed). Dangerous (TOTP):
    a moderator decides access requests and blocks users."""
    if callback.from_user is None or callback.data is None:
        return
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    await safe_callback_answer(callback, t("processing"))
    try:
        actor = await require_superadmin(services, callback.from_user.id)
        if not await require_totp(callback, state, services, action="user_role"):
            return
        if rate_limiter is not None:
            rate_limiter.check(callback.from_user.id, "admin_set_moderator", 10)
        user_id = parse_int_callback(callback.data.split(":")[2])
        if user_id is None:
            await safe_callback_answer(callback, t("invalid_callback_btn"), show_alert=True)
            return
        target = await services.users.get_user(user_id)
        if target.role == UserRole.MODERATOR:
            new_role = UserRole.APPROVED_USER
            result_text = t("moderator_role_removed")
        elif target.role == UserRole.APPROVED_USER and not is_blocked_user(target):
            new_role = UserRole.MODERATOR
            result_text = t("moderator_role_assigned")
        else:
            # The card offers the role only to an approved user. A button left over
            # from before a block (or a crafted one for a pending user) must not make
            # them a moderator: that would lift the block past the unblock check.
            await _show_role_changed_card(callback, services, actor, target)
            return
        await services.users.set_role(callback.from_user.id, user_id, new_role)
        # The moderator's own command menu follows the role (Z02-024).
        if bot is not None:
            if new_role == UserRole.MODERATOR:
                await publish_moderator_commands(bot, services.settings, user_id)
            else:
                await clear_moderator_commands(bot, services.settings, user_id)
        if callback.message:
            user = await services.users.get_user(user_id)
            has_used_trial = not await services.trial_access.can_request_trial(user_id)
            await safe_edit_message_text(callback.message, result_text, reply_markup=user_actions_keyboard(user, has_used_trial=has_used_trial, actor_role=actor.role, actor_user_id=actor.telegram_user_id))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:block:\d+$"))
async def admin_block_user(callback: CallbackQuery, services: Services) -> None:
    """Prompt to confirm blocking the selected user."""
    if callback.from_user is None or callback.data is None:
        return
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    await safe_callback_answer(callback)
    try:
        user_id = int(callback.data.rsplit(":", 1)[-1])
        actor = await require_moderator_or_admin(services, callback.from_user.id)
        user = await services.users.get_user(user_id)
        if is_blocked_user(user):
            if callback.message:
                has_used_trial = not await services.trial_access.can_request_trial(user_id)
                await safe_edit_message_text(callback.message, t("user_already_blocked"), reply_markup=user_actions_keyboard(user, has_used_trial=has_used_trial, actor_role=actor.role, actor_user_id=actor.telegram_user_id))
            return
        key_counts = await services.users.count_keys_for_users(callback.from_user.id, [user_id])
        if callback.message:
            await safe_edit_message_text(
                callback.message,
                block_user_confirm_text(user, key_counts.get(user_id, 0)),
                reply_markup=block_user_confirm_keyboard(user),
            )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:block:confirm:\d+$"))
async def admin_block_user_confirm(
    callback: CallbackQuery, services: Services, bot: Bot, rate_limiter: RateLimiter | None = None,
    state: FSMContext | None = None,
) -> None:
    """Block the user, revoke their active keys, and notify them. Dangerous (TOTP) for
    a superadmin who has it on; a moderator (no TOTP) passes the gate."""
    if callback.from_user is None or callback.data is None:
        return
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    await safe_callback_answer(callback, t("blocking"))
    try:
        if rate_limiter is not None:
            rate_limiter.check(callback.from_user.id, "admin_block_user", 5)
        user_id = int(callback.data.rsplit(":", 1)[-1])
        actor = await require_moderator_or_admin(services, callback.from_user.id)
        if not await require_totp(callback, state, services, action="user_block"):
            return
        current = await services.users.get_user(user_id)
        if is_blocked_user(current):
            if callback.message:
                has_used_trial = not await services.trial_access.can_request_trial(user_id)
                await safe_edit_message_text(callback.message, t("user_already_blocked"), reply_markup=user_actions_keyboard(current, has_used_trial=has_used_trial, actor_role=actor.role, actor_user_id=actor.telegram_user_id))
            return
        result = await services.users.block_user(callback.from_user.id, user_id, revoke_active_keys=True)
        if current.role == UserRole.MODERATOR:
            # A blocked moderator is no moderator: the /moderator menu goes too.
            await clear_moderator_commands(bot, services.settings, user_id)
        await _safe_notify(bot, services, user_id, "notify_user_blocked")
        if callback.message:
            user = await services.users.get_user(user_id)
            revoked_proxy_ids = getattr(result, "revoked_proxy_ids", ())
            if result.errors:
                text = t(
                    "user_blocked_with_errors",
                    keys=len(result.revoked_key_ids),
                    proxies=len(revoked_proxy_ids),
                    errors=len(result.errors),
                )
            else:
                text = t(
                    "user_blocked_success",
                    keys=len(result.revoked_key_ids),
                    proxies=len(revoked_proxy_ids),
                )
            mtproto = getattr(services, "mtproto", None)
            if (
                mtproto is not None
                and getattr(mtproto.settings, "mtproto_enabled", False)
                and getattr(mtproto.settings, "mtproto_mode", "static") == "static"
                and revoked_proxy_ids
            ):
                text += "\n\n" + t("static_mtproto_block_warning")
            has_used_trial = not await services.trial_access.can_request_trial(user_id)
            await safe_edit_message_text(callback.message, text, reply_markup=user_actions_keyboard(user, has_used_trial=has_used_trial, actor_role=actor.role, actor_user_id=actor.telegram_user_id))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:unblock:\d+$"))
async def admin_unblock_user(callback: CallbackQuery, services: Services) -> None:
    """Prompt to confirm unblocking the selected user."""
    if callback.from_user is None or callback.data is None:
        return
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    await safe_callback_answer(callback)
    try:
        user_id = int(callback.data.rsplit(":", 1)[-1])
        actor = await require_moderator_or_admin(services, callback.from_user.id)
        warning = await services.users.inspect_unblock_risk(callback.from_user.id, user_id)
        if callback.message:
            if not is_blocked_user(warning.user):
                has_used_trial = not await services.trial_access.can_request_trial(user_id)
                await safe_edit_message_text(
                    callback.message,
                    t("user_already_unblocked"),
                    reply_markup=user_actions_keyboard(warning.user, has_used_trial=has_used_trial, actor_role=actor.role, actor_user_id=actor.telegram_user_id),
                )
                return
            await safe_edit_message_text(
                callback.message,
                unblock_user_confirm_text(warning),
                reply_markup=unblock_user_confirm_keyboard(warning.user),
            )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:unblock:confirm:\d+$"))
async def admin_unblock_user_confirm(
    callback: CallbackQuery, services: Services, rate_limiter: RateLimiter | None = None,
    state: FSMContext | None = None,
) -> None:
    """Unblock the selected user (TOTP for a superadmin who has it on, as a block)."""
    if callback.from_user is None or callback.data is None:
        return
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    await safe_callback_answer(callback, t("unblocking"))
    try:
        if rate_limiter is not None:
            rate_limiter.check(callback.from_user.id, "admin_unblock_user", 5)
        user_id = int(callback.data.rsplit(":", 1)[-1])
        actor = await require_moderator_or_admin(services, callback.from_user.id)
        if not await require_totp(callback, state, services, action="user_block"):
            return
        warning = await services.users.inspect_unblock_risk(callback.from_user.id, user_id)
        has_used_trial = not await services.trial_access.can_request_trial(user_id)
        if not is_blocked_user(warning.user):
            if callback.message:
                await safe_edit_message_text(
                    callback.message,
                    t("user_already_unblocked"),
                    reply_markup=user_actions_keyboard(warning.user, has_used_trial=has_used_trial, actor_role=actor.role, actor_user_id=actor.telegram_user_id),
                )
            return
        user = await services.users.unblock_user(callback.from_user.id, user_id)
        if callback.message:
            await safe_edit_message_text(
                callback.message,
                unblock_user_success_text(warning),
                reply_markup=user_actions_keyboard(user, has_used_trial=has_used_trial, actor_role=actor.role, actor_user_id=actor.telegram_user_id),
            )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:ukeys:\d+:\d+$"))
async def admin_user_keys(callback: CallbackQuery, services: Services) -> None:
    """Show a page of a user's keys."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    await safe_callback_answer(callback)
    if callback.from_user is None or callback.message is None or callback.data is None:
        return
    try:
        # Another user's keys are a superadmin's view (checked again by
        # load_list_page -> count_for_actor/list_for_actor).
        await require_superadmin(services, callback.from_user.id)
        _, _, raw_user_id, raw_page = callback.data.split(":", 3)
        user_id = int(raw_user_id)
        page = max(int(raw_page), 0)
        items, current_page, total_pages, has_next = await load_list_page(
            services,
            callback.from_user.id,
            owner_user_id=user_id,
            page=page,
            page_size=ADMIN_KEYS_PAGE_SIZE,
        )
        await safe_edit_message_text(
            callback.message,
            keys_page_text(items, current_page, viewer_user_id=callback.from_user.id, owner_user_id=user_id),
            reply_markup=keys_list_keyboard(
                items,
                page=current_page,
                has_next=has_next,
                owner_user_id=user_id,
                total_pages=total_pages,
                back_data=f"admin:user:{user_id}",
            ),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:audit(?::\d+)?$"))
async def admin_audit(callback: CallbackQuery, services: Services) -> None:
    """Show a page of the audit log."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    await safe_callback_answer(callback)
    if callback.from_user is None or callback.message is None:
        return
    page = _page_from_callback(callback.data)
    try:
        # Checked here and again by services.audit.count_all()/recent().
        await require_superadmin(services, callback.from_user.id)
        total = await services.audit.count_all(callback.from_user.id)
        total_pages = max(1, (total + AUDIT_PAGE_SIZE - 1) // AUDIT_PAGE_SIZE)
        items = await services.audit.recent(actor_user_id=callback.from_user.id, limit=AUDIT_PAGE_SIZE + 1, offset=page_offset(page, AUDIT_PAGE_SIZE))
        audit_items, has_next = split_page(items, AUDIT_PAGE_SIZE)
        actor_ids = [
            int(item["actor_user_id"])  # type: ignore[call-overload]
            for item in audit_items
            if item.get("actor_user_id") is not None
        ]
        audit_users = await services.users.users.list_by_ids(actor_ids)
        rows = []
        if page > 0:
            rows.append((t("btn_prev"), f"admin:audit:{page - 1}"))
        if has_next:
            rows.append((t("btn_next"), f"admin:audit:{page + 1}"))
        await safe_edit_message_text(
            callback.message,
            audit_page_text(audit_items, page, audit_users),
            reply_markup=_simple_nav(rows, "admin:grp:mon", page=page, total_pages=total_pages),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:stats(?::\d+)?$"))
async def admin_stats(callback: CallbackQuery, services: Services) -> None:
    """Show a page of traffic statistics across all keys."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    await safe_callback_answer(callback, t("updating_stats"))
    if callback.from_user is None or callback.message is None:
        return
    page = _page_from_callback(callback.data)
    try:
        await require_superadmin(services, callback.from_user.id)
        total = await services.traffic_stats.count_for_superadmin(callback.from_user.id)
        total_pages = max(1, (total + ADMIN_STATS_PAGE_SIZE - 1) // ADMIN_STATS_PAGE_SIZE)
        items = await services.traffic_stats.list_for_superadmin(
            callback.from_user.id,
            limit=ADMIN_STATS_PAGE_SIZE + 1,
            offset=page_offset(page, ADMIN_STATS_PAGE_SIZE),
        )
        views, has_next = split_page(items, ADMIN_STATS_PAGE_SIZE)
        rows = []
        if page > 0:
            rows.append((t("btn_prev"), f"admin:stats:{page - 1}"))
        if has_next:
            rows.append((t("btn_next"), f"admin:stats:{page + 1}"))
        await safe_edit_message_text(
            callback.message,
            admin_stats_page_text(views, page, viewer_user_id=callback.from_user.id),
            reply_markup=_simple_nav(rows, "admin:grp:mon", page=page, total_pages=total_pages),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "admin:proxy")
async def admin_proxy_combined(callback: CallbackQuery, services: Services) -> None:
    """Show combined proxy status and statistics."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    await safe_callback_answer(callback, t("updating_proxy_status"))
    if callback.from_user is None or callback.message is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        lifecycle = await services.proxy.lifecycle_stats(callback.from_user.id)
        runtime = services.proxy.runtime_stats()
        runtime_status = await services.mtproto.runtime_status()
        if runtime_status is not None:
            runtime = replace(
                runtime,
                mtproto_systemd_active=runtime_status.systemd_active,
                mtproto_port_listening=runtime_status.port_listening,
            )
        runtime = replace(runtime, mtproto_runtime_secret_count=await services.mtproto.runtime_secret_count())
        # «enabled» on this screen is the .env flag; the runtime module toggle is
        # reported next to it, so the screen agrees with «Модули протоколов».
        module_off = frozenset(
            [name for name in ("socks5", "mtproto") if not await services.modules.is_enabled(name)]
        )
        admin_stats = await services.proxy.get_admin_proxy_stats(
            callback.from_user.id,
            user_limit=ADMIN_PROXY_USER_LIMIT,
            runtime=runtime,
        )
        await safe_edit_message_text(
            callback.message,
            proxy_admin_combined_text(lifecycle, admin_stats, module_off=module_off),
            reply_markup=_simple_nav([], "admin:grp:mon"),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "admin:diagnostics")
async def admin_backend_diagnostics(callback: CallbackQuery, services: Services) -> None:
    """Run and show backend system diagnostics."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    await safe_callback_answer(callback, t("updating_diagnostics"))
    if callback.from_user is None or callback.message is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        settings = services.settings
        uninstall = getattr(services, "protocol_uninstall", None)

        def on_host(name: str) -> bool:
            # A protocol removed from the host has no unit to check: the module
            # list below reports it as removed instead of a failed service.
            return uninstall is None or not uninstall.is_uninstalled(name)

        service_names = ["vpn-bot"]
        if on_host("xray"):
            service_names.append(settings.xray_service_name)
        if on_host("awg"):
            service_names.append(f"awg-quick@{settings.awg_interface}")
        if settings.socks5_enabled and on_host("socks5"):
            service_names.append(settings.socks5_service_name)
        if settings.mtproto_enabled and on_host("mtproto"):
            service_names.append(settings.mtproto_service_name)
        if settings.hysteria2_enabled and on_host("hysteria2"):
            # The Hysteria2 data plane is two units: the auth endpoint the bot
            # feeds (vpnbot-hy2-auth) and hysteria-server itself. Check both so a
            # down hy2 data plane surfaces here exactly like Xray/AWG.
            service_names.append(settings.hysteria2_auth_service_name)
            service_names.append(settings.hysteria2_service_name)
        result = await run_bot_health(
            backend_health=services.backend_health,
            db=services.db,
            privilege_helpers_enabled=settings.privilege_helpers_enabled,
            xray_api_mode=settings.xray_apply_mode == "api",
            service_names=service_names,
        )
        disabled_modules = [m for m in await services.modules.get_all() if not m.enabled]
        await safe_edit_message_text(
            callback.message,
            system_diagnostics_text(result, disabled_modules=disabled_modules),
            reply_markup=_simple_nav([], "admin:grp:mon"),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:(issue|issuepage:\d+)$"))
async def admin_issue_choose_user(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Old «Выдать ключ пользователю» entry: now the users list.

    The panel had a second, separate list of users just for issuing a key; a key
    is issued from the user's card («Выдать ключ»), which the search reaches in
    two taps. Kept as an alias so the button in an old message still works.
    """
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    await safe_callback_answer(callback)
    if callback.from_user is None or callback.message is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        await state.clear()
        text, markup = await users_list_view(services, callback.from_user.id, _page_from_callback(callback.data))
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:issue:\d+$"))
async def admin_issue_user_selected(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Start key issuance for the chosen user by prompting for key type."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    if callback.from_user is None or callback.message is None or callback.data is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        user_id = int(callback.data.rsplit(":", 1)[-1])
        user = await services.users.get_user(user_id)
        if is_blocked_user(user):
            raise AccessDenied(t("cannot_issue_to_blocked"))
        owner_is_pending = user.role == UserRole.PENDING_USER
        await safe_callback_answer(callback)
        await state.set_state(AdminCreateKeyStates.choosing_type)
        # «Отмена» returns to the card the wizard was started from (the card
        # itself, or that user's key list — both are one tap from the card), not
        # to the root of the panel.
        await state.update_data(
            owner_user_id=user.telegram_user_id,
            owner_is_pending=owner_is_pending,
            cancel_target=f"admin:user:{user.telegram_user_id}",
        )
        text = f"{user_card_text(user)}\n\n{t('one_key_one_device')}\n\n{t('choose_key_type')}"
        # The same availability snapshot the user wizard renders from
        # (services/protocol_availability.py: .env flag AND module toggle).
        available = await current_availability(services)
        await safe_edit_message_text(
            callback.message,
            text,
            reply_markup=admin_key_type_keyboard(
                user.telegram_user_id,
                xray_enabled=Protocol.XRAY in available,
                awg_enabled=Protocol.AWG in available,
                xhttp_enabled=Protocol.XHTTP in available,
                hysteria2_enabled=Protocol.HYSTERIA2 in available,
            ),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


# Also the «Назад» of the XHTTP profile step, which is in ``waiting_xhttp_profile``:
# bound to ``choosing_type`` only, that button fell through to the stale-callback
# catch-all.
@router.callback_query(
    StateFilter(AdminCreateKeyStates.choosing_type, AdminCreateKeyStates.waiting_xhttp_profile),
    F.data.regexp(r"^admin:proto:vless:\d+$"),
)
async def admin_issue_proto_vless(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Show the VLESS transport selection (step 2) for the chosen user."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    if callback.from_user is None or callback.message is None or callback.data is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        owner_user_id = int(callback.data.rsplit(":", 1)[-1])
        data = await state.get_data()
        expected_owner_id = data.get("owner_user_id")
        if expected_owner_id is None or int(expected_owner_id) != owner_user_id:
            await state.clear()
            await safe_callback_answer(callback, t("action_stale"), show_alert=True)
            await safe_edit_message_text(callback.message, t("action_stale_msg"), reply_markup=admin_panel_keyboard(subscription_enabled=services.settings.subscription_enabled))
            return
        available = await current_availability(services)
        if Protocol.XRAY not in available:
            await safe_callback_answer(callback, t("protocol_unavailable"), show_alert=True)
            return
        await safe_callback_answer(callback)
        await state.set_state(AdminCreateKeyStates.choosing_type)
        await safe_edit_message_text(
            callback.message,
            t("choose_vless_transport"),
            reply_markup=admin_vless_transport_keyboard(owner_user_id, xhttp_enabled=Protocol.XHTTP in available),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


# Maps the admin protocol/transport callback verb to (key_type, transport).
_ADMIN_CTYPE_CHOICE: dict[str, tuple[str, str]] = {
    "awg": (VpnKeyType.AWG.value, "tcp"),
    "xray": (VpnKeyType.XRAY.value, "tcp"),
    "xhttp": (VpnKeyType.XRAY.value, "http"),
    # Hysteria2 has no transport variants; the value is unused for hy2 keys.
    "hy2": (VpnKeyType.HYSTERIA2.value, "tcp"),
}


@router.callback_query(AdminCreateKeyStates.choosing_type, F.data.regexp(r"^admin:ctype:(xray|awg|hy2|xhttp):\d+$"))
async def admin_issue_type_selected(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Record the chosen key type/transport and prompt for a note."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    if callback.from_user is None or callback.message is None or callback.data is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        _, _, verb, raw_user_id = callback.data.split(":", 3)
        key_type, transport = _ADMIN_CTYPE_CHOICE[verb]
        owner_user_id = int(raw_user_id)
        data = await state.get_data()
        expected_owner_id = data.get("owner_user_id")
        if expected_owner_id is None or int(expected_owner_id) != owner_user_id:
            await state.clear()
            await safe_callback_answer(callback, t("action_stale"), show_alert=True)
            await safe_edit_message_text(
                callback.message,
                t("action_stale_msg"),
                reply_markup=admin_panel_keyboard(subscription_enabled=services.settings.subscription_enabled),
            )
            return
        if transport == "http" and not services.settings.xray_xhttp_enabled:
            await safe_callback_answer(callback, t("vless_http_unavailable"), show_alert=True)
            return
        # A keyboard rendered before the module was switched off (or a forged
        # callback) is refused here, exactly like the user wizard does.
        if not await protocol_offered(services, key_type):
            await safe_callback_answer(callback, t("protocol_unavailable"), show_alert=True)
            return
        await safe_callback_answer(callback)
        if transport == "http":
            # VLESS (HTTP) goes through the transport-profile step before the note.
            await state.set_state(AdminCreateKeyStates.waiting_xhttp_profile)
            await state.update_data(owner_user_id=owner_user_id)
            await safe_edit_message_text(
                callback.message,
                xhttp_profile_prompt(),
                reply_markup=admin_xhttp_profile_keyboard(owner_user_id),
            )
            return
        await _admin_prompt_route_or_note(
            callback, state, services, owner_user_id, key_type=key_type, transport=transport
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def _admin_prompt_route_or_note(
    callback: CallbackQuery,
    state: FSMContext,
    services: Services,
    owner_user_id: int,
    *,
    key_type: str,
    transport: str,
    xhttp_profile: str | None = None,
) -> None:
    """The admin twin of the user wizard's step: «Подключение» or straight to the note.

    Same source as the user flow (``bot.handlers.common.offered_relays``), so the
    two wizards can never disagree on which relays are offered.
    """
    assert callback.message is not None
    await state.update_data(owner_user_id=owner_user_id, key_type=key_type, transport=transport, relay=None)
    if xhttp_profile is not None:
        await state.update_data(xhttp_profile=xhttp_profile)
    relays = offered_relays(services) if key_type in RELAY_PROTOCOLS else []
    if relays:
        await state.set_state(AdminCreateKeyStates.waiting_route)
        await safe_edit_message_text(
            callback.message,
            t("choose_relay_route"),
            reply_markup=admin_relay_route_keyboard(owner_user_id, relays),
        )
        return
    await state.set_state(AdminCreateKeyStates.waiting_note)
    await state.update_data(note_prompt_msg_id=callback.message.message_id)
    await safe_edit_message_text(
        callback.message,
        f"{t('note_create_warning')}\n\n{t('key_note_prompt')}",
        reply_markup=cancel_keyboard(),
    )


@router.callback_query(AdminCreateKeyStates.waiting_route, F.data.regexp(r"^admin:croute:(direct|\d+):\d+$"))
async def admin_issue_route(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Record «Напрямую / Через <label>» for the issued key and prompt for a note."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    if callback.from_user is None or callback.message is None or callback.data is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        _, _, route, raw_user_id = callback.data.split(":", 3)
        owner_user_id = int(raw_user_id)
        data = await state.get_data()
        expected_owner_id = data.get("owner_user_id")
        if expected_owner_id is None or int(expected_owner_id) != owner_user_id:
            await state.clear()
            await safe_callback_answer(callback, t("action_stale"), show_alert=True)
            await safe_edit_message_text(
                callback.message,
                t("action_stale_msg"),
                reply_markup=admin_panel_keyboard(subscription_enabled=services.settings.subscription_enabled),
            )
            return
        relay: str | None = None
        if route != "direct":
            # Stale-callback guard, as in the user wizard: a relay switched off or
            # deleted while this screen was open is refused here, not at the
            # service. The FSM keeps the relay's name, what the key will carry.
            chosen = chosen_relay(services, route)
            if chosen is None:
                await safe_callback_answer(callback, t("relay_unavailable"), show_alert=True)
                return
            relay = chosen.name
        await safe_callback_answer(callback)
        await state.set_state(AdminCreateKeyStates.waiting_note)
        await state.update_data(relay=relay, note_prompt_msg_id=callback.message.message_id)
        await safe_edit_message_text(
            callback.message,
            f"{t('note_create_warning')}\n\n{t('key_note_prompt')}",
            reply_markup=cancel_keyboard(),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(AdminCreateKeyStates.waiting_xhttp_profile, F.data.regexp(r"^admin:cxprof:(base|multi|antisib):\d+$"))
async def admin_issue_xhttp_profile(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Record the chosen XHTTP profile for the issued key and prompt for a note."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    if callback.from_user is None or callback.message is None or callback.data is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        _, _, profile, raw_user_id = callback.data.split(":", 3)
        owner_user_id = int(raw_user_id)
        data = await state.get_data()
        expected_owner_id = data.get("owner_user_id")
        if expected_owner_id is None or int(expected_owner_id) != owner_user_id:
            await state.clear()
            await safe_callback_answer(callback, t("action_stale"), show_alert=True)
            await safe_edit_message_text(
                callback.message,
                t("action_stale_msg"),
                reply_markup=admin_panel_keyboard(subscription_enabled=services.settings.subscription_enabled),
            )
            return
        if not services.settings.xray_xhttp_enabled:
            await safe_callback_answer(callback, t("vless_http_unavailable"), show_alert=True)
            return
        if profile not in XHTTP_PROFILE_CHOICES:
            await safe_callback_answer(callback, t("xhttp_profile_invalid"), show_alert=True)
            return
        await safe_callback_answer(callback)
        await _admin_prompt_route_or_note(
            callback,
            state,
            services,
            owner_user_id,
            key_type=VpnKeyType.XRAY.value,
            transport="http",
            xhttp_profile=profile,
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.message(AdminCreateKeyStates.waiting_note)
async def admin_issue_note(message: Message, state: FSMContext, services: Services, bot: Bot) -> None:
    """Store the note and advance to MTU or expiry selection."""
    if message.from_user is None:
        return
    if not await ensure_private_message(message, t("admin_private_only_text")):
        return
    try:
        await require_superadmin(services, message.from_user.id)
        note = _clean_note(message.text)
        try:
            # Checked here, not only by the key service at the last step: there the
            # wizard is already cleared and the note error lost it.
            normalize_note(note)
        except NoteValidationError as exc:
            await message.answer(service_error_text(exc))
            return
        data = await state.get_data()
        key_type = str(data.get("key_type") or "")
        note_prompt_msg_id = data.get("note_prompt_msg_id")
        await state.update_data(note=note)
        if note_prompt_msg_id:
            with suppress(Exception):
                await bot.delete_message(chat_id=message.chat.id, message_id=note_prompt_msg_id)
        if key_type == VpnKeyType.AWG.value:
            await state.set_state(AdminCreateKeyStates.waiting_mtu)
            await message.answer(t("mtu_prompt"), reply_markup=mtu_choice_keyboard())
        elif key_type == VpnKeyType.XRAY.value:
            await state.set_state(AdminCreateKeyStates.waiting_fp)
            await message.answer(t("fp_prompt"), reply_markup=fp_choice_keyboard())
        else:
            await state.set_state(AdminCreateKeyStates.waiting_expiry)
            await message.answer(t("expiry_prompt"), reply_markup=expiry_choice_keyboard())
    except Exception as exc:
        await state.clear()
        await answer_message_error(message, exc)


@router.callback_query(AdminCreateKeyStates.waiting_fp, F.data.regexp(r"^fp:[\w]+$"))
async def admin_issue_fp(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Store the chosen fingerprint and advance to expiry selection."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    if callback.from_user is None or callback.message is None or callback.data is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        fp = callback.data.split(":", 1)[1]
        if fp not in VALID_FINGERPRINTS:
            await safe_callback_answer(callback, t("fp_invalid"), show_alert=True)
            return
        await state.update_data(fingerprint=fp)
        await state.set_state(AdminCreateKeyStates.waiting_expiry)
        await safe_callback_answer(callback)
        await safe_edit_message_text(
            callback.message,
            t("expiry_prompt"),
            reply_markup=expiry_choice_keyboard(),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(AdminCreateKeyStates.waiting_mtu, F.data.regexp(r"^mtu:\d+$"))
async def admin_issue_mtu(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Store the chosen MTU value and advance to expiry selection."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    if callback.from_user is None or callback.message is None or callback.data is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        raw = callback.data.split(":", 1)[1]
        mtu = int(raw)
        if not is_valid_awg_mtu(mtu):
            await safe_callback_answer(callback, t("mtu_invalid", min=AWG_MTU_MIN, max=AWG_MTU_MAX), show_alert=True)
            return
        await state.update_data(mtu=mtu)
        await state.set_state(AdminCreateKeyStates.waiting_expiry)
        await safe_callback_answer(callback)
        await safe_edit_message_text(
            callback.message,
            t("expiry_prompt"),
            reply_markup=expiry_choice_keyboard(),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(AdminCreateKeyStates.waiting_mtu, F.data == "mtu:custom")
async def admin_issue_mtu_custom_request(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Prompt the admin to enter a custom MTU value."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    if callback.message is None or callback.from_user is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
    except Exception as exc:
        await answer_callback_error(callback, exc)
        return
    await safe_callback_answer(callback)
    await state.set_state(AdminCreateKeyStates.waiting_mtu_custom)
    await state.update_data(mtu_prompt_msg_id=callback.message.message_id)
    # A typed value is expected, but the step keeps a way out (it used to have
    # none but the /cancel command).
    await safe_edit_message_text(callback.message, t("mtu_custom_prompt", min=AWG_MTU_MIN, max=AWG_MTU_MAX), reply_markup=cancel_keyboard())


@router.message(AdminCreateKeyStates.waiting_mtu_custom)
async def admin_issue_mtu_custom(message: Message, state: FSMContext, services: Services, bot: Bot) -> None:
    """Validate the custom MTU input and advance to expiry selection."""
    if message.from_user is None:
        return
    if not await ensure_private_message(message, t("admin_private_only_text")):
        return
    try:
        await require_superadmin(services, message.from_user.id)
        mtu = _parse_mtu(message.text or "")
        if mtu is None:
            await message.answer(t("mtu_enter_integer", min=AWG_MTU_MIN, max=AWG_MTU_MAX))
            return
        data = await state.get_data()
        mtu_prompt_msg_id = data.get("mtu_prompt_msg_id")
        await state.update_data(mtu=mtu)
        if mtu_prompt_msg_id:
            with suppress(Exception):
                await bot.delete_message(chat_id=message.chat.id, message_id=mtu_prompt_msg_id)
        await state.set_state(AdminCreateKeyStates.waiting_expiry)
        await message.answer(t("expiry_prompt"), reply_markup=expiry_choice_keyboard())
    except Exception as exc:
        await state.clear()
        await answer_message_error(message, exc)


@router.callback_query(AdminCreateKeyStates.waiting_expiry, F.data.regexp(r"^expiry:(permanent|\d+)$"))
async def admin_issue_expiry(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Store the chosen expiry and show the key creation confirmation."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    if callback.from_user is None or callback.message is None or callback.data is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        raw = callback.data.split(":", 1)[1]
        if raw == "permanent":
            expires_at = None
        else:
            days = int(raw)
            if days < 1 or days > services.settings.key_max_trial_days:
                await safe_callback_answer(callback, t("expiry_invalid", max=services.settings.key_max_trial_days), show_alert=True)
                return
            from datetime import datetime, timedelta, timezone
            expires_at = (datetime.now(timezone.utc) + timedelta(days=days)).replace(microsecond=0).isoformat()
        await state.update_data(expires_at=expires_at)
        data = await state.get_data()
        owner_user_id = int(data["owner_user_id"])
        owner = await services.users.get_user(owner_user_id)
        key_type = str(data["key_type"])
        transport = str(data.get("transport") or "tcp")
        note = data.get("note")
        mtu = int(data["mtu"]) if data.get("mtu") is not None else None
        fingerprint = data.get("fingerprint")
        xhttp_profile = str(data.get("xhttp_profile") or "base")
        relay = str(data.get("relay") or "") or None
        await state.set_state(AdminCreateKeyStates.confirming)
        await safe_callback_answer(callback)
        await safe_edit_message_text(
            callback.message,
            create_confirm_text(key_type, note, owner=owner, expires_at=expires_at, mtu=mtu, fingerprint=fingerprint, transport=transport, profile=xhttp_profile, relay=relay),
            reply_markup=confirm_cancel_keyboard("admin:cconfirm"),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(AdminCreateKeyStates.waiting_expiry, F.data == "expiry:custom")
async def admin_issue_expiry_custom(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Prompt the admin to enter a custom number of expiry days."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    if callback.message is None or callback.from_user is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
    except Exception as exc:
        await answer_callback_error(callback, exc)
        return
    await safe_callback_answer(callback)
    await state.set_state(AdminCreateKeyStates.waiting_custom_days)
    await safe_edit_message_text(
        callback.message,
        t("expiry_custom_prompt", max=services.settings.key_max_trial_days),
        reply_markup=cancel_keyboard(),
    )


@router.message(AdminCreateKeyStates.waiting_custom_days)
async def admin_issue_custom_days(message: Message, state: FSMContext, services: Services) -> None:
    """Validate the custom expiry days input and show the confirmation."""
    if message.from_user is None:
        return
    if not await ensure_private_message(message, t("admin_private_only_text")):
        return
    try:
        await require_superadmin(services, message.from_user.id)
        text = (message.text or "").strip()
        if not text.isdigit():
            await message.answer(t("days_enter_integer", max=services.settings.key_max_trial_days))
            return
        days = int(text)
        max_days = services.settings.key_max_trial_days
        if days < 1 or days > max_days:
            await message.answer(t("days_enter_range", max=max_days))
            return
        from datetime import datetime, timedelta, timezone
        expires_at = (datetime.now(timezone.utc) + timedelta(days=days)).replace(microsecond=0).isoformat()
        await state.update_data(expires_at=expires_at)
        data = await state.get_data()
        owner_user_id = int(data["owner_user_id"])
        owner = await services.users.get_user(owner_user_id)
        key_type = str(data["key_type"])
        transport = str(data.get("transport") or "tcp")
        note = data.get("note")
        mtu = int(data["mtu"]) if data.get("mtu") is not None else None
        fingerprint = data.get("fingerprint")
        xhttp_profile = str(data.get("xhttp_profile") or "base")
        relay = str(data.get("relay") or "") or None
        await state.set_state(AdminCreateKeyStates.confirming)
        await message.answer(
            create_confirm_text(key_type, note, owner=owner, expires_at=expires_at, mtu=mtu, fingerprint=fingerprint, transport=transport, profile=xhttp_profile, relay=relay),
            reply_markup=confirm_cancel_keyboard("admin:cconfirm"),
        )
    except Exception as exc:
        await state.clear()
        await answer_message_error(message, exc)


@router.callback_query(AdminCreateKeyStates.confirming, F.data == "admin:cconfirm")
async def admin_issue_confirm(callback: CallbackQuery, state: FSMContext, services: Services, rate_limiter: RateLimiter, bot: Bot) -> None:
    """Create the key for the chosen user and deliver its configuration."""
    if callback.from_user is None or callback.message is None:
        return
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    try:
        async with _key_issue_locks.lock(callback.from_user.id):
            data = await state.get_data()
            if "owner_user_id" not in data or "key_type" not in data:
                # A concurrent confirm already consumed this flow (double-tap), or
                # the session expired: don't issue a second key.
                await safe_callback_answer(callback, t("action_stale"), show_alert=True)
                return
            owner_user_id = int(data["owner_user_id"])
            key_type = str(data["key_type"])
            transport = str(data.get("transport") or "tcp")
            note = data.get("note")
            expires_at: str | None = data.get("expires_at")
            mtu = int(data["mtu"]) if data.get("mtu") is not None else None
            fingerprint: str | None = data.get("fingerprint")
            xhttp_profile = str(data.get("xhttp_profile") or "base")
            relay: str | None = str(data.get("relay") or "") or None
            owner_is_pending = bool(data.get("owner_is_pending", False))
            owner = await services.users.get_user(owner_user_id)
            await require_superadmin(services, callback.from_user.id)
            if is_blocked_user(owner):
                raise AccessDenied(t("cannot_issue_to_blocked"))
            profile = TelegramUserProfile(owner.telegram_user_id, owner.username, owner.first_name)
            rate_limiter.check(callback.from_user.id, "key_create", 20)
            # A relay switched off or deleted while the confirm screen was open is
            # refused before the wizard is cleared, so the admin sees why.
            if relay:
                require_relay_for_issue(services.relays.snapshot, relay)
            await state.clear()
            await safe_callback_answer(callback, t("creating_key"))
            if key_type == VpnKeyType.XRAY.value:
                result = await services.xray.create_xray_key(
                    callback.from_user.id, profile, note,
                    expires_at=expires_at,
                    allow_pending_owner=owner_is_pending,
                    fingerprint=fingerprint,
                    transport=transport,
                    xhttp_profile=xhttp_profile,
                    relay=relay,
                )
            elif key_type == VpnKeyType.AWG.value:
                result = await services.awg.create_awg_key(
                    callback.from_user.id, profile, note,
                    expires_at=expires_at,
                    allow_pending_owner=owner_is_pending,
                    mtu=mtu,
                )
            elif key_type == VpnKeyType.HYSTERIA2.value:
                result = await services.hysteria.issue(
                    callback.from_user.id, profile, note,
                    expires_at=expires_at,
                    allow_pending_owner=owner_is_pending,
                    relay=relay,
                )
            else:
                await safe_edit_message_text(callback.message, t("key_unknown_type"))
                return
            await safe_edit_message_text(
                callback.message,
                result.config_text,
                reply_markup=key_actions_keyboard(result.key, owner_user_id=result.key.owner_user_id),
            )
            plain_awg_config: str | None = None
            qr_content, document = await config_delivery(services, callback.from_user.id, result.key, audit=False)
            if result.key.key_type == VpnKeyType.AWG:
                # Same string that becomes the .conf upload and the QR; also handed
                # to the pending-owner delivery below.
                plain_awg_config = qr_content
            await send_config_with_qr(
                callback.message,
                state,
                entity_id=result.key.id,
                qr_content=qr_content,
                document=document,
            )
            if owner_is_pending:
                await _deliver_key_to_pending_user(
                    bot, result, owner_user_id, plain_awg_config=plain_awg_config, language=owner.language
                )
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def _deliver_key_to_pending_user(
    bot: Bot, result: Any, user_id: int, plain_awg_config: str | None = None, language: str | None = None
) -> None:
    """The issued key for a PENDING owner, in the owner's language (the issuing
    admin's locale is the one active here)."""
    try:
        with i18n.use_locale(language):
            await _send_pending_owner_key(bot, result, user_id, plain_awg_config)
    except Exception:
        logger.warning("Failed to deliver key to PENDING user %s", user_id, exc_info=True)


async def _send_pending_owner_key(bot: Bot, result: Any, user_id: int, plain_awg_config: str | None) -> None:
    if result.key.key_type == VpnKeyType.AWG:
        await bot.send_message(
            user_id,
            t("admin_delivered_awg", id=result.key.id, config_text=result.config_text),
        )
        if plain_awg_config is not None:
            filename = awg_config_filename(result.key)
            await bot.send_document(
                user_id,
                document=BufferedInputFile(plain_awg_config.encode("utf-8"), filename=filename),
            )
    else:
        key = "admin_delivered_hysteria2" if result.key.key_type == VpnKeyType.HYSTERIA2 else "admin_delivered_xray"
        await bot.send_message(
            user_id,
            t(key, id=result.key.id, config_text=result.config_text),
        )


@router.callback_query(F.data.regexp(r"^admin:trial(?::\d+)?$"))
async def admin_trial_list(callback: CallbackQuery, services: Services) -> None:
    """Show the paginated list of pending trial access requests."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    await safe_callback_answer(callback)
    if callback.from_user is None or callback.message is None:
        return
    page = _page_from_callback(callback.data)
    try:
        await require_superadmin(services, callback.from_user.id)
        total = await services.trial_access.count_pending_requests(callback.from_user.id)
        total_pages = max(1, (total + ADMIN_PAGE_SIZE - 1) // ADMIN_PAGE_SIZE)
        items = await services.trial_access.list_pending_requests(
            callback.from_user.id,
            limit=ADMIN_PAGE_SIZE + 1,
            offset=page_offset(page, ADMIN_PAGE_SIZE),
        )
        requests, has_next = split_page(items, ADMIN_PAGE_SIZE)
        if not requests:
            await safe_edit_message_text(
                callback.message,
                t("trial_no_pending"),
                reply_markup=_simple_nav([], "admin:grp:people"),
            )
            return
        lines = [t("trial_list_title")]
        for req in requests:
            lines.append(f"#{req.id} — tg{req.telegram_user_id} ({req.key_type.value.upper()})")
        keyboard: list[list[InlineKeyboardButton]] = []
        for req in requests:
            keyboard.append([
                InlineKeyboardButton(text=f"{t('btn_approve')} #{req.id}", callback_data=f"admin:trial:approve:{req.id}"),
                InlineKeyboardButton(text=f"{t('btn_reject')} #{req.id}", callback_data=f"admin:trial:reject:{req.id}"),
            ])
        if page > 0 or has_next:
            nav: list[InlineKeyboardButton] = []
            if page > 0:
                nav.append(InlineKeyboardButton(text=t("btn_prev"), callback_data=f"admin:trial:{page - 1}"))
            nav.append(InlineKeyboardButton(text=f"{page + 1} / {total_pages}", callback_data="noop"))
            if has_next:
                nav.append(InlineKeyboardButton(text=t("btn_next"), callback_data=f"admin:trial:{page + 1}"))
            keyboard.append(nav)
        keyboard.append([InlineKeyboardButton(text=t("btn_back"), callback_data="admin:grp:people")])
        await safe_edit_message_text(
            callback.message,
            "\n".join(lines),
            reply_markup=InlineKeyboardMarkup(inline_keyboard=keyboard),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:trial:approve:\d+$"))
async def admin_trial_approve(callback: CallbackQuery, services: Services) -> None:
    """Approve the selected pending trial access request."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    if callback.from_user is None or callback.message is None or callback.data is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        request_id = int(callback.data.rsplit(":", 1)[-1])
        await safe_callback_answer(callback, t("processing"))
        await services.trial_access.approve_trial_request(callback.from_user.id, request_id)
        await safe_edit_message_text(
            callback.message,
            t("trial_approved_msg"),
            reply_markup=_simple_nav([], "admin:trial"),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:trial:reject:\d+$"))
async def admin_trial_reject(callback: CallbackQuery, services: Services) -> None:
    """Reject the selected pending trial access request."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    if callback.from_user is None or callback.message is None or callback.data is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        request_id = int(callback.data.rsplit(":", 1)[-1])
        await safe_callback_answer(callback, t("processing"))
        await services.trial_access.reject_trial_request(callback.from_user.id, request_id)
        await safe_edit_message_text(
            callback.message,
            t("trial_rejected_msg"),
            reply_markup=_simple_nav([], "admin:trial"),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:trial:reset:\d+$"))
async def admin_trial_reset_confirm(callback: CallbackQuery, services: Services) -> None:
    """Ask before giving the user their trial back."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    if callback.from_user is None or callback.message is None or callback.data is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        user_id = int(callback.data.rsplit(":", 1)[-1])
        user = await services.users.get_user(user_id)
        await safe_callback_answer(callback)
        await safe_edit_message_text(
            callback.message,
            t("trial_reset_confirm", user=h(user.username or str(user.telegram_user_id))),
            reply_markup=user_action_confirm_keyboard(f"admin:trial:reset:{user_id}:ok", user_id),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:trial:reset:\d+:ok$"))
async def admin_trial_reset(callback: CallbackQuery, services: Services) -> None:
    """Reset a user's trial quota and refresh their user card (confirmed)."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    if callback.from_user is None or callback.message is None or callback.data is None:
        return
    try:
        actor = await require_superadmin(services, callback.from_user.id)
        user_id = int(callback.data.split(":")[3])
        await safe_callback_answer(callback, t("trial_quota_resetting"))
        await services.trial_access.admin_reset_trial_quota(callback.from_user.id, user_id)
        user = await services.users.get_user(user_id)
        await safe_edit_message_text(
            callback.message,
            t("trial_quota_reset"),
            reply_markup=user_actions_keyboard(user, has_used_trial=False, actor_role=actor.role, actor_user_id=actor.telegram_user_id),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:unote:\d+$"))
async def admin_edit_user_note(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Prompt the admin to enter a new note for the selected user."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    await safe_callback_answer(callback)
    if callback.from_user is None or callback.message is None or callback.data is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        user_id = int(callback.data.rsplit(":", 1)[-1])
        user = await services.users.get_user(user_id)
        await state.set_state(AdminEditUserNoteStates.waiting_note)
        await state.update_data(
            target_user_id=user_id,
            note_prompt_msg_id=callback.message.message_id,
            cancel_target=f"admin:user:{user_id}",
        )
        current = t("admin_unote_current", note=h(user.note)) if user.note else ""
        await safe_edit_message_text(
            callback.message,
            t("admin_unote_prompt", user_id=user_id, current=current),
            reply_markup=cancel_keyboard(),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.message(AdminEditUserNoteStates.waiting_note)
async def admin_edit_user_note_input(message: Message, state: FSMContext, services: Services, bot: Bot) -> None:
    """Save the admin-entered note and re-render the user card."""
    if message.from_user is None:
        return
    if not await ensure_private_message(message, t("admin_private_only_text")):
        return
    try:
        await require_superadmin(services, message.from_user.id)
        data = await state.get_data()
        user_id = int(data["target_user_id"])
        note_prompt_msg_id = data.get("note_prompt_msg_id")
        try:
            await services.notes.update_user_note(message.from_user.id, user_id, message.text)
        except NoteValidationError as exc:
            # The prompt (with «Отмена») stays and so does the step: type it again.
            await message.answer(service_error_text(exc))
            return
        if note_prompt_msg_id:
            with suppress(Exception):
                await bot.delete_message(chat_id=message.chat.id, message_id=note_prompt_msg_id)
        await state.clear()
        text, markup = await user_card_view(services, message.from_user.id, user_id)
        await message.answer(text, reply_markup=markup)
    except Exception as exc:
        await state.clear()
        await answer_message_error(message, exc)


@router.callback_query(F.data == "admin:backup")
async def admin_backup_confirm(callback: CallbackQuery, services: Services) -> None:
    """Ask before the backup: it sends the database to every admin."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    if callback.from_user is None or callback.message is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        if not services.offsite_backup.enabled:
            await safe_callback_answer(callback, t("backup_disabled"), show_alert=True)
            return
        await safe_callback_answer(callback)
        await safe_edit_message_text(
            callback.message,
            t("backup_confirm", count=len(services.settings.admin_ids)),
            reply_markup=backup_confirm_keyboard(),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "admin:backup:ok")
async def admin_backup_now(callback: CallbackQuery, services: Services, bot: Bot) -> None:
    """Trigger an on-demand offsite backup and send it to admins (confirmed)."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    if callback.from_user is None or callback.message is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        if not services.offsite_backup.enabled:
            await safe_callback_answer(
                callback,
                t("backup_disabled"),
                show_alert=True,
            )
            return
        await safe_callback_answer(callback, t("backup_creating"))
        result = await services.offsite_backup.send_to_admins(bot, services.settings.admin_ids)
        recovery = await services.offsite_backup.send_recovery_to_admins(bot, services.settings.admin_ids)
        system = await services.offsite_backup.send_system_to_admins(bot, services.settings.admin_ids)
        if recovery is None:
            text = t("backup_sent", success=result["success"], failed=result["failed"])
        else:
            text = t(
                "backup_sent_with_recovery",
                success=result["success"],
                failed=result["failed"],
                recovery_success=recovery["success"],
                recovery_failed=recovery["failed"],
            )
        # Appended rather than folded into the strings above so the existing two
        # outcomes keep their exact wording when the system bundle is off or empty.
        if system is not None:
            text += "\n" + t(
                "backup_sent_system_suffix",
                system_success=system["success"],
                system_failed=system["failed"],
            )
        await safe_edit_message_text(callback.message, text, reply_markup=admin_group_keyboard("ops"))
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def _safe_notify(bot: Bot, services: Services, user_id: int, key: str) -> None:
    """Send the *key* notice to another user, in that user's language."""
    try:
        with i18n.use_locale(await recipient_locale(services, user_id)):
            text = t(key)
        await bot.send_message(user_id, text)
    except Exception:
        logger.warning("Failed to notify user %s", user_id, exc_info=True)


def _page_from_callback(data: str | None) -> int:
    if not data:
        return 0
    last = data.split(":")[-1]
    try:
        return max(min(int(last), MAX_PAGE), 0) if last.isdigit() else 0
    except (ValueError, OverflowError):
        return 0


def _clean_note(value: str | None) -> str | None:
    if value is None:
        return None
    note = value.strip()
    return None if note in {"", "-"} else note


def _parse_schedule_time(text: str) -> str | None:
    """Parse "DD.MM.YYYY HH:MM" Moscow time (UTC+3) to UTC ISO string. Returns None if invalid or in the past."""
    from datetime import datetime, timezone, timedelta
    text = text.strip()
    try:
        dt_msk = datetime.strptime(text, "%d.%m.%Y %H:%M")
    except ValueError:
        return None
    msk_tz = timezone(timedelta(hours=3))
    dt_utc = dt_msk.replace(tzinfo=msk_tz).astimezone(timezone.utc)
    if dt_utc <= datetime.now(timezone.utc):
        return None
    return dt_utc.replace(microsecond=0).isoformat()


def _parse_mtu(text: str) -> int | None:
    text = text.strip()
    if not text.isdigit():
        return None
    value = int(text)
    # The same bounds as the user wizard and create_awg_key (AWG_MTU_MIN, Z03-011).
    return value if is_valid_awg_mtu(value) else None


async def _show_announcement_batches(callback: CallbackQuery, services: Services, *, prefix: str | None = None) -> None:
    if callback.from_user is None or callback.message is None:
        return
    batches = await services.announcements.list_incomplete_batches(callback.from_user.id, limit=10)
    text = announcement_batches_text(batches)
    if prefix:
        text = f"{prefix}\n\n{text}"
    await safe_edit_message_text(
        callback.message,
        text,
        reply_markup=announcement_batches_keyboard(batches),
    )


def _simple_nav(
    rows: list[tuple[str, str]],
    back_data: str,
    *,
    page: int | None = None,
    total_pages: int | None = None,
) -> InlineKeyboardMarkup:
    keyboard = []
    if rows:
        nav = [InlineKeyboardButton(text=text, callback_data=data) for text, data in rows]
        if page is not None and total_pages is not None:
            counter = InlineKeyboardButton(text=f"{page + 1} / {total_pages}", callback_data="noop")
            insert_pos = 1 if page > 0 else 0
            nav.insert(insert_pos, counter)
        keyboard.append(nav)
    keyboard.append([InlineKeyboardButton(text=t("btn_back"), callback_data=back_data)])
    return InlineKeyboardMarkup(inline_keyboard=keyboard)
