"""The limits of the people (``user_limits``, docs/access-limits.md): so far their pause. The columns of
the quota and of the device limit are there already, and nothing writes them yet."""

from __future__ import annotations

from aiosqlite import Row

from db.database import Database
from models.dto import UserLimits


def _row_to_limits(row: Row) -> UserLimits:
    return UserLimits(
        user_id=int(row["user_id"]),
        paused_at=row["paused_at"],
        paused_until=row["paused_until"],
        updated_at=row["updated_at"],
        updated_by=int(row["updated_by"]) if row["updated_by"] is not None else None,
    )


class UserLimitsRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def get(self, user_id: int) -> UserLimits | None:
        """The limits of *user_id*; None: there are none."""
        row = await self.db.conn.execute_fetchone("SELECT * FROM user_limits WHERE user_id = ?", (user_id,))
        return _row_to_limits(row) if row is not None else None

    async def list_in_force(self) -> list[UserLimits]:
        """Everyone who is paused: one short row a person."""
        cursor = await self.db.conn.execute(
            "SELECT * FROM user_limits WHERE paused_at IS NOT NULL ORDER BY user_id"
        )
        return [_row_to_limits(row) for row in await cursor.fetchall()]

    async def set_pause(
        self, user_id: int, *, paused_at: str | None, paused_until: str | None, actor_user_id: int, now: str
    ) -> None:
        """Pause the person until *paused_until* (None: until it is lifted), or lift it (*paused_at* None)."""
        await self.db.conn.execute(
            """
            INSERT INTO user_limits (user_id, paused_at, paused_until, updated_at, updated_by)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
              paused_at = excluded.paused_at, paused_until = excluded.paused_until,
              updated_at = excluded.updated_at, updated_by = excluded.updated_by
            """,
            (user_id, paused_at, paused_until, now, actor_user_id),
        )
        await self.db.commit()
