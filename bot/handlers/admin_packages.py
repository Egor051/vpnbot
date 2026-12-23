"""«📦 Пакеты» — the OS packages of the main server and the relays (docs/packages.md).

SUPERADMIN only. The callbacks are bot/packages_views.py's list. The main server's upgrade
is a run of the wizard's ``packages`` mode — its plan (a fresh check), then «✅ Применить»
(bot/handlers/admin_wizard.py), both behind TOTP ``wizard_packages``; a relay's upgrade
starts on the relay (TOTP ``packages_relay``) and its report lands in this message
(services/packages.py follows it, across the bot's restart). While another relay is upgraded
the screen says which one and offers the queue button; a start that is refused after the screen
said «запускается» puts the reason in its place. The setting is TOTP
``packages_settings``: ``auto_security`` installs without asking.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import cast

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.container import Services
from bot.guards import require_superadmin
from bot.handlers.common import answer_callback_error, service_error_text, show_callback_error
from bot.messages import safe_callback_answer, safe_edit_message_text
from bot.packages_views import (
    WINDOW_STARTS,
    back_keyboard,
    host_keyboard,
    host_text,
    mode_label,
    packages_keyboard,
    packages_text,
    queue_offer,
    queued_text,
)
from bot.private_chat import ensure_private_callback
from bot.totp_gate import require_totp
from bot.wizard_views import mode_title, run_view
from i18n import t
from models.dto import WizardRun
from services.errors import InvalidOperation, ServiceError
from services.packages import MODES, WINDOW_HOURS, HostPackages, PackagesService, RunningChain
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
            host = await service.refresh_relay(callback.from_user.id, int(target), name) or host
            notice = t("packages_refreshed")
        except Exception as exc:
            if not isinstance(exc, ServiceError):
                logger.exception("The packages check of relay %s broke off", target)
            notice = t("packages_refresh_failed", error=h(service_error_text(exc)))
        await safe_edit_message_text(callback.message, host_text(host, name, notice), reply_markup=host_keyboard(host, target))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "pkg:chk:main")
async def packages_check_main(callback: CallbackQuery, services: Services) -> None:
    """A fresh check of the main server: a wizard run that only checks (nothing to confirm)."""
    try:
        if not await _guard(callback, services):
            return
        service = _service(services)
        assert callback.from_user is not None and callback.message is not None
        actor, chat, message = callback.from_user.id, callback.message.chat.id, callback.message.message_id
        await _main_run(callback, services, lambda: service.check_main(actor, chat_id=chat, message_id=message))
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def _main_run(callback: CallbackQuery, services: Services, start: Callable[[], Awaitable[WizardRun]]) -> None:
    """A run of the wizard's ``packages`` mode; the screen becomes its message."""
    wizard = _wizard(services)
    active = await wizard.active()
    if active is not None:
        await safe_callback_answer(callback, t("wizard_already_running", id=active.id, mode=mode_title(active.mode)),
                                   show_alert=True)
        return
    async with wizard.exclusive():
        run = await start()
        await safe_callback_answer(callback, t("wizard_started", id=run.id))
        text, markup = run_view(run, await wizard.snapshot(run.id))
        await safe_edit_message_text(cast(Message, callback.message), text, reply_markup=markup)


def _is_its_message(callback: CallbackQuery, running: RunningChain) -> bool:
    return (callback.message is not None and running.message_id == callback.message.message_id
            and running.chat_id == callback.message.chat.id)


async def _offer_queue(callback: CallbackQuery, service: PackagesService, running: RunningChain, target: str,
                       relay_ids: list[int], scope: str, *, repair: bool) -> None:
    """A relay is upgraded now: which one, and the queue button for *relay_ids*."""
    if _is_its_message(callback, running):
        # A second press under the run's own progress: that message stays the run's.
        await safe_callback_answer(callback, t("packages_relay_busy", name=running.relay), show_alert=True)
        return
    names = {relay.id: relay.name for relay, _ in await service.relays_overview()}
    text, markup = queue_offer(running, names, relay_ids, target, scope, repair=repair)
    await safe_callback_answer(callback)
    await safe_edit_message_text(callback.message, text, reply_markup=markup)


