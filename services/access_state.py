"""Who has access right now, and why not (docs/access-limits.md).

:func:`verdict` decides, :meth:`AccessStateService.settle` puts it into effect. An access is stopped by
its status: ``suspended`` is not ``active``, and whatever gives access — hy2_auth, the subscription
endpoint, the reconcile of a backend — looks for exactly ``active``. The key itself stays as it was and
returns with the same UUID, password, address and link.

  stop    the status in the database → the backend lets the client go → ``suspended_at``
  return  ``suspended_at`` away → the backend takes the client back → the status

Whatever interrupts that leaves a suspended access without ``suspended_at``, and :meth:`settle_due` —
once a minute, at the start, when a backend is back — finishes it. A return never goes through
``pending_apply``: the startup reconcile would turn an interrupted one into ``apply_failed``, and the key
would be dead.
"""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from contextlib import AsyncExitStack
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

from adapters.clock import ClockProvider
from models.dto import KeyBundle, UserLimits, VpnKey
from models.enums import ISSUED_KEY_STATUSES, AuditEntityType, KeyBundleStatus, SuspendReason
from repositories.access_state import AccessStateRepository
from repositories.key_bundles import KeyBundleRepository
from repositories.proxy_accesses import ProxyAccessRepository
from repositories.suspension import SuspensionStore
from repositories.user_limits import UserLimitsRepository
from repositories.vpn_keys import VpnKeyRepository
from services.audit import AuditService
from services.errors import InvalidOperation, NotFound
from services.user_locks import UserLockManager
from services.users import UserService
from utils.display_time import moment
from utils.redact import redact

logger = logging.getLogger(__name__)

PASS_SECONDS = 60
# People settled together: their locks are held at once, and each backend hears of all of them in one go.
_PEOPLE_PER_BATCH = 100


class Paused(Protocol):
    """What has a pause of its own: the limits of a person, a subscription, a key."""

    @property
    def paused_at(self) -> str | None: ...

    @property
    def paused_until(self) -> str | None: ...


class Backend(Protocol):
    """XrayService, AwgService, HysteriaService and Socks5Service. Both methods take the ids of suspended
    accesses, pass over those that are not suspended any more, write how it went and return what did not
    go through. What is neither confirmed nor returned as failed is under way: the next pass asks again."""

    async def close_suspended(self, ids: Collection[int], /) -> Mapping[int, Exception]: ...

    async def reopen(self, ids: Collection[int], /) -> Mapping[int, Exception]: ...


class AccessGate(Protocol):
    """What the services that issue keys and proxies ask before they do."""

    async def require_not_stopped(self, user_id: int) -> None: ...


@dataclass(frozen=True, slots=True)
class Settled:
    """What one settle did. *waiting*: the backend has not been told of so many yet, the next pass
    tries again."""

    stopped: int = 0
    returned: int = 0
    waiting: int = 0

    def __add__(self, other: Settled) -> Settled:
        return Settled(self.stopped + other.stopped, self.returned + other.returned, self.waiting + other.waiting)


def _on_pause(of: Paused | None, now: datetime) -> bool:
    if of is None or of.paused_at is None:
        return False
    # An end that cannot be read is no end: the pause lasts until it is lifted.
    until = moment(of.paused_until)
    return until is None or until > now


def verdict(key: Paused | None, bundle: Paused | None, limits: UserLimits | None, now: datetime) -> SuspendReason | None:
    """Why *key* (None: any access of the person) has no access at *now*; None: it has. The first reason
    that holds, from the widest to the narrowest."""
    if _on_pause(limits, now):
        return SuspendReason.USER_PAUSED
    if _on_pause(bundle, now):
        return SuspendReason.BUNDLE_PAUSED
    if _on_pause(key, now):
        return SuspendReason.KEY_PAUSED
    return None


def _stored(at: datetime) -> str:
    """*at* as the database keeps every moment."""
    return at.astimezone(UTC).replace(microsecond=0).isoformat()


