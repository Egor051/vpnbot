"""Texts and keyboards of «🌐 Смена IP» (bot/handlers/admin_ipchange.py, docs/ip-change.md)."""

from __future__ import annotations

import hashlib

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from i18n import t
from services.ip_change import IpOverview, LinksCandidate, LinksOverview, Observation
from utils.formatting import code, h


def _row(text: str, data: str) -> list[InlineKeyboardButton]:
    return [InlineKeyboardButton(text=text, callback_data=data)]


def name_tag(name: str) -> str:
    """The short, stable tag of a candidate name in callback data."""
    return hashlib.sha256(name.encode("utf-8")).hexdigest()[:10]


def _when(value: str | None) -> str:
    text = value or ""
    return text[:16].replace("T", " ") + " UTC" if len(text) >= 16 else text or "—"


def observation_lines(obs: Observation) -> list[str]:
    wan = obs.wan
    lines = [
        t("ipc_wan_line", device=code((wan.device if wan else None) or "—"),
          addresses=code(", ".join(wan.addresses) if wan and wan.addresses else "—")),
        t("ipc_egress_line", egress=code(obs.egress or "—")),
    ]
    if obs.drift:
        lines.append(t("ipc_drift_line", expected=code(obs.expected or "—"), observed=code(obs.observed or "—")))
    elif obs.note == "no_signal":
        lines.append(t("ipc_no_signal_line"))
    elif obs.expected:
        lines.append(t("ipc_same_line", expected=code(obs.expected)))
    return lines


def screen_text(overview: IpOverview, notice: str | None = None) -> str:
    lines = [t("ipc_title")]
    if notice:
        lines += ["", notice]
    lines.append("")
    if overview.expected:
        lines.append(t("ipc_expected_line", expected=code(overview.expected), when=_when(overview.expected_at),
                       source=h(overview.expected_source or "—")))
    else:
        lines.append(t("ipc_expected_none"))
    lines += observation_lines(overview.observation)
    lines.append("")
    if overview.links == "name":
        lines.append(t("ipc_links_name", host=code(overview.direct_host or "—")))
    else:
        lines.append(t("ipc_links_ip"))
    if overview.notice_owners:
        lines.append(t("ipc_notice_pending", owners=overview.notice_owners))
    if overview.active is not None:
        lines.append(t("wizard_active_line", id=overview.active.id, mode=h(t(f"wizard_mode_{overview.active.mode}"))))
    return "\n".join(lines)


def screen_keyboard(overview: IpOverview) -> InlineKeyboardMarkup:
    rows = []
    obs = overview.observation
    if obs.drift and obs.observed:
        rows.append(_row(t("btn_ipc_plan", old=obs.expected or "?", new=obs.observed), f"ipc:plan:{obs.observed}"))
        rows.append(_row(t("btn_ipc_accept", new=obs.observed), f"ipc:accept:{obs.observed}"))
    rows.append(_row(t("btn_ipc_new"), "ipc:new"))
    rows.append(_row(t("btn_ipc_links"), "ipc:links"))
    if overview.notice_owners:
        rows.append(_row(t("btn_ipc_notify", owners=overview.notice_owners), "ipc:notify"))
    rows.append(_row(t("btn_cert_refresh"), "ipc:menu"))
    rows.append(_row(t("btn_cert_back"), "wiz:menu"))
    return InlineKeyboardMarkup(inline_keyboard=rows)


def new_ip_prompt() -> str:
    return t("ipc_ask_new")


def cancel_keyboard(back: str = "ipc:menu") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[_row(t("btn_cert_cancel"), back)])


# ── links on a name ───────────────────────────────────────────────────────────


def _why(candidate: LinksCandidate) -> str:
    if candidate.in_set:
        return t("ipc_cand_in_set")
    return t("ipc_cand_owned")


def links_text(overview: LinksOverview) -> str:
    lines = [t("ipc_links_title"), ""]
    if overview.direct_host:
        lines.append(t("ipc_links_now_name", host=code(overview.direct_host)))
    else:
        lines.append(t("ipc_links_now_ip", host=code(overview.link_host or "—")))
    lines.append(t("ipc_links_impact", keys=overview.standalone_keys, owners=overview.standalone_owners))
    lines.append("")
    if not overview.candidates:
        lines.append(t("ipc_links_no_candidates"))
    for candidate in overview.candidates:
        mark = "✅" if candidate.ok else "⚠️"
        seen = ", ".join(candidate.resolves) or "—"
        lines.append(f"{mark} {code(candidate.name)} → {code(seen)} — {h(_why(candidate))}")
    if any(not c.ok for c in overview.candidates):
        lines.append(t("ipc_links_not_resolving"))
    return "\n".join(lines)


def links_keyboard(overview: LinksOverview) -> InlineKeyboardMarkup:
    rows = [
        _row(t("btn_ipc_links_use", host=c.name), f"ipc:lk:{name_tag(c.name)}")
        for c in overview.candidates if c.ok and c.name != overview.direct_host
    ]
    if overview.direct_host:
        rows.append(_row(t("btn_ipc_links_back"), "ipc:lkback"))
    rows.append(_row(t("btn_cert_back"), "ipc:menu"))
    return InlineKeyboardMarkup(inline_keyboard=rows)


def links_confirm_text(overview: LinksOverview, candidate: LinksCandidate) -> str:
    lines = [t("ipc_links_confirm", host=code(candidate.name), keys=overview.standalone_keys,
               owners=overview.standalone_owners)]
    if not candidate.in_set:
        lines += ["", t("ipc_links_not_in_set")]
    return "\n".join(lines)


def links_confirm_keyboard(candidate: LinksCandidate) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        _row(t("btn_ipc_links_go"), f"ipc:lkgo:{name_tag(candidate.name)}"),
        _row(t("btn_cert_cancel"), "ipc:links"),
    ])


def links_back_text(overview: LinksOverview) -> str:
    return t("ipc_links_back_confirm", host=code(overview.direct_host or "—"), address=code(overview.link_host or "—"))


def links_back_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        _row(t("btn_ipc_links_back_go"), "ipc:lkbackgo"),
        _row(t("btn_cert_cancel"), "ipc:links"),
    ])


# ── «обновите ключ» ───────────────────────────────────────────────────────────


def notify_confirm_text(owners: int, keys: int) -> str:
    return t("ipc_notify_confirm", owners=owners, keys=keys)


def notify_confirm_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        _row(t("btn_ipc_notify_go"), "ipc:notify:go"),
        _row(t("btn_ipc_notify_drop"), "ipc:notify:drop"),
        _row(t("btn_cert_back"), "ipc:menu"),
    ])
