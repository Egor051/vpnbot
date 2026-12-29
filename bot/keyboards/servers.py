"""Keyboards of «🖥 Серверы» (``srv:*`` callbacks, bot/handlers/admin_servers.py).

A button names the state it sets (``srv:subs:<id>:on``), never «the other one»: pressed
twice, or from an old message, it changes nothing by accident.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot import nav
from i18n import t
from models.dto import (
    CLOSED_ALL,
    CLOSED_SUBS,
    SERVER_CLOSED,
    SERVER_PROTOCOLS,
    SERVER_SINGLES,
    SUBS_OFF,
    SUBS_ON,
)
from services.key_templates import BundleTemplate
from services.key_titles import PROTOCOL_TITLES
from services.protocol_availability import Protocol
from services.servers import ServerView
from services.template_text import template_title

# services/relay.server_protocol → its name on a button.
PROTOCOL_NAMES = {"vless": PROTOCOL_TITLES[Protocol.XRAY], "xhttp": PROTOCOL_TITLES[Protocol.XHTTP],
                  "hysteria2": PROTOCOL_TITLES[Protocol.HYSTERIA2]}
# How many people a page's button may say are waiting; the rest is «99+».
_COUNT_MAX = 99


# Opened from a relay's page, the section keeps where that was opened from (bot/nav.py).
_btn = nav.button


def _markup(*rows: list[InlineKeyboardButton]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[row for row in rows if row])


def _count(value: int) -> str:
    return str(value) if value <= _COUNT_MAX else f"{_COUNT_MAX}+"


def servers_keyboard(views: Sequence[ServerView], *, subscriptions: bool) -> InlineKeyboardMarkup:
    """One button per server; back to where the list was opened from: «🔗 All-in-One» or the relays
    (always the relays while the subscriptions are off: there is no other way in)."""
    return _markup(
        *([_btn(f"{'🖥' if view.server.name is None else '🛰'} {view.server.title}", f"srv:s:{view.server.id}")]
          for view in views),
        [_btn(t("btn_back"), nav.way_out(nav.SERVERS) if subscriptions else "admin:relays")],
    )


def server_keyboard(view: ServerView, *, subscriptions: bool) -> InlineKeyboardMarkup:
    server, policy, base = view.server, view.server.policy, view.server.id
    rows: list[list[InlineKeyboardButton]] = []
    if subscriptions and not policy.closed_for_subs:
        if policy.subs != SUBS_ON:
            rows.append([_btn(t("btn_srv_subs_on"), f"srv:subs:{base}:on")])
        if policy.subs != SUBS_OFF:
            rows.append([_btn(t("btn_srv_subs_off"), f"srv:subs:{base}:off")])
        if policy.subs != SUBS_OFF:
            rows.append([_btn(t("btn_srv_hide", count=len(view.hidden)), f"srv:hide:{base}")])
        if policy.subs == SUBS_ON and server.enabled:
            rows.append([_btn(t("btn_srv_add"), f"srv:add:{base}")])
    if not policy.closed_for_singles:
        rows.append([
            _btn(("● " if policy.singles == who else "") + t(f"btn_srv_who_{who}"), f"srv:who:{base}:{who}")
            for who in SERVER_SINGLES
        ])
    if policy.closed != CLOSED_ALL:
        rows.append([
            _btn(f"{PROTOCOL_NAMES[protocol]} {'🚫' if protocol in policy.protocols_off else '✅'}",
                 f"srv:pr:{base}:{protocol}:{'on' if protocol in policy.protocols_off else 'off'}")
            for protocol in SERVER_PROTOCOLS
        ])
        rows.append([_btn(t("btn_srv_close"), f"srv:close:{base}")])
    if policy.closed:
        left = (view.usage.bundle_keys if policy.closed_for_subs else 0) + (view.usage.singles if policy.closed_for_singles else 0)
        if left:
            rows.append([_btn(t("btn_srv_finish", count=left), f"srv:cl:{base}:{policy.closed}")])
        if view.to_notify:
            rows.append([_btn(t("btn_srv_notice", count=_count(view.to_notify)), f"srv:nt:{base}")])
        rows.append([_btn(t("btn_srv_open"), f"srv:open:{base}")])
    from_card = server.name is not None and nav.opened_from(nav.SERVERS, nav.CARD)
    if server.name is not None and not from_card:
        rows.append([_btn(t("btn_srv_relay"), f"admin:relay:{base}")])
    rows.append([_btn(t("btn_back"), f"admin:relay:{base}" if from_card else "srv:menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def hide_keyboard(server_id: int, templates: Sequence[BundleTemplate], hidden: Collection[int]) -> InlineKeyboardMarkup:
    """Every template: 👁 — its subscriptions show the server, 🙈 — they do not."""
    return _markup(
        *([_btn(f"{'🙈' if tpl.id in hidden else '👁'} {template_title(tpl)}",
                f"srv:hid:{server_id}:{tpl.id}:{'0' if tpl.id in hidden else '1'}")] for tpl in templates),
        [_btn(t("btn_back"), f"srv:s:{server_id}")],
    )


def close_scope_keyboard(server_id: int, closed: str, *, subscriptions: bool) -> InlineKeyboardMarkup:
    """What to close: everything, or only what is not closed yet."""
    scopes = [scope for scope in SERVER_CLOSED if scope != closed and (subscriptions or scope != CLOSED_SUBS)]
    return _markup(
        *([_btn(t(f"btn_srv_scope_{scope}"), f"srv:cl:{server_id}:{scope}")] for scope in scopes),
        [_btn(t("btn_back"), f"srv:s:{server_id}")],
    )


def close_confirm_keyboard(server_id: int, scope: str) -> InlineKeyboardMarkup:
    return _markup(
        [_btn(t("btn_srv_close_go"), f"srv:clgo:{server_id}:{scope}")],
        [_btn(t("btn_cancel"), f"srv:s:{server_id}")],
    )


def close_report_keyboard(server_id: int, scope: str, *, retry: bool, notice: int) -> InlineKeyboardMarkup:
    return _markup(
        [_btn(t("btn_srv_retry"), f"srv:cl:{server_id}:{scope}")] if retry else [],
        [_btn(t("btn_srv_notice", count=_count(notice)), f"srv:nt:{server_id}")] if notice else [],
        [_btn(t("btn_back"), f"srv:s:{server_id}")],
    )


def add_confirm_keyboard(server_id: int) -> InlineKeyboardMarkup:
    return _markup([_btn(t("btn_aio_run"), f"srv:addgo:{server_id}")], [_btn(t("btn_cancel"), f"srv:s:{server_id}")])


def server_saved_keyboard(server_id: int) -> InlineKeyboardMarkup:
    """After a server started to hand out keys to subscriptions (again): give them the keys now."""
    return _markup([_btn(t("btn_srv_add"), f"srv:add:{server_id}")], [_btn(t("btn_back"), f"srv:s:{server_id}")])


def notice_confirm_keyboard(server_id: int, count: int) -> InlineKeyboardMarkup:
    return _markup(
        [_btn(t("btn_srv_notice_go", count=_count(count)), f"srv:ntgo:{server_id}")],
        [_btn(t("btn_cancel"), f"srv:s:{server_id}")],
    )


def replacement_keyboard() -> InlineKeyboardMarkup:
    """Under the notice to the owner of a revoked key."""
    return _markup([_btn(t("btn_create_key"), "keys:create")])


def server_back_keyboard(server_id: int) -> InlineKeyboardMarkup:
    return _markup([_btn(t("btn_back"), f"srv:s:{server_id}")])