class AccessStateService:
    def __init__(
        self,
        *,
        rows: AccessStateRepository,
        limits: UserLimitsRepository,
        vpn_keys: VpnKeyRepository,
        accesses: ProxyAccessRepository,
        bundles: KeyBundleRepository,
        users: UserService,
        audit: AuditService,
        clock: ClockProvider,
        user_locks: UserLockManager,
        backends: Mapping[str, Backend],
    ) -> None:
        self.rows = rows
        self.limits = limits
        self.vpn_keys = vpn_keys
        self.accesses = accesses
        self.bundles = bundles
        self.users = users
        self.audit = audit
        self.clock = clock
        self.user_locks = user_locks
        # By AccessRow.kind, told in this order.
        self.backends = backends
        # The backends that did not go through last time: a fault is one warning, not one a minute.
        self._failing: set[str] = set()

    # ── settle ────────────────────────────────────────────────────────────────

    async def settle(self, user_id: int) -> Settled:
        """Bring every access of *user_id* into the state :func:`verdict` wants. Nothing to do: nothing done."""
        return await self.settle_many((user_id,))

    async def settle_many(self, user_ids: Collection[int]) -> Settled:
        """The same for several people at once, one write a backend for all of them."""
        people, done = sorted(set(user_ids)), Settled()
        for start in range(0, len(people), _PEOPLE_PER_BATCH):
            batch = people[start:start + _PEOPLE_PER_BATCH]
            async with AsyncExitStack() as locks:
                # In the order of the ids. Nobody else holds two of these locks.
                for user_id in batch:
                    await locks.enter_async_context(self.user_locks.lock(user_id))
                done += await self._settle_locked(batch)
        return done

    async def settle_start(self) -> Settled:
        """:meth:`settle_due` for the start of the bot. What the database says is closed is closed once
        more: it, or the config of a backend, may have come from a backup since."""
        for store in (self.vpn_keys, self.accesses):
            await store.unconfirm_every()
        return await self.settle_due()

    async def settle_due(self) -> Settled:
        """Settle whoever is not in the state they should be in: a pause ended, a backend could not be
        told. Reads short rows only when there is nobody."""
        now = self._now()
        limits = {found.user_id: found for found in await self.limits.list_in_force()}
        due = set()
        for row in await self.rows.candidates():
            reason = verdict(row, row.bundle, limits.get(row.owner_user_id), now)
            if (reason is not None) != row.suspended or (
                row.suspended and (row.suspended_at is None or row.suspend_reason != reason)
            ):
                due.add(row.owner_user_id)
        return await self.settle_many(due) if due else Settled()

    async def _settle_locked(self, user_ids: Sequence[int], actor_user_id: int | None = None) -> Settled:
        """The caller holds the locks of *user_ids*."""
        now = self._now()
        stopped: dict[str, dict[int, str]] = defaultdict(dict)
        other_reason: dict[str, dict[int, str]] = defaultdict(dict)
        closing: dict[str, set[int]] = defaultdict(set)
        opening: dict[str, set[int]] = defaultdict(set)
        owner: dict[tuple[str, int], int] = {}
        for user_id in user_ids:
            limits = await self.limits.get(user_id)
            for row in await self.rows.of_user(user_id):
                owner[row.kind, row.id] = user_id
                reason = verdict(row, row.bundle, limits, now)
                if reason is None:
                    if row.suspended:
                        opening[row.kind].add(row.id)
                    continue
                if not row.suspended:
                    stopped[row.kind][row.id] = reason.value
                elif row.suspend_reason != reason:
                    other_reason[row.kind][row.id] = reason.value
                if row.suspended_at is None:
                    closing[row.kind].add(row.id)
        if stopped or other_reason or opening:
            # Whoever is stopped is stopped here: hy2_auth and the subscription read this database.
            written = self.clock.now()
            async with self.limits.db.transaction():
                for kind, reasons in stopped.items():
                    done = await self._store(kind).mark_suspended(reasons, written)
                    stopped[kind] = {access_id: reasons[access_id] for access_id in done}
                for kind, reasons in other_reason.items():
                    await self._store(kind).set_suspend_reasons(reasons, written)
                for kind, ids in opening.items():
                    await self._store(kind).unconfirm_suspended(ids)
            await self._audit_people("access_suspended", stopped, owner, actor_user_id)
            await self._audit_people("access_suspend_reason_changed", other_reason, owner, actor_user_id)
        waiting = 0
        returned: dict[str, dict[int, str]] = {}
        for kind, backend in self.backends.items():
            if closing[kind]:
                waiting += len(await self._tell(kind, backend.close_suspended, closing[kind]))
            if opening[kind]:
                failed = await self._tell(kind, backend.reopen, opening[kind])
                waiting += len(failed)
                returned[kind] = dict.fromkeys(sorted(opening[kind] - failed.keys()), "active")
        await self._audit_people("access_resumed", returned, owner, actor_user_id)
        return Settled(sum(map(len, stopped.values())), sum(map(len, returned.values())), waiting)

    async def _tell(
        self, kind: str, call: Callable[[Collection[int]], Awaitable[Mapping[int, Exception]]], ids: Collection[int]
    ) -> Mapping[int, Exception]:
        """One backend about *ids*. A failure is never the caller's: the database has stopped them
        already, or keeps them stopped, and the next pass repeats the call."""
        try:
            failed = await call(ids)
        except Exception as exc:
            failed = dict.fromkeys(ids, exc)
        if not failed:
            if kind in self._failing:
                self._failing.discard(kind)
                logger.info("Access state: %s takes the changes again", kind)
            return failed
        first_id, error = next(iter(failed.items()))
        logger.log(
            logging.DEBUG if kind in self._failing else logging.WARNING,
            "Access state: %s did not take %d of %d change(s), the next pass repeats them (id=%s: %s: %s)",
            kind, len(failed), len(ids), first_id, type(error).__name__, redact(str(error)),
        )
        self._failing.add(kind)
        return failed

    def _store(self, kind: str) -> SuspensionStore:
        return self.accesses if kind == "socks5" else self.vpn_keys

    def _now(self) -> datetime:
        now = moment(self.clock.now())
        if now is None:
            raise RuntimeError("the clock gave no time")
        return now

    # ── what the issuing services ask ─────────────────────────────────────────

    async def require_not_stopped(self, user_id: int) -> None:
        """Nothing new is given to somebody who is paused: it would not work."""
        if verdict(None, None, await self.limits.get(user_id), self._now()) is not None:
            raise InvalidOperation("the access of the person is paused", key="err_access_paused")

    # ── the pause ─────────────────────────────────────────────────────────────

    async def pause_user(self, actor_user_id: int, user_id: int, until: datetime | None = None) -> Settled:
        """Stop every access of the person until *until* (None: until :meth:`resume_user`)."""
        await self.users.require_may_pause(actor_user_id, user_id)
        end = self._pause_end(until)
        async with self.user_locks.lock(user_id):
            await self.limits.set_pause(user_id, paused_at=self._paused_since(await self.limits.get(user_id)),
                                        paused_until=end, actor_user_id=actor_user_id, now=self.clock.now())
            await self._audit(actor_user_id, "user_paused", AuditEntityType.USER, user_id, {"until": end})
            return await self._settle_locked((user_id,), actor_user_id)

    async def resume_user(self, actor_user_id: int, user_id: int) -> Settled:
        """Lift the pause of the person. What another reason holds stays stopped."""
        await self.users.require_may_pause(actor_user_id, user_id)
        async with self.user_locks.lock(user_id):
            limits = await self.limits.get(user_id)
            if limits is not None and limits.paused_at is not None:
                await self.limits.set_pause(user_id, paused_at=None, paused_until=None, actor_user_id=actor_user_id,
                                            now=self.clock.now())
                await self._audit(actor_user_id, "user_resumed", AuditEntityType.USER, user_id, {})
            return await self._settle_locked((user_id,), actor_user_id)

    async def pause_bundle(self, actor_user_id: int, bundle_id: int, until: datetime | None = None) -> Settled:
        """Stop the subscription *bundle_id*: all of its keys, until *until*."""
        bundle = await self._standing_bundle(bundle_id)
        await self.users.require_may_pause(actor_user_id, bundle.user_id)
        end = self._pause_end(until)
        async with self.user_locks.lock(bundle.user_id):
            bundle = await self._standing_bundle(bundle_id)
            await self.bundles.set_pause(bundle_id, paused_at=self._paused_since(bundle), paused_until=end,
                                         now=self.clock.now())
            await self._audit(actor_user_id, "key_bundle_paused", AuditEntityType.KEY_BUNDLE, bundle_id,
                              {"owner_user_id": bundle.user_id, "until": end})
            return await self._settle_locked((bundle.user_id,), actor_user_id)

    async def resume_bundle(self, actor_user_id: int, bundle_id: int) -> Settled:
        bundle = await self._standing_bundle(bundle_id)
        await self.users.require_may_pause(actor_user_id, bundle.user_id)
        async with self.user_locks.lock(bundle.user_id):
            if (await self._standing_bundle(bundle_id)).paused_at is not None:
                await self.bundles.set_pause(bundle_id, paused_at=None, paused_until=None, now=self.clock.now())
                await self._audit(actor_user_id, "key_bundle_resumed", AuditEntityType.KEY_BUNDLE, bundle_id,
                                  {"owner_user_id": bundle.user_id})
            return await self._settle_locked((bundle.user_id,), actor_user_id)

    async def pause_key(self, actor_user_id: int, key_id: int, until: datetime | None = None) -> Settled:
        """Stop the one key *key_id* until *until*."""
        key = await self._standing_key(key_id)
        await self.users.require_may_pause(actor_user_id, key.owner_user_id)
        end = self._pause_end(until)
        async with self.user_locks.lock(key.owner_user_id):
            key = await self._standing_key(key_id)
            await self.vpn_keys.set_pause(key_id, paused_at=self._paused_since(key), paused_until=end, now=self.clock.now())
            await self._audit(actor_user_id, "vpn_key_paused", AuditEntityType.VPN_KEY, key_id,
                              {"owner_user_id": key.owner_user_id, "until": end})
            return await self._settle_locked((key.owner_user_id,), actor_user_id)

    async def resume_key(self, actor_user_id: int, key_id: int) -> Settled:
        key = await self._standing_key(key_id)
        await self.users.require_may_pause(actor_user_id, key.owner_user_id)
        async with self.user_locks.lock(key.owner_user_id):
            if (await self._standing_key(key_id)).paused_at is not None:
                await self.vpn_keys.set_pause(key_id, paused_at=None, paused_until=None, now=self.clock.now())
                await self._audit(actor_user_id, "vpn_key_resumed", AuditEntityType.VPN_KEY, key_id,
                                  {"owner_user_id": key.owner_user_id})
            return await self._settle_locked((key.owner_user_id,), actor_user_id)

    def _pause_end(self, until: datetime | None) -> str | None:
        if until is not None and until <= self._now():
            raise InvalidOperation("the end of the pause has passed", key="err_pause_in_past")
        return _stored(until) if until is not None else None

    def _paused_since(self, before: Paused | None) -> str:
        """A pause that is given another end is the same pause."""
        if before is not None and before.paused_at is not None and _on_pause(before, self._now()):
            return before.paused_at
        return self.clock.now()

    # ── helpers ───────────────────────────────────────────────────────────────

    async def _standing_key(self, key_id: int) -> VpnKey:
        key = await self.vpn_keys.get_by_id(key_id)
        if key is None:
            raise NotFound("Ключ не найден", key="err_key_not_found")
        if key.status not in ISSUED_KEY_STATUSES:
            raise InvalidOperation("the key is not in use", key="err_access_key_not_standing")
        return key

    async def _standing_bundle(self, bundle_id: int) -> KeyBundle:
        bundle = await self.bundles.get_by_id(bundle_id)
        if bundle is None:
            raise NotFound("Бандл не найден", key="err_bundle_not_found")
        if bundle.status is not KeyBundleStatus.ACTIVE:
            raise InvalidOperation("the subscription is not in use", key="err_access_bundle_not_standing")
        return bundle

    async def _audit_people(
        self, action: str, changes: Mapping[str, Mapping[int, str]], owner: Mapping[tuple[str, int], int],
        actor_user_id: int | None,
    ) -> None:
        """One record a person: which accesses, by what they are now."""
        people: dict[int, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
        for kind, states in changes.items():
            for access_id, state in states.items():
                people[owner[kind, access_id]][state].append(f"{kind} {access_id}")
        for user_id, states_of in people.items():
            await self._audit(actor_user_id, action, AuditEntityType.USER, user_id, dict(states_of))

    async def _audit(
        self, actor_user_id: int | None, action: str, entity: AuditEntityType, entity_id: int, details: dict[str, object]
    ) -> None:
        await self.audit.write_best_effort(
            actor_user_id=actor_user_id, action=action, entity_type=entity, entity_id=entity_id, details=details)


async def access_state_loop(service: AccessStateService, interval: float = PASS_SECONDS) -> None:
    """:meth:`AccessStateService.settle_due` once in *interval* seconds."""
    while True:
        await asyncio.sleep(interval)
        try:
            await service.settle_due()
        except Exception:
            logger.warning("Access state: the pass failed", exc_info=True)
