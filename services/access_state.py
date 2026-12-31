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
import zlib
from collections import defaultdict
from collections.abc import Awaitable, Callable, Collection, Iterable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, AsyncExitStack, nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Protocol

from adapters.clock import ClockProvider
from config.settings import Settings
from models.dto import KeyBundle, UserLimits, VpnKey
from models.enums import ISSUED_KEY_STATUSES, AuditEntityType, KeyBundleStatus, QuotaPeriod, SuspendReason
from repositories.access_state import AccessRow, AccessStateRepository
from repositories.key_bundles import KeyBundleRepository
from repositories.proxy_accesses import ProxyAccessRepository
from repositories.suspension import SuspensionStore
from repositories.user_limits import UserLimitsRepository
from repositories.vpn_keys import VpnKeyRepository
from services.audit import AuditService
from services.errors import InvalidOperation, NotFound
from services.quota_period import first_start, next_start
from services.traffic_stats import TrafficStatsService
from services.user_locks import UserLockManager
from services.users import UserService
from utils.display_time import moment
from utils.redact import redact

logger = logging.getLogger(__name__)

PASS_SECONDS = 60
# People settled together: their locks are held at once, and each backend hears of all of them in one go.
_PEOPLE_PER_BATCH = 100
_MAX_QUOTA_BYTES = 1 << 50
# The person hears of this much of the quota, once a period: the largest one that is reached.
_WARN_PERCENT = 80
# Two ends of a pause that are closer than this are the same one.
_SAME_PAUSE = timedelta(minutes=1)


class Paused(Protocol):
    """What has a pause of its own: the limits of a person, a subscription, a key."""

    @property
    def paused_at(self) -> str | None: ...

    @property
    def paused_until(self) -> str | None: ...


class Termed(Paused, Protocol):
    @property
    def expires_at(self) -> str | None: ...


class TermHolder(Protocol):
    """A key that is given another term: the key itself, or its row of repositories/access_state.py."""

    @property
    def id(self) -> int: ...

    @property
    def expires_at(self) -> str | None: ...


class Backend(Protocol):
    """XrayService, AwgService, HysteriaService and Socks5Service. Both methods take the ids of suspended
    accesses, pass over those that are not suspended any more, write how it went and return what did not
    go through. What is neither confirmed nor returned as failed is under way: the next pass asks again."""

    async def close_suspended(self, ids: Collection[int], /) -> Mapping[int, Exception]: ...

    async def reopen(self, ids: Collection[int], /) -> Mapping[int, Exception]: ...


class AccessGate(Protocol):
    """What the services that issue keys and proxies, and take keys away, call before they do."""

    async def require_not_stopped(self, user_id: int) -> None: ...

    async def count_leaving(self, key: VpnKey) -> None: ...


class AccessNews(StrEnum):
    """What a person is told of their access (bot/access_notifier.py); the value is the text of it, a slot
    of services/user_texts.py."""

    QUOTA_WARNING = "quota_warning"
    QUOTA_ENDED = "quota_ended"
    PAUSED = "access_paused"
    RESUMED = "access_resumed"
    TERM_CHANGED = "access_term_changed"


@dataclass(frozen=True, slots=True)
class AccessEvent:
    """Something the person hears about. *accesses*: which ones, by kind and id (AccessRow). *reason*: of a
    pause, which one. What is said of them is read when it is said."""

    user_id: int
    news: AccessNews
    accesses: frozenset[tuple[str, int]] = frozenset()
    reason: SuspendReason | None = None


def tell_nobody(event: AccessEvent) -> None:
    """Until the bot is there (bot/access_notifier.py), and in tests."""


@dataclass(frozen=True, slots=True)
class Settled:
    """What one settle did. *waiting*: the backend has not been told of so many yet, the next pass
    tries again."""

    stopped: int = 0
    returned: int = 0
    waiting: int = 0

    def __add__(self, other: Settled) -> Settled:
        return Settled(self.stopped + other.stopped, self.returned + other.returned, self.waiting + other.waiting)


