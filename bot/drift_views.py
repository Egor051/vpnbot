"""Texts and keyboards of «⚠️ Что разошлось» (services/drift.py, docs/drift.md).

The findings that stopped an update before any change: per item the file, what the server has,
what the repository has and what each choice does. A relay's failed update shows the same texts
without the choices (:func:`stops_text`). deploy.sh's own words are English: they are the
technical details.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from i18n import resolve_locale, t
from models.dto import WizardRun
from services.deploy_stops import CI_CODES, VERSION_CODES, DeployStop
from services.drift import accepted
from services.host_check import HostCheckReport
from services.service_text import shown_length, with_source
from services.wizard import StatusSnapshot
from utils.display_time import when
from utils.formatting import code, h

# Telegram takes 4096 characters of a message; the rest of the screen needs the difference.
MAX_LIST_CHARS = 3000
MAX_LINE_CHARS = 90
MAX_LINES = 2
MAX_NAME_CHARS = 34


def _row(text: str, data: str) -> list[InlineKeyboardButton]:
    return [InlineKeyboardButton(text=text, callback_data=data)]


def _cut(line: str) -> str:
    return line if len(line) <= MAX_LINE_CHARS else line[: MAX_LINE_CHARS - 1] + "…"


def _side(title: str, lines: Sequence[str]) -> list[str]:
    return [t(title), *(code(_cut(line)) for line in lines[:MAX_LINES])] if lines else []


def _ci_lines(stop: DeployStop) -> list[str]:
    """The jobs that failed and the link to the run."""
    lines = [t("stop_ci_jobs", jobs=h(", ".join(stop.repo)))] if stop.repo else []
    return [*lines, f'<a href="{h(stop.run_url)}">{h(t("stop_ci_link"))}</a>'] if stop.run_url else lines


def item_lines(number: int, stop: DeployStop, *, choices: bool, kept: Mapping[str, str]) -> list[str]:
    lines = [f"<b>{number}. {t(f'stop_{stop.code}')}</b>"]
    if stop.code in CI_CODES:
        lines += _ci_lines(stop)
    else:
        if stop.file:
            lines.append(code(stop.file))
        lines += _side("drift_on_host", stop.host) + _side("drift_in_repo", stop.repo)
    if choices and stop.fixable:
        lines.append(t("drift_fix_line", text=t(f"stop_{stop.code}_fix")))
    if choices and stop.keepable:
        lines.append(t("drift_keep_line", text=t(f"stop_{stop.code}_keep")))
        if stop.accept in kept:
            lines.append(t("drift_kept_before", when=h(when(kept[stop.accept]))))
    note = f"stop_{stop.code}_note"
    if not (choices and stop.fixable) and t(note) != note:
        lines.append(t(note))
    return lines


def _said(stops: Sequence[DeployStop]) -> str:
    """deploy.sh's words for what stopped it, as the technical details (English: as they are)."""
    words = [f"{stop.code}: {stop.text}" for stop in stops if stop.text]
    if not words:
        return ""
    if resolve_locale() == "en":
        return "\n".join(["", *(h(_cut(line)) for line in words)])
    return h(with_source("", words))


def stops_text(stops: Sequence[DeployStop], *, choices: bool = False, kept: Mapping[str, str] | None = None) -> str:
    """Every finding that fits, one block each."""
    said = _said(stops)
    room = MAX_LIST_CHARS - shown_length(said)   # the English details are part of the message
    blocks: list[str] = []
    for number, stop in enumerate(stops, 1):
        block = "\n".join(item_lines(number, stop, choices=choices, kept=kept or {}))
        if blocks and shown_length("\n\n".join([*blocks, block])) > room:
            break
        blocks.append(block)
    if len(blocks) < len(stops):
        blocks.append(t("drift_more", n=len(stops) - len(blocks)))
    return "\n\n".join(blocks) + said


