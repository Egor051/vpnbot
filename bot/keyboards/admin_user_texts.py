"""Keyboards of «✏️ Тексты бота» (``utx:*`` callbacks). docs/user-texts.md.

A text is named by its slot. A button that changes one carries the state it was drawn from
(services/user_texts_admin.SlotState.version): over another one the service refuses it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot.keyboards.common import FAQ_TOPICS
from i18n import t
from services.template_text import LANGUAGES
from services.user_texts import FAQ_PREFIX, GROUPS, SLOTS
from services.user_texts_admin import AUTOMATIC, BOTH, HIDDEN, OWN, PLACEHOLDER, SlotState

SLOT = r"(?:faq:)?[a-z0-9_]{1,40}"
VERSION = r"[0-9a-f]{8}"
# «Ещё на заглушках»: a list across the groups.
PLACEHOLDERS = "stub"
PAGE = 8
MARKS = {OWN: "✏️", PLACEHOLDER: "📄", HIDDEN: "🙈", AUTOMATIC: "⚙️"}
FLAGS = {"ru": "🇷🇺", "en": "🇬🇧"}
_FAQ_BUTTONS = dict(FAQ_TOPICS)


def _btn(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def slot_title(slot_id: str) -> str:
    """What the admin knows a text as: «Правила пользования»."""
    if slot_id.startswith(FAQ_PREFIX):
        return t("utx_slot_answer", question=t(_FAQ_BUTTONS[slot_id.removeprefix(FAQ_PREFIX)]))
    return t(f"utx_slot_{slot_id}")


def listed(states: Mapping[str, SlotState], group: str) -> list[SlotState]:
    """What a list shows: a group, or everything that is still a placeholder."""
    if group == PLACEHOLDERS:
        return [state for state in states.values() if state.kind == PLACEHOLDER]
    return [state for state in states.values() if state.slot.group == group]


def page_of(slot_id: str) -> int:
    """The page of its group a text stands on."""
    group = [slot.id for slot in SLOTS.values() if slot.group == SLOTS[slot_id].group]
    return group.index(slot_id) // PAGE


def menu_keyboard(states: Mapping[str, SlotState]) -> InlineKeyboardMarkup:
    """The groups with the number of their texts, above them the way to what is still a placeholder."""
    left = len(listed(states, PLACEHOLDERS))
    buttons = [[_btn(t("btn_utx_left", count=left), f"utx:g:{PLACEHOLDERS}:0")]] if left else []
    for group in GROUPS:
        rows = listed(states, group)
        waiting = sum(state.kind == PLACEHOLDER for state in rows)
        count = f"{len(rows)}, {MARKS[PLACEHOLDER]} {waiting}" if waiting else str(len(rows))
        buttons.append([_btn(f"{t(f'utx_group_{group}')} ({count})", f"utx:g:{group}:0")])
    buttons.append([_btn(t("btn_back"), "admin:grp:comms")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def group_keyboard(rows: Sequence[SlotState], group: str, page: int) -> InlineKeyboardMarkup:
    buttons = [[_btn(f"{MARKS[state.kind]} {slot_title(state.slot.id)}", f"utx:s:{state.slot.id}")]
               for state in rows[page * PAGE:(page + 1) * PAGE]]
    turn = [_btn(t("btn_prev"), f"utx:g:{group}:{page - 1}")] if page > 0 else []
    if (page + 1) * PAGE < len(rows):
        turn.append(_btn(t("btn_next"), f"utx:g:{group}:{page + 1}"))
    if turn:
        buttons.append(turn)
    buttons.append([_btn(t("btn_back"), "utx:menu")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def card_keyboard(state: SlotState, *, from_placeholders: bool = False) -> InlineKeyboardMarkup:
    """*from_placeholders*: opened from «Ещё на заглушках», «Назад» leads there."""
    slot, version = state.slot, state.version()
    buttons = [
        [_btn(t("btn_utx_edit", flag=FLAGS[language]), f"utx:e:{slot.id}:{language}") for language in LANGUAGES],
        [_btn(t("btn_utx_view"), f"utx:v:{slot.id}:ru")],
    ]
    if slot.can_hide:
        buttons.append([_btn(t("btn_utx_show" if state.hidden else "btn_utx_hide"), f"utx:h:{slot.id}:{int(not state.hidden)}:{version}")])
    undoable = state.undoable
    buttons += [[_btn(t("btn_utx_previous") + (f" {FLAGS[which]}" if len(undoable) > 1 and which != BOTH else ""),
                      f"utx:u:{slot.id}:{which}:{version}")] for which in undoable]
    if any(row.text is not None for row in state.rows.values()):
        buttons.append([_btn(t("btn_utx_automatic" if slot.automatic else "btn_utx_placeholder"), f"utx:r:{slot.id}")])
    back = f"utx:g:{PLACEHOLDERS}:0" if from_placeholders else f"utx:g:{slot.group}:{page_of(slot.id)}"
    buttons.append([_btn(t("btn_back"), back)])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def view_keyboard(slot_id: str, language: str) -> InlineKeyboardMarkup:
    """Under the screen as a user sees it: the other language, and back to the card."""
    other = next(code for code in LANGUAGES if code != language)
    return InlineKeyboardMarkup(inline_keyboard=[
        [_btn(t(f"tpl_lang_{other}"), f"utx:v:{slot_id}:{other}")],
        [_btn(t("btn_back"), f"utx:s:{slot_id}")],
    ])


def cancel_keyboard(slot_id: str) -> InlineKeyboardMarkup:
    """Under the prompt: back to the card, which ends the input."""
    return InlineKeyboardMarkup(inline_keyboard=[[_btn(t("btn_cancel"), f"utx:s:{slot_id}")]])


def save_keyboard(slot_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [_btn(t("btn_utx_save"), f"utx:w:{slot_id}")],
        [_btn(t("btn_cancel"), f"utx:s:{slot_id}")],
    ])


def reset_keyboard(state: SlotState) -> InlineKeyboardMarkup:
    slot = state.slot
    return InlineKeyboardMarkup(inline_keyboard=[
        [_btn(t("btn_utx_automatic_yes" if slot.automatic else "btn_utx_placeholder_yes"), f"utx:rr:{slot.id}:{state.version()}")],
        [_btn(t("btn_cancel"), f"utx:s:{slot.id}")],
    ])
