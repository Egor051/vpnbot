"""Every phrase and code a helper can answer with has a text in both languages.

docs/service-phrases.tsv lists them from the sources (tests/test_service_phrases.py keeps it
complete); here the catalogue is held against that list. The English side of i18n/service_*.py
is not a translation but the helpers' own templates: by them the bot recognises an answer
without a code (a relay with an older agent). So a phrase reworded in a helper and not in the
catalogue would be shown as unknown — a test names it.
"""

from __future__ import annotations

import csv
import re
from pathlib import Path

import pytest

from i18n import ru, service_en, service_ru

ROOT = Path(__file__).resolve().parents[1]
FIELD = re.compile(r"\{([a-z_][a-z0-9_]*)\}")
SOURCE_LINES = re.compile(r":[\d,]+$")
NOT_SHOWN = "—"
# Codes with a text of their own in i18n/ru.py: the audit's group → the keys' prefixes.
OWN_KEYS = {
    "deploy_step": ("deploy_step_",),
    "deploy_reason": ("deploy_fail_", "deploy_reason_"),
    "deploy_warn": ("deploy_warn_", "deploy_warning_"),
}


def _table() -> list[tuple[str, ...]]:
    with (ROOT / "docs/service-phrases.tsv").open(encoding="utf-8", newline="") as file:
        return [tuple(row) for row in csv.reader(file, delimiter="\t")][1:]


TABLE = _table()


def test_every_shown_phrase_is_in_the_catalogue() -> None:
    english = frozenset(service_en.PHRASES.values())
    missing = [
        (source, now) for source, code, _, now, will_be in TABLE
        if code and ":" not in code and will_be != NOT_SHOWN and source.count(":") and now not in english
    ]
    assert not missing, (
        "phrases the bot cannot say in Russian — add them to i18n/service_en.py (the template as it is) "
        f"and to i18n/service_ru.py: {missing[:20]}"
    )


def test_every_state_step_and_reason_has_a_name() -> None:
    missing = []
    for _, code, _, _, _ in TABLE:
        group, _, value = code.partition(":")
        if not value or group == "word":
            continue
        name = re.sub(r"[^a-z0-9]+", "_", value)
        group = group.removesuffix("_state") if group == "relay_update_state" else group
        keys = [f"{prefix}{name}" for prefix in OWN_KEYS.get(group, ())] or [f"say_{group}_{name}"]
        if not any(key in ru.STRINGS or key in service_ru.CODES for key in keys):
            missing.append(code)
    assert not missing


def test_no_two_codes_share_one_text() -> None:
    seen: dict[str, str] = {}
    twice = [(seen[text], key) for key, text in service_en.PHRASES.items() if seen.setdefault(text, key) != key]
    assert not twice


@pytest.mark.parametrize("catalogue", [service_ru, service_en], ids=["ru", "en"])
def test_a_phrase_names_its_arguments_plainly(catalogue: object) -> None:
    """``{name}`` and nothing else: no format spec, no attribute — the arguments are another
    host's data, and services/service_text.py fills them in as text."""
    strings: dict[str, str] = catalogue.PHRASES  # type: ignore[attr-defined]
    odd = {key: text for key, text in strings.items()
           if "{" in FIELD.sub("", text).replace("{{", "") or "}" in FIELD.sub("", text).replace("}}", "")}
    assert not odd


def test_each_phrase_fills_from_the_helpers_arguments() -> None:
    odd = {key for key, text in service_ru.PHRASES.items()
           if set(FIELD.findall(text)) - set(FIELD.findall(service_en.PHRASES[key]))}
    assert not odd
