
import logging
import secrets

from aiosqlite import Row

from db.database import Database
from db.exceptions import ConcurrentModificationError
from models.dto import KeyBundle, VpnKey
from models.enums import KeyBundleKind, KeyBundleStatus
from repositories._helpers import _clamp_limit, _clamp_offset, enum_value
from repositories.vpn_keys import _row_to_vpn_key, reserve_key_number

logger = logging.getLogger(__name__)


def _generate_token() -> str:
    """Generate a fresh URL-safe subscription token (256 bits of entropy)."""
    return secrets.token_urlsafe(32)


def _row_to_key_bundle(row: Row | None) -> KeyBundle | None:
    if row is None:
        return None
    return KeyBundle(
        id=int(row["id"]),
        user_id=int(row["user_id"]),
        label=row["label"],
        note=row["note"],
        status=enum_value(KeyBundleStatus, row["status"], "key_bundles.status"),
        token=row["token"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        revoked_at=row["revoked_at"],
        deleted_at=row["deleted_at"],
        # Falls back to the primary key only for a row that predates the v33
        # backfill, which no bootstrapped database has: the migration fills every
        # existing row and create() always writes the column.
        display_no=int(row["display_no"]) if row["display_no"] is not None else int(row["id"]),
        # The column is added by v37 with DEFAULT 'extended', so every bundle that
        # predates it reads as the extended kind it has always been.
        kind=enum_value(KeyBundleKind, row["kind"], "key_bundles.kind")
        if "kind" in row.keys() and row["kind"]
        else KeyBundleKind.EXTENDED,
        template_id=int(row["template_id"]) if "template_id" in row.keys() and row["template_id"] is not None else None,
        routing_none=bool(row["routing_none"]) if "routing_none" in row.keys() else False,
        routing_stopped_at=int(row["routing_stopped_at"] or 0) if "routing_stopped_at" in row.keys() else 0,
        paused_at=row["paused_at"] if "paused_at" in row.keys() else None,
        paused_until=row["paused_until"] if "paused_until" in row.keys() else None,
    )


class KeyBundleRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def create(
        self,
        *,
        user_id: int,
        label: str,
        now: str,
        note: str | None = None,
        status: KeyBundleStatus = KeyBundleStatus.ACTIVE,
        kind: KeyBundleKind = KeyBundleKind.EXTENDED,
        template_id: int | None = None,
    ) -> KeyBundle:
        """Insert a new bundle with a freshly generated secret token and return it.

        The displayed number is reserved from the ``vpn_keys`` id space rather than
        taken from this table's own ``id``, so «All-in-One #N» continues the same
        count the user's ordinary keys are numbered from — see
        :meth:`repositories.vpn_keys.VpnKeyRepository.reserve_display_number`.
        """
        # The column carries no CHECK (like vpn_keys.transport), so the vocabulary
        # is enforced on this, the only write path.
        kind = KeyBundleKind(kind)
        token = _generate_token()
        display_no = await reserve_key_number(self.db)
        cursor = await self.db.conn.execute(
            """
            INSERT INTO key_bundles (user_id, label, note, status, token, created_at, updated_at, display_no, kind,
                                     template_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?,
                    COALESCE(?, (SELECT id FROM bundle_templates WHERE slug = ?)))
            """,
            (user_id, label, note, status.value, token, now, now, display_no, kind.value, template_id, kind.value),
        )
        await self.db.commit()
        assert cursor.lastrowid is not None
        bundle = await self.get_by_id(int(cursor.lastrowid))
        if bundle is None:
            raise RuntimeError("Key bundle insert failed")
        return bundle

    async def get_by_id(self, bundle_id: int) -> KeyBundle | None:
        """Return a bundle by primary key, or None if not found."""
        cursor = await self.db.conn.execute("SELECT * FROM key_bundles WHERE id = ?", (bundle_id,))
        row = await cursor.fetchone()
        return _row_to_key_bundle(row)

    async def get_by_token(self, token: str) -> KeyBundle | None:
        """Return the bundle addressed by a subscription token, or None if unknown."""
        cursor = await self.db.conn.execute("SELECT * FROM key_bundles WHERE token = ?", (token,))
        row = await cursor.fetchone()
        return _row_to_key_bundle(row)

    async def active_tokens(self, limit: int) -> list[str]:
        """The tokens of the ACTIVE bundles, the newest *limit* of them. Each is a credential."""
        cursor = await self.db.conn.execute(
            "SELECT token FROM key_bundles WHERE status = ? ORDER BY id DESC LIMIT ?", (KeyBundleStatus.ACTIVE.value, limit),
        )
        return [str(row["token"]) for row in await cursor.fetchall()]

    async def active_owners(self, user_id: int | None = None) -> dict[int, int]:
        """{id: owner} of the ACTIVE bundles, of *user_id* only when it is given."""
        whose, params = ("", ()) if user_id is None else (" AND user_id = ?", (user_id,))
        cursor = await self.db.conn.execute(
            f"SELECT id, user_id FROM key_bundles WHERE status = ?{whose}", (KeyBundleStatus.ACTIVE.value, *params))
        return {int(row["id"]): int(row["user_id"]) for row in await cursor.fetchall()}

    async def list_by_user(self, user_id: int, limit: int = 50, offset: int = 0) -> list[KeyBundle]:
        """Return a user's bundles, newest first, paginated.

        Same order as :meth:`repositories.vpn_keys.VpnKeyRepository.list_by_owner`,
        because «My keys» now merges the two into one date-sorted list and a
        merge is only correct when both inputs are already sorted the same way.
        """
        cursor = await self.db.conn.execute(
            """
            SELECT * FROM key_bundles
            WHERE user_id = ?
            ORDER BY created_at DESC, id DESC
            LIMIT ? OFFSET ?
            """,
            (user_id, _clamp_limit(limit), _clamp_offset(offset)),
        )
        rows = await cursor.fetchall()
        return [bundle for row in rows if (bundle := _row_to_key_bundle(row)) is not None]

    async def list_ids_by_status(self, status: KeyBundleStatus) -> list[int]:
        """Return the ids of every bundle in *status*, oldest first.

        Ids only, for a pass that re-reads each bundle under the service lock
        anyway (the admin composition reconcile): a full row read here would go
        stale by the time a long run reaches it.
        """
        cursor = await self.db.conn.execute(
            "SELECT id FROM key_bundles WHERE status = ? ORDER BY id ASC",
            (KeyBundleStatus(status).value,),
        )
        rows = await cursor.fetchall()
        return [int(row["id"]) for row in rows]

    async def count_by_user(self, user_id: int) -> int:
        """Return how many bundles a user owns (drives the list-page overflow hint)."""
        cursor = await self.db.conn.execute(
            "SELECT COUNT(*) AS total FROM key_bundles WHERE user_id = ?", (user_id,)
        )
        row = await cursor.fetchone()
        return int(row["total"]) if row is not None else 0

    async def update_note(self, bundle_id: int, note: str | None, now: str) -> None:
        """Update the note text on a bundle (mirrors ``VpnKeyRepository.update_note``)."""
        await self.db.conn.execute(
            "UPDATE key_bundles SET note = ?, updated_at = ? WHERE id = ?",
            (note, now, bundle_id),
        )
        await self.db.commit()

    async def set_kind(
        self, bundle_id: int, kind: KeyBundleKind | str, *, now: str, template_id: int | None
    ) -> None:
        """Change a bundle's kind and template — only the admin composition reconcile does
        this. *template_id* None: no template (the kind is its composition). A move to a template
        without routing rules notes when, for the apps to be told (docs/routing.md).

        Validated here for the same reason as in :meth:`create`: the column has
        no CHECK, so this and ``create`` are the only guards on its vocabulary.
        """
        kind = KeyBundleKind(kind)
        cursor = await self.db.conn.execute(
            """
            UPDATE key_bundles SET kind = ?, updated_at = ?, template_id = ?,
              routing_stopped_at = CASE
                WHEN routing_none = 1 OR template_id IS ? THEN routing_stopped_at
                WHEN NOT COALESCE((SELECT routing_none FROM bundle_templates WHERE id = ?), 0) THEN 0
                WHEN (SELECT routing_none FROM bundle_templates WHERE id = key_bundles.template_id) = 1
                  THEN MAX(routing_stopped_at,
                           (SELECT routing_stopped_at FROM bundle_templates WHERE id = key_bundles.template_id))
                ELSE COALESCE(CAST(strftime('%s', ?) AS INTEGER), 0) END
            WHERE id = ?
            """,
            (kind.value, now, template_id, template_id, template_id, now, bundle_id),
        )
        await self.db.commit()
        if cursor.rowcount == 0:
            raise RuntimeError(f"Key bundle {bundle_id} not found")

    async def set_routing(self, bundle_id: int, *, none: bool, stopped_at: int, now: str) -> None:
        """Whether the owner wants no routing rules, and since when (docs/routing.md)."""
        await self.db.conn.execute(
            "UPDATE key_bundles SET routing_none = ?, routing_stopped_at = ?, updated_at = ? WHERE id = ?",
            (int(none), stopped_at, now, bundle_id),
        )
        await self.db.commit()

    async def set_pause(self, bundle_id: int, *, paused_at: str | None, paused_until: str | None, now: str) -> None:
        """Pause the subscription until *paused_until* (None: until it is lifted), or lift the pause
        (*paused_at* None). It stays active; its keys follow in services/access_state.py."""
        await self.db.conn.execute(
            "UPDATE key_bundles SET paused_at = ?, paused_until = ?, updated_at = ? WHERE id = ?",
            (paused_at, paused_until, now, bundle_id),
        )
        await self.db.commit()

    async def attach_key_to_bundle(self, key_id: int, bundle_id: int, now: str) -> None:
        """Point a VPN key at a bundle. The FK (RESTRICT) guarantees the bundle exists."""
        await self.db.conn.execute(
            "UPDATE vpn_keys SET bundle_id = ?, updated_at = ? WHERE id = ?",
            (bundle_id, now, key_id),
        )
        await self.db.commit()

    async def get_bundle_of_key(self, key_id: int) -> KeyBundle | None:
        """Return the bundle a key is attached to, or None for a standalone key.

        The reverse of :meth:`list_keys_of_bundle`, for callers that hold a key and
        need the parent — anomaly detection, which samples backends per child key
        and has to report the bundle the user actually knows about.

        None means "not attached", which is deliberately NOT the same as "this is a
        standalone key": a bundle child whose apply failed before
        :meth:`attach_key_to_bundle` ran also has a NULL ``bundle_id``. Callers may
        use None to fall back to per-key behaviour (that is always safe), never to
        conclude that no bundle was ever intended.
        """
        cursor = await self.db.conn.execute(
            """
            SELECT b.* FROM key_bundles b
            JOIN vpn_keys k ON k.bundle_id = b.id
            WHERE k.id = ?
            """,
            (key_id,),
        )
        row = await cursor.fetchone()
        return _row_to_key_bundle(row)

    async def list_keys_of_bundle(self, bundle_id: int) -> list[VpnKey]:
        """Return every VPN key attached to a bundle, oldest first."""
        cursor = await self.db.conn.execute(
            "SELECT * FROM vpn_keys WHERE bundle_id = ? ORDER BY id ASC",
            (bundle_id,),
        )
        rows = await cursor.fetchall()
        return [key for row in rows if (key := _row_to_vpn_key(row)) is not None]

    async def set_status(
        self,
        bundle_id: int,
        status: KeyBundleStatus,
        now: str,
        *,
        allowed_from_statuses: tuple[KeyBundleStatus, ...] | None = None,
    ) -> None:
        """Set a bundle's status, stamping revoked_at/deleted_at on the matching
        transition. When ``allowed_from_statuses`` is given the update is guarded
        against a concurrent status change and raises if it matches no row."""
        # Only column-name fragments (internal constants) are interpolated; every
        # value is bound via a placeholder — no user input reaches SQL.
        set_parts = ["status = ?", "updated_at = ?"]
        params: list[object] = [status.value, now]
        if status is KeyBundleStatus.REVOKED:
            set_parts.append("revoked_at = COALESCE(revoked_at, ?)")
            params.append(now)
        elif status is KeyBundleStatus.DELETED:
            set_parts.append("deleted_at = COALESCE(deleted_at, ?)")
            params.append(now)
        where = "WHERE id = ?"
        params.append(bundle_id)
        if allowed_from_statuses:
            placeholders = ",".join("?" for _ in allowed_from_statuses)
            where += f" AND status IN ({placeholders})"
            params.extend(s.value for s in allowed_from_statuses)
        cursor = await self.db.conn.execute(
            f"UPDATE key_bundles SET {', '.join(set_parts)} {where}",
            tuple(params),
        )
        await self.db.commit()
        if allowed_from_statuses and cursor.rowcount == 0:
            raise ConcurrentModificationError(
                f"Key bundle {bundle_id} is not in an allowed status for this transition "
                "(concurrent modification?)"
            )

    async def delete(self, bundle_id: int) -> None:
        """Hard-delete a bundle row.

        Raises ``sqlite3.IntegrityError`` while any VPN key still points at the
        bundle: ``vpn_keys.bundle_id`` is ON DELETE RESTRICT, so the wrong order
        (bundle before its children) is impossible by construction rather than by
        convention. Callers must remove the children first — see
        :meth:`services.key_bundles.KeyBundleService.delete_bundle`.
        """
        await self.db.conn.execute("DELETE FROM key_bundles WHERE id = ?", (bundle_id,))
        await self.db.commit()

    async def rotate_token(self, bundle_id: int, now: str) -> str:
        """Replace a bundle's secret token with a fresh one and return it."""
        token = _generate_token()
        cursor = await self.db.conn.execute(
            "UPDATE key_bundles SET token = ?, updated_at = ? WHERE id = ?",
            (token, now, bundle_id),
        )
        await self.db.commit()
        if cursor.rowcount == 0:
            raise RuntimeError(f"Key bundle {bundle_id} not found")
        return token
