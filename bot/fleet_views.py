"""«⬆️ Обновить все серверы»: the screens and the run's one message (bot/handlers/admin_fleet.py,
docs/fleet-update.md)."""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from adapters.bot_releases import BotRelease, version_of
from bot.progress import Step, render_steps
from i18n import t
from services.fleet import (
    CHECK,
    DONE,
    ENDED,
    FAIL,
    NOOP,
    OK,
    PAUSED,
    RUN,
    RUNNING,
    SKIP,
    STOPPED,
    WAIT,
    FleetRun,
    Plan,
    Server,
    NOT_CONFIRMED,
    choice_of,
    is_behind,
)
from services.notices import OK_CALLBACK, with_ok
from utils.formatting import h

NOTES_SHOWN = 1500
NAMES_SHOWN = 12
WARNINGS_SHOWN = 1200


def _row(text: str, data: str) -> list[InlineKeyboardButton]:
    return [InlineKeyboardButton(text=text, callback_data=data)]


def took(minutes: int) -> str:
    return t("fleet_minutes", m=minutes) if minutes < 60 else t("fleet_hours", h=minutes // 60, m=minutes % 60)


def _name(server: Server) -> str:
    return t("fleet_main_name") if server.main else h(server.name)


# ── the screen ───────────────────────────────────────────────────────────────
def menu_text(servers: Sequence[Server], release: BotRelease | None, notice: str = "") -> str:
    lines = [t("fleet_title"), "", t("fleet_about"), ""]
    lines.append(t("fleet_latest", tag=h(release.tag), date=h(release.published or "?")) if release is not None else t("fleet_err_github"))
    lines += ["", *(f"{'🟡' if release is not None and is_behind(s.now, release.tag) else '⚪' if version_of(s.now) is None or release is None else '🟢'} "
                    f"{_name(s)}: {h(s.now)}" for s in servers)]
    if notice:
        lines += ["", notice]
    return "\n".join(lines)


def menu_keyboard(*, notices: bool, relays: bool) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        _row(t("btn_fleet_all"), "flt:all"),
        *([_row(t("btn_fleet_pick"), "flt:pick")] if relays else []),
        _row(t("btn_fleet_notice_on") if notices else t("btn_fleet_notice_off"), f"flt:ntf:{0 if notices else 1}"),
        _row(t("btn_back"), "wiz:menu"),
    ])


def pick_text() -> str:
    return "\n".join([t("fleet_title"), "", t("fleet_pick_text")])


def pick_keyboard(servers: Sequence[Server], picked: Collection[int]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        *(_row(f"{'☑️' if s.id in picked else '⬜'} {t('fleet_main_name') if s.main else s.name} · {s.now}", f"flt:one:{s.id}") for s in servers),
        *([_row(t("btn_fleet_plan"), "flt:plan")] if picked else []),
        _row(t("btn_back"), "flt:menu"),
    ])


# ── the plan ─────────────────────────────────────────────────────────────────
def plan_text(plan: Plan, *, needs_code: bool = False) -> str:
    lines = [t("fleet_plan_title", tag=h(plan.target)), ""]
    number = 0
    for server in plan.servers:
        if server.state == NOOP:
            lines.append(t("fleet_plan_there", name=_name(server), now=h(server.now)))
            continue
        number += 1
        lines.append(t("fleet_plan_line", n=number, name=_name(server), now=h(server.now), then=h(server.then), time=took(server.minutes)))
    main = next((s for s in plan.due if s.main), None)
    if main is not None:
        if plan.after_tag:
            lines += ["", t("fleet_plan_ahead", count=plan.after_tag, tag=h(plan.target))]
        elif plan.after_tag is None:
            lines += ["", t("fleet_plan_ahead_unknown", tag=h(plan.target))]
    if not plan.due:
        return "\n".join([*lines, "", t("fleet_err_nothing", tag=h(plan.target))])
    lines += ["", t("fleet_plan_time", time=took(plan.minutes)), t("fleet_plan_note")]
    if main is not None:
        lines.append(t("fleet_plan_main"))
    lines += ["", t("fleet_plan_code") if needs_code else t("fleet_plan_confirm")]
    return "\n".join(lines)


