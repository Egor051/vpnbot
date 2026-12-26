
import logging
import re

from aiogram import F, Router
from aiogram.types import CallbackQuery, InaccessibleMessage, Message

from bot.container import Services
from bot.formatters import dashboard_text, server_status_text
from bot.guards import require_superadmin
from bot.handlers.common import answer_callback_error
from bot.keyboards.admin import dashboard_keyboard, server_status_keyboard
from bot.messages import (
    edit_message_for_refresh,
    message_target_key,
    safe_callback_answer,
    safe_edit_message_text,
)
from bot.private_chat import ensure_private_callback
from bot.progress import reading
from i18n import t

router = Router()
logger = logging.getLogger(__name__)


async def _render_dashboard(callback: CallbackQuery, services: Services) -> None:
    if callback.from_user is None or callback.message is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        async with reading(callback.message, t("read_title_dashboard")):
            snapshot = await services.dashboard.build_snapshot()
        await safe_edit_message_text(
            callback.message,
            dashboard_text(snapshot),
            reply_markup=dashboard_keyboard(),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "admin:dashboard")
async def admin_dashboard(callback: CallbackQuery, services: Services) -> None:
    """Open the admin live dashboard."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    await safe_callback_answer(callback)
    await _render_dashboard(callback, services)


@router.callback_query(F.data == "admin:dashboard:refresh")
async def admin_dashboard_refresh(callback: CallbackQuery, services: Services) -> None:
    """Refresh the admin live dashboard in place."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    await safe_callback_answer(callback)
    await _render_dashboard(callback, services)


async def _render_server_status(callback: CallbackQuery, services: Services) -> None:
    if callback.from_user is None or callback.message is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        async with reading(callback.message, f"<b>{t('server_status_title')}</b>"):
            status = await services.server_status.snapshot_averaged()
            online = await services.online_clients.get()
        await safe_edit_message_text(
            callback.message,
            server_status_text(status, online),
            reply_markup=server_status_keyboard(services.server_status.detailed),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


def _start_server_status_auto_refresh(callback: CallbackQuery, services: Services) -> None:
    """Keep the server-status card live: re-render it every few seconds for as long
    as it is on screen — no lifetime cap (services/auto_refresh.py).

    The loop belongs to the user who opened the card and ends when they leave it:
    any other button or screen of theirs (bot/middlewares/live_refresh.py, and the
    ``admin:panel`` / section handlers that replace this very message), the message
    deleted or no longer editable, the user no longer a superadmin. Re-opening the
    card (or «Подробно») restarts it: one loop per message, ever."""
    message = callback.message
    user = callback.from_user
    if user is None or message is None or isinstance(message, InaccessibleMessage):
        return
    key = message_target_key(message)
    if key is None:
        return
    user_id = user.id

    async def refresh() -> bool:
        try:
            await require_superadmin(services, user_id)
        except Exception:
            logger.info("server status auto-refresh: user %s is no longer a superadmin; the card stops", user_id)
            return False
        # A failed snapshot is a transient tick failure: the loop skips it and the
        # card stays (services/auto_refresh.py).
        status = await services.server_status.snapshot_averaged()
        online = await services.online_clients.get()
        return await edit_message_for_refresh(
            message,
            server_status_text(status, online),
            reply_markup=server_status_keyboard(services.server_status.detailed),
        )

    services.auto_refresh.start(key, refresh=refresh, owner=user_id)


def stop_server_status_auto_refresh(message: Message | InaccessibleMessage | None, services: Services) -> None:
    """Cancel the auto-refresh loop bound to ``message`` (used when navigating away)."""
    key = message_target_key(message)
    if key is not None:
        services.auto_refresh.cancel(key)


@router.callback_query(F.data == "admin:server_status")
async def admin_server_status(callback: CallbackQuery, services: Services) -> None:
    """Open the real-time server status panel."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    if callback.from_user is None:
        return
    # Enforce the superadmin gate before any side-effect: the auto-refresh loop
    # touches the host, so a forged callback must not reach it just because it
    # renders nothing.
    try:
        await require_superadmin(services, callback.from_user.id)
    except Exception as exc:
        await answer_callback_error(callback, exc)
        return
    await safe_callback_answer(callback)
    # The network window is the shared sampler's (Z04-035, option b): opening the
    # panel only reads it, so another admin's card keeps its minute.
    await _render_server_status(callback, services)
    _start_server_status_auto_refresh(callback, services)


# "detailed:on" / "detailed:off" set that state; "toggle_detailed" is the button of
# panels rendered before the target went into the data: it re-renders, changes nothing.
_DETAILED_CALLBACK = re.compile(r"^admin:server_status:(?:detailed:(on|off)|toggle_detailed)$")


@router.callback_query(F.data.regexp(_DETAILED_CALLBACK))
async def admin_server_status_toggle_detailed(callback: CallbackQuery, services: Services) -> None:
    """Set detailed-metrics collection (load average, uptime, network history).

    The button names the state it sets (Z04-036), so a double tap or a stale
    button is idempotent. Persists the state to the DB and sets the sampler's
    in-memory flag so background collection starts/stops immediately, then
    re-renders the panel.
    """
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    if callback.from_user is None:
        return
    match = _DETAILED_CALLBACK.fullmatch(callback.data or "")
    if match is None:
        await safe_callback_answer(callback, t("invalid_callback_btn"), show_alert=True)
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        target = match.group(1)
        new_state = target == "on"
        if target is not None and new_state != services.server_status.detailed:
            await services.server_status_settings.set_detailed(new_state)
            services.server_status.set_detailed(new_state)
    except Exception as exc:
        await answer_callback_error(callback, exc)
        return
    await safe_callback_answer(callback)
    await _render_server_status(callback, services)
    _start_server_status_auto_refresh(callback, services)
