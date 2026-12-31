"""The admin's own key types (``key_types``, v56). docs/key-types.md.

The logic is services/key_types.py; this is storage only. A deleted type keeps its row
(``deleted_at``): its code is what the keys issued with it name, so it is never given out again.
"""

from __future__ import annotations

import logging
from collections.abc import Collection
from dataclasses import dataclass

from aiosqlite import Row

from db.database import Database
from services.key_types import KeyTypes, OwnType, Value, dump_settings, known_visibility, parse_settings

logger = logging.getLogger(__name__)

_COLUMNS = "code, name, base, settings, name_template, visibility"
# A key that has its place on the server, is about to get it or will get it back.
_LIVE = "status IN ('pending_apply', 'active', 'suspended')"


def _own_type(row: Row) -> OwnType:
    damaged, settings = False, dict[str, Value]()
    try:
        settings = parse_settings(str(row["settings"]))
    except ValueError:
        damaged = True
        logger.warning("own key type %s: its settings cannot be read, it serves as its base", row["code"])
    return OwnType(
        code=str(row["code"]), name=str(row["name"]), base=str(row["base"]), settings=settings,
        name_template=str(row["name_template"]) if row["name_template"] else None,
        visibility=known_visibility(str(row["visibility"])), damaged=damaged,
    )


@dataclass(frozen=True, slots=True)
class KeyHolder:
    """A single key of a type, or (*bundle_id*) a subscription with one."""

    key_id: int
    owner_user_id: int
    bundle_id: int | None


class KeyTypeRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def snapshot(self) -> KeyTypes:
        """Every type there is, the oldest first."""
        cursor = await self.db.conn.execute(
            f"SELECT {_COLUMNS} FROM key_types WHERE deleted_at IS NULL ORDER BY created_at, rowid")
        return KeyTypes(tuple(_own_type(row) for row in await cursor.fetchall()))

    async def codes(self) -> set[str]:
        """Every code that was ever given out."""
        cursor = await self.db.conn.execute("SELECT code FROM key_types")
        return {str(row["code"]) for row in await cursor.fetchall()}

    async def missing(self, codes: Collection[str]) -> list[str]:
        """Those of *codes* no type has now."""
        there = {own.code for own in (await self.snapshot()).items} if codes else set()
        return sorted(set(codes) - there)

    async def create(self, own: OwnType, *, now: str, actor: int) -> None:
        await self.db.conn.execute(
            "INSERT INTO key_types (code, name, base, settings, name_template, visibility, created_at, updated_at, created_by) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (own.code, own.name, own.base, dump_settings(own.settings), own.name_template, own.visibility, now, now, actor))
        await self.db.commit()

    async def update(self, own: OwnType, *, now: str) -> bool:
        """Everything but the code and the base. False: the type is gone."""
        cursor = await self.db.conn.execute(
            "UPDATE key_types SET name = ?, settings = ?, name_template = ?, visibility = ?, updated_at = ? "
            "WHERE code = ? AND deleted_at IS NULL",
            (own.name, dump_settings(own.settings), own.name_template, own.visibility, now, own.code))
        await self.db.commit()
        return cursor.rowcount == 1

    async def delete(self, code: str, *, now: str) -> bool:
        """A type no live key names. One statement: a key that is being issued with it is either
        there already, or its insert finds the type gone (VpnKeyRepository.create_pending)."""
        cursor = await self.db.conn.execute(
            f"UPDATE key_types SET deleted_at = ?, updated_at = ? WHERE code = ? AND deleted_at IS NULL "
            f"AND NOT EXISTS (SELECT 1 FROM vpn_keys WHERE own_type = ? AND {_LIVE})", (now, now, code, code))
        await self.db.commit()
        return cursor.rowcount == 1

    async def usage(self) -> dict[str, tuple[int, int, int]]:
        """{code: (its live keys, how many of them are single ones, how many subscriptions the
        others are in)}."""
        cursor = await self.db.conn.execute(
            "SELECT own_type, COUNT(*) AS keys, SUM(b.id IS NULL) AS single, COUNT(DISTINCT b.id) AS bundles "
            "FROM vpn_keys k LEFT JOIN key_bundles b ON b.id = k.bundle_id "
            f"WHERE own_type IS NOT NULL AND k.{_LIVE} GROUP BY own_type")
        return {str(row["own_type"]): (int(row["keys"]), int(row["single"]), int(row["bundles"]))
                for row in await cursor.fetchall()}

    async def holders(self, code: str, limit: int) -> list[KeyHolder]:
        """Where the live keys of a type are, the newest first: single keys, and subscriptions once each."""
        cursor = await self.db.conn.execute(
            "SELECT MAX(k.id) AS id, owner_user_id, b.id AS bundle_id FROM vpn_keys k LEFT JOIN key_bundles b ON b.id = k.bundle_id "
            f"WHERE own_type = ? AND k.{_LIVE} GROUP BY COALESCE(-b.id, k.id) ORDER BY MAX(k.id) DESC LIMIT ?", (code, limit))
        return [KeyHolder(key_id=int(row["id"]), owner_user_id=int(row["owner_user_id"]),
                          bundle_id=int(row["bundle_id"]) if row["bundle_id"] is not None else None)
                for row in await cursor.fetchall()]
