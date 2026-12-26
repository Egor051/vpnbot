"""«📦 Пакеты»: the packages one by one, the plans and the labels — texts and keyboards (docs/packages.md).

Every package says its label, its versions and what its update means for the host
(services/package_labels.py). A plan says what goes in, what comes along unasked and what stays
out and why; its button is what starts the upgrade.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from i18n import t
from models.dto import Relay
from services.package_labels import ICONS, MAX_OWN, RISKS, Package, consequence
from services.packages import HostPackages, UpgradePlan
from services.service_text import DETAILS_OPEN, packages_unfinished, say
from utils.formatting import h

# A page of packages: by its length (Telegram's 4096 for the whole message), and not endless.
PAGE_CHARS = 2300
PAGE_ITEMS = 12
CONSEQUENCE_CHARS = 180
SHOWN_NAMES = 12
# Their buttons, two in a row.
SCOPE_ROWS = (("all", "nored"), ("green", "security"))


def _row(text: str, data: str) -> list[InlineKeyboardButton]:
    return [InlineKeyboardButton(text=text, callback_data=data)]


def names_text(names: Sequence[str]) -> str:
    shown = ", ".join(h(n) for n in names[:SHOWN_NAMES])
    return shown + (t("packages_more", n=len(names) - SHOWN_NAMES) if len(names) > SHOWN_NAMES else "")


def risks_text(risks: Mapping[str, int]) -> str:
    """«🔴 3 · 🟡 2 · 🟢 10»."""
    return " · ".join(f"{ICONS[risk]} {risks.get(risk, 0)}" for risk in reversed(RISKS))


def package_text(package: Package) -> str:
    """One package: the label, the name, the versions, what to expect."""
    old = h(package.old) if package.old else t("packages_new")
    line = f"{package.icon} <b>{h(package.name)}</b> {old} → {h(package.new)}"
    if package.security:
        line += " · 🔒"
    said = consequence(package).split(DETAILS_OPEN)[0]
    if not said:
        return line
    return f"{line}\n    <i>{h(said if len(said) <= CONSEQUENCE_CHARS else said[:CONSEQUENCE_CHARS].rstrip() + '…')}</i>"


def pages(packages: Sequence[Package]) -> list[list[str]]:
    """The packages' texts by pages; at least one page."""
    out: list[list[str]] = [[]]
    size = 0
    for package in packages:
        text = package_text(package)
        if out[-1] and (size + len(text) > PAGE_CHARS or len(out[-1]) >= PAGE_ITEMS):
            out.append([])
            size = 0
        out[-1].append(text)
        size += len(text) + 1
    return out


def page_row(target: str, page: int, count: int) -> list[InlineKeyboardButton]:
    """«◀️ 2/5 ▶️» (none for a single page)."""
    if count < 2:
        return []
    return [InlineKeyboardButton(text="◀️", callback_data=f"pkg:h:{target}:{(page - 1) % count}"),
            InlineKeyboardButton(text=f"{page + 1}/{count}", callback_data=f"pkg:h:{target}:{page}"),
            InlineKeyboardButton(text="▶️", callback_data=f"pkg:h:{target}:{(page + 1) % count}")]


def scope_rows(prefix: str, *, by_label: bool = True, selected: Mapping[str, int] | None = None) -> list[list[InlineKeyboardButton]]:
    """The four sets, with how many packages each has when it is known; a host whose agent does
    not know the labels has two. *prefix*: the callback before the scope."""
    counts = selected or {}

    def button(scope: str) -> InlineKeyboardButton:
        n = f" ({counts[scope]})" if scope in counts else ""
        return InlineKeyboardButton(text=t(f"btn_packages_{scope}") + n, callback_data=f"{prefix}{scope}")

    if not by_label:
        return [[button("all"), button("security")]]
    return [[button(scope) for scope in row] for row in SCOPE_ROWS]


# ── the plans ────────────────────────────────────────────────────────────────
def plan_text(plan: UpgradePlan, checked: str) -> str:
    """What the upgrade of one relay installs. *checked*: when its lists were read, in words."""
    lines = [t("packages_plan_title", name=h(plan.relay), scope=t(f"packages_scope_{plan.scope}")), ""]
    if plan.checked_at:
        lines.append(t("packages_checked", when=checked))
    if not plan.labelled:
        lines.append(t("packages_plan_unlabelled"))
    if not plan.count:
        lines.append(t("packages_plan_empty"))
    else:
        lines.append(t("packages_plan_count", n=plan.count) + (f" — {risks_text(plan.risks)}" if plan.labelled else ""))
        shown = pages(plan.packages)[0]
        lines += ["", *shown]
        if plan.count > len(shown):
            lines.append(t("packages_plan_more", n=plan.count - len(shown)))
        lines.append("")
    if plan.pulled:
        lines.append(t("packages_plan_pulled", names=names_text(plan.pulled)))
    if plan.left:
        lines.append(t("packages_plan_left", names=names_text(plan.left), because=names_text(plan.because) or t("packages_plan_others")))
    if plan.rest:
        lines.append(t("packages_plan_rest", n=plan.rest))
    lines += [t("packages_plan_block", why=h(say(why).split(DETAILS_OPEN)[0])) for why in plan.blocks[:5]]
    return "\n".join(lines).rstrip()


