"""Texts and keyboards of «🌐 DNS-записи» (bot/handlers/admin_dns.py, docs/dns.md).

Callback data stays far below Telegram's 64 bytes: Cloudflare's ids (32 hex each) are
never in it — a button carries the index of a zone or a record on the page the admin
is looking at, and the handler keeps the page's ids in the FSM data.
"""

from __future__ import annotations

from typing import Any

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from adapters.cloudflare_dns import AUTO_TTL, EDITABLE_TYPES, PROXIABLE_TYPES, DnsRecord, DnsZone, Page, RecordSpec
from bot import nav
from i18n import t
from services.dns import RecordChange, RecordPlan
from services.dns_impact import ImpactIndex, RecordImpact
from utils.formatting import code, h

# A record's content in a button / a line of the list: cut to this many characters.
_BUTTON_CONTENT = 28
_LINE_CONTENT = 120
# The «это сломает …» lines of one record: at most this many dependents are listed.
_MAX_DEPENDENTS = 12


def _row(text: str, data: str) -> list[InlineKeyboardButton]:
    return [nav.button(text, data)]


def _cut(value: str, limit: int) -> str:
    return value if len(value) <= limit else value[: limit - 1] + "…"


def ttl_text(ttl: int) -> str:
    return t("dns_ttl_auto") if ttl == AUTO_TTL else t("dns_ttl_seconds", seconds=ttl)


def _short_name(name: str, zone: DnsZone) -> str:
    if name == zone.name:
        return "@"
    return name.removesuffix("." + zone.name)


def record_line(record: DnsRecord | RecordSpec, *, limit: int = _LINE_CONTENT) -> str:
    """``A www.example.net → 1.2.3.4 · TTL auto · ☁️`` (escaped for HTML)."""
    content = record.content if record.type != "MX" else f"{record.priority} {record.content}"
    parts = [f"<b>{h(record.type)}</b> {code(record.name)} → {code(_cut(content, limit))}", ttl_text(record.ttl)]
    if record.type in PROXIABLE_TYPES:
        parts.append(t("dns_proxied_on") if record.proxied else t("dns_proxied_off"))
    return " · ".join(parts)


def _marks(impact: RecordImpact, record: DnsRecord) -> str:
    marks = ""
    if impact.owned:
        marks += "🤖"
    if impact.dependents:
        marks += "🔗"
    if record.type not in EDITABLE_TYPES:
        marks += "🔒"
    return marks


# ── zones ─────────────────────────────────────────────────────────────────────


def zones_text(page: Page[DnsZone] | None, *, error: str | None = None) -> str:
    lines = [t("dns_title"), "", t("dns_zones_about")]
    if error:
        lines += ["", error]
    elif page is not None:
        if not page.items:
            lines += ["", t("dns_zones_none")]
        else:
            lines += ["", t("dns_zones_count", count=page.total_count, page=page.page, pages=page.total_pages)]
    return "\n".join(lines)


def zones_keyboard(page: Page[DnsZone] | None, *, token_set: bool) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if page is not None:
        for i, zone in enumerate(page.items):
            status = "" if zone.status in ("", "active") else f" ({zone.status})"
            rows.append(_row(f"🌐 {zone.name}{status}", f"dns:z:{i}"))
        rows += _pager(page, "dns:zp")
    if not token_set:
        rows.append(_row(t("btn_cert_token"), nav.enter(nav.DNS, "cert:token")))
    rows.append(_row(t("btn_dns_refresh"), "dns:zones"))
    rows.append(_row(t("btn_cert_back"), "cert:menu"))
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _pager(page: Page[Any], prefix: str) -> list[list[InlineKeyboardButton]]:
    if page.total_pages <= 1:
        return []
    row: list[InlineKeyboardButton] = []
    if page.page > 1:
        row.append(InlineKeyboardButton(text="◀️", callback_data=nav.cb(f"{prefix}:{page.page - 1}")))
    row.append(InlineKeyboardButton(text=f"{page.page}/{page.total_pages}", callback_data=nav.cb(f"{prefix}:{page.page}")))
    if page.page < page.total_pages:
        row.append(InlineKeyboardButton(text="▶️", callback_data=nav.cb(f"{prefix}:{page.page + 1}")))
    return [row]


# ── records ───────────────────────────────────────────────────────────────────


def records_text(zone: DnsZone, page: Page[DnsRecord], notice: str | None = None) -> str:
    lines = [t("dns_zone_title", zone=code(zone.name)), ""]
    if not page.items:
        lines.append(t("dns_records_none"))
    else:
        lines.append(t("dns_records_count", count=page.total_count, page=page.page, pages=page.total_pages))
        lines.append(t("dns_records_legend"))
    if notice:
        lines += ["", notice]
    return "\n".join(lines)


def records_keyboard(zone: DnsZone, page: Page[DnsRecord], index: ImpactIndex) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for i, record in enumerate(page.items):
        marks = _marks(index.of(record.name, record.type), record)
        content = record.content if record.type != "MX" else f"{record.priority} {record.content}"
        label = f"{marks + ' ' if marks else ''}{record.type} {_short_name(record.name, zone)} → {_cut(content, _BUTTON_CONTENT)}"
        rows.append(_row(_cut(label, 60), f"dns:r:{i}"))
    rows += _pager(page, "dns:rp")
    rows.append(_row(t("btn_dns_add"), "dns:add"))
    rows.append(_row(t("btn_dns_refresh"), f"dns:rp:{page.page}"))
    rows.append(_row(t("btn_dns_zones"), "dns:zones"))
    return InlineKeyboardMarkup(inline_keyboard=rows)


