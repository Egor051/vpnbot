"""Texts and keyboards of the setup wizard (docs/wizard.md).

Shared by the handlers (bot/handlers/admin_wizard.py) and the background notifier
(bot/wizard_notifier.py), so a progress message looks the same whichever of the two
last edited it — including after a restart of the bot.
"""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot import nav
from bot.param_views import run_changes, run_end
from bot.drift_views import drift_end, drift_end_rows, ssh_rows, stopped_rows, stopped_text
from bot.deploy_views import deploy_failure_text, deploy_report, deploy_warnings_text
from bot.details import split_details
from bot.packages_views import remove_row
from bot.progress import STATES, Step, render_steps, steps_of
from i18n import t
from models.dto import WizardRun
from services.deploy_result import DEPLOY_STEPS
from services.drift import ssh_question
from services.service_text import packages_unfinished, say, say_block, say_check, say_document, with_source
from services.packages import ALL_SCOPES
from services.wizard import BackupChoice, Item, StatusSnapshot
from bot.repair_views import repair_end, report_left, report_rows, retired_only
from services.settings_param import has_flag
from services.wizard_modes import DEPLOY_MODES, MODES
from utils.display_time import DATETIME_S, when
from utils.formatting import h

STATE_ICONS = {
    "planned": "📝",
    "running": "⏳",
    "verifying": "🔎",
    "succeeded": "✅",
    "rolled_back": "↩️",
    "failed": "❌",
    "cancelled": "🚫",
}
LEVEL_ICONS = {"green": "🟢", "yellow": "🟡", "red": "🔴"}
STEP_ORDER = ("plan", "apply", "verify", "rollback")
_MAX_PRE = 2500


def mode_title(key: str) -> str:
    # "setup": the first setup's own row in the history (no helper mode of its own).
    return t(f"wizard_mode_{key}") if key in MODES or key == "setup" else key


def state_label(state: str) -> str:
    return f"{STATE_ICONS.get(state, '•')} {t(f'wizard_state_{state}')}"


def _nothing_to_take_back(run: WizardRun) -> bool:
    """A repair that only starts something again: its «откат» changes nothing and is not shown."""
    return run.mode == "repair" and run.params.get("action") not in ("perms", "helpers", "safe")


def run_state_label(run: WizardRun) -> str:
    """How a run ended."""
    return state_label("failed" if run.state == "rolled_back" and _nothing_to_take_back(run) else run.state)


def header(run: WizardRun) -> str:
    """The run and its state: a plan waiting for its confirmation, or how it ended."""
    who = t("wizard_origin_scheduled") if run.origin == "scheduled" else ""
    return t("wizard_run_header", mode=h(mode_title(run.mode)), id=run.id, state=run_state_label(run)) + (
        f"\n{who}" if who else ""
    )


def running_header(run: WizardRun) -> str:
    """The run while it moves: no state line — the steps below say where it is."""
    who = t("wizard_origin_scheduled") if run.origin == "scheduled" else ""
    return t("wizard_run_title", mode=h(mode_title(run.mode)), id=run.id) + (f"\n{who}" if who else "")


def update_plan_text(*, needs_code: bool = False) -> str:
    """«⬆️ Обновить бота» before the run exists: the deploy's steps, all ⚪, and the one
    confirmation (or, with TOTP, the code that is it)."""
    head = t("wizard_run_header_new", mode=h(mode_title("update")), state=state_label("planned"))
    steps = render_steps(t("wizard_update_steps_title"), deploy_steps_view(None)).strip()
    hint = t("wizard_update_confirm_code") if needs_code else t("wizard_update_confirm_hint")
    return "\n".join([head, "", steps, "", t("wizard_update_plan_note"), "", hint])


def update_confirm_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=t("btn_relay_update_confirm"), callback_data="wiz:go:update")],
        [InlineKeyboardButton(text=t("btn_wizard_cancel"), callback_data="wiz:menu")],
    ])


