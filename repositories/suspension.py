"""The ``suspended`` state of an access: the same columns in ``vpn_keys`` and ``proxy_accesses``
(docs/access-limits.md).

The order of the writes is what makes an interrupted change safe. A stop is written here first and
confirmed once the backend has let the client go. A return takes the confirmation back, and is written
once the backend has taken the client back. So a suspended access without a confirmation is one whose
backend may be in any state: the next pass puts it right. Every update names the status it starts from,
and a revoke or a delete that came in between is never undone.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import ClassVar

from db.database import Database

ACTIVE = "active"
SUSPENDED = "suspended"
# An access that works or may work again as it is: whatever would break its return has to count it
# (models.enums.ISSUED_KEY_STATUSES is the same in Python).
ISSUED = "status IN ('active', 'suspended')"
# The same without the keys whose term has ended: what its owner uses, now or after the pause.
IN_USE = "(status = 'active' OR (status = 'suspended' AND suspend_reason IS NOT 'expired'))"


class SuspensionStore:
    """What :class:`repositories.vpn_keys.VpnKeyRepository` and
    :class:`repositories.proxy_accesses.ProxyAccessRepository` share."""

    # An internal constant, never user input: it is interpolated into the statements below.
    _suspension_table: ClassVar[str]
    db: Database

    async def mark_suspended(self, reasons: Mapping[int, str], now: str) -> list[int]:
        """Close the active ones of *reasons* (id → why). From here on nothing that looks for an active
        access finds them; the backend is still to be told. The ids closed."""
        closed = []
        async with self.db.transaction():
            for access_id, reason in reasons.items():
                cursor = await self.db.conn.execute(
                    f"UPDATE {self._suspension_table} SET status = ?, suspend_reason = ?, suspended_at = NULL, "
                    "updated_at = ? WHERE id = ? AND status = ?",
                    (SUSPENDED, reason, now, access_id, ACTIVE),
                )
                if cursor.rowcount == 1:
                    closed.append(access_id)
        return closed

    async def set_suspend_reasons(self, reasons: Mapping[int, str], now: str) -> None:
        """Another reason holds the suspended ones of *reasons* now; they stay closed."""
        async with self.db.transaction():
            for access_id, reason in reasons.items():
                await self.db.conn.execute(
                    f"UPDATE {self._suspension_table} SET suspend_reason = ?, updated_at = ? WHERE id = ? AND status = ?",
                    (reason, now, access_id, SUSPENDED),
                )

    async def confirm_suspended(self, access_ids: Iterable[int], now: str) -> None:
        """The backend has closed them. One that is confirmed already keeps its time."""
        async with self.db.transaction():
            for access_id in access_ids:
                await self.db.conn.execute(
                    f"UPDATE {self._suspension_table} SET suspended_at = ? "
                    "WHERE id = ? AND status = ? AND suspended_at IS NULL",
                    (now, access_id, SUSPENDED),
                )

    async def unconfirm_suspended(self, access_ids: Iterable[int]) -> None:
        """The backend is about to take them back: nothing says that they are closed from now on."""
        async with self.db.transaction():
            for access_id in access_ids:
                await self.db.conn.execute(
                    f"UPDATE {self._suspension_table} SET suspended_at = NULL WHERE id = ? AND status = ?",
                    (access_id, SUSPENDED),
                )

    async def unconfirm_every(self) -> None:
        """Every suspended access is to be closed once more: nothing says any longer that it is."""
        await self.db.conn.execute(
            f"UPDATE {self._suspension_table} SET suspended_at = NULL WHERE status = ? AND suspended_at IS NOT NULL",
            (SUSPENDED,),
        )
        await self.db.commit()

    async def mark_resumed(self, access_ids: Iterable[int], now: str) -> list[int]:
        """The backend has taken the suspended ones of *access_ids* back: they are active. Their ids."""
        opened = []
        async with self.db.transaction():
            for access_id in access_ids:
                cursor = await self.db.conn.execute(
                    f"UPDATE {self._suspension_table} SET status = ?, suspend_reason = NULL, suspended_at = NULL, "
                    "updated_at = ? WHERE id = ? AND status = ?",
                    (ACTIVE, now, access_id, SUSPENDED),
                )
                if cursor.rowcount == 1:
                    opened.append(access_id)
        return opened
