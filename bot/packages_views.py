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
  pkg:fix:main|<id>:<scope>  «🩹 Доделать»: dpkg --configure -a, apt-get -f install, then the upgrade again (TOTP)
  pkg:rm:main|<id>:<scope>:<list>  … with the removal of the packages of the list just shown (TOTP)
  pkg:q:<id>|all:<scope>[:fix]  the queue button after the relay that is upgraded now (TOTP)
  pkg:ai:main|<id>      a question about the host's packages for a neural network, and its file
  pkg:lab / pkg:lab:new / pkg:l:<name> / pkg:ls:r|y|g|0:<name>  the admin's own labels (TOTP to set)
  pkg:mode / pkg:win / pkg:winh  the setting (TOTP)
  pkg:sec…              who installs the security updates (bot/packages_security_views.py)
  pkg:ntf…              what the bot tells of by itself (bot/packages_notice_views.py, with the notices)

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
from bot.packages_plan_views import names_text, page_row, pages, risks_text, scope_rows
from bot.progress import Step
from i18n import t
from models.dto import Relay
from services.package_security import BOT
from services.package_labels import packages_of
from services.packages import (
    HostPackages,
    PackagesSettings,
    Queued,
    RunningChain,
    reason_text,
    removal_id,
    stopped_lines,
)
from services.packages_notices import SKIP_TOLD, RelayRunReport, Trouble
from services.relays import SECURITY_SCOPES
from services.service_text import coded_phrase, packages_unfinished, say, say_code, say_sentence, service_text
from utils.display_time import moment, when
from utils.formatting import h

# A run that failed this way left packages half-done or can simply go on: «🩹 Доделать».
REPAIRABLE = frozenset({"unit", "crashed", "stopped", "dpkg_audit", "apt_failed"})
# The packages a repair would remove, one line each.
REMOVALS_SHOWN = 30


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
    if host.reboot_blocked:
        extras.append(t("packages_reboot_blocked_short"))
    elif host.reboot_required:
        extras.append(t("packages_reboot_short"))
    return line + (" · " + " · ".join(extras) if extras else "") + checked


def skipped_text(host: HostPackages) -> str:
    """«⚠️ Плановая перезагрузка … пропущена» while what it was skipped for is still so ("": it is not)."""
    why = set(host.reboot_skip)
    stands = (host.repair and why & set(SKIP_TOLD)) or (host.reboot_blocked and "kernel" in why)
    return t("packages_reboot_skipped_line", when=when(host.reboot_skip_at), reasons=skip_reasons(host)) if (
        host.reboot_skip_at and stands) else ""


def attention_lines(host: HostPackages, trouble: Trouble | None) -> list[str]:
    """What needs somebody on *host*, whatever the bot was allowed to write of it: a run that did not
    end well, a scheduled reboot that did not happen."""
    lines = [t(f"packages_trouble_{trouble.kind}", when=when(trouble.at))] if trouble is not None else []
    if skipped := skipped_text(host):
        lines.append(skipped)
    return lines


def packages_text(main: HostPackages | None, relays: Sequence[tuple[Relay, HostPackages | None]],
                  settings: PackagesSettings, notice: str | None = None, troubles: Mapping[str, Trouble] | None = None) -> str:
    lines = [t("packages_title"), ""]
    lines.append(host_line(main) if main is not None else t("packages_host_none", name="main"))
    for relay, host in relays:
        lines.append(host_line(host) if host is not None else t("packages_host_none", name=h(relay.name)))
    hosts = [host for host in (main, *(host for _, host in relays)) if host is not None]
    urgent = [f"⚠️ {h(host.host)}: {line}" for host in hosts for line in attention_lines(host, (troubles or {}).get(host.key))]
    if urgent:
        lines += ["", *urgent]
    lines += ["", t("packages_settings_line", mode=mode_text(settings.mode, _idle(settings, hosts)), window=window_text(settings)),
              t("packages_notices_line", level=t(f"packages_notices_short_{settings.notices}")), "", t("packages_hint")]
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
    rows.append(_row(t("btn_packages_notices", level=t(f"packages_notices_short_{settings.notices}")), "pkg:ntf"))
    rows.append([InlineKeyboardButton(text=t("btn_packages_window"), callback_data=nav.enter(nav.PACKAGES, "pkg:win")),
                 InlineKeyboardButton(text=t("btn_schedule_screen"), callback_data=nav.enter(nav.PACKAGES, "sched:menu"))])
    rows.append(_row(t("btn_wizard_back"), "wiz:menu"))
    return InlineKeyboardMarkup(inline_keyboard=rows)


window_text = security_views.window_text


def skip_reasons(host: HostPackages) -> str:
    """Why the scheduled reboot was skipped, in the reader's words."""
    return ", ".join(h(say_code("packages_skip", key)) for key in host.reboot_skip) or "—"


def blocked_text(host: HostPackages) -> str:
    return t("packages_reboot_blocked", why=h(say(host.reboot_why) or t("packages_reboot_blocked_dkms")))


def _facts(host: HostPackages) -> list[str]:
    """How many packages there are, and by what they may break."""
    if host.total == 0:
        return [t("packages_nothing")]
    if not host.labelled:
        return [t("packages_counts", security=host.security, kernel=host.kernel, other=host.other)]
    return [t("packages_total", n=host.total, risks=risks_text(host.risks), security=host.security_total)]


