"""Keyboards of «🛡 Отказоустойчивость» (docs/failover.md). Every callback of the section starts
with ``admin:ft``; those of the DNS names are in bot/keyboards/admin_fallback.py."""

from __future__ import annotations

from collections.abc import Sequence

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot import nav
from bot.resilience import Screen, number_text, role_icon
from i18n import t
from models.dto import Relay
from models.failover_settings import NUMBERS, FailoverSettings
from services.relay_drill import DrillOption
from services.relay_failover import failover_report, failover_state

HOME = "admin:ft"
MORE = "admin:ft:more"
# Drills offered on one screen (every relay in Russia with every spare).
MAX_DRILLS = 12
# Settings the failover waits for, each with a button.
MAX_NEEDS = 6


def _row(text: str, data: str) -> list[InlineKeyboardButton]:
    return [nav.button(text, data)]


def _back(data: str = HOME) -> list[InlineKeyboardButton]:
    return _row(t({HOME: "btn_ft_back", MORE: "btn_ft_more_back"}.get(data, "btn_relays_back")), data)


def _choice(relay: Relay) -> list[InlineKeyboardButton]:
    """«where does it stand»: in Russia or abroad, the present one marked."""
    base = f"admin:ft:loc:{relay.id}"
    return [
        nav.button(("• " if relay.internal else "") + t("btn_rf_internal", name=relay.name), f"{base}:i"),
        nav.button(("• " if relay.external else "") + t("btn_rf_external", name=relay.name), f"{base}:e"),
    ]


def _switch_rows(screen: Screen) -> list[list[InlineKeyboardButton]]:
    """«▶️ Включить» only after the admin's own «⏹ Выключить»: otherwise the bot does it by itself,
    and what is here instead leads to the setting it waits for."""
    if screen.state == "ft_state_off":
        return [_row(t("btn_ft_on"), "admin:ft:on")]
    wanted: dict[str, str] = {}
    for need in screen.needs if screen.waits else ():
        if need.button is not None:
            wanted.setdefault(need.button[1], t(need.button[0], **need.params))
    return [*(_row(text, data) for data, text in list(wanted.items())[:MAX_NEEDS]), _row(t("btn_ft_off"), "admin:ft:off")]


def _repair_rows(screen: Screen) -> list[list[InlineKeyboardButton]]:
    """What is not where it belongs, and the button that puts it back."""
    overview, dns = screen.failover, screen.dns
    rows = [_row(t("btn_fb_repeat"), "admin:ft:retry")] if dns.state == "partial" else []
    if dns.mode_on:
        rows.append(_row(t("btn_fb_off"), "admin:ft:back"))
    for relay in overview.internal:
        state = failover_state(failover_report(relay))
        if state is not None and not state.on_main:
            rows.append(_row(t("btn_rf_return_named", name=relay.name), f"admin:ft:ret:{relay.id}"))
    for relay_id in dict.fromkeys(n.home_relay_id for n in overview.names if n.moved and n.home_relay_id is not None):
        name = next((r.name for r in (*overview.internal, *overview.external) if r.id == relay_id), str(relay_id))
        rows.append(_row(t("btn_rf_names_home_named", name=name), f"admin:ft:home:{relay_id}"))
    if dns.proxy_notice:
        # A switch moved a proxy: telling its users is offered, never done by itself.
        rows.append(_row(t("btn_fb_proxy_notice"), "admin:ft:pxn"))
    return rows


