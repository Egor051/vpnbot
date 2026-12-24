"""Keyboards of «🧩 Мини-апп» (``mapp:*``, docs/miniapp.md) and the button that opens the editor.

The editor is opened by a button of the ORDINARY keyboard: Telegram takes what a page sends back
(``sendData``) only from there. It is the one such keyboard of the bot, and it is taken away as soon
as the editor has answered or was closed.
"""

from __future__ import annotations

from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    WebAppInfo,
)

from i18n import t, use_locale
from services.miniapp import LEAVE, PAGES_SETTINGS, MiniAppState, Wizard
from services.template_text import LANGUAGES


def _btn(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def _markup(*rows: list[InlineKeyboardButton]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[row for row in rows if row])


def _pages() -> list[InlineKeyboardButton]:
    return [InlineKeyboardButton(text=t("btn_mapp_pages"), url=PAGES_SETTINGS)]


def back_keyboard() -> InlineKeyboardMarkup:
    return _markup([_btn(t("btn_back"), "mapp:menu")])


def menu_keyboard(state: MiniAppState) -> InlineKeyboardMarkup:
    if state.wizard is not None:
        own = [_btn(t("btn_mapp_wizard"), "mapp:where")]
    elif state.host:
        own = [_btn(t("btn_mapp_leave"), "mapp:leave")]
    else:
        own = [_btn(t("btn_mapp_own"), "mapp:own")]
    return _markup(
        [_btn(t("btn_mapp_check"), "mapp:check")],
        _pages() if not state.check.ok else [],
        own,
        [_btn(t("btn_back"), "tpl:menu")],
    )


def name_keyboard() -> InlineKeyboardMarkup:
    return _markup([_btn(t("btn_cancel"), "mapp:menu")])


def github_keyboard(*, sure: bool = False) -> InlineKeyboardMarkup:
    """*sure*: the bot did not see the name at GitHub, the owner may go on without that."""
    return _markup(
        _pages(), [_btn(t("btn_mapp_github_done"), "mapp:gh")],
        [_btn(t("btn_mapp_github_sure"), "mapp:ghs")] if sure else [],
        [_btn(t("btn_mapp_cancel"), "mapp:stop")],
    )


def dns_keyboard(*, write: bool = True) -> InlineKeyboardMarkup:
    """*write*: the record's plan is on the screen; without it «Готово» makes the plan again."""
    return _markup(
        [_btn(t("btn_mapp_record"), "mapp:dns") if write else _btn(t("btn_mapp_github_done"), "mapp:gh")],
        [_btn(t("btn_mapp_cancel"), "mapp:stop")],
    )


def wait_keyboard(wizard: Wizard) -> InlineKeyboardMarkup:
    leaving = wizard.step == LEAVE
    return _markup(
        [_btn(t("btn_mapp_repeat"), "mapp:again") if wizard.over else _btn(t("btn_mapp_check"), "mapp:look")],
        _pages(),
        [_btn(t("btn_mapp_stop") if leaving else t("btn_mapp_cancel"), "mapp:stop")],
    )


def leave_keyboard(*, record: bool) -> InlineKeyboardMarkup:
    return _markup(
        [_btn(t("btn_mapp_record_delete") if record else t("btn_mapp_off"), "mapp:leaveok")],
        [_btn(t("btn_cancel"), "mapp:menu")],
    )


def done_keyboard() -> InlineKeyboardMarkup:
    return _markup(_pages(), [_btn(t("btn_back"), "mapp:menu")])


# ── the editor ───────────────────────────────────────────────────────────────


def editor_keyboard(url: str) -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=t("btn_mapp_open"), web_app=WebAppInfo(url=url))], [KeyboardButton(text=t("btn_mapp_close"))]],
        resize_keyboard=True, is_persistent=True)


def editor_cancel_keyboard(template_id: int) -> InlineKeyboardMarkup:
    return _markup([_btn(t("btn_cancel"), f"tpl:appx:{template_id}")])


def refused_keyboard(template_id: int) -> InlineKeyboardMarkup:
    """The editor cannot be opened: the text, and why."""
    return _markup(
        [_btn(t("btn_tpl_text"), f"tpl:tx:{template_id}") if template_id else _btn(t("btn_tpl_from_text"), "tpl:newt")],
        [_btn(t("btn_mapp_section"), "mapp:menu")],
        [_btn(t("btn_back"), f"tpl:t:{template_id}" if template_id else "tpl:new")],
    )


def templates_keyboard() -> InlineKeyboardMarkup:
    return _markup([_btn(t("btn_back"), "tpl:new")])


def close_words() -> frozenset[str]:
    """What «Закрыть редактор» sends, in every language: it may have been switched since."""
    words = set()
    for locale in LANGUAGES:
        with use_locale(locale):
            words.add(t("btn_mapp_close"))
    return frozenset(words)
