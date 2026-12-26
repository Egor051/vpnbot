"""«⬆️ Обновить все серверы» (services/fleet.py, bot/fleet_views.py, docs/fleet-update.md).

* ``flt:menu`` — the servers and their versions (a run that is open: its message); ``flt:ntf:<0|1>``
  — the notice of new releases; ``flt:pick`` / ``flt:one:<id>`` — «Выбрать серверы»;
* ``flt:all`` / ``flt:plan`` — the plan; ``flt:go:<tag>:<its servers>`` — the ONE confirmation of the whole run
  (TOTP ``fleet_update``: the code on the plan is it);
* ``flt:stp:<run>:<0|1>`` stop after the current server · ``flt:rty:<run>`` try again or go on ·
  ``flt:skp:<run>`` leave this one out · ``flt:end:<run>``: the confirmed run's own buttons, no code
  again (they hold for a day).

SUPERADMIN only, every handler checks it.
"""

from __future__ import annotations

import logging
from typing import cast

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot.container import Services
from bot.fleet_views import (
    go_data,
    menu_keyboard,
    menu_text,
    pick_keyboard,
    pick_text,
    plan_keyboard,
    plan_text,
)
from bot.guards import require_superadmin
from bot.handlers.common import answer_callback_error, service_error_text
from bot.messages import safe_callback_answer, safe_edit_message_text
from bot.private_chat import ensure_private_callback
from bot.progress import reading
from bot.totp_gate import Resume, register_resume, require_totp_in_place
from i18n import t
from services.errors import ServiceError
from services.fleet import MAIN_ID, FleetError, FleetService
from utils.formatting import h

router = Router()
logger = logging.getLogger(__name__)


def _service(services: Services) -> FleetService:
    if services.fleet is None:
        raise ServiceError("нет службы обновления серверов", key="wizard_unavailable")
    return services.fleet


async def _guard(callback: CallbackQuery, services: Services) -> bool:
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return False
    if callback.from_user is None or callback.message is None or callback.data is None:
        return False
    await require_superadmin(services, callback.from_user.id)
    return True


async def _show(message: object, text: str, markup: InlineKeyboardMarkup) -> None:
    await safe_edit_message_text(message, text, reply_markup=markup)  # type: ignore[arg-type]


def _place(callback: CallbackQuery) -> tuple[int, int]:
    message = cast(Message, callback.message)
    return message.chat.id, message.message_id


async def _open_run(callback: CallbackQuery, service: FleetService) -> bool:
    """A run that is not over goes on in this message."""
    run = await service.run()
    if run is None or not run.open:
        return False
    await safe_callback_answer(callback)
    return await service.watch(callback.from_user.id, _place(callback))


async def _menu(callback: CallbackQuery, service: FleetService, notice: str = "") -> None:
    async with reading(callback.message, t("fleet_title")):
        servers = await service.servers()
        try:
            release = await service.latest()
        except FleetError:
            release = None
    await _show(callback.message, menu_text(servers, release, notice), menu_keyboard(notices=await service.notices_on(), relays=len(servers) > 1))


