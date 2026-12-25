"""«📦 Пакеты»: what the bot says by itself (services/packages_notices.py) and «🔔 Уведомления», the
level it is said at — texts and keyboards.

  pkg:ntf            the four levels and what each one tells
  pkg:ntf:<level>    choose one (no TOTP: it installs nothing and opens nothing; audited)

Under every notice: what can be done about it, then «✅ Понял» and «🔔 Настроить».
"""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot import packages_security_views as security_views
from bot.notice_buttons import dismiss_button
from bot.packages_plan_views import package_text, risks_text, scope_rows
from bot.packages_views import blocked_text, reasons_text, report_keyboard, report_text, skip_reasons, window_text
from bot.wizard_views import items_block
from i18n import t
from services.package_security import BOT
from services.packages import ALL_SCOPES, PackagesSettings
from services.packages_notices import DIGEST_HOUR, LEVELS, DigestHost, PackagesDigest, PackagesEvent, PackagesNotice, Told
from services.service_text import say
from utils.display_time import when, zone_label
from utils.formatting import h

# A notice names at most this many of its 🔴 packages (main's: a relay's summary has only counts).
NOTICE_RED = 6
# The daily message tells this many events of one server.
DIGEST_EVENTS = 5


def _row(text: str, data: str) -> list[InlineKeyboardButton]:
    return [InlineKeyboardButton(text=text, callback_data=data)]


def _target(relay_id: int | None) -> str:
    return "main" if relay_id is None else str(relay_id)


# ── the texts ────────────────────────────────────────────────────────────────
def notice_text(told: Told) -> str:
    if isinstance(told, PackagesDigest):
        return _digest_text(told)
    if isinstance(told, PackagesEvent):
        late = [t("packages_notice_late", when=when(told.at))] if told.late else []
        return "\n\n".join([_event_text(told), *late])
    return _state_text(told)


def _state_text(notice: PackagesNotice) -> str:
    host = notice.host
    name = h(host.host)
    if notice.kind == "security_due":
        return security_views.due_notice(host)
    if notice.kind == "security_back":
        return security_views.back_notice(host)
    if notice.kind == "reboot_skipped":
        return t("packages_notice_reboot_skipped", name=name, when=when(host.reboot_skip_at), reasons=skip_reasons(host))
    if notice.kind == "reboot_blocked":
        return t("packages_notice_reboot_blocked", name=name, blocked=blocked_text(host))
    if notice.kind == "reboot":
        return "\n".join([t("packages_notice_reboot", name=name, reasons=reasons_text(host.reboot_reasons)),
                          t("packages_notice_reboot_main") if host.relay_id is None else t("packages_notice_reboot_relay")])
    lines = [t("packages_notice_risks", name=name, risks=risks_text(host.risks), security=host.security_total) if host.labelled
             else t("packages_notice_updates", name=name, security=host.security_total, kernel=host.kernel, other=host.other)]
    lines += [package_text(p) for p in host.packages if p.risk == "red"][:NOTICE_RED]
    if host.unattended:
        lines.append(t("packages_notice_uu"))
    elif notice.settings.security.owner == BOT:
        lines += security_views.updates_lines(host, notice.settings)
    elif notice.settings.mode == "auto_security" and host.security_total:
        lines.append(t("packages_notice_auto", window=window_text(notice.settings)))
    return "\n".join(lines)


def _event_text(event: PackagesEvent) -> str:
    if event.report is not None:
        return report_text(event.report)
    name = h(event.name)
    if event.main is None:
        return t("packages_notice_security_moved", name=name, who=security_views.owner_name(event.owner))
    run, snap = event.main
    changes_owner = run.params.get("owner", "none") != "none"
    if event.kind == "security_moved":
        lines = [t("packages_notice_owner_main", name=name, who=security_views.owner_name(event.owner))]
    elif event.kind == "installed":
        lines = [t("packages_notice_installed", name=name, n=event.count)]
    elif event.kind == "warnings":
        lines = [t("packages_notice_warnings", name=name)]
    else:
        lines = [t("packages_notice_owner_failed" if changes_owner else "packages_notice_failed", name=name)]
    lines += [h(say(note)) for note in snap.notes]
    if snap.deviations:
        lines += ["", items_block(snap.deviations)]
    return "\n".join(lines)


def _digest_event(event: PackagesEvent) -> str:
    if event.kind == "security_moved":
        return t("packages_digest_owner", who=security_views.owner_name(event.owner))
    if event.kind == "warnings":
        return t("packages_digest_warnings", n=event.count)
    return t("packages_digest_installed", n=event.count, when=when(event.at))


