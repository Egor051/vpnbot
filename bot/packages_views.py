"""«📦 Пакеты» — the texts and keyboards (docs/packages.md; services/packages.py).

  pkg:menu              every host's last check, the setting, the buttons for all relays
  pkg:h:main|<id>       one host: the packages by class, broken sources, unattended-upgrades,
                        reboot-required (main: «🔁 Безопасный ребут»)
  pkg:go:main|<id>:<scope>  the upgrade (TOTP): main — the wizard's plan; a relay — started
  pkg:all:<scope>       every relay, one at a time (TOTP)
  pkg:chk:<id>          a fresh check on a relay
  pkg:mode / pkg:win / pkg:winh  the setting (TOTP)
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from i18n import t
from models.dto import Relay
from services.packages import HostPackages, PackagesNotice, PackagesSettings, RelayRunReport, reason_text
from services.service_text import say, say_code, say_sentence, service_text
from utils.formatting import h

WINDOW_STARTS = (0, 1, 2, 3, 4, 5, 21, 22, 23)
SHOWN_NAMES = 15


def _mapping(value: object) -> Mapping[str, Any]:
    """*value* when it is a mapping, else an empty one (a status read from another host)."""
    return value if isinstance(value, Mapping) else {}


def _row(text: str, data: str) -> list[InlineKeyboardButton]:
    return [InlineKeyboardButton(text=text, callback_data=data)]


def _when(ts: int | None) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%d %H:%M UTC") if ts else "—"


def mode_label(mode: str) -> str:
    return t(f"packages_mode_{mode}")


def reasons_text(reasons: Sequence[str]) -> str:
    return ", ".join(reason_text(r) for r in reasons) or reason_text("other")


def host_line(host: HostPackages) -> str:
    name = h(host.host)
    if not host.ok:
        return t("packages_host_error", name=name, error=h(say(host.error or "?")))
    if host.total == 0:
        line = t("packages_host_ok", name=name)
    else:
        line = t("packages_host_line", name=name, security=host.security_total, kernel=host.kernel, other=host.other)
    extras = []
    if host.broken_count:
        extras.append(t("packages_broken_count", n=host.broken_count))
    if host.unattended:
        extras.append(t("packages_uu_short"))
    if host.reboot_required:
        extras.append(t("packages_reboot_short"))
    return line + (" · " + " · ".join(extras) if extras else "")


def packages_text(main: HostPackages | None, relays: Sequence[tuple[Relay, HostPackages | None]],
                  settings: PackagesSettings, notice: str | None = None) -> str:
    lines = [t("packages_title"), ""]
    lines.append(host_line(main) if main is not None else t("packages_host_none", name="main"))
    for relay, host in relays:
        lines.append(host_line(host) if host is not None else t("packages_host_none", name=h(relay.name)))
    lines += ["", t("packages_settings_line", mode=mode_label(settings.mode), window=settings.window_text), "",
              t("packages_hint")]
    if notice:
        lines += ["", notice]
    return "\n".join(lines)


def packages_keyboard(main: HostPackages | None, relays: Sequence[tuple[Relay, HostPackages | None]],
                      settings: PackagesSettings) -> InlineKeyboardMarkup:
    rows = [_row(t("btn_packages_host", name="main"), "pkg:h:main")]
    rows += [_row(t("btn_packages_host", name=relay.name), f"pkg:h:{relay.id}") for relay, _ in relays]
    if relays:
        rows.append(_row(t("btn_packages_relays_security"), "pkg:all:security"))
        rows.append(_row(t("btn_packages_relays_all"), "pkg:all:all"))
    rows.append(_row(t("btn_packages_mode", mode=mode_label(settings.mode)), "pkg:mode"))
    rows.append([
        InlineKeyboardButton(text=t("btn_packages_window", window=f"{settings.window_start:02d}:00"), callback_data="pkg:win"),
        InlineKeyboardButton(text=t("btn_packages_window_hours", hours=settings.window_hours), callback_data="pkg:winh"),
    ])
    rows.append(_row(t("btn_wizard_back"), "wiz:menu"))
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _names(names: Sequence[str], total: int) -> str:
    shown = ", ".join(h(n) for n in names[:SHOWN_NAMES])
    return shown + (t("packages_more", n=total - min(len(names), SHOWN_NAMES)) if total > min(len(names), SHOWN_NAMES) else "")


def host_text(host: HostPackages | None, name: str, notice: str | None = None) -> str:
    lines = [t("packages_host_title", name=h(name)), ""]
    if host is None:
        lines.append(t("packages_host_none", name=h(name)))
    else:
        lines.append(t("packages_checked", when=_when(host.checked_at)))
        if not host.ok:
            lines.append(t("packages_error", error=h(say(host.error or "?"))))
        elif host.total == 0:
            lines.append(t("packages_nothing"))
        else:
            for cls, count in (("security", host.security), ("kernel", host.kernel), ("other", host.other)):
                if not count:
                    continue
                names = host.names.get(cls, ())
                lines.append(t(f"packages_class_{cls}", n=count, names=_names(names, count) if names else "—"))
        for source in host.sources_broken:
            lines.append(t("packages_broken_line", source=h(say(source))))
        if host.broken_count and not host.sources_broken:
            lines.append(t("packages_broken_count_line", n=host.broken_count))
        if host.unattended:
            lines.append(t("packages_uu_on") + (t("packages_uu_last", at=h(host.uu_last_run)) if host.uu_last_run else ""))
            for run in host.uu_recent:
                lines.append("  • " + h(run))
        if host.reboot_required:
            lines.append(t("packages_reboot_line", reasons=reasons_text(host.reboot_reasons)))
        if host.reboot_blocked:
            lines.append(t("packages_reboot_blocked", why=h(say(host.reboot_why) or t("packages_reboot_blocked_dkms"))))
    lines += ["", t("packages_host_hint_main") if name == "main" else t("packages_host_hint_relay")]
    if notice:
        lines += ["", notice]
    return "\n".join(lines)


def host_keyboard(host: HostPackages | None, target: str) -> InlineKeyboardMarkup:
    rows = []
    if target != "main":
        rows.append(_row(t("btn_packages_refresh"), f"pkg:chk:{target}"))
    rows.append(_row(t("btn_packages_security"), f"pkg:go:{target}:security"))
    rows.append(_row(t("btn_packages_all"), f"pkg:go:{target}:all"))
    if target == "main" and host is not None and host.reboot_required:
        rows.append(_row(t("btn_packages_reboot"), "wiz:start:reboot"))
    rows.append(_row(t("btn_packages_back"), "pkg:menu"))
    return InlineKeyboardMarkup(inline_keyboard=rows)


# ── the notices (services/packages.py PackagesNotice) ───────────────────────
def notice_text(notice: PackagesNotice) -> str:
    host = notice.host
    name = h(host.host)
    if notice.kind == "reboot":
        lines = [t("packages_notice_reboot", name=name, reasons=reasons_text(host.reboot_reasons))]
        if host.reboot_blocked:
            lines.append(t("packages_reboot_blocked", why=h(say(host.reboot_why) or t("packages_reboot_blocked_dkms"))))
        lines.append(t("packages_notice_reboot_main") if host.relay_id is None else t("packages_notice_reboot_relay"))
        return "\n".join(lines)
    lines = [t("packages_notice_updates", name=name, security=host.security_total, kernel=host.kernel, other=host.other)]
    if host.unattended:
        lines.append(t("packages_notice_uu"))
    elif notice.settings.mode == "auto_security" and host.security_total:
        lines.append(t("packages_notice_auto", window=notice.settings.window_text))
    return "\n".join(lines)


def notice_keyboard(notice: PackagesNotice) -> InlineKeyboardMarkup:
    host = notice.host
    target = "main" if host.relay_id is None else str(host.relay_id)
    rows = []
    if notice.kind == "reboot":
        if host.relay_id is None:
            rows.append(_row(t("btn_packages_reboot"), "wiz:start:reboot"))
    elif notice.settings.mode in ("confirm", "auto_security"):
        if host.security_total:
            rows.append(_row(t("btn_packages_security"), f"pkg:go:{target}:security"))
        rows.append(_row(t("btn_packages_all"), f"pkg:go:{target}:all"))
    rows.append(_row(t("btn_packages_open"), f"pkg:h:{target}"))
    return InlineKeyboardMarkup(inline_keyboard=rows)


# ── a relay's run (services/packages.py RelayRunReport) ──────────────────────
REFUSAL_KEYS = {
    "dns": "deploy_reason_dns", "egress": "deploy_reason_egress", "busy": "packages_refused_busy",
    "running": "packages_refused_running", "dpkg_lock": "packages_refused_dpkg_lock",
    "dpkg_audit": "packages_refused_dpkg_audit", "disk": "packages_refused_disk", "disk:boot": "packages_refused_disk",
    "relay_agent_outdated": "packages_refused_outdated",
}


def refusal_text(reason: str) -> str:
    key = REFUSAL_KEYS.get(reason)
    return t(key) if key else t("packages_refused_other")


def _num(value: object) -> int:
    """A count from a relay's run.json (another host's file): anything else is 0."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _list(value: object, limit: int = 8) -> str:
    items = [h(str(v)) for v in value[:limit]] if isinstance(value, list) else []
    return ", ".join(items)