def on_pause(of: Paused | None, now: datetime) -> bool:
    """Whether the pause set on *of* itself holds at *now*."""
    if of is None or of.paused_at is None:
        return False
    # An end that cannot be read is no end: the pause lasts until it is lifted.
    until = moment(of.paused_until)
    return until is None or until > now


def verdict(key: Termed | None, bundle: Paused | None, limits: UserLimits | None, now: datetime) -> SuspendReason | None:
    """Why *key* (None: any access of the person) has no access at *now*; None: it has. The first reason
    that holds, from the widest to the narrowest."""
    if on_pause(limits, now):
        return SuspendReason.USER_PAUSED
    if limits is not None and limits.quota_exhausted:
        return SuspendReason.QUOTA
    if on_pause(bundle, now):
        return SuspendReason.BUNDLE_PAUSED
    if on_pause(key, now):
        return SuspendReason.KEY_PAUSED
    if key is not None and (term := moment(key.expires_at)) is not None and term <= now:
        return SuspendReason.EXPIRED
    return None


def _used_percent(limits: UserLimits) -> int:
    """100 or 80 when so much of the quota is used, otherwise 0."""
    if limits.quota_bytes is None:
        return 0
    if limits.quota_exhausted:
        return 100
    return _WARN_PERCENT if limits.used_bytes * 100 >= limits.quota_bytes * _WARN_PERCENT else 0


def terms_stamp(keys: Iterable[TermHolder]) -> str:
    """Which terms a button is drawn for: «+30 days» that is pressed twice is one extension."""
    return f"{zlib.crc32(repr(sorted((key.id, key.expires_at or '') for key in keys)).encode()):08x}"


def _require_seen(seen: str | None, keys: Iterable[TermHolder]) -> None:
    if seen is not None and seen != terms_stamp(keys):
        raise InvalidOperation("the terms are not the ones the button was drawn for", key="err_expiry_changed")


