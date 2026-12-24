"""«🔗 All-in-One» → «🧭 Маршрутизация» (``rt:*``): the routing rules the subscriptions carry.

docs/routing.md. The rules are services/routing_profiles.py's, every save and every check
services/routing_admin.RoutingService's; here are the screens:

* the profiles, the switch of the whole feature (a plan first), v2rayTun's own switch;
* a profile in words. A change — by a button, as a text, from a ``happ://routing/…`` link — goes
  into an unsaved copy in the dialog; «💾 Сохранить» shows «было → стало», then saves it whole.
  A new profile is the same copy without a saved one behind it;
* which profile a template gives its subscriptions (``tpl:rt:*``, from the template's card).

Superadmin only, private chat only, every handler checks both itself. Whatever reaches the
people's apps asks for the TOTP code (``routing``).
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import BufferedInputFile, CallbackQuery, InaccessibleMessage, InlineKeyboardMarkup, Message

from bot.bundles import require_subscription_ui
from bot.container import Services
from bot.document_input import fits_message, read_document
from bot.fsm.states import RoutingStates
from bot.guards import require_superadmin
from bot.handlers.common import InvalidCallbackData, answer_callback_error, answer_message_error, service_error_text
from bot.keyboards import routing as kb
from bot.messages import cap_telegram_html, safe_callback_answer, safe_edit_message_text
from bot.private_chat import ensure_private_callback, ensure_private_message
from bot.routing import card_text, change_lines, menu_text, problems_lines, template_choice_text
from bot.totp_gate import require_totp, still_elevated
from i18n import t
from services import routing_profiles as rp
from services.document_text import DocumentError
from services.errors import InvalidOperation, ServiceError
from services.routing_admin import RoutingDraft, RoutingRow, RoutingService, StaleRouting
from services.routing_document import profile_changes, read_field, with_fields, write_profile
from services.template_text import template_title
from utils.formatting import code, h, pre

router = Router()

# The unsaved copy: {"id": the profile, 0 — a new one; "expected": the version it was made from; "data": JSON}.
_DRAFT = "rt_draft"
_INPUT = "rt_input"
_WAY = r"(direct|proxy|block)"


# ── guards, buttons, the unsaved copy ────────────────────────────────────────


async def _enter(callback: CallbackQuery, services: Services) -> RoutingService | None:
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return None
    if callback.from_user is None or callback.message is None or callback.data is None:
        return None
    await require_superadmin(services, callback.from_user.id)
    return _service(services)


async def _enter_message(message: Message, services: Services) -> RoutingService | None:
    if message.from_user is None or not await ensure_private_message(message, t("admin_private_only_text")):
        return None
    await require_superadmin(services, message.from_user.id)
    return _service(services)


def _service(services: Services) -> RoutingService:
    require_subscription_ui(services)
    if services.routing is None:
        raise InvalidOperation("routing is not available", key="tpl_unavailable")
    return services.routing


def _args(callback: CallbackQuery) -> list[str]:
    """What follows the verb: ``rt:x:3:direct:0`` → 3, direct, 0."""
    return (callback.data or "").split(":")[2:]


async def _stored(state: FSMContext, profile_id: int) -> dict[str, Any] | None:
    draft: Any = (await state.get_data()).get(_DRAFT)
    return draft if isinstance(draft, dict) and draft.get("id") == profile_id else None


async def _drop(state: FSMContext) -> None:
    """The unsaved copy and whatever was being typed are over."""
    await state.update_data(**{_DRAFT: None, _INPUT: None})
    if (await state.get_state() or "").startswith(RoutingStates.__name__):
        await state.set_state(None)


async def _put(state: FSMContext, profile_id: int, expected: str, data: Mapping[str, Any]) -> None:
    await state.set_state(RoutingStates.draft)
    await state.update_data(**{_DRAFT: {"id": profile_id, "expected": expected, "data": json.dumps(data, ensure_ascii=False)}, _INPUT: None})


async def _current(svc: RoutingService, actor: int, state: FSMContext, profile_id: int) -> tuple[RoutingDraft, str]:
    """The profile as it is on the screen — with the unsaved changes — and the version those were made from."""
    stored = await _stored(state, profile_id)
    if stored is not None:
        draft = await svc.draft(actor, profile_id, json.loads(stored["data"]))
        return draft, str(stored["expected"])
    if not profile_id:
        raise InvalidOperation("no new profile is being made", key="tpl_nothing_pending")
    draft = await svc.draft(actor, profile_id, (await svc.profile(actor, profile_id)).profile.data)
    return draft, draft.version


async def _change(svc: RoutingService, actor: int, state: FSMContext, profile_id: int, data: Mapping[str, Any]) -> None:
    """Put *data* into the unsaved copy; back to what is saved: there is no copy any more."""
    draft, expected = await _current(svc, actor, state, profile_id)
    if draft.old is not None and dict(data) == dict(draft.old.data):
        await _drop(state)
        return
    await _put(state, profile_id, expected, data)


async def _card(
    svc: RoutingService, actor: int, state: FSMContext, profile_id: int, note: str = "",
) -> tuple[str, InlineKeyboardMarkup]:
    draft, _ = await _current(svc, actor, state, profile_id)
    overview = await svc.overview(actor)
    row: RoutingRow | None = next((row for row in overview.rows if row.profile.id == profile_id), None)
    changed = draft.old is None or draft.data != dict(draft.old.data)
    text = card_text(draft.data, row, on=overview.settings.on, changed=changed, problems=draft.problems, note=note)
    return text, kb.card_keyboard(profile_id, draft.data, row, changed=changed, ready=not draft.problems)


async def _end_typing(state: FSMContext) -> None:
    """A button pressed instead of typing: the prompt is over, the unsaved copy stays."""
    data = await state.get_data()
    if data.get(_INPUT) is not None:
        await state.update_data(**{_INPUT: None})
    if (await state.get_state() or "").startswith(RoutingStates.__name__):
        await state.set_state(RoutingStates.draft if data.get(_DRAFT) else None)


# ── the section and the switches ─────────────────────────────────────────────


@router.callback_query(F.data == "rt:menu")
async def routing_menu(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        svc = await _enter(callback, services)
        if svc is None or callback.from_user is None:
            return
        await _end_typing(state)
        await safe_callback_answer(callback)
        overview = await svc.overview(callback.from_user.id)
        await safe_edit_message_text(callback.message, menu_text(overview), reply_markup=kb.menu_keyboard(overview))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.in_({"rt:on", "rt:off", "rt:v2:0", "rt:v2:1"}))
async def routing_switch_plan(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """What a switch does to the people's apps, before it does it."""
    try:
        svc = await _enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        await _end_typing(state)
        await safe_callback_answer(callback)
        overview = await svc.overview(callback.from_user.id)
        name = h(overview.default.name) if overview.default is not None else t("rt_nothing")
        hours = services.settings.subscription_update_interval_hours
        plan, yes = {
            "rt:on": (t("rt_plan_on", name=name, count=overview.served), "btn_rt_on"),
            "rt:off": (t("rt_plan_off", count=overview.served, hours=hours), "btn_rt_off"),
            "rt:v2:1": (t("rt_plan_v2_on"), "btn_rt_v2_on"),
            "rt:v2:0": (t("rt_plan_v2_off"), "btn_rt_v2_off"),
        }[callback.data]
        verb = callback.data.removeprefix("rt:").replace("v2", "v2ok") if "v2" in callback.data else f"ok{callback.data.removeprefix('rt:')}"
        await safe_edit_message_text(callback.message, plan, reply_markup=kb.confirm_keyboard(t(yes), f"rt:{verb}", "rt:menu"))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.in_({"rt:okon", "rt:okoff", "rt:v2ok:0", "rt:v2ok:1"}))
