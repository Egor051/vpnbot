"""Texts and keyboards of «🌐 Смена домена» (bot/handlers/admin_domain.py, docs/domain-change.md)."""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from i18n import t
from services.domain_change import SHOW_DAYS, WARN_DAYS, Counter, DomainOverview, grace_days
from services.service_text import say
from utils.formatting import code, h


def _row(text: str, data: str) -> list[InlineKeyboardButton]:
    return [InlineKeyboardButton(text=text, callback_data=data)]


def _when(value: object) -> str:
    text = str(value or "")
    return text[:16].replace("T", " ") + " UTC" if len(text) >= 16 else text or "—"


def counter_lines(counter: Counter, old: str, new: str) -> list[str]:
    """The migration counter: one line per day, then what it cannot see."""
    lines = [t("dom_counter_title", days=SHOW_DAYS, old=code(old), new=code(new))]
    if not counter.days:
        lines.append(t("dom_counter_empty"))
    for day in counter.days:
        lines.append(t("dom_counter_day", day=h(day.day), xo=day.xhttp_old, xn=day.xhttp_new, so=day.subs_old,
                       sn=day.subs_new))
    lines.append(t("dom_counter_keys", keys=counter.keys_old, owners=counter.owners_old))
    lines.append(t("dom_counter_blind"))
    if counter.loglevel and counter.loglevel.lower() not in ("info", "debug"):
        lines.append(t("dom_counter_loglevel", level=code(counter.loglevel)))
    if counter.stats_error:
        lines.append(t("dom_counter_no_stats", error=h(say(counter.stats_error))))
    return lines


def screen_text(overview: DomainOverview, notice: str | None = None) -> str:
    lines = [t("dom_title")]
    if notice:
        lines += ["", notice]
    lines.append("")
    if overview.cert_names:
        lines.append(t("dom_cert_line", names=code(", ".join(overview.cert_names))))
    else:
        lines.append(t("dom_cert_none", error=h(say(overview.cert_error or "—"))))
    lines.append(t("dom_sni_line", xray=code(overview.xray_sni or "—"), hy2=code(overview.hysteria2_sni or "—")))
    state = overview.state
    if state is None:
        lines += ["", t("dom_no_grace")]
        if overview.last:
            lines.append(t("dom_last_done", old=code(str(overview.last.get("old"))), new=code(str(overview.last.get("new"))),
                           when=_when(overview.last.get("at"))))
    else:
        old, new = str(state["old"]), str(state["new"])
        lines += ["", t("dom_grace_line", old=code(old), new=code(new), since=_when(state.get("since")),
                        days=grace_days(state) or 0)]
        if overview.counter is not None:
            lines += ["", *counter_lines(overview.counter, old, new)]
    if overview.active is not None:
        lines.append("")
        lines.append(t("wizard_active_line", id=overview.active.id, mode=h(t(f"wizard_mode_{overview.active.mode}"))))
    return "\n".join(lines)


def screen_keyboard(overview: DomainOverview) -> InlineKeyboardMarkup:
    rows = []
    if overview.state is None:
        rows.append(_row(t("btn_dom_add"), "dom:new"))
    else:
        counter = overview.counter
        if counter is not None and counter.keys_old:
            rows.append(_row(t("btn_dom_notify", owners=counter.owners_old), "dom:notify"))
        rows.append(_row(t("btn_dom_finish"), "dom:finish"))
    rows.append(_row(t("btn_cert_refresh"), "dom:menu"))
    rows.append(_row(t("btn_cert_back"), "wiz:menu"))
    return InlineKeyboardMarkup(inline_keyboard=rows)


def new_domain_prompt(overview: DomainOverview) -> str:
    return t("dom_ask_new", old=code(overview.old or "—"))


def cancel_keyboard(back: str = "dom:menu") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[_row(t("btn_cert_cancel"), back)])


def finish_confirm_text(overview: DomainOverview) -> str:
    """The separate confirmation of «Завершить»: who still comes with the old name."""
    state = overview.state or {}
    old, new = str(state.get("old") or "—"), str(state.get("new") or "—")
    lines = [t("dom_finish_title", old=code(old), new=code(new)), ""]
    counter = overview.counter
    if counter is not None:
        total = counter.totals(WARN_DAYS)
        lines.append(t("dom_finish_counts", days=WARN_DAYS, xo=total.xhttp_old, so=total.subs_old, keys=counter.keys_old,
                       owners=counter.owners_old))
        if total.xhttp_old or total.subs_old or counter.keys_old:
            lines.append(t("dom_finish_warn_users"))
        lines.append(t("dom_counter_blind"))
    lines += ["", t("dom_finish_what", old=code(old), new=code(new))]
    return "\n".join(lines)


def finish_confirm_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        _row(t("btn_dom_finish_go"), "dom:finish:go"),
        _row(t("btn_cert_cancel"), "dom:menu"),
    ])


def notify_confirm_text(owners: int, keys: int) -> str:
    return t("dom_notify_confirm", owners=owners, keys=keys)


def notify_confirm_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        _row(t("btn_dom_notify_go"), "dom:notify:go"),
        _row(t("btn_cert_cancel"), "dom:menu"),
    ])
