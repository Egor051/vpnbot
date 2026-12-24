"""v50: relays.location and relay_names (docs/relay-roles.md, db/database.py)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from test_fallback_mode import NOW, _db
from test_schema_upgrade_path import _bootstrap_and_read, _materialise

from config import validators
from db.database import Database
from repositories.relays import RelayRepository


async def test_the_migration_gives_a_role_only_where_the_data_says_it(tmp_path: Path) -> None:
    path = tmp_path / "vpn.db"
    await _materialise(path, 49)
    await _bootstrap_and_read(path)
    db = Database(path)
    await db.connect()
    try:
        relays = RelayRepository(db)
        assert {r.name: r.location for r in await relays.list_all()} == {
            "he2": "external", "ru1": "internal", "msk": "internal", "far": "internal", "he3": None, "rubin": None,
        }
        # The admin's choice, a restart: the guess is made once, on NULL only.
        await relays.set_location(2, "external", now=NOW, updated_by=None)
        await db.conn.execute("ALTER TABLE relays ADD COLUMN role TEXT NOT NULL DEFAULT 'edge'")  # v49 had it, v53 has not
        await db.set_meta("schema_version", "49")
        await db.bootstrap()
        assert {r.name: r.location for r in await relays.list_all()}["ru1"] == "external"
    finally:
        await db.close()


async def test_the_database_refuses_an_unknown_role_and_a_name_outlives_its_relay(tmp_path: Path) -> None:
    db = await _db(tmp_path)
    try:
        relays = RelayRepository(db)
        relay = await relays.create(name="ru1", label="ru1", host="ru1.example.net",
                                    source_ips=validators.parse_ipv4_networks("s", "203.0.113.9/32"), now=NOW)
        assert relay.location is None and not relay.internal and not relay.external
        with pytest.raises(sqlite3.IntegrityError):
            await db.conn.execute("UPDATE relays SET location = 'moon' WHERE id = ?", (relay.id,))
        await db.rollback()
        with pytest.raises(sqlite3.IntegrityError):
            await db.conn.execute("INSERT INTO relay_names (name, kind, created_at) VALUES ('px.example.net', 'x', ?)", (NOW,))
        await db.rollback()
        await db.conn.execute("INSERT INTO relay_names (name, kind, home_relay_id, relay_id, created_at) "
                              "VALUES ('px.example.net', 'proxy', ?, ?, ?)", (relay.id, relay.id, NOW))
        await db.conn.execute("DELETE FROM relays WHERE id = ?", (relay.id,))
        await db.commit()
        [name] = await relays.list_names()
        assert (name.name, name.home_relay_id, name.relay_id, name.moved) == ("px.example.net", None, None, False)
    finally:
        await db.close()