def plan_keyboard(plan: UpgradePlan) -> InlineKeyboardMarkup:
    rows = []
    if plan.count and not plan.blocks:
        rows.append(_row(t("btn_packages_install"), f"pkg:ok:{plan.relay_id}:{plan.scope}"))
    elif packages_unfinished(*plan.blocks):
        rows.append(_row(t("btn_packages_repair"), f"pkg:fix:{plan.relay_id}:{plan.scope}"))
    rows.append(_row(t("btn_packages_open_host", name=plan.relay), f"pkg:h:{plan.relay_id}"))
    rows.append(_row(t("btn_packages_back"), "pkg:menu"))
    return InlineKeyboardMarkup(inline_keyboard=rows)


def relays_plan_text(order: Sequence[tuple[Relay, HostPackages | None, bool]], scope: str) -> str:
    """Every relay in the order it goes, main after them all."""
    lines = [t("packages_plan_title", name=t("packages_plan_all_relays"), scope=t(f"packages_scope_{scope}")), "",
             t("packages_plan_order")]
    for number, (relay, host, carrying) in enumerate(order, 1):
        if host is None:
            what = t("packages_plan_no_data")
        elif host.labelled:
            what = risks_text(host.risks)
        else:
            what = t("packages_plan_total", n=host.total)
        lines.append(f"{number}. <b>{h(relay.name)}</b> — {what}" + (f" · {t('packages_plan_carries')}" if carrying else ""))
    lines += [t("packages_plan_main_last", n=len(order) + 1), "", t("packages_plan_traffic")]
    if scope in ("nored", "green") and any(host is None or not host.labelled for _, host, _ in order):
        lines.append(t("packages_plan_old_agents"))
    return "\n".join(lines)


def relays_plan_keyboard(scope: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[_row(t("btn_packages_install"), f"pkg:allok:{scope}"),
                                                 _row(t("btn_packages_back"), "pkg:menu")])


def relays_first(names: Sequence[str], scope: str) -> tuple[str, InlineKeyboardMarkup]:
    """main is asked for while relays still wait for 🔴 packages: it goes last."""
    text = t("packages_relays_first", names=", ".join(h(n) for n in names))
    return text, InlineKeyboardMarkup(inline_keyboard=[
        _row(t("btn_packages_relays_first"), f"pkg:all:{scope}"), _row(t("btn_packages_main_anyway"), f"pkg:now:main:{scope}"),
        _row(t("btn_packages_back"), "pkg:menu")])


# ── the admin's labels ───────────────────────────────────────────────────────
def labels_text(labels: Mapping[str, str], notice: str | None = None) -> str:
    lines = [t("packages_labels_title"), "", t("packages_labels_legend"), ""]
    lines.append(t("packages_labels_own", n=len(labels), limit=MAX_OWN) if labels else t("packages_labels_none"))
    lines += [f"{ICONS[risk]} {h(name)}" for name, risk in sorted(labels.items())]
    if notice:
        lines += ["", notice]
    return "\n".join(lines)


def labels_keyboard(labels: Mapping[str, str]) -> InlineKeyboardMarkup:
    rows = [_row(f"{ICONS[risk]} {name}", f"pkg:l:{name}") for name, risk in sorted(labels.items())]
    return InlineKeyboardMarkup(inline_keyboard=[_row(t("btn_packages_label_add"), "pkg:lab:new"), *rows,
                                                 _row(t("btn_packages_back"), "pkg:menu")])


def label_text(name: str, own: str | None, found: Package | None) -> str:
    """One package: what the rules say of it (when a check has it), what the admin said."""
    lines = [t("packages_label_title", name=h(name)), ""]
    if found is not None and found.rule:
        lines.append(t("packages_label_rule", icon=ICONS[found.rule]))
        if found.risk:
            lines.append(t("packages_label_why", why=h(consequence(found).split(DETAILS_OPEN)[0])))
    else:
        lines.append(t("packages_label_not_seen"))
    lines.append(t("packages_label_yours", icon=ICONS[own]) if own else t("packages_label_no_own"))
    lines += ["", t("packages_label_hint")]
    return "\n".join(lines)


def label_keyboard(name: str, own: str | None) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(text=ICONS[risk] + (" ✓" if own == risk else ""), callback_data=f"pkg:ls:{risk[0]}:{name}")
             for risk in reversed(RISKS)]]
    if own:
        rows.append(_row(t("btn_packages_label_rules"), f"pkg:ls:0:{name}"))
    rows.append(_row(t("btn_packages_labels_back"), "pkg:lab"))
    return InlineKeyboardMarkup(inline_keyboard=rows)


def label_ask_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[_row(t("btn_packages_labels_back"), "pkg:lab")])


