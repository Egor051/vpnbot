
import logging
from io import BytesIO

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from bot.container import Services
from bot.fsm.states import WarpConfigStates
from bot.guards import require_superadmin
from bot.handlers.common import answer_callback_error, answer_message_error
from bot.keyboards.warp_keyboard import (
    warp_action_confirm_keyboard,
    warp_delete_confirm_keyboard,
    warp_main_keyboard,
    warp_settings_keyboard,
    warp_upload_keyboard,
    with_iface_restart,
)
from bot.messages import safe_callback_answer, safe_edit_message_text
from bot.private_chat import ensure_private_callback, ensure_private_message
from bot.progress import working
from bot.rate_limit import RateLimitExceeded, RateLimiter
from bot.totp_gate import require_totp, still_elevated
from i18n import t
from services.service_text import say
from utils.formatting import code, h
from warp.config_validator import WarpConfigError, validate_amnezia_config
from warp.manager import WarpManager
from warp.split_manager import SplitStatus
from warp.state import WarpState

router = Router()
logger = logging.getLogger(__name__)

_SEP = "─────────────────────────"
_MAX_CONFIG_BYTES = 64 * 1024


# ── text builders ──────────────────────────────────────────────────────────


def _split_routes_value(split_status: SplitStatus) -> str:
    """Render the «Маршруты» line from the split-routing status.

    marker=on  & table==list → «✅ Активны (N CIDR)»
    marker=off & table empty → «⚪ Выключены (все direct)»
    drift (table ≠ intent)   → «⚠️ Рассинхрон …» shown as-is, never an error
    """
    if not split_status.in_sync:
        table = "?" if split_status.n_table is None else str(split_status.n_table)
        return t(
            "warp_routes_drift",
            marker=t("dashboard_warp_on" if split_status.intended_state == "on" else "dashboard_warp_off"),
            table=table,
            count=split_status.n_list,
        )
    if split_status.intended_state == "on":
        base = t("warp_routes_active", count=split_status.n_list)
    else:
        base = t("warp_routes_off")
    # in_sync is True here — but when the table could not be read it is an
    # "assumed in sync", not a verified one. Flag that so the panel never presents
    # an unproven state as confirmed.
    if split_status.n_table is None:
        return f"{base} {t('warp_routes_unverified')}"
    return base


def warp_main_text(
    state: WarpState, split_status: SplitStatus, *, last_error: str | None = None
) -> str:
    lines = [t("warp_title"), _SEP]
    if not state.config_present:
        lines.append(t("warp_status_disabled"))
        lines.append("")
        lines.append(t("warp_intro"))
        lines.append("")
        lines.append(t("warp_no_config_hint"))
    else:
        # Tunnel is an observer-only signal (systemd owns the interface) and is
        # independent of the split on/off state.
        lines.append(
            f"{t('warp_label_tunnel')} {t('warp_tunnel_up') if split_status.tunnel_up else t('warp_tunnel_down')}"
        )
        lines.append(f"{t('warp_label_routes')} {_split_routes_value(split_status)}")
        lines.append("")
        lines.append(t("warp_routes_hint"))
    if last_error:
        lines.append("")
        lines.append(t("warp_last_error", error=h(say(last_error))))
    return "\n".join(lines)


def warp_settings_text(state: WarpState) -> str:
    kill_value = t("warp_killswitch_on") if state.kill_switch else t("warp_killswitch_off")
    lines = [
        t("warp_settings_title"),
        _SEP,
        f"{t('warp_settings_config')} {code(state.config_path)}",
        f"{t('warp_settings_iface')} {code(state.interface_name)}",
        f"{t('warp_settings_routes')} {state.routes_count}",
        f"{t('warp_settings_killswitch')} {kill_value}",
        "",
        t("warp_killswitch_hint"),
    ]
    return "\n".join(lines)


async def _render_main(callback: CallbackQuery, services: Services) -> None:
    state = await services.warp.get_state()
    split_status = await services.warp_split.status()
    await safe_edit_message_text(
        callback.message,
        warp_main_text(state, split_status, last_error=services.warp.last_error),
        reply_markup=warp_main_keyboard(state, split_status),
    )


# ── navigation ─────────────────────────────────────────────────────────────


@router.callback_query(F.data == "admin:warp")
async def warp_panel(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Show the WARP main screen (live status from WarpState, no new probes)."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    await safe_callback_answer(callback)
    if callback.from_user is None or callback.message is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        await state.clear()
        await _render_main(callback, services)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "admin:warp:settings")
