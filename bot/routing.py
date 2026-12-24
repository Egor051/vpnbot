"""The texts of «🧭 Маршрутизация» (docs/routing.md): a profile in words, what a change does. What a person
is told about the rules in their own subscription is bot/person_routing.py."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any

from bot.handlers.common import service_error_text
from i18n import t
from services import routing_profiles as rp
from services.document_text import Problem
from services.key_templates import BundleTemplate
from services.routing_admin import RoutingOverview, RoutingRow
from services.routing_document import Change, field_word, way_word
from services.template_text import template_title
from utils.display_time import when
from utils.formatting import code, h

ENTRIES_SHOWN = 10
_CHANGES_SHOWN = 25
_VALUE_SHOWN = 70
# The categories most profiles use, in words (``rt_cat_*``).
_CATEGORIES = {
    "geosite:category-ru": "sites_ru", "geosite:private": "private", "geosite:category-ntp": "ntp",
    "geosite:category-ads-all": "ads", "geosite:category-gov-ru": "gov_ru", "geoip:ru": "ip_ru", "geoip:private": "private",
}
_PREFIXES = {"domain": "rt_entry_domain", "full": "rt_entry_full", "keyword": "rt_entry_keyword", "regexp": "rt_entry_regexp"}


def _cut(text: str) -> str:
    return text if len(text) <= _VALUE_SHOWN else text[: _VALUE_SHOWN - 1] + "…"


def entry_text(entry: str) -> str:
    """An entry in words: «geosite:category-ru — российские сайты», the name and what it takes in."""
    known = _CATEGORIES.get(entry.lower())
    if known is not None:
        return f"{code(entry)} — {t(f'rt_cat_{known}')}"
    prefix, colon, value = entry.partition(":")
    key = _PREFIXES.get(prefix.lower()) if colon else None
    return t(key, value=code(_cut(value))) if key is not None else code(_cut(entry))


def rules_text(data: Mapping[str, Any]) -> str:
    """The rules of a profile in words."""
    lines: list[str] = []
    for way in rp.WAYS:
        items = [entry for kind in rp.KINDS for entry in rp.entries(data, way, kind)]
        lines.append(f"<b>{t(f'rt_way_{way}')}</b>: {len(items) or t('rt_nothing')}")
        lines += [f"• {entry_text(entry)}" for entry in items[:ENTRIES_SHOWN]]
        if len(items) > ENTRIES_SHOWN:
            lines.append(t("aio_list_more", count=len(items) - ENTRIES_SHOWN))
    lines += [
        "",
        t(f"rt_rest_{rp.everything_else(data)}"),
        t("rt_order", order=" → ".join(way_word(way) for way in rp.order_of(data))),
        t("rt_strategy", name=code(rp.strategy_of(data)), text=t(f"rt_strategy_{rp.strategy_of(data).lower()}")
          if rp.strategy_of(data) in rp.STRATEGIES else ""),
        *dns_lines(data),
    ]
    return "\n".join(lines)


def dns_lines(data: Mapping[str, Any]) -> list[str]:
    out = []
    for side in rp.DNS_SIDES:
        said = " ".join(part for part in rp.dns_of(data, side) if part)
        out.append(t(f"rt_dns_{side}", value=code(_cut(said)) if said else t("rt_dns_own")))
    out.append(t("rt_fakedns_on") if rp.is_true(data.get(rp.FAKE_DNS)) else t("rt_fakedns_off"))
    hosts = rp.hosts_of(data)
    if hosts:
        out.append(t("rt_hosts", value=code(_cut(", ".join(f"{k} = {v}" for k, v in hosts.items())))))
    return out


def problems_lines(problems: Sequence[Problem]) -> list[str]:
    shown = [t("tpl_doc_problem", line=p.line, text=h(service_error_text(p.error))) if p.line is not None
             else t("tpl_doc_problem_whole", text=h(service_error_text(p.error))) for p in problems[:ENTRIES_SHOWN]]
    if len(problems) > ENTRIES_SHOWN:
        shown.append(t("aio_list_more", count=len(problems) - ENTRIES_SHOWN))
    return shown


def _updated(data: Mapping[str, Any]) -> str | None:
    raw = str(data.get(rp.LAST_UPDATED) or "")
    if not raw.isascii() or not raw.isdigit() or len(raw) > 11:
        return None
    return when(datetime.fromtimestamp(int(raw), timezone.utc))


def card_text(
    data: Mapping[str, Any], row: RoutingRow | None, *, on: bool, changed: bool, problems: Sequence[Problem], note: str = "",
) -> str:
    """A profile, saved (*row*) or new, with the changes that are not saved yet."""
    blocks = [t("rt_card_title", name=h(str(data.get(rp.NAME) or t("rt_nothing"))))]
    if note:
        blocks.append(note)
    if changed:
        blocks.append(t("rt_card_new") if row is None else t("rt_card_unsaved"))
    if problems:
        blocks.append("\n".join([t("rt_card_problems"), *problems_lines(problems)]))
    if row is not None:
        served = t("rt_card_default") if row.default else t("rt_card_templates", count=row.templates) if row.templates else t("rt_card_unused")
        blocks.append(served if on else f"{served} {t('rt_card_off')}")
    blocks.append(rules_text(data))
    size = len(rp.happ_value(data))
    tail = [t("rt_card_size", size=size, max=rp.HEADER_MAX)]
    updated = _updated(data)
    if updated is not None:
        tail.append(t("rt_card_updated", when=h(updated)))
    unknown = rp.unknown_fields(data)
    if unknown:
        tail.append(t("rt_card_unknown", fields=code(_cut(", ".join(unknown)))))
    if row is not None and row.profile.v2raytun:
        tail.append(t("rt_card_v2_own"))
    return "\n\n".join([*blocks, "\n".join(tail)])


def menu_text(overview: RoutingOverview) -> str:
    settings = overview.settings
    default = overview.default
    lines = [t("rt_menu_title"), "", t("rt_menu_intro"), ""]
    if settings.on:
        lines.append(t("rt_menu_on", name=h(default.name) if default is not None else t("rt_nothing"), served=overview.served))
        if overview.without:
            lines.append(t("rt_menu_without", count=overview.without))
    else:
        lines.append(t("rt_menu_off"))
    lines.append(t("rt_menu_v2_on") if settings.v2raytun else t("rt_menu_v2_off"))
    for row in overview.rows:
        who = t("rt_row_default") if row.default else t("rt_row_templates", count=row.templates) if row.templates else t("rt_row_unused")
        lines.append(t("rt_row", name=h(row.profile.name), who=who))
    return "\n".join(lines)


def _said(text: str) -> str:
    return code(_cut(text)) if text else t("tpl_doc_nothing")


def change_lines(changes: Sequence[Change]) -> list[str]:
    lines = []
    for change in changes[:_CHANGES_SHOWN]:
        if change.what == "field":
            lines.append(t("tpl_doc_diff_field", name=h(field_word(change.name)), old=_said(change.old), new=_said(change.new)))
        elif change.what == "added":
            lines.append(t("tpl_doc_diff_added", name=h(way_word(change.name)), new=entry_text(change.new)))
        elif change.what == "removed":
            lines.append(t("tpl_doc_diff_removed", name=h(way_word(change.name)), old=entry_text(change.old)))
        elif change.what == "order":
            lines.append(t("rt_diff_order", way=h(way_word(change.name))))
        else:
            lines.append(t("rt_diff_other", name=code(_cut(change.name))))
    if len(changes) > _CHANGES_SHOWN:
        lines.append(t("aio_list_more", count=len(changes) - _CHANGES_SHOWN))
    return lines


def template_line(template: BundleTemplate, overview: RoutingOverview) -> str:
    """What a template's subscriptions get, for the choice screen."""
    names = {row.profile.id: row.profile.name for row in overview.rows}
    routing = template.routing
    if routing.none:
        what = t("rt_tpl_none")
    elif routing.profile in names:
        what = h(names[routing.profile])
    else:
        what = t("rt_tpl_default", name=h(overview.default.name) if overview.default is not None else t("rt_nothing"))
    return t("rt_tpl_line", what=what) + ("" if overview.settings.on else f" {t('rt_tpl_off')}")


def template_choice_text(template: BundleTemplate, overview: RoutingOverview) -> str:
    return "\n\n".join([t("rt_tpl_title", name=h(template_title(template))), template_line(template, overview), t("rt_tpl_help")])
