"""«🧭 Маршрутизация» → «📦 Geo-файлы» (``geo:*``): the files the rules are looked up in.

docs/geo-files.md. services/geo_admin.GeoService does the work and checks the role itself; here are
the screens: what stands, the switch (a plan, the TOTP code), the update — which runs in the
background and goes on after a restart of the bot, in the same message —, the schedule, the admin's
own categories, the check of the public address, and where a site goes.

Superadmin only, private chat only.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot import input_prompt
from bot.bundles import require_subscription_ui
from bot.container import Services
from bot.document_input import fits_message, read_document
from bot.fsm.states import GeoStates
from bot.geo import (
    check_text,
    days_of,
    menu_text,
    own_card_text,
    own_difference,
    own_text,
    release_date,
    schedule_text,
    verdict_text,
)
from bot.guards import require_superadmin
from bot.handlers.common import answer_callback_error, answer_message_error, service_error_text, show_callback_error
from bot.keyboards import geo as kb
from bot.messages import cap_telegram_html, safe_callback_answer, safe_edit_message_text
from bot.private_chat import ensure_private_callback, ensure_private_message
from bot.progress import ProgressMessage, Step, working
from bot.routing import problems_lines
from bot.stored_message import StoredMessage
from bot.totp_gate import require_totp
from i18n import t
from services.errors import InvalidOperation, ServiceError
from services.geo_admin import OWN_ENTRIES_MAX, STEPS, GeoService, UpdateReport, parse_own, read_own_name
from services.geo_serving import OwnCategory
from services.tracked_ops import TrackedOp
from utils.formatting import h, pre

logger = logging.getLogger(__name__)

router = Router()

# The one update that may run, as services/tracked_ops.py stores it.
OP_KIND, OP_TARGET = "geo", "update"
_RESUME_TRIES = 60
# What is typed: the category it is for, its text, and the version it was made from.
_OWN = "geo_own"
_NAME = r"my-[a-z0-9-]{1,30}"


# ── guards ───────────────────────────────────────────────────────────────────


def _service(services: Services) -> GeoService:
    require_subscription_ui(services)
    if services.geo is None:
        raise InvalidOperation("geo files are not available", key="tpl_unavailable")
    return services.geo


async def _enter(callback: CallbackQuery, services: Services) -> GeoService | None:
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return None
    if callback.from_user is None or callback.message is None or callback.data is None:
        return None
    await require_superadmin(services, callback.from_user.id)
    return _service(services)


async def _enter_message(message: Message, services: Services) -> GeoService | None:
    if message.from_user is None or not await ensure_private_message(message, t("admin_private_only_text")):
        return None
    await require_superadmin(services, message.from_user.id)
    return _service(services)


async def _end_typing(state: FSMContext) -> None:
    if (await state.get_state() or "").startswith(GeoStates.__name__):
        await state.set_state(None)
        await state.update_data(**{_OWN: None})


async def _show_menu(callback: CallbackQuery, geo: GeoService, note: str = "") -> None:
    overview = await geo.overview(callback.from_user.id)
    text = menu_text(overview)
    await safe_edit_message_text(callback.message, f"{note}\n\n{text}" if note else text, reply_markup=kb.menu_keyboard(overview))


# ── the section, the switch, the release before ──────────────────────────────


@router.callback_query(F.data == "geo:menu")
async def geo_menu(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        geo = await _enter(callback, services)
        if geo is None:
            return
        await _end_typing(state)
        await safe_callback_answer(callback)
        await _show_menu(callback, geo)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.in_({"geo:on", "geo:off"}) | F.data.regexp(r"^geo:back:\d{8,14}$"))
async def geo_plan(callback: CallbackQuery, services: Services) -> None:
    """What the switch, or the release before, changes for the people."""
    try:
        geo = await _enter(callback, services)
        if geo is None or callback.data is None:
            return
        overview = await geo.overview(callback.from_user.id)
        await safe_callback_answer(callback)
        if callback.data == "geo:on":
            text, yes, data = t("geo_plan_on", schedule=schedule_text(overview.state)), t("btn_rt_on"), "geo:okon"
        elif callback.data == "geo:off":
            text, yes, data = t("geo_plan_off"), t("btn_rt_off"), "geo:okoff"
        else:
            tag = callback.data.removeprefix("geo:back:")
            text = t("geo_plan_back", old=release_date(tag), now=release_date(overview.state.current))
            yes, data = t("btn_geo_back"), f"geo:okback:{tag}"
        await safe_edit_message_text(callback.message, text, reply_markup=kb.confirm_keyboard(yes, data))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "geo:okoff")
async def geo_off(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        geo = await _enter(callback, services)
        if geo is None:
            return
        if not await require_totp(callback, state, services, action="routing", keep_dialog=True):
            return
        await geo.switch_off(callback.from_user.id)
        await safe_callback_answer(callback, t("tpl_saved"))
        await _show_menu(callback, geo)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^geo:okback:\d{8,14}$"))
async def geo_back(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        geo = await _enter(callback, services)
        if geo is None or callback.data is None:
            return
        if not await require_totp(callback, state, services, action="routing", keep_dialog=True):
            return
        await geo.rollback(callback.from_user.id, callback.data.removeprefix("geo:okback:"))
        await safe_callback_answer(callback, t("tpl_saved"))
        await _show_menu(callback, geo)
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── the update ───────────────────────────────────────────────────────────────


@router.callback_query(F.data == "geo:okon")
async def geo_on(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """The switch: the files are fetched and built first, only then the profiles name them."""
    try:
        if await _enter(callback, services) is None:
            return
        if not await require_totp(callback, state, services, action="routing", keep_dialog=True):
            return
        await _start(callback, services, switch_on=True)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "geo:up")
async def geo_update(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if await _enter(callback, services) is None:
            return
        await _end_typing(state)
        await _start(callback, services, switch_on=False)
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def _start(callback: CallbackQuery, services: Services, *, switch_on: bool) -> None:
    await safe_callback_answer(callback)
    op = TrackedOp(kind=OP_KIND, target=OP_TARGET, started_at=int(time.time()), initiator=callback.from_user.id, data={"on": switch_on})
    try:
        await run_update(services, op, StoredMessage(callback.message))
    except Exception as exc:
        await show_callback_error(callback, exc, kb.back_keyboard())


def _report_text(report: UpdateReport, *, switch_on: bool) -> str:
    done = t("geo_done_new", date=release_date(report.tag)) if report.new else t("geo_done_same", date=release_date(report.tag))
    return f"{done}\n\n{t('geo_done_on')}" if switch_on else done


async def run_update(services: Services, op: TrackedOp, screen: StoredMessage) -> None:
    """One update on *screen*. It is stored while it runs: a bot that stops begins it again at its start
    (nothing half-done ever stands, so it is simply done anew)."""
    geo, ops = _service(services), getattr(services, "tracked_ops", None)
    switch_on = op.data.get("on") is True
    if geo.busy:  # before its place among the stored ones is taken
        raise InvalidOperation("an update is running", key="geo_err_busy")
    view = ProgressMessage(None, t("geo_run_title"), [Step(step, t(f"geo_step_{step}")) for step in STEPS],
                           edit=screen.edit, frame=screen.frame)

    async def store() -> None:
        if ops is not None:
            await ops.put(TrackedOp(kind=OP_KIND, target=OP_TARGET, started_at=op.started_at, initiator=op.initiator,
                                    chat_id=screen.chat_id, message_id=screen.message_id, data=op.data))

    async def on_progress(step: str, step_state: str, percent: int | None) -> None:
        view.set(step, step_state, share=percent)
        await view.push()

    screen.on_move = store
    await store()
    try:
        await view.open()
        report = await view.run(geo.update(op.initiator, switch_on=switch_on, on_progress=on_progress))
        await screen.edit(None, _report_text(report, switch_on=switch_on), reply_markup=kb.back_keyboard())
    except Exception:
        # Refused or failed. The bot's own stop (CancelledError) leaves it stored.
        if ops is not None:
            await ops.drop(OP_KIND, OP_TARGET)
        raise
    if ops is not None:
        await ops.drop(OP_KIND, OP_TARGET)


def install_geo_resumer(bot: Any, services: Services) -> None:
    """An update the bot's stop cut off goes on after its start (bot/app.py)."""
    ops = getattr(services, "tracked_ops", None)
    if ops is None or services.geo is None:
        return

    async def resume(op: TrackedOp) -> None:
        screen = StoredMessage(bot=bot, chat_id=op.chat_id if op.chat_id is not None else op.initiator, message_id=op.message_id)
        for _ in range(_RESUME_TRIES):  # what stands is built anew at the start, too
            if not _service(services).busy:
                break
            await asyncio.sleep(1)
        try:
            await run_update(services, op, screen)
        except ServiceError as exc:
            logger.warning("The update of the geo files did not go on after the restart: %s", exc)
            await ops.drop(OP_KIND, OP_TARGET)
            await screen.edit(None, "❌ " + h(service_error_text(exc)), reply_markup=kb.back_keyboard())

    ops.register(OP_KIND, resume)