async def warp_settings(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Show the WARP settings screen.

    It is also «Назад» of «Заменить конфиг», so it leaves a pending upload: with
    the waiting state kept, the next document sent would still replace the live
    WARP config after the admin had walked away from the upload.
    """
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    await safe_callback_answer(callback)
    if callback.from_user is None or callback.message is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        if await state.get_state() == WarpConfigStates.waiting_config.state:
            await state.clear()
        warp_state = await services.warp.get_state()
        await safe_edit_message_text(
            callback.message,
            warp_settings_text(warp_state),
            reply_markup=warp_settings_keyboard(warp_state),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(
    F.data.in_(
        {"admin:warp:killswitch:toggle", "admin:warp:disable", "admin:warp:restart", "admin:warp:iface_restart"}
    )
)
async def warp_action_confirm(callback: CallbackQuery, services: Services) -> None:
    """Ask before a WARP action that changes where traffic goes.

    Turning the routes off, re-running them, and flipping the kill-switch used to
    happen on the first tap. The same callbacks now open this confirmation; the
    action runs on ``…:ok``.
    """
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    if callback.from_user is None or callback.message is None or callback.data is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        action = callback.data.removeprefix("admin:warp:")
        if action == "killswitch:toggle":
            state = await services.warp.get_state()
            text = t("warp_killswitch_off_confirm") if state.kill_switch else t("warp_killswitch_on_confirm")
        else:
            text = t(f"warp_{action}_confirm")
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, text, reply_markup=warp_action_confirm_keyboard(action))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "admin:warp:killswitch:toggle:ok")
async def warp_killswitch_toggle(
    callback: CallbackQuery, services: Services, rate_limiter: RateLimiter | None = None,
    state: FSMContext | None = None,
) -> None:
    """Flip the WARP kill-switch (fail-closed on tunnel-down) and re-render settings.

    Dangerous (TOTP): with the kill-switch off a tunnel that goes down lets the WARP
    prefixes out directly; with it on, they are dropped."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    if callback.from_user is None or callback.message is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        if not await require_totp(callback, state, services, action="warp_killswitch"):
            return
        if rate_limiter is not None:
            rate_limiter.check(callback.from_user.id, "warp_toggle", 10)
        current = await services.warp.get_state()
        await services.warp.set_kill_switch(not current.kill_switch)
        await safe_callback_answer(callback)
        new_state = await services.warp.get_state()
        await safe_edit_message_text(
            callback.message,
            warp_settings_text(new_state),
            reply_markup=warp_settings_keyboard(new_state),
        )
    except RateLimitExceeded as exc:
        await answer_callback_error(callback, exc)
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── enable / disable / restart ─────────────────────────────────────────────


@router.callback_query(F.data == "admin:warp:enable")
async def warp_enable(
    callback: CallbackQuery, services: Services, rate_limiter: RateLimiter | None = None,
    state: FSMContext | None = None,
) -> None:
    """Turn split ROUTING on: reconcile table T → saved list (never touches the tunnel)."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    if callback.from_user is None or callback.message is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        if not await require_totp(callback, state, services, action="warp_routes"):
            return
        if rate_limiter is not None:
            rate_limiter.check(callback.from_user.id, "warp_toggle", 10)
        await safe_callback_answer(callback)
        async with working(callback.message, t("warp_title"), t("warp_step_routes_on"), handled=(Exception,)):
            await services.warp_split.enable()
        await _render_main(callback, services)
    except RateLimitExceeded as exc:
        await answer_callback_error(callback, exc)
    except Exception as exc:
        # Re-render so the operator sees the failure banner alongside the controls.
        await _safe_render_after_error(callback, services)
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "admin:warp:disable:ok")
async def warp_disable(
    callback: CallbackQuery, services: Services, rate_limiter: RateLimiter | None = None,
    state: FSMContext | None = None,
) -> None:
    """Turn split ROUTING off: reconcile table T → empty (all direct); list preserved."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    if callback.from_user is None or callback.message is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        if not await require_totp(callback, state, services, action="warp_routes"):
            return
        if rate_limiter is not None:
            rate_limiter.check(callback.from_user.id, "warp_toggle", 10)
        await safe_callback_answer(callback)
        async with working(callback.message, t("warp_title"), t("warp_step_routes_off"), handled=(Exception,)):
            await services.warp_split.disable()
        await _render_main(callback, services)
    except Exception as exc:
        await _safe_render_after_error(callback, services)
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "admin:warp:restart:ok")
async def warp_restart(
    callback: CallbackQuery, services: Services, rate_limiter: RateLimiter | None = None,
    state: FSMContext | None = None,
) -> None:
    """Restart split ROUTING: off-reconcile then on-reconcile (final state: on)."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    if callback.from_user is None or callback.message is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        if not await require_totp(callback, state, services, action="warp_routes"):
            return
        if rate_limiter is not None:
            rate_limiter.check(callback.from_user.id, "warp_toggle", 10)
        # The restart verb always ends ON. With the routes off it would switch
        # them on under the label of a restart, so it is refused: «Включить» is
        # the button for that.
        if (await services.warp_split.status()).intended_state != "on":
            await safe_callback_answer(callback, t("warp_restart_routes_off"), show_alert=True)
            await _render_main(callback, services)
            return
        await safe_callback_answer(callback)
        async with working(callback.message, t("warp_title"), t("warp_step_routes_restart"), handled=(Exception,)):
            await services.warp_split.restart_routes()
        await _render_main(callback, services)
    except Exception as exc:
        await _safe_render_after_error(callback, services)
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "admin:warp:iface_restart:ok")
async def warp_iface_restart(
    callback: CallbackQuery, services: Services, rate_limiter: RateLimiter | None = None,
    state: FSMContext | None = None,
) -> None:
    """Restart the systemd unit of the tunnel so a new config takes effect (observer mode)."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    if callback.from_user is None or callback.message is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        if not await require_totp(callback, state, services, action="warp_config"):
            return
        if rate_limiter is not None:
            rate_limiter.check(callback.from_user.id, "warp_toggle", 10)
        await safe_callback_answer(callback)
        async with working(callback.message, t("warp_title"), t("warp_step_iface"), handled=(Exception,)):
            await services.warp.restart_interface()
        warp_state = await services.warp.get_state()
        split_status = await services.warp_split.status()
        await safe_edit_message_text(
            callback.message,
            f"{t('warp_iface_restarted', unit=services.warp.interface_unit)}\n\n"
            f"{warp_main_text(warp_state, split_status, last_error=services.warp.last_error)}",
            reply_markup=warp_main_keyboard(warp_state, split_status),
        )
    except Exception as exc:
        await _safe_render_after_error(callback, services)
        await answer_callback_error(callback, exc)


