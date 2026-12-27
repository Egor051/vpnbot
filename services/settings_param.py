"""The ``changes`` parameter of the wizard's ``settings`` mode and its ``settings`` event.

``KEY:value;KEY:-`` — the form scripts/wizard/vpn-bot-wizard-lib (parse_settings) takes and
checks again: numbers and words as .env has them, a text as the hex of its code points
(``x1f1eb-1f1ee``), ``-`` = back to the factory value. ``:`` and not ``=``: the run's stored
parameters pass through utils/redact, which must leave them whole — a run is started again from
them. tests/test_settings_catalog.py runs both sides on the same values.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass

from config.settings_catalog import BOOL, CHOICE, DAYS, INT, PARAMETERS, PROTOCOL_FLAGS, RETIRED, TEXT, Parameter

RESET = "-"
FLAGS: Mapping[str, str] = {flag: protocol for protocol, flag in PROTOCOL_FLAGS.items()}
_HEX_TEXT_RE = re.compile(r"x[0-9a-f]{1,6}(?:-[0-9a-f]{1,6}){0,31}")
_NUMBER_RE = re.compile(r"[0-9]{1,9}")
_DAYS_RE = re.compile(r"(?:[0-9]{1,4}(?:,[0-9]{1,4}){0,9})?")


def plain_text(text: str) -> bool:
    """The lib's plain_text exactly: nothing .env could read otherwise than it is written."""
    return not any(ch.isspace() or ch in "\"'`#$\\=" or unicodedata.category(ch) in ("Cc", "Cs") for ch in text)


def allowed(param: Parameter, value: str) -> bool:
    """Whether *value* (as .env has it) is one *param* may take."""
    if param.kind == INT:
        if not _NUMBER_RE.fullmatch(value):
            return False
        number = int(value)
        return param.minimum <= number <= param.maximum and (number == 0 or number >= param.floor)
    if param.kind == BOOL:
        return value in ("true", "false")
    if param.kind == CHOICE:
        return value in param.choices
    if param.kind == DAYS:
        return bool(_DAYS_RE.fullmatch(value)) and all(
            param.minimum <= int(day) <= param.maximum for day in value.split(",") if day)
    return param.kind == TEXT and param.minimum <= len(value) <= param.maximum and plain_text(value)


def encode(changes: Mapping[str, str | None]) -> str:
    """{key: the new value, None = the factory one} as the parameter."""
    parts = []
    for key, value in changes.items():
        param = PARAMETERS.get(key)
        if value is None:
            parts.append(f"{key}:{RESET}")
        elif param is not None and param.kind == TEXT:
            parts.append(f"{key}:x" + "-".join(f"{ord(ch):x}" for ch in value))
        else:
            parts.append(f"{key}:{value}")
    return ";".join(parts)


def decode(raw: str) -> dict[str, str | None] | None:
    """The parameter as {key: value or None}, or None when it is not one."""
    out: dict[str, str | None] = {}
    for pair in raw.split(";") if raw else []:
        key, sep, value = pair.partition(":")
        if not sep or key in out:
            return None
        if key in RETIRED and value == RESET:
            out[key] = None
            continue
        param = PARAMETERS.get(key)
        if param is None:
            if key not in FLAGS or value != "true":
                return None
            out[key] = value
            continue
        if value == RESET:
            out[key] = None
            continue
        if param.kind == TEXT:
            if not _HEX_TEXT_RE.fullmatch(value):
                return None
            points = [int(point, 16) for point in value[1:].split("-")]
            if max(points) > 0x10FFFF:
                return None
            value = "".join(map(chr, points))
        if not allowed(param, value):
            return None
        out[key] = value
    return out


def has_flag(raw: str) -> bool:
    """The change switches a protocol on («🧩 Протоколы»), not a parameter."""
    return any(pair.partition(":")[0] in FLAGS for pair in raw.split(";"))


def valid(raw: str) -> bool:
    return decode(raw) is not None


@dataclass(frozen=True, slots=True)
class SettingsChange:
    """One line of .env: what it said (None: no such line), what it says now, and the value the
    bot runs with after it (load_settings' own reading; "" = not known)."""

    key: str
    before: str | None
    after: str | None
    value: str = ""


@dataclass(frozen=True, slots=True)
class SettingsChanges:
    changes: tuple[SettingsChange, ...]
    restart: tuple[str, ...] = ()
    # A protocol switched on without its address: it is installed, not switched on.
    protocol: str = ""


def _text(value: object) -> str | None:
    return value[:200] if isinstance(value, str) else None


def settings_changes(record: Mapping[str, object]) -> SettingsChanges | None:
    """The helper's ``settings`` event; junk and unknown keys are dropped."""
    raw = record.get("changes")
    if not isinstance(raw, list):
        return None
    changes = tuple(
        SettingsChange(key=item["key"], before=_text(item.get("before")), after=_text(item.get("after")),
                       value=_text(item.get("value")) or "")
        for item in raw[:100]
        if isinstance(item, dict) and isinstance(item.get("key"), str)
        and (item["key"] in PARAMETERS or item["key"] in FLAGS or item["key"] in RETIRED)
    )
    restart = record.get("restart")
    protocol = record.get("protocol")
    return SettingsChanges(
        changes=changes,
        restart=tuple(str(name)[:32] for name in restart[:8] if isinstance(name, str)) if isinstance(restart, list) else (),
        protocol=protocol if isinstance(protocol, str) and protocol in PROTOCOL_FLAGS else "",
    )