def deploy_steps_view(snap: StatusSnapshot | None, *, phase1_only: bool = False) -> list[Step]:
    """«Обновить бота»: the deploy's steps (bot/progress.py) from the helper's last
    ``deploy`` event — all ⚪ before it ran. *phase1_only*: the first four (a plan that
    waits for «Применить»). The execute phase keeps what the plan's CHECK already got
    through: a step it passed stays ✅ until the deploy reaches it again — never back to ⚪."""
    names = DEPLOY_STEPS[:4] if phase1_only else DEPLOY_STEPS
    steps = steps_of([(name, t(f"deploy_step_{name}")) for name in names])
    earlier = snap.earlier_deploy_progress if snap is not None else None
    earlier_states = earlier.get("steps") if isinstance(earlier, dict) else None
    if isinstance(earlier_states, dict):
        for step in steps:
            if earlier_states.get(step.key) == "ok":
                step.state = "ok"
    progress = snap.deploy_progress if snap is not None else None
    if isinstance(progress, dict):
        states = progress.get("steps")
        if isinstance(states, dict):
            for step in steps:
                state = states.get(step.key)
                if state not in STATES or (step.state == "ok" and state in ("wait", "skip")):
                    continue
                step.state = str(state)
        tests = progress.get("tests")
        if isinstance(tests, dict):
            for step in steps:
                if step.key == "tests":
                    done, total = tests.get("done"), tests.get("total")
                    step.done = done if isinstance(done, int) else None
                    step.total = total if isinstance(total, int) and total > 0 else None
    return steps


def _helper_step_title(key: str) -> str:
    # The packages' steps are the engine's own (scripts/vpn-pkg-update), named as in a relay's run.
    return t(f"say_packages_step_{key.removeprefix('pkg_')}") if key.startswith("pkg_") else t(f"install_step_{key}")


def helper_steps_view(snap: StatusSnapshot | None) -> list[Step]:
    """A mode helper's own steps (``steps`` events), labelled ``install_step_<key>``, with
    the counter of a countable one."""
    if snap is None:
        return []
    steps = [Step(key=k, title=_helper_step_title(k), state=v) for k, v in snap.helper_steps.items()]
    for step in steps:
        step.done, step.total = snap.helper_counts.get(step.key, (None, None))
    return steps


# A read-only mode starts at once: its steps before its helper has said anything.
_READ_ONLY_STEPS = {
    "selfcheck": ("checks",),
    "postboot": ("checks",),
    "dump": ("dump_versions", "dump_checkout", "dump_units", "dump_logs"),
    "backup": ("backup_snapshot", "backup_check"),
}
# The helpers whose own steps end with what apply does: the check after them is a step too.
_CHECKED_APART = frozenset({"protocol", "site"})
_STEP_MARKS = {"start": "run", "ok": "ok", "fail": "fail"}


def _phase_step(name: str, snap: StatusSnapshot) -> Step:
    """plan / apply / verify / rollback of the helper as a step."""
    return Step(name, t(f"wizard_step_{name}"), _STEP_MARKS.get(snap.step_states.get(name, ""), "wait"))


def _phase_steps(run: WizardRun, snap: StatusSnapshot) -> list[Step]:
    """A mode that reports no steps of its own (yet): план → применение → проверка."""
    if run.mode in _READ_ONLY_STEPS:
        steps = [Step(key, _helper_step_title(key)) for key in _READ_ONLY_STEPS[run.mode]]
        steps[0].state = "run" if snap.step_states.get("apply") == "start" else "wait"
        if snap.step_states.get("apply") == "ok":  # a helper of the release before
            for step in steps:
                step.state = "ok"
        return steps
    names: tuple[str, ...] = ("plan", "apply", "verify")
    if run.mode == "packages" and run.params.get("check") == "1":
        names = ("plan",)  # «🔄 Проверить сейчас»: nothing is applied
    steps = [_phase_step(name, snap) for name in names]
    if run.phase == "execute" and steps[0].key == "plan":
        steps[0].state = "ok"
    return steps


