
import json
import logging
import secrets
from collections.abc import Collection, Sequence
from typing import Any, ClassVar

from aiosqlite import Row

from config.validators import RELAY_NAME_PATTERN
from db.database import Database
from db.exceptions import ConcurrentModificationError
from models.dto import OwnerTrafficTotals, VpnKey
from models.enums import SuspendReason, VpnKeyStatus, VpnKeyType
from repositories._helpers import _clamp_limit, _clamp_offset, enum_value, json_loads_dict
from repositories.suspension import ISSUED, SuspensionStore
from repositories.traffic_scope import traffic_rows_query
from services.errors import InvalidTransition
from services.key_types import OwnTypeGone
from services.relay import RelayUnavailable
from utils.spider_x import pick_spider_x

logger = logging.getLogger(__name__)

# Appended to a WHERE clause to keep the children of all-in-one bundles out of a
# result set.
#
# Deliberately an anti-join and NOT ``bundle_id IS NULL``: that predicate is
# ambiguous, because a child whose apply died before ``attach_key_to_bundle`` ran
# also has a NULL bundle_id (see ``tests/test_key_bundles.py::
# test_null_bundle_id_cannot_distinguish_standalone_from_unfinished_child``). This
# form asks the exact question the list needs — "does a bundle own this row?" —
# and so keeps such wreckage visible in the key list instead of hiding it behind a
# bundle card that does not list it either.
#
# The column is added by migration v32 and is in ``schema.sql`` for a fresh
# database, so it is always present by the time a repository call runs. Kept as a
# constant (interpolated, never parameterised) so the two paginated queries below
# cannot drift apart; the values themselves stay bound.
#
# ``BUNDLE_OWNED`` is that question on its own; ``is_bundle_member`` asks it in the
# positive, so the list filter and the per-key answer are one predicate.
BUNDLE_OWNED = "EXISTS (SELECT 1 FROM key_bundles b WHERE b.id = vpn_keys.bundle_id)"
_BUNDLED_FILTER = f" AND NOT {BUNDLE_OWNED}"
# Whether there is a key type of the admin's own with the code ? (a deleted one keeps its row).
_OWN_TYPE_THERE = "EXISTS (SELECT 1 FROM key_types WHERE code = ? AND deleted_at IS NULL)"
# Ids or labels bound to one statement (an older SQLite takes 999 parameters at most).
_IDS_PER_QUERY = 500


def _json_loads(value: str) -> dict[str, object]:
    return json_loads_dict(value, "vpn_keys payload/public_payload")