# ── the schedule ─────────────────────────────────────────────────────────────


@router.callback_query(F.data.regexp(r"^geo:(when|w:(off|day|week):\d{1,2}:\d)$"))
async def geo_schedule(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """How often and when; ``geo:w:<every>:<hour>:<weekday>`` (UTC) sets it."""
    try:
        geo = await _enter(callback, services)
        if geo is None or callback.data is None:
            return
        await _end_typing(state)
        if callback.data == "geo:when":
            await safe_callback_answer(callback)
            current = await geo.state()
        else:
            _, _, every, hour, weekday = callback.data.split(":")
            current = await geo.set_schedule(callback.from_user.id, every, int(hour), int(weekday))
            await safe_callback_answer(callback, t("tpl_saved"))
        lines = [t("geo_when_title"), "", t("geo_updates", schedule=schedule_text(current)), "", t("geo_when_help")]
        await safe_edit_message_text(callback.message, "\n".join(lines) if current.on else "\n".join([*lines, "", t("geo_when_off")]),
                                     reply_markup=kb.schedule_keyboard(current, days_of(current)))
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── the own categories ───────────────────────────────────────────────────────


@router.callback_query(F.data == "geo:own")
async def geo_own(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        geo = await _enter(callback, services)
        if geo is None:
            return
        await _end_typing(state)
        await safe_callback_answer(callback)
        own = tuple((await geo.own()).values())
        await safe_edit_message_text(callback.message, own_text(own), reply_markup=kb.own_keyboard(own))
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def _named(geo: GeoService, name: str) -> OwnCategory:
    item = (await geo.own()).get(name)
    if item is None:
        raise InvalidOperation("no such category", key="geo_err_own_gone")
    return item


@router.callback_query(F.data.regexp(rf"^geo:o:{_NAME}$"))
async def geo_own_card(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        geo = await _enter(callback, services)
        if geo is None or callback.data is None:
            return
        await _end_typing(state)
        item = await _named(geo, callback.data.split(":")[2])
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, own_card_text(item), reply_markup=kb.own_card_keyboard(item.name))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "geo:new")
async def geo_own_new(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if await _enter(callback, services) is None:
            return
        await state.set_state(GeoStates.name)
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, t("geo_ask_name"), reply_markup=kb.back_keyboard("geo:own"))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.message(GeoStates.name, F.text)
async def geo_own_name(message: Message, state: FSMContext, services: Services) -> None:
    try:
        geo = await _enter_message(message, services)
        if geo is None:
            return
        name = read_own_name(message.text or "")
        if name in await geo.own():
            raise InvalidOperation("there is one", key="geo_err_own_taken", params={"name": name})
        await state.set_state(GeoStates.entries)
        await state.update_data(**{_OWN: {"name": name, "expected": ""}})
        await message.answer(t("geo_ask_entries", name=h(name), max=OWN_ENTRIES_MAX), reply_markup=kb.back_keyboard("geo:own"))
    except Exception as exc:
        await answer_message_error(message, exc)


@router.callback_query(F.data.regexp(rf"^geo:oe:{_NAME}$"))
async def geo_own_edit(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """The present list is sent, to be changed and sent back."""
    try:
        geo = await _enter(callback, services)
        if geo is None or callback.data is None:
            return
        item = await _named(geo, callback.data.split(":")[2])
        await state.set_state(GeoStates.entries)
        await state.update_data(**{_OWN: {"name": item.name, "expected": item.version}})
        await safe_callback_answer(callback)
        now = "\n".join(item.entries)
        ask = t("geo_ask_entries", name=h(item.name), max=OWN_ENTRIES_MAX)
        shown = f"{ask}\n\n{pre(now)}" if fits_message(now + ask) else ask
        await safe_edit_message_text(callback.message, shown, reply_markup=kb.back_keyboard(f"geo:o:{item.name}"))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.message(GeoStates.entries, F.text | F.document)
async def geo_own_entries(message: Message, state: FSMContext, services: Services, bot: Bot) -> None:
    """The whole list, as a message or a file: what is wrong with it, or what it changes."""
    try:
        geo = await _enter_message(message, services)
        if geo is None or message.from_user is None:
            return
        asked = _asked((await state.get_data()).get(_OWN))
        text, _ = await read_document(message, bot)
        new, old, problems = await geo.draft_own(message.from_user.id, asked["name"], text)
        if problems:
            lines = [t("tpl_doc_problems", count=len(problems)), "", *problems_lines(problems), "", t("rt_again")]
            await message.answer("\n".join(lines), reply_markup=kb.back_keyboard("geo:own"))
            return
        await state.update_data(**{_OWN: asked | {"text": "\n".join(new.entries)}})
        input_prompt.accepted()
        await message.answer(cap_telegram_html(own_difference(new, old)), reply_markup=kb.own_draft_keyboard(new.name, saved=old is not None))
    except Exception as exc:
        await answer_message_error(message, exc)


def _asked(raw: object) -> dict[str, str]:
    if not isinstance(raw, dict) or not isinstance(raw.get("name"), str) or not isinstance(raw.get("expected"), str):
        raise InvalidOperation("nothing is being typed", key="tpl_nothing_pending")
    return raw


@router.callback_query(F.data == "geo:os")
async def geo_own_save(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        geo = await _enter(callback, services)
        if geo is None:
            return
        if not await require_totp(callback, state, services, action="routing", keep_dialog=True):
            return
        asked = _asked((await state.get_data()).get(_OWN))
        new, problems = parse_own(asked["name"], str(asked.get("text") or ""))
        for problem in problems:
            raise problem.error
        await geo.save_own(callback.from_user.id, new, expected=asked["expected"])
        await _end_typing(state)
        await safe_callback_answer(callback, t("tpl_saved"))
        await safe_edit_message_text(callback.message, own_card_text(new), reply_markup=kb.own_card_keyboard(new.name))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(rf"^geo:od:{_NAME}$"))
async def geo_own_delete_plan(callback: CallbackQuery, services: Services) -> None:
    try:
        geo = await _enter(callback, services)
        if geo is None or callback.data is None:
            return
        item = await _named(geo, callback.data.split(":")[2])
        await safe_callback_answer(callback)
        await safe_edit_message_text(
            callback.message, t("geo_own_delete_plan", name=h(item.name), count=len(item.entries)),
            reply_markup=kb.confirm_keyboard(t("btn_geo_own_delete"), f"geo:okod:{item.name}", f"geo:o:{item.name}"))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(rf"^geo:okod:{_NAME}$"))
async def geo_own_delete(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        geo = await _enter(callback, services)
        if geo is None or callback.data is None:
            return
        if not await require_totp(callback, state, services, action="routing", keep_dialog=True):
            return
        item = await _named(geo, callback.data.split(":")[2])
        await geo.delete_own(callback.from_user.id, item.name, expected=item.version)
        await safe_callback_answer(callback, t("tpl_saved"))
        own = tuple((await geo.own()).values())
        await safe_edit_message_text(callback.message, own_text(own), reply_markup=kb.own_keyboard(own))
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── looking and checking ─────────────────────────────────────────────────────


@router.callback_query(F.data == "geo:check")
async def geo_check(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Both files fetched at the public address, straight and through every relay."""
    try:
        geo = await _enter(callback, services)
        if geo is None:
            return
        await _end_typing(state)
        await safe_callback_answer(callback)
        try:
            async with working(callback.message, t("geo_check_title"), [("fetch", t("geo_step_fetch"))],
                               handled=(Exception,)) as view:
                checks = await geo.check(callback.from_user.id, on_stage=view.stage)
            await safe_edit_message_text(callback.message, check_text(checks), reply_markup=kb.back_keyboard())
        except Exception as exc:
            await show_callback_error(callback, exc, kb.back_keyboard())
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "geo:look")
async def geo_look_ask(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if await _enter(callback, services) is None:
            return
        await state.set_state(GeoStates.look)
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, t("geo_ask_look"), reply_markup=kb.back_keyboard())
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.message(GeoStates.look, F.text)
async def geo_look(message: Message, state: FSMContext, services: Services) -> None:
    """Which rule takes the site or the address. The next one can be typed at once."""
    try:
        geo = await _enter_message(message, services)
        if geo is None or message.from_user is None:
            return
        async with working(message, t("geo_look_title"), t("geo_step_look"), reply=True) as view:
            try:
                profile, verdict = await geo.lookup(message.from_user.id, message.text or "")
            except InvalidOperation as exc:
                await view.result(h(service_error_text(exc)), kb.back_keyboard())
                return
        input_prompt.accepted(answer_stays=True)
        await view.result(verdict_text(profile.name, verdict), kb.back_keyboard())
    except Exception as exc:
        await answer_message_error(message, exc)
