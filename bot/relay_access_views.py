"""«🔎 Проверить доступ»: what every own server says of an address, and what it means
(services/relay_access.py, docs/relay.md «Which server reaches a relay»)."""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot import nav
from i18n import t
from models.dto import Relay
from services import relay_access as access
from services.relay_access import AccessReport, Look
from utils.formatting import code, h

ICONS = {access.OK: "✅", access.MUTE: "⚠️", access.CUT: "⚠️", access.OTHER_PROGRAM: "⚠️",
         access.SILENT: "❔", access.OLD: "❔", access.BUSY: "❔"}


def _where(look: Look) -> str:
    return t({True: "relay_access_abroad", False: "relay_access_inside", None: "relay_access_somewhere"}[look.abroad], name=h(look.name))


def _row_of(look: Look) -> str:
    said = t(f"relay_access_said_{look.answer}", ms=look.ms)
    return f"{ICONS.get(look.answer, '❌')} {_where(look)} — {said}"


def _own_state(look: Look) -> str:
    """How an own server is by itself: the list under «проверьте, что не заблокирован»."""
    parts = [] if look.server == access.MAIN_ID else [t(f"relay_access_state_{look.state}")]
    if look.abroad is not False:
        parts.append(t({True: "relay_access_ru_sees", False: "relay_access_ru_blind", None: "relay_access_ru_unknown"}[look.from_ru]))
    return f"• {_where(look)}: {', '.join(parts)}"


def way_text(report: AccessReport, *, card: bool = False) -> str:
    """One line: how the bot goes there (*card*: how it could). "" when nobody gets there."""
    if report.kind == access.DIRECT:
        return t("relay_access_direct_card" if card else "relay_access_direct")
    if report.hop is None:
        return ""
    return t("relay_access_through_card" if card else "relay_access_through", name=h(report.hop.name))


def _verdict(report: AccessReport) -> str:
    if report.way is not None:
        return way_text(report, card=True)
    if report.kind == access.WRONG_PORT and report.other_port:
        return t("relay_access_other_port", port=report.port, other=report.other_port)
    if report.kind == access.MUTE_PORT and report.russian:
        return t("relay_access_mute_ru", port=report.port)
    return t(f"relay_access_{report.kind}", port=report.port, host=h(report.host))


def access_text(report: AccessReport, *, relay: Relay | None = None) -> str:
    title = t("relay_access_title", name=h(relay.name)) if relay is not None else t("relay_access_title_new")
    address = f"{report.host}:{report.port}"
    lines = [title, code(address) + (f" ({code(report.ip)})" if report.ip not in ("", report.host) else ""), ""]
    if report.looks:
        lines += [*(_row_of(look) for look in report.looks), ""]
    lines.append(_verdict(report))
    if report.kind == access.ALONE:
        lines += ["", t("relay_access_own"), *(_own_state(look) for look in report.looks)]
    if relay is None:
        lines += ["", t("relay_access_unchanged")]
    elif report.kind == access.THROUGH and not relay.via_hub:
        lines += ["", t("relay_access_offer_hub")]
    return "\n".join(lines)


def _row(text: str, data: str) -> list[InlineKeyboardButton]:
    return [nav.button(text, data)]


def pairing_access_keyboard(report: AccessReport, pairing_id: int) -> InlineKeyboardMarkup:
    """Nobody reached the new relay: the same address again, another port, another address."""
    base = f"admin:rpair:{pairing_id}"
    rows = [_row(t("btn_relay_access_port", port=report.other_port), f"{base}:port:{report.other_port}")] if report.other_port else []
    rows += [
        _row(t("btn_relay_access_again"), f"{base}:again"),
        _row(t("btn_relay_access_other_port"), f"{base}:port"),
        _row(t("btn_relay_access_other_address"), f"{base}:go"),
        _row(t("btn_relays_back"), "admin:relays"),
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def relay_access_keyboard(report: AccessReport, relay: Relay) -> InlineKeyboardMarkup:
    base = f"admin:relay:{relay.id}"
    rows = [_row(t("btn_relay_via_off"), f"{base}:ag:hub")] if report.kind == access.THROUGH and not relay.via_hub else []
    rows += [_row(t("btn_relay_access_again"), f"{base}:access"), _row(t("btn_relay_page"), base)]
    return InlineKeyboardMarkup(inline_keyboard=rows)
