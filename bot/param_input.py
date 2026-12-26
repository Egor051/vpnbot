"""What an admin types as a value of «⚙️ Параметры» → what .env takes (bot/handlers/admin_params.py).

The words of both languages are understood whatever the interface speaks: a button or a habit
decides what is typed, not the setting. What is SHOWN is bot/param_views.py.
"""

from __future__ import annotations

import re

from config.settings_catalog import BYTES, DAY, DAYS, HOURS, INT, OFF, PERCENT, SECONDS, TEXT, Parameter
from services.settings_param import allowed
from services.settings_params import canonical

# What may stand after a number in a typed duration, in both languages.
_UNIT_SECONDS = {
    **dict.fromkeys(("с", "сек", "s", "sec"), 1), **dict.fromkeys(("м", "мин", "m", "min"), 60),
    **dict.fromkeys(("ч", "час", "h", "hour"), 3600), **dict.fromkeys(("д", "дн", "день", "d", "day"), 86400),
    **dict.fromkeys(("н", "нед", "w", "week"), 604800),
}
_BYTE_UNITS = {**dict.fromkeys(("кб", "к", "kb", "k"), 1_000), **dict.fromkeys(("мб", "м", "mb", "m"), 1_000_000)}
_PIECE_RE = re.compile(r"\s*([0-9]{1,9})\s*([^\W\d_]*)\.?")
_OFF_WORDS = ("выкл", "выключено", "нет", "off", "none", "no", "-")


def _pieces(text: str) -> list[tuple[int, str]] | None:
    """«1д 12ч» → [(1, "д"), (12, "ч")]; None: something else in it."""
    out, at = [], 0
    text = text.strip().lower()
    while at < len(text):
        match = _PIECE_RE.match(text, at)
        if match is None:
            return None
        out.append((int(match.group(1)), match.group(2)))
        at = match.end()
    return out or None


def parse_value(param: Parameter, text: str) -> str | None:
    """What the admin typed as .env takes it; None: not a value of *param*."""
    text = text.strip()
    if param.kind == TEXT:
        return text if allowed(param, text) else None
    word = text.lower()
    if param.kind == DAYS:
        if word in (*_OFF_WORDS, "0"):
            return ""
        return canonical(param, ",".join(re.split(r"[\s,;]+", text)), "") or None
    if param.kind != INT:
        return None
    if word == "0" or (word in _OFF_WORDS and param.zero == OFF):
        return "0" if allowed(param, "0") else None
    total = _number_of(param, word.replace("%", "") if param.unit == PERCENT else word)
    return str(total) if total is not None and allowed(param, str(total)) else None


def _number_of(param: Parameter, text: str) -> int | None:
    pieces = _pieces(text)
    if pieces is None:
        return None
    base = {SECONDS: 1, HOURS: 3600, DAY: 86400}.get(param.unit)
    if base is not None:
        # A bare number is the unit's own — but seconds are too easily meant as minutes.
        if len(pieces) == 1 and not pieces[0][1]:
            return pieces[0][0] if param.unit != SECONDS else None
        if any(unit not in _UNIT_SECONDS for _, unit in pieces):
            return None
        seconds = sum(count * _UNIT_SECONDS[unit] for count, unit in pieces)
        return seconds // base if seconds % base == 0 else None
    if len(pieces) != 1:
        return None
    count, unit = pieces[0]
    if param.unit == BYTES and unit in _BYTE_UNITS:
        return count * _BYTE_UNITS[unit]
    return count if not unit else None
