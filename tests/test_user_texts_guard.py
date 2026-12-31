"""The words of an owner are not in the code (docs/user-texts.md): every slot is shown by user_text(), the
catalogues keep neutral placeholders, and only the migration reads what the catalogues said before it."""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path

import pytest

from db import database as database_module
from i18n import en, ru
from services.user_texts import SLOTS

ROOT = Path(__file__).resolve().parents[1]
# The code that runs in the bot; the tests and the one migration are looked at by name.
RUNTIME = ("adapters", "bot", "db", "i18n", "repositories", "scripts", "services", "subscription_server", "utils", "warp")


def _sources() -> Iterator[tuple[str, ast.Module]]:
    """One tree at a time: those of the whole bot together take 200 MB."""
    files = [path for name in RUNTIME for path in sorted((ROOT / name).rglob("*.py"))] + sorted(ROOT.glob("*.py"))
    assert len(files) > 200
    for path in files:
        yield str(path.relative_to(ROOT)), ast.parse(path.read_text(encoding="utf-8"))


def test_a_text_of_the_owner_is_shown_by_user_text_only() -> None:
    slots = {slot.id for slot in SLOTS.values() if not slot.automatic}
    wrong = []
    for name, tree in _sources():
        if name == "services/user_texts.py":
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and ast.unparse(node.func).rsplit(".", 1)[-1] == "t":
                wrong += [f"{name}:{node.lineno}: t({arg.value!r})" for arg in ast.walk(node)
                          if isinstance(arg, ast.Constant) and arg.value in slots]
    assert not wrong, f"use user_text() (services/user_texts.py): {wrong}"


def test_every_slot_is_shown_somewhere() -> None:
    shown = {node.value for name, tree in _sources()
             if name not in ("services/user_texts.py", "db/legacy_user_texts.py") and not name.startswith("i18n/")
             for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str)}
    # f"xhttp_profile_{profile}_desc"; the answer to the question about devices is a slot by itself.
    assert "xhttp_profile_" in shown and '"faq_device"' in (ROOT / "services" / "user_texts.py").read_text(encoding="utf-8")
    built = {slot.id for slot in SLOTS.values() if slot.id.startswith("xhttp_profile_")} | {"faq_device"}
    assert not {slot.id for slot in SLOTS.values() if not slot.automatic} - shown - built


def test_only_the_migration_reads_the_old_texts() -> None:
    readers = {name for name, tree in _sources() for node in ast.walk(tree)
               if (isinstance(node, ast.ImportFrom) and (node.module or "").endswith("legacy_user_texts"))
               or (isinstance(node, ast.ImportFrom | ast.Import) and any("legacy_user_texts" in a.name for a in node.names))}
    assert readers == {"db/database.py"}
    # Read once, by a bot that is being updated: not a module of every start.
    assert not hasattr(database_module, "LEGACY_USER_TEXTS")


APPS = re.compile(r"happ|hiddify|nekobox|nekoray|v2ray|streisand|shadowrocket|foxray|sing-box|incy|karing|clash|throne"
                  r"|amneziavpn", re.IGNORECASE)
OPINIONS = re.compile(r"@\w|https?://|t\.me|\bмакс\b|\bmax\b|торрент|torrent|запрещ|forbidden|prohibited|гарантир|guarantee"
                      r"|в течение дня|within a day|не ведём лог|no logs|рекомендуем|recommend", re.IGNORECASE)


@pytest.mark.parametrize("slot", [slot.id for slot in SLOTS.values() if not slot.automatic])
def test_a_placeholder_says_nothing_for_the_owner(slot: str) -> None:
    for catalogue in (ru.STRINGS, en.STRINGS):
        assert not APPS.search(catalogue[slot]) and not OPINIONS.search(catalogue[slot]), catalogue[slot]
