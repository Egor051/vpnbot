"""Every phrase and code a helper can answer with has a text in both languages.

docs/service-phrases.tsv lists them from the sources (tests/test_service_phrases.py keeps it
complete); here the catalogue is held against that list. The English side of i18n/service_*.py
is not a translation but the helpers' own templates: by them the bot recognises an answer
without a code (a relay with an older agent). So a phrase reworded in a helper and not in the
catalogue would be shown as unknown — a test names it.
"""

from __future__ import annotations

import csv
import json
import re
from pathlib import Path
from typing import Any

import pytest

from i18n import ru, service_en, service_ru, use_locale
from scripts.service_phrases import SH_LINES
from services.service_text import say, service_text

ROOT = Path(__file__).resolve().parents[1]
FIELD = re.compile(r"\{([a-z_][a-z0-9_]*)\}")
SOURCE_LINES = re.compile(r":[\d,]+$")
NOT_SHOWN = "—"
# Codes with a text of their own in i18n/ru.py: the audit's group → the keys' prefixes.
OWN_KEYS = {
    "deploy_step": ("deploy_step_",),
    "deploy_reason": ("deploy_fail_", "deploy_reason_"),
    "deploy_warn": ("deploy_warn_", "deploy_warning_"),
    "probe_stage": ("rf_stage_",),
    "net_result": ("relay_net_card_",),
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
    for _, code, _, _, will_be in TABLE:
        group, _, value = code.partition(":")
        if not value or group == "word" or will_be == NOT_SHOWN:
            continue
        name = re.sub(r"[^a-z0-9]+", "_", value.lower())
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


# ── the helpers' side: phrase() and coded() ──
BEGIN = "# --- SAID IN CODES — "
END = "# --- SAID IN CODES (end) ---\n"
# The helpers that carry the block; the wizard's modes take it from vpn-bot-wizard-lib.
CARRIERS = sorted(
    path for path in (*(ROOT / "scripts").iterdir(), *(ROOT / "scripts/wizard").iterdir(), *(ROOT / "deploy/helpers").iterdir())
    if path.is_file() and path.suffix == "" and BEGIN in path.read_text(encoding="utf-8")
)


def _block(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    return text[text.index(BEGIN):text.index(END) + len(END)]


def test_the_block_is_the_same_in_every_helper() -> None:
    assert [path.name for path in CARRIERS if path.name == "vpn-relay-agent"]
    different = [path.name for path in CARRIERS if _block(path) != _block(CARRIERS[0])]
    assert not different


@pytest.fixture(scope="module")
def block() -> dict[str, Any]:
    space: dict[str, Any] = {"Any": Any, "__name__": "said_in_codes"}
    exec(compile("from __future__ import annotations\n" + _block(CARRIERS[0]), "block", "exec"), space)  # noqa: S102
    return space


def test_an_answer_carries_the_code_beside_the_text(block: dict[str, Any]) -> None:
    phrase, coded = block["phrase"], block["coded"]
    inner = phrase("no_route", "no route to {host}", host="he2")
    try:
        raise RuntimeError(phrase("refused", "refused: {exc}", exc=ValueError(inner)))
    except RuntimeError as exc:
        answer = coded({"ok": False, "error": str(exc)[:300], "items": [{"text": inner}], "notes": ["x", inner]})
    code = {"msg": "no_route", "args": {"host": "he2"}}
    assert json.loads(json.dumps(answer)) == {
        "ok": False, "error": "refused: no route to he2",
        "error_msg": "refused", "error_args": {"exc": {"text": "no route to he2", **code}},
        "items": [{"text": "no route to he2", **code}],
        "notes": ["x", "no route to he2"], "notes_msgs": [None, code],
    }
    with use_locale("en"):
        assert say(service_text(answer, "error")) == "refused: no route to he2"


def test_a_redacted_text_goes_without_its_arguments(block: dict[str, Any]) -> None:
    said = block["phrase"]("bad_token", "token={token} is refused", token="s3cret")
    answer = block["coded"]({"error": said}, lambda text: text.replace("token=s3cret", "token=***"))
    assert answer == {"error": "token=*** is refused"}


def test_a_long_argument_is_cut(block: dict[str, Any]) -> None:
    answer = block["coded"]({"text": block["phrase"]("out", "it said: {out}", out="x" * 5000)})
    assert len(answer["args"]["out"]) == 300 and len(answer["text"]) > 5000


@pytest.mark.parametrize("helper", SH_LINES, ids=[Path(source).name for source in SH_LINES])
def test_the_lines_of_a_bash_helper_are_its_own(helper: str) -> None:
    """A state the bot shows as the helper says it (SH_LINES): reworded there, it would be unknown here."""
    source = (ROOT / helper).read_text(encoding="utf-8")
    source = source.replace("${ME}", Path(helper).name).replace("\\`", "`").replace('\\"', '"').replace("\\$", "$")
    for code, template in SH_LINES[helper]:
        for piece in re.split(r"\{[a-z0-9_]+\}|(?=; confirm from)", template):
            assert len(piece) < 4 or piece.removeprefix(": ") in source, (code, piece)
