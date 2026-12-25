"""«🗓 Расписание», the maintenance window's list and «🕒 Часовой пояс» (docs/timezone.md): texts
and keyboards. Every time here is shown in the display zone with UTC beside it — these are the
times somebody plans by; the timers themselves are in UTC (utils/display_time.py).

The section is opened from «🛠 Обслуживание», the packages or «🔒 Кто ставит security»: every
button keeps which (bot/nav.py), and the way out of all three screens leads there."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot import nav
from bot.packages_views import window_text
from i18n import t
from services.packages import WINDOW_HOURS, PackagesSettings
from services.relay_reboot import reboot_days
from services.schedule import DailyTimer, RebootSlot, nearest_free, window_conflicts
from utils.display_time import (
    DATETIME,
    DAY_TIME,
    TIME,
    clock,
    clock_range,
    local_minute,
    offset_zone,
    when,
    zone,
    zone_label,
)
from utils.formatting import code, h

# The offsets on the buttons (minutes); any other one, or a zone's name, is typed.
OFFSETS = tuple(hours * 60 for hours in (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12))
STARTS_IN_ROW = 4


def _row(text: str, data: str) -> list[InlineKeyboardButton]:
    return [nav.button(text, data)]


def _exit() -> list[InlineKeyboardButton]:
    """Back where the section was opened from, and it says where that is."""
    from_packages = nav.opened_from(nav.SCHEDULE, nav.PACKAGES)
    return _row(t("btn_packages_exit" if from_packages else "btn_back"), nav.way_out(nav.SCHEDULE))


def _rows(buttons: Sequence[InlineKeyboardButton], width: int) -> list[list[InlineKeyboardButton]]:
    return [list(buttons[i:i + width]) for i in range(0, len(buttons), width)]


# ── the maintenance window ───────────────────────────────────────────────────
def _names(slots: Sequence[RebootSlot]) -> str:
    return ", ".join(h(slot.name) for slot in slots[:8]) + (" …" if len(slots) > 8 else "")


def conflict_line(settings: PackagesSettings, slots: Sequence[RebootSlot]) -> str:
    """"" — the window meets no reboot."""
    busy = window_conflicts(settings.window_start, settings.window_hours, slots)
    if not busy:
        return ""
    free = nearest_free(settings.window_start, settings.window_hours, slots)
    line = t("sched_conflict", names=_names(busy))
    return line if free is None else line + " " + t(
        "sched_conflict_free", window=clock_range(free * 60, settings.window_hours * 60))


def window_screen(settings: PackagesSettings, hours: int, slots: Sequence[RebootSlot],
                  notice: str = "") -> tuple[str, InlineKeyboardMarkup]:
    """Every start for a window of *hours*, by the local clock; ⛔ — it meets a reboot."""
    lines = [t("window_title"), "", t("window_now", window=window_text(settings))]
    conflict = conflict_line(settings, slots)
    lines += [conflict] if conflict else []
    lines += ["", t("window_hint", zone=zone_label())]
    if notice:
        lines += ["", notice]
    lengths = [nav.button(("• " if x == hours else "") + t("btn_window_hours", hours=x), f"pkg:wl:{x}")
               for x in WINDOW_HOURS]
    starts = []
    for start in sorted(range(24), key=lambda s: local_minute(s * 60)):
        mark = "✅ " if (start, hours) == (settings.window_start, settings.window_hours) else ""
        if window_conflicts(start, hours, slots):
            mark = "⛔ "
        starts.append(nav.button(mark + clock(start * 60, label=False), f"pkg:ws:{start}:{hours}"))
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=[
        lengths, *_rows(starts, STARTS_IN_ROW),
        _row(t("btn_schedule_screen"), "sched:menu"), _exit()])


# ── «🗓 Расписание» ──────────────────────────────────────────────────────────
def _slot_line(slot: RebootSlot) -> str:
    name = h(slot.name) + (f" ({t('sched_carries')})" if slot.carries else "")
    if not slot.known:
        return t("sched_reboot_unknown", name=name)
    if not slot.minutes:
        return t("sched_reboot_none", name=name)
    line = t("sched_reboot_line", name=name, time=" → ".join(clock(m) for m in slot.minutes))
    return line + (t("sched_reboot_next", next=when(slot.next_run, DAY_TIME, label=False)) if slot.next_run else "")


def schedule_screen(settings: PackagesSettings, mode: str, slots: Sequence[RebootSlot], backup: str,
                    daily: Sequence[DailyTimer], notice: str = "", geo: str = "") -> tuple[str, InlineKeyboardMarkup]:
    """*mode*: the packages mode in words; *backup*: :func:`backup_line`; *geo*: the update of the geo
    files in words, "" while the bot does not give them out."""
    conflict = conflict_line(settings, slots)
    lines = [t("sched_title"), t("sched_zone", zone=h(zone_name())), "",
             t("sched_window", window=window_text(settings), mode=mode)]
    lines += [conflict] if conflict else []
    lines += ["", t("sched_reboots", days=reboot_days(0)), *(_slot_line(slot) for slot in slots), "", backup]
    lines += [t("sched_geo", schedule=geo)] if geo else []
    lines += ["", t("sched_daily")]
    lines += [t("sched_daily_line", what=t(f"sched_daily_{timer.key}"), when=clock_range(timer.minute, timer.spread))
              for timer in daily]
    if notice:
        lines += ["", notice]
    rows = [_row(t("btn_schedule_fix"), "sched:fix")] if conflict else []
    rows += [_row(t("btn_packages_window"), "pkg:win"), _row(t("btn_timezone"), "tz:menu"),
             _row(t("btn_schedule_reload"), "sched:menu"), _exit()]
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


def backup_line(every_hours: int, last: str | None, following: datetime | None) -> str:
    """*every_hours* 0: the scheduled backup is off."""
    if every_hours <= 0:
        return t("sched_backup_off")
    line = t("sched_backup", hours=every_hours, last=when(last, empty="—"))
    return line if following is None else line + t("sched_backup_next", next=when(following, utc=True))


# ── «🕒 Часовой пояс» ────────────────────────────────────────────────────────
def zone_name() -> str:
    """The zone as it is stored, and its label when that says more: ``UTC+3 (MSK)``."""
    label = zone_label()
    return zone().key if label == zone().key else f"{zone().key} ({label})"


def zone_screen(notice: str = "") -> tuple[str, InlineKeyboardMarkup]:
    now = datetime.now(UTC)
    lines = [t("tz_title"), "", t("tz_now", zone=code(zone_name()), time=when(now), utc=now.strftime(DATETIME)),
             "", t("tz_hint")]
    if notice:
        lines += ["", notice]
    buttons = []
    for minutes in OFFSETS:
        choice = offset_zone(minutes)
        mark = "✅ " if choice.key == zone().key else ""
        text = f"{mark}{choice.key} · {now.astimezone(choice.tz).strftime(TIME)}"
        buttons.append(nav.button(text, f"tz:set:{minutes}"))
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=[
        *_rows(buttons, 2), _row(t("btn_timezone_other"), "tz:other"), _row(t("btn_schedule_screen"), "sched:menu"), _exit()])


def zone_cancel_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[_row(t("btn_cancel"), "tz:menu")])
