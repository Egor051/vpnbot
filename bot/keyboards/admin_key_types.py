"""Keyboards of «🔧 Свои типы ключей» (``kt:*`` callbacks). docs/key-types.md.

Opened from «🧩 Шаблоны»; every screen leads back to its parent. A type is named by its code, a
setting by its number in services/key_types.SETTINGS. A button that changes a type carries the
version it was drawn from (services/key_types.type_version), so a stale one is refused by the
save, never applied over somebody else's change.
"""

from __future__ import annotations

from collections.abc import Sequence

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from i18n import t
from models.dto import Relay
from repositories.key_types import KeyHolder
from services.key_templates import MEMBERS, BundleTemplate
from services.key_titles import member_title
from services.key_types import SETTINGS, OwnType, settings_of, type_version
from services.template_text import template_title

CODE = r"[a-z0-9][a-z0-9-]{0,19}"
SETTING_NAMES: tuple[str, ...] = tuple(SETTINGS)
# What a button of a setting's screen sets: a number of its choice, or «as usual».
USUAL = "u"


def _btn(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def setting_title(name: str) -> str:
    """What a setting is called: «Режим» for ``mode``."""
    return t(f"kt_set_{name.rpartition('.')[2].lower()}")


def types_keyboard(rows: Sequence[tuple[OwnType, int]]) -> InlineKeyboardMarkup:
    buttons = [[_btn(own.name + (f" ({keys})" if keys else ""), f"kt:c:{own.code}")] for own, keys in rows]
    buttons.append([_btn(t("btn_kt_new"), "kt:new")])
    buttons.append([_btn(t("btn_back"), "tpl:menu")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def new_type_keyboard(*, editor: bool = False) -> InlineKeyboardMarkup:
    """What a new type stands on, or what it is read from. *editor*: the page of the editor can be opened."""
    buttons = [[_btn(member_title(member), f"kt:nb:{i}")] for i, member in enumerate(MEMBERS)]
    if editor:
        buttons.append([_btn(t("btn_mapp_new"), "kt:appn")])
    buttons.append([_btn(t("btn_kt_import"), "kt:ni")])
    buttons.append([_btn(t("btn_tpl_from_text"), "kt:nt")])
    buttons.append([_btn(t("btn_cancel"), "kt:menu")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def type_card_keyboard(own: OwnType, *, editor: bool = False) -> InlineKeyboardMarkup:
    """The settings two in a row, then everything else about the type. *editor*: the page of the
    editor can be opened."""
    version = type_version(own)
    settings = [_btn(setting_title(name), f"kt:s:{own.code}:{SETTING_NAMES.index(name)}") for name in settings_of(own.base)]
    buttons = [settings[i:i + 2] for i in range(0, len(settings), 2)]
    other = "a" if own.visibility == "approved" else "e"
    buttons += [
        [_btn(t("btn_kt_name"), f"kt:en:{own.code}"), _btn(t("btn_kt_client_name"), f"kt:ec:{own.code}")],
        [_btn(t("btn_tpl_visibility", who=t(f"tpl_vis_{own.visibility}")), f"kt:vis:{own.code}:{other}:{version}")],
        *([[_btn(t("btn_mapp_edit"), f"kt:app:{own.code}")]] if editor else []),
        [_btn(t("btn_tpl_text"), f"kt:tx:{own.code}")],
        *([[_btn(t("btn_kt_import"), f"kt:im:{own.code}")]] if settings else []),
        [_btn(t("btn_kt_test"), f"kt:t:{own.code}")],
        [_btn(t("btn_tpl_copy"), f"kt:cp:{own.code}"), _btn(t("btn_tpl_delete"), f"kt:d:{own.code}")],
        [_btn(t("btn_back"), "kt:menu")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def setting_keyboard(own: OwnType, name: str, choices: Sequence[str]) -> InlineKeyboardMarkup:
    """One setting: its *choices*, two in a row (the one it has is marked), «↩️ Обычное», back."""
    index, version = SETTING_NAMES.index(name), type_version(own)
    now = own.settings.get(name)
    setting = SETTINGS[name]
    if setting.kind == "flag":
        values = [] if now else [_btn(t("btn_kt_flag_on"), f"kt:v:{own.code}:{index}:0:{version}")]
    else:
        values = [_btn(("✅ " if choice == now else "") + choice, f"kt:v:{own.code}:{index}:{setting.words.index(choice)}:{version}")
                  for choice in choices]
    buttons = [values[i:i + 2] for i in range(0, len(values), 2)]
    if now is not None:
        buttons.append([_btn(t("btn_kt_usual"), f"kt:v:{own.code}:{index}:{USUAL}:{version}")])
    buttons.append([_btn(t("btn_back"), f"kt:c:{own.code}")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def client_name_keyboard(own: OwnType) -> InlineKeyboardMarkup:
    buttons = []
    if own.name_template is not None:
        buttons.append([_btn(t("btn_kt_usual"), f"kt:er:{own.code}:{type_version(own)}")])
    buttons.append([_btn(t("btn_cancel"), f"kt:c:{own.code}")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def confirm_keyboard(mark: str, back: str, *, editor: bool = False) -> InlineKeyboardMarkup:
    """«Сохранить» under a difference; *mark* is that difference's own. *editor*: it came from the page of
    the editor, which can go on with it."""
    return InlineKeyboardMarkup(inline_keyboard=[
        [_btn(t("btn_tpl_confirm_names"), f"kt:ok:{mark}")],
        *([[_btn(t("btn_mapp_reopen"), "kt:appre")]] if editor else []),
        [_btn(t("btn_cancel"), back)],
    ])


def import_new_keyboard(mark: str) -> InlineKeyboardMarkup:
    """Under what was read for a new type: go on to its name."""
    return InlineKeyboardMarkup(inline_keyboard=[
        [_btn(t("btn_kt_import_create"), f"kt:nc:{mark}")], [_btn(t("btn_cancel"), "kt:new")]])


def cancel_to(back: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[_btn(t("btn_cancel"), back)]])


def back_to(back: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[_btn(t("btn_back"), back)]])


def delete_keyboard(own: OwnType) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [_btn(t("btn_tpl_delete_yes"), f"kt:dok:{own.code}:{type_version(own)}")],
        [_btn(t("btn_cancel"), f"kt:c:{own.code}")],
    ])


def in_use_keyboard(
    own: OwnType, templates: Sequence[BundleTemplate], holders: Sequence[KeyHolder], actor_user_id: int,
) -> InlineKeyboardMarkup:
    """The way to every place that keeps a type from being deleted."""
    buttons = [[_btn(f"🧩 {template_title(template)}", f"tpl:t:{template.id}")] for template in templates]
    for holder in holders:
        if holder.bundle_id is not None:
            buttons.append([_btn(t("btn_kt_holder_bundle", id=holder.bundle_id), f"bundle:open:{holder.bundle_id}")])
        else:
            tail = f":{holder.owner_user_id}:0" if holder.owner_user_id != actor_user_id else ""
            buttons.append([_btn(t("btn_kt_holder_key", id=holder.key_id), f"key:open:{holder.key_id}{tail}")])
    buttons.append([_btn(t("btn_back"), f"kt:c:{own.code}")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def test_servers_keyboard(own: OwnType, relays: Sequence[Relay], *, direct: bool) -> InlineKeyboardMarkup:
    """Where the test key goes: one button a server, a press issues it."""
    buttons = [[_btn(t("btn_route_direct"), f"kt:tg:{own.code}:d")]] if direct else []
    buttons += [[_btn(t("btn_route_via", label=relay.label), f"kt:tg:{own.code}:{relay.id}")] for relay in relays]
    buttons.append([_btn(t("btn_cancel"), f"kt:c:{own.code}")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def test_key_keyboard(key_id: int, code: str) -> InlineKeyboardMarkup:
    """Under the test key: take it back at once, or go to the type and leave it to expire."""
    return InlineKeyboardMarkup(inline_keyboard=[
        [_btn(t("btn_kt_test_revoke"), f"kt:tr:{key_id}")],
        [_btn(t("btn_kt_to_card"), f"kt:c:{code}")],
    ])
