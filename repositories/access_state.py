"""What the accesses of a person look like to services/access_state.py: every key and SOCKS5 access that
is active or suspended, with the pause of its subscription, and none of the secrets in its payload."""

from __future__ import annotations

from dataclasses import dataclass

from aiosqlite import Row

from db.database import Database

# The last five columns of a proxy access: it has no pause or term of its own and no subscription.
_ROWS = """
SELECT k.key_type AS kind, k.id AS id, k.owner_user_id AS owner_user_id, k.status AS status,
       k.suspend_reason AS suspend_reason, k.suspended_at AS suspended_at, k.expires_at AS expires_at,
       k.paused_at AS paused_at, k.paused_until AS paused_until,
       b.paused_at AS bundle_paused_at, b.paused_until AS bundle_paused_until, k.bundle_id AS bundle_id
FROM vpn_keys k LEFT JOIN key_bundles b ON b.id = k.bundle_id
WHERE k.status IN ('active','suspended') AND {keys}
UNION ALL
SELECT p.access_type, p.id, p.owner_user_id, p.status, p.suspend_reason, p.suspended_at, NULL,
       NULL, NULL, NULL, NULL, NULL
FROM proxy_accesses p
WHERE p.access_type = 'socks5' AND p.status IN ('active','suspended') AND {proxies}
"""
# A person whose limits close something: read again and decided by services/access_state.verdict.
_LIMITED = """EXISTS (
  SELECT 1 FROM user_limits l WHERE l.user_id = {owner}
  AND (l.paused_at IS NOT NULL OR l.used_down_bytes + l.used_up_bytes >= l.quota_bytes)
)"""


@dataclass(frozen=True, slots=True)
class Pause:
    """The pause of a subscription."""

    paused_at: str | None
    paused_until: str | None


@dataclass(frozen=True, slots=True)
class AccessRow:
    """One access. *kind*: the key type or the proxy type; an id is unique only together with it."""

    kind: str
    id: int
    owner_user_id: int
    suspended: bool
    suspend_reason: str | None
    # When the backend confirmed that it is closed.
    suspended_at: str | None
    expires_at: str | None
    paused_at: str | None
    paused_until: str | None
    bundle: Pause
    # The subscription of the key; None: a single one.
    bundle_id: int | None = None


def _access_row(row: Row) -> AccessRow:
    return AccessRow(
        kind=str(row["kind"]),
        id=int(row["id"]),
        owner_user_id=int(row["owner_user_id"]),
        suspended=row["status"] == "suspended",
        suspend_reason=row["suspend_reason"],
        suspended_at=row["suspended_at"],
        expires_at=row["expires_at"],
        paused_at=row["paused_at"],
        paused_until=row["paused_until"],
        bundle=Pause(row["bundle_paused_at"], row["bundle_paused_until"]),
        bundle_id=int(row["bundle_id"]) if row["bundle_id"] is not None else None,
    )


class AccessStateRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def of_user(self, user_id: int) -> list[AccessRow]:
        """Every access of *user_id* that is active or suspended."""
        cursor = await self.db.conn.execute(
            _ROWS.format(keys="k.owner_user_id = ?", proxies="p.owner_user_id = ?") + "ORDER BY 1, 2", (user_id, user_id)
        )
        return [_access_row(row) for row in await cursor.fetchall()]

    async def candidates(self) -> list[AccessRow]:
        """Every access that may not be in the state it should be in: a suspended one, one with a pause
        above it, one of a person who is paused or out of traffic. An active key whose term has passed
        is not among them: that is the job of services/key_expiry.py, at its own interval."""
        cursor = await self.db.conn.execute(
            _ROWS.format(
                keys="(k.status = 'suspended' OR k.paused_at IS NOT NULL OR b.paused_at IS NOT NULL OR "
                + _LIMITED.format(owner="k.owner_user_id") + ")",
                proxies="(p.status = 'suspended' OR " + _LIMITED.format(owner="p.owner_user_id") + ")",
            )
            + "ORDER BY 1, 2"
        )
        return [_access_row(row) for row in await cursor.fetchall()]