def _digest_host(one: DigestHost) -> str:
    lines = [f"<b>{h(one.name)}</b>"]
    lines += ["• " + _digest_event(event) for event in one.events[-DIGEST_EVENTS:]]
    host = one.host
    if host is not None and one.updates:
        lines.append("• " + (t("packages_digest_risks", risks=risks_text(host.risks), security=host.security_total) if host.labelled
                             else t("packages_digest_updates", n=host.total, security=host.security_total)))
    if host is not None and one.reboot:
        lines.append("• " + t("packages_digest_reboot", reasons=reasons_text(host.reboot_reasons)))
    return "\n".join(lines)


def _digest_text(digest: PackagesDigest) -> str:
    lines = [t("packages_digest_title"), *(_digest_host(one) for one in digest.hosts)]
    if digest.same:
        lines.append(t("packages_digest_same", names=", ".join(h(name) for name in digest.same)))
    return "\n\n".join(lines)


# ── the buttons ──────────────────────────────────────────────────────────────
def notice_keyboard(told: Told) -> InlineKeyboardMarkup:
    if isinstance(told, PackagesDigest):
        rows = [_row(t("btn_packages_open"), "pkg:menu")]
    elif isinstance(told, PackagesEvent):
        rows = _event_rows(told)
    else:
        rows = _state_rows(told)
    return InlineKeyboardMarkup(inline_keyboard=[
        *rows, [dismiss_button(), InlineKeyboardButton(text=t("btn_packages_notices_tune"), callback_data="pkg:ntf")]])


def _state_rows(notice: PackagesNotice) -> list[list[InlineKeyboardButton]]:
    host = notice.host
    target = _target(host.relay_id)
    rows = []
    if notice.kind == "reboot_skipped":
        rows.append(_row(t("btn_packages_repair"), f"pkg:fix:{target}:{host.repair_scope}"))
    elif notice.kind == "reboot" and host.relay_id is None:
        rows.append(_row(t("btn_packages_reboot"), "wiz:start:reboot"))
    elif notice.kind == "updates":
        rows += scope_rows(f"pkg:go:{target}:", by_label=host.labelled, selected=host.selected)
    elif notice.kind in ("security_due", "security_back"):
        if notice.kind == "security_due":
            rows.append(_row(t("btn_packages_security"), f"pkg:go:{target}:security"))
        return [*rows, _row(t("btn_packages_security_open"), "pkg:sec")]
    return [*rows, _row(t("btn_packages_open"), f"pkg:h:{target}")]


def _event_rows(event: PackagesEvent) -> list[list[InlineKeyboardButton]]:
    if event.report is not None:
        markup = report_keyboard(event.report)
        return list(markup.inline_keyboard) if markup is not None else []
    if event.main is None or event.kind == "security_moved":
        return [_row(t("btn_packages_security_open"), "pkg:sec")]
    run, _snap = event.main
    rows = []
    if event.kind == "failed" and run.phase == "execute" and run.params.get("owner", "none") == "none":
        scope = run.params.get("scope")
        rows.append(_row(t("btn_packages_repair"), f"pkg:fix:main:{scope if scope in ALL_SCOPES else 'security'}"))
    return [*rows, _row(t("btn_wizard_log"), f"wiz:log:{run.id}"), _row(t("btn_packages_open"), "pkg:h:main")]


# ── «🔔 Уведомления» ─────────────────────────────────────────────────────────
def level_name(level: str) -> str:
    """«❗ Только важное»."""
    return t(f"packages_notices_{level}")


def levels_text(settings: PackagesSettings) -> str:
    lines = [t("packages_notices_title"), "", t("packages_notices_intro"), ""]
    lines += [f"<b>{level_name(level)}</b> — " + t(f"packages_notices_about_{level}", time=f"{DIGEST_HOUR:02d}:00 {zone_label()}")
              for level in LEVELS]
    lines += ["", t("packages_notices_now", level=level_name(settings.notices))]
    if settings.notices == "off" and settings.security.owner == BOT:
        lines.append(t("packages_notices_off_bot"))
    return "\n".join(lines)


def levels_keyboard(settings: PackagesSettings) -> InlineKeyboardMarkup:
    rows = [_row(("✅ " if level == settings.notices else "") + level_name(level), f"pkg:ntf:{level}") for level in LEVELS]
    return InlineKeyboardMarkup(inline_keyboard=[*rows, _row(t("btn_packages_back"), "pkg:menu")])

