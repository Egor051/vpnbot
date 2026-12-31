"""Texts and keyboards of «⚙️ Параметры» (bot/handlers/admin_params.py, docs/parameters.md)."""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot import nav
from config.settings_catalog import (
    BOOL,
    BYTES,
    CHOICE,
    DAY,
    DAYS,
    GROUPS,
    HOURS,
    INT,
    PARAMETERS,
    PERCENT,
    SECONDS,
    SUBSCRIPTION,
    TEXT,
    Parameter,
)
from i18n import t
from models.dto import WizardRun
from repositories.protocol_modules import PROTOCOL_DISPLAY
from services.settings_param import FLAGS, SettingsChange, SettingsChanges
from services.settings_params import HistoryEntry, ParamState, ParamsView, canonical, spell
from services.wizard import StatusSnapshot
from utils.display_time import when
from utils.formatting import code, h

_SECOND_UNITS = ((86400, "d"), (3600, "h"), (60, "m"), (1, "s"))
_MEGABYTE, _KILOBYTE = 1_000_000, 1_000
_PER_ROW = 3
# Of a hand-written value a history line shows this much; a page of the history leaves room for
# its title in Telegram's 4096 characters (a run that changes every parameter takes some 3000).
RAW_SHOWN = 40
HISTORY_PAGE_CHARS = 3600


def _row(text: str, data: str) -> list[InlineKeyboardButton]:
    return [InlineKeyboardButton(text=text, callback_data=data)]


# ── values ────────────────────────────────────────────────────────────────────


def duration(seconds: int) -> str:
    """5400 → «1 ч 30 мин»."""
    parts = []
    for size, unit in _SECOND_UNITS:
        count, seconds = divmod(seconds, size)
        if count:
            parts.append(t(f"param_unit_{unit}", n=count))
    return " ".join(parts) or t("param_unit_s", n=0)