def run_steps(run: WizardRun, snap: StatusSnapshot) -> list[Step]:
    """The ONE list of a run, whatever its mode — while it moves and in its report: the deploy's
    steps, the helper's own ones, or the phases of the run. «откат» is there only once it began."""
    deploy = run.mode in DEPLOY_MODES and (
        run.mode == "update" or snap.deploy_progress is not None or snap.earlier_deploy_progress is not None)
    if deploy:
        steps = deploy_steps_view(snap)
    elif snap.helper_steps and run.phase == "execute":
        steps = helper_steps_view(snap)
        verify = snap.step_states.get("verify")
        if run.mode in _CHECKED_APART or (verify == "fail" and all(step.state == "ok" for step in steps)):
            steps.append(_phase_step("verify", snap))
    else:
        steps = _phase_steps(run, snap)
    if run.state in ("failed", "rolled_back") or "fail" in snap.step_states.values():
        _mark_failed(steps, snap.deploy_failure.step if deploy and snap.deploy_failure is not None else "", guess=not deploy)
    for step in steps:
        if step.state == "run" and snap.note:
            # A line the bot does not know (a newer helper's) is no failure: it is left out.
            said, unknown = split_details(say(snap.note))
            step.note = "" if unknown else said
    mode = MODES.get(run.mode)
    if "rollback" in snap.step_states and not deploy and not (mode is not None and mode.read_only) and not _nothing_to_take_back(run):
        steps.append(_phase_step("rollback", snap))
    return steps


def _mark_failed(steps: list[Step], failed: str, *, guess: bool) -> None:
    """The step a run stopped in is ❌ — the one its result names, else the one that ran — and
    those after it never run. *guess*: none ran, then the first one still waiting was next (a
    deploy says nothing then: its report tells that the step is unknown)."""
    if not any(step.state == "fail" for step in steps):
        named = [step for step in steps if step.key == failed]
        stopped = named or [step for step in steps if step.state == "run"][-1:] or (
            [step for step in steps if step.state == "wait"][:1] if guess else [])
        for step in stopped:
            step.state, step.note = "fail", ""
        if named:  # the deploy got through everything before it
            for step in steps[:steps.index(named[0])]:
                if step.state in ("wait", "run"):
                    step.state = "ok"
    for step in steps:
        if step.state in ("wait", "run"):
            step.state = "skip"


def closed_steps(run: WizardRun, snap: StatusSnapshot) -> list[Step]:
    """:func:`run_steps` of a run that ended: every step is ✅, ❌ or ⏭."""
    steps = run_steps(run, snap)
    for step in steps:
        step.note = ""
        if step.state == "run":
            step.state = "ok"
        elif step.state == "wait":
            # A deploy that went well did all of it; another list names what was not needed.
            step.state = "ok" if run.mode in DEPLOY_MODES and run.phase == "execute" else "skip"
    return steps


def progress_view(run: WizardRun, snap: StatusSnapshot) -> tuple[str, list[Step], str]:
    """A moving run for bot/progress.py: the title, the steps, the footer."""
    deploying = run.mode in DEPLOY_MODES and (run.mode == "update" or snap.deploy_progress is not None)
    title = "\n".join([running_header(run), *run_changes(snap.settings)])
    minutes = ssh_question(snap) if run.phase == "execute" else None
    footer = t("wizard_update_restart_note") if deploying else "" if minutes is None else t("drift_ssh_ask", minutes=minutes)
    return title, run_steps(run, snap), footer


def progress_text(run: WizardRun, snap: StatusSnapshot, *, tick: int | None = 0) -> str:
    """*tick* None: a still picture, nothing moves it (another admin's look at the run)."""
    title, steps, footer = progress_view(run, snap)
    return render_steps(title, steps, tick=tick, footer=footer)