def run_lines(run: Mapping[str, Any]) -> list[str]:
    lines = []
    conffiles = _list(run.get("conffiles"))
    if conffiles:
        lines.append(t("packages_run_conffiles", files=conffiles))
    restarts = _mapping(run.get("restarts"))
    if restarts.get("restarted"):
        lines.append(t("packages_run_restarted", units=_list(restarts.get("restarted"))))
    if restarts.get("failed"):
        lines.append(t("packages_run_restart_failed", units=_list(restarts.get("failed"))))
    before = set(run.get("failed_before") or []) if isinstance(run.get("failed_before"), list) else set()
    failed = [u for u in (run.get("failed_units") or []) if isinstance(u, str)]
    if failed:
        new = [u for u in failed if u not in before]
        lines.append(t("packages_run_failed_units", units=", ".join(h(u) for u in failed[:10]),
                       new=", ".join(h(u) for u in new[:10]) or "—"))
    if run.get("system_state"):
        lines.append(t("packages_run_system", state=h(say_code("system_state", run.get("system_state")))))
    reboot = _mapping(run.get("reboot"))
    if reboot.get("required"):
        lines.append(t("packages_run_reboot_relay", reasons=reasons_text([str(r) for r in reboot.get("reasons") or []])))
    kernel = _mapping(run.get("kernel"))
    if kernel.get("reboot_blocked"):
        lines.append(t("packages_reboot_blocked", why=h(say(service_text(kernel, "why")) or t("packages_reboot_blocked_dkms"))))
    return lines


