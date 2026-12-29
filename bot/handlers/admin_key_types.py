"""«🔧 Свои типы ключей» — the admin's own key types: the list, a type's card and its settings.

docs/key-types.md. Opened from «🧩 Шаблоны». The logic is services/key_types_admin.KeyTypeService, the
words bot/key_type_texts.py; the text of a type, the import and the test key are in
bot/handlers/admin_key_type_sources.py. Here:

* the list; a new type — a base, then a name;
* the card: every setting, and what the server decides, which is shown and not changed;
* one setting: buttons where there is a finite choice, else a typed value;
* the name, the name in the client, who may issue single keys of it, a copy;
* the delete: refused while a template or a live key names the type, with the way to each;
* :func:`propose` — the one way a change is saved: a type somebody has a key of shows «было →
  стало» and whom it reaches first, and waits for «Сохранить» (:func:`type_save`).

Superadmin only, and inert while ``SUBSCRIPTION_ENABLED`` is false; every handler checks both
itself, so a replayed callback is refused, not just hidden. Every button that changes something
carries the version it was drawn from: over another one it is refused.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InaccessibleMessage, InlineKeyboardMarkup, Message

from bot.container import Services
from bot.fsm.states import KeyTypeStates
from bot.handlers.admin_key_templates import enter, enter_message, placeholders_help
from bot.handlers.common import InvalidCallbackData, answer_callback_error, answer_message_error, service_error_text
from bot.key_type_texts import card_text, difference_text, setting_text, types_text
from bot.keyboards import admin_key_types as kb
from bot.messages import safe_callback_answer, safe_edit_message_text
from bot.miniapp import put_away_open
from i18n import t
from services.errors import InvalidOperation
from services.key_templates import MEMBERS, ROUTE_DIRECT, BundleTemplate, TemplateMember
from services.key_templates_admin import StaleVersion
from services.key_titles import member_title
from services.key_type_document import type_changes
from services.key_types import MODE, SETTINGS, OwnType, Value, canonical, dump_settings, parse_settings, settings_of, type_version
from services.key_types_admin import KeyTypeService, TypeInUse
from utils.formatting import code, h

router = Router()

# The FSM data. The difference that waits for «Сохранить»: see _hold().
PENDING = "kt_pending"
# What a typed input is for: {"code", "setting", "version"}.
INPUT = "kt_input"
# The type being made: {"base", "settings": None — as its base has them —, "mark"}.
MADE = "kt_new"
_INPUT_MAX = 400
_HOLDERS_SHOWN = 10


# ── guards and parsing ───────────────────────────────────────────────────────


async def enter_types(callback: CallbackQuery, services: Services) -> KeyTypeService | None:
    """The common checks of every button: private chat, superadmin, the feature on."""
    if await enter(callback, services) is None:
        return None
    if services.key_types is None:
        raise InvalidOperation("own key types are not available", key="tpl_unavailable")
    return services.key_types


async def enter_types_message(message: Message, state: FSMContext, services: Services) -> KeyTypeService | None:
    if await enter_message(message, state, services) is None:
        return None
    if services.key_types is None:
        await state.set_state(None)
        raise InvalidOperation("own key types are not available", key="tpl_unavailable")
    return services.key_types


async def drop_type_input(state: FSMContext) -> None:
    """Leaving a prompt by a button ends its input, and what waited for «Сохранить»."""
    current = await state.get_state()
    if current is not None and current.startswith(KeyTypeStates.__name__):
        await state.set_state(None)
    data = await state.get_data()
    if any(data.get(key) is not None for key in (PENDING, INPUT, MADE)):
        await state.update_data(**{PENDING: None, INPUT: None, MADE: None})


def code_of(data: str | None, prefix: str) -> str:
    return (data or "").removeprefix(prefix).split(":")[0]


def _setting_of(own: OwnType, raw: str) -> str:
    """The setting number *raw* of a button; one its base does not have is a bad button."""
    index = int(raw)
    if index >= len(kb.SETTING_NAMES) or kb.SETTING_NAMES[index] not in settings_of(own.base):
        raise InvalidCallbackData(t("invalid_callback_btn"))
    return kb.SETTING_NAMES[index]


# ── screens ──────────────────────────────────────────────────────────────────


async def card_screen(svc: KeyTypeService, own: OwnType) -> tuple[str, InlineKeyboardMarkup]:
    example = None
    if own.name_template is not None:
        sample = BundleTemplate(id=0, name="", kind="extended", members=(TemplateMember(own.member, ROUTE_DIRECT),))
        example = next((name for _slot, name in await svc.templates.preview(sample)), None)
    return (card_text(own, await svc.usage(own.code), svc.settings, example),
            kb.type_card_keyboard(own, editor=await svc.templates.has_editor()))


async def _show_setting(message: Message | InaccessibleMessage | None, state: FSMContext, svc: KeyTypeService,
                        own: OwnType, name: str) -> None:
    """One setting. A typed one is waited for as long as this screen is open."""
    limits = await svc.limits()
    setting = SETTINGS[name]
    if setting.kind in ("word", "flag"):
        await drop_type_input(state)
    else:
        await state.set_state(KeyTypeStates.value)
        await state.update_data(**{INPUT: {"code": own.code, "setting": name, "version": type_version(own)}, PENDING: None})
    choices = limits.modes if name == MODE else setting.words
    await safe_edit_message_text(message, setting_text(own, name, svc.settings, limits),
                                 reply_markup=kb.setting_keyboard(own, name, choices))


# ── the save every change goes through ───────────────────────────────────────


def _said(own: OwnType) -> dict[str, Any]:
    return {"code": own.code, "base": own.base, "name": own.name, "name_template": own.name_template,
            "visibility": own.visibility, "settings": dump_settings(own.settings)}


def pending_type(pending: Mapping[str, Any]) -> OwnType:
    name_template = pending["name_template"]
    return OwnType(code=str(pending["code"]), name=str(pending["name"]), base=str(pending["base"]),
                   settings=parse_settings(str(pending["settings"])), visibility=str(pending["visibility"]),
                   name_template=str(name_template) if name_template is not None else None)


async def hold(state: FSMContext, new: OwnType, *, expected: str) -> str:
    """Keep *new* until «Сохранить» under its difference; the mark that button carries, so the button
    of an older difference saves nothing. *expected* '' — a type that is not there yet."""
    said = _said(new)
    mark = hashlib.sha256(json.dumps([said, expected], ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:12]
    await state.update_data(**{PENDING: {"new": said, "expected": expected, "mark": mark}})
    return mark


async def difference(
    state: FSMContext, svc: KeyTypeService, old: OwnType, new: OwnType, *, stale: bool = False, editor: bool = False,
) -> tuple[str, InlineKeyboardMarkup]:
    """The screen «было → стало» of a checked *new*, waiting for «Сохранить». *editor*: it came from the
    page of the editor."""
    text = difference_text(new, type_changes(old, new), await svc.usage(old.code), svc.settings,
                           shown=await svc.shown_to_clients(old, new), stale=stale)
    return text, kb.confirm_keyboard(await hold(state, new, expected=type_version(old)), f"kt:c:{old.code}", editor=editor)


async def propose(
    state: FSMContext, svc: KeyTypeService, actor: int, new: OwnType, *, expected: str,
) -> tuple[bool, str, InlineKeyboardMarkup]:
    """Save *new*, made from the version *expected* of its type — or, when somebody has a key of it,
    show what changes and for whom and wait. (whether it is saved, the screen to show)."""
    old = await svc.get(actor, new.code)
    if type_version(old) != expected:
        raise StaleVersion()
    clean, problems = await svc.problems(actor, new)
    for _place, error in problems:
        raise error
    if clean == old:
        await drop_type_input(state)
        return False, *await card_screen(svc, old)
    if (await svc.usage(old.code)).keys and replace(clean, visibility=old.visibility) != old:
        await drop_type_input(state)
        return False, *await difference(state, svc, old, clean)
    saved = await svc.save(actor, clean, expected=expected)
    await drop_type_input(state)
    return True, *await card_screen(svc, saved)


async def _press(callback: CallbackQuery, state: FSMContext, svc: KeyTypeService, new: OwnType, version: str) -> None:
    """:func:`propose` for a button drawn from *version*."""
    saved, text, markup = await propose(state, svc, callback.from_user.id, new, expected=version)
    await safe_callback_answer(callback, t("tpl_saved") if saved else None)
    await safe_edit_message_text(callback.message, text, reply_markup=markup)


async def _typed(message: Message, state: FSMContext, svc: KeyTypeService, new: OwnType, version: str, back: str) -> None:
    """:func:`propose` for a typed value; a refused one is asked for again."""
    assert message.from_user is not None
    try:
        _saved, text, markup = await propose(state, svc, message.from_user.id, new, expected=version)
    except StaleVersion as exc:
        await drop_type_input(state)
        await message.answer(h(service_error_text(exc)), reply_markup=kb.back_to(back))
        return
    except InvalidOperation as exc:
        await message.answer(f"{h(service_error_text(exc))}\n{t('tpl_try_again')}", reply_markup=kb.cancel_to(back))
        return
    await message.answer(text, reply_markup=markup)


@router.callback_query(F.data.regexp(r"^kt:ok:[0-9a-f]{12}$"))
async def type_save(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«Сохранить» under a difference: exactly what it showed, over exactly what it was shown against."""
    try:
        svc = await enter_types(callback, services)
        if svc is None:
            return
        actor = callback.from_user.id
        pending: Any = (await state.get_data()).get(PENDING)
        if not isinstance(pending, dict) or pending.get("mark") != code_of(callback.data, "kt:ok:"):
            raise InvalidOperation("nothing to confirm", key="tpl_nothing_pending")
        new = pending_type(pending["new"])
        if pending["expected"]:
            try:
                saved = await svc.save(actor, new, expected=str(pending["expected"]))
            except StaleVersion:
                # Changed while the difference was on the screen: the difference with what there is now.
                await safe_callback_answer(callback, t("tpl_doc_err_stale"), show_alert=True)
                text, markup = await difference(state, svc, await svc.get(actor, new.code), new, stale=True)
                await safe_edit_message_text(callback.message, text, reply_markup=markup)
                return
        else:
            saved = await svc.create(actor, name=new.name, base=new.base, settings=new.settings,
                                     name_template=new.name_template, visibility=new.visibility)
        await drop_type_input(state)
        await safe_callback_answer(callback, t("tpl_saved"))
        text, markup = await card_screen(svc, saved)
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── the list, a new type, the card ───────────────────────────────────────────