def _row_to_vpn_key(row: Row | None) -> VpnKey | None:
    if row is None:
        return None
    keys = row.keys() if hasattr(row, "keys") else []
    return VpnKey(
        id=int(row["id"]),
        owner_user_id=int(row["owner_user_id"]),
        username=row["username"],
        key_type=enum_value(VpnKeyType, row["key_type"], "vpn_keys.key_type"),
        status=enum_value(VpnKeyStatus, row["status"], "vpn_keys.status"),
        note=row["note"],
        uuid=row["uuid"],
        email_label=row["email_label"],
        public_key=row["public_key"],
        client_ip=row["client_ip"],
        payload=_json_loads(row["payload_json"]),
        public_payload=_json_loads(row["public_payload_json"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        revoked_at=row["revoked_at"],
        expires_at=row["expires_at"] if "expires_at" in keys else None,
        deleted_at=row["deleted_at"],
        created_by=int(row["created_by"]),
        revoked_by=row["revoked_by"],
        deleted_by=row["deleted_by"],
        transport=str(row["transport"]) if "transport" in keys and row["transport"] else "tcp",
        xhttp_profile=str(row["xhttp_profile"]) if "xhttp_profile" in keys and row["xhttp_profile"] else "base",
        spider_x=str(row["spider_x"]) if "spider_x" in keys and row["spider_x"] else None,
        relay=str(row["relay"]) if "relay" in keys and row["relay"] else None,
        name_rand=str(row["name_rand"]) if "name_rand" in keys and row["name_rand"] else "",
        own_type=str(row["own_type"]) if "own_type" in keys and row["own_type"] else None,
        suspend_reason=row["suspend_reason"] if "suspend_reason" in keys else None,
        suspended_at=row["suspended_at"] if "suspended_at" in keys else None,
        paused_at=row["paused_at"] if "paused_at" in keys else None,
        paused_until=row["paused_until"] if "paused_until" in keys else None,
    )


def _checked_relay(relay: str | None) -> str | None:
    """The relay value to store: None (direct key) or a well-formed relay name.

    The column has no CHECK (like transport), so the format is enforced here, on
    the one write path every key goes through. Whether the relay is actually
    configured is a service-level question (services.relay); this only keeps a
    malformed value out of the database.
    """
    if relay is None:
        return None
    if RELAY_NAME_PATTERN.fullmatch(relay) is None:
        raise ValueError(f"invalid relay name for vpn_keys.relay: {relay!r}")
    return relay


async def reserve_key_number(db: Database) -> int:
    """Reserve and return a number in the ``vpn_keys`` id space.

    Exists so an all-in-one bundle — a row in a *different* table with its own
    AUTOINCREMENT sequence — can be numbered from the same running count as
    ordinary keys instead of restarting at «#1» next to keys numbered «#176».

    The reservation is made by advancing the AUTOINCREMENT high-water mark SQLite
    keeps in ``sqlite_sequence``: the next ``INSERT INTO vpn_keys`` then starts
    *after* the number handed out here, so a key can never be given a number a
    bundle already shows. That is a stronger guarantee than picking ``MAX(id) + 1``,
    which the very next key insert would happily collide with.

    The only other writer of ``sqlite_sequence`` is a table rebuild
    (``Database._rebuild_table``), which carries this counter over as it is.
    Bumping the counter upwards is the one safe edit to make there — SQLite derives
    the next rowid from it, so a larger value only skips numbers, it cannot corrupt
    existing rows. The counter row does not exist until the table has been inserted
    into at least once, hence the INSERT OR IGNORE seed.

    Deliberately ``UPDATE`` + ``SELECT`` rather than ``UPDATE … RETURNING``:
    RETURNING needs SQLite ≥ 3.35 and no production query relies on it today, so
    this does not raise the project's minimum. Both statements run on the one
    serialized aiosqlite connection, so no other writer can interleave.

    A module-level function rather than a ``VpnKeyRepository`` method because no key
    path needs it: the numbers it hands out are consumed entirely by
    :meth:`repositories.key_bundles.KeyBundleRepository.create`.
    """
    await db.conn.execute(
        """
        INSERT OR IGNORE INTO sqlite_sequence (name, seq)
        VALUES ('vpn_keys', (SELECT IFNULL(MAX(id), 0) FROM vpn_keys))
        """
    )
    await db.conn.execute("UPDATE sqlite_sequence SET seq = seq + 1 WHERE name = 'vpn_keys'")
    cursor = await db.conn.execute("SELECT seq FROM sqlite_sequence WHERE name = 'vpn_keys'")
    row = await cursor.fetchone()
    if row is None:
        raise RuntimeError("vpn_keys AUTOINCREMENT counter is missing — cannot reserve a number")
    return int(row["seq"])


class VpnKeyRepository(SuspensionStore):
    _suspension_table: ClassVar[str] = "vpn_keys"

    def __init__(self, db: Database) -> None:
        self.db = db

    async def create_pending(
        self,
        *,
        owner_user_id: int,
        username: str | None,
        key_type: VpnKeyType,
        note: str | None,
        payload: dict[str, Any],
        public_payload: dict[str, Any],
        created_by: int,
        now: str,
        uuid: str | None = None,
        email_label: str | None = None,
        public_key: str | None = None,
        client_ip: str | None = None,
        expires_at: str | None = None,
        transport: str = "tcp",
        xhttp_profile: str = "base",
        spider_x: str | None = None,
        relay: str | None = None,
        own_type: str | None = None,
    ) -> VpnKey:
        """Insert a new VPN key in pending-apply status and return it.

        A key through a relay is inserted only if that relay exists and is
        enabled AT THE MOMENT OF THE INSERT — checked by the INSERT itself, so the
        check and the write are one statement. The services check the relay
        before they start (``require_relay_for_issue``), but several awaits
        follow; a relay deleted in the admin panel meanwhile would otherwise get
        a key that names a relay that no longer exists. Paired with the relay
        delete, which removes the row only while no key names it (also one
        statement), exactly one of the two wins. Raises
        :class:`services.relay.RelayUnavailable` (nothing written) when the
        relay is gone or switched off. The same for *own_type*, the code of the admin's own key
        type, and its delete (:meth:`repositories.key_types.KeyTypeRepository.delete`):
        :class:`services.key_types.OwnTypeGone`.
        """
        relay = _checked_relay(relay)
        guards: list[str] = []
        guard_params: list[object] = []
        if relay is not None:
            guards.append("EXISTS (SELECT 1 FROM relays WHERE name = ? AND enabled = 1)")
            guard_params.append(relay)
        if own_type is not None:
            guards.append(_OWN_TYPE_THERE)
            guard_params.append(own_type)
        guard = f" WHERE {' AND '.join(guards)}" if guards else ""
        cursor = await self.db.conn.execute(
            """
            INSERT INTO vpn_keys (
              owner_user_id, username, key_type, status, note,
              uuid, email_label, public_key, client_ip,
              payload_json, public_payload_json,
              created_at, updated_at, created_by, expires_at, transport, xhttp_profile, spider_x,
              relay, name_rand, own_type
            )
            SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
            """
            + guard,
            (
                owner_user_id,
                username,
                key_type.value,
                VpnKeyStatus.PENDING_APPLY.value,
                note,
                uuid,
                email_label,
                public_key,
                client_ip,
                json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                json.dumps(public_payload, ensure_ascii=False, separators=(",", ":")),
                now,
                now,
                created_by,
                expires_at,
                transport,
                xhttp_profile,
                spider_x,
                relay,
                # {rand} of the display name: drawn once, here, and kept (key templates).
                secrets.token_hex(6),
                own_type,
                *guard_params,
            ),
        )
        await self.db.commit()
        if guards and cursor.rowcount != 1:
            there = await self.db.conn.execute(f"SELECT 1 WHERE {_OWN_TYPE_THERE}", (own_type,))
            if own_type is not None and await there.fetchone() is None:
                raise OwnTypeGone(own_type)
            raise RelayUnavailable(relay or "")
        assert cursor.lastrowid is not None
        key = await self.get_by_id(int(cursor.lastrowid))
        if key is None:
            raise RuntimeError("VPN key insert failed")
        return key

    async def create_key(
        self,
        *,
        owner_user_id: int,
        username: str | None,
        key_type: VpnKeyType,
        note: str | None,
        payload: dict[str, Any],
        public_payload: dict[str, Any],
        created_by: int,
        now: str,
        uuid: str | None = None,
        email_label: str | None = None,
        public_key: str | None = None,
        client_ip: str | None = None,
        expires_at: str | None = None,
        transport: str = "tcp",
        xhttp_profile: str = "base",
        spider_x: str | None = None,
        relay: str | None = None,
    ) -> VpnKey:
        """Create a new VPN key and return it."""
        return await self.create_pending(
            owner_user_id=owner_user_id,
            username=username,
            key_type=key_type,
            note=note,
            payload=payload,
            public_payload=public_payload,
            created_by=created_by,
            now=now,
            uuid=uuid,
            email_label=email_label,
            public_key=public_key,
            client_ip=client_ip,
            expires_at=expires_at,
            transport=transport,
            xhttp_profile=xhttp_profile,
            spider_x=spider_x,
            relay=relay,
        )

    async def get_by_id(self, key_id: int) -> VpnKey | None:
        """Return VPN key by primary key, or None if not found.

        Does NOT filter by status. Caller must check key.status when only
        ACTIVE or non-revoked keys are acceptable.
        """
        cursor = await self.db.conn.execute("SELECT * FROM vpn_keys WHERE id = ?", (key_id,))
        row = await cursor.fetchone()
        return _row_to_vpn_key(row)

    async def get_key_by_id(self, key_id: int) -> VpnKey | None:
        """Return a VPN key by primary key, or None if not found."""
        return await self.get_by_id(key_id)

    async def list_by_owner(
        self,
        owner_user_id: int,
        limit: int = 20,
        offset: int = 0,
        *,
        exclude_bundled: bool = False,
    ) -> list[VpnKey]:
        """Return a paginated list of an owner's non-deleted VPN keys, newest first.

        ``exclude_bundled`` drops the children of all-in-one bundles: they are
        managed through their parent bundle, never one by one, so the user-facing
        key list hides them. Must always be passed together with the matching
        :meth:`count_by_owner` call — a filter on one side only would skew the
        page count.
        """
        cursor = await self.db.conn.execute(
            f"""
            SELECT * FROM vpn_keys
            WHERE owner_user_id = ? AND status != ?{_BUNDLED_FILTER if exclude_bundled else ""}
            ORDER BY created_at DESC, id DESC
            LIMIT ? OFFSET ?
            """,
            (owner_user_id, VpnKeyStatus.DELETED.value, _clamp_limit(limit), _clamp_offset(offset)),
        )
        rows = await cursor.fetchall()
        return [key for row in rows if (key := _row_to_vpn_key(row)) is not None]

    async def count_traffic_supported(self) -> int:
        """Return the number of non-deleted keys whose type supports traffic stats."""
        cursor = await self.db.conn.execute(
            "SELECT COUNT(*) AS cnt FROM vpn_keys WHERE key_type IN (?, ?, ?) AND status != ?",
            (
                VpnKeyType.XRAY.value,
                VpnKeyType.AWG.value,
                VpnKeyType.HYSTERIA2.value,
                VpnKeyStatus.DELETED.value,
            ),
        )
        row = await cursor.fetchone()
        return int(row["cnt"]) if row is not None else 0

    async def list_traffic_supported(self, limit: int = 20, offset: int = 0) -> list[VpnKey]:
        """Return a paginated list of non-deleted keys whose type supports traffic stats."""
        cursor = await self.db.conn.execute(
            """
            SELECT * FROM vpn_keys
            WHERE key_type IN (?, ?, ?) AND status != ?
            ORDER BY created_at DESC, id DESC
            LIMIT ? OFFSET ?
            """,
            (
                VpnKeyType.XRAY.value,
                VpnKeyType.AWG.value,
                VpnKeyType.HYSTERIA2.value,
                VpnKeyStatus.DELETED.value,
                _clamp_limit(limit),
                _clamp_offset(offset),
            ),
        )
        rows = await cursor.fetchall()
        return [key for row in rows if (key := _row_to_vpn_key(row)) is not None]

    async def count_by_owner(self, owner_user_id: int, *, exclude_bundled: bool = False) -> int:
        """Return the number of non-deleted VPN keys owned by a user.

        ``exclude_bundled`` has the same meaning as in :meth:`list_by_owner` and
        must be kept in step with it so pagination stays consistent.
        """
        cursor = await self.db.conn.execute(
            f"""
            SELECT COUNT(*) AS cnt
            FROM vpn_keys
            WHERE owner_user_id = ? AND status != ?{_BUNDLED_FILTER if exclude_bundled else ""}
            """,
            (owner_user_id, VpnKeyStatus.DELETED.value),
        )
        row = await cursor.fetchone()
        return int(row["cnt"]) if row is not None else 0

    async def is_bundle_member(self, key_id: int) -> bool:
        """Whether an all-in-one bundle owns this key row.

        The positive form of the list filter above (``BUNDLE_OWNED``), so it gives
        the same answer the key list does — and is not ``bundle_id IS NOT NULL``
        either: a child whose apply died before it was attached has a NULL
        bundle_id and answers False here, i.e. it is treated as the standalone key
        the subscription (which lists children BY bundle_id) also does not serve.
        """
        cursor = await self.db.conn.execute(
            f"SELECT 1 FROM vpn_keys WHERE id = ? AND {BUNDLE_OWNED} LIMIT 1",
            (key_id,),
        )
        return await cursor.fetchone() is not None

    async def relayout_spider_x(self, pool: tuple[str, ...], now: str) -> int:
        """Give every xray key whose STORED spiderX is not in *pool* the pick a fresh key
        would get from it (``utils.spider_x.pick_spider_x``: SHA-256 of the UUID), in one
        transaction; the number of keys changed.

        The explicit step of «🌐 Сайт» after the pool followed a new site (docs/site.md) —
        NOT the every-start backfill, which only ever fills a NULL (an assigned value is
        never overwritten there: tests/test_schema_upgrade_row_fidelity.py). A key whose
        value is still in the pool keeps it (its link does not change), a NULL stays NULL
        (the backfill's), an empty pool changes nothing (spx is off).
        """
        if not pool:
            return 0
        keep = set(pool)
        changed = 0
        async with self.db.transaction():
            cursor = await self.db.conn.execute(
                "SELECT id, uuid, payload_json, spider_x FROM vpn_keys "
                "WHERE key_type = ? AND spider_x IS NOT NULL",
                (VpnKeyType.XRAY.value,),
            )
            for row in await cursor.fetchall():
                if row["spider_x"] in keep:
                    continue
                uuid_value = str(row["uuid"] or _json_loads(row["payload_json"]).get("uuid") or "").strip()
                value = pick_spider_x(uuid_value, pool) if uuid_value else None
                if value is None or value == row["spider_x"]:
                    continue
                await self.db.conn.execute(
                    "UPDATE vpn_keys SET spider_x = ?, updated_at = ? WHERE id = ?",
                    (value, now, int(row["id"])),
                )
                changed += 1
        return changed

    async def count_by_owner_and_type(self, owner_user_id: int, key_type: VpnKeyType) -> int:
        """Return the number of non-deleted keys owned by a user of the given type."""
        cursor = await self.db.conn.execute(
            """
            SELECT COUNT(*) AS cnt
            FROM vpn_keys
            WHERE owner_user_id = ? AND key_type = ? AND status != ?
            """,
            (owner_user_id, key_type.value, VpnKeyStatus.DELETED.value),
        )
        row = await cursor.fetchone()
        return int(row["cnt"]) if row is not None else 0

    async def count_by_owners(self, owner_user_ids: list[int]) -> dict[int, int]:
        """Return non-deleted key counts per owner for the given user ids."""
        if not owner_user_ids:
            return {}
        placeholders = ",".join("?" for _ in owner_user_ids)
        cursor = await self.db.conn.execute(
            f"""
            SELECT owner_user_id, COUNT(*) AS cnt
            FROM vpn_keys
            WHERE owner_user_id IN ({placeholders}) AND status != ?
            GROUP BY owner_user_id
            """,
            (*owner_user_ids, VpnKeyStatus.DELETED.value),
        )
        rows = await cursor.fetchall()
        return {int(row["owner_user_id"]): int(row["cnt"]) for row in rows}

    async def count_by_owner_statuses(self, owner_user_id: int, statuses: set[VpnKeyStatus]) -> int:
        """Return the number of an owner's keys having any of the given statuses."""
        if not statuses:
            return 0
        placeholders = ",".join("?" for _ in statuses)
        cursor = await self.db.conn.execute(
            f"""
            SELECT COUNT(*) AS cnt
            FROM vpn_keys
            WHERE owner_user_id = ? AND status IN ({placeholders})
            """,
            (owner_user_id, *(status.value for status in statuses)),
        )
        row = await cursor.fetchone()
        return int(row["cnt"]) if row is not None else 0

    async def count_active_single(self, owner_user_id: int) -> int:
        """How many ACTIVE keys of the owner are in no subscription: each takes a place of a device
        (docs/devices.md)."""
        row = await self.db.conn.execute_fetchone(
            f"SELECT COUNT(*) AS cnt FROM vpn_keys WHERE owner_user_id = ? AND status = ?{_BUNDLED_FILTER}",
            (owner_user_id, VpnKeyStatus.ACTIVE.value),
        )
        return int(row["cnt"]) if row is not None else 0

    async def sum_traffic_for_owner(self, owner_user_id: int) -> OwnerTrafficTotals:
        """Return an owner's ↓/↑ totals of all time, deleted keys included, plus how many
        rows fed them.

        The one figure of an account (:mod:`repositories.traffic_scope`): the cabinet, the
        user card, a subscription's screen and the ``Subscription-Userinfo`` header take it
        from here, and the dashboard's top aggregates the same rows.

        ``measured_keys`` is what lets a caller tell a real zero from an absence:
        the subscription header claims a counter only when one exists.
        """
        rows_sql, params = traffic_rows_query(owner_user_id=owner_user_id)
        cursor = await self.db.conn.execute(
            f"""
            SELECT
              COALESCE(SUM(downloaded_bytes), 0) AS down,
              COALESCE(SUM(uploaded_bytes), 0) AS up,
              COUNT(*) AS rows_counted
            FROM {rows_sql}
            """,
            params,
        )
        row = await cursor.fetchone()
        if row is None:
            return OwnerTrafficTotals(downloaded_bytes=0, uploaded_bytes=0, measured_keys=0)
        return OwnerTrafficTotals(
            downloaded_bytes=int(row["down"]),
            uploaded_bytes=int(row["up"]),
            measured_keys=int(row["rows_counted"]),
        )

    async def list_recent_by_owner(self, owner_user_id: int, limit: int = 10) -> list[VpnKey]:
        """Return an owner's most recent non-deleted VPN keys."""
        return await self.list_by_owner(owner_user_id, limit=limit, offset=0)

    async def list_keys_by_owner_and_type(
        self,
        owner_user_id: int,
        key_type: VpnKeyType,
        limit: int = 20,
        offset: int = 0,
    ) -> list[VpnKey]:
        """Return a paginated list of an owner's non-deleted keys of the given type."""
        return await self.list_by_owner_and_type(owner_user_id, key_type, limit=limit, offset=offset)

    async def list_by_owner_and_type(
        self,
        owner_user_id: int,
        key_type: VpnKeyType,
        limit: int = 20,
        offset: int = 0,
    ) -> list[VpnKey]:
        """Return a paginated list of an owner's non-deleted keys of the given type, newest first."""
        cursor = await self.db.conn.execute(
            """
            SELECT * FROM vpn_keys
            WHERE owner_user_id = ? AND key_type = ? AND status != ?
            ORDER BY created_at DESC, id DESC
            LIMIT ? OFFSET ?
            """,
            (owner_user_id, key_type.value, VpnKeyStatus.DELETED.value, _clamp_limit(limit), _clamp_offset(offset)),
        )
        rows = await cursor.fetchall()
        return [key for row in rows if (key := _row_to_vpn_key(row)) is not None]

    async def list_by_owner_statuses(
        self,
        owner_user_id: int,
        statuses: set[VpnKeyStatus],
        limit: int = 100,
        offset: int = 0,
    ) -> list[VpnKey]:
        """Return a paginated list of an owner's keys filtered by the given statuses, oldest first."""
        if not statuses:
            return []
        placeholders = ",".join("?" for _ in statuses)
        cursor = await self.db.conn.execute(
            f"""
            SELECT * FROM vpn_keys
            WHERE owner_user_id = ? AND status IN ({placeholders})
            ORDER BY created_at ASC, id ASC
            LIMIT ? OFFSET ?
            """,
            (owner_user_id, *(status.value for status in statuses), _clamp_limit(limit), _clamp_offset(offset)),
        )
        rows = await cursor.fetchall()
        return [key for row in rows if (key := _row_to_vpn_key(row)) is not None]

    async def list_by_statuses(
        self,
        statuses: set[VpnKeyStatus],
        limit: int = 500,
        offset: int = 0,
    ) -> list[VpnKey]:
        """Return a paginated list of keys filtered by the given statuses, oldest updated first.

        NOTE: LIMIT/OFFSET paginated and capped at 500 — NOT suitable for a full
        sweep of every matching key. Callers that must process all rows should
        use the keyset-paginated list_by_type_statuses(after_id=...) loop instead
        (every production scan already does).
        """
        if not statuses:
            return []
        placeholders = ",".join("?" for _ in statuses)
        cursor = await self.db.conn.execute(
            f"""
            SELECT * FROM vpn_keys
            WHERE status IN ({placeholders})
            ORDER BY updated_at ASC, id ASC
            LIMIT ? OFFSET ?
            """,
            (*(status.value for status in statuses), _clamp_limit(limit), _clamp_offset(offset)),
        )
        rows = await cursor.fetchall()
        return [key for row in rows if (key := _row_to_vpn_key(row)) is not None]

    async def list_by_type_statuses(
        self,
        key_type: VpnKeyType,
        statuses: set[VpnKeyStatus],
        limit: int = 500,
        offset: int = 0,
        after_id: int | None = None,
    ) -> list[VpnKey]:
        """Return keys of a type with the given statuses, optionally keyset-paginated by id."""
        if not statuses:
            return []
        placeholders = ",".join("?" for _ in statuses)
        after_sql = ""
        params: list[object] = [key_type.value, *(status.value for status in statuses)]
        if after_id is not None:
            after_sql = "AND id > ?"
            params.append(after_id)
        params.extend([_clamp_limit(limit), _clamp_offset(offset)])
        cursor = await self.db.conn.execute(
            f"""
            SELECT * FROM vpn_keys
            WHERE key_type = ? AND status IN ({placeholders})
              {after_sql}
            ORDER BY id ASC
            LIMIT ? OFFSET ?
            """,
            tuple(params),
        )
        rows = await cursor.fetchall()
        return [key for row in rows if (key := _row_to_vpn_key(row)) is not None]

    async def list_suspended(self, key_type: VpnKeyType, key_ids: Collection[int]) -> list[VpnKey]:
        """The suspended ones of *key_ids*, read anew: what a backend closes or takes back under its lock."""
        keys: list[VpnKey] = []
        ids = sorted(key_ids)
        for start in range(0, len(ids), _IDS_PER_QUERY):
            page = ids[start:start + _IDS_PER_QUERY]
            cursor = await self.db.conn.execute(
                f"SELECT * FROM vpn_keys WHERE key_type = ? AND status = ? AND id IN ({','.join('?' for _ in page)}) "
                "ORDER BY id",
                (key_type.value, VpnKeyStatus.SUSPENDED.value, *page),
            )
            keys += [key for row in await cursor.fetchall() if (key := _row_to_vpn_key(row)) is not None]
        return keys

    async def missing_ids(self, key_ids: Collection[int]) -> set[int]:
        """Those of *key_ids* that have no row any more: the keys that were deleted."""
        missing = set(key_ids)
        ids = sorted(missing)
        for start in range(0, len(ids), _IDS_PER_QUERY):
            page = ids[start:start + _IDS_PER_QUERY]
            cursor = await self.db.conn.execute(
                f"SELECT id FROM vpn_keys WHERE id IN ({','.join('?' for _ in page)})", tuple(page))
            missing -= {int(row["id"]) for row in await cursor.fetchall()}
        return missing

    async def list_active_hysteria2(self, *, suspended: bool = False) -> list[VpnKey]:
        """Return all active Hysteria2 keys (label + secret live in payload_json).
        *suspended*: the suspended ones too.

        A bot-side query helper (currently used by tests and available to
        lifecycle/diagnostic code). It is deliberately NOT on the auth hot path:
        the hy2_auth endpoint runs in a separate process with a read-only DB
        connection and its own parameterised SELECT, and never imports this
        repository (no bot/aiogram dependencies).
        """
        other = VpnKeyStatus.SUSPENDED if suspended else VpnKeyStatus.ACTIVE
        cursor = await self.db.conn.execute(
            "SELECT * FROM vpn_keys WHERE key_type = ? AND status IN (?, ?) ORDER BY id ASC",
            (VpnKeyType.HYSTERIA2.value, VpnKeyStatus.ACTIVE.value, other.value),
        )
        rows = await cursor.fetchall()
        return [key for row in rows if (key := _row_to_vpn_key(row)) is not None]

    async def hysteria2_auth_ids(self, labels: Collection[str]) -> set[str]:
        """The auth ids of the Hysteria2 keys with these *labels* that give access or may give it again (a
        suspended one). As hy2_auth/store.py reads them: whoever is online with another id is cut."""
        there: set[str] = set()
        asked = sorted(labels)
        for start in range(0, len(asked), _IDS_PER_QUERY):
            page = asked[start:start + _IDS_PER_QUERY]
            cursor = await self.db.conn.execute(
                f"SELECT email_label, payload_json FROM vpn_keys WHERE key_type = ? AND {ISSUED} "
                f"AND email_label IN ({','.join('?' for _ in page)})",
                (VpnKeyType.HYSTERIA2.value, *page),
            )
            for row in await cursor.fetchall():
                auth_id = _json_loads(row["payload_json"]).get("auth_id")
                there.add(auth_id if isinstance(auth_id, str) and auth_id else str(row["email_label"]))
        return there

    async def mark_active(
        self,
        key_id: int,
        now: str,
        payload: dict[str, Any] | None = None,
        public_payload: dict[str, Any] | None = None,
    ) -> None:
        """Transition a pending or apply-failed VPN key to active, updating payloads.

        payload/public_payload are written ONLY when provided; when omitted the
        stored JSON is left byte-for-byte untouched. This avoids clobbering an
        already-corrupt payload_json with the ``{"_corrupted": true}`` sentinel
        that ``json_loads_dict`` substitutes on a parse failure — re-serializing
        the parsed DTO would otherwise overwrite the recoverable original bytes.
        """
        async with self.db.transaction():
            current = await self.get_by_id(key_id)
            if current is None:
                raise RuntimeError("VPN key not found")
            # Only column-name fragments (internal constants) are interpolated;
            # every value is bound via a placeholder — no user input reaches SQL.
            set_parts = ["status = ?", "updated_at = ?"]
            params: list[object] = [VpnKeyStatus.ACTIVE.value, now]
            if payload is not None:
                set_parts.append("payload_json = ?")
                params.append(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
            if public_payload is not None:
                set_parts.append("public_payload_json = ?")
                params.append(json.dumps(public_payload, ensure_ascii=False, separators=(",", ":")))
            params.extend([key_id, VpnKeyStatus.PENDING_APPLY.value, VpnKeyStatus.APPLY_FAILED.value])
            cursor = await self.db.conn.execute(
                f"""
                UPDATE vpn_keys
                SET {", ".join(set_parts)}
                WHERE id = ? AND status IN (?, ?)
                """,
                tuple(params),
            )
            if cursor.rowcount == 0:
                logger.warning(
                    "mark_active: VPN key %s skipped — not in a transitionable status (concurrent modification?)",
                    key_id,
                )

    async def set_status(
        self,
        key_id: int,
        status: VpnKeyStatus,
        now: str,
        *,
        allowed_from_statuses: tuple[VpnKeyStatus, ...] | None = None,
    ) -> None:
        """Set a VPN key's status, raising if it is not in an allowed source status."""
        if allowed_from_statuses:
            placeholders = ",".join("?" for _ in allowed_from_statuses)
            cursor = await self.db.conn.execute(
                f"UPDATE vpn_keys SET status = ?, updated_at = ? WHERE id = ? AND status IN ({placeholders})",
                (status.value, now, key_id, *(s.value for s in allowed_from_statuses)),
            )
            await self.db.commit()
            if cursor.rowcount == 0:
                raise ConcurrentModificationError(
                    f"VPN key {key_id} is not in an allowed status for this transition (concurrent modification?)"
                )
        else:
            await self.db.conn.execute(
                "UPDATE vpn_keys SET status = ?, updated_at = ? WHERE id = ?",
                (status.value, now, key_id),
            )
            await self.db.commit()

    async def set_pause(self, key_id: int, *, paused_at: str | None, paused_until: str | None, now: str) -> None:
        """Pause this very key until *paused_until* (None: until it is lifted), or lift the pause
        (*paused_at* None). The status follows in services/access_state.py."""
        await self.db.conn.execute(
            "UPDATE vpn_keys SET paused_at = ?, paused_until = ?, updated_at = ? WHERE id = ?",
            (paused_at, paused_until, now, key_id),
        )
        await self.db.commit()

    async def set_expiry(self, key_ids: Sequence[int], expires_at: str | None, now: str) -> None:
        """One term for all of *key_ids* (None: without a term). The reminders count anew."""
        async with self.db.transaction():
            for key_id in key_ids:
                await self.db.conn.execute(
                    "UPDATE vpn_keys SET expires_at = ?, expiry_notified_days = NULL, updated_at = ? WHERE id = ?",
                    (expires_at, now, key_id),
                )

    async def update_key_status(self, key_id: int, status: VpnKeyStatus, now: str) -> None:
        """Update a VPN key's status unconditionally."""
        await self.set_status(key_id, status, now)

    async def mark_revoked(self, key_id: int, actor_user_id: int, now: str) -> None:
        """Mark a VPN key as revoked, raising if already revoked or deleted."""
        cursor = await self.db.conn.execute(
            """
            UPDATE vpn_keys
            SET status = ?, updated_at = ?, revoked_at = COALESCE(revoked_at, ?), revoked_by = COALESCE(revoked_by, ?),
                client_ip = NULL
            WHERE id = ? AND status NOT IN (?, ?)
            """,
            (VpnKeyStatus.REVOKED.value, now, now, actor_user_id, key_id,
             VpnKeyStatus.REVOKED.value, VpnKeyStatus.DELETED.value),
        )
        await self.db.commit()
        if cursor.rowcount != 1:
            raise InvalidTransition(
                f"VPN key {key_id} is already revoked or deleted",
                key="err_key_already_revoked", params={"key_id": key_id},
            )

    async def mark_deleted(self, key_id: int, actor_user_id: int, now: str) -> None:
        """Mark a VPN key as deleted, raising if already deleted."""
        cursor = await self.db.conn.execute(
            """
            UPDATE vpn_keys
            SET status = ?, updated_at = ?, deleted_at = COALESCE(deleted_at, ?), deleted_by = COALESCE(deleted_by, ?)
            WHERE id = ? AND status != ?
            """,
            (VpnKeyStatus.DELETED.value, now, now, actor_user_id, key_id, VpnKeyStatus.DELETED.value),
        )
        await self.db.commit()
        if cursor.rowcount != 1:
            raise InvalidTransition(f"VPN key {key_id} is already deleted", key="err_key_already_deleted", params={"key_id": key_id})

    async def soft_delete_key(self, key_id: int, actor_user_id: int, now: str) -> None:
        """Soft-delete a VPN key by marking it deleted."""
        await self.mark_deleted(key_id, actor_user_id, now)

    async def hard_delete_with_stats(self, key_id: int, now: str) -> None:
        """Permanently delete a VPN key along with its traffic stats.

        Traffic bytes are archived to deleted_key_traffic_archive before removal
        so dashboard totals continue to include traffic from deleted keys.
        The explicit traffic-stats delete is intentional belt-and-suspenders:
        vpn_key_traffic_stats has ON DELETE CASCADE, but deleting it explicitly
        keeps the cleanup correct even if foreign-key enforcement is ever off.
        """
        async with self.db.transaction():
            await self.db.conn.execute(
                """
                INSERT INTO deleted_key_traffic_archive
                    (key_id, owner_user_id, key_type, downloaded_bytes, uploaded_bytes, deleted_at)
                SELECT t.key_id, k.owner_user_id, k.key_type,
                       t.downloaded_bytes, t.uploaded_bytes, ?
                FROM vpn_key_traffic_stats t
                JOIN vpn_keys k ON k.id = t.key_id
                WHERE t.key_id = ?
                """,
                (now, key_id),
            )
            await self.db.conn.execute(
                "DELETE FROM vpn_key_traffic_stats WHERE key_id = ?",
                (key_id,),
            )
            await self.db.conn.execute(
                "DELETE FROM vpn_keys WHERE id = ?",
                (key_id,),
            )

    async def update_note(self, key_id: int, note: str | None, now: str) -> None:
        """Update the note text for a VPN key."""
        await self.db.conn.execute(
            "UPDATE vpn_keys SET note = ?, updated_at = ? WHERE id = ?",
            (note, now, key_id),
        )
        await self.db.commit()

    async def update_payload(
        self,
        key_id: int,
        payload: dict[str, Any],
        public_payload: dict[str, Any],
        now: str,
    ) -> None:
        """Update payload_json and public_payload_json for a key."""
        await self.db.conn.execute(
            "UPDATE vpn_keys SET payload_json = ?, public_payload_json = ?, updated_at = ? WHERE id = ?",
            (json.dumps(payload, ensure_ascii=False), json.dumps(public_payload, ensure_ascii=False), now, key_id),
        )
        await self.db.commit()

    async def get_occupied_awg_ips(self) -> set[str]:
        """Return the set of client IPs reserved by non-terminal AWG keys."""
        reserved_statuses = (
            VpnKeyStatus.PENDING_APPLY,
            VpnKeyStatus.ACTIVE,
            VpnKeyStatus.SUSPENDED,
            VpnKeyStatus.APPLY_FAILED,
            VpnKeyStatus.PENDING_REVOKE,
            VpnKeyStatus.PENDING_DELETE,
            VpnKeyStatus.DELETE_FAILED,
        )
        placeholders = ",".join("?" for _ in reserved_statuses)
        cursor = await self.db.conn.execute(
            f"""
            SELECT client_ip FROM vpn_keys
            WHERE key_type = ? AND client_ip IS NOT NULL AND status IN ({placeholders})
            """,
            (VpnKeyType.AWG.value, *(status.value for status in reserved_statuses)),
        )
        rows = await cursor.fetchall()
        return {str(row["client_ip"]) for row in rows}

    async def find_active_awg_ips(self) -> set[str]:
        """Return the set of client IPs reserved by non-terminal AWG keys."""
        return await self.get_occupied_awg_ips()

    async def find_by_uuid(self, uuid_value: str) -> VpnKey | None:
        """Return VPN key by UUID, or None if not found.

        Does NOT filter by status — caller must check key.status when only
        active or non-revoked keys are acceptable.
        """
        cursor = await self.db.conn.execute(
            "SELECT * FROM vpn_keys WHERE uuid = ? LIMIT 1",
            (uuid_value,),
        )
        row = await cursor.fetchone()
        return _row_to_vpn_key(row)

    async def find_by_email_label(self, email_label: str) -> VpnKey | None:
        """Return VPN key by email label, or None if not found.

        Does NOT filter by status — caller must check key.status when only
        active or non-revoked keys are acceptable.
        """
        cursor = await self.db.conn.execute(
            "SELECT * FROM vpn_keys WHERE email_label = ? LIMIT 1",
            (email_label,),
        )
        row = await cursor.fetchone()
        return _row_to_vpn_key(row)

    async def find_by_public_key(self, public_key: str) -> VpnKey | None:
        """Return VPN key by WireGuard public key, or None if not found.

        Does NOT filter by status — caller must check key.status when only
        active or non-revoked keys are acceptable.
        """
        cursor = await self.db.conn.execute(
            "SELECT * FROM vpn_keys WHERE public_key = ? LIMIT 1",
            (public_key,),
        )
        row = await cursor.fetchone()
        return _row_to_vpn_key(row)

    async def find_by_client_ip(self, client_ip: str) -> VpnKey | None:
        """Return VPN key by assigned client IP, or None if not found.

        Does NOT filter by status — caller must check key.status when only
        active or non-revoked keys are acceptable.
        """
        cursor = await self.db.conn.execute("SELECT * FROM vpn_keys WHERE client_ip = ? LIMIT 1", (client_ip,))
        row = await cursor.fetchone()
        return _row_to_vpn_key(row)

    async def list_not_notified_expiring(
        self, now: str, deadline: str, threshold_days: int, limit: int = 200
    ) -> list[VpnKey]:
        """Return active keys expiring between now and deadline that haven't been notified at threshold_days."""
        cursor = await self.db.conn.execute(
            """
            SELECT * FROM vpn_keys
            WHERE status = ?
              AND expires_at IS NOT NULL
              AND expires_at > ?
              AND expires_at <= ?
              AND (
                expiry_notified_days IS NULL
                OR (',' || expiry_notified_days || ',') NOT LIKE ('%,' || ? || ',%')
              )
            ORDER BY expires_at ASC, id ASC
            LIMIT ?
            """,
            (VpnKeyStatus.ACTIVE.value, now, deadline, str(threshold_days), _clamp_limit(limit)),
        )
        rows = await cursor.fetchall()
        return [key for row in rows if (key := _row_to_vpn_key(row)) is not None]

    async def mark_expiry_notified(self, key_id: int, threshold_days: int, *, term: str | None = None) -> bool:
        """Record that a key's expiry was notified at the given threshold in days. *term*: the
        ``expires_at`` the message is about. False, and nothing recorded: the key has another one by
        now, whose reminders count anew (:meth:`set_expiry`)."""
        async with self.db.transaction():
            row = await self.db.conn.execute_fetchone(
                "SELECT expires_at, expiry_notified_days FROM vpn_keys WHERE id = ?", (key_id,)
            )
            if term is not None and (row is None or row["expires_at"] != term):
                return False
            current_raw = str(row["expiry_notified_days"]) if row and row["expiry_notified_days"] else ""
            existing = {int(d) for d in current_raw.split(",") if d.strip().isdigit()}
            existing.add(threshold_days)
            new_value = ",".join(str(d) for d in sorted(existing))
            await self.db.conn.execute(
                "UPDATE vpn_keys SET expiry_notified_days = ? WHERE id = ?",
                (new_value, key_id),
            )
        return True

    async def list_expired_active(
        self, now: str, limit: int = 100, *, after: tuple[str, int] | None = None
    ) -> list[VpnKey]:
        """Return active keys whose expiry time has passed, earliest expiring first."""
        keys, _ = await self.list_expired_active_page(now, limit, after=after)
        return keys

    async def list_expired_active_page(
        self, now: str, limit: int = 100, *, after: tuple[str, int] | None = None, suspended: bool = False
    ) -> tuple[list[VpnKey], tuple[str, int] | None]:
        """One page of the expired active keys, in (expires_at, id) order, after *after*.
        *suspended*: the suspended ones too.

        Keyset pagination: the next page starts after the last row of this one, so a
        key whose revoke failed (it stays ACTIVE, at the head of the order) is not read
        again and no window has to grow past it. Returns the keys and the cursor of
        the next page — the last ROW's, so a row that does not parse cannot end the
        walk early — or None when this page was the last.
        """
        page = _clamp_limit(limit)
        # `where` and `other` are fixed strings; every value is a bound parameter.
        other = VpnKeyStatus.SUSPENDED if suspended else VpnKeyStatus.ACTIVE
        params: tuple[str | int, ...] = ()
        if after is None:
            where = ""
        else:
            where = "AND (expires_at > ? OR (expires_at = ? AND id > ?))"
            params = (after[0], after[0], after[1])
        cursor = await self.db.conn.execute(
            f"""
            SELECT * FROM vpn_keys
            WHERE status IN (?, ?) AND expires_at IS NOT NULL AND expires_at <= ? {where}
            ORDER BY expires_at ASC, id ASC
            LIMIT ?
            """,
            (VpnKeyStatus.ACTIVE.value, other.value, now, *params, page),
        )
        rows = list(await cursor.fetchall())
        keys = [key for row in rows if (key := _row_to_vpn_key(row)) is not None]
        next_after = (str(rows[-1]["expires_at"]), int(rows[-1]["id"])) if page and len(rows) == page else None
        return keys, next_after

    async def told_of_expiry(self, key_id: int) -> bool:
        """Whether the owner was told that the term has ended: :meth:`mark_expiry_notified` of the day 0."""
        row = await self.db.conn.execute_fetchone(
            "SELECT (',' || expiry_notified_days || ',') LIKE '%,0,%' AS told FROM vpn_keys WHERE id = ?", (key_id,)
        )
        return row is not None and bool(row["told"])

    async def list_expired_untold(self, now: str, limit: int = 100) -> list[VpnKey]:
        """The keys closed because their term has passed whose owner has not been told: the reminder
        of the day 0 (:meth:`mark_expiry_notified`) is not sent yet. One that has a longer term by now
        and waits for its backend to return is not over."""
        cursor = await self.db.conn.execute(
            """
            SELECT * FROM vpn_keys
            WHERE status = ? AND suspend_reason = ? AND expires_at <= ?
              AND (expiry_notified_days IS NULL OR (',' || expiry_notified_days || ',') NOT LIKE '%,0,%')
            ORDER BY expires_at ASC, id ASC
            LIMIT ?
            """,
            (VpnKeyStatus.SUSPENDED.value, SuspendReason.EXPIRED.value, now, _clamp_limit(limit)),
        )
        rows = await cursor.fetchall()
        return [key for row in rows if (key := _row_to_vpn_key(row)) is not None]

    async def list_active_trial_by_owner(self, owner_user_id: int) -> list[VpnKey]:
        """Return an owner's active keys that came from approved trial requests, newest first."""
        cursor = await self.db.conn.execute(
            """
            SELECT vk.* FROM vpn_keys vk
            JOIN trial_key_requests tkr ON tkr.key_id = vk.id AND tkr.status = 'approved'
            WHERE vk.owner_user_id = ? AND vk.status = ?
            ORDER BY vk.created_at DESC, vk.id DESC
            """,
            (owner_user_id, VpnKeyStatus.ACTIVE.value),
        )
        rows = await cursor.fetchall()
        return [key for row in rows if (key := _row_to_vpn_key(row)) is not None]

    async def count_active_managed_short_id(self, short_id: str, exclude_key_id: int | None = None) -> int:
        """Return the count of non-terminal XRAY keys using the given managed short id.

        ``json_valid(payload_json)`` is the partial index's own condition
        (idx_vpn_keys_short_id): naming it lets the lookup use that index — and keeps
        a row with a corrupted payload out of reach of json_extract, which raises
        "malformed JSON" and would fail every key issue instead of skipping one row.
        """
        statuses = (
            VpnKeyStatus.ACTIVE,
            VpnKeyStatus.SUSPENDED,
            VpnKeyStatus.PENDING_APPLY,
            VpnKeyStatus.APPLY_FAILED,
            VpnKeyStatus.PENDING_REVOKE,
            VpnKeyStatus.PENDING_DELETE,
            VpnKeyStatus.DELETE_FAILED,
        )
        placeholders = ",".join("?" for _ in statuses)
        params: list[object] = [
            VpnKeyType.XRAY.value,
            *(status.value for status in statuses),
            short_id,
        ]
        exclude_sql = ""
        if exclude_key_id is not None:
            exclude_sql = "AND id != ?"
            params.append(exclude_key_id)
        cursor = await self.db.conn.execute(
            f"""
            SELECT COUNT(*) AS cnt
            FROM vpn_keys
            WHERE key_type = ?
              AND status IN ({placeholders})
              AND json_valid(payload_json)
              AND json_extract(payload_json, '$.short_id') = ?
              AND json_extract(payload_json, '$.short_id_managed') = 1
              {exclude_sql}
            """,
            tuple(params),
        )
        row = await cursor.fetchone()
        return int(row["cnt"]) if row is not None else 0