def number(param: Parameter, value: int) -> str:
    if value == 0 and param.zero:
        return t(f"param_zero_{param.zero}")
    if param.unit == SECONDS:
        return duration(value)
    if param.unit == HOURS:
        return duration(value * 3600)
    if param.unit == DAY:
        return t("param_unit_d", n=value)
    if param.unit == PERCENT:
        return t("param_unit_pct", n=value)
    if param.unit == BYTES:
        for size, unit in ((_MEGABYTE, "mb"), (_KILOBYTE, "kb")):
            if value % size == 0:
                return t(f"param_unit_{unit}", n=value // size)
        return t("param_unit_b", n=value)
    return str(value)


def value_text(param: Parameter, value: str | None) -> str:
    """A value of .env (spelled canonically) in the reader's words; None: one the bot refuses."""
    if value is None:
        return t("param_value_bad")
    if param.kind == INT:
        return number(param, int(value))
    if param.kind == BOOL:
        return t("param_on") if value == "true" else t("param_off")
    if param.kind == DAYS:
        return t("param_days_before", days=value.replace(",", ", ")) if value else t("param_days_none")
    if param.kind == CHOICE and param.name == "WARP_SPLIT_FEEDS_MODE":
        return t(f"param_choice_{value}")
    return value


def name_of(key: str) -> str:
    if key in FLAGS:
        return t("param_flag", label=PROTOCOL_DISPLAY.get(FLAGS[key], FLAGS[key]))
    return t(PARAMETERS[key].text_key)


def range_text(param: Parameter) -> str:
    if param.kind == INT:
        low = max(param.minimum, param.floor)
        text = f"{number(param, low or 1) if param.zero else number(param, low)} – {number(param, param.maximum)}"
        return t("param_range_or_zero", zero=number(param, 0), range=text) if param.zero and param.minimum == 0 else text
    if param.kind == DAYS:
        return t("param_range_days", low=param.minimum, high=param.maximum)
    if param.kind == TEXT:
        return t("param_range_text", n=param.maximum)
    if param.kind == BOOL:
        return f"{t('param_on')} / {t('param_off')}"
    return ", ".join(value_text(param, choice) for choice in param.choices)


# ── the screens ───────────────────────────────────────────────────────────────


def _draft_row(view: ParamsView) -> list[list[InlineKeyboardButton]]:
    return [_row(t("btn_param_draft", n=len(view.drafted)), "prm:draft")] if view.drafted else []


def menu_text(view: ParamsView, notice: str | None = None) -> str:
    lines = [t("param_title")]
    if notice:
        lines += ["", notice]
    lines += ["", t("param_intro")]
    changed = sum(state.changed for state in view.states.values())
    lines += ["", t("param_changed_count", n=changed) if changed else t("param_changed_none")]
    if view.drafted:
        lines.append(t("param_draft_waits", n=len(view.drafted)))
    lines += ["", t("param_elsewhere")]
    if view.active is not None:
        lines += ["", t("wizard_active_line", id=view.active.id, mode=h(t(f"wizard_mode_{view.active.mode}")))]
    return "\n".join(lines)


def menu_keyboard(view: ParamsView) -> InlineKeyboardMarkup:
    groups = [InlineKeyboardButton(text=t(f"param_group_{group}"), callback_data=f"prm:g:{group}") for group in GROUPS]
    rows = [groups[i:i + 2] for i in range(0, len(groups), 2)]
    rows += _draft_row(view)
    if view.history:
        rows.append(_row(t("btn_param_history"), "prm:hist"))
    # What has a wizard of its own: the address, the domain, the certificate, the port, the protocols.
    rows.append([InlineKeyboardButton(text=t("btn_wizard_ipchange"), callback_data=nav.enter(nav.PARAMS, "ipc:menu")),
                 InlineKeyboardButton(text=t("btn_wizard_domain"), callback_data=nav.enter(nav.PARAMS, "dom:menu"))])
    rows.append([InlineKeyboardButton(text=t("btn_wizard_cert"), callback_data=nav.enter(nav.PARAMS, "cert:menu")),
                 InlineKeyboardButton(text=t("btn_wizard_relay_ssh_port"), callback_data=nav.enter(nav.PARAMS, "admin:sshp"))])
    rows.append(_row(t("btn_modules"), nav.enter(nav.PARAMS, "admin:modules")))
    rows.append(_row(t("btn_cert_back"), "admin:panel"))
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _state_value(state: ParamState) -> str:
    text = h(value_text(state.param, state.value))
    return f"{text} → <b>{h(value_text(state.param, state.draft))}</b>" if state.drafted else f"<b>{text}</b>"


def group_text(view: ParamsView, group: str, notice: str | None = None) -> str:
    lines = [f"<b>{h(t(f'param_group_{group}'))}</b>"]
    if notice:
        lines += ["", notice]
    lines += ["", h(t(f"param_group_{group}_about")), ""]
    states = view.group(group)
    for state in states:
        mark = "📝" if state.drafted else "✏️" if state.changed else "•"
        factory = t("param_factory_short", value=h(value_text(state.param, state.factory))) if state.changed else ""
        lines.append(f"{mark} {h(t(state.param.text_key))}: {_state_value(state)}{factory}")
    if any(state.changed for state in states):
        lines += ["", t("param_mark_hint")]
    return "\n".join(lines)


def group_keyboard(view: ParamsView, group: str) -> InlineKeyboardMarkup:
    states = view.group(group)
    rows = [_row(t(state.param.text_key), f"prm:p:{state.param.name}") for state in states]
    rows += _draft_row(view)
    if any(state.raw is not None and not state.resetting for state in states):
        rows.append(_row(t("btn_param_reset_group"), f"prm:rstg:{group}"))
    rows.append(_row(t("btn_cert_back"), "prm:menu"))
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _restarts(services: tuple[str, ...]) -> str:
    return t("param_restarts_subscription") if SUBSCRIPTION in services else t("param_restarts_bot")


def card_text(state: ParamState, facts: str = "") -> str:
    """*facts*: what to know before the value is changed."""
    param = state.param
    lines = [f"<b>{h(t(param.text_key))}</b>", "", h(t(param.about_key))]
    if facts:
        lines += ["", facts]
    lines += ["", t("param_now", value=h(value_text(param, state.value)))]
    if state.drafted:
        lines.append(t("param_drafted", value=h(value_text(param, state.draft))))
    lines += [
        t("param_factory", value=h(value_text(param, state.factory))),
        t("param_range", range=h(range_text(param))),
        _restarts(param.services),
        t("param_variable", name=code(param.name)),
    ]
    return "\n".join(lines)


def card_keyboard(view: ParamsView, state: ParamState) -> InlineKeyboardMarkup:
    param = state.param
    options = [spell(preset) for preset in param.presets]
    if param.kind == BOOL:
        options = ["true", "false"]
    elif param.kind == CHOICE:
        options = list(param.choices)
    chosen = state.draft if state.drafted else state.value
    buttons = [InlineKeyboardButton(text=("✅ " if option == chosen else "") + value_text(param, option), callback_data=f"prm:v:{param.name}:{option}")
               for option in options]
    per_row = 1 if param.kind == DAYS else _PER_ROW
    rows = [buttons[i:i + per_row] for i in range(0, len(buttons), per_row)]
    if param.kind in (INT, DAYS, TEXT):
        rows.append(_row(t("btn_param_type"), f"prm:in:{param.name}"))
    if state.raw is not None and not state.resetting:
        rows.append(_row(t("btn_param_reset"), f"prm:rst:{param.name}"))
    rows += _draft_row(view)
    rows.append(_row(t("btn_cert_back"), f"prm:g:{param.group}"))
    return InlineKeyboardMarkup(inline_keyboard=rows)


def ask_text(param: Parameter) -> str:
    """«Отправьте …» of a typed value."""
    hint = {SECONDS: "param_ask_seconds", HOURS: "param_ask_hours", BYTES: "param_ask_bytes"}.get(param.unit, "param_ask_number")
    if param.kind == DAYS:
        hint = "param_ask_days"
    elif param.kind == TEXT:
        hint = "param_ask_text"
    return "\n".join([t("param_ask", name=h(t(param.text_key))), t(hint), t("param_range", range=h(range_text(param)))])


def ask_keyboard(param: Parameter) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[_row(t("btn_cert_cancel"), f"prm:p:{param.name}")])


