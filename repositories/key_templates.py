"""Subscription templates (``bundle_templates``, v49) and the naming settings (``schema_meta``).

docs/key-templates.md. The logic is services/key_templates.py; this is storage only.
"""

from __future__ import annotations

from aiosqlite import Row

from db.database import Database
from models.dto import VpnKey
from repositories.key_types import KeyTypeRepository
from repositories.suspension import ISSUED
from repositories.vpn_keys import _row_to_vpn_key
from services.key_naming import key_slot_name
from services.key_templates import (
    ORDER_SERVER,
    BundleTemplate,
    Placeholder,
    TemplateError,
    TemplateMember,
    dump_members,
    dump_placeholders,
    own_code,
    own_member,
    parse_members,
    parse_placeholders,
)
from services.routing_profiles import DEFAULT_ROUTING, RoutingChoice

# The admin's own placeholders (services/key_templates.Placeholder), a JSON list.
PLACEHOLDERS_META_KEY = "key_name_placeholders"
# The single keys: {member: {"self": bool, "visibility": "approved"|"admins", "name": text|null}}.
SINGLE_TYPES_META_KEY = "key_single_types"
_COLUMNS = ("id, slug, name, description, description_en, is_default, visibility, kind, members, "
            "routing_none, routing_profile_id, routing_stopped_at, key_order, auto")


def _template(row: Row) -> BundleTemplate:
    return BundleTemplate(
        id=int(row["id"]),
        name=str(row["name"]),
        kind=str(row["kind"]),
        members=parse_members(str(row["members"])),
        slug=str(row["slug"]) if row["slug"] is not None else None,
        description=str(row["description"] or ""),
        is_default=bool(row["is_default"]),
        visibility=str(row["visibility"]),
        description_en=str(row["description_en"] or ""),
        routing=RoutingChoice(none=bool(row["routing_none"]), profile=int(row["routing_profile_id"] or 0),
                              stopped_at=int(row["routing_stopped_at"] or 0)),
        order=str(row["key_order"]),
        auto=bool(row["auto"]),
    )


class KeyTemplateRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def list_all(self) -> list[BundleTemplate]:
        """Every template, the oldest first."""
        cursor = await self.db.conn.execute(f"SELECT {_COLUMNS} FROM bundle_templates ORDER BY id")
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

    async def create(
        self, *, name: str, description: str, kind: str, visibility: str, members: tuple[TemplateMember, ...],
        now: str, actor: int, description_en: str = "", routing: RoutingChoice = DEFAULT_ROUTING,
        order: str = ORDER_SERVER, auto: bool = False,
    ) -> BundleTemplate:
        async with self.db.transaction():
            await self._require_types(members)
            cursor = await self.db.conn.execute(
                "INSERT INTO bundle_templates (name, description, description_en, visibility, kind, members, "
                "created_at, updated_at, created_by, "
                "routing_none, routing_profile_id, routing_stopped_at, key_order, auto) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (name, description, description_en, visibility, kind, dump_members(members), now, now, actor,
                 int(routing.none), routing.profile or None, routing.stopped_at, order, int(auto)),
            )
        made = await self.get(int(cursor.lastrowid)) if cursor.lastrowid is not None else None
        if made is None:
            raise RuntimeError("template insert failed")
        return made

    async def update(
        self, template_id: int, *, name: str, description: str, description_en: str, kind: str, visibility: str,
        members: tuple[TemplateMember, ...], order: str, now: str,
    ) -> None:
        async with self.db.transaction():
            await self._require_types(members)
            await self.db.conn.execute(
                "UPDATE bundle_templates SET name = ?, description = ?, description_en = ?, kind = ?, visibility = ?, "
                "members = ?, key_order = ?, updated_at = ? WHERE id = ?",
                (name, description, description_en, kind, visibility, dump_members(members), order, now, template_id),
            )

    async def _require_types(self, members: tuple[TemplateMember, ...]) -> None:
        """The admin's own key types *members* name are there — in the transaction that writes them, so
        a type is deleted (:meth:`delete_type`) either before it, or not at all."""
        gone = await KeyTypeRepository(self.db).missing({code for m in members if (code := own_code(m.member))})
        if gone:
            raise TemplateError(f"no key type {gone[0]!r}", key="tpl_err_own_type", params={"code": own_member(gone[0])})

    async def delete_type(self, code: str, *, now: str) -> bool:
        """Delete a key type of the admin's own that no template and no live key names."""
        async with self.db.transaction():
            member = own_member(code)
            if any(m.member == member for template in await self.list_all() for m in template.members):
                return False
            return await KeyTypeRepository(self.db).delete(code, now=now)

    async def set_routing(self, template_id: int, choice: RoutingChoice, *, now: str) -> None:
        """The routing rules of its subscriptions (docs/routing.md)."""
        await self.db.conn.execute(
            "UPDATE bundle_templates SET routing_none = ?, routing_profile_id = ?, routing_stopped_at = ?, updated_at = ? "
            "WHERE id = ?", (int(choice.none), choice.profile or None, choice.stopped_at, now, template_id))
        await self.db.commit()

    async def set_auto(self, template_id: int, on: bool, *, now: str) -> None:
        """Whether its subscriptions carry «⚡️ Авто» (docs/subscription.md)."""
        await self.db.conn.execute("UPDATE bundle_templates SET auto = ?, updated_at = ? WHERE id = ?", (int(on), now, template_id))
        await self.db.commit()

    async def set_default(self, template_id: int, *, now: str) -> None:
        """*template_id* the default, every other not — in one transaction."""
        async with self.db.transaction():
            await self.db.conn.execute("UPDATE bundle_templates SET is_default = 0, updated_at = ? WHERE is_default = 1",
                                       (now,))
            await self.db.conn.execute("UPDATE bundle_templates SET is_default = 1, updated_at = ? WHERE id = ?",
                                       (now, template_id))

    async def delete(self, template_id: int) -> bool:
        """A template no ACTIVE subscription uses, not the default and so not the last one.
        True: deleted.

        A revoked (or deleted, or on its way there) subscription serves nothing and can no
        longer be moved, so it is left without a template in the same transaction (its kind
        stays on it) — the FK (ON DELETE RESTRICT) would refuse the delete otherwise.
        """
        async with self.db.transaction():
            cursor = await self.db.conn.execute(
                "SELECT 1 FROM bundle_templates WHERE id = ? AND is_default = 0 "
                "AND NOT EXISTS (SELECT 1 FROM key_bundles WHERE template_id = ? AND status = 'active')",
                (template_id, template_id),
            )
            if await cursor.fetchone() is None:
                return False
            await self.db.conn.execute(
                "UPDATE key_bundles SET template_id = NULL WHERE template_id = ? AND status != 'active'", (template_id,))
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
        """{template id: {the relays its subscriptions' keys go through (None: direct): how many
        active subscriptions}} — what they HAVE, not what the template asks for. Read
        as a stream: a few sets, however many subscriptions."""
        found: dict[int, dict[frozenset[str | None], int]] = {}

        def count(template_id: int, relays: set[str | None]) -> None:
            sets = found.setdefault(template_id, {})
            sets[frozenset(relays)] = sets.get(frozenset(relays), 0) + 1

        cursor = await self.db.conn.execute(
            "SELECT DISTINCT b.id AS bundle_id, b.template_id, k.relay FROM key_bundles b "
            f"JOIN vpn_keys k ON k.bundle_id = b.id AND k.{ISSUED} "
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
        """One key per slot (services/key_naming.key_slot_name, relay) that the active subscriptions of *template_id*
        hold — what a change of it can rename or reorder. Read as a stream."""
        found: dict[tuple[str, str | None], VpnKey] = {}
        cursor = await self.db.conn.execute(
            "SELECT k.* FROM vpn_keys k JOIN key_bundles b ON b.id = k.bundle_id "
            f"WHERE b.template_id = ? AND b.status = 'active' AND k.{ISSUED} ORDER BY k.id", (template_id,)
        )
        async for row in cursor:
            key = _row_to_vpn_key(row)
            if key is not None:
                found.setdefault((key_slot_name(key), key.relay), key)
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
