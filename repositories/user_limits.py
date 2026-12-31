"""The limits of the people: their pause and their traffic quota (docs/access-limits.md), and how many devices
they may have (docs/devices.md): ``user_limits``.

The bytes used are written by :meth:`repositories.traffic_stats.TrafficStatsRepository.upsert_success`,
in the transaction of the traffic itself; here they are only read and set back to zero.
"""

from __future__ import annotations

from aiosqlite import Row

from db.database import Database
from models.dto import UserLimits
from models.enums import QuotaPeriod
from repositories._helpers import enum_value


def _row_to_limits(row: Row) -> UserLimits:
    return UserLimits(
        user_id=int(row["user_id"]),
        quota_bytes=int(row["quota_bytes"]) if row["quota_bytes"] is not None else None,
        quota_period=enum_value(QuotaPeriod, row["quota_period"], "user_limits.quota_period"),
        period_started_at=row["period_started_at"],
        used_down_bytes=int(row["used_down_bytes"]),
        used_up_bytes=int(row["used_up_bytes"]),
        warned_percent=int(row["warned_percent"]),
        paused_at=row["paused_at"],
        paused_until=row["paused_until"],
        device_limit=int(row["device_limit"]) if row["device_limit"] is not None else None,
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
        """Everyone who is paused or has a quota: one short row a person."""
        cursor = await self.db.conn.execute(
            "SELECT * FROM user_limits WHERE paused_at IS NOT NULL OR quota_bytes IS NOT NULL ORDER BY user_id"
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

    async def set_device_limit(self, user_id: int, limit: int | None, *, actor_user_id: int, now: str) -> None:
        """How many devices the person may have. None: as many as the common limit says, 0: any number."""
        await self.db.conn.execute(
            """
            INSERT INTO user_limits (user_id, device_limit, updated_at, updated_by) VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
              device_limit = excluded.device_limit, updated_at = excluded.updated_at, updated_by = excluded.updated_by
            """,
            (user_id, limit, now, actor_user_id),
        )
        await self.db.commit()

    async def own_device_limits(self) -> set[int]:
        """The people whom the common device limit does not concern: they have one of their own."""
        cursor = await self.db.conn.execute("SELECT user_id FROM user_limits WHERE device_limit IS NOT NULL")
        return {int(row["user_id"]) for row in await cursor.fetchall()}

    async def set_quota(
        self, user_id: int, *, quota_bytes: int | None, period: QuotaPeriod, period_started_at: str | None,
        restart: bool, actor_user_id: int, now: str,
    ) -> None:
        """The quota of the person; *quota_bytes* None takes it away. *restart*: the count starts at zero
        with *period_started_at*, otherwise what is counted so far and its period stay."""
        async with self.db.transaction():
            await self.db.conn.execute(
                """
                INSERT INTO user_limits (user_id, quota_bytes, quota_period, period_started_at, updated_at, updated_by)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                  quota_bytes = excluded.quota_bytes, quota_period = excluded.quota_period,
                  updated_at = excluded.updated_at, updated_by = excluded.updated_by,
                  warned_percent = CASE WHEN quota_bytes IS excluded.quota_bytes THEN warned_percent ELSE 0 END
                """,
                (user_id, quota_bytes, QuotaPeriod(period).value, period_started_at, now, actor_user_id),
            )
            if restart:
                await self.start_period(user_id, period_started_at)

    async def mark_warned(self, user_id: int, percent: int, *, period_started_at: str | None) -> bool:
        """The person is being told that *percent* of the quota is used. False: they have been told in this
        period, or it is not so any more: another period, another quota, a count set back to zero."""
        cursor = await self.db.conn.execute(
            """
            UPDATE user_limits SET warned_percent = ?
            WHERE user_id = ? AND period_started_at IS ? AND warned_percent < ?
              AND quota_bytes IS NOT NULL AND (used_down_bytes + used_up_bytes) * 100 >= quota_bytes * ?
            """,
            (percent, user_id, period_started_at, percent, percent),
        )
        await self.db.commit()
        return cursor.rowcount == 1

    async def start_period(self, user_id: int, started_at: str | None, *, seen: str | None = None) -> bool:
        """The count at zero from *started_at* on. *seen*: only while the period is still the one that
        began then. False: it is not."""
        guard, params = ("", ()) if seen is None else (" AND period_started_at = ?", (seen,))
        cursor = await self.db.conn.execute(
            "UPDATE user_limits SET period_started_at = ?, used_down_bytes = 0, used_up_bytes = 0, "
            f"warned_percent = 0 WHERE user_id = ?{guard}",
            (started_at, user_id, *params),
        )
        await self.db.commit()
        return cursor.rowcount == 1