def plan_text(run: WizardRun, snap: StatusSnapshot | None = None) -> str:
    body = (snap.plan_text if snap is not None and snap.plan_text else run.summary) or "—"
    lines = [header(run), "", t("wizard_plan_title"), deploy_report(body) or say_document(body, limit=_MAX_PRE)]
    if run.mode == "rollback" and snap is not None:
        lines.append(rollback_plan_warning(snap))
    if run.mode in DEPLOY_MODES:
        # What «Применить» runs: the deploy's steps, all ⚪ (bot/progress.py).
        lines.append(render_steps(t("wizard_update_steps_title"), deploy_steps_view(None)).strip())
    steps = helper_steps_view(snap)
    if steps:
        # What «Применить» runs: the helper's steps, all ⚪.
        for step in steps:
            step.state = "wait"
        lines.append(render_steps(t("wizard_install_steps_title"), steps).strip())
    lines.append(t("wizard_plan_confirm_hint"))
    return "\n".join(lines)


def rollback_plan_warning(snap: StatusSnapshot) -> str:
    """What «✅ Применить» does to the database: kept, or back to the backup's time — the
    records after it are gone, and the exact time is said."""
    fields = snap.plan_fields
    if fields.get("db") == "restore":
        return t("wizard_rollback_data_loss", when=h(when(str(fields.get("data_loss_since") or fields.get("created") or "?"), DATETIME_S, utc=True)),
                 schema_from=h(str(fields.get("schema_from", "?"))), schema_to=h(str(fields.get("schema_to", "?"))))
    return t("wizard_rollback_db_kept", schema=h(str(fields.get("schema_to", "?"))))


def backup_line(index: int, backup: BackupChoice) -> str:
    """One deploy backup of the list: its time, its version, the schema, the DB's fate."""
    head = f"{index + 1}. <b>{h(when(backup.created, DATETIME_S))}</b> · <code>{h(backup.version or '?')}</code>"
    if backup.subject:
        head += f" {h(backup.subject)}"
    if not backup.eligible:
        reason = t(f"wizard_rollback_reason_{backup.reason}")
        if reason == f"wizard_rollback_reason_{backup.reason}":
            reason = h(with_source(t("say_unknown_code"), [backup.reason or "?"]))
        return f"🚫 {head}\n   {reason}"
    schema = t("wizard_rollback_schema", schema=backup.code_schema if backup.code_schema is not None else "?")
    fate = t("wizard_rollback_db_keep") if backup.db == "keep" else t("wizard_rollback_db_restore", when=h(when(backup.created, DATETIME_S, utc=True)))
    return f"{'✅' if backup.db == 'keep' else '⚠️'} {head}\n   {schema}; {fate}"


def rollback_list_text(run: WizardRun, snap: StatusSnapshot) -> str:
    lines = [header(run), "", t("wizard_rollback_list_title")]
    if not snap.backups:
        lines.append(t("wizard_rollback_list_empty"))
    lines += [backup_line(i, b) for i, b in enumerate(snap.backups)]
    if any(b.eligible for b in snap.backups):
        lines += ["", t("wizard_rollback_pick_hint")]
    return "\n".join(lines)


def items_block(items: list[Item]) -> str:
    order = {"red": 0, "yellow": 1, "green": 2}
    return "\n".join(
        f"{LEVEL_ICONS[i.level]} <b>{h(say_check(i.key))}</b>: {h(say(i.text))}" for i in sorted(items, key=lambda i: order[i.level])
    )


def stopped_by_check(run: WizardRun, snap: StatusSnapshot | None) -> bool:
    """«⬆️ Обновить бота» that a check stopped before any change: «⚠️ Что разошлось»."""
    return (run.mode == "update" and run.state in ("failed", "rolled_back") and snap is not None
            and snap.deploy_failure is not None and bool(snap.deploy_failure.stops))


