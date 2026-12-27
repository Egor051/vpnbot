"""«🛟 Бот-спасатель»: the screen (bot/handlers/admin_rescue.py, docs/rescue-bot.md)."""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from i18n import t
from services.rescue import RescueStatus
from utils.formatting import h

BACK = "admin:grp:ops"


def _row(text: str, data: str) -> list[InlineKeyboardButton]:
    return [InlineKeyboardButton(text=text, callback_data=data)]


def rescue_text(status: RescueStatus, waiting: list[str], notice: str = "") -> str:
    """*waiting*: the superadmins who have not pressed «Start» in the rescue bot yet."""
    lines = [t("rescue_title"), "", t("rescue_about")]
    lines += ["", t(f"rescue_state_{status.state}", bot=h(status.username))]
    if status.configured and waiting:
        lines += ["", t("rescue_waiting", bot=h(status.username), names=", ".join(waiting))]
    if status.configured:
        lines += ["", t("rescue_watch_hint")]
    if notice:
        lines += ["", notice]
    return "\n".join(lines)


def rescue_keyboard(status: RescueStatus) -> InlineKeyboardMarkup:
    if not status.configured:
        rows = [_row(t("btn_rescue_connect"), "rsc:set")]
    else:
        rows = [
            *([_row(t("btn_rescue_start"), "rsc:start")] if status.state in ("stopped", "silent") else []),
            [InlineKeyboardButton(text=t("btn_rescue_open", bot=status.username), url=f"https://t.me/{status.username}?start=1")],
            _row(t("btn_rescue_test"), "rsc:test"),
            _row(t("btn_rescue_replace"), "rsc:set"),
            _row(t("btn_rescue_off"), "rsc:off"),
        ]
    return InlineKeyboardMarkup(inline_keyboard=[*rows, _row(t("btn_back"), BACK)])


def prompt_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[_row(t("btn_cancel"), "rsc:menu")])


def off_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[_row(t("btn_rescue_off_go"), "rsc:off:go"), _row(t("btn_cancel"), "rsc:menu")])