def _change_line(key: str, before: str, after: str) -> str:
    return f"• {h(name_of(key))}: {h(before)} → <b>{h(after)}</b>"


def draft_text(view: ParamsView, notice: str | None = None) -> str:
    lines = [t("param_draft_title")]
    if notice:
        lines += ["", notice]
    if not view.drafted:
        return "\n".join([*lines, "", t("param_draft_empty")])
    lines.append("")
    for state in view.drafted:
        param = state.param
        lines.append(_change_line(param.name, value_text(param, state.value), value_text(param, state.draft))
                     + (t("param_as_factory") if state.resetting else ""))
    services = tuple({service for state in view.drafted for service in state.param.services})
    lines += ["", _restarts(services), t("param_draft_hint")]
    return "\n".join(lines)


def draft_keyboard(view: ParamsView) -> InlineKeyboardMarkup:
    rows = []
    if view.drafted:
        rows = [_row(t("btn_wizard_apply"), f"prm:go:{view.tag}"), _row(t("btn_param_drop"), "prm:drop")]
    rows.append(_row(t("btn_cert_back"), "prm:menu"))
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _raw_text(key: str, raw: str | None) -> str:
    """What .env said (None: no such line) in the reader's words."""
    if key in FLAGS:
        return t("param_on") if raw == "true" else t("param_off")
    param = PARAMETERS[key]
    value = canonical(param, raw, spell(param.default))
    # Written by hand in a form the buttons do not have: as .env said it.
    return value_text(param, value) if value is not None or not raw else raw[:RAW_SHOWN]


def changes_lines(changes: tuple[SettingsChange, ...]) -> list[str]:
    return [_change_line(c.key, _raw_text(c.key, c.before), _raw_text(c.key, c.after)) + (t("param_as_factory") if c.after is None else "")
            for c in changes if c.key in PARAMETERS or c.key in FLAGS]


def _entry_text(entry: HistoryEntry) -> str:
    return "\n".join([f"<b>{h(when(entry.at))}</b>", *changes_lines(entry.changes)])


def _history_pages(view: ParamsView) -> list[list[HistoryEntry]]:
    """The changes by the message that holds them: a run may change every parameter, and each one
    that has a button here is shown whole."""
    pages: list[list[HistoryEntry]] = [[]]
    size = 0
    for entry in view.history:
        length = len(_entry_text(entry)) + 2
        if pages[-1] and size + length > HISTORY_PAGE_CHARS:
            pages.append([])
            size = 0
        pages[-1].append(entry)
        size += length
    return pages


def history_screen(view: ParamsView, page: int = 0) -> tuple[str, InlineKeyboardMarkup]:
    pages = _history_pages(view)
    page = min(max(page, 0), len(pages) - 1)
    title = t("param_history_title") + (f" · {page + 1}/{len(pages)}" if len(pages) > 1 else "")
    text = "\n\n".join([title, *map(_entry_text, pages[page])] if view.history else [title, t("param_history_empty")])
    rows = [_row(t("btn_param_undo", when=when(entry.at)), f"prm:undo:{entry.run_id}")
            for entry in pages[page] if any(change.key in PARAMETERS for change in entry.changes)]
    pager = []
    if page > 0:
        pager.append(InlineKeyboardButton(text=t("btn_prev"), callback_data=f"prm:hist:{page - 1}"))
    if page < len(pages) - 1:
        pager.append(InlineKeyboardButton(text=t("btn_next"), callback_data=f"prm:hist:{page + 1}"))
    if pager:
        rows.append(pager)
    rows.append(_row(t("btn_cert_back"), "prm:menu"))
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


def undo_notice(left: tuple[str, ...]) -> str | None:
    """What «↩️ Вернуть» could not bring back, by name."""
    return t("param_undo_left", names=h(", ".join(map(name_of, left)))) if left else None


# ── a run ─────────────────────────────────────────────────────────────────────


def run_changes(settings: SettingsChanges | None) -> list[str]:
    """What the run changes, for its messages (bot/wizard_views.py)."""
    return ["", *changes_lines(settings.changes)] if settings is not None and settings.changes else []


def run_end(run: WizardRun, snap: StatusSnapshot) -> list[str]:
    """After a run that did not apply: what the server is like now and which button to press."""
    settings = snap.settings
    if settings is not None and settings.protocol:
        label = PROTOCOL_DISPLAY.get(settings.protocol, settings.protocol)
        return [t("param_end_not_installed", label=h(label))]
    if run.state == "rolled_back":
        return [t("param_end_rolled_back")]
    if run.phase == "plan":
        return [t("param_end_unchanged")]
    return [t("param_end_failed")]