def _terms_of(keys: Iterable[TermHolder]) -> list[str]:
    return sorted({key.expires_at for key in keys if key.expires_at is not None})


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
        settings: Settings,
        audit: AuditService,
        clock: ClockProvider,
        user_locks: UserLockManager,
        backends: Mapping[str, Backend],
        traffic: TrafficStatsService,
    ) -> None:
        self.rows = rows
        self.limits = limits
        self.vpn_keys = vpn_keys
        self.accesses = accesses
        self.bundles = bundles
        self.users = users
        self.settings = settings
        self.audit = audit
        self.clock = clock
        self.user_locks = user_locks
        # By AccessRow.kind, told in this order.
        self.backends = backends
        self.traffic = traffic
        # KeyBundleService.still, which is built after this service: no key is on its way into a
        # subscription until the block ends. Taken before the lock of a person, as everywhere.
        self.hold_bundles: Callable[[], AbstractAsyncContextManager[None]] = nullcontext
        # AccessNotifier.put: it only takes the event down, nobody waits for Telegram.
        self.tell: Callable[[AccessEvent], None] = tell_nobody
        # The backends that did not go through last time: a fault is one warning, not one a minute.
        self._failing: set[str] = set()

    # ── settle ────────────────────────────────────────────────────────────────

    async def settle(self, user_id: int) -> Settled:
        """Bring every access of *user_id* into the state :func:`verdict` wants. Nothing to do: nothing done."""
        return await self.settle_many((user_id,))

    async def settle_many(self, user_ids: Collection[int]) -> Settled:
        """The same for several people at once, one write a backend for all of them: at the start of a
        month everybody whose traffic ran out returns in the same minute."""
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
        """Settle whoever is not in the state they should be in: a pause ended, a period began, the
        traffic ran out, a backend could not be told. Reads short rows only when there is nobody. Then
        whoever has used most of their quota, or all of it, is told so."""
        now = self._now()
        limits = await self._in_force(now)
        due = set()
        for row in await self.rows.candidates():
            reason = self._wanted(row, limits.get(row.owner_user_id), now)
            if (reason is not None) != row.suspended or (
                row.suspended and (row.suspended_at is None or row.suspend_reason != reason)
            ):
                due.add(row.owner_user_id)
        done = await self.settle_many(due) if due else Settled()
        await self._warn_of_quotas(limits.values(), now)
        return done

    async def _warn_of_quotas(self, everyone: Iterable[UserLimits], now: datetime) -> None:
        """80 % and 100 %, each once a period; somebody who is past both at once hears of the 100. Nobody
        while they are paused: nothing of theirs works, and there is nothing to be sparing with."""
        for limits in everyone:
            percent = _used_percent(limits)
            if percent <= limits.warned_percent or on_pause(limits, now):
                continue
            # Marked first: at most one message, whatever becomes of it.
            if await self.limits.mark_warned(limits.user_id, percent, period_started_at=limits.period_started_at):
                news = AccessNews.QUOTA_ENDED if percent == 100 else AccessNews.QUOTA_WARNING
                self.tell(AccessEvent(limits.user_id, news))

    async def _settle_locked(self, user_ids: Sequence[int], actor_user_id: int | None = None) -> Settled:
        """The caller holds the locks of *user_ids*."""
        now = self._now()
        stopped: dict[str, dict[int, str]] = defaultdict(dict)
        other_reason: dict[str, dict[int, str]] = defaultdict(dict)
        closing: dict[str, set[int]] = defaultdict(set)
        opening: dict[str, set[int]] = defaultdict(set)
        owner: dict[tuple[str, int], int] = {}
        held_by: dict[tuple[str, int], str | None] = {}
        for user_id in user_ids:
            limits = await self._limits_of(user_id, now)
            for row in await self.rows.of_user(user_id):
                owner[row.kind, row.id] = user_id
                reason = self._wanted(row, limits, now)
                if reason is None:
                    if row.suspended:
                        opening[row.kind].add(row.id)
                        held_by[row.kind, row.id] = row.suspend_reason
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
        self._tell_returned(actor_user_id, returned, owner, held_by)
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

    def _wanted(self, row: AccessRow, limits: UserLimits | None, now: datetime) -> SuspendReason | None:
        reason = verdict(row, row.bundle, limits, now)
        off = self.settings.key_expiry_check_interval <= 0
        if reason is SuspendReason.EXPIRED and off and row.suspend_reason != reason:
            return None  # the check of the terms is switched off: it closes no more, what it closed stays closed
        return reason

    def _tell_returned(
        self, actor_user_id: int | None, returned: Mapping[str, Mapping[int, str]], owner: Mapping[tuple[str, int], int],
        held_by: Mapping[tuple[str, int], str | None],
    ) -> None:
        """Of a longer term the person hears by itself (:meth:`_settle_term`)."""
        back: dict[tuple[int, SuspendReason], set[tuple[str, int]]] = defaultdict(set)
        for kind, states in returned.items():
            for access in ((kind, access_id) for access_id in states):
                if held_by[access] != SuspendReason.EXPIRED:
                    single = held_by[access] == SuspendReason.KEY_PAUSED
                    back[owner[access], SuspendReason.KEY_PAUSED if single else SuspendReason.USER_PAUSED].add(access)
        for (user_id, reason), accesses in back.items():
            self._tell_person(actor_user_id, AccessEvent(user_id, AccessNews.RESUMED, frozenset(accesses), reason))

    def _tell_person(self, actor_user_id: int | None, event: AccessEvent) -> None:
        """Nobody is told what they have just done themselves."""
        if actor_user_id != event.user_id:
            self.tell(event)

    def _store(self, kind: str) -> SuspensionStore:
        return self.accesses if kind == "socks5" else self.vpn_keys

    def _now(self) -> datetime:
        now = moment(self.clock.now())
        if now is None:
            raise RuntimeError("the clock gave no time")
        return now

    # ── the period of a quota ─────────────────────────────────────────────────

    async def _limits_of(self, user_id: int, now: datetime) -> UserLimits | None:
        found = await self.limits.get(user_id)
        return await self._current(found, now) if found is not None else None

    async def _in_force(self, now: datetime) -> dict[int, UserLimits]:
        return {found.user_id: await self._current(found, now) for found in await self.limits.list_in_force()}

    async def _current(self, limits: UserLimits, now: datetime) -> UserLimits:
        """*limits* with the count of the period *now* is in: it starts at zero when that is a new one."""
        if limits.quota_bytes is None:
            return limits
        start = next_start(limits.quota_period, limits.period_started_at, now)
        if start is None:
            return limits
        await self.limits.start_period(limits.user_id, start, seen=limits.period_started_at)
        return await self.limits.get(limits.user_id) or limits

    async def begin_periods(self) -> None:
        """Begin the periods that are due. The traffic pollers ask for it in the transaction that adds
        their bytes (services/traffic_stats.py): what is polled after midnight is of the new period, and
        the pass of the minute does not take it away again."""
        await self._in_force(self._now())

    async def of_person(self, user_id: int) -> tuple[list[AccessRow], UserLimits | None, datetime]:
        """What services/access_view.py makes the screens of: every access of the person that is active or
        suspended, their limits as they are stored, and the moment of it. Only reads."""
        return await self.rows.of_user(user_id), await self.limits.get(user_id), self._now()

    # ── what the issuing services ask ─────────────────────────────────────────

    async def require_not_stopped(self, user_id: int) -> None:
        """Nothing new is given to somebody who is paused or out of traffic: it would not work."""
        now = self._now()
        reason = verdict(None, None, await self._limits_of(user_id, now), now)
        if reason is SuspendReason.USER_PAUSED:
            raise InvalidOperation("the access of the person is paused", key="err_access_paused")
        if reason is SuspendReason.QUOTA:
            raise InvalidOperation("the person is out of traffic", key="err_access_quota")

    async def count_leaving(self, key: VpnKey) -> None:
        """*key* is about to be taken away, or its peer: what it has moved since the last poll is counted
        first when its owner has a quota (of Hysteria2: right after, in the background). Otherwise a new
        key a minute would be traffic for nothing. A count that fails holds no key back."""
        try:
            limits = await self.limits.get(key.owner_user_id)
            if limits is not None and limits.quota_bytes is not None:
                await self.traffic.count_leaving(key)
        except Exception:
            logger.warning("Access state: the last traffic of the key %d is not counted", key.id, exc_info=True)

    # ── the pause ─────────────────────────────────────────────────────────────

    async def pause_user(self, actor_user_id: int, user_id: int, until: timedelta | datetime | None = None) -> Settled:
        """Stop every access of the person for so long, or until a moment (None: until :meth:`resume_user`)."""
        await self.users.require_may_pause(actor_user_id, user_id)
        end = self._pause_end(until)
        async with self.user_locks.lock(user_id):
            before = await self.limits.get(user_id)
            await self.limits.set_pause(user_id, paused_at=self._paused_since(before), paused_until=end,
                                        actor_user_id=actor_user_id, now=self.clock.now())
            await self._audit(actor_user_id, "user_paused", AuditEntityType.USER, user_id, {"until": end})
            done = await self._settle_locked((user_id,), actor_user_id)
            await self._tell_paused(actor_user_id, user_id, SuspendReason.USER_PAUSED, before, end, lambda row: True)
            return done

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

    async def pause_bundle(self, actor_user_id: int, bundle_id: int, until: timedelta | datetime | None = None) -> Settled:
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
            done = await self._settle_locked((bundle.user_id,), actor_user_id)
            await self._tell_paused(actor_user_id, bundle.user_id, SuspendReason.BUNDLE_PAUSED, bundle, end,
                                    lambda row: row.bundle_id == bundle_id)
            return done

    async def resume_bundle(self, actor_user_id: int, bundle_id: int) -> Settled:
        bundle = await self._standing_bundle(bundle_id)
        await self.users.require_may_pause(actor_user_id, bundle.user_id)
        async with self.user_locks.lock(bundle.user_id):
            if (await self._standing_bundle(bundle_id)).paused_at is not None:
                await self.bundles.set_pause(bundle_id, paused_at=None, paused_until=None, now=self.clock.now())
                await self._audit(actor_user_id, "key_bundle_resumed", AuditEntityType.KEY_BUNDLE, bundle_id,
                                  {"owner_user_id": bundle.user_id})
            return await self._settle_locked((bundle.user_id,), actor_user_id)

    async def pause_key(self, actor_user_id: int, key_id: int, until: timedelta | datetime | None = None) -> Settled:
        """Stop the one key *key_id* until *until*."""
        key = await self._standing_key(key_id)
        await self.users.require_may_pause(actor_user_id, key.owner_user_id)
        end = self._pause_end(until)
        async with self.user_locks.lock(key.owner_user_id):
            key = await self._standing_key(key_id)
            await self.vpn_keys.set_pause(key_id, paused_at=self._paused_since(key), paused_until=end, now=self.clock.now())
            await self._audit(actor_user_id, "vpn_key_paused", AuditEntityType.VPN_KEY, key_id,
                              {"owner_user_id": key.owner_user_id, "until": end})
            done = await self._settle_locked((key.owner_user_id,), actor_user_id)
            await self._tell_paused(actor_user_id, key.owner_user_id, SuspendReason.KEY_PAUSED, key, end,
                                    lambda row: row.kind != "socks5" and row.id == key_id)
            return done

    async def resume_key(self, actor_user_id: int, key_id: int) -> Settled:
        key = await self._standing_key(key_id)
        await self.users.require_may_pause(actor_user_id, key.owner_user_id)
        async with self.user_locks.lock(key.owner_user_id):
            if (await self._standing_key(key_id)).paused_at is not None:
                await self.vpn_keys.set_pause(key_id, paused_at=None, paused_until=None, now=self.clock.now())
                await self._audit(actor_user_id, "vpn_key_resumed", AuditEntityType.VPN_KEY, key_id,
                                  {"owner_user_id": key.owner_user_id})
            return await self._settle_locked((key.owner_user_id,), actor_user_id)

    def _pause_end(self, until: timedelta | datetime | None) -> str | None:
        if until is None:
            return None
        now = self._now()
        end = now + until if isinstance(until, timedelta) else until
        if end <= now:
            raise InvalidOperation("the end of the pause has passed", key="err_pause_in_past")
        return _stored(end)

    def _paused_since(self, before: Paused | None) -> str:
        """A pause that is given another end is the same pause."""
        if before is not None and before.paused_at is not None and on_pause(before, self._now()):
            return before.paused_at
        return self.clock.now()

    async def _tell_paused(
        self, actor_user_id: int, user_id: int, reason: SuspendReason, before: Paused | None, end: str | None,
        concerns: Callable[[AccessRow], bool],
    ) -> None:
        """The person hears of the pause of what *concerns* names, unless it was the same one *before*: a
        button that is pressed twice."""
        if before is not None and before.paused_at is not None and on_pause(before, self._now()):
            then, now = moment(before.paused_until), moment(end)
            if then == now or (then is not None and now is not None and abs(now - then) < _SAME_PAUSE):
                return
        accesses = frozenset((row.kind, row.id) for row in await self.rows.of_user(user_id) if concerns(row))
        if accesses:
            self._tell_person(actor_user_id, AccessEvent(user_id, AccessNews.PAUSED, accesses, reason))

    # ── the quota ─────────────────────────────────────────────────────────────

    async def set_quota(self, actor_user_id: int, user_id: int, quota_bytes: int, period: QuotaPeriod) -> Settled:
        """*quota_bytes* of traffic, both directions together, in every *period*. Another amount for the
        same period keeps what is counted so far; a quota that is new, or has another period, starts at
        zero."""
        await self.users.require_superadmin(actor_user_id)
        await self.users.get_user(user_id)
        period = QuotaPeriod(period)
        if isinstance(quota_bytes, bool) or not isinstance(quota_bytes, int) or not 0 < quota_bytes <= _MAX_QUOTA_BYTES:
            raise InvalidOperation("not an amount of traffic", key="err_quota_amount")
        self._require_counted()
        async with self.user_locks.lock(user_id):
            before = await self.limits.get(user_id)
            counting = before is not None and before.quota_bytes is not None and before.quota_period is period
            await self.limits.set_quota(
                user_id, quota_bytes=quota_bytes, period=period, period_started_at=first_start(period, self._now()),
                restart=not counting, actor_user_id=actor_user_id, now=self.clock.now(),
            )
            await self._audit(actor_user_id, "user_quota_set", AuditEntityType.USER, user_id, {
                "quota_bytes": quota_bytes, "period": period.value, "count_kept": counting,
                "quota_bytes_before": before.quota_bytes if before is not None else None,
            })
            return await self._settle_locked((user_id,), actor_user_id)

    async def clear_quota(self, actor_user_id: int, user_id: int) -> Settled:
        """No quota any more."""
        await self.users.require_superadmin(actor_user_id)
        async with self.user_locks.lock(user_id):
            before = await self.limits.get(user_id)
            if before is not None and before.quota_bytes is not None:
                await self.limits.set_quota(user_id, quota_bytes=None, period=QuotaPeriod.NEVER, period_started_at=None,
                                            restart=True, actor_user_id=actor_user_id, now=self.clock.now())
                await self._audit(actor_user_id, "user_quota_cleared", AuditEntityType.USER, user_id, {
                    "quota_bytes_before": before.quota_bytes, "used_bytes": before.used_bytes})
            return await self._settle_locked((user_id,), actor_user_id)

    async def reset_usage(self, actor_user_id: int, user_id: int) -> Settled:
        """What is counted in this period is zero again; the period ends when it would have."""
        await self.users.require_superadmin(actor_user_id)
        async with self.user_locks.lock(user_id):
            before = await self._limits_of(user_id, self._now())
            if before is None or before.quota_bytes is None:
                raise InvalidOperation("the person has no quota", key="err_quota_none")
            await self.limits.start_period(user_id, before.period_started_at, seen=before.period_started_at)
            await self._audit(actor_user_id, "user_usage_reset", AuditEntityType.USER, user_id,
                              {"used_bytes": before.used_bytes})
            return await self._settle_locked((user_id,), actor_user_id)

    def _require_counted(self) -> None:
        """A quota that nobody counts would never run out: the refusal names what is off."""
        intervals = {
            "XRAY_STATS_INTERVAL": self.settings.xray_stats_interval,
            "HYSTERIA2_STATS_INTERVAL": self.settings.hysteria2_stats_interval,
            "AWG_STATS_INTERVAL": self.settings.awg_stats_interval,
        }
        off = [name for name, seconds in intervals.items() if seconds <= 0]
        if off:
            raise InvalidOperation(f"{', '.join(off)} = 0: the traffic is not counted", key="err_quota_not_counted",
                                   params={"parameters": ", ".join(off)})
        if self.settings.hysteria2_enabled and not self.settings.is_hysteria2_stats_ready():
            raise InvalidOperation("the traffic of Hysteria2 is not counted", key="err_quota_no_hysteria2_stats")

    # ── the term ──────────────────────────────────────────────────────────────

    async def set_key_expiry(
        self, actor_user_id: int, key_id: int, term: timedelta | datetime | None, *, seen: str | None = None
    ) -> Settled:
        """The term of a single key: *term* more (counted from now when the old one has passed), up to a
        moment, or None for no term. A key of a subscription has the term of the subscription. *seen*
        (:func:`terms_stamp`): only while the terms are still the ones the button was drawn for."""
        await self.users.require_superadmin(actor_user_id)
        key = await self._standing_key(key_id)
        if await self.vpn_keys.is_bundle_member(key_id):
            raise InvalidOperation("a key of a subscription has its term", key="err_expiry_of_bundle_key")
        async with self.user_locks.lock(key.owner_user_id):
            key = await self._standing_key(key_id)
            await self._set_expiry(actor_user_id, [key], term, "vpn_key_expiry_changed", AuditEntityType.VPN_KEY, key_id, seen)
            return await self._settle_term(actor_user_id, key.owner_user_id, {key_id})

    async def set_bundle_expiry(
        self, actor_user_id: int, bundle_id: int, term: timedelta | datetime | None, *, seen: str | None = None
    ) -> Settled:
        """The same for a whole subscription: one term for all of its keys, counted from the longest. A
        key on its way into the subscription would come with the old one: it is waited for."""
        await self.users.require_superadmin(actor_user_id)
        bundle = await self._standing_bundle(bundle_id)
        async with self.hold_bundles(), self.user_locks.lock(bundle.user_id):
            keys = [key for key in await self.bundles.list_keys_of_bundle(bundle_id) if key.status in ISSUED_KEY_STATUSES]
            if not keys:
                raise InvalidOperation("the subscription has no keys to extend", key="err_expiry_no_keys")
            await self._set_expiry(actor_user_id, keys, term, "key_bundle_expiry_changed", AuditEntityType.KEY_BUNDLE,
                                   bundle_id, seen)
            return await self._settle_term(actor_user_id, bundle.user_id, {key.id for key in keys})

    async def set_user_expiry(
        self, actor_user_id: int, user_id: int, term: timedelta | datetime | None, *, seen: str | None = None
    ) -> Settled:
        """The same for everything the person has, each single key and each subscription from the term of its
        own; for all of it or, when one of them would go out of reach, for nothing. *term* more is for what
        has a term: what has none goes on without one, unless nothing has."""
        await self.users.require_superadmin(actor_user_id)
        await self.users.get_user(user_id)
        async with self.hold_bundles(), self.user_locks.lock(user_id):
            groups: dict[str, list[AccessRow]] = defaultdict(list)
            keys = [row for row in await self.rows.of_user(user_id) if row.kind != "socks5"]
            for row in keys:
                groups[f"key {row.id}" if row.bundle_id is None else f"subscription {row.bundle_id}"].append(row)
            if not groups:
                raise InvalidOperation("the person has no keys to extend", key="err_expiry_nothing")
            _require_seen(seen, keys)
            if isinstance(term, timedelta):
                termed = {name: rows for name, rows in groups.items() if any(row.expires_at is not None for row in rows)}
                groups = termed or groups
            before = {name: _terms_of(rows) for name, rows in groups.items()}
            after = {name: self._expiry(term, terms) for name, terms in before.items()}
            async with self.limits.db.transaction():
                for name, rows in groups.items():
                    await self.vpn_keys.set_expiry([row.id for row in rows], after[name], self.clock.now())
            await self._audit(actor_user_id, "user_expiry_changed", AuditEntityType.USER, user_id, {"from": before, "to": after})
            return await self._settle_term(actor_user_id, user_id, {row.id for rows in groups.values() for row in rows})

    async def _set_expiry(
        self, actor_user_id: int, keys: Sequence[VpnKey], term: timedelta | datetime | None, action: str,
        entity: AuditEntityType, entity_id: int, seen: str | None,
    ) -> None:
        _require_seen(seen, keys)
        before = _terms_of(keys)
        new = self._expiry(term, before)
        await self.vpn_keys.set_expiry([key.id for key in keys], new, self.clock.now())
        await self._audit(actor_user_id, action, entity, entity_id,
                          {"owner_user_id": keys[0].owner_user_id, "from": before, "to": new, "keys": len(keys)})

    async def _settle_term(self, actor_user_id: int, user_id: int, key_ids: Collection[int]) -> Settled:
        """What has another term now is back when only that has held it, and the person hears of it."""
        done = await self._settle_locked((user_id,), actor_user_id)
        accesses = frozenset((row.kind, row.id) for row in await self.rows.of_user(user_id)
                             if row.kind != "socks5" and row.id in key_ids)
        self._tell_person(actor_user_id, AccessEvent(user_id, AccessNews.TERM_CHANGED, accesses))
        return done

    def _expiry(self, term: timedelta | datetime | None, before: Collection[str]) -> str | None:
        if term is None:
            return None
        now, longest = self._now(), self.settings.key_max_trial_days
        try:
            end = term if isinstance(term, datetime) else max([now, *filter(None, map(moment, before))]) + term
            in_reach = now < end <= now + timedelta(days=longest)
        except OverflowError:
            in_reach = False
        if not in_reach:
            raise InvalidOperation(f"the term is not within {longest} days from now", key="err_expiry_out_of_reach",
                                   params={"days": longest})
        return _stored(end)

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