def final_text(run: WizardRun, snap: StatusSnapshot) -> str:
    if stopped_by_check(run, snap):
        return stopped_text(run, snap)
    if run.mode == "rollback" and snap.backups and run.state == "succeeded" and not snap.deploy_progress:
        # The listing plan of «↩️ Откатить версию»: the backups to pick from.
        return rollback_list_text(run, snap)
    lines = [header(run), *run_changes(snap.settings)]
    if run.state != "cancelled" and (snap.step_states or snap.helper_steps or snap.deploy_progress is not None):
        lines = [render_steps("\n".join(lines), closed_steps(run, snap))]
    if run.mode in ("selfcheck", "postboot") and snap.items:
        counts = snap.counts or {
            level: sum(1 for i in snap.items if i.level == level) for level in ("green", "yellow", "red")
        }
        lines += ["", t("wizard_selfcheck_counts", green=counts["green"], yellow=counts["yellow"], red=counts["red"]),
                  "", items_block(snap.items)]
    elif run.mode == "dump" and run.state == "succeeded":
        lines += ["", t("wizard_dump_ready")]
    else:
        if snap.items and run.mode != "repair" and run.mode not in DEPLOY_MODES:
            lines += ["", items_block(snap.items)]
        body = snap.result_text or run.summary
        if body:
            lines += ["", deploy_report(body) or say_block(body, limit=_MAX_PRE)]
    if run.mode in DEPLOY_MODES and snap.deploy_warnings:
        lines += ["", deploy_warnings_text(snap.deploy_warnings)]
    if run.mode in DEPLOY_MODES and run.state in ("failed", "rolled_back") and snap.deploy_failure is not None:
        lines += ["", deploy_failure_text(snap.deploy_failure)]
    if snap.notes:
        lines += [""] + [h(say(note)) for note in snap.notes]
    if run.state in ("failed", "rolled_back"):
        end = {"settings": lambda: run_end(run, snap), "drift": lambda: [drift_end(run)],
               "repair": lambda: [repair_end(run)], "subscription": lambda: [subscription_end(run)],
               "protoback": lambda: [protoback_end(run)]}.get(run.mode)
        lines += ["", *(end() if end is not None else [t("wizard_failed_hint")])]
    if run.mode == "repair" and snap.report:
        # The report the repair was started from, with its item checked again.
        rest = [item for item in snap.report if item.level != "green"]
        lines += ["", *report_left([item.level for item in rest], whole=snap.report_whole), *([items_block(rest)] if rest else [])]
    return "\n".join(lines)


def scheduled_alert_text(run: WizardRun, snap: StatusSnapshot) -> str:
    if run.mode == "postboot":
        return postboot_alert_text(run, snap)
    if run.state != "succeeded":
        return t("wizard_scheduled_failed", id=run.id, state=state_label(run.state))
    return "\n".join([t("wizard_scheduled_alert", id=run.id), "", items_block(snap.deviations)])


def postboot_alert_text(run: WizardRun, snap: StatusSnapshot) -> str:
    """The report after a boot: which boot (the notes), then the deviations — or that all is
    green (it is sent then only after a safe reboot, or with «всегда»)."""
    lines = [t("wizard_postboot_title", id=run.id)]
    lines += [h(say(note)) for note in snap.notes]
    if run.state != "succeeded":
        lines += ["", t("wizard_scheduled_failed", id=run.id, state=state_label(run.state))]
        return "\n".join(lines)
    counts = snap.counts or {
        level: sum(1 for i in snap.items if i.level == level) for level in ("green", "yellow", "red")
    }
    lines.append(t("wizard_selfcheck_counts", green=counts["green"], yellow=counts["yellow"], red=counts["red"]))
    lines += ["", items_block(snap.deviations) if snap.deviations else t("wizard_postboot_all_green")]
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Keyboards
# --------------------------------------------------------------------------- #
def _row(text: str, data: str) -> list[InlineKeyboardButton]:
    return [InlineKeyboardButton(text=text, callback_data=data)]


