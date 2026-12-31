"""The device limit: how many devices a person has and may have (docs/devices.md).

A place is taken by each device a subscription of theirs is on and by each active single key. The
subscription endpoint gives the places of the devices (subscription_server/devices.py), also while the bot is
down; what stands here is the bot's half: the screens, the limit of a person, and the single keys, which are
refused when no place is left.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from typing import TypeVar

from adapters.clock import ClockProvider
from config.settings import Settings
from i18n import t
from models.dto import KeyBundle, UserLimits
from models.enums import AuditEntityType, UserRole
from repositories.devices import AppSeen, Device, DeviceStore, Places, UnbindTooSoon
from repositories.key_bundles import KeyBundleRepository
from repositories.user_limits import UserLimitsRepository
from repositories.vpn_keys import VpnKeyRepository
from services.audit import AuditService
from services.errors import InvalidOperation, ServiceError
from services.routing_profiles import HAPP, INCY, V2RAYTUN
from services.users import UserService
from utils.display_time import moment, when

logger = logging.getLogger(__name__)

T = TypeVar("T")

# DEVICE_LIMIT_DEFAULT has the same end (config/settings_catalog.py).
MAX_LIMIT = 100
# The apps an owner is told of before the limit is on: those of so many days.
APPS_SECONDS = 30 * 86400
# The apps that name their device, as the screens call them (services/routing_profiles.client_of).
APP_NAMES = {HAPP: "Happ", INCY: "INCY", V2RAYTUN: "v2RayTun"}


def limit_of(limits: UserLimits | None, settings: Settings) -> int:
    """How many places the person has; 0: there is no limit."""
    own = limits.device_limit if limits is not None else None
    return settings.device_limit_default if own is None else own


def switched_off(app: str) -> bool:
    """*app* has named no device, and it is one of those that do: it was told not to."""
    return app in APP_NAMES.values()


@dataclass(frozen=True, slots=True)
class NoHwid:
    """An app that does not name its device, while there is a limit. *off*: :func:`switched_off`."""

    off: bool


def refusal_sentence(refusal: Places | NoHwid) -> str:
    """Why an app gets no servers, in the place of the servers."""
    if isinstance(refusal, NoHwid):
        return t("device_refused_off" if refusal.off else "device_refused_app")
    return t("device_refused_full" if refusal.devices else "device_refused_keys", used=refusal.used, limit=refusal.limit)


@dataclass(frozen=True, slots=True)
class PersonDevices:
    """What the screens show of one person. *own_limit*: None: the common limit is theirs. *bundles*: their
    subscriptions by id. *unbind_from*: until then they cannot unbind another device themselves. *silent*:
    the apps of theirs that name no device."""

    places: Places
    own_limit: int | None
    devices: tuple[Device, ...]
    bundles: dict[int, KeyBundle]
    unbind_from: int | None
    silent: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CommonLimitFacts:
    """Whom the common limit would meet: of the *bundles* subscriptions of people without a limit of their
    own *fetched* were fetched in the last 30 days, *silent* of them by an app without an HWID: *apps*, each
    with its number of subscriptions, the most frequent first."""

    bundles: int
    fetched: int
    silent: int
    apps: tuple[tuple[str, int], ...]


class DeviceService:
    def __init__(
        self,
        *,
        store: DeviceStore,
        limits: UserLimitsRepository,
        bundles: KeyBundleRepository,
        vpn_keys: VpnKeyRepository,
        users: UserService,
        settings: Settings,
        audit: AuditService,
        clock: ClockProvider,
    ) -> None:
        self.store = store
        self.limits = limits
        self.bundles = bundles
        self.vpn_keys = vpn_keys
        self.users = users
        self.settings = settings
        self.audit = audit
        self.clock = clock

    # ── what there is ─────────────────────────────────────────────────────────

    async def limit(self, user_id: int) -> int:
        """How many places the person has; 0: there is no limit."""
        return limit_of(await self.limits.get(user_id), self.settings)

    async def of_person(self, user_id: int) -> PersonDevices:
        """The caller has checked who asks."""
        live = await self.bundles.active_owners(user_id)
        limits = await self.limits.get(user_id)
        devices, unbind_from = await self._ask(lambda now: self.store.of_person(user_id, live, now=now))
        apps = await self._apps()
        bundles = await self.bundles.list_by_user(user_id, limit=100)
        return PersonDevices(
            places=Places(len(devices), await self.vpn_keys.count_active_single(user_id), limit_of(limits, self.settings)),
            own_limit=limits.device_limit if limits is not None else None,
            devices=tuple(devices),
            bundles={bundle.id: bundle for bundle in bundles if bundle.id in live},
            unbind_from=unbind_from,
            silent=tuple(dict.fromkeys(seen.app for seen in apps if seen.bundle_id in live and not seen.hwid)),
        )

    async def common_limit_facts(self) -> CommonLimitFacts:
        """Before a common limit is set: whose app would get no subscription. The caller has checked who asks."""
        own = await self.limits.own_device_limits()
        bundles = {bundle_id for bundle_id, user_id in (await self.bundles.active_owners()).items() if user_id not in own}
        apps = [seen for seen in await self._apps() if seen.bundle_id in bundles]
        silent = [seen for seen in apps if not seen.hwid]
        return CommonLimitFacts(
            bundles=len(bundles), fetched=len({seen.bundle_id for seen in apps}), silent=len({seen.bundle_id for seen in silent}),
            apps=tuple(Counter(seen.app for seen in silent).most_common()),
        )

    # ── what the services that issue keys ask ─────────────────────────────────

    async def require_place(self, user_id: int) -> None:
        """A single key takes a place of its owner. When the devices cannot be read, only the keys count."""
        limit = await self.limit(user_id)
        if not limit:
            return
        try:
            places = (await self.of_person(user_id)).places
        except ServiceError:
            logger.warning("the devices of the user %d are not counted for a new single key", user_id, exc_info=True)
            places = Places(0, await self.vpn_keys.count_active_single(user_id), limit)
        if places.full:
            raise InvalidOperation("the person has no place left", key="err_device_limit",
                                   params={"used": places.used, "limit": places.limit})

    # ── what is changed ───────────────────────────────────────────────────────

    async def set_limit(self, actor_user_id: int, user_id: int, limit: int | None) -> None:
        """The limit of the person: None: the common one, 0: none. Whoever has a place keeps it."""
        await self.users.require_superadmin(actor_user_id)
        await self.users.get_user(user_id)
        if limit is not None and not 0 <= limit <= MAX_LIMIT:
            raise InvalidOperation("not a number of devices", key="invalid_callback_btn")
        before = await self.limits.get(user_id)
        was = before.device_limit if before is not None else None
        if limit == was:
            return
        await self.limits.set_device_limit(user_id, limit, actor_user_id=actor_user_id, now=self.clock.now())
        await self._audit(actor_user_id, "user_device_limit_set", user_id, {"device_limit": limit, "device_limit_before": was})

    async def unbind(self, actor_user_id: int, user_id: int, short_id: str) -> Device | None:
        """Take the place of a device of the person back; None: it has none any more. An admin at any time,
        a person of their own devices one a day."""
        actor = await self.users.require_approved_or_admin(actor_user_id)
        if actor_user_id != user_id:
            await self.users.require_superadmin(actor_user_id)
        by_person = actor.role is not UserRole.SUPERADMIN
        try:
            device = await self._ask(lambda now: self.store.unbind(user_id, short_id, now=now, by_person=by_person))
        except UnbindTooSoon as exc:
            raise InvalidOperation(str(exc), key="err_device_unbind_too_soon", params={"time": when(exc.again_at)}) from exc
        if device is not None:
            await self._audit(actor_user_id, "user_device_unbound", user_id, {
                "device": device.short_id, "model": device.model, "os": device.os, "app": device.app})
        return device

    # ── helpers ───────────────────────────────────────────────────────────────

    async def _apps(self) -> list[AppSeen]:
        return await self._ask(lambda now: self.store.apps(since=now - APPS_SECONDS, now=now))

    async def _ask(self, question: Callable[[int], T]) -> T:
        """*question* of the file, at the moment given to it, off the event loop."""
        now = moment(self.clock.now())
        assert now is not None
        try:
            return await asyncio.to_thread(question, int(now.timestamp()))
        except (sqlite3.Error, OSError) as exc:
            raise ServiceError(f"the devices cannot be read: {exc}", key="err_devices_unreadable") from exc

    async def _audit(self, actor_user_id: int, action: str, user_id: int, details: dict[str, object]) -> None:
        await self.audit.write_best_effort(actor_user_id=actor_user_id, action=action, entity_type=AuditEntityType.USER,
                                           entity_id=user_id, details=details)