def stopped_text(run: WizardRun, snap: StatusSnapshot) -> str:
    """The screen of an update a check stopped."""
    assert snap.deploy_failure is not None
    stops = snap.deploy_failure.stops
    keep = accepted(run, stops) is not None
    fix = any(stop.fixable for stop in stops)
    hints = [t("drift_hint_fix")] if fix else []
    if keep:
        hints.append(t("drift_hint_keep"))
    elif any(stop.keepable for stop in stops):
        hints.append(t("drift_hint_keep_later"))
    about_version = [stop.code in VERSION_CODES for stop in stops]
    parts = [t("drift_title", id=run.id)]
    if not any(about_version):
        parts.append(t("drift_count", n=len(stops)))
    parts.append(stops_text(stops, choices=True, kept=snap.kept))
    if hints or not all(about_version):  # the note of such an item says what to do
        parts.append("\n".join(hints or [t("drift_hint_none")]))
    return "\n\n".join(parts)


def _name(stop: DeployStop) -> str:
    name = stop.file.rstrip("/").rsplit("/", 1)[-1]
    return name if len(name) <= MAX_NAME_CHARS else name[: MAX_NAME_CHARS - 1] + "…"


def stopped_rows(run: WizardRun, snap: StatusSnapshot) -> list[list[InlineKeyboardButton]]:
    assert snap.deploy_failure is not None
    stops = snap.deploy_failure.stops
    fixes = [stop for stop in stops if stop.fixable]
    rows = [
        _row(t("btn_drift_fix", name=_name(stop)) if len(stops) > 1 else t("btn_drift_fix_one"), f"drf:fix:{run.id}:{stop.hash}")
        for stop in fixes
    ]
    if accepted(run, stops) is not None:
        rows.append(_row(t("btn_drift_keep"), f"drf:keep:{run.id}"))
    if any(stop.code == "env_optimize" for stop in stops):
        rows.append(_row(t("btn_repair_optimize"), "rpr:opt"))
    if snap.artifact is not None:
        rows.append(_row(t("btn_drift_diff"), f"wiz:art:{run.id}"))
    rows.append(_row(t("btn_drift_again"), "wiz:start:update"))
    return rows


def keep_text(run: WizardRun, stops: Sequence[DeployStop], *, needs_code: bool = False) -> str:
    items = [f"• {t(f'stop_{stop.code}')}" + (f" — {code(stop.file)}" if stop.file else "") for stop in stops]
    lines = [t("drift_keep_title"), "", *items, "", t("drift_keep_note")]
    return "\n".join([*lines, "", t("wizard_update_confirm_code") if needs_code else t("drift_keep_confirm")])


def keep_keyboard(run_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        _row(t("btn_relay_update_confirm"), f"drf:kgo:{run_id}"),
        _row(t("btn_back"), f"wiz:run:{run_id}"),
    ])


# --------------------------------------------------------------------------- #
# A run of the drift mode
# --------------------------------------------------------------------------- #
def drift_end_rows(run: WizardRun) -> list[list[InlineKeyboardButton]]:
    """After a fix: on with the update; the rest of the list, when the fix came from one."""
    origin = run.params.get("origin", "0")
    done = run.state == "succeeded"
    rows = [_row(t("btn_drift_continue" if done else "btn_drift_again"), "wiz:start:update")]
    if origin.isdigit() and int(origin) > 0:
        rows.append(_row(t("btn_drift_list"), f"wiz:run:{origin}"))
    return rows


def drift_end(run: WizardRun) -> str:
    return t("drift_rolled_back" if run.state == "rolled_back" else "drift_not_fixed")


def ssh_rows(run_id: int) -> list[list[InlineKeyboardButton]]:
    return [_row(t("btn_drift_ssh_ok"), f"drf:ssh:{run_id}:1"), _row(t("btn_drift_ssh_back"), f"drf:ssh:{run_id}:0")]


# --------------------------------------------------------------------------- #
# The host check's alert
# --------------------------------------------------------------------------- #
def host_alert_keyboard(report: HostCheckReport) -> InlineKeyboardMarkup:
    """One «🔧 Привести» per file the drift mode can put right, and the whole list as a file."""
    rows: list[list[InlineKeyboardButton]] = []
    seen: set[tuple[str, str]] = set()
    for row in report.findings:
        if not row.fixable or (row.stop_code, row.path) in seen or len(rows) >= 8:
            continue
        seen.add((row.stop_code, row.path))
        rows.append(_row(t("btn_drift_fix", name=_name(DeployStop(code=row.stop_code, file=row.path))), f"drf:hc:{row.digest}"))
    rows.append(_row(t("btn_drift_host_list"), "drf:hcl"))
    return InlineKeyboardMarkup(inline_keyboard=rows)