async def routing_switch(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        svc = await _enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        if not await require_totp(callback, state, services, action="routing", keep_dialog=True):
            return
        actor = callback.from_user.id
        if callback.data.startswith("rt:v2ok:"):
            await svc.switch_v2raytun(actor, callback.data.endswith("1"))
        else:
            await svc.switch(actor, callback.data == "rt:okon")
        await safe_callback_answer(callback, t("tpl_saved"))
        overview = await svc.overview(actor)
        await safe_edit_message_text(callback.message, menu_text(overview), reply_markup=kb.menu_keyboard(overview))
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── a profile ────────────────────────────────────────────────────────────────


@router.callback_query(F.data.regexp(r"^rt:(p|dr):\d{1,9}$"))
async def routing_profile(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """A profile in words; ``dr``: without the unsaved changes."""
    try:
        svc = await _enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        profile_id = int(_args(callback)[0])
        if callback.data.startswith("rt:dr:"):
            await _drop(state)
            if not profile_id:  # a new one: there is nothing behind it
                await safe_callback_answer(callback)
                overview = await svc.overview(callback.from_user.id)
                await safe_edit_message_text(callback.message, menu_text(overview), reply_markup=kb.menu_keyboard(overview))
                return
        await _end_typing(state)
        text, markup = await _card(svc, callback.from_user.id, state, profile_id)
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


def _entries_of(data: Mapping[str, Any], way: str) -> list[str]:
    return [entry for kind in rp.KINDS for entry in rp.entries(data, way, kind)]


async def _way_screen(callback: CallbackQuery, data: Mapping[str, Any], profile_id: int, way: str, page: int) -> None:
    items = _entries_of(data, way)
    page = min(page, max(0, (len(items) - 1) // kb.ENTRIES_PAGE))
    text = t("rt_way_title", way=t(f"rt_way_{way}"), name=h(str(data.get(rp.NAME) or "")), count=len(items))
    await safe_edit_message_text(callback.message, f"{text}\n\n{t(f'rt_way_help_{way}')}",
                                 reply_markup=kb.way_keyboard(profile_id, way, items, page))


@router.callback_query(F.data.regexp(rf"^rt:w:\d{{1,9}}:{_WAY}:\d{{1,3}}$"))
async def routing_way(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """The entries of one way."""
    try:
        svc = await _enter(callback, services)
        if svc is None or callback.from_user is None:
            return
        raw_id, way, page = _args(callback)
        await _end_typing(state)
        draft, _ = await _current(svc, callback.from_user.id, state, int(raw_id))
        await safe_callback_answer(callback)
        await _way_screen(callback, draft.data, int(raw_id), way, int(page))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(rf"^rt:x:\d{{1,9}}:{_WAY}:\d{{1,3}}:[0-9a-f]{{6}}$"))
async def routing_remove(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """An entry leaves the unsaved copy — the very one its button names."""
    try:
        svc = await _enter(callback, services)
        if svc is None or callback.from_user is None:
            return
        raw_id, way, raw_index, mark = _args(callback)
        profile_id, index, actor = int(raw_id), int(raw_index), callback.from_user.id
        draft, _ = await _current(svc, actor, state, profile_id)
        items = _entries_of(draft.data, way)
        if index >= len(items) or kb.entry_mark(items[index]) != mark:
            raise InvalidCallbackData(t("invalid_callback_btn"))
        sites = rp.entries(draft.data, way, rp.SITES)
        kind = rp.SITES if index < len(sites) else rp.IPS
        left = list(rp.entries(draft.data, way, kind))
        del left[index if kind == rp.SITES else index - len(sites)]
        data = rp.changed(draft.data, **{rp.LISTS[way, kind]: left})
        await _change(svc, actor, state, profile_id, data)
        await safe_callback_answer(callback, t("rt_removed"))
        await _way_screen(callback, data, profile_id, way, index // kb.ENTRIES_PAGE)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^rt:f:\d{1,9}:(order|strategy|rest|dns)$"))
async def routing_field(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """The values of a field to choose from."""
    try:
        svc = await _enter(callback, services)
        if svc is None or callback.from_user is None:
            return
        raw_id, name = _args(callback)
        await _end_typing(state)
        await _current(svc, callback.from_user.id, state, int(raw_id))
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, t(f"rt_field_{name}"), reply_markup=kb.field_keyboard(int(raw_id), name))
    except Exception as exc:
        await answer_callback_error(callback, exc)


_VALUES: dict[str, tuple[str, tuple[str, ...]]] = {
    "order": (rp.ORDER, rp.ORDERS), "strategy": (rp.STRATEGY, rp.STRATEGIES),
    "rest": (rp.GLOBAL, ("true", "false")), "fakedns": (rp.FAKE_DNS, ("true", "false")),
}


@router.callback_query(F.data.regexp(r"^rt:s:\d{1,9}:(order|strategy|rest|fakedns):\d$"))
async def routing_set(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """A field of the unsaved copy takes the value the button names."""
    try:
        svc = await _enter(callback, services)
        if svc is None or callback.from_user is None:
            return
        raw_id, name, raw_index = _args(callback)
        field, values = _VALUES[name]
        if int(raw_index) >= len(values):
            raise InvalidCallbackData(t("invalid_callback_btn"))
        actor, profile_id = callback.from_user.id, int(raw_id)
        draft, _ = await _current(svc, actor, state, profile_id)
        await _change(svc, actor, state, profile_id, rp.changed(draft.data, **{field: values[int(raw_index)]}))
        text, markup = await _card(svc, actor, state, profile_id)
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── typed input ──────────────────────────────────────────────────────────────


async def _ask(
    callback: CallbackQuery, state: FSMContext, step: Any, prompt: str, back: str, markup: InlineKeyboardMarkup | None = None, **what: object,
) -> None:
    """Wait for a message (or a file); *what* it is for."""
    await state.set_state(step)
    await state.update_data(**{_INPUT: {"back": back, **what}})
    await safe_callback_answer(callback)
    await safe_edit_message_text(callback.message, prompt, reply_markup=markup or kb.cancel_keyboard(back))


@router.callback_query(F.data.regexp(rf"^rt:a:\d{{1,9}}:{_WAY}$"))
async def routing_add_ask(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        svc = await _enter(callback, services)
        if svc is None or callback.from_user is None:
            return
        raw_id, way = _args(callback)
        await _current(svc, callback.from_user.id, state, int(raw_id))
        await _ask(callback, state, RoutingStates.entries, t("rt_ask_entries", way=t(f"rt_way_{way}")), f"rt:w:{raw_id}:{way}:0",
                   id=int(raw_id), way=way)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^rt:d:\d{1,9}:(remote|domestic)$"))
async def routing_dns_ask(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        svc = await _enter(callback, services)
        if svc is None or callback.from_user is None:
            return
        raw_id, side = _args(callback)
        draft, _ = await _current(svc, callback.from_user.id, state, int(raw_id))
        now = " ".join(part for part in rp.dns_of(draft.data, side) if part)
        await _ask(callback, state, RoutingStates.dns, t(f"rt_ask_dns_{side}", now=code(now) if now else t("rt_dns_own")),
                   f"rt:f:{raw_id}:dns", id=int(raw_id), side=side)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "rt:nm:0")
async def routing_name_ask(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """The name of a NEW profile; a saved one keeps its own."""
    try:
        svc = await _enter(callback, services)
        if svc is None or callback.from_user is None:
            return
        await _current(svc, callback.from_user.id, state, 0)
        await _ask(callback, state, RoutingStates.name, t("rt_ask_name", max=rp.NAME_MAX), "rt:p:0", id=0)
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def _input(message: Message, state: FSMContext, services: Services) -> tuple[RoutingService, int, dict[str, Any]] | None:
    svc = await _enter_message(message, services)
    if svc is None or message.from_user is None:
        return None
    asked: Any = (await state.get_data()).get(_INPUT)
    if not isinstance(asked, dict):
        await _end_typing(state)
        raise InvalidOperation("nothing is being typed", key="tpl_nothing_pending")
    return svc, message.from_user.id, asked


async def _answer_card(message: Message, svc: RoutingService, actor: int, state: FSMContext, profile_id: int, note: str = "") -> None:
    text, markup = await _card(svc, actor, state, profile_id, note)
    await message.answer(cap_telegram_html(text), reply_markup=markup)


async def _answer_problems(message: Message, lines: list[str], back: str) -> None:
    """What is wrong with the typed text; the input stays open."""
    await message.answer("\n".join([t("tpl_doc_problems", count=len(lines)), "", *lines, "", t("rt_again")]),
                         reply_markup=kb.cancel_keyboard(back))


@router.message(RoutingStates.entries, F.text)
async def routing_add(message: Message, state: FSMContext, services: Services) -> None:
    """One or many entries, each on its line or with commas between; nothing goes in while one is wrong."""
    try:
        entered = await _input(message, state, services)
        if entered is None:
            return
        svc, actor, asked = entered
        profile_id, way = int(asked["id"]), str(asked["way"])
        draft, _ = await _current(svc, actor, state, profile_id)
        data, wrong, added = dict(draft.data), [], 0
        for part in filter(None, re.split(r"[\s,;]+", message.text or "")):
            try:
                kind, entry = rp.read_entry(part)
            except rp.RoutingError as exc:
                wrong.append(t("tpl_doc_problem_whole", text=h(service_error_text(exc))))
                continue
            before = rp.entries(data, way, kind)
            if entry not in before:
                data[rp.LISTS[way, kind]] = [*before, entry]
                added += 1
        if wrong:
            await _answer_problems(message, wrong[:12], str(asked["back"]))
            return
        await _change(svc, actor, state, profile_id, data)
        await _answer_card(message, svc, actor, state, profile_id, t("rt_added", count=added, way=t(f"rt_way_{way}")))
    except Exception as exc:
        await answer_message_error(message, exc)


@router.message(RoutingStates.dns, F.text)
async def routing_dns(message: Message, state: FSMContext, services: Services) -> None:
    try:
        entered = await _input(message, state, services)
        if entered is None:
            return
        svc, actor, asked = entered
        profile_id, text = int(asked["id"]), (message.text or "").strip()
        said, problems = read_field(f"dns_{asked['side']}", "" if text == "-" else text)
        draft, _ = await _current(svc, actor, state, profile_id)
        data = with_fields(draft.data, said)
        if not problems:
            place = rp.DNS_SIDES[str(asked["side"])]
            wrong = [p for p in rp.check(data) if p.field.startswith(place)]
            if not wrong:
                await _change(svc, actor, state, profile_id, data)
                await _answer_card(message, svc, actor, state, profile_id)
                return
            lines = [t("tpl_doc_problem_whole", text=h(service_error_text(p.error))) for p in wrong]
        else:
            lines = problems_lines(problems)
        await _answer_problems(message, lines, str(asked["back"]))
    except Exception as exc:
        await answer_message_error(message, exc)


@router.message(RoutingStates.name, F.text)
async def routing_name(message: Message, state: FSMContext, services: Services) -> None:
    try:
        entered = await _input(message, state, services)
        if entered is None:
            return
        svc, actor, _asked = entered
        draft, _ = await _current(svc, actor, state, 0)
        await _change(svc, actor, state, 0, rp.changed(draft.data, **{rp.NAME: " ".join((message.text or "").split())}))
        await _answer_card(message, svc, actor, state, 0)
    except Exception as exc:
        await answer_message_error(message, exc)


# ── new, copy, text, import, export ──────────────────────────────────────────


@router.callback_query(F.data == "rt:new")
async def routing_new(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if await _enter(callback, services) is None:
            return
        await _end_typing(state)
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, t("rt_new_title"), reply_markup=kb.new_keyboard())
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def _start_new(svc: RoutingService, state: FSMContext, data: Mapping[str, Any]) -> str:
    """The unsaved copy of a new profile, under a name no other has; that name when it is another."""
    wanted = " ".join(str(data.get(rp.NAME) or "").split())[:rp.NAME_MAX].rstrip() or t("rt_new_name")
    name = await svc.free_name(wanted)
    # The apps show the name first; and a new profile starts its own LastUpdated.
    await _put(state, 0, "", {rp.NAME: name, **{k: v for k, v in data.items() if k != rp.NAME}})
    return name if name != data.get(rp.NAME) else ""


@router.callback_query(F.data.regexp(r"^rt:(n:(starter|empty)|cp:\d{1,9})$"))
async def routing_new_from(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """A new profile from the ready one, an empty one, or a copy of another. Nothing is saved yet."""
    try:
        svc = await _enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        source: Mapping[str, Any]
        if callback.data.startswith("rt:cp:"):
            source = (await svc.profile(callback.from_user.id, int(_args(callback)[0]))).profile.data
        elif callback.data == "rt:n:starter":
            source = rp.STARTER
        else:
            source = {**{k: [] if isinstance(v, list) else v for k, v in rp.STARTER.items()}, rp.NAME: t("rt_new_name")}
        await _start_new(svc, state, source)
        text, markup = await _card(svc, callback.from_user.id, state, 0)
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^rt:(n:text|tx:\d{1,9})$"))
async def routing_text_ask(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """The profile as a text, to be changed and sent back."""
    try:
        svc = await _enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        message = callback.message
        if message is None or isinstance(message, InaccessibleMessage):
            return
        if callback.data == "rt:n:text":
            await _start_new(svc, state, rp.STARTER)
            profile_id, back = 0, "rt:new"
        else:
            profile_id = int(_args(callback)[0])
            back = f"rt:p:{profile_id}"
        draft, _ = await _current(svc, callback.from_user.id, state, profile_id)
        text = write_profile(draft.data, version=draft.old is not None)
        await _ask(callback, state, RoutingStates.document, t("rt_ask_text", name=h(str(draft.data.get(rp.NAME) or ""))), back,
                   id=profile_id, base=json.dumps(draft.data, ensure_ascii=False))
        fits = fits_message(text)
        if fits:
            await message.answer(pre(text))
        await message.answer_document(BufferedInputFile(text.encode(), filename=f"routing-{profile_id or 'new'}.txt"),
                                      caption=t("tpl_doc_file_caption") if fits else t("tpl_doc_file_only"))
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def _read(message: Message, bot: Bot, back: str) -> str | None:
    """What was typed, or the text of the file; None: it was answered what is wrong."""
    try:
        return (await read_document(message, bot))[0]
    except DocumentError as exc:
        await message.answer(h(service_error_text(exc)), reply_markup=kb.cancel_keyboard(back))
        return None


@router.message(RoutingStates.document)
async def routing_text(message: Message, state: FSMContext, services: Services, bot: Bot) -> None:
    """The text comes back: every error with its line, or the unsaved copy it makes."""
    try:
        entered = await _input(message, state, services)
        if entered is None:
            return
        svc, actor, asked = entered
        profile_id, back = int(asked["id"]), str(asked["back"])
        text = await _read(message, bot, back)
        if text is None:
            return
        draft = await svc.draft_text(actor, profile_id, text, json.loads(str(asked["base"])))
        if draft.problems:
            await _answer_problems(message, problems_lines(draft.problems), back)
            return
        if draft.old is not None and draft.data == dict(draft.old.data):
            await _drop(state)
            await _answer_card(message, svc, actor, state, profile_id, t("tpl_doc_same"))
            return
        await _put(state, profile_id, draft.version, draft.data)
        await _answer_card(message, svc, actor, state, profile_id, t("tpl_doc_stale") if draft.stale else "")
    except Exception as exc:
        await answer_message_error(message, exc)


@router.callback_query(F.data.regexp(r"^rt:(n:import|im:\d{1,9})$"))
async def routing_import_ask(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        svc = await _enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        new = callback.data == "rt:n:import"
        profile_id = 0 if new else int(_args(callback)[0])
        if not new:
            await _current(svc, callback.from_user.id, state, profile_id)
        await _ask(callback, state, RoutingStates.source, t("rt_ask_import"), "rt:new" if new else f"rt:p:{profile_id}", id=profile_id)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.message(RoutingStates.source)
async def routing_import(message: Message, state: FSMContext, services: Services, bot: Bot) -> None:
    """A link, its base64 or the JSON: the rules in words, nothing saved."""
    try:
        entered = await _input(message, state, services)
        if entered is None:
            return
        svc, actor, asked = entered
        profile_id, back = int(asked["id"]), str(asked["back"])
        text = await _read(message, bot, back)
        if text is None:
            return
        try:
            data = rp.read_import(text)
        except ServiceError as exc:
            await _answer_problems(message, [t("tpl_doc_problem_whole", text=h(service_error_text(exc)))], back)
            return
        renamed = ""
        if profile_id:
            draft, _ = await _current(svc, actor, state, profile_id)
            name = str(draft.data.get(rp.NAME) or "")
            await _change(svc, actor, state, profile_id, rp.changed(data, **{rp.NAME: name}))
            renamed = name if name != data.get(rp.NAME) else ""
        else:
            renamed = await _start_new(svc, state, data)
        note = [t("rt_imported"), *([t("rt_imported_name", name=h(renamed))] if renamed else [])]
        await _answer_card(message, svc, actor, state, profile_id, "\n".join(note))
    except Exception as exc:
        await answer_message_error(message, exc)


@router.callback_query(F.data.regexp(r"^rt:ex:\d{1,9}$"))
async def routing_export(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """The saved profile as a link and as the JSON file."""
    try:
        svc = await _enter(callback, services)
        if svc is None or callback.from_user is None:
            return
        profile_id = int(_args(callback)[0])
        profile = (await svc.profile(callback.from_user.id, profile_id)).profile
        await safe_callback_answer(callback)
        if callback.message is None or isinstance(callback.message, InaccessibleMessage):
            return
        link = await svc.link(rp.HAPP, profile.data)
        if len(link) <= rp.HEADER_MAX:
            await callback.message.answer(t("rt_export_link", name=h(profile.name)) + "\n\n" + code(link))
        await callback.message.answer_document(BufferedInputFile(
            json.dumps(dict(profile.data), ensure_ascii=False, indent=2).encode(), filename=f"routing-{profile_id}.json"),
            caption=t("rt_export_file"))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^rt:ve:\d{1,9}$"))
async def routing_v2_ask(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """The admin's own export of v2rayTun for this profile."""
    try:
        svc = await _enter(callback, services)
        if svc is None or callback.from_user is None:
            return
        if not await require_totp(callback, state, services, action="routing", keep_dialog=True):
            return
        profile_id = int(_args(callback)[0])
        profile = (await svc.profile(callback.from_user.id, profile_id)).profile
        await _ask(callback, state, RoutingStates.export, t("rt_ask_v2_own"), f"rt:p:{profile_id}",
                   kb.export_keyboard(profile_id, own=bool(profile.v2raytun)), id=profile_id)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.message(RoutingStates.export)
async def routing_v2_own(message: Message, state: FSMContext, services: Services, bot: Bot) -> None:
    """Kept and sent to the app exactly as the app gave it."""
    try:
        entered = await _input(message, state, services)
        if entered is None:
            return
        svc, actor, asked = entered
        if not await still_elevated(services, actor):
            await _end_typing(state)
            await message.answer(t("relay_reauth"), reply_markup=kb.cancel_keyboard(str(asked["back"])))
            return
        text = await _read(message, bot, str(asked["back"]))
        if text is None:
            return
        try:
            await svc.save_export(actor, int(asked["id"]), text)
        except rp.RoutingError as exc:
            await _answer_problems(message, [t("tpl_doc_problem_whole", text=h(service_error_text(exc)))], str(asked["back"]))
            return
        await _end_typing(state)
        await _answer_card(message, svc, actor, state, int(asked["id"]), t("rt_v2_saved"))
    except Exception as exc:
        await answer_message_error(message, exc)


# ── saving, the default one, deleting ────────────────────────────────────────


async def _review(message: Any, svc: RoutingService, actor: int, state: FSMContext, profile_id: int, *, stale: bool = False) -> None:
    """«Было → стало» of the unsaved copy against what is saved NOW."""
    draft, expected = await _current(svc, actor, state, profile_id)
    if draft.problems:
        raise draft.problems[0].error
    overview = await svc.overview(actor)
    name = h(str(draft.data.get(rp.NAME) or ""))
    row = next((row for row in overview.rows if row.profile.id == profile_id), None)
    blocks = [t("rt_diff_new", name=name) if draft.old is None else t("tpl_doc_diff_title", name=name)]
    if draft.old is not None:
        stale = stale or expected != draft.version
        blocks.append("\n".join(change_lines(profile_changes(draft.old.data, draft.data))) or t("tpl_doc_same"))
        if stale:
            blocks.insert(0, t("tpl_doc_stale"))
        if overview.settings.on and row is not None and (row.default or row.templates):
            blocks.append(t("rt_diff_served"))
        await _put(state, profile_id, draft.version, draft.data)
    await safe_edit_message_text(message, "\n\n".join(blocks), reply_markup=kb.confirm_keyboard(
        t("btn_rt_save"), f"rt:ok:{profile_id}", f"rt:p:{profile_id}"))


@router.callback_query(F.data.regexp(r"^rt:sv:\d{1,9}$"))
async def routing_review(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        svc = await _enter(callback, services)
        if svc is None or callback.from_user is None:
            return
        profile_id = int(_args(callback)[0])
        if await _stored(state, profile_id) is None:
            raise InvalidOperation("nothing to save", key="tpl_nothing_pending")
        await _review(callback.message, svc, callback.from_user.id, state, profile_id)
        await safe_callback_answer(callback)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^rt:ok:\d{1,9}$"))
async def routing_save(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Exactly what the difference showed, over exactly the state it was shown against."""
    try:
        svc = await _enter(callback, services)
        if svc is None or callback.from_user is None:
            return
        actor, profile_id = callback.from_user.id, int(_args(callback)[0])
        stored = await _stored(state, profile_id)
        if stored is None:
            raise InvalidOperation("nothing to save", key="tpl_nothing_pending")
        if not await require_totp(callback, state, services, action="routing", keep_dialog=True):
            return
        try:
            saved = await svc.save(actor, profile_id, json.loads(stored["data"]), expected=str(stored["expected"]))
        except StaleRouting:
            await safe_callback_answer(callback, t("tpl_doc_err_stale"), show_alert=True)
            await _review(callback.message, svc, actor, state, profile_id, stale=True)
            return
        await _drop(state)
        await safe_callback_answer(callback, t("tpl_saved"))
        text, markup = await _card(svc, actor, state, saved.id)
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^rt:(df|del):\d{1,9}$"))
async def routing_profile_plan(callback: CallbackQuery, services: Services) -> None:
    """What «по умолчанию» or the delete of a profile changes."""
    try:
        svc = await _enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        verb, profile_id = callback.data.split(":")[1], int(_args(callback)[0])
        overview = await svc.overview(callback.from_user.id)
        row = await svc.profile(callback.from_user.id, profile_id)
        name = h(row.profile.name)
        if verb == "df":
            text = t("rt_plan_default", name=name, count=overview.served) if overview.settings.on else t("rt_plan_default_off", name=name)
            yes = t("btn_rt_default")
        else:
            text, yes = t("rt_plan_delete", name=name, count=row.templates), t("btn_rt_delete")
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, text, reply_markup=kb.confirm_keyboard(yes, f"rt:{verb}ok:{profile_id}", f"rt:p:{profile_id}"))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^rt:(dfok|delok|vd):\d{1,9}$"))
async def routing_profile_run(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """The default one, the delete, or the end of v2rayTun's own export."""
    try:
        svc = await _enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        if not await require_totp(callback, state, services, action="routing", keep_dialog=True):
            return
        verb, profile_id, actor = callback.data.split(":")[1], int(_args(callback)[0]), callback.from_user.id
        await _end_typing(state)
        if verb == "delok":
            await svc.delete(actor, profile_id)
            if await _stored(state, profile_id) is not None:
                await _drop(state)
            overview = await svc.overview(actor)
            text, markup = menu_text(overview), kb.menu_keyboard(overview)
        else:
            if verb == "dfok":
                await svc.set_default(actor, profile_id)
            else:
                await svc.save_export(actor, profile_id, None)
            text, markup = await _card(svc, actor, state, profile_id)
        await safe_callback_answer(callback, t("tpl_saved"))
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── a template's choice ──────────────────────────────────────────────────────


async def _template_screen(callback: CallbackQuery, services: Services, svc: RoutingService, template_id: int) -> None:
    if callback.from_user is None or services.key_templates is None:
        return
    template = (await services.key_templates.template(callback.from_user.id, template_id)).template
    overview = await svc.overview(callback.from_user.id)
    await safe_edit_message_text(callback.message, template_choice_text(template, overview),
                                 reply_markup=kb.template_choice_keyboard(template, [row.profile for row in overview.rows]))


@router.callback_query(F.data.regexp(r"^tpl:rt:\d{1,9}$"))
async def template_routing(callback: CallbackQuery, services: Services) -> None:
    """Which rules the subscriptions of a template carry."""
    try:
        svc = await _enter(callback, services)
        if svc is None:
            return
        await _template_screen(callback, services, svc, int(_args(callback)[0]))
        await safe_callback_answer(callback)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^tpl:rts:\d{1,9}:(none|\d{1,9})$"))
async def template_routing_set(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        svc = await _enter(callback, services)
        if svc is None or callback.from_user is None or services.key_templates is None:
            return
        raw_id, choice = _args(callback)
        template = (await services.key_templates.template(callback.from_user.id, int(raw_id))).template
        if not await require_totp(callback, state, services, action="routing", keep_dialog=True):
            return
        await svc.choose(callback.from_user.id, template.id, None if choice == "none" else int(choice))
        await safe_callback_answer(callback, t("rt_tpl_saved", name=template_title(template)))
        await _template_screen(callback, services, svc, template.id)
    except Exception as exc:
        await answer_callback_error(callback, exc)
