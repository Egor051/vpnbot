"""Persistence of the DNS half of the failover (docs/failover.md, services/fallback.py).

* ``failover_names`` — the DNS failover set: the names whose A record the bot
  switches between the main server's IPv4 and a spare relay's, with what the last write
  did to each (a partial switch is visible per name and a repeat finishes it).
* runtime settings in ``schema_meta`` (no DDL, read by both processes): the mode
  the admin asked for, the addresses the bot writes (overrides of what it derives),
  the subscription's ``fallback-url`` switch and the direct links' host.

Writes happen only in the bot, through the fallback service. The subscription
endpoint reads the two settings it needs (``fallback-url`` and the direct host)
through its read-only connection, on every request.
"""

from __future__ import annotations

import json
from collections.abc import Sequence

from aiosqlite import Row

from db.database import Database
from models.dto import FailoverName
from repositories.relays import (
    ACTING_SPARE_META_KEY,
    DIRECT_HOST_META_KEY,
    FALLBACK_MODE_META_KEY,
    RELAY_FAILOVER_META_KEY,
)
from repositories.suspension import IN_USE
from repositories.vpn_keys import BUNDLE_OWNED

_COLUMNS = "id, name, applied, applied_ipv4, applied_at, last_error, created_at, created_by"
APPLIED_STATES = frozenset({"normal", "failover"})

# schema_meta keys. MODE: "on" — every name of the set should point at a spare relay
# (SPARE: its id); anything else, the key absent included — at main.
META_MODE = FALLBACK_MODE_META_KEY
META_SPARE = ACTING_SPARE_META_KEY
# When the names were last sent somewhere (the least time between two switches counts from it).
META_MODE_AT = "failover_mode_at"
# "1": a switch has begun and not every name is where it was sent (a bot restarted half-way,
# Cloudflare down): it is finished by the bot itself.
META_SWITCHING = "failover_switching"
# The name every relay forwards to; it always points at main and never joins the set.
META_ORIGIN = "failover_origin"
# A domain change is rewriting the origin and the relays' upstreams (services/domain_change.py):
# nobody else touches them until it is over. Its journal; "" when there is no run.
META_DOMAIN_JOURNAL = "domain_journal"
# The addresses the bot writes; absent — derived (services.fallback). The spares': a JSON
# object {relay id: IPv4}.
META_MAIN_IPV4 = "failover_main_ipv4"
META_SPARE_IPV4 = "failover_spare_ipv4"
# "1": the subscription endpoint sends `fallback-url` (Happ, Provider ID only).
META_SUB_FALLBACK_URL = "failover_sub_fallback_url"
# The DNS name direct links point at instead of XRAY_PUBLIC_HOST / HYSTERIA2_HOST
# (absent or empty: .env, exactly as before), and when it was set.
META_DIRECT_HOST = DIRECT_HOST_META_KEY
META_DIRECT_HOST_AT = "failover_direct_host_at"

# The failover's settings (one JSON, models/failover_settings.py), and the internal relay's
# name subscriptions carry as their second update URL ("" or absent: none) — the
# subscription endpoint reads it on every request.
META_RELAY_FAILOVER = RELAY_FAILOVER_META_KEY
META_SUB_BACKUP_HOST = "sub_backup_host"
# The DNS names of the certificate the subscription is served with (a JSON list,
# services/cert_coverage.py); absent: never read.
META_CERT_NAMES = "sub_cert_names"

# Protocols whose direct link carries XRAY_PUBLIC_HOST / HYSTERIA2_HOST.
_DIRECT_LINK_TYPES = ("xray", "hysteria2")


def _row(row: Row) -> FailoverName:
    return FailoverName(
        id=int(row["id"]),
        name=str(row["name"]),
        applied=None if row["applied"] is None else str(row["applied"]),
        applied_ipv4=None if row["applied_ipv4"] is None else str(row["applied_ipv4"]),
        applied_at=None if row["applied_at"] is None else str(row["applied_at"]),
        last_error=None if row["last_error"] is None else str(row["last_error"]),
        created_at=str(row["created_at"]),
        created_by=None if row["created_by"] is None else int(row["created_by"]),
    )


class FailoverRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    # ── the failover set ──────────────────────────────────────────────────────

    async def list_names(self) -> list[FailoverName]:
        rows = await self.db.conn.execute_fetchall(f"SELECT {_COLUMNS} FROM failover_names ORDER BY id")
        return [_row(row) for row in rows]

    async def get_name(self, name_id: int) -> FailoverName | None:
        row = await self.db.conn.execute_fetchone(f"SELECT {_COLUMNS} FROM failover_names WHERE id = ?", (name_id,))
        return None if row is None else _row(row)

    async def add_name(self, name: str, *, now: str, created_by: int | None) -> FailoverName | None:
        """Insert *name*; None when it is already in the set (nothing changed)."""
        cursor = await self.db.conn.execute(
            "INSERT INTO failover_names (name, created_at, created_by) VALUES (?, ?, ?) ON CONFLICT(name) DO NOTHING",
            (name, now, created_by),
        )
        await self.db.commit()
        if cursor.rowcount != 1 or cursor.lastrowid is None:
            return None
        return await self.get_name(int(cursor.lastrowid))

    async def remove_name(self, name_id: int) -> FailoverName | None:
        """Delete one name; the row as it was, or None when it was not there."""
        current = await self.get_name(name_id)
        if current is None:
            return None
        await self.db.conn.execute("DELETE FROM failover_names WHERE id = ?", (name_id,))
        await self.db.commit()
        return current

    async def record_applied(self, name_id: int, *, applied: str, ipv4: str, now: str) -> None:
        """A successful write: what it put in the record; the last error is cleared."""
        if applied not in APPLIED_STATES:
            raise ValueError(f"failover_names: bad state {applied!r}")
        await self.db.conn.execute(
            "UPDATE failover_names SET applied = ?, applied_ipv4 = ?, applied_at = ?, last_error = NULL WHERE id = ?",
            (applied, ipv4, now, name_id),
        )
        await self.db.commit()

    async def record_error(self, name_id: int, error: str) -> None:
        """A failed write: the record was left as it was (``applied`` is not touched)."""
        await self.db.conn.execute(
            "UPDATE failover_names SET last_error = ? WHERE id = ?", (error[:300], name_id)
        )
        await self.db.commit()

    # ── runtime settings (schema_meta) ────────────────────────────────────────

    async def mode_on(self) -> bool:
        return await self.db.get_meta(META_MODE) == "on"

    async def begin_switch(self, spare_id: int | None, *, now: str) -> None:
        """Where the names are being sent: a spare relay, or main (None). One transaction
        (set_meta's own commit is a no-op inside it): never half-written."""
        async with self.db.transaction():
            await self.db.set_meta(META_MODE, "off" if spare_id is None else "on")
            await self.db.set_meta(META_SPARE, "" if spare_id is None else str(spare_id))
            await self.db.set_meta(META_MODE_AT, now)
            await self.db.set_meta(META_SWITCHING, "1")

    async def switch_done(self) -> None:
        await self.db.set_meta(META_SWITCHING, "")

    async def switching(self) -> bool:
        return await self.db.get_meta(META_SWITCHING) == "1"

    async def mode_changed_at(self) -> str | None:
        return await self.db.get_meta(META_MODE_AT)

    async def get_setting(self, key: str) -> str:
        """A schema_meta value of this feature; "" when unset."""
        return (await self.db.get_meta(key)) or ""

    async def set_setting(self, key: str, value: str) -> None:
        await self.db.set_meta(key, value)

    async def sub_backup_host(self) -> str:
        """The internal relay's name of the subscription's second update URL; "" for none."""
        return await self.get_setting(META_SUB_BACKUP_HOST)

    async def cert_names(self) -> tuple[str, ...] | None:
        """The names the subscription's certificate covers; None: not known."""
        try:
            data = json.loads(await self.get_setting(META_CERT_NAMES) or "null")
        except ValueError:
            return None
        return tuple(str(n) for n in data) if isinstance(data, list) and data else None

    async def set_cert_names(self, names: Sequence[str]) -> None:
        await self.set_setting(META_CERT_NAMES, json.dumps(list(names)))

    async def sub_fallback_url(self) -> bool:
        """Whether subscriptions carry the ``fallback-url`` header (off unless switched on)."""
        return await self.db.get_meta(META_SUB_FALLBACK_URL) == "1"

    async def direct_host(self) -> str | None:
        """The DNS name direct links point at, or None: XRAY_PUBLIC_HOST / HYSTERIA2_HOST."""
        value = ((await self.db.get_meta(META_DIRECT_HOST)) or "").strip()
        return value or None

    # ── keys whose link carries the main server's address ─────────────────────

    async def single_direct_keys(self, *, issued_before: str | None = None) -> tuple[int, int]:
        """(keys, people): the direct keys (no relay) of VLESS/Hysteria2, active or suspended, that
        no subscription owns — the user imported their link once, with the host it had then.

        *issued_before* counts only the ones issued before that instant (the moment
        the direct host became a name): those were imported with the IPv4 and do not
        follow a DNS switch. An upper bound — a user may have re-imported since.
        """
        placeholders = ", ".join("?" for _ in _DIRECT_LINK_TYPES)
        params: list[object] = [*_DIRECT_LINK_TYPES]
        query = (
            f"SELECT COUNT(*) AS keys, COUNT(DISTINCT owner_user_id) AS people FROM vpn_keys "
            f"WHERE {IN_USE} AND relay IS NULL AND NOT {BUNDLE_OWNED} AND key_type IN ({placeholders})"
        )
        if issued_before:
            query += " AND created_at < ?"
            params.append(issued_before)
        row = await self.db.conn.execute_fetchone(query, tuple(params))
        return (int(row["keys"]), int(row["people"])) if row is not None else (0, 0)

    async def standalone_keys(
        self, key_types: Sequence[str], *, issued_before: str | None = None, with_relays: bool = False
    ) -> list[tuple[int, int, str]]:
        """(owner, key id, key type) of every standalone key of *key_types* in use: no
        relay (its link carries the main server's host) and no bundle owning it (a
        subscription child is re-rendered on every refresh — it follows by itself). The
        keys whose owners «🌐 Смена IP» asks to re-import (services/ip_change.py), ordered
        by owner. A paused key is among them — once back, its old link would not work —, one
        whose term has ended is not.

        "No bundle owning it" is the key list's own question (repositories/vpn_keys.py
        ``BUNDLE_OWNED``, an anti-join), not a NULL bundle_id: a child whose apply died
        before its attach is shown to its owner as a standalone key and no subscription
        serves it — the owner is told like for any standalone key.

        *issued_before*: only the ones issued before that instant (the moment the direct
        links' host became a name — later ones already carry the name).

        *with_relays*: relay keys too — «🌐 Смена домена» (services/domain_change.py): a
        relay key's link carries the relay's host but main's SNI.
        """
        wanted = [k for k in key_types if k in ("xray", "hysteria2", "awg")]
        if not wanted:
            return []
        placeholders = ", ".join("?" for _ in wanted)
        params: list[object] = [*wanted]
        query = (
            f"SELECT owner_user_id, id, key_type FROM vpn_keys WHERE {IN_USE} "
            + ("" if with_relays else "AND relay IS NULL ")
            + "AND NOT EXISTS (SELECT 1 FROM key_bundles b WHERE b.id = vpn_keys.bundle_id) "
            f"AND key_type IN ({placeholders})"
        )
        if issued_before:
            query += " AND created_at < ?"
            params.append(issued_before)
        rows = await self.db.conn.execute_fetchall(query + " ORDER BY owner_user_id, id", tuple(params))
        return [(int(row["owner_user_id"]), int(row["id"]), str(row["key_type"])) for row in rows]


def names_of(rows: Sequence[FailoverName]) -> frozenset[str]:
    return frozenset(row.name for row in rows)
