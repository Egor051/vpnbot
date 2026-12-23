"""Keyboards of «🧩 Шаблоны» (``tpl:*`` callbacks), the admin's subscription templates.

docs/key-templates.md. Opened from the «All-in-One» section; every screen leads
back to its parent. Indexes in the callbacks are positions in the lists the
handler re-reads before acting (a template's members, services/key_templates.MEMBERS),
so a stale button is refused there, never applied to a different item.
"""

from __future__ import annotations

from collections.abc import Sequence

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from i18n import t
from services.key_templates import MEMBERS, BundleTemplate, Placeholder
from services.key_templates_admin import SingleType, TemplateRow

# How many relays the «через relay» route offers one button each (the rest: «через все»).
ROUTE_RELAYS_SHOWN = 12


def _btn(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def member_label(member: str) -> str:
    """«VLESS TCP» / «XHTTP multi» / «Hysteria2» — a template member on a button."""
    return t(f"tpl_member_{member}")


def route_label(route: str) -> str:
    if route == "direct":
        return t("tpl_route_direct")
    if route == "relays":
        return t("tpl_route_relays")
    if route in ("relays:internal", "relays:external"):
        return t(f"tpl_route_{route.partition(':')[2]}")
    return t("tpl_route_relay", relay=route.removeprefix("relay:"))


def templates_menu_keyboard(rows: Sequence[TemplateRow]) -> InlineKeyboardMarkup:
    """The list: one row per template (⭐ the default), new, placeholders, single keys, back."""
    buttons = [
        [_btn(
            ("⭐ " if row.template.is_default else "") + _short(row.template.name if not row.template.builtin
                                                              else t(f"bundle_kind_{row.template.kind}"))
            + (f" ({row.subscriptions})" if row.subscriptions else ""),
            f"tpl:t:{row.template.id}",
        )]
        for row in rows
    ]
    buttons += [
        [_btn(t("btn_tpl_new"), "tpl:new")],
        [_btn(t("btn_tpl_placeholders"), "tpl:ph"), _btn(t("btn_tpl_singles"), "tpl:sg")],
        [_btn(t("btn_back"), "admin:aio")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def template_card_keyboard(row: TemplateRow) -> InlineKeyboardMarkup:
    """One template: edit, members, who sees it, style, default, copy, apply / move, delete."""
    tpl = row.template
    buttons: list[list[InlineKeyboardButton]] = []
    if not tpl.builtin:
        buttons.append([_btn(t("btn_tpl_rename"), f"tpl:ed:{tpl.id}:n"), _btn(t("btn_tpl_describe"), f"tpl:ed:{tpl.id}:d")])
        buttons.append([_btn(t("btn_tpl_members"), f"tpl:m:{tpl.id}")])
        buttons.append([_btn(t("btn_tpl_kind", kind=t(f"bundle_kind_{tpl.kind}")), f"tpl:kind:{tpl.id}")])
    else:
        buttons.append([_btn(t("btn_tpl_describe"), f"tpl:ed:{tpl.id}:d")])
    buttons.append([_btn(t("btn_tpl_visibility", who=t(f"tpl_vis_{tpl.visibility}")), f"tpl:vis:{tpl.id}")])
    if not tpl.is_default:
        buttons.append([_btn(t("btn_tpl_default"), f"tpl:def:{tpl.id}")])
    buttons.append([_btn(t("btn_tpl_copy"), f"tpl:copy:{tpl.id}")])
    if row.subscriptions:
        buttons.append([_btn(t("btn_tpl_apply", count=row.subscriptions), f"tpl:ap:{tpl.id}")])
        buttons.append([_btn(t("btn_tpl_move", count=row.subscriptions), f"tpl:mv:{tpl.id}")])
    if not tpl.builtin and not tpl.is_default:
        buttons.append([_btn(t("btn_tpl_delete"), f"tpl:del:{tpl.id}")])
    buttons.append([_btn(t("btn_back"), "tpl:menu")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def template_delete_keyboard(template_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [_btn(t("btn_tpl_delete_yes"), f"tpl:delok:{template_id}")],
        [_btn(t("btn_cancel"), f"tpl:t:{template_id}")],
    ])


def template_back_keyboard(template_id: int) -> InlineKeyboardMarkup:
    """Back to the template's card (under a report, a refusal, an input prompt)."""
    return InlineKeyboardMarkup(inline_keyboard=[[_btn(t("btn_back"), f"tpl:t:{template_id}")]])


def template_confirm_names_keyboard(template_id: int) -> InlineKeyboardMarkup:
    """«Сохранить» of a change that renames the keys of subscriptions in use."""
    return InlineKeyboardMarkup(inline_keyboard=[
        [_btn(t("btn_tpl_confirm_names"), f"tpl:cf:{template_id}")],
        [_btn(t("btn_cancel"), f"tpl:t:{template_id}")],
    ])


def members_keyboard(template: BundleTemplate) -> InlineKeyboardMarkup:
    """The members, one button each (opens the member), add, back to the card."""
    buttons = [
        [_btn(f"{i}. {member_label(m.member)} · {route_label(m.route)}"[:60], f"tpl:mi:{template.id}:{i - 1}")]
        for i, m in enumerate(template.members, start=1)
    ]
    buttons.append([_btn(t("btn_tpl_member_add"), f"tpl:ma:{template.id}")])
    buttons.append([_btn(t("btn_back"), f"tpl:t:{template.id}")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def member_keyboard(template: BundleTemplate, index: int) -> InlineKeyboardMarkup:
    """One member: up / down, its name (edit, back to the style's), remove, back."""
    tid = template.id
    moves = []
    if index > 0:
        moves.append(_btn(t("btn_tpl_up"), f"tpl:mu:{tid}:{index}"))
    if index < len(template.members) - 1:
        moves.append(_btn(t("btn_tpl_down"), f"tpl:md:{tid}:{index}"))
    buttons = [moves] if moves else []
    buttons.append([_btn(t("btn_tpl_member_name"), f"tpl:mn:{tid}:{index}")])
    if template.members[index].name is not None:
        buttons.append([_btn(t("btn_tpl_member_name_reset"), f"tpl:mc:{tid}:{index}")])
    if len(template.members) > 1:
        buttons.append([_btn(t("btn_tpl_member_remove"), f"tpl:mx:{tid}:{index}")])
    buttons.append([_btn(t("btn_back"), f"tpl:m:{tid}")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def member_add_keyboard(template_id: int) -> InlineKeyboardMarkup:
    """Add a member, step 1: which protocol member."""
    buttons = [[_btn(member_label(m), f"tpl:ma:{template_id}:{i}")] for i, m in enumerate(MEMBERS)]
    buttons.append([_btn(t("btn_back"), f"tpl:m:{template_id}")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def member_route_keyboard(template_id: int, member_index: int, relays: Sequence[str]) -> InlineKeyboardMarkup:
    """Add a member, step 2: its route — main, every relay «в подписках», or one relay."""
    base = f"tpl:mr:{template_id}:{member_index}"
    buttons = [
        [_btn(t("tpl_route_direct"), f"{base}:d")],
        [_btn(t("tpl_route_relays"), f"{base}:a")],
        [_btn(t("tpl_route_internal"), f"{base}:i")],
        [_btn(t("tpl_route_external"), f"{base}:e")],
    ]
    buttons += [[_btn(t("tpl_route_relay", relay=name), f"{base}:r:{name}")] for name in relays[:ROUTE_RELAYS_SHOWN]]
    buttons.append([_btn(t("btn_back"), f"tpl:ma:{template_id}")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def move_targets_keyboard(template_id: int, targets: Sequence[BundleTemplate]) -> InlineKeyboardMarkup:
    """Where to move a template's subscriptions: every other template."""
    buttons = [
        [_btn(_short(tpl.name if not tpl.builtin else t(f"bundle_kind_{tpl.kind}")), f"tpl:mvp:{template_id}:{tpl.id}")]
        for tpl in targets
    ]
    buttons.append([_btn(t("btn_back"), f"tpl:t:{template_id}")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def apply_confirm_keyboard(template_id: int, target_id: int | None = None) -> InlineKeyboardMarkup:
    """«Выполнить» under a plan that has something to change (dangerous: TOTP)."""
    run = f"tpl:apr:{template_id}" if target_id is None else f"tpl:mvr:{template_id}:{target_id}"
    return InlineKeyboardMarkup(inline_keyboard=[
        [_btn(t("btn_aio_run"), run)],
        [_btn(t("btn_cancel"), f"tpl:t:{template_id}")],
    ])


def placeholders_keyboard(items: Sequence[Placeholder]) -> InlineKeyboardMarkup:
    """The admin's placeholders: add / change (typed), delete one, back."""
    buttons = [[_btn(t("btn_tpl_ph_delete", name=p.name), f"tpl:phx:{p.name}")] for p in items]
    buttons.insert(0, [_btn(t("btn_tpl_ph_add"), "tpl:pha")])
    buttons.append([_btn(t("btn_back"), "tpl:menu")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def singles_keyboard(singles: dict[str, SingleType]) -> InlineKeyboardMarkup:
    """The single key types, one button each, back."""
    buttons = [
        [_btn(f"{member_label(m)} · {t(f'tpl_vis_{singles[m].visibility}')}", f"tpl:sgm:{i}")]
        for i, m in enumerate(MEMBERS) if m in singles
    ]
    buttons.append([_btn(t("btn_back"), "tpl:menu")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def single_keyboard(index: int, single: SingleType) -> InlineKeyboardMarkup:
    """One single key type: who may issue it, its name (edit, back to today's), back."""
    buttons = [
        [_btn(t("btn_tpl_visibility", who=t(f"tpl_vis_{single.visibility}")), f"tpl:sgv:{index}")],
        [_btn(t("btn_tpl_member_name"), f"tpl:sgn:{index}")],
    ]
    if single.name is not None:
        buttons.append([_btn(t("btn_tpl_member_name_reset"), f"tpl:sgc:{index}")])
    buttons.append([_btn(t("btn_back"), "tpl:sg")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def input_cancel_keyboard(back: str) -> InlineKeyboardMarkup:
    """Under a prompt for typed input: cancel returns to *back* (the FSM is cleared there)."""
    return InlineKeyboardMarkup(inline_keyboard=[[_btn(t("btn_cancel"), back)]])


def _short(text: str, limit: int = 40) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"