def menu_keyboard(*, active: WizardRun | None, daily: bool, postboot: str = "deviations") -> InlineKeyboardMarkup:
    rows = []
    for key in (key for key, mode in MODES.items() if mode.menu):
        rows.append(_row(mode_title(key), f"wiz:start:{key}"))
        if key == "update":
            # Every server, one after another (bot/handlers/admin_fleet.py).
            rows.append(_row(t("btn_fleet"), "flt:menu"))
    if active is not None:
        rows.insert(0, _row(t("btn_wizard_active", id=active.id, mode=mode_title(active.mode)), f"wiz:run:{active.id}"))
    # «🧭 Первичная настройка»: start or resume (services/first_setup.py).
    rows.append(_row(t("btn_wizard_first_setup"), "setup:start"))
    # The certificate's own screen: its runs need the names and the zone it works out.
    rows.append(_row(t("btn_wizard_cert"), "cert:menu"))
    # The decoy site's own screen: its runs need the archive the screen receives.
    rows.append(_row(t("btn_wizard_site"), "site:menu"))
    # The full backup and the restore: the key, the upload and its own key prompt.
    rows.append(_row(t("btn_wizard_backup"), "bkp:menu"))
    # The main server's address: its runs need the addresses the screen works out.
    rows.append(_row(t("btn_wizard_ipchange"), "ipc:menu"))
    # The server's domain: its runs need the names and the zone the screen works out.
    rows.append(_row(t("btn_wizard_domain"), "dom:menu"))
    # The secrets: REALITY's key and shortId (with its grace), the compromise checkboxes; the cores.
    rows.append(_row(t("btn_wizard_reality"), "rea:menu"))
    rows.append(_row(t("btn_wizard_compromise"), "cmp:menu"))
    rows.append(_row(t("btn_wizard_core"), "core:menu"))
    # The OS packages of main and the relays (docs/packages.md).
    rows.append(_row(t("btn_wizard_packages"), "pkg:menu"))
    # «🛰 Relay» opens THE relay screen of the admin panel (no list of its own) — with
    # the wizard as its origin, so its «⬅️ Назад» leads back here (bot/nav.py).
    rows.append(_row(t("btn_wizard_relay"), nav.cb("admin:relays", nav.WIZARD)))
    # The relays' SSH port: back to a held migration, or another port (bot/handlers/ssh_port.py).
    rows.append(_row(t("btn_wizard_relay_ssh_port"), "admin:sshp"))
    rows.append(_row(t("btn_wizard_relay_input_filter"), "admin:rfilt"))
    rows.append(_row(t("btn_wizard_history"), "wiz:hist:0"))
    rows.append(_row(t("btn_wizard_daily_on") if daily else t("btn_wizard_daily_off"), "wiz:sched"))
    # The report after a boot that was not a safe reboot: on a deviation only, or always.
    rows.append(_row(t("btn_wizard_postboot_always") if postboot == "always" else t("btn_wizard_postboot_deviations"),
                     "wiz:pbr"))
    rows.append(_row(t("btn_admin_panel"), "admin:panel"))
    return InlineKeyboardMarkup(inline_keyboard=rows)


def progress_keyboard(run: WizardRun, snap: StatusSnapshot | None = None) -> InlineKeyboardMarkup:
    """While a run moves: only «📄 Лог» — the message updates itself, a second «Обновить»
    or «Применить» would only start nothing or the same run again. A change of the SSH settings
    also waits for the owner's word on the login."""
    asked = ssh_rows(run.id) if ssh_question(snap) is not None else []
    return InlineKeyboardMarkup(inline_keyboard=[*asked, _row(t("btn_wizard_log"), f"wiz:log:{run.id}")])


