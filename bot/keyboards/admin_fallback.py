"""Keyboards of the DNS names the bot switches («🛡 Отказоустойчивость» → «⚙️ Дополнительно»).
Every callback starts with ``admin:ft``, the section's prefix (bot/keyboards/admin_resilience.py).

A name of the set is addressed by its ``id`` (``admin:ft:nrm:<id>``); a suggested
name by a short hash of it (``admin:ft:nadd:<hash>``) — a DNS name does not fit in
callback data, and the handler recomputes the suggestions and matches the hash.

The screens are nested in THE relay screen: every callback goes through
:func:`bot.nav.cb`, so one opened from the wizard keeps its way back there.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot import nav
from i18n import t
from services.fallback import Candidate, FallbackOverview


def _row(text: str, data: str) -> list[InlineKeyboardButton]:
    return [nav.button(text, data)]


def name_tag(name: str) -> str:
    """The short, stable tag of a suggested name in callback data."""
    return hashlib.sha256(name.encode("utf-8")).hexdigest()[:10]


def candidates_keyboard(
    candidates: Sequence[Candidate], unchecked: Sequence[str], *, ctx: str, confirm_text: str, confirm_data: str,
    skip_data: str | None = None,
) -> InlineKeyboardMarkup:
    """One toggle per candidate (☑️ checked by default), then the ONE confirmation."""
    rows = [
        _row(("⬜ " if name_tag(c.name) in unchecked else "☑️ ") + c.name, f"admin:ft:cand:{ctx}:{name_tag(c.name)}")
        for c in candidates
    ]
    if candidates:
        rows.append(_row(confirm_text, confirm_data))
    rows.append(_row(t("btn_fb_name_new"), "admin:ft:nnew"))
    if skip_data is not None:
        rows.append(_row(t("btn_fb_setup_skip"), skip_data))
    rows.append(_row(t("btn_ft_more_back"), "admin:ft:more"))
    return InlineKeyboardMarkup(inline_keyboard=rows)


def origin_keyboard(suggestion: str | None) -> InlineKeyboardMarkup:
    """The origin's name: the suggested one in one tap, or typed."""
    rows: list[list[InlineKeyboardButton]] = []
    if suggestion:
        rows.append(_row(t("btn_fb_origin_use", name=suggestion), "admin:ft:origin:sug"))
    rows.append(_row(t("btn_fb_origin_other"), "admin:ft:origin:type"))
    rows.append(_row(t("btn_ft_more_back"), "admin:ft:more"))
    return InlineKeyboardMarkup(inline_keyboard=rows)


# What fixes a refusal of «Включить» (an i18n key of the refusal or of a failed
# preflight item) — C4: never a bare refusal.
_FIX: dict[str, tuple[str, str]] = {
    "fb_err_no_token": ("btn_fb_fix_token", "admin:ft:tok:set"),
    "fb_err_token_rejected": ("btn_fb_fix_token", "admin:ft:tok:set"),
    "fb_err_token_inactive": ("btn_fb_fix_token", "admin:ft:tok:set"),
    "fb_err_token_zone": ("btn_fb_fix_token", "admin:ft:tok:set"),
    "fb_pf_token": ("btn_fb_fix_token", "admin:ft:tok:set"),
    "fb_err_no_names": ("btn_fb_fix_names", "admin:ft:go"),
    "fb_pf_names": ("btn_fb_fix_names", "admin:ft:go"),
    "fb_pf_main_ipv4": ("btn_fb_addr_main", "admin:ft:addr:main"),
    "fb_pf_origin": ("btn_fb_origin", "admin:ft:origin"),
    # No relay abroad: where each one stands is said there.
    "fb_pf_no_spare": ("btn_rf_roles", "admin:ft:loc"),
    "fb_err_no_spare": ("btn_rf_roles", "admin:ft:loc"),
    "fb_err_not_configured": ("btn_fb_setup", "admin:ft:setup"),
    "fb_pf_addresses": ("btn_fb_addr_main", "admin:ft:addr:main"),
    "fb_err_no_main_ipv4": ("btn_fb_addr_main", "admin:ft:addr:main"),
    "fb_pf_record_count": ("btn_fb_fix_names_list", "admin:ft:names"),
    "fb_pf_record_proxied": ("btn_fb_fix_names_list", "admin:ft:names"),
    "fb_pf_record_foreign": ("btn_fb_fix_names_list", "admin:ft:names"),
    "fb_pf_record_error": ("btn_fb_fix_names_list", "admin:ft:names"),
    "fb_err_record_count": ("btn_fb_fix_names_list", "admin:ft:names"),
    "fb_err_record_foreign": ("btn_fb_fix_names_list", "admin:ft:names"),
    "fb_err_dns": ("btn_fb_fix_names_list", "admin:ft:names"),
}
# Refusals about the spare server itself: its card.
_SPARE_FIX = frozenset({"fb_pf_agent_failed", "fb_pf_agent", "fb_pf_forward", "fb_pf_reach", "fb_pf_loop", "rf_err_relay_not_on_main"})