def host_text(host: HostPackages | None, name: str, notice: str | None = None, page: int = 0,
              trouble: Trouble | None = None) -> str:
    lines = [t("packages_host_title", name=h(name)), ""]
    if host is None:
        lines.append(t("packages_host_none", name=h(name)))
    else:
        lines.append(t("packages_checked", when=f"{when(host.checked_at)} ({ago_text(host.checked_at)})"))
        if host.repair:
            lines.append(t("packages_repair_line"))
        lines += ["⚠️ " + line for line in attention_lines(host, trouble)]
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
            lines.append(blocked_text(host))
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
    if host is not None and (host.repair or packages_unfinished(host.error)):
        rows.append(_row(t("btn_packages_repair"), f"pkg:fix:{target}:{host.repair_scope}"))
    # main's own engine knows the labels from the deploy on, even while its last check does not.
    by_label = target == "main" or (host is not None and host.labelled)
    rows += scope_rows(f"pkg:go:{target}:", by_label=by_label, selected=host.selected if host is not None else None)
    if host is not None and host.packages:
        rows.append(_row(t("btn_packages_ai"), f"pkg:ai:{target}"))
    if target == "main" and host is not None and host.reboot_blocked:  # «🔧 Собрать модуль AmneziaWG» is there
        rows.append(_row(t("wizard_mode_selfcheck"), "wiz:start:selfcheck"))
    if target == "main" and host is not None and host.reboot_required:
        rows.append(_row(t("btn_packages_reboot"), "wiz:start:reboot"))
    rows.append(_row(t("btn_packages_back"), "pkg:menu"))
    return InlineKeyboardMarkup(inline_keyboard=rows)


# ── a relay's run (services/packages_notices.py RelayRunReport) ──────────────────────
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
    if report.kind == "refused":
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
            asked = removal_lines(run)
            message = "\n".join(asked) or h(say(service_text(run, "message")))
            lines = [t("packages_relay_done_failed", name=name, scope=scope, reason=h(say_code("packages_fail", run.get("reason") or "failed")),
                       message=message), *(h(line) for line in ([] if asked else stopped_lines(run)))]
        lines = corrected + lines + run_lines(run)
    if report.remaining:
        lines.append(t("packages_relay_remaining", n=report.remaining))
    if report.main_next:
        lines.append(t("packages_relay_main_next"))
    return "\n".join(line for line in lines if line)


# A relay's upgrade in order (scripts/vpn-pkg-update; ``starting``: its unit on the relay).
RUN_STEPS = ("starting", "preflight", "repair", "update", "upgrade", "restart", "after", "recheck")


def run_steps(run: Mapping[str, Any]) -> list[Step]:
    """The upgrade's run.json as the steps of bot/progress.py. What this bot cannot place — nothing
    known yet, an agent whose run.json has no steps, a step of a newer one — is one step."""
    now = str(run.get("step") or "")
    if now == "preflight" and "repaired" in run:
        now = "repair"  # checked again after it: the list never goes back
    if now not in RUN_STEPS and now != "done":
        return [Step("run", t("packages_step_run"), "run")]
    repair = run.get("repair") is True or now == "repair"
    names = [name for name in RUN_STEPS if repair or name != "repair"]
    at = len(names) if now == "done" else names.index(now)
    steps = [Step(name, t(f"say_packages_step_{name}"), "ok" if i < at else "run" if i == at else "wait")
             for i, name in enumerate(names)]
    planned = _num(run.get("planned"))
    if now == "upgrade" and planned:
        steps[at].done, steps[at].total = min(_num(run.get("done")), planned), planned
    return steps


def progress_parts(report: RelayRunReport) -> tuple[str, list[Step], str]:
    """A ``progress`` report for bot/progress.py: the title, the steps, the line under them."""
    title = t("packages_relay_run", name=h(report.relay), scope=t(f"packages_scope_{report.scope}"))
    return title, run_steps(report.run), t("packages_relay_remaining", n=report.remaining) if report.remaining else ""


def ended_text(report: RelayRunReport) -> str:
    """What the message that started the run says once its report is a message below."""
    return t("packages_relay_ended", name=h(report.relay), scope=t(f"packages_scope_{report.scope}"))


def remove_row(target: str, scope: str, listed: object) -> list[list[InlineKeyboardButton]]:
    """«Удалить их и доделать»: *listed* — the id of the list the message shows."""
    list_id = removal_id(listed)
    return [_row(t("btn_packages_remove"), f"pkg:rm:{target}:{scope}:{list_id}")] if list_id else []


def removal_lines(run: Mapping[str, Any]) -> list[str]:
    """A repair that has to remove packages: which ones, their labels and who uses them."""
    listed = packages_of(run.get("fix_remove"), {})
    if not listed or not removal_id(run.get("fix_remove_id")):
        return []
    lines = [t("packages_remove_title", n=len(listed))]
    for p in listed[:REMOVALS_SHOWN]:
        used = f" — {h(say(coded_phrase('risk_used', services=', '.join(p.used))))}" if p.used else ""
        lines.append(f"{p.icon} <b>{h(p.name)}</b> {h(p.old)}{used}")
    if len(listed) > REMOVALS_SHOWN:
        lines.append(t("packages_plan_more", n=len(listed) - REMOVALS_SHOWN))
    return [*lines, t("packages_remove_ask")]


def report_keyboard(report: RelayRunReport) -> InlineKeyboardMarkup:
    """Under the end of a run: «🩹 Доделать» when it can go on, and the way to the screen."""
    rows = remove_row(str(report.relay_id), report.scope, report.run.get("fix_remove_id"))
    unfinished = report.reason == "dpkg_audit" if report.kind == "refused" else (
        report.run.get("state") == "failed" and report.run.get("reason") in REPAIRABLE)
    if unfinished or packages_unfinished(report.error, report.run.get("message")):
        rows.append(_row(t("btn_packages_repair"), f"pkg:fix:{report.relay_id}:{report.scope}"))
    if report.kind == "traffic":
        rows.append(_row(t("btn_relay_page"), f"admin:relay:{report.relay_id}"))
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
