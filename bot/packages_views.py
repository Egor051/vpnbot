"""«📦 Пакеты» — the texts and keyboards (docs/packages.md; services/packages.py).

  pkg:menu              every host's last check, the setting, the buttons for all relays
  pkg:h:main|<id>[:<page>]  one host: every package with its label, its versions and what to expect,
                        broken sources, unattended-upgrades, reboot-required (main: «🔁
                        Безопасный ребут»)
  pkg:go:main|<id>:<scope>  what the upgrade would install: main — the wizard's plan (TOTP), with
                        🔴 packages while relays still wait for theirs — first a word about
                        the order (pkg:now:main:<scope> — main all the same); a relay — its plan
  pkg:ok:<id>:<scope>   «✅ Установить» of that plan (TOTP)
  pkg:rel               every relay at once: which packages
  pkg:all:<scope>       every relay: the order and the counts; pkg:allok:<scope> — start (TOTP)
  pkg:chk:main|<id>     a fresh check: a relay's agent, main — a wizard run that only checks
  pkg:fix:main|<id>:<scope>  «🩹 Доделать»: dpkg --configure -a, then the upgrade again (TOTP)
  pkg:q:<id>|all:<scope>[:fix]  the queue button after the relay that is upgraded now (TOTP)
  pkg:ai:main|<id>      a question about the host's packages for a neural network, and its file
  pkg:lab / pkg:lab:new / pkg:l:<name> / pkg:ls:r|y|g|0:<name>  the admin's own labels (TOTP to set)
  pkg:mode / pkg:win / pkg:winh  the setting (TOTP)
  pkg:sec…              who installs the security updates (bot/packages_security_views.py)

The lists, the plans and the labels: bot/packages_plan_views.py; the question:
bot/packages_question.py.
"""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from typing import Any

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot import nav
from bot import packages_security_views as security_views
from bot.packages_plan_views import names_text, package_text, page_row, pages, risks_text, scope_rows
from i18n import t
from models.dto import Relay
from services.package_security import BOT
from services.packages import (
    HostPackages,
    PackagesNotice,
    PackagesSettings,
    Queued,
    RelayRunReport,
    RunningChain,
    reason_text,
    stopped_lines,
)
from services.relays import SECURITY_SCOPES
from services.service_text import say, say_code, say_sentence, service_text
from utils.display_time import moment, when
from utils.formatting import h

# A notice names at most this many of its 🔴 packages (main's: a relay's summary has only counts).
NOTICE_RED = 6
# A run that failed this way left packages half-done or can simply go on: «🩹 Доделать».
REPAIRABLE = frozenset({"unit", "crashed", "stopped", "dpkg_audit", "apt_failed"})


def _mapping(value: object) -> Mapping[str, Any]:
    """*value* when it is a mapping, else an empty one (a status read from another host)."""
    return value if isinstance(value, Mapping) else {}


def _row(text: str, data: str) -> list[InlineKeyboardButton]:
    return [InlineKeyboardButton(text=text, callback_data=data)]