def go_data(target: str, ids: Collection[int], code: str) -> str:
    """«✅ Обновить» of a plan: the release, the servers and the commits it showed (``Plan.code``)."""
    return f"flt:go:{target}:{choice_of(ids)}:{code}"


def plan_keyboard(plan: Plan, ids: Collection[int]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        *([_row(t("btn_fleet_go"), go_data(plan.target, ids, plan.code))] if plan.due else []),
        _row(t("btn_cancel") if plan.due else t("btn_back"), "flt:menu"),
    ])


# ── the run ──────────────────────────────────────────────────────────────────
STATES = {WAIT: "wait", RUN: "run", CHECK: "run", OK: "ok", NOOP: "ok", SKIP: "skip", FAIL: "fail"}


def _step(run: FleetRun, server: Server) -> Step:
    """A server as a step of the list: its versions, and what runs on it now."""
    name = t("fleet_main_name") if server.main else server.name
    step = Step(str(server.id), f"{name}: {server.now} → {server.then}", STATES.get(server.state, "wait"))
    if server.state in (OK, NOOP):
        step.title = f"{name}: {server.then}"
    if server.state == NOOP:
        step.note = t("fleet_line_there")
    elif server.state == OK and server.started is not None and server.finished is not None:
        step.note = took(max(1, (server.finished - server.started) // 60))
    elif server.state == CHECK:
        step.note = t("fleet_line_traffic")
    elif server.state == RUN and run.doing is not None:
        step.note, step.done, step.total = run.doing
    return step


def _failure(server: Server) -> str:
    if server.why in NOT_CONFIRMED:
        if server.why == "branch":
            return t("fleet_fail_branch", name=_name(server))
        return t({"tag": "fleet_fail_tag", "newtag": "fleet_fail_newtag"}.get(server.why, "fleet_fail_release"), name=_name(server), tag=h(server.then))
    if server.why == "other":
        return t("fleet_fail_other", name=_name(server), now=h(server.now), tag=h(server.then))
    text = t({"traffic": "fleet_fail_traffic", "busy": "fleet_fail_busy", "gone": "fleet_fail_gone"}.get(server.why, "fleet_fail_main" if server.main else "fleet_fail_relay"),
             name=_name(server))
    return text + (f"\n\n{server.detail}" if server.detail else "")


def _warnings(run: FleetRun) -> str:
    """What the updates that went well warn of. All of it, as far as one message holds."""
    lines, left = [], WARNINGS_SHOWN
    for server in run.servers:
        if server.state in (OK, NOOP) and server.detail:
            left -= len(server.detail)
            lines.append(f"<b>{_name(server)}</b>\n{server.detail if left >= 0 else t('fleet_warnings_more')}")
    return "\n\n" + "\n".join(lines) if lines else ""


def _footer(run: FleetRun) -> str:
    server = run.current
    if run.state == STOPPED and server is not None:
        return _failure(server) if server.why in NOT_CONFIRMED else f"{_failure(server)}\n\n{t('fleet_run_choose')}"
    if run.state == PAUSED:
        return t("fleet_run_paused", count=run.left)
    if run.state == ENDED:
        return t("fleet_run_ended")
    if run.state == DONE:
        return t("fleet_run_done_skipped") if any(s.state == SKIP for s in run.servers) else t("fleet_run_done")
    if run.stop_after:
        return t("fleet_run_stops")
    return t("fleet_run_restart") if server is not None and server.main else t("fleet_run_note")


def run_view(run: FleetRun) -> tuple[str, list[Step], str]:
    """The run for bot/progress.py: the title, the servers, the footer."""
    return t("fleet_run_title", tag=h(run.target)), [_step(run, server) for server in run.servers], _footer(run) + _warnings(run)


def run_text(run: FleetRun) -> str:
    title, steps, footer = run_view(run)
    return render_steps(title, steps, footer=footer)


def run_keyboard(run: FleetRun) -> InlineKeyboardMarkup:
    server, back = run.current, _row(t("btn_back"), "flt:menu")
    if run.state == RUNNING:
        rows = []
        if run.left and server is not None:
            rows.append(_row(t("btn_fleet_no_stop"), f"flt:stp:{run.id}:0") if run.stop_after else _row(t("btn_fleet_stop"), f"flt:stp:{run.id}:1"))
        if server is not None and server.main and server.wizard_run is not None:
            rows.append(_row(t("btn_wizard_log"), f"wiz:log:{server.wizard_run}"))
        return InlineKeyboardMarkup(inline_keyboard=rows)
    if run.state == STOPPED and server is not None and server.why in NOT_CONFIRMED:
        return InlineKeyboardMarkup(inline_keyboard=[_row(t("btn_fleet_end"), f"flt:end:{run.id}")])
    if run.state == STOPPED:
        rows = [_row(t("btn_fleet_retry"), f"flt:rty:{run.id}")]
        if run.left:
            rows.append(_row(t("btn_fleet_skip"), f"flt:skp:{run.id}"))
        if server is not None and not server.main:
            rows.append(_row(t("btn_wizard_log"), f"admin:relay:{server.id}:ag:log"))
        return InlineKeyboardMarkup(inline_keyboard=[*rows, _row(t("btn_fleet_end"), f"flt:end:{run.id}")])
    if run.state == PAUSED:
        return InlineKeyboardMarkup(inline_keyboard=[_row(t("btn_fleet_continue"), f"flt:rty:{run.id}"), _row(t("btn_fleet_end"), f"flt:end:{run.id}")])
    return with_ok(InlineKeyboardMarkup(inline_keyboard=[back]))


# ── the notice of a release ──────────────────────────────────────────────────
def release_notes(body: str, limit: int = NOTES_SHOWN) -> str:
    """The Russian text of docs/releases/vX.Y.Z.md without its marks of Markdown, shortened at a
    line's end."""
    text = re.sub(r"<!--.*?-->", "", body.replace("\r\n", "\n"), flags=re.S)
    lines: list[str] = []
    for raw in text.split("\n"):
        line = raw.strip()
        if line.startswith("## "):
            continue   # the number and the date are in the notice's own title
        line = re.sub(r"^>\s?", "", line)
        line = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", line)
        heading = re.fullmatch(r"#{3,6}\s+(.+)", line)
        line = re.sub(r"^[*-]\s+", "• ", line)
        line = re.sub(r"\*\*(.+?)\*\*", r"\1", line).replace("`", "")
        shown = f"<b>{h(heading[1].replace('`', ''))}</b>" if heading else h(line)
        if shown or (lines and lines[-1]):
            lines.append(shown)
    out: list[str] = []
    size = 0
    for line in lines:
        if size + len(line) + 1 > limit:
            return "\n".join([*out, "…"]).strip()
        out.append(line)
        size += len(line) + 1
    return "\n".join(out).strip()


def notice_text(release: BotRelease, behind: Sequence[Server]) -> str:
    names = [f"{_name(s)} ({h(s.now)})" for s in behind[:NAMES_SHOWN]]
    if len(behind) > NAMES_SHOWN:
        names.append("…")
    notes = release_notes(release.body)
    lines = [t("fleet_notice_title", tag=h(release.tag)), "", t("fleet_notice_behind", names=", ".join(names))]
    if notes:
        lines += ["", notes]
    return "\n".join([*lines, "", t("fleet_notice_off")])


def notice_keyboard(release: BotRelease, behind: Sequence[Server]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        _row(t("btn_fleet_all"), "flt:all"),
        *([_row(t("btn_fleet_pick"), "flt:pick")] if len(behind) > 1 else []),
        *([[InlineKeyboardButton(text=t("btn_fleet_notes"), url=release.url)]] if release.url else []),
        _row(t("btn_fleet_later"), OK_CALLBACK),
    ])
