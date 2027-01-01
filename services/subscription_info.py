"""What the apps and the page of a subscription say besides its keys (docs/subscription.md): whom to ask for help, an
announcement, and the address of the page.

The admin sets it in «🔗 All-in-One» (:class:`SubscriptionInfoService`), it is one value of ``schema_meta``, and the
endpoint reads it at every request. Nothing is set until the admin sets it: the apps are told nothing new.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from typing import Protocol
from urllib.parse import quote, urlsplit

from models.enums import AuditEntityType
from services.audit import AuditService
from services.errors import InvalidOperation
from services.users import UserService

META_INFO = "subscription_info"
# What Happ and INCY show of an announcement.
ANNOUNCE_MAX, ANNOUNCE_LINES = 200, 5
SUPPORT_MAX = 200
_TELEGRAM_NAME = re.compile(r"@([A-Za-z][A-Za-z0-9_]{3,31})")
_CONTROL = re.compile(r"[\x00-\x09\x0b-\x1f\x7f-\x9f]")


@dataclass(frozen=True, slots=True)
class SubscriptionInfo:
    # «» — not set.
    support: str = ""
    announce: str = ""
    # The apps get the address of the page and show a button that opens it.
    page: bool = False


NO_INFO = SubscriptionInfo()


def subscription_address(host: str, port: int, token: str) -> str | None:
    """``https://<host>[:<port>]/sub/<token>``; None when the endpoint has no name or no public port."""
    if not host or port <= 0:
        return None
    # A bare IPv6 literal has to be bracketed before a port can be appended.
    netloc = f"[{host}]" if ":" in host and not host.startswith("[") else host
    return f"https://{netloc}{'' if port == 443 else f':{port}'}/sub/{quote(token, safe='')}"


def read_support(text: str) -> str:
    """The address of the support out of what was typed: ``https://…``, ``t.me/name`` or ``@name``."""
    raw = text.strip()
    name = _TELEGRAM_NAME.fullmatch(raw)
    if name is not None:
        raw = f"https://t.me/{name[1]}"
    elif raw.lower().startswith("t.me/"):
        raw = f"https://{raw}"
    try:
        parts = urlsplit(raw)
        fits = parts.scheme == "https" and bool(parts.hostname)
    except ValueError:
        fits = False
    # It stands in a header: nothing but printable ASCII.
    if not fits or len(raw) > SUPPORT_MAX or not raw.isascii() or not raw.isprintable() or " " in raw:
        raise InvalidOperation("not an address of the support", key="sub_err_support")
    return raw


def read_announce(text: str) -> str:
    """The announcement as it is shown: its lines without what cannot be seen."""
    lines = [_CONTROL.sub(" ", line).strip() for line in text.strip().splitlines()]
    announce = "\n".join(lines)
    if not announce or len(announce) > ANNOUNCE_MAX or len(lines) > ANNOUNCE_LINES:
        raise InvalidOperation("the announcement does not fit", key="sub_err_announce",
                               params={"length": len(announce), "lines": len(lines)})
    return announce


def read_info(raw: str | None) -> SubscriptionInfo:
    """What is stored; a value that could not have been set is not set."""
    try:
        data = json.loads(raw or "{}")
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return NO_INFO
    return SubscriptionInfo(support=_kept(read_support, data.get("support")), announce=_kept(read_announce, data.get("announce")),
                            page=data.get("page") is True)


def _kept(read: Callable[[str], str], value: object) -> str:
    try:
        return read(value) if isinstance(value, str) and value else ""
    except InvalidOperation:
        return ""


class MetaStore(Protocol):
    async def get_meta(self, key: str) -> str | None: ...

    async def set_meta(self, key: str, value: str) -> None: ...


class SubscriptionInfoService:
    """The only writer of it. None takes a text away."""

    def __init__(self, *, store: MetaStore, users: UserService, audit: AuditService) -> None:
        self.store = store
        self.users = users
        self.audit = audit
        self._lock = asyncio.Lock()

    async def get(self) -> SubscriptionInfo:
        return read_info(await self.store.get_meta(META_INFO))

    async def set_support(self, actor_user_id: int, text: str | None) -> SubscriptionInfo:
        support = read_support(text) if text is not None else ""
        return await self._change(actor_user_id, lambda info: replace(info, support=support), {"support": support})

    async def set_announce(self, actor_user_id: int, text: str | None) -> SubscriptionInfo:
        announce = read_announce(text) if text is not None else ""
        return await self._change(actor_user_id, lambda info: replace(info, announce=announce), {"announce": announce})

    async def set_page(self, actor_user_id: int, on: bool) -> SubscriptionInfo:
        return await self._change(actor_user_id, lambda info: replace(info, page=on), {"page": on})

    async def _change(
        self, actor_user_id: int, changed: Callable[[SubscriptionInfo], SubscriptionInfo], details: dict[str, object],
    ) -> SubscriptionInfo:
        await self.users.require_superadmin(actor_user_id)
        async with self._lock:
            info = changed(await self.get())
            await self.store.set_meta(META_INFO, json.dumps(asdict(info), ensure_ascii=False))
        await self.audit.write_best_effort(actor_user_id=actor_user_id, action="subscription_info",
                                           entity_type=AuditEntityType.KEY_BUNDLE, entity_id=None, details=details)
        return info
