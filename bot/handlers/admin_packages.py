"""«📦 Пакеты» — the OS packages of the main server and the relays (docs/packages.md).

SUPERADMIN only. The callbacks are bot/packages_views.py's list. The main server's upgrade
is a run of the wizard's ``packages`` mode — its plan (a fresh check), then «✅ Применить»
(bot/handlers/admin_wizard.py), both behind TOTP ``wizard_packages``; a relay's upgrade
starts on the relay (TOTP ``packages_relay``) and its report lands in this message
(services/packages.py follows it, across the bot's restart). The setting is TOTP
``packages_settings``: ``auto_security`` installs without asking.
"""

from __future__ import annotations

import logging
from typing import cast

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.container import Services
from bot.guards import require_superadmin
from bot.handlers.common import answer_callback_error, service_error_text
from bot.messages import safe_callback_answer, safe_edit_message_text
from bot.packages_views import (
    WINDOW_STARTS,
    host_keyboard,
    host_text,
    mode_label,
    packages_keyboard,
    packages_text,
)
from bot.private_chat import ensure_private_callback
from bot.totp_gate import require_totp
from bot.wizard_views import mode_title, run_view
from i18n import t
from services.errors import ServiceError
from services.packages import MODES, WINDOW_HOURS, HostPackages, PackagesService
from services.wizard import WizardService
from utils.formatting import h

logger = logging.getLogger(__name__)
router = Router()


def _service(services: Services) -> PackagesService:
    service = getattr(services, "packages", None)
    if service is None:
        raise ServiceError("пакеты ОС не подключены", key="packages_unavailable")
    return cast(PackagesService, service)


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


async def _show_menu(callback: CallbackQuery, service: PackagesService, notice: str | None = None) -> None:
    main = await service.main()
    relays = await service.relays_overview()
    settings = await service.settings()
    await safe_edit_message_text(callback.message, packages_text(main, relays, settings, notice),
                                 reply_markup=packages_keyboard(main, relays, settings))


async def _host(service: PackagesService, target: str) -> tuple[HostPackages | None, str]:
    if target == "main":
        return await service.main(), "main"
    for relay, host in await service.relays_overview():
        if str(relay.id) == target:
            return host, relay.name
    raise ServiceError("relay не найден", key="err_relay_not_found")


@router.callback_query(F.data == "pkg:menu")
async def packages_menu(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        await state.clear()
        await safe_callback_answer(callback)
        await _show_menu(callback, _service(services))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^pkg:h:(main|[1-9][0-9]{0,9})$"))
async def packages_host(callback: CallbackQuery, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None
        target = callback.data.rsplit(":", 1)[-1]
        host, name = await _host(_service(services), target)
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, host_text(host, name), reply_markup=host_keyboard(host, target))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^pkg:chk:([1-9][0-9]{0,9})$"))
async def packages_check_relay(callback: CallbackQuery, services: Services) -> None:
    """A fresh check on a relay (apt-get update there: up to a few minutes)."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None and callback.from_user is not None
        target = callback.data.rsplit(":", 1)[-1]
        service = _service(services)
        host, name = await _host(service, target)
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, t("packages_refreshing", name=h(name)))
        try:
            # The check that just ran, not the agent's last status (it has it next poll).
            host = await service.refresh_relay(callback.from_user.id, int(target), name) or host
            notice = t("packages_refreshed")
        except ServiceError as exc:
            notice = t("packages_refresh_failed", error=h(service_error_text(exc)))
        await safe_edit_message_text(callback.message, host_text(host, name, notice), reply_markup=host_keyboard(host, target))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^pkg:go:(main|[1-9][0-9]{0,9}):(security|all)$"))
async def packages_go(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """The upgrade of one host: main — the wizard's plan; a relay — started there."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None and callback.from_user is not None and callback.message is not None
        _p, _g, target, scope = callback.data.split(":")
        service = _service(services)
        if target == "main":
            wizard = _wizard(services)
            active = await wizard.active()
            if active is not None:
                await safe_callback_answer(callback, t("wizard_already_running", id=active.id, mode=mode_title(active.mode)),
                                           show_alert=True)
                return
            if not await require_totp(callback, state, services, action="wizard_packages"):
                return
            async with wizard.exclusive():
                run = await service.start_main(callback.from_user.id, scope, chat_id=callback.message.chat.id,
                                               message_id=callback.message.message_id)
                await safe_callback_answer(callback, t("wizard_started", id=run.id))
                text, markup = run_view(run, await wizard.snapshot(run.id))
                await safe_edit_message_text(cast(Message, callback.message), text, reply_markup=markup)
            return
        if not await require_totp(callback, state, services, action="packages_relay"):
            return
        _host_now, name = await _host(service, target)
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, t("packages_relay_started", name=h(name),
                                                         scope=t(f"packages_scope_{scope}")))
        await service.start_relays(callback.from_user.id, [int(target)], scope, chat_id=callback.message.chat.id,
                                   message_id=callback.message.message_id)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^pkg:all:(security|all)$"))
async def packages_all_relays(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Every relay, one at a time; each one's report edits this message."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None and callback.from_user is not None and callback.message is not None
        scope = callback.data.rsplit(":", 1)[-1]
        service = _service(services)
        relays = [relay for relay, _ in await service.relays_overview()]
        if not relays:
            await safe_callback_answer(callback, t("packages_no_relays"), show_alert=True)
            return
        if not await require_totp(callback, state, services, action="packages_relay"):
            return
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, t("packages_relays_started", n=len(relays),
                                                         scope=t(f"packages_scope_{scope}")))
        # The edges first, a hub last: the relays behind it are reached through it.
        ordered = sorted(relays, key=lambda r: (r.is_hub, r.id))
        await service.start_relays(callback.from_user.id, [r.id for r in ordered], scope,
                                   chat_id=callback.message.chat.id, message_id=callback.message.message_id)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.in_({"pkg:mode", "pkg:win", "pkg:winh"}))
async def packages_settings(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """The mode / the window's start / its length: the next value (TOTP: auto installs without asking)."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None and callback.from_user is not None
        if not await require_totp(callback, state, services, action="packages_settings"):
            return
        service = _service(services)
        current = await service.settings()
        if callback.data == "pkg:mode":
            nxt = MODES[(MODES.index(current.mode) + 1) % len(MODES)]
            settings = await service.set_mode(callback.from_user.id, nxt)
            answer = t("packages_mode_set", mode=mode_label(settings.mode))
        elif callback.data == "pkg:win":
            start = next((s for s in WINDOW_STARTS if s > current.window_start), WINDOW_STARTS[0])
            settings = await service.set_window(callback.from_user.id, start, current.window_hours)
            answer = t("packages_window_set", window=settings.window_text)
        else:
            hours = next((x for x in WINDOW_HOURS if x > current.window_hours), WINDOW_HOURS[0])
            settings = await service.set_window(callback.from_user.id, current.window_start, hours)
            answer = t("packages_window_set", window=settings.window_text)
        await safe_callback_answer(callback, answer)
        await _show_menu(callback, service)
    except Exception as exc:
        await answer_callback_error(callback, exc)