@router.callback_query(F.data == "flt:menu")
async def fleet_menu(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        await state.clear()
        service = _service(services)
        if await _open_run(callback, service):
            return
        await safe_callback_answer(callback)
        await _menu(callback, service)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^flt:ntf:[01]$"))
async def fleet_notices(callback: CallbackQuery, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        service, on = _service(services), str(callback.data).endswith("1")
        await service.set_notices(callback.from_user.id, on)
        await safe_callback_answer(callback, t("fleet_notice_is_on") if on else t("fleet_notice_is_off"))
        await _menu(callback, service)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^flt:(pick|one:\d+)$"))
async def fleet_pick(callback: CallbackQuery, services: Services) -> None:
    """The list; a press on a server ticks it or takes the tick away."""
    try:
        if not await _guard(callback, services):
            return
        service, actor = _service(services), callback.from_user.id
        if await _open_run(callback, service):
            return
        servers = await service.servers()
        picked = set(service.picked(actor)) & {s.id for s in servers}
        if callback.data != "flt:pick":
            picked ^= {int(str(callback.data).rsplit(":", 1)[1])}
            service.pick(actor, picked)
        await safe_callback_answer(callback)
        await _show(callback.message, pick_text(), pick_keyboard(servers, picked))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.in_({"flt:all", "flt:plan"}))
async def fleet_plan(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        service, actor = _service(services), callback.from_user.id
        if await _open_run(callback, service):
            return
        if callback.data == "flt:all":
            service.pick(actor, {s.id for s in await service.servers()})
        await safe_callback_answer(callback)
        ids = service.picked(actor) or {MAIN_ID}
        try:
            async with reading(callback.message, t("fleet_title")):
                plan = await service.plan(actor, ids)
        except FleetError as exc:
            await _menu(callback, service, h(service_error_text(exc)))
            return
        if plan.due and not await require_totp_in_place(
            callback, state, services, action="fleet_update", screen=plan_text(plan, needs_code=True),
            resume=go_data(plan.target, ids, plan.code), back="flt:menu", edit=safe_edit_message_text,
        ):
            return
        await _show(callback.message, plan_text(plan), plan_keyboard(plan, ids))
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def _start(message: Message, actor: int, services: Services, data: str) -> None:
    service, (_, _, target, choice, code) = _service(services), data.split(":")
    try:
        await service.start(actor, service.picked(actor) or {MAIN_ID}, target, (message.chat.id, message.message_id),
                            choice=choice, code=code)
    except ServiceError as exc:
        await _show(message, h(service_error_text(exc)), InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=t("btn_back"), callback_data="flt:menu")]]))


GO = r"flt:go:v\d{1,4}\.\d{1,4}\.\d{1,4}:[0-9a-f]{12}:(?:[0-9a-f]{12})?\.(?:[0-9a-f]{12})?"


@router.callback_query(F.data.regexp(f"^{GO}$"))
async def fleet_go(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«✅ Обновить»: the one confirmation of the whole run."""
    try:
        if not await _guard(callback, services):
            return
        service, actor, data = _service(services), callback.from_user.id, str(callback.data)
        if await _open_run(callback, service):
            return
        ids = service.picked(actor) or {MAIN_ID}
        _, _, target, _, code = data.split(":")
        if data != go_data(target, ids, code):
            await safe_callback_answer(callback, t("fleet_err_choice"), show_alert=True)
            return
        async with reading(callback.message, t("fleet_title")):
            plan = await service.plan(actor, ids)
        if not await require_totp_in_place(
            callback, state, services, action="fleet_update", screen=plan_text(plan, needs_code=True),
            resume=data, back="flt:menu", edit=safe_edit_message_text,
        ):
            return
        await safe_callback_answer(callback)
        await _start(cast(Message, callback.message), actor, services, data)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@register_resume(GO)
async def fleet_go_resume(resume: Resume) -> None:
    """A correct code on the plan: it was the confirmation."""
    await require_superadmin(resume.services, resume.user.id)
    await _start(resume.message, resume.user.id, resume.services, resume.data)


@router.callback_query(F.data.regexp(r"^flt:(stp:\d+:[01]|(rty|skp|end):\d+)$"))
async def fleet_run_button(callback: CallbackQuery, services: Services) -> None:
    """The buttons of a run that was confirmed: only its own, only while it is open."""
    try:
        if not await _guard(callback, services):
            return
        service, actor, at = _service(services), callback.from_user.id, _place(callback)
        _, what, number, *rest = str(callback.data).split(":")
        try:
            if what == "stp":
                await service.stop_after(actor, int(number), rest == ["1"], at)
            elif what == "end":
                await service.end(actor, int(number), at)
            else:
                await service.go_on(actor, int(number), at, skip=what == "skp")
        except FleetError as exc:
            run = await service.run()
            if run is not None and run.id == int(number) and run.open:
                await safe_callback_answer(callback, service_error_text(exc), show_alert=True)   # the run waits on
                return
            await safe_callback_answer(callback)
            await _menu(callback, service, h(service_error_text(exc)))
            return
        await safe_callback_answer(callback)
    except Exception as exc:
        await answer_callback_error(callback, exc)
