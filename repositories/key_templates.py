"""Subscription templates (``bundle_templates``, v49) and the naming settings (``schema_meta``).

docs/key-templates.md. The logic is services/key_templates.py; this is storage only.
"""

from __future__ import annotations

from aiosqlite import Row

from db.database import Database
from models.dto import VpnKey
from repositories.vpn_keys import _row_to_vpn_key
from services.key_naming import key_member_name
from services.key_templates import (
    BundleTemplate,
    Placeholder,
    TemplateMember,
    dump_members,
    dump_placeholders,
    parse_members,
    parse_placeholders,
)

# The admin's own placeholders (services/key_templates.Placeholder), a JSON list.
PLACEHOLDERS_META_KEY = "key_name_placeholders"
# The single keys: {member: {"self": bool, "visibility": "approved"|"admins", "name": text|null}}.
SINGLE_TYPES_META_KEY = "key_single_types"
_COLUMNS = "id, slug, name, description, builtin, is_default, visibility, kind, members"


def _template(row: Row) -> BundleTemplate:
    return BundleTemplate(
        id=int(row["id"]),
        name=str(row["name"]),
        kind=str(row["kind"]),
        members=parse_members(str(row["members"])),
        slug=str(row["slug"]) if row["slug"] is not None else None,
        description=str(row["description"] or ""),
        builtin=bool(row["builtin"]),
        is_default=bool(row["is_default"]),
        visibility=str(row["visibility"]),
    )


class KeyTemplateRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def list_all(self) -> list[BundleTemplate]:
        """Every template: the built-ins first, then the admin's by id."""
        cursor = await self.db.conn.execute(f"SELECT {_COLUMNS} FROM bundle_templates ORDER BY builtin DESC, id")
        return [_template(row) for row in await cursor.fetchall()]

    async def get(self, template_id: int) -> BundleTemplate | None:
        cursor = await self.db.conn.execute(f"SELECT {_COLUMNS} FROM bundle_templates WHERE id = ?", (template_id,))
        row = await cursor.fetchone()
        return _template(row) if row is not None else None

    async def get_by_slug(self, slug: str) -> BundleTemplate | None:
        cursor = await self.db.conn.execute(f"SELECT {_COLUMNS} FROM bundle_templates WHERE slug = ?", (slug,))
        row = await cursor.fetchone()
        return _template(row) if row is not None else None

    async def default(self) -> BundleTemplate | None:
        cursor = await self.db.conn.execute(
            f"SELECT {_COLUMNS} FROM bundle_templates WHERE is_default = 1 ORDER BY id LIMIT 1"
        )
        row = await cursor.fetchone()
        return _template(row) if row is not None else None

    async def name_taken(self, name: str, *, other_than: int | None = None) -> bool:
        cursor = await self.db.conn.execute(
            "SELECT 1 FROM bundle_templates WHERE lower(name) = lower(?) AND id != ?", (name, other_than or 0)
        )
        return await cursor.fetchone() is not None

    async def create(
        self, *, name: str, description: str, kind: str, visibility: str, members: tuple[TemplateMember, ...],
        now: str, actor: int,
    ) -> BundleTemplate:
        cursor = await self.db.conn.execute(
            "INSERT INTO bundle_templates (name, description, builtin, is_default, visibility, kind, members, "
            "created_at, updated_at, created_by) VALUES (?, ?, 0, 0, ?, ?, ?, ?, ?, ?)",
            (name, description, visibility, kind, dump_members(members), now, now, actor),
        )
        await self.db.commit()
        made = await self.get(int(cursor.lastrowid)) if cursor.lastrowid is not None else None
        if made is None:
            raise RuntimeError("template insert failed")
        return made

    async def update(
        self, template_id: int, *, name: str, description: str, kind: str, visibility: str,
        members: tuple[TemplateMember, ...], now: str,
    ) -> None:
        """An admin's template. A built-in keeps its name, kind and members (only its
        description and visibility change): it is what a subscription served before templates."""
        await self.db.conn.execute(
            "UPDATE bundle_templates SET name = CASE builtin WHEN 1 THEN name ELSE ? END, description = ?, "
            "kind = CASE builtin WHEN 1 THEN kind ELSE ? END, visibility = ?, "
            "members = CASE builtin WHEN 1 THEN members ELSE ? END, updated_at = ? WHERE id = ?",
            (name, description, kind, visibility, dump_members(members), now, template_id),
        )
        await self.db.commit()

    async def set_default(self, template_id: int, *, now: str) -> None:
        """*template_id* the default, every other not — in one transaction."""
        async with self.db.transaction():
            await self.db.conn.execute("UPDATE bundle_templates SET is_default = 0, updated_at = ? WHERE is_default = 1",
                                       (now,))
            await self.db.conn.execute("UPDATE bundle_templates SET is_default = 1, updated_at = ? WHERE id = ?",
                                       (now, template_id))

    async def delete(self, template_id: int) -> bool:
        """An admin's template no ACTIVE subscription uses. True: deleted.

        A revoked (or deleted, or on its way there) subscription serves nothing and can
        no longer be moved, so it goes back to the built-in of its kind in the same
        transaction — the FK (ON DELETE RESTRICT) would refuse the delete otherwise.
        """
        async with self.db.transaction():
            cursor = await self.db.conn.execute(
                "SELECT 1 FROM bundle_templates WHERE id = ? AND builtin = 0 AND is_default = 0 "
                "AND NOT EXISTS (SELECT 1 FROM key_bundles WHERE template_id = ? AND status = 'active')",
                (template_id, template_id),
            )
            if await cursor.fetchone() is None:
                return False
            await self.db.conn.execute(
                "UPDATE key_bundles SET template_id = (SELECT b.id FROM bundle_templates b "
                "WHERE b.slug = key_bundles.kind) WHERE template_id = ? AND status != 'active'",
                (template_id,),
            )
            cursor = await self.db.conn.execute("DELETE FROM bundle_templates WHERE id = ?", (template_id,))
            return cursor.rowcount == 1

    async def usage(self) -> dict[int, int]:
        """{template id: its ACTIVE subscriptions} — what «применить» and the move reach."""
        cursor = await self.db.conn.execute(
            "SELECT template_id, COUNT(*) AS n FROM key_bundles WHERE template_id IS NOT NULL "
            "AND status = 'active' GROUP BY template_id"
        )
        return {int(row["template_id"]): int(row["n"]) for row in await cursor.fetchall()}

    async def bundles_of(self, template_id: int) -> list[int]:
        """The ids of the active subscriptions made from *template_id*."""
        cursor = await self.db.conn.execute(
            "SELECT id FROM key_bundles WHERE template_id = ? AND status = 'active' ORDER BY id", (template_id,)
        )
        return [int(row["id"]) for row in await cursor.fetchall()]

    async def issued_ways(self) -> dict[int, dict[frozenset[str | None], int]]:
        """{template id: {the relays its subscriptions' active keys go through (None: direct):
        how many active subscriptions}} — what they HAVE, not what the template asks for. Read
        as a stream: a few sets, however many subscriptions."""
        found: dict[int, dict[frozenset[str | None], int]] = {}

        def count(template_id: int, relays: set[str | None]) -> None:
            sets = found.setdefault(template_id, {})
            sets[frozenset(relays)] = sets.get(frozenset(relays), 0) + 1

        cursor = await self.db.conn.execute(
            "SELECT DISTINCT b.id AS bundle_id, b.template_id, k.relay FROM key_bundles b "
            "JOIN vpn_keys k ON k.bundle_id = b.id AND k.status = 'active' "
            "WHERE b.template_id IS NOT NULL AND b.status = 'active' ORDER BY b.id"
        )
        bundle: tuple[int, int] | None = None  # (its id, its template)
        relays: set[str | None] = set()
        async for row in cursor:
            if bundle is not None and bundle[0] != int(row["bundle_id"]):
                count(bundle[1], relays)
                relays = set()
            bundle = (int(row["bundle_id"]), int(row["template_id"]))
            relays.add(row["relay"])
        if bundle is not None:
            count(bundle[1], relays)
        return found

    async def issued_slots(self, template_id: int) -> tuple[VpnKey, ...]:
        """One active key per (member, relay) that the active subscriptions of *template_id*
        hold — what a change of it can rename or reorder. Read as a stream."""
        found: dict[tuple[str, str | None], VpnKey] = {}
        cursor = await self.db.conn.execute(
            "SELECT k.* FROM vpn_keys k JOIN key_bundles b ON b.id = k.bundle_id "
            "WHERE b.template_id = ? AND b.status = 'active' AND k.status = 'active' ORDER BY k.id", (template_id,)
        )
        async for row in cursor:
            key = _row_to_vpn_key(row)
            if key is not None:
                found.setdefault((key_member_name(key), key.relay), key)
        return tuple(found.values())

    # ── the naming settings ──────────────────────────────────────────────────

    async def placeholders(self) -> tuple[Placeholder, ...]:
        return parse_placeholders(await self.db.get_meta(PLACEHOLDERS_META_KEY))

    async def save_placeholders(self, items: tuple[Placeholder, ...]) -> None:
        await self.db.set_meta(PLACEHOLDERS_META_KEY, dump_placeholders(items))

    async def single_types_raw(self) -> str | None:
        return await self.db.get_meta(SINGLE_TYPES_META_KEY)

    async def save_single_types_raw(self, raw: str) -> None:
        await self.db.set_meta(SINGLE_TYPES_META_KEY, raw)
