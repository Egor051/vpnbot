"""Schema 58: the texts the owner writes to the users (docs/user-texts.md).

The promise of the update: a bot that has users keeps every word they read. The screens of
tests/user_screens.py were captured on the last tree of schema 57 (tests/fixtures/user_texts); a
database of that schema, updated and loaded the way bot/app.py does it, gives the same bytes.
A new bot has no texts of anybody's: it shows the placeholders, and a restart puts nothing back.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
import user_screens
from test_schema_upgrade_path import _materialise

from db.database import BUILTIN_TEMPLATE_CREATED_AT, CURRENT_SCHEMA_VERSION, Database
from db.legacy_user_texts import LEGACY_USER_TEXTS
from i18n import ru, use_locale
from repositories.user_texts import UserTextRepository
from services.user_texts import UserTextService, user_text

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "tests" / "fixtures" / "user_texts" / "screens_v57.json"
ROWS = 2 * len(LEGACY_USER_TEXTS)


def _user(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.execute("INSERT OR IGNORE INTO users (telegram_user_id, role, created_at, updated_at) VALUES (1, 'SUPERADMIN', 't', 't')")
    conn.commit()
    conn.close()


async def _start(path: Path) -> list[tuple[str, str, str | None, str | None, str]]:
    """One start of the bot: the migrations, then the texts in memory."""
    db = Database(path)
    await db.connect()
    try:
        await db.bootstrap()
        await UserTextService(UserTextRepository(db)).load()
        cur = await db.conn.execute("SELECT slot, language, text, previous, updated_at FROM user_texts ORDER BY slot, language")
        return [tuple(row) for row in await cur.fetchall()]
    finally:
        await db.close()


def test_the_schema_has_the_texts() -> None:
    assert CURRENT_SCHEMA_VERSION >= 58


@pytest.mark.parametrize("version", [44, 56, 57])
async def test_a_working_bot_keeps_every_word(version: int, tmp_path: Path) -> None:
    """Every screen a user reads, in both languages and for every set of protocols, byte for byte."""
    path = tmp_path / "vpn.db"
    await _materialise(path, version)
    _user(path)
    rows = await _start(path)
    assert len(rows) == ROWS
    assert {row[4] for row in rows} == {BUILTIN_TEMPLATE_CREATED_AT} and all(row[3] is None for row in rows)
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    for locale in ("ru", "en"):
        now = await user_screens.render(locale)
        assert now.keys() == golden[locale]["screens"].keys()
        for name, text in golden[locale]["screens"].items():
            assert now[name] == text, f"{locale}: {name}"
        assert await user_screens.matrix(locale) == golden[locale]["matrix"]


async def test_a_new_bot_shows_the_placeholders(tmp_path: Path) -> None:
    path = tmp_path / "vpn.db"
    assert await _start(path) == []
    # The first users come later: the next start still writes nothing.
    _user(path)
    assert await _start(path) == []
    with use_locale("ru"):
        assert user_text("usage_rules") == ru.STRINGS["usage_rules"]
        assert user_text("faq_support_contact") == ru.STRINGS["faq_support_contact"]


async def test_an_old_database_without_users_is_a_new_bot(tmp_path: Path) -> None:
    path = tmp_path / "vpn.db"
    conn = sqlite3.connect(path)
    conn.executescript((ROOT / "tests" / "schema_snapshots" / "v57.sql").read_text(encoding="utf-8"))
    conn.execute("INSERT OR REPLACE INTO schema_meta (key, value) VALUES ('schema_version', '57')")
    conn.commit()
    conn.close()
    assert await _start(path) == []


async def test_a_restart_brings_back_nothing_the_owner_changed(tmp_path: Path) -> None:
    path = tmp_path / "vpn.db"
    await _materialise(path, 57)
    _user(path)
    await _start(path)
    conn = sqlite3.connect(path)
    conn.execute("DELETE FROM user_texts WHERE slot = 'usage_rules'")
    conn.execute("UPDATE user_texts SET previous = text, text = 'Своё' WHERE slot = 'menu_footer' AND language = 'ru'")
    conn.execute("UPDATE user_texts SET previous = text, text = NULL WHERE slot = 'faq_support_contact'")
    conn.commit()
    conn.close()
    first = await _start(path)
    assert await _start(path) == first and len(first) == ROWS - 2
    with use_locale("ru"):
        assert user_text("menu_footer") == "Своё"
        assert user_text("usage_rules") == ru.STRINGS["usage_rules"]
        assert user_text("faq_support_contact") == ru.STRINGS["faq_support_contact"]


async def test_the_migration_keeps_a_row_that_is_there(tmp_path: Path) -> None:
    """Run again over its own result (a restored copy, a crash before the version was written)."""
    path = tmp_path / "vpn.db"
    await _materialise(path, 57)
    _user(path)
    await _start(path)
    conn = sqlite3.connect(path)
    conn.execute("UPDATE user_texts SET text = 'Своё' WHERE slot = 'usage_rules' AND language = 'ru'")
    conn.execute("UPDATE schema_meta SET value = '57' WHERE key = 'schema_version'")
    conn.commit()
    conn.close()
    rows = await _start(path)
    assert len(rows) == ROWS and dict(((r[0], r[1]), r[2]) for r in rows)["usage_rules", "ru"] == "Своё"


async def test_a_failure_half_way_is_undone_and_tried_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "vpn.db"
    await _materialise(path, 57)
    _user(path)
    with monkeypatch.context() as broken:
        broken.setitem(LEGACY_USER_TEXTS["usage_rules"], "ru", object())  # type: ignore[arg-type]
        with pytest.raises(sqlite3.Error):
            await _start(path)
    conn = sqlite3.connect(path)
    try:
        assert conn.execute("SELECT value FROM schema_meta WHERE key = 'schema_version'").fetchone() == ("57",)
        assert conn.execute("SELECT COUNT(*) FROM user_texts").fetchone() == (0,)
    finally:
        conn.close()
    assert len(await _start(path)) == ROWS
