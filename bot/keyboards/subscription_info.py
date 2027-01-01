"""Keyboards of «💬 Поддержка и объявление» (``admin:aio:say*``, bot/handlers/admin_subscription_info.py)."""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from i18n import t
from services.subscription_info import SubscriptionInfo

SAY = "admin:aio:say"


def _btn(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def info_keyboard(info: SubscriptionInfo) -> InlineKeyboardMarkup:
    rows = [
        [_btn(t("btn_say_support"), f"{SAY}:support")],
        [_btn(t("btn_say_support_off"), f"{SAY}:support:off")] if info.support else [],
        [_btn(t("btn_say_announce"), f"{SAY}:announce")],
        [_btn(t("btn_say_announce_off"), f"{SAY}:announce:off")] if info.announce else [],
        [_btn(t("btn_say_page_on" if info.page else "btn_say_page_off"), f"{SAY}:page:{0 if info.page else 1}")],
        [_btn(t("btn_back"), "admin:aio")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=[row for row in rows if row])


def info_cancel_keyboard() -> InlineKeyboardMarkup:
    """Under a question: back to the section without an answer."""
    return InlineKeyboardMarkup(inline_keyboard=[[_btn(t("btn_cancel"), SAY)]])