@router.callback_query(F.data == "kt:menu")
async def types_menu(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        svc = await enter_types(callback, services)
        if svc is None:
            return
        await drop_type_input(state)
        rows = await svc.overview(callback.from_user.id)
        await safe_callback_answer(callback)
        await put_away_open(callback.message, state)
        await safe_edit_message_text(callback.message, types_text(rows), reply_markup=kb.types_keyboard(rows))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "kt:new")
async def type_new(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """What a new type stands on, or what it is read from."""
    try:
        svc = await enter_types(callback, services)
        if svc is None:
            return
        await drop_type_input(state)
        await safe_callback_answer(callback)
        await put_away_open(callback.message, state)
        await safe_edit_message_text(callback.message, t("kt_new_ask"),
                                     reply_markup=kb.new_type_keyboard(editor=await svc.templates.has_editor()))
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def ask_new_name(callback: CallbackQuery, state: FSMContext, base: str, settings: str | None) -> None:
    """The name of a new type on *base*. *settings*: what it starts with, None — what its base has."""
    await state.set_state(KeyTypeStates.new_name)
    await state.update_data(**{MADE: {"base": base, "settings": settings}, PENDING: None})
    await safe_callback_answer(callback)
    await safe_edit_message_text(callback.message, t("kt_new_name_ask", base=h(member_title(base))), reply_markup=kb.cancel_to("kt:new"))


@router.callback_query(F.data.regexp(r"^kt:nb:\d$"))
async def type_new_base(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        svc = await enter_types(callback, services)
        if svc is None:
            return
        index = int(code_of(callback.data, "kt:nb:"))
        if index >= len(MEMBERS):
            raise InvalidCallbackData(t("invalid_callback_btn"))
        await ask_new_name(callback, state, MEMBERS[index], None)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^kt:nc:[0-9a-f]{12}$"))
async def type_new_imported(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«Создать тип» under what was read from a link: exactly those settings."""
    try:
        svc = await enter_types(callback, services)
        if svc is None:
            return
        pending: Any = (await state.get_data()).get(PENDING)
        if not isinstance(pending, dict) or pending.get("mark") != code_of(callback.data, "kt:nc:"):
            raise InvalidOperation("nothing to confirm", key="tpl_nothing_pending")
        await ask_new_name(callback, state, str(pending["new"]["base"]), str(pending["new"]["settings"]))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.message(KeyTypeStates.new_name)
async def type_new_name_input(message: Message, state: FSMContext, services: Services) -> None:
    """The name: the type is there, and only the admins can issue keys of it."""
    try:
        svc = await enter_types_message(message, state, services)
        if svc is None or message.from_user is None:
            return
        made: Any = (await state.get_data()).get(MADE)
        if not isinstance(made, dict):
            await state.set_state(None)
            raise InvalidOperation("nothing is being made", key="tpl_nothing_pending")
        settings = parse_settings(str(made["settings"])) if made["settings"] is not None else None
        try:
            own = await svc.create(message.from_user.id, name=(message.text or "")[:_INPUT_MAX], base=str(made["base"]), settings=settings)
        except InvalidOperation as exc:
            await message.answer(f"{h(service_error_text(exc))}\n{t('tpl_try_again')}", reply_markup=kb.cancel_to("kt:new"))
            return
        await drop_type_input(state)
        text, markup = await card_screen(svc, own)
        await message.answer(f"{t('kt_created')}\n\n{text}", reply_markup=markup)
    except Exception as exc:
        await answer_message_error(message, exc)


@router.callback_query(F.data.regexp(rf"^kt:c:{kb.CODE}$"))
async def type_card(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        svc = await enter_types(callback, services)
        if svc is None:
            return
        await drop_type_input(state)
        text, markup = await card_screen(svc, await svc.get(callback.from_user.id, code_of(callback.data, "kt:c:")))
        await safe_callback_answer(callback)
        await put_away_open(callback.message, state)
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(rf"^kt:cp:{kb.CODE}$"))
async def type_copy(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        svc = await enter_types(callback, services)
        if svc is None:
            return
        await drop_type_input(state)
        made = await svc.copy(callback.from_user.id, code_of(callback.data, "kt:cp:"))
        await safe_callback_answer(callback, t("tpl_created"))
        text, markup = await card_screen(svc, made)
        await safe_edit_message_text(callback.message, f"{t('kt_created')}\n\n{text}", reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── the settings ─────────────────────────────────────────────────────────────


@router.callback_query(F.data.regexp(rf"^kt:s:{kb.CODE}:\d{{1,2}}$"))
async def type_setting(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """One setting: what it is, what it is now, its choices or the input of it."""
    try:
        svc = await enter_types(callback, services)
        if svc is None or callback.data is None:
            return
        _, _, type_code, raw = callback.data.split(":")
        own = await svc.get(callback.from_user.id, type_code)
        name = _setting_of(own, raw)
        await safe_callback_answer(callback)
        await _show_setting(callback.message, state, svc, own, name)
    except Exception as exc:
        await answer_callback_error(callback, exc)


def _with(own: OwnType, name: str, value: Value | None) -> OwnType:
    settings = {key: old for key, old in own.settings.items() if key != name}
    return replace(own, settings=settings if value is None else {**settings, name: value})


@router.callback_query(F.data.regexp(rf"^kt:v:{kb.CODE}:\d{{1,2}}:(\d{{1,2}}|{kb.USUAL}):[0-9a-f]{{8}}$"))
async def type_setting_set(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """A choice of a setting's screen, or «↩️ Обычное»."""
    try:
        svc = await enter_types(callback, services)
        if svc is None or callback.data is None:
            return
        _, _, type_code, raw, choice, version = callback.data.split(":")
        own = await svc.get(callback.from_user.id, type_code)
        name = _setting_of(own, raw)
        setting = SETTINGS[name]
        value: Value | None = None
        if choice != kb.USUAL:
            if setting.kind == "flag":
                value = True
            elif int(choice) < len(setting.words):
                value = setting.words[int(choice)]
            else:
                raise InvalidCallbackData(t("invalid_callback_btn"))
        await _press(callback, state, svc, _with(own, name, value), version)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.message(KeyTypeStates.value)
async def type_value_input(message: Message, state: FSMContext, services: Services) -> None:
    """A typed value of a setting."""
    try:
        svc = await enter_types_message(message, state, services)
        if svc is None or message.from_user is None:
            return
        asked = await asked_type(state)
        name = str(asked["setting"])
        back = f"kt:c:{asked['code']}"
        own = await svc.get(message.from_user.id, str(asked["code"]))
        try:
            value = canonical(name, (message.text or "")[:_INPUT_MAX].strip() or "?")
        except InvalidOperation as exc:
            await message.answer(f"{h(service_error_text(exc))}\n{t('tpl_try_again')}", reply_markup=kb.cancel_to(back))
            return
        await _typed(message, state, svc, _with(own, name, value), str(asked["version"]), back)
    except Exception as exc:
        await answer_message_error(message, exc)


async def asked_type(state: FSMContext) -> dict[str, Any]:
    asked: Any = (await state.get_data()).get(INPUT)
    if not isinstance(asked, dict):
        await state.set_state(None)
        raise InvalidOperation("nothing is being edited", key="tpl_nothing_pending")
    return asked


# ── the names, who may issue it ──────────────────────────────────────────────


@router.callback_query(F.data.regexp(rf"^kt:e[nc]:{kb.CODE}$"))
async def type_name_ask(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«✏️ Название» (n) or «🏷 Имя в клиенте» (c)."""
    try:
        svc = await enter_types(callback, services)
        if svc is None or callback.data is None:
            return
        client = callback.data.startswith("kt:ec:")
        own = await svc.get(callback.from_user.id, code_of(callback.data, "kt:ec:" if client else "kt:en:"))
        await state.set_state(KeyTypeStates.name_template if client else KeyTypeStates.name)
        await state.update_data(**{INPUT: {"code": own.code, "version": type_version(own)}, PENDING: None})
        await safe_callback_answer(callback)
        if client:
            now = code(own.name_template) if own.name_template else t("kt_name_style")
            text = "\n".join([t("kt_client_name_ask"), "", t("kt_now", value=now), "",
                              placeholders_help(list(await svc.templates.placeholders())), t("tpl_sg_no_n")])
            await safe_edit_message_text(callback.message, text, reply_markup=kb.client_name_keyboard(own))
        else:
            await safe_edit_message_text(callback.message, t("kt_name_ask", name=code(own.name)), reply_markup=kb.cancel_to(f"kt:c:{own.code}"))
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def _name_input(message: Message, state: FSMContext, services: Services, *, client: bool) -> None:
    svc = await enter_types_message(message, state, services)
    if svc is None or message.from_user is None:
        return
    asked = await asked_type(state)
    own = await svc.get(message.from_user.id, str(asked["code"]))
    text = (message.text or "")[:_INPUT_MAX].strip()
    # An empty message (a photo) is no way to clear a name: that is a button.
    new = replace(own, name_template=text or "\n") if client else replace(own, name=text)
    await _typed(message, state, svc, new, str(asked["version"]), f"kt:c:{own.code}")


@router.message(KeyTypeStates.name)
async def type_name_input(message: Message, state: FSMContext, services: Services) -> None:
    try:
        await _name_input(message, state, services, client=False)
    except Exception as exc:
        await answer_message_error(message, exc)


@router.message(KeyTypeStates.name_template)
async def type_client_name_input(message: Message, state: FSMContext, services: Services) -> None:
    try:
        await _name_input(message, state, services, client=True)
    except Exception as exc:
        await answer_message_error(message, exc)


@router.callback_query(F.data.regexp(rf"^kt:er:{kb.CODE}:[0-9a-f]{{8}}$"))
async def type_client_name_reset(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """The name in the client back to the one by the style."""
    try:
        svc = await enter_types(callback, services)
        if svc is None or callback.data is None:
            return
        _, _, type_code, version = callback.data.split(":")
        own = await svc.get(callback.from_user.id, type_code)
        await _press(callback, state, svc, replace(own, name_template=None), version)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(rf"^kt:vis:{kb.CODE}:[ae]:[0-9a-f]{{8}}$"))
async def type_visibility(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Who may issue a single key of the type: every approved user (e) or the admins only (a)."""
    try:
        svc = await enter_types(callback, services)
        if svc is None or callback.data is None:
            return
        _, _, type_code, letter, version = callback.data.split(":")
        own = await svc.get(callback.from_user.id, type_code)
        await _press(callback, state, svc, replace(own, visibility="approved" if letter == "e" else "admins"), version)
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── the delete ───────────────────────────────────────────────────────────────


async def _in_use(callback: CallbackQuery, svc: KeyTypeService, own: OwnType) -> None:
    """Why the type stays, and the way to every place that keeps it (the first few keys)."""
    usage = await svc.usage(own.code)
    holders = await svc.holders(own.code, _HOLDERS_SHOWN)
    lines = [h(service_error_text(TypeInUse(own, usage)))]
    if len(holders) < usage.singles + usage.subscriptions:
        lines += ["", t("kt_in_use_more", shown=len(holders))]
    await safe_edit_message_text(callback.message, "\n".join(lines),
                                 reply_markup=kb.in_use_keyboard(own, usage.templates, holders, callback.from_user.id))


@router.callback_query(F.data.regexp(rf"^kt:d:{kb.CODE}$"))
async def type_delete_ask(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        svc = await enter_types(callback, services)
        if svc is None:
            return
        await drop_type_input(state)
        own = await svc.get(callback.from_user.id, code_of(callback.data, "kt:d:"))
        usage = await svc.usage(own.code)
        await safe_callback_answer(callback)
        if usage.keys or usage.templates:
            await _in_use(callback, svc, own)
            return
        await safe_edit_message_text(callback.message, t("kt_delete_ask", name=h(own.name)), reply_markup=kb.delete_keyboard(own))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(rf"^kt:dok:{kb.CODE}:[0-9a-f]{{8}}$"))
async def type_delete(callback: CallbackQuery, services: Services) -> None:
    """The delete the screen above asked about: of the type as it was shown there."""
    try:
        svc = await enter_types(callback, services)
        if svc is None or callback.data is None:
            return
        _, _, type_code, version = callback.data.split(":")
        own = await svc.get(callback.from_user.id, type_code)
        if type_version(own) != version:
            raise StaleVersion()
        try:
            await svc.delete(callback.from_user.id, own.code)
        except TypeInUse:  # since the question was asked
            await safe_callback_answer(callback)
            await _in_use(callback, svc, own)
            return
        await safe_callback_answer(callback, t("tpl_deleted"))
        rows = await svc.overview(callback.from_user.id)
        await safe_edit_message_text(callback.message, types_text(rows), reply_markup=kb.types_keyboard(rows))
    except Exception as exc:
        await answer_callback_error(callback, exc)