def fix_keyboard(keys: Sequence[str], *, spare_id: int | None) -> InlineKeyboardMarkup:
    """One button per distinct fix of *keys*, then «Проверить» and back to the screen."""
    rows: list[list[InlineKeyboardButton]] = []
    seen: set[str] = set()
    for key in keys:
        if key in _SPARE_FIX and spare_id is not None:
            label, data = "btn_fb_fix_spare_card", f"admin:relay:{spare_id}"
        elif key in _FIX:
            label, data = _FIX[key]
        else:
            continue
        if data not in seen:
            seen.add(data)
            rows.append(_row(t(label), data))
    rows.append(_row(t("btn_fb_preflight"), "admin:ft:pf"))
    rows.append(_row(t("btn_ft_more_back"), "admin:ft:more"))
    return InlineKeyboardMarkup(inline_keyboard=rows)


def confirm_keyboard(action: str) -> InlineKeyboardMarkup:
    """«✅ Да» → ``admin:ft:<action>:ok`` (go | back); «Отмена» → the screen."""
    return InlineKeyboardMarkup(inline_keyboard=[
        _row(t("btn_fb_confirm_on") if action == "go" else t("btn_fb_confirm_off"), f"admin:ft:{action}:ok"),
        _row(t("btn_cancel"), "admin:ft"),
    ])


def proxy_notice_keyboard() -> InlineKeyboardMarkup:
    """«📣 Разослать» → the TOTP gate and the broadcast; the skip button forgets it."""
    return InlineKeyboardMarkup(inline_keyboard=[
        _row(t("btn_fb_proxy_notice_send"), "admin:ft:pxn:ok"),
        _row(t("btn_fb_proxy_notice_skip"), "admin:ft:pxn:no"),
        _row(t("btn_ft_back"), "admin:ft"),
    ])


def result_keyboard(*, partial: bool, notice: bool) -> InlineKeyboardMarkup:
    """After a switch: *partial* — not every name is where it was sent; *notice* — a proxy's
    address changed, its users can be told."""
    rows = [_row(t("btn_fb_repeat"), "admin:ft:retry")] if partial else []
    if notice:
        rows.append(_row(t("btn_fb_proxy_notice"), "admin:ft:pxn"))
    return InlineKeyboardMarkup(inline_keyboard=[*rows, _row(t("btn_ft_back"), "admin:ft")])


def back_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[_row(t("btn_ft_more_back"), "admin:ft:more")])


def cancel_keyboard(callback: str = "admin:ft:more") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[_row(t("btn_cancel"), callback)])


def names_keyboard(overview: FallbackOverview, candidates: Sequence[str]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for name in overview.names:
        rows.append(_row(t("btn_fb_name_remove", name=name.name), f"admin:ft:nrm:{name.id}"))
    for candidate in candidates:
        rows.append(_row(t("btn_fb_name_add", name=candidate), f"admin:ft:nadd:{name_tag(candidate)}"))
    rows.append(_row(t("btn_fb_name_new"), "admin:ft:nnew"))
    rows.append(_row(t("btn_ft_more_back"), "admin:ft:more"))
    return InlineKeyboardMarkup(inline_keyboard=rows)


def token_keyboard(token_set: bool) -> InlineKeyboardMarkup:
    rows = [_row(t("btn_fb_token_set"), "admin:ft:tok:set")]
    if token_set:
        rows.append(_row(t("btn_fb_token_delete"), "admin:ft:tok:del"))
    rows.append(_row(t("btn_ft_more_back"), "admin:ft:more"))
    return InlineKeyboardMarkup(inline_keyboard=rows)
