"""Keyboards of «📦 Geo-файлы» (``geo:*``, docs/geo-files.md)."""

from __future__ import annotations

from collections.abc import Sequence

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from i18n import t
from services.geo_admin import EVERY, OFF, WEEK, GeoOverview, GeoState
from services.geo_serving import OwnCategory
from utils.display_time import clock, local_minute

# The hours to choose from (UTC), every three.
HOURS = tuple(range(0, 24, 3))


def _btn(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def _markup(*rows: list[InlineKeyboardButton]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[row for row in rows if row])


def back_keyboard(to: str = "geo:menu") -> InlineKeyboardMarkup:
    return _markup([_btn(t("btn_back"), to)])


def menu_keyboard(overview: GeoOverview) -> InlineKeyboardMarkup:
    state = overview.state
    return _markup(
        [_btn(t("btn_rt_off"), "geo:off") if state.on else _btn(t("btn_rt_on"), "geo:on")],
        [_btn(t("btn_geo_update"), "geo:up")],
        [_btn(t("btn_geo_back"), f"geo:back:{state.previous}")] if overview.can_go_back else [],
        [_btn(t("btn_geo_when"), "geo:when")],
        [_btn(t("btn_geo_own", count=len(overview.own)), "geo:own")],
        [_btn(t("btn_geo_check"), "geo:check")] if overview.serving is not None else [],
        [_btn(t("btn_geo_look"), "geo:look")],
        [_btn(t("btn_back"), "rt:menu")],
    )


def confirm_keyboard(yes: str, data: str, back: str = "geo:menu") -> InlineKeyboardMarkup:
    return _markup([_btn(yes, data)], [_btn(t("btn_cancel"), back)])


def schedule_keyboard(state: GeoState, days: Sequence[tuple[int, str]]) -> InlineKeyboardMarkup:
    """*days*: (weekday in UTC, its name where the admin is)."""
    def mark(chosen: bool, text: str) -> str:
        return f"✅ {text}" if chosen else text

    rows = [[_btn(mark(state.every == every, t(f"geo_every_{every}")), f"geo:w:{every}:{state.hour}:{state.weekday}")] for every in EVERY]
    if state.every != OFF:
        hours = sorted({*HOURS, state.hour}, key=lambda hour: local_minute(hour * 60))
        buttons = [_btn(mark(state.hour == hour, clock(hour * 60, utc=False, label=False)), f"geo:w:{state.every}:{hour}:{state.weekday}")
                   for hour in hours]
        rows += [buttons[i:i + 4] for i in range(0, len(buttons), 4)]
    if state.every == WEEK:
        buttons = [_btn(mark(state.weekday == day, name), f"geo:w:{state.every}:{state.hour}:{day}") for day, name in days]
        rows += [buttons[:4], buttons[4:]]
    return _markup(*rows, [_btn(t("btn_back"), "geo:menu")])


def own_keyboard(own: Sequence[OwnCategory]) -> InlineKeyboardMarkup:
    return _markup(*[[_btn(f"✍️ {item.name} ({len(item.entries)})", f"geo:o:{item.name}")] for item in own],
                   [_btn(t("btn_geo_own_new"), "geo:new")], [_btn(t("btn_back"), "geo:menu")])


def own_card_keyboard(name: str) -> InlineKeyboardMarkup:
    return _markup([_btn(t("btn_geo_own_edit"), f"geo:oe:{name}")], [_btn(t("btn_geo_own_delete"), f"geo:od:{name}")],
                   [_btn(t("btn_back"), "geo:own")])


def own_draft_keyboard(name: str, *, saved: bool) -> InlineKeyboardMarkup:
    return _markup([_btn(t("btn_rt_save"), "geo:os")], [_btn(t("btn_cancel"), f"geo:o:{name}" if saved else "geo:own")])
