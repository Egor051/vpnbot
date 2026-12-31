"""«✏️ Тексты бота» — what the owner says to the users, changed from the admin panel (docs/user-texts.md).

Opened from «📢 Рассылки». The rules and the writes are services/user_texts_admin.UserTextAdmin; here are
the screens:

* the groups, a group's texts, «Ещё на заглушках» alone;
* a text's card: where it is seen, how it looks now in both languages, what can be done with it;
* a change, as with the description of a template: the current text is sent to be copied and changed, the
  answer is checked and shown on the WHOLE screen a user will see it on, and only then saved;
* hide / show, the previous text, the placeholder again (asked first).

Superadmin only: every handler checks it itself, so a replayed button is refused, not just hidden. No code of
the second factor: only words change, never an access or the server.
"""

from __future__ import annotations

import logging
from typing import Any

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from aiogram.types import User as TgUser

from bot import input_prompt
from bot.container import Services
from bot.fsm.states import UserTextStates
from bot.guards import require_superadmin
from bot.handlers.common import answer_callback_error, answer_message_error, service_error_text
from bot.keyboards import admin_user_texts as kb
from bot.messages import safe_callback_answer, safe_edit_message_text
from bot.private_chat import ensure_private_callback, ensure_private_message
from bot.protocol_texts import automatic_faq_answer
from bot.user_text_screens import current_place, preview, visible_now, whole_answer
from i18n import t, use_locale
from services.errors import InvalidOperation
from services.template_text import LANGUAGES, fill_html, from_html, from_message, plain
from services.user_texts import ALERT, FAQ_PREFIX, HTML, SLOTS, Slot, drafted, shown
from services.user_texts_admin import AUTOMATIC, HIDDEN, SlotState, UserTextAdmin
from utils.formatting import code, h, pre

router = Router()
logger = logging.getLogger(__name__)

# The FSM data: {"slot", "language", "version"}; the same with the checked "text" waits for «Сохранить».
_EDIT = "utx_edit"
_PENDING = "utx_pending"
# The card was opened from «Ещё на заглушках».
_FROM = "utx_from_placeholders"
# How much of a text the card shows in one language: two of them and the rest fit one message.
_SHOWN_MAX = 900


async def enter(callback: CallbackQuery, services: Services) -> UserTextAdmin | None:
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return None
    if callback.from_user is None or callback.message is None or callback.data is None:
        return None
    await require_superadmin(services, callback.from_user.id)
    return _service(services)


async def enter_message(message: Message, services: Services) -> UserTextAdmin | None:
    if message.from_user is None or not await ensure_private_message(message, t("admin_private_only_text")):
        return None
    await require_superadmin(services, message.from_user.id)
    return _service(services)


def _service(services: Services) -> UserTextAdmin:
    if services.user_texts is None:
        raise InvalidOperation("the texts are not available", key="utx_err_unknown")
    return services.user_texts


async def drop_input(state: FSMContext | None) -> None:
    """Leaving a prompt by a button ends its input."""
    if state is None:
        return
    if (await state.get_state() or "").startswith(UserTextStates.__name__):
        await state.set_state(None)
    await state.update_data({_EDIT: None, _PENDING: None})


def _slot_of(data: str, prefix: str) -> tuple[str, list[str]]:
    """``utx:<x>:<slot>[:…]`` → the slot and what follows it; the slot of an answer has a colon itself."""
    parts = data.removeprefix(prefix).split(":")
    slot_id = f"{parts[0]}:{parts[1]}" if parts[0] == FAQ_PREFIX.rstrip(":") else parts[0]
    if slot_id not in SLOTS:
        raise InvalidOperation("no such text", key="utx_err_unknown")
    return slot_id, parts[1 + slot_id.count(":"):]


# ── text ─────────────────────────────────────────────────────────────────────


