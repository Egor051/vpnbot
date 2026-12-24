"""Keyboards of «🧭 Маршрутизация» (``rt:*``, docs/routing.md), of a template's choice of the rules
(``tpl:rt:*``) and of the rules for a single key (``key:rules:*``)."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from i18n import t
from services.key_templates import BundleTemplate
from services.routing_admin import RoutingOverview, RoutingRow
from services.routing_document import way_word
from services.routing_profiles import HAPP, INCY, KINDS, ORDERS, STRATEGIES, WAYS, entries
from services.routing_profiles import RoutingProfile as Profile

ENTRIES_PAGE = 20
_TITLE_MAX = 40


def _btn(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def _short(text: str) -> str:
    return text if len(text) <= _TITLE_MAX else text[: _TITLE_MAX - 1] + "…"


def menu_keyboard(overview: RoutingOverview) -> InlineKeyboardMarkup:
    settings = overview.settings
    rows = [[_btn(t("btn_rt_off"), "rt:off") if settings.on else _btn(t("btn_rt_on"), "rt:on")]]
    rows += [[_btn(f"{'⭐ ' if row.default else '🧭 '}{_short(row.profile.name)}", f"rt:p:{row.profile.id}")] for row in overview.rows]
    rows.append([_btn(t("btn_rt_new"), "rt:new")])
    rows.append([_btn(t("btn_geo_section"), "geo:menu")])
    rows.append([_btn(t("btn_rt_v2_off") if settings.v2raytun else t("btn_rt_v2_on"), f"rt:v2:{int(not settings.v2raytun)}")])
    rows.append([_btn(t("btn_back"), "admin:aio")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def card_keyboard(profile_id: int, data: dict[str, object], row: RoutingRow | None, *, changed: bool, ready: bool) -> InlineKeyboardMarkup:
    """A profile. *row* None: a new one, not saved yet. *changed*: there is something to save; *ready*:
    nothing is wrong with it."""
    n = profile_id
    rows: list[list[InlineKeyboardButton]] = []
    if changed and ready:
        rows.append([_btn(t("btn_rt_save"), f"rt:sv:{n}")])
    if changed:
        rows.append([_btn(t("btn_rt_discard"), f"rt:dr:{n}")])
    for way in WAYS:
        count = sum(len(entries(data, way, kind)) for kind in KINDS)
        rows.append([_btn(t("btn_rt_way", way=t(f"rt_way_{way}"), count=count), f"rt:w:{n}:{way}:0")])
    rows += [
        [_btn(t("btn_rt_order"), f"rt:f:{n}:order"), _btn(t("btn_rt_strategy"), f"rt:f:{n}:strategy")],
        [_btn(t("btn_rt_rest"), f"rt:f:{n}:rest"), _btn(t("btn_rt_dns"), f"rt:f:{n}:dns")],
        [_btn(t("btn_rt_text"), f"rt:tx:{n}"), _btn(t("btn_rt_import"), f"rt:im:{n}")],
    ]
    if row is None:
        rows.append([_btn(t("btn_rt_name"), "rt:nm:0")])
    else:
        rows.append([_btn(t("btn_rt_export"), f"rt:ex:{n}"), _btn(t("btn_rt_copy"), f"rt:cp:{n}")])
        rows.append([_btn(t("btn_rt_v2_own"), f"rt:ve:{n}")])
        if not row.default:
            rows.append([_btn(t("btn_rt_default"), f"rt:df:{n}")])
        rows.append([_btn(t("btn_rt_delete"), f"rt:del:{n}")])
    rows.append([_btn(t("btn_back"), "rt:menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def entry_mark(entry: str) -> str:
    """So that a button of an older list never removes another entry."""
    return hashlib.sha256(entry.encode()).hexdigest()[:6]


def way_keyboard(profile_id: int, way: str, items: Sequence[str], page: int) -> InlineKeyboardMarkup:
    """The entries of one way, each removed by its button."""
    first = page * ENTRIES_PAGE
    rows = [[_btn(f"❌ {_short(entry)}", f"rt:x:{profile_id}:{way}:{index}:{entry_mark(entry)}")]
            for index, entry in list(enumerate(items))[first:first + ENTRIES_PAGE]]
    nav = [*([_btn("⬅️", f"rt:w:{profile_id}:{way}:{page - 1}")] if page else []),
           *([_btn("➡️", f"rt:w:{profile_id}:{way}:{page + 1}")] if first + ENTRIES_PAGE < len(items) else [])]
    if nav:
        rows.append(nav)
    rows.append([_btn(t("btn_rt_add"), f"rt:a:{profile_id}:{way}")])
    rows.append([_btn(t("btn_back"), f"rt:p:{profile_id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def order_text(order: str) -> str:
    return " → ".join(way_word(way) for way in order.split("-"))


def field_keyboard(profile_id: int, name: str) -> InlineKeyboardMarkup:
    """The values of one field; each button carries the one it sets."""
    set_ = f"rt:s:{profile_id}"
    choices = {
        "order": [_btn(order_text(order), f"{set_}:order:{i}") for i, order in enumerate(ORDERS)],
        "strategy": [_btn(name, f"{set_}:strategy:{i}") for i, name in enumerate(STRATEGIES)],
        "rest": [_btn(t("btn_rt_rest_proxy"), f"{set_}:rest:0"), _btn(t("btn_rt_rest_direct"), f"{set_}:rest:1")],
        "dns": [_btn(t("btn_rt_dns_remote"), f"rt:d:{profile_id}:remote"), _btn(t("btn_rt_dns_domestic"), f"rt:d:{profile_id}:domestic"),
                _btn(t("btn_rt_fake_on"), f"{set_}:fakedns:0"), _btn(t("btn_rt_fake_off"), f"{set_}:fakedns:1")],
    }[name]
    return InlineKeyboardMarkup(inline_keyboard=[*([button] for button in choices), [_btn(t("btn_back"), f"rt:p:{profile_id}")]])


def new_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [_btn(t("btn_rt_new_starter"), "rt:n:starter")],
        [_btn(t("btn_rt_new_empty"), "rt:n:empty")],
        [_btn(t("btn_rt_new_import"), "rt:n:import")],
        [_btn(t("btn_rt_new_text"), "rt:n:text")],
        [_btn(t("btn_back"), "rt:menu")],
    ])


def confirm_keyboard(yes: str, data: str, back: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[_btn(yes, data)], [_btn(t("btn_cancel"), back)]])


def back_keyboard(back: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[_btn(t("btn_back"), back)]])


def cancel_keyboard(back: str) -> InlineKeyboardMarkup:
    """Under a prompt for typed input."""
    return InlineKeyboardMarkup(inline_keyboard=[[_btn(t("btn_cancel"), back)]])


def export_keyboard(profile_id: int, *, own: bool) -> InlineKeyboardMarkup:
    """Under the prompt for v2rayTun's own export: drop the one that is there."""
    return InlineKeyboardMarkup(inline_keyboard=[
        *([[_btn(t("btn_rt_v2_drop"), f"rt:vd:{profile_id}")]] if own else []), [_btn(t("btn_cancel"), f"rt:p:{profile_id}")]])


def template_choice_keyboard(template: BundleTemplate, profiles: Sequence[Profile]) -> InlineKeyboardMarkup:
    """What the subscriptions of a template get: the default rules, a profile, or none."""
    chosen = "none" if template.routing.none else str(template.routing.profile)

    def row(text: str, value: str) -> list[InlineKeyboardButton]:
        return [_btn(f"{'✅ ' if value == chosen else ''}{text}", f"tpl:rts:{template.id}:{value}")]

    return InlineKeyboardMarkup(inline_keyboard=[
        row(t("btn_rt_tpl_default"), "0"), *(row(_short(profile.name), str(profile.id)) for profile in profiles),
        row(t("btn_rt_tpl_none"), "none"), [_btn(t("btn_back"), f"tpl:t:{template.id}")]])


def key_rules_keyboard(key_id: int) -> InlineKeyboardMarkup:
    """The rules for a single key: for which app."""
    return InlineKeyboardMarkup(inline_keyboard=[
        [_btn("Happ", f"key:rules:{key_id}:{HAPP}"), _btn("INCY", f"key:rules:{key_id}:{INCY}")],
        [_btn(t("btn_back"), f"key:open:{key_id}")]])
