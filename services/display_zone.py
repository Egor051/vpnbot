"""«🕒 Часовой пояс»: the zone people see every time in (docs/timezone.md).

One setting of the bot, kept in ``schema_meta`` and put into force in utils/display_time.py at
the start and at each change. It moves no moment: what is stored — a key's term, the maintenance
window, a scheduled announcement — is UTC and stays what it was; only its picture changes.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Protocol

from models.enums import AuditEntityType
from services.audit import AuditService
from services.errors import InvalidOperation
from services.users import UserService
from utils.display_time import DEFAULT_ZONE, Zone, parse_zone, use_zone, zone

logger = logging.getLogger(__name__)

META_KEY = "display_timezone"


class MetaReader(Protocol):
    async def get_meta(self, key: str) -> str | None: ...


class MetaStore(MetaReader, Protocol):
    async def set_meta(self, key: str, value: str) -> None: ...


async def load_zone(store: MetaReader) -> Zone:
    """The stored zone into force: at the bot's start, and in the subscription endpoint, a process of
    its own (subscription_server/store.py). One the host no longer knows — its zone database lost it —
    is the default, with a warning."""
    stored = await store.get_meta(META_KEY) or DEFAULT_ZONE
    try:
        found = await asyncio.to_thread(parse_zone, stored)
    except ValueError:
        logger.warning("The display time zone %r is not known on this host — %s is shown", stored[:64], DEFAULT_ZONE)
        found = parse_zone(DEFAULT_ZONE)
    use_zone(found)
    return found


class DisplayZoneService:
    def __init__(self, *, store: MetaStore, users: UserService, audit: AuditService) -> None:
        self.store = store
        self.users = users
        self.audit = audit

    async def load(self) -> Zone:
        return await load_zone(self.store)

    async def set(self, actor_user_id: int, text: str) -> Zone:
        await self.users.require_superadmin(actor_user_id)
        try:
            new = await asyncio.to_thread(parse_zone, text)
        except ValueError:
            raise InvalidOperation("нет такого часового пояса", key="tz_bad", params={"value": text.strip()[:40]}) from None
        before = zone()
        await self.store.set_meta(META_KEY, new.key)
        use_zone(new)
        if new.key != before.key:
            await self.audit.write_best_effort(
                actor_user_id=actor_user_id, action="display_zone_changed", entity_type=AuditEntityType.SYSTEM,
                entity_id="display_zone", details={"from": before.key, "to": new.key})
        return new