# ── config upload ──────────────────────────────────────────────────────────


@router.callback_query(F.data.in_({"admin:warp:upload", "admin:warp:replace"}))
async def warp_upload_start(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Prompt the admin to send the AmneziaWG config as a document.

    ``admin:warp:replace`` is «Заменить конфиг» in the WARP settings: the same
    upload, whose «Назад» returns to the settings it was started from.
    """
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    await safe_callback_answer(callback)
    if callback.from_user is None or callback.message is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        # The tunnel's config decides where WARP traffic exits: dangerous (TOTP).
        if not await require_totp(callback, state, services, action="warp_config"):
            return
        back = "admin:warp:settings" if callback.data == "admin:warp:replace" else "admin:warp"
        await state.set_state(WarpConfigStates.waiting_config)
        await state.update_data(cancel_target=back)
        await safe_edit_message_text(
            callback.message,
            t("warp_upload_prompt"),
            reply_markup=warp_upload_keyboard(back),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.message(WarpConfigStates.waiting_config)
async def warp_upload_receive(message: Message, state: FSMContext, services: Services, bot: Bot, rate_limiter: RateLimiter | None = None) -> None:
    """Validate and install an uploaded AmneziaWG config.

    The config carries the tunnel's PrivateKey: the message with it is deleted as soon
    as it is read (or refused)."""
    if message.from_user is None:
        return
    if not await ensure_private_message(message, t("admin_private_only_text")):
        return
    try:
        await require_superadmin(services, message.from_user.id)
        upload_keyboard = warp_upload_keyboard(str((await state.get_data()).get("cancel_target") or "admin:warp"))
        if not await still_elevated(services, message.from_user.id):
            await state.clear()
            if message.document is not None:
                await _delete_secret(message)
            await message.answer(t("relay_reauth"), reply_markup=upload_keyboard)
            return
        if rate_limiter is not None:
            rate_limiter.check(message.from_user.id, "warp_upload", 30)
        document = message.document
        if document is None:
            # A config pasted as text carries the tunnel's PrivateKey just like the
            # file does, and must not stay in the chat either.
            if "privatekey" in (message.text or message.caption or "").lower():
                await _delete_secret(message)
            await message.answer(t("warp_upload_not_document"), reply_markup=upload_keyboard)
            return
        if (document.file_size or 0) > _MAX_CONFIG_BYTES:
            await _delete_secret(message)
            await message.answer(t("warp_upload_too_large"), reply_markup=upload_keyboard)
            return
        try:
            buffer = BytesIO()
            try:
                await bot.download(document, destination=buffer)
            finally:
                await _delete_secret(message)
            if len(buffer.getvalue()) > _MAX_CONFIG_BYTES:
                await message.answer(t("warp_upload_too_large"), reply_markup=upload_keyboard)
                return
            config_text = buffer.getvalue().decode("utf-8")
        except (UnicodeDecodeError, ValueError):
            await message.answer(t("warp_upload_read_failed"), reply_markup=upload_keyboard)
            return
        try:
            validate_amnezia_config(config_text)
        except WarpConfigError as exc:
            await message.answer(
                t("warp_config_invalid", error=h(say(str(exc)))),
                reply_markup=upload_keyboard,
            )
            return
        async with working(message, t("warp_title"), t("warp_step_install"), reply=True) as view:
            count = await services.warp.install_config(config_text)
        await state.clear()
        new_state = await services.warp.get_state()
        split_status = await services.warp_split.status()
        installed, keyboard = installed_report(
            services.warp, count, warp_main_keyboard(new_state, split_status)
        )
        await view.result(
            f"{installed}\n\n"
            f"{warp_main_text(new_state, split_status, last_error=services.warp.last_error)}",
            keyboard,
        )
    except Exception as exc:
        await state.clear()
        await answer_message_error(message, exc)


# ── delete config ──────────────────────────────────────────────────────────


@router.callback_query(F.data == "admin:warp:delete")
async def warp_delete_confirm(callback: CallbackQuery, services: Services) -> None:
    """Ask the admin to confirm deleting the WARP config."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    await safe_callback_answer(callback)
    if callback.from_user is None or callback.message is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        await safe_edit_message_text(
            callback.message,
            t("warp_delete_confirm"),
            reply_markup=warp_delete_confirm_keyboard(),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "admin:warp:delete:confirm")
async def warp_delete(
    callback: CallbackQuery, services: Services, rate_limiter: RateLimiter | None = None,
    state: FSMContext | None = None,
) -> None:
    """Delete the WARP config and disable the module."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    if callback.from_user is None or callback.message is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        if not await require_totp(callback, state, services, action="warp_config"):
            return
        if rate_limiter is not None:
            rate_limiter.check(callback.from_user.id, "warp_toggle", 10)
        await safe_callback_answer(callback)
        async with working(callback.message, t("warp_title"), t("warp_step_delete")):
            await services.warp.delete_config()
        warp_state = await services.warp.get_state()
        split_status = await services.warp_split.status()
        await safe_edit_message_text(
            callback.message,
            f"{t('warp_deleted')}\n\n{warp_main_text(warp_state, split_status, last_error=services.warp.last_error)}",
            reply_markup=warp_main_keyboard(warp_state, split_status),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


def installed_report(
    warp: WarpManager, count: int, keyboard: InlineKeyboardMarkup
) -> tuple[str, InlineKeyboardMarkup]:
    """The line that reports an installed config, and the keyboard to go with it.

    In observer mode systemd owns the tunnel: the file is written, but the
    interface keeps the old config until its unit restarts, so «installed»
    would be untrue (audit Z11-033). The panel says so and offers the restart
    when the bot may do it, or names the command when it may not.
    """
    if not warp.observer_mode:
        return t("warp_config_installed", count=count), keyboard
    if warp.can_restart_interface():
        text = t("warp_config_saved_observer_button", count=count, unit=warp.interface_unit)
        return text, with_iface_restart(keyboard)
    return t("warp_config_saved_observer_manual", count=count, unit=warp.interface_unit), keyboard


async def _delete_secret(message: Message) -> None:
    """A message that carries a secret (the WARP config's PrivateKey) leaves the chat."""
    try:
        await message.delete()
    except Exception:
        logger.warning("WARP: the message with the config could not be deleted — delete it by hand")


async def _safe_render_after_error(callback: CallbackQuery, services: Services) -> None:
    try:
        await _render_main(callback, services)
    except Exception:
        logger.debug("Failed to re-render WARP panel after error", exc_info=True)
