"""Keyboards of «🧩 Шаблоны» (``tpl:*`` callbacks), the admin's subscription templates.

docs/key-templates.md. Opened from the «All-in-One» section; every screen leads
back to its parent. Indexes in the callbacks are positions in the lists the
handler re-reads before acting (a template's members, services/key_templates.MEMBERS).
A button that changes a member carries the mark of the list it was drawn from
(services/key_templates.members_mark), so a stale one is refused there, never applied to a
different key.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from i18n import t
from services.key_templates import (
    MEMBERS,
    ORDER_PROTOCOL,
    ROUTE_ALL,
    ROUTE_DIRECT,
    ROUTE_EXTERNAL,
    ROUTE_INTERNAL,
    ROUTE_RELAYS,
    BundleTemplate,
    Placeholder,
    members_mark,
    named_servers,
    own_member,
)
from services.key_templates_admin import BASES, SingleType, TemplateRow
from services.key_titles import member_title, own_types
from services.template_text import LANGUAGES, own_description, template_title

# «Серверы» of a key, in the order of the buttons: (the letter in the callback, the route).
ROUTE_CHOICES: tuple[tuple[str, str], ...] = (
    ("s", ROUTE_ALL), ("d", ROUTE_DIRECT), ("a", ROUTE_RELAYS), ("i", ROUTE_INTERNAL), ("e", ROUTE_EXTERNAL))
# The key type of a button: the number of a factory one, or one of the admin's own.
_OWN = "o."
MEMBER_WORD = r"(?:\d{1,2}|o\.[a-z0-9][a-z0-9-]{0,19})"
# «Выбрать…»: the servers one by one.
ROUTE_CHOOSE = "c"
_ROUTE_WORDS = {ROUTE_ALL: "all", ROUTE_DIRECT: "direct", ROUTE_RELAYS: "relays", ROUTE_INTERNAL: "internal",
                ROUTE_EXTERNAL: "external"}
# How many relays «Выбрать…» shows, a button each (Telegram takes a hundred).
SERVERS_SHOWN = 60


def _btn(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def server_label(relay: str | None) -> str:
    """One server: «main» or «relay ru1» (a relay may be called ``main``)."""
    return "main" if relay is None else t("tpl_route_relay", relay=relay)


def route_label(route: str) -> str:
    """A group of servers, «relay ru1» or «main + relay ru1»."""
    if route in _ROUTE_WORDS:
        return t(f"tpl_route_{_ROUTE_WORDS[route]}")
    return " + ".join(server_label(relay) for relay in named_servers(route) or ())


def templates_menu_keyboard(rows: Sequence[TemplateRow]) -> InlineKeyboardMarkup:
    """The list: one row per template (⭐ the default), new, placeholders, single keys, the admin's
    own key types, back."""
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
        [_btn(t("btn_kt_section"), "kt:menu")],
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
        [_btn(t("btn_tpl_order", order=t(f"tpl_order_{tpl.order}")),
              f"tpl:ord:{tpl.id}:{'s' if tpl.order == ORDER_PROTOCOL else 'p'}")],
        [_btn(t("btn_tpl_visibility", who=t(f"tpl_vis_{tpl.visibility}")), f"tpl:vis:{tpl.id}")],
    ]
    if editor:
        buttons.insert(0, [_btn(t("btn_mapp_edit"), f"tpl:app:{tpl.id}")])
    buttons.append([_btn(t("btn_tpl_auto_on" if tpl.auto else "btn_tpl_auto_off"), f"tpl:au:{tpl.id}")])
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


def template_auto_keyboard(template: BundleTemplate) -> InlineKeyboardMarkup:
    """«⚡️ Авто»: the other state, and back to the card."""
    return InlineKeyboardMarkup(inline_keyboard=[
        [_btn(t("btn_rt_off" if template.auto else "btn_rt_on"), f"tpl:aus:{template.id}:{int(not template.auto)}")],
        [_btn(t("btn_back"), f"tpl:t:{template.id}")],
    ])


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
        [_btn(_short(f"{i}. {member_title(m.member)} · {route_label(m.route)}", 60), f"tpl:mi:{template.id}:{i - 1}")]
        for i, m in enumerate(template.members, start=1)
    ]
    buttons.append([_btn(t("btn_tpl_member_add"), f"tpl:ma:{template.id}")])
    buttons.append([_btn(t("btn_back"), f"tpl:t:{template.id}")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def member_keyboard(template: BundleTemplate, index: int, *, removable: bool = True) -> InlineKeyboardMarkup:
    """One member: its key, its servers, up / down, its name (edit, back to the style's), remove
    (*removable*), back."""
    at = f"{template.id}:{index}:{members_mark(template.members)}"
    buttons = [[_btn(t("btn_tpl_member_key"), f"tpl:mk:{at}"), _btn(t("btn_tpl_member_servers"), f"tpl:ms:{at}")]]
    moves = []
    if index > 0:
        moves.append(_btn(t("btn_tpl_up"), f"tpl:mu:{at}"))
    if index < len(template.members) - 1:
        moves.append(_btn(t("btn_tpl_down"), f"tpl:md:{at}"))
    if moves:
        buttons.append(moves)
    buttons.append([_btn(t("btn_tpl_member_name"), f"tpl:mn:{at}")])
    if template.members[index].name is not None:
        buttons.append([_btn(t("btn_tpl_member_name_reset"), f"tpl:mc:{at}")])
    if removable:
        buttons.append([_btn(t("btn_tpl_member_remove"), f"tpl:mx:{at}")])
    buttons.append([_btn(t("btn_back"), f"tpl:m:{template.id}")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def member_keys_keyboard(prefix: str, back: str) -> InlineKeyboardMarkup:
    """The key types, one button each: ``<prefix>:<its number>``; behind the factory ones the
    admin's own, ``<prefix>:o.<code>`` (:func:`member_of_button`)."""
    buttons = [[_btn(member_title(m), f"{prefix}:{i}")] for i, m in enumerate(MEMBERS)]
    buttons += [[_btn(own.name, f"{prefix}:{_OWN}{own.code}")] for own in own_types().items]
    buttons.append([_btn(t("btn_back"), back)])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def member_of_button(word: str) -> str | None:
    """The key type a button of :func:`member_keys_keyboard` names; None: there is no such."""
    if word.startswith(_OWN):
        member = own_member(word.removeprefix(_OWN))
        return member if own_types().of(member) is not None else None
    return MEMBERS[int(word)] if word.isdecimal() and int(word) < len(MEMBERS) else None


def member_servers_keyboard(prefix: str, back: str, now: str | None = None) -> InlineKeyboardMarkup:
    """«Серверы» of a key: ``<prefix>:<letter>`` of :data:`ROUTE_CHOICES`, «Выбрать…». *now*: the
    route it has."""
    groups = {route for _, route in ROUTE_CHOICES}
    buttons = [[_btn(("✅ " if route == now else "") + route_label(route), f"{prefix}:{letter}")] for letter, route in ROUTE_CHOICES]
    buttons.append([_btn(("✅ " if now is not None and now not in groups else "") + t("tpl_route_choose"), f"{prefix}:{ROUTE_CHOOSE}")])
    buttons.append([_btn(t("btn_back"), back)])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def servers_pick_keyboard(
    mark: str, relays: Sequence[tuple[str, bool]], chosen: Collection[str | None], back: str,
) -> InlineKeyboardMarkup:
    """«Выбрать…»: main and every relay — (its name, whether subscriptions get keys through it) —
    with a tick. *mark*: of the choice in the FSM data these buttons belong to."""

    def tick(relay: str | None, label: str) -> str:
        return f"{'✅' if relay in chosen else '▫️'} {label}"

    buttons = [[_btn(tick(None, server_label(None)), f"tpl:pk:{mark}:d")]]
    buttons += [[_btn(tick(name, server_label(name) if served else t("tpl_servers_off", name=server_label(name))),
                      f"tpl:pk:{mark}:r:{name}")] for name, served in relays[:SERVERS_SHOWN]]
    buttons.append([_btn(t("tpl_servers_done"), f"tpl:pk:{mark}:ok")])
    buttons.append([_btn(t("btn_back"), back)])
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
    """The single key types, one button each (one of the admin's own opens its card), back."""
    buttons = [
        [_btn(f"{member_title(m)} · {t(f'tpl_vis_{singles[m].visibility}')}", f"tpl:sgm:{i}")]
        for i, m in enumerate(MEMBERS) if m in singles
    ]
    buttons += [[_btn(f"🔧 {own.name} · {t(f'tpl_vis_{own.visibility}')}", f"kt:c:{own.code}")] for own in own_types().items]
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