def report_text(report: RelayRunReport) -> str:
    name = h(report.relay)
    scope = t(f"packages_scope_{report.scope}")
    run = report.run
    if report.kind == "progress":
        lines = [t("packages_relay_progress", name=name, scope=scope, step=h(say_code("packages_step", run.get("step") or "starting")),
                   done=_num(run.get("done")), planned=_num(run.get("planned")))]
    elif report.kind == "refused":
        lines = [t("packages_relay_refused", name=name, scope=scope, reason=refusal_text(report.reason)),
                 h(say_sentence(report.error, general=t("say_see_details"))) if report.error else ""]
    elif report.kind == "lost":
        lines = [t("packages_relay_lost", name=name, scope=scope, outcome=h(say_code("packages_outcome", report.outcome)))]
        if report.waiting:
            lines.append(t("packages_relay_waiting"))
        elif report.stopped and report.remaining:
            return "\n".join([*lines, t("packages_relay_stopped", n=report.remaining)])
    else:
        state = run.get("state")
        if state == "ok":
            installed = run.get("installed")
            lines = [t("packages_relay_done_ok", name=name, scope=scope, n=len(installed) if isinstance(installed, list) else 0)]
        elif state == "noop":
            lines = [t("packages_relay_done_noop", name=name, scope=scope)]
        else:
            lines = [t("packages_relay_done_failed", name=name, scope=scope, reason=h(say_code("packages_fail", run.get("reason") or "failed")),
                       message=h(say(service_text(run, "message"))))]
        lines += run_lines(run)
    if report.remaining:
        lines.append(t("packages_relay_remaining", n=report.remaining))
    return "\n".join(line for line in lines if line)
