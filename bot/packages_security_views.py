"""«🔒 Кто ставит security»: Ubuntu or the bot — texts and keyboards (services/package_security.py,
docs/packages.md#who-installs-the-security-updates).

  pkg:sec                     who installs, host by host, and what the bot installs without asking
  pkg:sec:bot|ubuntu          what a change means; nothing is changed yet
  pkg:secok:bot|ubuntu:<at>   the change itself (TOTP); *at*: the choice the plan was shown for —
                              an old button only opens the plan as it is now
  pkg:seca:all|nored|green    what the bot installs without asking (TOTP)
"""

from __future__ import annotations

from collections.abc import Sequence

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot import nav
from i18n import t
from services.package_security import BOT, UBUNTU, HostSecurity, HostState, SecurityChoice, host_state_text
from services.packages import HostPackages, PackagesNotice, PackagesSettings
from services.service_text import say
from utils.display_time import clock_range, when
from utils.formatting import h

AUTO_ICONS = {"green": "🟢", "nored": "🟢 🟡", "all": "🟢 🟡 🔴"}


def _row(text: str, data: str) -> list[InlineKeyboardButton]:
    return [InlineKeyboardButton(text=text, callback_data=data)]


def owner_name(owner: str) -> str:
    return t(f"packages_security_owner_{owner}")


def window_text(settings: PackagesSettings) -> str:
    """The maintenance window in the display zone, with UTC beside it."""
    return clock_range(settings.window_start * 60, settings.window_hours * 60)


def _due_text(facts: HostSecurity | None) -> str:
    return t("packages_security_due", when=when(facts.due_at)) if facts is not None and facts.owner == BOT and facts.due_at else ""


def _why_text(facts: HostSecurity) -> str:
    if facts.why == "blind":
        return t("packages_security_why_blind")
    return t("packages_security_why_waiting", names=", ".join(h(n) for n in facts.names) or "—")


def security_text(settings: PackagesSettings, hosts: Sequence[HostState], notice: str = "") -> str:
    choice = settings.security
    lines = [t("packages_security_title"), ""]
    if choice.owner == BOT:
        lines += [t("packages_security_now_bot", window=window_text(settings)), t(f"packages_security_auto_{choice.auto}")]
    else:
        lines.append(t("packages_security_now_ubuntu"))
    lines += ["", t("packages_security_hosts")]
    for host in hosts:
        lines.append("• " + h(host_state_text(host)))
        if host.state == "failed" and host.error:
            lines.append("    " + h(say(host.error)))
        if due := _due_text(host.facts):
            lines.append("    " + due)
    if choice.owner == BOT:
        lines += ["", t("packages_security_guard")]
    if notice:
        lines += ["", notice]
    return "\n".join(lines)


def security_keyboard(choice: SecurityChoice, hosts: Sequence[HostState]) -> InlineKeyboardMarkup:
    rows = []
    if choice.owner == BOT:
        rows.append([InlineKeyboardButton(text=("✅ " if auto == choice.auto else "") + icons, callback_data=f"pkg:seca:{auto}")
                     for auto, icons in AUTO_ICONS.items()])
        if any(host.state in ("restored", "failed", "beaten") for host in hosts):
            rows.append(_row(t("btn_packages_security_again"), "pkg:sec:bot"))
        rows.append(_row(t("btn_packages_security_ubuntu"), "pkg:sec:ubuntu"))
    else:
        rows.append(_row(t("btn_packages_security_bot"), "pkg:sec:bot"))
        if any(host.facts is not None and host.facts.owner == BOT for host in hosts):
            # A bot restored from a backup made before the choice, or a host that is still to be told.
            rows.append(_row(t("btn_packages_security_ubuntu"), "pkg:sec:ubuntu"))
    rows.append(_row(t("btn_packages_window"), nav.enter(nav.SECURITY, "pkg:win")))
    rows.append(_row(t("btn_packages_back"), "pkg:menu"))
    return InlineKeyboardMarkup(inline_keyboard=rows)


def plan_text(owner: str, settings: PackagesSettings, hosts: Sequence[HostState], mode: str) -> str:
    """What giving the updates to *owner* changes. *mode*: the packages mode it leaves, in words."""
    lines = [t(f"packages_security_plan_{owner}"), ""]
    if owner == BOT:
        lines += [t("packages_security_plan_bot_file"),
                  t("packages_security_plan_bot_window", window=window_text(settings)),
                  "• " + t(f"packages_security_auto_{settings.security.auto}"),
                  t("packages_security_plan_bot_mode", mode=mode)]
    else:
        lines += [t("packages_security_plan_ubuntu_file"), t("packages_security_plan_ubuntu_mode", mode=mode)]
    old = [host.name for host in hosts if host.state == "outdated"] if owner == BOT else []
    lines += ["", t("packages_security_plan_hosts", names=", ".join(h(host.name) for host in hosts if host.name not in old))]
    if len(hosts) > 1:
        lines.append(t("packages_security_plan_unreachable"))
    if old:
        lines.append(t("packages_security_plan_old", names=", ".join(h(n) for n in old)))
    if owner == BOT:
        lines += ["", t("packages_security_guard")]
    return "\n".join(lines)


def plan_keyboard(owner: str, at: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        _row(t(f"btn_packages_security_confirm_{owner}"), f"pkg:secok:{owner}:{at}"), _row(t("btn_cancel"), "pkg:sec")])


# ── on the other screens ─────────────────────────────────────────────────────
def host_lines(host: HostPackages) -> list[str]:
    """Who installs the host's security updates, on its own screen — when it is not simply Ubuntu."""
    facts = host.guard
    if facts is None:
        return []
    if facts.owner == BOT:
        lines = [t("packages_security_host_bot")]
        if due := _due_text(facts):
            lines.append(due)
        return lines
    return [t("packages_security_host_back", when=when(facts.restored_at), why=_why_text(facts))] if facts.restored_at else []


def updates_lines(host: HostPackages, settings: PackagesSettings) -> list[str]:
    """Under a new set of updates, while the bot installs the security ones: what it does itself in
    the window, and what it leaves to the admin."""
    alone = host.security_waits(settings.security.scope)
    rest = host.security_total - alone
    lines = [t("packages_notice_security_alone", n=alone, window=window_text(settings))] if alone else []
    if rest > 0:
        lines.append(t("packages_notice_security_rest", n=rest))
    return lines


def notice_text(notice: PackagesNotice) -> str:
    """``security_back``, ``security_due``, ``security_moved``."""
    host, name = notice.host, h(notice.host.host)
    if notice.kind == "security_moved":
        return t("packages_notice_security_moved", name=name, who=owner_name(notice.settings.security.owner))
    facts = host.guard or HostSecurity(UBUNTU)
    if notice.kind == "security_due":
        return t("packages_notice_security_due", name=name, when=when(facts.due_at), n=host.security_total)
    return t("packages_notice_security_back", name=name, when=when(facts.restored_at), why=_why_text(facts))
