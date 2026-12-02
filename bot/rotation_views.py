"""Texts and keyboards of «🔑 Ротация REALITY», «🚨 Компрометация» and «⬆️ Xray / Hysteria2»
(bot/handlers/admin_rotation.py; docs/reality-rotation.md, docs/compromise.md, docs/core-update.md)."""

from __future__ import annotations

from collections.abc import Sequence

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from i18n import t
from services.compromise import CATEGORIES, Preview
from services.core_update import CoreState
from services.reality_rotation import RealityOverview
from utils.formatting import code, h


def _row(text: str, data: str) -> list[InlineKeyboardButton]:
    return [InlineKeyboardButton(text=text, callback_data=data)]


# ── «🔑 Ротация REALITY» ──────────────────────────────────────────────────────


def reality_text(o: RealityOverview, notice: str | None = None) -> str:
    lines = [t("rea_title"), ""]
    if not o.installed:
        lines.append(t("rea_not_installed"))
    lines.append(t("rea_public_line", pbk=code(o.public_key or "—")))
    lines.append(t("rea_sid_line", sid=code(o.short_id or "—")))
    if o.managed:
        lines.append(t("rea_managed_line"))
    if o.grace is not None:
        lines.append(t("rea_grace_line", old=code(str(o.grace.get("old_sid") or "")), new=code(str(o.grace.get("new_sid") or "")),
                       since=h(str(o.grace.get("since") or "")[:16].replace("T", " "))))
    lines += ["", t("rea_standalone_line", keys=o.standalone_keys, owners=o.standalone_owners)]
    if o.notice_keys:
        lines.append(t("rea_notice_line", keys=o.notice_keys, owners=o.notice_owners))
    lines += ["", t("rea_hint")]
    if notice:
        lines += ["", notice]
    return "\n".join(lines)


def reality_keyboard(o: RealityOverview) -> InlineKeyboardMarkup:
    rows = []
    if o.installed:
        # A second shortId rotation waits for the end of the grace (the service refuses it too).
        if o.grace is None:
            rows.append(_row(t("btn_rea_both"), "rea:go:both"))
            rows.append(_row(t("btn_rea_sid"), "rea:go:sid"))
        rows.append(_row(t("btn_rea_key"), "rea:go:key"))
    if o.grace is not None:
        rows.append(_row(t("btn_rea_finish"), "rea:finish"))
    if o.notice_keys:
        rows.append(_row(t("btn_rea_notify", keys=o.notice_keys), "rea:notify"))
    rows.append(_row(t("btn_wizard_back"), "wiz:menu"))
    return InlineKeyboardMarkup(inline_keyboard=rows)


def reality_notify_text(o: RealityOverview) -> str:
    return t("rea_notify_confirm", keys=o.notice_keys, owners=o.notice_owners)


def notify_confirm_keyboard(go: str, back: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[_row(t("btn_notify_go"), go), _row(t("btn_wizard_cancel"), back)])


# ── «🚨 Компрометация» ────────────────────────────────────────────────────────
# The ticked categories travel in the callback data as a bit mask (CATEGORIES order): the
# screen holds no state of its own — a restart of the bot changes nothing.


def mask_of(categories: Sequence[str]) -> int:
    return sum(1 << i for i, c in enumerate(CATEGORIES) if c in categories)


def categories_of_mask(mask: int) -> list[str]:
    return [c for i, c in enumerate(CATEGORIES) if mask >> i & 1]


def compromise_text(p: Preview, pending_users: int, notice: str | None = None) -> str:
    lines = [t("cmp_title"), "", t("cmp_hint"), ""]
    counts = {"hy2": p.hy2_keys, "socks5": p.socks5, "subs": p.subs, "reality": p.count("xray"), "totp": p.totp}
    for cat in CATEGORIES:
        mark = "☑️" if cat in p.categories else "⬜"
        lines.append(f"{mark} {t(f'cmp_cat_{cat}')}" + (f" — {counts[cat]}" if cat in p.categories else ""))
    lines.append("")
    lines.append(t("cmp_preview_line", users=len(p.users)) if p.categories else t("cmp_preview_none"))
    if pending_users:
        lines.append(t("cmp_pending_line", users=pending_users))
    if notice:
        lines += ["", notice]
    return "\n".join(lines)


def compromise_keyboard(mask: int, pending_users: int) -> InlineKeyboardMarkup:
    rows = []
    for i, cat in enumerate(CATEGORIES):
        mark = "☑️" if mask >> i & 1 else "⬜"
        rows.append(_row(f"{mark} {t(f'cmp_cat_{cat}')}", f"cmp:m:{mask ^ (1 << i)}"))
    if mask:
        rows.append(_row(t("btn_cmp_plan"), f"cmp:go:{mask}"))
    if pending_users:
        rows.append(_row(t("btn_cmp_notify", users=pending_users), "cmp:notify"))
    rows.append(_row(t("btn_wizard_back"), "wiz:menu"))
    return InlineKeyboardMarkup(inline_keyboard=rows)


def compromise_notify_text(users: int) -> str:
    return t("cmp_notify_confirm", users=users)


# ── «⬆️ Xray / Hysteria2» ─────────────────────────────────────────────────────


def core_text(states: Sequence[CoreState], notice: str | None = None) -> str:
    lines = [t("core_title"), ""]
    for s in states:
        name = t(f"core_name_{s.component}")
        if not s.installed:
            lines.append(t("core_line_absent", name=name))
            continue
        line = t("core_line", name=name, version=code(s.version or "?"))
        if s.pinned:
            line += " " + (t("core_pinned_same") if s.pinned == s.version else t("core_pinned_other", pinned=code(s.pinned)))
        lines.append(line)
    lines += ["", t("core_hint")]
    if notice:
        lines += ["", notice]
    return "\n".join(lines)


def core_keyboard(states: Sequence[CoreState]) -> InlineKeyboardMarkup:
    rows = [_row(t("btn_core_update", name=t(f"core_name_{s.component}")), f"core:go:{s.component}")
            for s in states if s.installed]
    rows.append(_row(t("btn_wizard_back"), "wiz:menu"))
    return InlineKeyboardMarkup(inline_keyboard=rows)