def main_keyboard(screen: Screen) -> InlineKeyboardMarkup:
    """The section. Relays without a place come first: nothing works before the admin has said
    where they stand; what needs a relay in Russia is shown only with one."""
    overview = screen.failover
    if not screen.facts.relays:
        return InlineKeyboardMarkup(inline_keyboard=[_back("admin:relays")])
    rows = [_choice(relay) for relay, _ in overview.unknown]
    if overview.internal or overview.external:
        rows += _switch_rows(screen)
    rows += _repair_rows(screen)
    if len(overview.external) > 1:
        rows.append(_row(t("btn_ft_order"), "admin:ft:ord"))
    if overview.internal:
        rows.append([nav.button(t("btn_rf_check"), "admin:ft:chk"), nav.button(t("btn_ft_drill"), "admin:ft:drill")])
    rows.append(_row(t("btn_ft_more"), MORE))
    rows.append([nav.button(t("btn_ft_refresh"), HOME), nav.button(t("btn_relays_back"), "admin:relays")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def more_keyboard(screen: Screen) -> InlineKeyboardMarkup:
    """«⚙️ Дополнительно»."""
    overview, dns = screen.failover, screen.dns
    config = overview.settings
    ready = overview.dns_ready and bool(dns.names)
    rows = [
        [nav.button(t("btn_rf_numbers"), "admin:ft:num"), nav.button(t("btn_rf_roles"), "admin:ft:loc")],
        [nav.button(t("btn_fb_names"), "admin:ft:names"), nav.button(t("btn_fb_token"), "admin:ft:token")],
        [nav.button(t("btn_fb_addr_main"), "admin:ft:addr:main"), nav.button(t("btn_fb_addr_spare"), "admin:ft:addr:spare")],
        _row(t("btn_fb_origin"), "admin:ft:origin"),
        _row(t("btn_fb_direct"), "admin:ft:direct"),
    ]
    if overview.internal:
        rows.append(_row(t("btn_rf_backup_on") if config.backup else t("btn_rf_backup_off"), "admin:ft:bk"))
    rows.append(_row(t("btn_fb_sub_on") if dns.sub_fallback_url else t("btn_fb_sub_off"), "admin:ft:subfb"))
    if (config.backup and overview.backup_host is None and overview.uncovered is not None) or (
            dns.sub_fallback_url and dns.sub_header_uncovered):
        rows.append(_row(t("btn_rf_cert"), "cert:wild"))
    if overview.internal:
        rows.append(_row(t("btn_rf_proxy_on") if config.proxy else t("btn_rf_proxy_off"), "admin:ft:px"))
    if ready:
        rows.append(_row(t("btn_fb_preflight"), "admin:ft:pf"))
        if not dns.mode_on:
            rows.append(_row(t("btn_fb_on"), "admin:ft:go"))
    rows.append(_row(t("btn_fb_setup_again") if ready else t("btn_fb_setup"), "admin:ft:setup"))
    rows.append(_back())
    return InlineKeyboardMarkup(inline_keyboard=rows)


def places_keyboard(relays: Sequence[Relay]) -> InlineKeyboardMarkup:
    """Every relay with its two places."""
    return InlineKeyboardMarkup(inline_keyboard=[*(_choice(relay) for relay in relays), _back(MORE)])


def confirm_keyboard(text: str, data: str, *, cancel: str = HOME) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[_row(text, data), _row(t("btn_cancel"), cancel)])


def numbers_keyboard(config: FailoverSettings) -> InlineKeyboardMarkup:
    """One row per threshold: its choices, the present one marked."""
    rows = [
        [nav.button(("• " if getattr(config, key) == value else "") + t(f"btn_rf_num_{key}", value=number_text(key, value)),
                    f"admin:ft:num:{key}:{value}") for value in part]
        for key, values in NUMBERS.items() for part in (values[:3], values[3:]) if part
    ]
    return InlineKeyboardMarkup(inline_keyboard=[*rows, _back(MORE)])


def order_keyboard(external: Sequence[Relay]) -> InlineKeyboardMarkup:
    """The spare servers: a tap moves one a step up."""
    rows = [_row(("⬆️ " if n > 1 else "") + f"{n}. {relay.name}", f"admin:ft:up:{relay.id}")
            for n, relay in enumerate(external, start=1)]
    return InlineKeyboardMarkup(inline_keyboard=[*rows, _back()])


def proxy_keyboard(*, on: bool, notice: bool) -> InlineKeyboardMarkup:
    rows = [_row(t("btn_rf_proxy_turn_off"), "admin:ft:px:off") if on else _row(t("btn_rf_proxy_turn_on"), "admin:ft:px:on")]
    if notice:
        # The links changed: one message to their users, after the admin's own confirmation.
        rows.insert(0, _row(t("btn_fb_proxy_notice"), "admin:ft:pxn"))
    return InlineKeyboardMarkup(inline_keyboard=[*rows, _back(MORE)])


def back_keyboard(data: str = HOME) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[_back(data)])


def checks_keyboard(*, cert: bool = False) -> InlineKeyboardMarkup:
    """*cert*: a name was refused for its certificate — the plan of a reissue is one tap away."""
    rows = [_row(t("btn_rf_cert"), "cert:wild")] if cert else []
    return InlineKeyboardMarkup(inline_keyboard=[*rows, _row(t("btn_rf_check"), "admin:ft:chk"), _back()])


def drill_keyboard(options: Sequence[DrillOption]) -> InlineKeyboardMarkup:
    """One button per drill that can be asked for."""
    rows = [_row(t("btn_drill_start", name=o.relay.name, spare=o.spare.name), f"admin:ft:drill:{o.relay.id}:{o.spare.id}")
            for o in options if o.spare is not None][:MAX_DRILLS]
    return InlineKeyboardMarkup(inline_keyboard=[*rows, _back()])


__all__ = [
    "back_keyboard", "checks_keyboard", "confirm_keyboard", "drill_keyboard", "main_keyboard", "more_keyboard",
    "numbers_keyboard", "order_keyboard", "places_keyboard", "proxy_keyboard", "role_icon",
]