async def _start_relays(callback: CallbackQuery, service: PackagesService, target: str, relay_ids: list[int], scope: str, *,
                        starting: str, repair: bool = False) -> None:
    """The upgrade on *relay_ids*. A refusal is seen: before «запускается» as the queue's
    offer, after it — in that text's place (never a message that hangs)."""
    assert callback.from_user is not None and callback.message is not None
    running = await service.running_chain()
    if running is not None:
        await _offer_queue(callback, service, running, target, relay_ids, scope, repair=repair)
        return
    await safe_callback_answer(callback)
    await safe_edit_message_text(callback.message, starting)
    try:
        await service.start_relays(callback.from_user.id, relay_ids, scope, chat_id=callback.message.chat.id,
                                   message_id=callback.message.message_id, repair=repair)
    except Exception as exc:
        # Another start was a moment earlier: the same offer.
        busy = isinstance(exc, InvalidOperation) and exc.key == "packages_relay_busy"
        running = await service.running_chain() if busy else None
        if running is None:
            await show_callback_error(callback, exc, back_keyboard())
        elif not _is_its_message(callback, running):
            await _offer_queue(callback, service, running, target, relay_ids, scope, repair=repair)


@router.callback_query(F.data.regexp(r"^pkg:(go|fix):(main|[1-9][0-9]{0,9}):(security|all)$"))
async def packages_go(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """The upgrade of one host: main — the wizard's plan; a relay — started there. ``fix``:
    «🩹 Доделать» — `dpkg --configure -a` before it."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None and callback.from_user is not None and callback.message is not None
        _p, what, target, scope = callback.data.split(":")
        repair = what == "fix"
        service = _service(services)
        if target == "main":
            if await _wizard(services).active() is None and not await require_totp(
                    callback, state, services, action="wizard_packages"):
                return
            actor, chat, message = callback.from_user.id, callback.message.chat.id, callback.message.message_id
            await _main_run(callback, services, lambda: service.start_main(
                actor, scope, chat_id=chat, message_id=message, repair=repair))
            return
        if not await require_totp(callback, state, services, action="packages_relay"):
            return
        _host_now, name = await _host(service, target)
        text = "packages_relay_repairing" if repair else "packages_relay_started"
        await _start_relays(callback, service, target, [int(target)], scope, repair=repair,
                            starting=t(text, name=h(name), scope=t(f"packages_scope_{scope}")))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^pkg:all:(security|all)$"))
async def packages_all_relays(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Every relay, one at a time (the service puts the hub last); the progress edits this message."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None
        scope = callback.data.rsplit(":", 1)[-1]
        service = _service(services)
        ids = sorted(relay.id for relay, _ in await service.relays_overview())
        if not ids:
            await safe_callback_answer(callback, t("packages_no_relays"), show_alert=True)
            return
        if not await require_totp(callback, state, services, action="packages_relay"):
            return
        await _start_relays(callback, service, "all", ids, scope,
                            starting=t("packages_relays_started", n=len(ids), scope=t(f"packages_scope_{scope}")))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^pkg:q:(all|[1-9][0-9]{0,9}):(security|all)(:fix)?$"))
async def packages_queue(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """The queue button: after the relay that is upgraded now (it ended meanwhile: started at once)."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None and callback.from_user is not None and callback.message is not None
        parts = callback.data.split(":")
        target, scope, repair = parts[2], parts[3], len(parts) > 4
        service = _service(services)
        if target == "all":
            ids = sorted(relay.id for relay, _ in await service.relays_overview())
        else:
            await _host(service, target)  # still ours
            ids = [int(target)]
        if not await require_totp(callback, state, services, action="packages_relay"):
            return
        if await service.running_chain() is None:
            await _start_relays(callback, service, target, ids, scope, repair=repair,
                                starting=t("packages_relays_started", n=len(ids), scope=t(f"packages_scope_{scope}")))
            return
        queued = await service.enqueue(callback.from_user.id, ids, scope, chat_id=callback.message.chat.id,
                                       message_id=callback.message.message_id, repair=repair)
        await safe_callback_answer(callback)
        if queued.running:  # "": the chain ended a moment ago and they run now — their progress comes here
            await safe_edit_message_text(callback.message, queued_text(queued, scope), reply_markup=back_keyboard())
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