# The screen a mode is started from: what is left to do after a run is there («🏁 Завершить», «📣
# Разослать «обновите ключ»», the counters), and «⬅️ Назад» leads to the wizard, not to it.
RUN_SCREENS = {
    "cert": ("btn_wizard_cert", "cert:menu"),
    "protocol": ("btn_modules", "admin:modules"),
    "protoback": ("btn_modules", "admin:modules"),
    "site": ("btn_wizard_site", "site:menu"),
    "backup": ("btn_wizard_backup", "bkp:menu"),
    "restore": ("btn_wizard_backup", "bkp:menu"),
    "ipchange": ("btn_wizard_ipchange", "ipc:menu"),
    "domain": ("btn_wizard_domain", "dom:menu"),
    "reality": ("btn_wizard_reality", "rea:menu"),
    "compromise": ("btn_wizard_compromise", "cmp:menu"),
    "core": ("btn_wizard_core", "core:menu"),
    "settings": ("btn_params", "prm:menu"),
    "subscription": ("btn_admin_bundles", "admin:aio"),
}


def subscription_end(run: WizardRun) -> str:
    """After a run that did not switch the subscription: what the server is like now."""
    if run.phase == "plan":
        return t("sub_end_missing" if run.params.get("action") == "on" else "sub_end_unchanged")
    return t("sub_end_back" if run.state == "rolled_back" else "sub_end_failed")


def protoback_end(run: WizardRun) -> str:
    """After «↩️ Вернуть» that did not bring the protocol back: what the server is like now."""
    if run.phase == "plan":
        return t("back_end_unchanged")
    return t("back_end_removed" if run.state == "rolled_back" else "back_end_failed")


def plan_keyboard(run: WizardRun) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            _row(t("btn_wizard_apply"), f"wiz:ok:{run.id}"),
            _row(t("btn_wizard_cancel"), f"wiz:no:{run.id}"),
            _row(t("btn_wizard_log"), f"wiz:log:{run.id}"),
        ]
    )


def repair_rows(run: WizardRun, snap: StatusSnapshot | None) -> list[list[InlineKeyboardButton]]:
    """«🩹 Доделать» under a run that left packages half-done: an upgrade that failed, or any run
    that stopped on what dpkg had not finished before it — its text names the button."""
    if run.state not in ("failed", "rolled_back"):
        return []
    upgrade = run.mode == "packages" and (run.phase == "execute" or run.params.get("repair") == "1") and run.params.get("owner", "none") == "none"
    said = (run.summary, snap.result_text, *(i.text for i in snap.items if i.level == "red")) if snap is not None else (run.summary,)
    if not upgrade and not packages_unfinished(*said):
        return []
    asked = run.params.get("scope") if run.mode == "packages" else None
    scope = asked if asked in ALL_SCOPES else "security"
    listed = next((i.key.partition(":")[2] for i in snap.items if i.key.startswith("fix_remove:")), "") if snap is not None else ""
    return [*remove_row("main", scope, listed), _row(t("btn_packages_repair"), f"pkg:fix:main:{scope}")]


def names_selfcheck(run: WizardRun, snap: StatusSnapshot | None) -> bool:
    """The result sends to «🩺 Самопроверка»: the button is right under it."""
    return snap is not None and run.mode != "selfcheck" and t("wizard_mode_selfcheck") in final_text(run, snap)


