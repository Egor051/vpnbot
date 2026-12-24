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
from services.key_templates_admin import BASES, SingleType, TemplateRow
from services.template_text import LANGUAGES, own_description, template_title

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
            ("⭐ " if row.template.is_default else "") + _short(template_title(row.template))
            + (f" ({row.subscriptions})" if row.subscriptions else ""),
            f"tpl:t:{row.template.id}",
        )]
        for row in rows
    ]
    buttons += [
        [_btn(t("btn_tpl_new"), "tpl:new")],
        [_btn(t("btn_tpl_placeholders"), "tpl:ph"), _btn(t("btn_tpl_singles"), "tpl:sg")],
        [_btn(t("btn_mapp_section"), "mapp:menu")],
        [_btn(t("btn_back"), "admin:aio")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def new_template_keyboard(*, editor: bool = False) -> InlineKeyboardMarkup:
    """What a new template starts from (services/key_templates_admin.BASES). *editor*: the page
    of the editor can be opened."""
    buttons = [[_btn(t(f"btn_tpl_base_{base}"), f"tpl:newb:{base}")] for base in BASES]
    buttons.append([_btn(t("btn_tpl_from_text"), "tpl:newt")])
    if editor:
        buttons.append([_btn(t("btn_mapp_new"), "tpl:app:0")])
    buttons.append([_btn(t("btn_cancel"), "tpl:menu")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def document_confirm_keyboard(back: str, *, editor: bool = False) -> InlineKeyboardMarkup:
    """Under the difference a document makes; *back*: the screen it was opened from. *editor*: it
    came from the page of the editor, which can go on with it."""
    rows = [[_btn(t("btn_tpl_confirm_names"), "tpl:txok")], [_btn(t("btn_cancel"), back)]]
    if editor:
        rows.insert(1, [_btn(t("btn_mapp_reopen"), "tpl:appre")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def document_saved_keyboard(template_id: int, count: int) -> InlineKeyboardMarkup:
    """After a save that changes what *count* subscriptions should hold."""
    return InlineKeyboardMarkup(inline_keyboard=[
        [_btn(t("btn_tpl_apply", count=count), f"tpl:ap:{template_id}")],
        [_btn(t("btn_tpl_to_card"), f"tpl:t:{template_id}")],
    ])


def template_card_keyboard(row: TemplateRow, *, editor: bool = False) -> InlineKeyboardMarkup:
    """One template: edit, members, who sees it, style, default, copy, apply / move, the
    factory look (a seeded one that has been changed), delete. *editor*: the page of the editor
    can be opened."""
    tpl = row.template
    buttons: list[list[InlineKeyboardButton]] = [
        [_btn(t("btn_tpl_rename"), f"tpl:ed:{tpl.id}:n"), _btn(t("btn_tpl_describe"), f"tpl:ed:{tpl.id}:d")],
        [_btn(t("btn_tpl_members"), f"tpl:m:{tpl.id}"), _btn(t("btn_tpl_text"), f"tpl:tx:{tpl.id}")],
        [_btn(t("btn_tpl_kind", kind=t(f"bundle_kind_{tpl.kind}")), f"tpl:kind:{tpl.id}")],
        [_btn(t("btn_tpl_visibility", who=t(f"tpl_vis_{tpl.visibility}")), f"tpl:vis:{tpl.id}")],
    ]
    if editor:
        buttons.insert(0, [_btn(t("btn_mapp_edit"), f"tpl:app:{tpl.id}")])
    buttons.append([_btn(t("btn_rt_template"), f"tpl:rt:{tpl.id}")])
    if not tpl.is_default and tpl.members:
        buttons.append([_btn(t("btn_tpl_default"), f"tpl:def:{tpl.id}")])
    buttons.append([_btn(t("btn_tpl_copy"), f"tpl:copy:{tpl.id}")])
    if row.subscriptions:
        buttons.append([_btn(t("btn_tpl_apply", count=row.subscriptions), f"tpl:ap:{tpl.id}")])
        buttons.append([_btn(t("btn_tpl_move", count=row.subscriptions), f"tpl:mv:{tpl.id}")])
    if tpl.slug is not None and not (tpl.factory and tpl.unnamed):
        buttons.append([_btn(t("btn_tpl_restore"), f"tpl:rst:{tpl.id}")])
    buttons.append([_btn(t("btn_tpl_delete"), f"tpl:del:{tpl.id}")])
    buttons.append([_btn(t("btn_back"), "tpl:menu")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def template_restore_keyboard(template_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [_btn(t("btn_tpl_restore_yes"), f"tpl:rstok:{template_id}")],
        [_btn(t("btn_cancel"), f"tpl:t:{template_id}")],
    ])


def description_keyboard(template: BundleTemplate) -> InlineKeyboardMarkup:
    """The description in each language: change it, and drop the admin's own one."""
    buttons = []
    for language in LANGUAGES:
        row = [_btn(f"✏️ {t(f'tpl_lang_{language}')}", f"tpl:dl:{template.id}:{language}")]
        if own_description(template, language):
            row.append(_btn(t("btn_tpl_desc_auto"), f"tpl:da:{template.id}:{language}"))
        buttons.append(row)
    buttons.append([_btn(t("btn_back"), f"tpl:t:{template.id}")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def description_input_keyboard(template: BundleTemplate, language: str) -> InlineKeyboardMarkup:
    buttons = []
    if own_description(template, language):
        buttons.append([_btn(t("btn_tpl_desc_auto"), f"tpl:da:{template.id}:{language}")])
    buttons.append([_btn(t("btn_cancel"), f"tpl:ed:{template.id}:d")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def description_confirm_keyboard(template_id: int) -> InlineKeyboardMarkup:
    """Under the preview of the choice screen."""
    return InlineKeyboardMarkup(inline_keyboard=[
        [_btn(t("btn_tpl_confirm_names"), f"tpl:ds:{template_id}")],
        [_btn(t("btn_cancel"), f"tpl:ed:{template_id}:d")],
    ])


def menu_back_keyboard() -> InlineKeyboardMarkup:
    """Back to the list (the template is gone)."""
    return InlineKeyboardMarkup(inline_keyboard=[[_btn(t("btn_back"), "tpl:menu")]])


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


def member_keyboard(template: BundleTemplate, index: int, *, removable: bool = True) -> InlineKeyboardMarkup:
    """One member: up / down, its name (edit, back to the style's), remove (*removable*), back."""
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
    if removable:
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


def targets_keyboard(
    template_id: int, targets: Sequence[BundleTemplate], prefix: str, *, label: str | None = None, count: int = 0
) -> InlineKeyboardMarkup:
    """Another template to choose — to move the subscriptions to, or for the new default:
    ``<prefix>:<this>:<that>``. *label*: the i18n key of the buttons, else the titles alone."""
    buttons = [
        [_btn(t(label, count=count, name=_short(template_title(tpl))) if label else _short(template_title(tpl)),
              f"{prefix}:{template_id}:{tpl.id}")]
        for tpl in targets
    ]
    buttons.append([_btn(t("btn_back"), f"tpl:t:{template_id}")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def apply_confirm_keyboard(
    template_id: int, target_id: int | None = None, *, delete: bool = False
) -> InlineKeyboardMarkup:
    """«Выполнить» under a plan that has something to change (dangerous: TOTP)."""
    run = f"tpl:apr:{template_id}" if target_id is None else f"tpl:{'dmr' if delete else 'mvr'}:{template_id}:{target_id}"
    return InlineKeyboardMarkup(inline_keyboard=[
        [_btn(t("btn_aio_run"), run)],
        [_btn(t("btn_cancel"), f"tpl:t:{template_id}")],
    ])


def placeholders_keyboard(items: Sequence[Placeholder]) -> InlineKeyboardMarkup:
    """The admin's placeholders: add / change (typed), delete one, back."""
    buttons = [[_btn(t("btn_tpl_ph_delete", name=p.name), f"tpl:phx:{p.name}")] for p in items]
    buttons.insert(0, [_btn(t("btn_tpl_ph_add"), "tpl:pha")])
    buttons.insert(1, [_btn(t("btn_tpl_text"), "tpl:txph")])
    buttons.append([_btn(t("btn_back"), "tpl:menu")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def singles_keyboard(singles: dict[str, SingleType]) -> InlineKeyboardMarkup:
    """The single key types, one button each, back."""
    buttons = [
        [_btn(f"{member_label(m)} · {t(f'tpl_vis_{singles[m].visibility}')}", f"tpl:sgm:{i}")]
        for i, m in enumerate(MEMBERS) if m in singles
    ]
    buttons.append([_btn(t("btn_tpl_text"), "tpl:txsg")])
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
