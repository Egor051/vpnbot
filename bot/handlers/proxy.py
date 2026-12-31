
import secrets
from typing import Any

from aiogram import F, Router

from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery

from bot.availability import current_availability
from bot.container import Services
from bot.formatters import main_menu_text, proxy_access_text, user_proxy_stats_text
from bot.fsm.states import ProxyStates
from bot.handlers.common import access_for_screen, answer_callback_error, main_menu_markup, profile_from_tg
from bot.keyboards.proxy import proxy_back_keyboard, proxy_confirm_keyboard, proxy_menu_keyboard
from bot.messages import safe_callback_answer, safe_edit_message_text
from bot.private_chat import ensure_private_callback
from bot.progress import working
from bot.rate_limit import RateLimiter
from i18n import t
from models.enums import ProxyAccessType
from services.protocol_availability import Protocol
from services.user_locks import UserLockManager

router = Router()
_proxy_confirm_locks = UserLockManager()


@router.callback_query(F.data.in_({"proxy:show", "proxy:menu"}))
async def show_proxy(callback: CallbackQuery, services: Services) -> None:
    """Show the proxy menu via callback."""
    if not await ensure_private_callback(callback):
        return
    await safe_callback_answer(callback)
    if callback.from_user is None or callback.message is None:
        return
    try:
        text, markup = await _proxy_menu_view(services, callback.from_user.id)
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.in_({"proxy:get:socks5", "proxy:get:mtproto"}))
async def proxy_get_prompt(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Prompt the user to confirm requesting a SOCKS5 or MTProto proxy."""
    if not await ensure_private_callback(callback):
        return
    if callback.from_user is None or callback.message is None or callback.data is None:
        return
    try:
        access_type = callback.data.rsplit(":", 1)[-1]
        accesses = await services.proxy.list_user_accesses(callback.from_user.id)
        if _has_access(accesses, access_type):
            await safe_callback_answer(callback)
            text, markup = await _proxy_menu_view(services, callback.from_user.id, accesses=accesses)
            await safe_edit_message_text(callback.message, text, reply_markup=markup)
            return
        socks5_on = services.settings.socks5_enabled and await services.modules.is_enabled("socks5")
        mtproto_on = services.settings.mtproto_enabled and await services.modules.is_enabled("mtproto")
        if access_type == ProxyAccessType.SOCKS5.value and not socks5_on:
            text, markup = await _proxy_menu_view(services, callback.from_user.id, accesses=accesses)
            await safe_callback_answer(callback, t("socks5_unavailable"), show_alert=True)
            await safe_edit_message_text(callback.message, text, reply_markup=markup)
            return
        if access_type == ProxyAccessType.MTPROTO.value and not mtproto_on:
            text, markup = await _proxy_menu_view(services, callback.from_user.id, accesses=accesses)
            await safe_callback_answer(callback, t("mtproto_unavailable"), show_alert=True)
            await safe_edit_message_text(callback.message, text, reply_markup=markup)
            return
        nonce = secrets.token_urlsafe(8)
        await state.set_state(ProxyStates.confirming)
        await state.update_data(proxy_type=access_type, nonce=nonce)
        await safe_callback_answer(callback)
        await safe_edit_message_text(
            callback.message,
            _confirm_text(access_type, getattr(services.settings, "mtproto_mode", "static")),
            reply_markup=proxy_confirm_keyboard(access_type, nonce),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "proxy:stats")
async def proxy_stats(callback: CallbackQuery, services: Services) -> None:
    """Show the user's proxy usage statistics."""
    if not await ensure_private_callback(callback):
        return
    await safe_callback_answer(callback)
    if callback.from_user is None or callback.message is None:
        return
    try:
        stats = await services.proxy.get_user_proxy_stats(callback.from_user.id)
        await safe_edit_message_text(
            callback.message,
            user_proxy_stats_text(stats, await current_availability(services)),
            reply_markup=proxy_back_keyboard(),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^proxy:confirm:(socks5|mtproto):[-_A-Za-z0-9]+$"))
async def proxy_confirm(callback: CallbackQuery, state: FSMContext, services: Services, rate_limiter: RateLimiter) -> None:
    """Issue the requested proxy access after confirmation."""
    if not await ensure_private_callback(callback):
        return
    if callback.from_user is None or callback.message is None or callback.data is None:
        return
    try:
        _prefix, _confirm, access_type, nonce = callback.data.split(":", 3)
        async with _proxy_confirm_locks.lock(callback.from_user.id):
            data = await state.get_data()
            accesses = await services.proxy.list_user_accesses(callback.from_user.id)
            stale = data.get("proxy_type") != access_type or data.get("nonce") != nonce
            if stale and _has_access(accesses, access_type):
                await state.clear()
                await safe_callback_answer(callback)
                text, markup = await _proxy_menu_view(services, callback.from_user.id, accesses=accesses)
                await safe_edit_message_text(callback.message, text, reply_markup=markup)
                return
            if stale and not _has_access(accesses, access_type):
                await state.clear()
                await safe_callback_answer(callback, t("proxy_action_stale"), show_alert=True)
                await safe_edit_message_text(
                    callback.message,
                    t("proxy_stale_retry"),
                    reply_markup=proxy_back_keyboard(),
                )
                return

            # The module may have been switched off since the prompt was shown: the
            # services check only the .env flag, so ask again here, the same way
            # the menu does, before anything is created on the backend.
            protocol = Protocol.SOCKS5 if access_type == ProxyAccessType.SOCKS5.value else Protocol.MTPROTO
            if protocol not in await current_availability(services):
                await state.clear()
                unavailable = "socks5_unavailable" if protocol is Protocol.SOCKS5 else "mtproto_unavailable"
                await safe_callback_answer(callback, t(unavailable), show_alert=True)
                text, markup = await _proxy_menu_view(services, callback.from_user.id, accesses=accesses)
                await safe_edit_message_text(callback.message, text, reply_markup=markup)
                return

            # Cooldown before a real backend issuance (creates a Dante Linux user
            # or manages an MTProxy secret). Checked before clearing state so a
            # throttled retry keeps the same valid nonce.
            rate_limiter.check(callback.from_user.id, "proxy_issue", 10)
            await state.clear()
            await safe_callback_answer(callback)
            profile = profile_from_tg(callback.from_user)
            async with working(callback.message, t("proxy_run_title"), t("proxy_step_create")) as view:
                if access_type == ProxyAccessType.SOCKS5.value:
                    await services.socks5.issue_socks5_proxy(callback.from_user.id, profile)
                elif access_type == ProxyAccessType.MTPROTO.value:
                    await services.mtproto.issue_mtproto_proxy(callback.from_user.id, profile)
                else:
                    await view.result(t("proxy_unknown_type"), proxy_back_keyboard())
                    return

            text, markup = await _proxy_menu_view(services, callback.from_user.id)
            await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "proxy:cancel")
async def proxy_cancel(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Cancel the proxy request flow and return to the proxy menu."""
    if not await ensure_private_callback(callback):
        return
    await state.clear()
    await safe_callback_answer(callback, t("proxy_cancelled"))
    if callback.from_user is None or callback.message is None:
        return
    try:
        text, markup = await _proxy_menu_view(services, callback.from_user.id)
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "proxy:back")
async def proxy_back(callback: CallbackQuery, services: Services) -> None:
    """Return from the proxy menu to the main menu."""
    if not await ensure_private_callback(callback):
        return
    await safe_callback_answer(callback)
    if callback.from_user is None or callback.message is None:
        return
    try:
        await services.users.require_approved_or_admin(callback.from_user.id)
        await safe_edit_message_text(
            callback.message,
            main_menu_text(callback.from_user),
            reply_markup=await main_menu_markup(services, callback.from_user.id),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def _proxy_menu_view(services: Services, user_id: int, accesses: list[Any] | None = None) -> tuple[str, Any]:
    if accesses is None:
        accesses = await services.proxy.list_user_accesses(user_id)
    available = await current_availability(services)
    socks5_on = Protocol.SOCKS5 in available
    mtproto_on = Protocol.MTPROTO in available
    # An access of a proxy that is off (MTPROTO_ENABLED=false, the module off) is not
    # shown: a stale MTProto card with its t.me/proxy links next to SOCKS5 reads as a
    # Telegram proxy that works.
    shown = {ProxyAccessType.SOCKS5: socks5_on, ProxyAccessType.MTPROTO: mtproto_on}
    accesses = [access for access in accesses if shown.get(access.access_type, True)]
    if not accesses and not socks5_on and not mtproto_on:
        text = t("proxy_unavailable")
    elif not accesses:
        text = t("proxy_no_accesses")
    else:
        text = proxy_access_text(accesses, await access_for_screen(services, user_id))
    return text, proxy_menu_keyboard(
        accesses,
        socks5_enabled=socks5_on,
        mtproto_enabled=mtproto_on,
    )


def _has_access(accesses: list[Any], access_type: str) -> bool:
    for access in accesses:
        value = getattr(access, "access_type", None)
        if getattr(value, "value", value) == access_type:
            return True
    return False


def _confirm_text(access_type: str, mtproto_mode: str = "static") -> str:
    if access_type == ProxyAccessType.SOCKS5.value:
        return t("proxy_confirm_socks5")
    if mtproto_mode == "managed":
        return t("proxy_confirm_mtproto_managed")
    return t("proxy_confirm_mtproto_static")
