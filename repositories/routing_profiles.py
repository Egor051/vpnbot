"""The routing profiles (``routing_profiles``, v54) and their setting (``schema_meta`` ``routing``).

docs/routing.md. The logic is services/routing_profiles.py; this is storage only.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from typing import Any

from aiosqlite import Row

from db.database import Database
from services.routing_profiles import (
    NAME,
    RoutingChoice,
    RoutingProfile,
    RoutingSettings,
    RoutingView,
    profile_of,
    read_settings,
)

logger = logging.getLogger(__name__)

ROUTING_META_KEY = "routing"


def _profile(row: Row) -> RoutingProfile:
    """The row as it is; data that is no JSON object becomes an empty profile, which no check lets through."""
    try:
        data = json.loads(row["data"])
    except ValueError:
        data = None
    if not isinstance(data, dict):
        logger.warning("Routing profile %d: its data is not a JSON object", row["id"])
        data = {}
    return RoutingProfile(id=int(row["id"]), data=data, v2raytun=str(row["v2raytun"] or ""))


def _dump(data: Mapping[str, Any]) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


class RoutingRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def list_all(self) -> list[RoutingProfile]:
        """Every profile, the oldest first."""
        cursor = await self.db.conn.execute("SELECT id, data, v2raytun FROM routing_profiles ORDER BY id")
        return [_profile(row) for row in await cursor.fetchall()]

    async def get(self, profile_id: int) -> RoutingProfile | None:
        cursor = await self.db.conn.execute("SELECT id, data, v2raytun FROM routing_profiles WHERE id = ?", (profile_id,))
        row = await cursor.fetchone()
        return _profile(row) if row is not None else None

    async def create(self, data: Mapping[str, Any], *, now: str, actor: int, v2raytun: str = "") -> RoutingProfile:
        cursor = await self.db.conn.execute(
            "INSERT INTO routing_profiles (name, data, v2raytun, created_at, updated_at, created_by) VALUES (?, ?, ?, ?, ?, ?)",
            (str(data[NAME]), _dump(data), v2raytun, now, now, actor))
        await self.db.commit()
        made = await self.get(int(cursor.lastrowid)) if cursor.lastrowid is not None else None
        if made is None:
            raise RuntimeError("routing profile insert failed")
        return made

    async def save(self, profile_id: int, data: Mapping[str, Any], *, now: str) -> None:
        """The new rules of a profile. Its name never changes."""
        await self.db.conn.execute("UPDATE routing_profiles SET data = ?, updated_at = ? WHERE id = ?",
                                   (_dump(data), now, profile_id))
        await self.db.commit()

    async def save_v2raytun(self, profile_id: int, value: str, *, now: str) -> None:
        await self.db.conn.execute("UPDATE routing_profiles SET v2raytun = ?, updated_at = ? WHERE id = ?",
                                   (value, now, profile_id))
        await self.db.commit()

    async def delete(self, profile_id: int) -> bool:
        """The templates that had it take the default one (ON DELETE SET NULL)."""
        cursor = await self.db.conn.execute("DELETE FROM routing_profiles WHERE id = ?", (profile_id,))
        await self.db.commit()
        return cursor.rowcount == 1

    # ── the setting ──────────────────────────────────────────────────────────

    async def settings(self) -> RoutingSettings:
        return read_settings(await self.db.get_meta(ROUTING_META_KEY))

    async def save_settings(self, settings: RoutingSettings) -> None:
        await self.db.set_meta(ROUTING_META_KEY, settings.as_json())

    # ── the subscription endpoint ────────────────────────────────────────────

    async def view(self, template: RoutingChoice) -> RoutingView | None:
        """What a subscription of a template with this choice gets; None while the rules have never been
        switched on — one read of ``schema_meta``, and the response is what it always was."""
        settings = await self.settings()
        if not settings.on and not settings.stopped_at:
            return None
        wanted = profile_of(settings, template)
        return RoutingView(settings, await self.get(wanted) if wanted else None)