def final_keyboard(run: WizardRun, *, artifact: bool = False, backups: list[BackupChoice] | None = None,
                   snap: StatusSnapshot | None = None) -> InlineKeyboardMarkup:
    """The result: its log (and the dump's file), and «⬅️ Назад» to the wizard. The listing of
    «↩️ Откатить версию»: one button per backup the rollback may take."""
    rows = [
        _row(t("btn_wizard_rollback_pick", n=i + 1, when=when(b.created), version=b.version), f"wiz:rb:{run.id}:{i}")
        for i, b in enumerate(backups or []) if b.eligible
    ]
    stopped = snap is not None and stopped_by_check(run, snap)
    if snap is not None and stopped:
        rows += stopped_rows(run, snap)
    if run.mode == "drift":
        rows += drift_end_rows(run)
    rows += report_rows(run, snap)
    if run.mode == "subscription" and run.state == "failed" and run.phase == "plan" and run.params.get("action") == "on":
        # What is missing is put right there.
        rows += [_row(t("btn_wizard_cert"), "cert:menu"), _row(t("btn_modules"), "admin:modules")]
    if retired_only(run) or (run.mode == "repair" and snap is not None and not snap.report_whole) or names_selfcheck(run, snap):
        rows.append(_row(t("wizard_mode_selfcheck"), "wiz:start:selfcheck"))
    rows.append(_row(t("btn_wizard_log"), f"wiz:log:{run.id}"))
    if artifact and not stopped:
        rows.append(_row(t("btn_drift_diff" if run.mode == "drift" else "btn_wizard_artifact"), f"wiz:art:{run.id}"))
    if run.mode in RUN_SCREENS:
        # A protocol switched on in .env: that was the protocols' screen.
        flag = run.mode == "settings" and has_flag(run.params.get("changes", ""))
        label, data = RUN_SCREENS["protocol" if flag else run.mode]
        rows.append(_row(t(label), data))
    rows += repair_rows(run, snap)
    if run.mode == "packages":
        # The reboot it may have left required («🔁 Безопасный ребут») is on that screen.
        rows.append(_row(t("btn_wizard_packages"), "pkg:menu"))
    # The wizard — or its history, when the run was opened from there.
    rows.append(_row(t("btn_wizard_back"), nav.way_out(nav.RUN)))
    return InlineKeyboardMarkup(inline_keyboard=rows)


def history_text(runs: list[WizardRun], page: int, total: int) -> str:
    if not runs:
        return t("wizard_history_empty")
    lines = [t("wizard_history_title", total=total)]
    for run in runs:
        lines.append(f"{STATE_ICONS.get(run.state, '•')} #{run.id} · {h(mode_title(run.mode))} · {h(when(run.created_at))}")
    return "\n".join(lines)


def history_keyboard(runs: list[WizardRun], page: int, has_next: bool) -> InlineKeyboardMarkup:
    rows = [
        _row(f"{STATE_ICONS.get(r.state, '•')} #{r.id} {mode_title(r.mode)}", nav.enter(nav.HISTORY, f"wiz:run:{r.id}")) for r in runs
    ]
    pager: list[InlineKeyboardButton] = []
    if page > 0:
        pager.append(InlineKeyboardButton(text=t("btn_prev"), callback_data=f"wiz:hist:{page - 1}"))
    if has_next:
        pager.append(InlineKeyboardButton(text=t("btn_next"), callback_data=f"wiz:hist:{page + 1}"))
    if pager:
        rows.append(pager)
    rows.append(_row(t("btn_wizard_menu"), "wiz:menu"))
    return InlineKeyboardMarkup(inline_keyboard=rows)


def run_view(run: WizardRun, snap: StatusSnapshot, *, live: bool = True) -> tuple[str, InlineKeyboardMarkup]:
    """The screen of one run, whatever state it is in. *live*: the message is the run's own — the
    notifier moves it on from here (bot/wizard_notifier.py); otherwise it is a still picture."""
    if run.active and run.state == "planned" and run.plan_ready:
        return plan_text(run, snap), plan_keyboard(run)
    if run.active:
        return progress_text(run, snap, tick=0 if live else None), progress_keyboard(run, snap)
    return final_text(run, snap), final_keyboard(run, artifact=snap.artifact is not None, backups=listed_backups(run, snap), snap=snap)


def listed_backups(run: WizardRun, snap: StatusSnapshot) -> list[BackupChoice]:
    """The backups a finished listing run of «↩️ Откатить версию» offers (else none)."""
    if run.mode == "rollback" and run.state == "succeeded" and not snap.deploy_progress:
        return snap.backups
    return []