async def current_marks(services: Services, state: SlotState, language: str) -> str:
    """What a user reads in *language* now, as the admin writes it: the owner's text — in the other language
    when there is none in this one — or the placeholder, or the answer the bot puts together."""
    slot = state.slot
    own = state.own(language) or next((text for other in LANGUAGES if (text := state.own(other)) is not None), None)
    if own is not None:
        return own
    with use_locale(language):
        if slot.automatic:
            return from_html(automatic_faq_answer(slot.id.removeprefix(FAQ_PREFIX), (await current_place(services)).available))
        text = t(slot.id)
    return from_html(text) if slot.kind == HTML else text


def _shown_text(slot: Slot, marks: str) -> str:
    """A text on the card: with its formatting, its beginning alone when it is long."""
    seen = plain(marks) if slot.kind == HTML else marks
    if len(seen) > _SHOWN_MAX:
        return f"{h(seen[:_SHOWN_MAX].rstrip())}…\n{t('utx_cut')}"
    return fill_html(marks, {}) if slot.kind == HTML else h(marks)


def _source(state: SlotState, language: str) -> str:
    if state.own(language) is not None:
        return t("utx_is_own")
    if any(state.own(other) is not None for other in LANGUAGES):
        return t("utx_is_other")
    return t("utx_is_automatic" if state.slot.automatic else "utx_is_placeholder")


async def card_text(services: Services, state: SlotState) -> str:
    slot = state.slot
    lines = [f"<b>{h(kb.slot_title(slot.id))}</b>", "", t("utx_where", where=t(slot.where))]
    if slot.params:
        lines.append(t("utx_params", names=", ".join(code(f"{{{name}}}") for name in slot.params)))
    if not visible_now(slot.id, await current_place(services)):
        lines.append(t("utx_not_now"))
    answer = whole_answer(slot.id)
    if answer is not None and shown().own(answer, LANGUAGES[0]) is not None:
        lines.append(t("utx_behind_answer"))
    whole_topic = slot.automatic or slot.id == "faq_device"
    if state.kind == HIDDEN:
        lines.append(t("utx_topic_hidden" if whole_topic else "utx_hidden"))
    if slot.automatic and any(state.own(language) is not None for language in LANGUAGES):
        lines.append(t("utx_answer_fixed"))
    for language in LANGUAGES:
        lines += ["", f"<b>{t(f'tpl_lang_{language}')}</b> · {_source(state, language)}"]
        # The same words twice would only push the rest out: the other language is right there.
        if state.own(language) is not None or not any(state.own(other) is not None for other in LANGUAGES):
            lines.append(f"<blockquote>{_shown_text(slot, await current_marks(services, state, language))}</blockquote>")
    return "\n".join(lines)


def ask_text(slot: Slot, language: str) -> str:
    """The prompt of a change: the limit, the formatting, the placeholders."""
    lines = [t("utx_ask", name=h(kb.slot_title(slot.id)), language=t(f"tpl_lang_{language}")), ""]
    if slot.kind == HTML:
        lines += [t("utx_ask_limit", max=slot.max_len), t("utx_ask_marks")]
    else:
        lines.append(t("utx_ask_alert" if slot.kind == ALERT else "utx_ask_button", max=slot.max_len))
    lines += [t("utx_ask_param" if name in slot.required else "utx_ask_param_free", name=code(f"{{{name}}}"), what=t(f"utx_param_{name}"))
              for name in slot.params]
    lines[-1] = lines[-1].removesuffix(";") + "."
    return "\n".join([*lines, "", t("utx_ask_then")])


async def seen_by_user(services: Services, slot: Slot, language: str, reader: TgUser) -> str:
    """The whole screen in *language*; of an alert and a button — the text and its length."""
    place = await current_place(services)
    with use_locale(language):
        text = preview(slot.id, place, reader)
    if not text:
        return t("utx_view_hidden")
    return text if slot.kind == HTML else f"{h(text)}\n\n{t('utx_view_length', got=len(text), max=slot.max_len)}"


# ── the lists and the card ───────────────────────────────────────────────────


