"""«🗓 Расписание», the maintenance window and «🕒 Часовой пояс» (services/schedule.py,
services/display_zone.py, docs/timezone.md) — superadmins, private chat.

* ``sched:menu`` — the window, every server's scheduled reboot, the backup and the daily checks,
  in the display zone; ``sched:fix`` — a window that meets a reboot moves to the nearest free one.
* ``pkg:win`` — every start of a window as a list; ``pkg:wl:<hours>`` — for another length;
  ``pkg:ws:<start>:<hours>`` — take it (*start*: the hour, UTC — a button means the same moment
  whatever the zone is by then). A window that meets a reboot is refused by the service.
* ``tz:menu`` / ``tz:set:<minutes>`` / ``tz:other`` + a typed zone — the zone people see.
"""

from __future__ import annotations

from datetime import datetime
from typing import cast

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.container import Services
from bot.fsm.states import DisplayZoneStates
from bot.geo import schedule_text
from bot.guards import require_superadmin
from bot.handlers.common import answer_callback_error, answer_message_error, service_error_text
from bot.messages import safe_callback_answer, safe_edit_message_text
from bot.packages_views import mode_text, window_text
from bot.private_chat import ensure_private_callback, ensure_private_message
from bot.schedule_views import (
    backup_line,
    schedule_screen,
    window_screen,
    zone_cancel_keyboard,
    zone_name,
    zone_screen,
)
from bot.totp_gate import require_totp
from i18n import t
from services.display_zone import DisplayZoneService
from services.errors import InvalidOperation, ServiceError
from services.packages import PackagesService
from services.schedule import daily_timers, nearest_free, window_conflicts
from utils.display_time import clock_range, offset_zone
from utils.formatting import h

router = Router()


def _packages(services: Services) -> PackagesService:
    service = getattr(services, "packages", None)
    if service is None:
        raise ServiceError("пакеты ОС не подключены", key="packages_unavailable")
    return cast(PackagesService, service)


def _zones(services: Services) -> DisplayZoneService:
    service = getattr(services, "display_zone", None)
    if service is None:
        raise ServiceError("часовой пояс не подключён", key="tz_unavailable")
    return cast(DisplayZoneService, service)


async def _guard(callback: CallbackQuery, services: Services) -> bool:
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return False
    if callback.from_user is None or callback.message is None or callback.data is None:
        return False
    await require_superadmin(services, callback.from_user.id)
    return True


# ── «🗓 Расписание» ──────────────────────────────────────────────────────────
async def _backup(services: Services) -> str:
    backup = getattr(services, "full_backup", None)
    if backup is None:
        return backup_line(0, None, None)
    every, last, following = await backup.schedule()
    return backup_line(every, last, following)


async def _geo(services: Services) -> str:
    geo = getattr(services, "geo", None)
    state = await geo.state() if geo is not None else None
    return schedule_text(state) if state is not None and state.on else ""


async def _show_schedule(callback: CallbackQuery, services: Services, notice: str = "") -> None:
    packages = _packages(services)
    settings = await packages.settings()
    text, markup = schedule_screen(settings, mode_text(settings.mode, await packages.mode_idle()), await packages.reboots(), await _backup(services),
                                   daily_timers(datetime.now().astimezone().utcoffset()), notice, await _geo(services))
    await safe_edit_message_text(callback.message, text, reply_markup=markup)


@router.callback_query(F.data == "sched:menu")
async def schedule_menu(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        await state.clear()
        await safe_callback_answer(callback)
        await _show_schedule(callback, services)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "sched:fix")
async def schedule_fix(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """The window to the nearest hour that meets no reboot."""
    try:
        if not await _guard(callback, services):
            return
        if not await require_totp(callback, state, services, action="packages_settings"):
            return
        settings = await _packages(services).fix_window(callback.from_user.id)
        await safe_callback_answer(callback, t("sched_fixed"))
        await _show_schedule(callback, services, t("packages_window_set", window=window_text(settings)))
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── the maintenance window ───────────────────────────────────────────────────
async def _show_window(callback: CallbackQuery, services: Services, hours: int | None = None, notice: str = "") -> None:
    packages = _packages(services)
    settings = await packages.settings()
    text, markup = window_screen(settings, hours or settings.window_hours, await packages.reboots(), notice)
    await safe_edit_message_text(callback.message, text, reply_markup=markup)


@router.callback_query(F.data.in_({"pkg:win", "pkg:winh"}) | F.data.regexp(r"^pkg:wl:(?:1|2|3|4|6)$"))
async def window_menu(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """The list; the buttons of old messages (they moved the window by one step) open it too."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None
        await state.clear()
        await safe_callback_answer(callback)
        hours = int(callback.data.rsplit(":", 1)[-1]) if callback.data.startswith("pkg:wl:") else None
        await _show_window(callback, services, hours)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^pkg:ws:(?:\d|1\d|2[0-3]):(?:1|2|3|4|6)$"))
async def window_set(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Take one of the list (TOTP: the bot installs by itself in the window)."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None
        start, hours = (int(part) for part in callback.data.split(":")[2:])
        packages = _packages(services)
        slots = await packages.reboots()
        busy = window_conflicts(start, hours, slots)
        if busy:
            free = nearest_free(start, hours, slots)
            offer = "" if free is None else " " + t("sched_conflict_free", window=clock_range(free * 60, hours * 60))
            reason = service_error_text(InvalidOperation("", key="packages_window_busy",
                                                         params={"names": ", ".join(slot.name for slot in busy)}))
            await safe_callback_answer(callback, reason + offer, show_alert=True)
            return
        if not await require_totp(callback, state, services, action="packages_settings"):
            return
        settings = await packages.set_window(callback.from_user.id, start, hours)
        said = t("packages_window_set", window=window_text(settings))
        await safe_callback_answer(callback, said)
        await _show_window(callback, services, hours, "✅ " + said)
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── «🕒 Часовой пояс» ────────────────────────────────────────────────────────
@router.callback_query(F.data == "tz:menu")
async def zone_menu(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        await state.clear()
        await safe_callback_answer(callback)
        text, markup = zone_screen()
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^tz:set:-?\d{1,3}$"))
async def zone_set(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None
        try:
            chosen = offset_zone(int(callback.data.rsplit(":", 1)[-1]))
        except ValueError:
            raise InvalidOperation("нет такого часового пояса", key="tz_bad", params={"value": callback.data[7:]}) from None
        await state.clear()
        await _zones(services).set(callback.from_user.id, chosen.key)
        await safe_callback_answer(callback, t("tz_set", zone=zone_name()))
        text, markup = zone_screen("✅ " + t("tz_set", zone=h(zone_name())))
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "tz:other")
async def zone_other(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        await state.set_state(DisplayZoneStates.zone)
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, t("tz_ask"), reply_markup=zone_cancel_keyboard())
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.message(DisplayZoneStates.zone)
async def zone_input(message: Message, state: FSMContext, services: Services) -> None:
    try:
        if not await ensure_private_message(message, t("admin_private_only_text")) or message.from_user is None:
            return
        await require_superadmin(services, message.from_user.id)
        try:
            await _zones(services).set(message.from_user.id, message.text or "")
        except InvalidOperation as exc:
            await message.answer(h(service_error_text(exc)), reply_markup=zone_cancel_keyboard())
            return
        await state.clear()
        text, markup = zone_screen("✅ " + t("tz_set", zone=h(zone_name())))
        await message.answer(text, reply_markup=markup)
    except Exception as exc:
        await answer_message_error(message, exc)