def impact_lines(impact: RecordImpact) -> list[str]:
    lines: list[str] = []
    for owner in impact.owners:
        lines.append(t("dns_owned_line", what=t(f"dns_owner_{owner.kind}"), name=code(owner.name)))
    if impact.dependents:
        lines.append(t("dns_dependents_title"))
        for dep in impact.dependents[:_MAX_DEPENDENTS]:
            lines.append("• " + t(f"dns_dep_{dep.kind}", detail=h(dep.detail)))
        if len(impact.dependents) > _MAX_DEPENDENTS:
            lines.append(t("dns_dependents_more", count=len(impact.dependents) - _MAX_DEPENDENTS))
    return lines


def record_text(zone: DnsZone, record: DnsRecord, impact: RecordImpact, notice: str | None = None) -> str:
    lines = [t("dns_record_title", zone=code(zone.name)), "", record_line(record)]
    if record.type not in EDITABLE_TYPES:
        lines += ["", t("dns_record_read_only", type=h(record.type))]
    extra = impact_lines(impact)
    if extra:
        lines += ["", *extra]
    if notice:
        lines += ["", notice]
    return "\n".join(lines)


def record_keyboard(record: DnsRecord, page: int) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if record.type in EDITABLE_TYPES:
        rows.append([
            InlineKeyboardButton(text=t("btn_dns_edit_name"), callback_data=nav.cb("dns:e:name")),
            InlineKeyboardButton(text=t("btn_dns_edit_content"), callback_data=nav.cb("dns:e:content")),
        ])
        ttl_row = [InlineKeyboardButton(text=t("btn_dns_edit_ttl"), callback_data=nav.cb("dns:e:ttl"))]
        if record.type in PROXIABLE_TYPES:
            ttl_row.append(InlineKeyboardButton(
                text=t("btn_dns_proxy_off") if record.proxied else t("btn_dns_proxy_on"), callback_data=nav.cb("dns:px"),
            ))
        rows.append(ttl_row)
        rows.append(_row(t("btn_dns_delete"), "dns:del"))
    rows.append(_row(t("btn_dns_records"), f"dns:rp:{page}"))
    return InlineKeyboardMarkup(inline_keyboard=rows)


def owned_warning_text(record: DnsRecord, impact: RecordImpact) -> str:
    """The separate «это сломает …» step before an owned record is changed."""
    broken = ", ".join(t(f"dns_owner_{o.kind}") for o in impact.owners)
    lines = [t("dns_owned_warning_title"), "", record_line(record), "", t("dns_owned_warning", what=broken)]
    deps = impact_lines(RecordImpact(dependents=impact.dependents))
    if deps:
        lines += ["", *deps]
    return "\n".join(lines)


def owned_warning_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        _row(t("btn_dns_owned_ack"), "dns:ack"),
        _row(t("btn_dns_back_card"), "dns:card"),
    ])


# ── adding and editing ────────────────────────────────────────────────────────


def add_type_keyboard() -> InlineKeyboardMarkup:
    row = [InlineKeyboardButton(text=rtype, callback_data=nav.cb(f"dns:add:{rtype}")) for rtype in EDITABLE_TYPES]
    return InlineKeyboardMarkup(inline_keyboard=[row, _row(t("btn_cert_cancel"), "dns:back")])


def cancel_keyboard(back: str = "dns:back") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[_row(t("btn_cert_cancel"), back)])


def ask_text(field: str, rtype: str, zone: DnsZone, current: str | None = None) -> str:
    """The prompt for one typed value: a name, a content of *rtype*, a TTL."""
    if field == "name":
        text = t("dns_ask_name", zone=code(zone.name))
    elif field == "ttl":
        text = t("dns_ask_ttl")
    else:
        text = t(f"dns_ask_content_{rtype.lower()}")
    if current:
        text += "\n" + t("dns_ask_current", value=code(_cut(current, _LINE_CONTENT)))
    return text


# ── the plan and its result ───────────────────────────────────────────────────


def plan_text(plan: RecordPlan) -> str:
    lines = [t("dns_plan_title", zone=code(plan.zone.name)), "", t(f"dns_plan_{plan.action}")]
    if plan.before is not None:
        lines.append(t("dns_plan_before", record=record_line(plan.before)))
    if plan.after is not None:
        lines.append(t("dns_plan_after", record=record_line(plan.after)))
    if plan.impact.owned:
        broken = ", ".join(t(f"dns_owner_{o.kind}") for o in plan.impact.owners)
        lines += ["", t("dns_owned_warning", what=broken)]
    deps = impact_lines(RecordImpact(dependents=plan.impact.dependents))
    if deps:
        lines += ["", *deps]
    lines += ["", t("dns_plan_hint")]
    return "\n".join(lines)


def plan_keyboard(plan: RecordPlan, plan_id: str) -> InlineKeyboardMarkup:
    """*plan_id*: this plan's id (bot/handlers/admin_dns.py) — a superseded confirmation's
    «Применить» never applies the plan shown after it."""
    go = (_row(t("btn_dns_apply_owned"), f"dns:go:ack:{plan_id}") if plan.impact.owned
          else _row(t("btn_dns_apply"), f"dns:go:{plan_id}"))
    return InlineKeyboardMarkup(inline_keyboard=[go, _row(t("btn_cert_cancel"), "dns:back")])


def result_text(plan: RecordPlan, change: RecordChange) -> str:
    if change.verified:
        head = t(f"dns_done_{plan.action}")
    elif change.rolled_back:
        head = t("dns_done_rolled_back")
    else:
        head = t("dns_done_unverified")
    lines = [head]
    if change.record is not None:
        lines += ["", record_line(change.record)]
    return "\n".join(lines)


def result_keyboard(page: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[_row(t("btn_dns_records"), f"dns:rp:{page}")])
