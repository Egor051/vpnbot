"""Retention of rows nobody reads once they are old (audit Z01-024).

* ``announcement_deliveries`` of a FINISHED broadcast (completed or cancelled;
  a failed one can still be resumed) older than :data:`DELIVERY_RETENTION_DAYS`: one row per recipient
  per broadcast is the database's fastest-growing table. The batch row and its
  totals stay; a pending, sending or scheduled broadcast is never touched.
* ``relay_pairings`` in a final state (completed, cancelled, expired) older than
  :data:`PAIRING_RETENTION_DAYS`: their tokens are already cleared.

Access, trial and claim requests are kept: they are the history admins read.

No loop of its own: the key-expiry job calls :meth:`DataRetentionService.prune_if_due`
on each pass and the work runs once per UTC day. Deletes go in batches of
:data:`BATCH_SIZE` rows, each its own short transaction, yielding to the event loop
between them; a pass stops after :data:`MAX_BATCHES_PER_PASS` and goes on the next
day. No VACUUM: SQLite reuses the freed pages, and a VACUUM would rewrite the
whole file on a slow disk.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Protocol

logger = logging.getLogger(__name__)

DELIVERY_RETENTION_DAYS = 90
PAIRING_RETENTION_DAYS = 30
BATCH_SIZE = 500
MAX_BATCHES_PER_PASS = 200


class _Clock(Protocol):
    def now(self) -> str: ...


class _Deliveries(Protocol):
    async def prune_finished_deliveries(self, *, before: str, limit: int = ...) -> int: ...


class _Pairings(Protocol):
    async def prune_final_pairings(self, *, before: str, limit: int = ...) -> int: ...


def _days_before(now_iso: str, days: int) -> str:
    return (datetime.fromisoformat(now_iso) - timedelta(days=days)).isoformat()


class DataRetentionService:
    def __init__(self, *, announcements: _Deliveries, relays: _Pairings, clock: _Clock) -> None:
        self.announcements = announcements
        self.relays = relays
        self.clock = clock
        self._done_day: str | None = None

    async def prune_if_due(self) -> dict[str, int] | None:
        """Run the retention once per UTC day; None when today's pass already ran."""
        now = self.clock.now()
        day = now[:10]
        if self._done_day == day:
            return None
        # Claimed before the first await, so an overlapping call skips.
        self._done_day = day
        try:
            removed = {
                "announcement_deliveries": await self._drain(
                    lambda: self.announcements.prune_finished_deliveries(
                        before=_days_before(now, DELIVERY_RETENTION_DAYS), limit=BATCH_SIZE
                    )
                ),
                "relay_pairings": await self._drain(
                    lambda: self.relays.prune_final_pairings(
                        before=_days_before(now, PAIRING_RETENTION_DAYS), limit=BATCH_SIZE
                    )
                ),
            }
        except Exception:
            self._done_day = None
            raise
        if any(removed.values()):
            logger.info("data retention: removed %s", ", ".join(f"{k}={v}" for k, v in removed.items()))
        return removed

    @staticmethod
    async def _drain(batch: Callable[[], Awaitable[int]]) -> int:
        total = 0
        for _ in range(MAX_BATCHES_PER_PASS):
            removed = await batch()
            total += removed
            if removed < BATCH_SIZE:
                break
            await asyncio.sleep(0)
        return total