@router.callback_query(F.data == "utx:menu")
async def texts_menu(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None:
            return
        await drop_input(state)
        states = await svc.states(callback.from_user.id)
        left = len(kb.listed(states, kb.PLACEHOLDERS))
        await safe_callback_answer(callback)
        await safe_edit_message_text(
            callback.message, "\n\n".join([t("utx_menu"), t("utx_menu_left", count=left) if left else t("utx_menu_none_left")]),
            reply_markup=kb.menu_keyboard(states))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^utx:g:(menu|keys|access|notify|faq|stub):\d{1,2}$"))
async def texts_group(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    """One group, or everything that is still a placeholder."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        await drop_input(state)
        _, _, group, page = callback.data.split(":")
        rows = kb.listed(await svc.states(callback.from_user.id), group)
        if state is not None:
            await state.update_data({_FROM: group == kb.PLACEHOLDERS})
        shown_page = min(int(page), max(0, (len(rows) - 1) // kb.PAGE))
        title = t("utx_group_stub") if group == kb.PLACEHOLDERS else t(f"utx_group_{group}")
        legend = t("utx_menu_none_left") if not rows else t("utx_legend_faq" if group == "faq" else "utx_legend")
        await safe_callback_answer(callback)
        await safe_edit_message_text(
            callback.message, f"<b>{title}</b>\n\n{legend}", reply_markup=kb.group_keyboard(rows, group, shown_page))
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def show_card(callback: CallbackQuery, services: Services, svc: UserTextAdmin, slot_id: str, state: FSMContext | None) -> None:
    found = await svc.state(callback.from_user.id, slot_id)
    from_placeholders = bool((await state.get_data()).get(_FROM)) if state is not None else False
    await safe_edit_message_text(
        callback.message, await card_text(services, found), reply_markup=kb.card_keyboard(found, from_placeholders=from_placeholders))


@router.callback_query(F.data.regexp(rf"^utx:s:{kb.SLOT}$"))
async def text_card(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    try:
        svc = await enter(callback, services)
        if svc is None or callback.data is None:
            return
        await drop_input(state)
        slot_id, _ = _slot_of(callback.data, "utx:s:")
        await safe_callback_answer(callback)
        await show_card(callback, services, svc, slot_id, state)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(rf"^utx:v:{kb.SLOT}:(ru|en)$"))
async def text_view(callback: CallbackQuery, services: Services) -> None:
    """«👁 Как увидит пользователь»."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        slot_id, (language,) = _slot_of(callback.data, "utx:v:")
        text = await seen_by_user(services, SLOTS[slot_id], language, callback.from_user)
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, text, reply_markup=kb.view_keyboard(slot_id, language))
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── a change ─────────────────────────────────────────────────────────────────


@router.callback_query(F.data.regexp(rf"^utx:e:{kb.SLOT}:(ru|en)$"))
async def text_ask(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Send the current text to be copied, and ask for the new one."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        slot_id, (language,) = _slot_of(callback.data, "utx:e:")
        found = await svc.state(callback.from_user.id, slot_id)
        current = await current_marks(services, found, language)
        await state.set_state(UserTextStates.text)
        await state.update_data({_EDIT: {"slot": slot_id, "language": language, "version": found.version(language)}, _PENDING: None})
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, ask_text(found.slot, language), reply_markup=kb.cancel_keyboard(slot_id))
        if isinstance(callback.message, Message):
            await callback.message.answer(pre(current))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.message(UserTextStates.text)
async def text_input(message: Message, state: FSMContext, services: Services) -> None:
    """The typed text: checked, then the whole screen as a user will see it, and «Сохранить»."""
    try:
        svc = await enter_message(message, services)
        if svc is None or message.from_user is None:
            return
        edit: Any = (await state.get_data()).get(_EDIT)
        if not isinstance(edit, dict) or edit.get("slot") not in SLOTS or edit.get("language") not in LANGUAGES:
            await state.set_state(None)
            raise InvalidOperation("the input is lost", key="utx_err_nothing")
        slot, language = SLOTS[edit["slot"]], str(edit["language"])
        typed = message.text or ""
        try:
            text = await svc.check(slot, language, from_message(typed, message.entities) if slot.kind == HTML else typed)
        except InvalidOperation as exc:
            await message.answer(f"{h(service_error_text(exc))}\n{t('tpl_try_again')}", reply_markup=kb.cancel_keyboard(slot.id))
            return
        with drafted(shown().with_text(slot.id, language, text)):
            screen = await seen_by_user(services, slot, language, message.from_user)
        # The input stays open: another text gives another preview, until saved or cancelled.
        await state.update_data({_PENDING: {**edit, "text": text}})
        input_prompt.accepted()
        await message.answer(screen)
        found = await svc.state(message.from_user.id, slot.id)
        hidden = f"\n\n{t('utx_confirm_hidden')}" if found.hidden else ""
        await message.answer(t("utx_confirm") + hidden, reply_markup=kb.save_keyboard(slot.id))
    except Exception as exc:
        await answer_message_error(message, exc)


@router.callback_query(F.data.regexp(rf"^utx:w:{kb.SLOT}$"))
async def text_save(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«Сохранить» under the preview: the text it showed, checked again."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        slot_id, _ = _slot_of(callback.data, "utx:w:")
        pending: Any = (await state.get_data()).get(_PENDING)
        if not isinstance(pending, dict) or pending.get("slot") != slot_id:
            raise InvalidOperation("nothing to confirm", key="utx_err_nothing")
        await svc.save(callback.from_user.id, slot_id, str(pending.get("language")), str(pending.get("text")), str(pending.get("version")))
        await drop_input(state)
        await safe_callback_answer(callback, t("tpl_saved"))
        await show_card(callback, services, svc, slot_id, state)
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── hide, the previous text, the placeholder ─────────────────────────────────


@router.callback_query(F.data.regexp(rf"^utx:h:{kb.SLOT}:[01]:{kb.VERSION}$"))
async def text_hide(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        slot_id, (hide, version) = _slot_of(callback.data, "utx:h:")
        await svc.set_hidden(callback.from_user.id, slot_id, hide == "1", version)
        await safe_callback_answer(callback, t("utx_now_hidden" if hide == "1" else "utx_now_shown"))
        await show_card(callback, services, svc, slot_id, state)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(rf"^utx:u:{kb.SLOT}:(ru|en|all):{kb.VERSION}$"))
async def text_previous(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    """«↩️ Прошлый вариант»: the two texts change places, so a second press takes it back."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        slot_id, (which, version) = _slot_of(callback.data, "utx:u:")
        await svc.undo(callback.from_user.id, slot_id, which, version)
        await safe_callback_answer(callback, t("utx_now_previous"))
        await show_card(callback, services, svc, slot_id, state)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(rf"^utx:r:{kb.SLOT}$"))
async def text_reset_ask(callback: CallbackQuery, services: Services) -> None:
    """«📄 Вернуть заглушку»: what the users will read instead, and «Да»."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        slot_id, _ = _slot_of(callback.data, "utx:r:")
        found = await svc.state(callback.from_user.id, slot_id)
        empty = SlotState(found.slot, {})
        after = [f"<b>{t(f'tpl_lang_{language}')}</b>\n<blockquote>{_shown_text(found.slot, await current_marks(services, empty, language))}</blockquote>"
                 for language in LANGUAGES]
        ask = t("utx_reset_ask_automatic" if empty.kind == AUTOMATIC else "utx_reset_ask", name=h(kb.slot_title(slot_id)))
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, "\n\n".join([ask, *after]), reply_markup=kb.reset_keyboard(found))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(rf"^utx:rr:{kb.SLOT}:{kb.VERSION}$"))
async def text_reset(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        slot_id, (version,) = _slot_of(callback.data, "utx:rr:")
        await svc.reset(callback.from_user.id, slot_id, version)
        await safe_callback_answer(callback, t("tpl_saved"))
        await show_card(callback, services, svc, slot_id, state)
    except Exception as exc:
        await answer_callback_error(callback, exc)
