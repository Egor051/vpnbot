"""Texts and keyboards of «🔧 Починить» (services/repair.py, docs/repair.md): the buttons under a
report of the self-check, the screen of a failed unit, the end of a repair."""

from __future__ import annotations

from collections.abc import Sequence

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from i18n import t
from models.dto import WizardRun
from services.repair import LEGACY_ENV, NETPLAN, SCREENS, Offer, offers
from services.settings_param import decode
from services.wizard import FailedUnit, StatusSnapshot
from config.settings_catalog import RETIRED
from utils.formatting import code

MAX_UNIT_ROWS = 6
MAX_UNIT_NAME = 34
REPORT_MODES = ("selfcheck", "postboot", "repair")
_SCREEN_ROWS = {
    "cert": ("btn_wizard_cert", "cert:menu"),
    "reboot": ("wizard_mode_reboot", "wiz:start:reboot"),
    "core": ("btn_wizard_core", "core:menu"),
}


def _row(text: str, data: str) -> list[InlineKeyboardButton]:
    return [InlineKeyboardButton(text=text, callback_data=data)]


def _name(unit: str) -> str:
    return unit if len(unit) <= MAX_UNIT_NAME else unit[: MAX_UNIT_NAME - 1] + "…"


def _offer_row(run_id: int, offer: Offer) -> list[InlineKeyboardButton]:
    if offer.unit is not None:
        managed = offer.unit.cls == "managed"
        return _row(t("btn_repair_unit_start" if managed else "btn_repair_unit_why", unit=_name(offer.unit.name)),
                    f"rpr:{'us' if managed else 'unit'}:{run_id}:{offer.index}")
    if offer.what in SCREENS:
        label, data = _SCREEN_ROWS[offer.what]
        return _row(t(label), data)
    if offer.what == LEGACY_ENV:
        return _row(t("btn_repair_legacy_env"), f"rpr:env:{run_id}")
    if offer.what == NETPLAN:
        return _row(t("btn_repair_netplan"), f"rpr:net:{run_id}")
    return _row(t(f"btn_repair_{offer.what}"), f"rpr:go:{run_id}:{offer.what}")


def report_rows(run: WizardRun, snap: StatusSnapshot | None) -> list[list[InlineKeyboardButton]]:
    """The buttons under a finished report of the self-check, after a boot, or of a repair."""
    if run.active or run.mode not in REPORT_MODES or snap is None:
        return []
    found = offers(snap.report)
    units = [offer for offer in found if offer.unit is not None][:MAX_UNIT_ROWS]
    return [_offer_row(run.id, offer) for offer in (*units, *(o for o in found if o.unit is None))]


def retired_only(run: WizardRun) -> bool:
    """A run of «⚙️ Параметры» that only took old lines out of .env."""
    changes = decode(run.params.get("changes", "")) if run.mode == "settings" else None
    return bool(changes) and all(key in RETIRED for key in changes or ())


def unit_text(unit: FailedUnit) -> str:
    lines = [t("repair_unit_title", unit=code(unit.name)), "", t(f"repair_unit_{unit.cls}")]
    lines += ["", t("repair_unit_journal"), *(code(line) for line in unit.why)] if unit.why else ["", t("repair_unit_silent")]
    return "\n".join(lines)


def unit_keyboard(run_id: int, index: int, unit: FailedUnit) -> InlineKeyboardMarkup:
    rows = {
        "managed": [_row(t("btn_repair_unit_start", unit=_name(unit.name)), f"rpr:us:{run_id}:{index}")],
        "foreign": [_row(t("btn_repair_unit_reset"), f"rpr:us:{run_id}:{index}")],
        "protected": [_row(t("wizard_mode_reboot"), "wiz:start:reboot")],
    }.get(unit.cls, [])
    return InlineKeyboardMarkup(inline_keyboard=[*rows, _row(t("btn_back"), f"wiz:run:{run_id}")])


def repair_end(run: WizardRun) -> str:
    """After a repair that did not work: what the server is like now, which button to press."""
    if run.phase == "plan":
        return t("repair_end_unchanged")
    kept = run.params.get("action") in ("perms", "helpers", "safe") and run.state == "rolled_back"
    return t("repair_end_back" if kept else "repair_end_failed")


def report_left(levels: Sequence[str], *, whole: bool) -> list[str]:
    """What the report still has. Not *whole*: the self-check it began with is out of reach, so
    nothing is said about the rest of it — and never that nothing is left."""
    red, yellow = levels.count("red"), levels.count("yellow")
    left = [t("repair_report_left", red=red, yellow=yellow)] if red or yellow else [t("repair_report_clean")] if whole else []
    return left if whole else [t("repair_report_part"), *left]
