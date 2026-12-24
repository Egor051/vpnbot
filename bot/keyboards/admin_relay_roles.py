"""Keyboards of «🧭 Роли и failover». Every callback starts with ``admin:rf``."""

from __future__ import annotations

from collections.abc import Sequence

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot import nav
from bot.relay_roles import number_text, role_icon
from i18n import t
from models.dto import Relay
from models.failover_settings import NUMBERS, FailoverSettings
from services.relay_failover import Overview, failover_report, failover_state


def _row(text: str, data: str) -> list[InlineKeyboardButton]:
    return [nav.button(text, data)]


def _back(data: str = "admin:rf") -> list[InlineKeyboardButton]:
    return _row(t("btn_rf_back") if data == "admin:rf" else t("btn_relays_back"), data)


def _choice(relay: Relay) -> list[InlineKeyboardButton]:
    """«where does it stand»: the relay's two roles, the present one marked."""
    base = f"admin:rf:loc:{relay.id}"
    return [
        nav.button(("• " if relay.internal else "") + t("btn_rf_internal", name=relay.name), f"{base}:i"),
        nav.button(("• " if relay.external else "") + t("btn_rf_external", name=relay.name), f"{base}:e"),
    ]


def roles_keyboard(overview: Overview) -> InlineKeyboardMarkup:
    """The section. Relays without a role come first — nothing works before the admin has
    said where they stand; what needs a relay in Russia is shown only with one."""
    rows = [_choice(relay) for relay, _ in overview.unknown]
    config = overview.settings
    if not overview.legacy:
        for relay in overview.internal:
            state = failover_state(failover_report(relay))
            if state is not None and not state.on_main:
                rows.append(_row(t("btn_rf_return_named", name=relay.name), f"admin:rf:ret:{relay.id}"))
        for relay_id in dict.fromkeys(n.home_relay_id for n in overview.names if n.moved and n.home_relay_id is not None):
            name = next((r.name for r in (*overview.internal, *overview.external) if r.id == relay_id), str(relay_id))
            rows.append(_row(t("btn_rf_names_home_named", name=name), f"admin:rf:home:{relay_id}"))
    if overview.internal or overview.external:
        rows.append(_row(t("btn_rf_off"), "admin:rf:off") if config.any_on else _row(t("btn_rf_on"), "admin:rf:on"))
        if config.enabled and not config.dns and overview.dns_ready:
            # One half is on (as it was before they had one switch): the plan of both.
            rows.append(_row(t("btn_rf_on_dns"), "admin:rf:on"))
        line = [nav.button(t("btn_rf_numbers"), "admin:rf:num")]
        if len(overview.external) > 1:
            line.append(nav.button(t("btn_rf_order"), "admin:rf:ord"))
        rows.append(line)
    if not overview.legacy:
        rows.append(_row(t("btn_rf_proxy_on") if config.proxy else t("btn_rf_proxy_off"), "admin:rf:px"))
        rows.append(_row(t("btn_rf_backup_on") if config.backup else t("btn_rf_backup_off"), "admin:rf:bk"))
        if config.backup and overview.backup_host is None and overview.uncovered is not None:
            rows.append(_row(t("btn_rf_cert"), "cert:wild"))
        rows.append(_row(t("btn_rf_check"), "admin:rf:chk"))
    if overview.internal or overview.external:
        rows.append(_row(t("btn_rf_roles"), "admin:rf:roles"))
    rows.append(_back("admin:relays"))
    return InlineKeyboardMarkup(inline_keyboard=rows)


def change_roles_keyboard(relays: Sequence[Relay]) -> InlineKeyboardMarkup:
    """Every relay with its two roles."""
    rows = [_choice(relay) for relay in relays]
    return InlineKeyboardMarkup(inline_keyboard=[*rows, _back()])


def confirm_keyboard(text: str, data: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[_row(text, data), _row(t("btn_cancel"), "admin:rf")])


def numbers_keyboard(config: FailoverSettings) -> InlineKeyboardMarkup:
    """One row per threshold: its choices, the present one marked."""
    rows = [
        [nav.button(("• " if getattr(config, key) == value else "") + t(f"btn_rf_num_{key}", value=number_text(key, value)),
                    f"admin:rf:num:{key}:{value}") for value in part]
        for key, values in NUMBERS.items() for part in (values[:3], values[3:]) if part
    ]
    return InlineKeyboardMarkup(inline_keyboard=[*rows, _back()])


def order_keyboard(external: Sequence[Relay]) -> InlineKeyboardMarkup:
    """The upstreams after main: a tap moves one a step up."""
    rows = [_row(("⬆️ " if n > 1 else "") + f"{n}. {relay.name}", f"admin:rf:up:{relay.id}")
            for n, relay in enumerate(external, start=1)]
    return InlineKeyboardMarkup(inline_keyboard=[*rows, _back()])


def proxy_keyboard(*, on: bool, notice: bool) -> InlineKeyboardMarkup:
    rows = [_row(t("btn_rf_proxy_turn_off"), "admin:rf:px:off") if on else _row(t("btn_rf_proxy_turn_on"), "admin:rf:px:on")]
    if notice:
        # The links changed: one message to their users, after the admin's own confirmation.
        rows.insert(0, _row(t("btn_fb_proxy_notice"), "admin:fb:pxn"))
    return InlineKeyboardMarkup(inline_keyboard=[*rows, _back()])


def back_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[_back()])


def checks_keyboard(*, cert: bool = False) -> InlineKeyboardMarkup:
    """*cert*: a name was refused for its certificate — the plan of a reissue is one tap away."""
    rows = [_row(t("btn_rf_cert"), "cert:wild")] if cert else []
    return InlineKeyboardMarkup(inline_keyboard=[*rows, _row(t("btn_rf_check"), "admin:rf:chk"), _back()])


__all__ = [
    "back_keyboard", "change_roles_keyboard", "checks_keyboard", "confirm_keyboard", "numbers_keyboard",
    "order_keyboard", "proxy_keyboard", "role_icon", "roles_keyboard",
]