def ago_text(ts: int | None) -> str:
    """«5 мин назад» (a clock a little ahead of ours is «now»)."""
    if not ts:
        return "—"
    minutes = max(0, int(time.time()) - ts) // 60
    if minutes < 1:
        return t("packages_ago_now")
    if minutes < 60:
        return t("packages_ago_minutes", n=minutes)
    if minutes < 48 * 60:
        return t("packages_ago_hours", n=minutes // 60)
    return t("packages_ago_days", n=minutes // (24 * 60))


def mode_label(mode: str) -> str:
    return t(f"packages_mode_{mode}")


def mode_text(mode: str, idle: bool) -> str:
    """The mode as it works now. *idle*: «auto security» while Ubuntu installs them on every host."""
    return t("packages_mode_idle", mode=mode_label(mode)) if idle else mode_label(mode)


def _idle(settings: PackagesSettings, hosts: Sequence[HostPackages]) -> bool:
    """== PackagesService.mode_idle, of the hosts already read."""
    return settings.mode == "auto_security" and bool(hosts) and all(host.unattended for host in hosts)


def reasons_text(reasons: Sequence[str]) -> str:
    return ", ".join(reason_text(r) for r in reasons) or reason_text("other")


def host_line(host: HostPackages) -> str:
    name = h(host.host)
    checked = " · " + ago_text(host.checked_at) if host.checked_at else ""
    if not host.ok:
        return t("packages_host_error", name=name, error=h(say(host.error or "?"))) + checked
    if host.total == 0:
        line = t("packages_host_ok", name=name)
    elif host.labelled:
        line = t("packages_host_risks", name=name, risks=risks_text(host.risks), security=host.security_total)
    else:
        line = t("packages_host_line", name=name, security=host.security_total, kernel=host.kernel, other=host.other)
    extras = []
    if host.repair:
        extras.append(t("packages_repair_short"))
    if host.broken_count:
        extras.append(t("packages_broken_count", n=host.broken_count))
    if host.unattended:
        extras.append(t("packages_uu_short"))
    elif host.guard is not None and host.guard.owner == BOT:
        extras.append(t("packages_security_short"))
    if host.reboot_required:
        extras.append(t("packages_reboot_short"))
    return line + (" · " + " · ".join(extras) if extras else "") + checked


def packages_text(main: HostPackages | None, relays: Sequence[tuple[Relay, HostPackages | None]],
                  settings: PackagesSettings, notice: str | None = None) -> str:
    lines = [t("packages_title"), ""]
    lines.append(host_line(main) if main is not None else t("packages_host_none", name="main"))
    for relay, host in relays:
        lines.append(host_line(host) if host is not None else t("packages_host_none", name=h(relay.name)))
    idle = _idle(settings, [host for host in (main, *(host for _, host in relays)) if host is not None])
    lines += ["", t("packages_settings_line", mode=mode_text(settings.mode, idle), window=window_text(settings)), "",
              t("packages_hint")]
    if notice:
        lines += ["", notice]
    return "\n".join(lines)


def packages_keyboard(main: HostPackages | None, relays: Sequence[tuple[Relay, HostPackages | None]],
                      settings: PackagesSettings) -> InlineKeyboardMarkup:
    rows = [_row(t("btn_packages_reload"), "pkg:menu"), _row(t("btn_packages_host", name="main"), "pkg:h:main")]
    rows += [_row(t("btn_packages_host", name=relay.name), f"pkg:h:{relay.id}") for relay, _ in relays]
    if relays:
        rows.append(_row(t("btn_packages_relays"), "pkg:rel"))
    rows.append(_row(t("btn_packages_labels"), "pkg:lab"))
    rows.append(_row(t("btn_packages_owner", who=security_views.owner_name(settings.security.owner)), "pkg:sec"))
    rows.append(_row(t("btn_packages_mode", mode=mode_label(settings.mode)), "pkg:mode"))
    rows.append([InlineKeyboardButton(text=t("btn_packages_window"), callback_data=nav.enter(nav.PACKAGES, "pkg:win")),
                 InlineKeyboardButton(text=t("btn_schedule_screen"), callback_data=nav.enter(nav.PACKAGES, "sched:menu"))])
    rows.append(_row(t("btn_wizard_back"), "wiz:menu"))
    return InlineKeyboardMarkup(inline_keyboard=rows)


window_text = security_views.window_text


def skip_reasons(host: HostPackages) -> str:
    """Why the scheduled reboot was skipped, in the reader's words."""
    return ", ".join(h(say_code("packages_skip", key)) for key in host.reboot_skip) or "—"


def _facts(host: HostPackages) -> list[str]:
    """How many packages there are, and by what they may break."""
    if host.total == 0:
        return [t("packages_nothing")]
    if not host.labelled:
        return [t("packages_counts", security=host.security, kernel=host.kernel, other=host.other)]
    return [t("packages_total", n=host.total, risks=risks_text(host.risks), security=host.security_total)]


def host_text(host: HostPackages | None, name: str, notice: str | None = None, page: int = 0) -> str:
    lines = [t("packages_host_title", name=h(name)), ""]
    if host is None:
        lines.append(t("packages_host_none", name=h(name)))
    else:
        lines.append(t("packages_checked", when=f"{when(host.checked_at)} ({ago_text(host.checked_at)})"))
        if host.repair:
            lines.append(t("packages_repair_line"))
            if host.reboot_skip_at:
                lines.append(t("packages_reboot_skipped_line", when=when(host.reboot_skip_at), reasons=skip_reasons(host)))
        if not host.ok:
            lines.append(t("packages_error", error=h(say(host.error or "?"))))
        else:
            lines += _facts(host)
        for source in host.sources_broken:
            lines.append(t("packages_broken_line", source=h(say(source))))
        if host.broken_count and not host.sources_broken:
            lines.append(t("packages_broken_count_line", n=host.broken_count))
        if host.unattended:
            lines.append(t("packages_uu_on") + (t("packages_uu_last", at=h(when(host.uu_last_run))) if host.uu_last_run else ""))
            for run in host.uu_recent if page == 0 else ():
                # «2026-12-18 06:31:12: libssl3, …» of the host's log, which is in UTC.
                at, sep, updated = run.partition(": ")
                lines.append("  • " + h((when(at) if sep and moment(at) else at) + sep + updated))
        lines += security_views.host_lines(host)
        if host.reboot_required:
            lines.append(t("packages_reboot_line", reasons=reasons_text(host.reboot_reasons)))
        if host.reboot_blocked:
            lines.append(t("packages_reboot_blocked", why=h(say(host.reboot_why) or t("packages_reboot_blocked_dkms"))))
        if host.kept_back or host.held:
            lines.append(t("packages_kept", names=names_text(tuple(dict.fromkeys((*host.held, *host.kept_back))))))
        if host.packages:
            listed = pages(host.packages)
            lines += ["", *listed[min(page, len(listed) - 1)]]
        elif host.total and host.relay_id is not None:
            lines += ["", t("packages_list_unknown")]
        if host.total and not host.labelled:
            lines += ["", t("packages_unlabelled_main" if host.relay_id is None else "packages_unlabelled_relay")]
    lines += ["", t("packages_host_hint_main") if name == "main" else t("packages_host_hint_relay")]
    if notice:
        lines += ["", notice]
    return "\n".join(lines)


def host_keyboard(host: HostPackages | None, target: str, page: int = 0) -> InlineKeyboardMarkup:
    rows = []
    if host is not None and (count := len(pages(host.packages))) > 1:
        rows.append(page_row(target, min(page, count - 1), count))
    rows.append(_row(t("btn_packages_refresh"), f"pkg:chk:{target}"))
    if host is not None and host.repair:
        rows.append(_row(t("btn_packages_repair"), f"pkg:fix:{target}:{host.repair_scope}"))
    # main's own engine knows the labels from the deploy on, even while its last check does not.
    by_label = target == "main" or (host is not None and host.labelled)
    rows += scope_rows(f"pkg:go:{target}:", by_label=by_label, selected=host.selected if host is not None else None)
    if host is not None and host.packages:
        rows.append(_row(t("btn_packages_ai"), f"pkg:ai:{target}"))
    if target == "main" and host is not None and host.reboot_required:
        rows.append(_row(t("btn_packages_reboot"), "wiz:start:reboot"))
    rows.append(_row(t("btn_packages_back"), "pkg:menu"))
    return InlineKeyboardMarkup(inline_keyboard=rows)


# ── the notices (services/packages.py PackagesNotice) ───────────────────────
def notice_text(notice: PackagesNotice) -> str:
    host = notice.host
    name = h(host.host)
    if notice.kind.startswith("security_"):
        return security_views.notice_text(notice)
    if notice.kind == "reboot_skipped":
        return t("packages_notice_reboot_skipped", name=name, when=when(host.reboot_skip_at), reasons=skip_reasons(host))
    if notice.kind == "reboot":
        lines = [t("packages_notice_reboot", name=name, reasons=reasons_text(host.reboot_reasons))]
        if host.reboot_blocked:
            lines.append(t("packages_reboot_blocked", why=h(say(host.reboot_why) or t("packages_reboot_blocked_dkms"))))
        lines.append(t("packages_notice_reboot_main") if host.relay_id is None else t("packages_notice_reboot_relay"))
        return "\n".join(lines)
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


def notice_keyboard(notice: PackagesNotice) -> InlineKeyboardMarkup:
    host = notice.host
    target = "main" if host.relay_id is None else str(host.relay_id)
    rows = []
    if notice.kind == "reboot_skipped":
        rows.append(_row(t("btn_packages_repair"), f"pkg:fix:{target}:{host.repair_scope}"))
    elif notice.kind == "reboot":
        if host.relay_id is None:
            rows.append(_row(t("btn_packages_reboot"), "wiz:start:reboot"))
    elif notice.kind.startswith("security_"):
        if notice.kind == "security_due":
            rows.append(_row(t("btn_packages_security"), f"pkg:go:{target}:security"))
        return InlineKeyboardMarkup(inline_keyboard=[*rows, _row(t("btn_packages_security_open"), "pkg:sec")])
    elif notice.settings.mode in ("confirm", "auto_security"):
        rows += scope_rows(f"pkg:go:{target}:", by_label=host.labelled, selected=host.selected)
    rows.append(_row(t("btn_packages_open"), f"pkg:h:{target}"))
    return InlineKeyboardMarkup(inline_keyboard=rows)


# ── a relay's run (services/packages.py RelayRunReport) ──────────────────────
REFUSAL_KEYS = {
    "dns": "deploy_reason_dns", "egress": "deploy_reason_egress", "busy": "packages_refused_busy",
    "running": "packages_refused_running", "dpkg_lock": "packages_refused_dpkg_lock",
    "dpkg_audit": "packages_refused_dpkg_audit", "disk": "packages_refused_disk", "disk:boot": "packages_refused_disk",
    "relay_agent_outdated": "packages_refused_outdated", "systemd": "packages_refused_systemd",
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
    elif report.kind == "traffic":
        return t("packages_relay_traffic", name=name, n=report.remaining)
    else:
        state = run.get("state")
        corrected = [t("packages_relay_corrected")] if report.kind == "corrected" else []
        if state == "ok":
            installed = run.get("installed")
            left = _list(run.get("left"), 12)
            lines = [t("packages_relay_done_ok", name=name, scope=scope, n=len(installed) if isinstance(installed, list) else 0),
                     t("packages_plan_left", names=left, because=_list(run.get("because")) or t("packages_plan_others")) if left else ""]
        elif state == "noop":
            lines = [t("packages_relay_done_noop", name=name, scope=scope)]
        else:
            lines = [t("packages_relay_done_failed", name=name, scope=scope, reason=h(say_code("packages_fail", run.get("reason") or "failed")),
                       message=h(say(service_text(run, "message")))), *(h(line) for line in stopped_lines(run))]
        lines = corrected + lines + run_lines(run)
    if report.remaining:
        lines.append(t("packages_relay_remaining", n=report.remaining))
    if report.main_next:
        lines.append(t("packages_relay_main_next"))
    return "\n".join(line for line in lines if line)


def ended_text(report: RelayRunReport) -> str:
    """What the message that started the run says once its report is a message below."""
    return t("packages_relay_ended", name=h(report.relay), scope=t(f"packages_scope_{report.scope}"))


def report_keyboard(report: RelayRunReport) -> InlineKeyboardMarkup | None:
    """Under the end of a run: «🩹 Доделать» when it can go on, and the way to the screen."""
    if report.kind == "progress":
        return None
    rows = []
    unfinished = report.reason == "dpkg_audit" if report.kind == "refused" else (
        report.run.get("state") == "failed" and report.run.get("reason") in REPAIRABLE)
    if unfinished:
        rows.append(_row(t("btn_packages_repair"), f"pkg:fix:{report.relay_id}:{report.scope}"))
    if report.main_next:
        rows.append(_row(t("btn_packages_main_next"),
                         f"pkg:go:main:{'security' if report.scope in SECURITY_SCOPES else report.scope}"))
    rows.append(_row(t("btn_packages_back"), "pkg:menu"))
    return InlineKeyboardMarkup(inline_keyboard=rows)


# ── the queue (services/packages.py RunningChain, Queued) ────────────────────
def back_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[_row(t("btn_packages_back"), "pkg:menu")])


def queue_offer(running: RunningChain, names: Mapping[int, str], wanted: Sequence[int], target: str, scope: str, *,
                repair: bool = False) -> tuple[str, InlineKeyboardMarkup]:
    """Another relay is upgraded now: which one, who waits already, and the queue button —
    unless everything asked for runs or waits."""
    lines = [t("packages_busy_now", name=h(running.relay), scope=t(f"packages_scope_{running.scope}"))]
    if running.queue:
        lines.append(t("packages_busy_queue", names=", ".join(h(names.get(e.relay_id, f"#{e.relay_id}")) for e in running.queue)))
    if all(relay_id == running.relay_id or (not repair and running.covers(relay_id, scope)) for relay_id in wanted):
        lines.append(t("packages_busy_covered"))
        return "\n".join(lines), back_keyboard()
    lines.append(t("packages_busy_offer"))
    data = f"pkg:q:{target}:{scope}" + (":fix" if repair else "")
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=[
        _row(t("btn_packages_queue"), data), _row(t("btn_packages_back"), "pkg:menu")])


def relays_keyboard(by_label: bool) -> InlineKeyboardMarkup:
    """Every relay at once: which packages."""
    return InlineKeyboardMarkup(inline_keyboard=[*scope_rows("pkg:all:", by_label=by_label), _row(t("btn_packages_back"), "pkg:menu")])


def queued_text(queued: Queued, scope: str) -> str:
    if queued.changed and not queued.added:
        return t("packages_queue_changed", names=", ".join(h(n) for n in queued.changed), scope=t(f"packages_scope_{scope}"))
    if not queued.added:
        return t("packages_queue_nothing", running=h(queued.running))
    return t("packages_queued", names=", ".join(h(name) for name in queued.added), scope=t(f"packages_scope_{scope}"), running=h(queued.running), ahead=queued.ahead)
