
import asyncio
import logging
from contextlib import AbstractAsyncContextManager, nullcontext
from datetime import datetime, timedelta, timezone

from aiogram import Bot

import i18n
from adapters.clock import ClockProvider
from models.dto import User, VpnKey
from models.enums import VpnKeyType
from repositories.users import UserRepository
from repositories.vpn_keys import VpnKeyRepository
from services.access_state import AccessStateService
from services.audit import AuditService
from services.notices import with_ok
from services.retention import DataRetentionService
from services.user_texts import user_text

logger = logging.getLogger(__name__)

# Fresh expired keys read per pass of revoke_expired_keys, on top of the ones that
# already failed this run (those stay ACTIVE and keep their place in the order).
_EXPIRY_BATCH = 100


def _add_days(iso_str: str, days: int) -> str:
    dt = datetime.fromisoformat(iso_str)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return (dt + timedelta(days=days)).isoformat()


class KeyExpiryService:
    def __init__(
        self,
        *,
        vpn_keys: VpnKeyRepository,
        users: UserRepository,
        xray: object,
        awg: object,
        audit: AuditService,
        clock: ClockProvider,
        hysteria: object | None = None,
        bot: Bot | None = None,
        notify_days: tuple[int, ...] = (),
        backend_health: object | None = None,
        retention: DataRetentionService | None = None,
        access_state: AccessStateService | None = None,
        keep_days: int = 0,
    ) -> None:
        self.vpn_keys = vpn_keys
        # An expired key is suspended first and revoked *keep_days* (KEY_EXPIRED_KEEP_DAYS) after its
        # term: until then a longer term brings it back as it was. 0: revoked at once.
        self.access_state = access_state
        self.keep_days = keep_days if access_state is not None else 0
        # Old broadcast deliveries and relay pairings (audit Z01-024): no loop of
        # their own, this job runs them once a day (key_expiry_loop).
        self.retention = retention
        self.users = users
        self.xray = xray
        self.awg = awg
        self.hysteria = hysteria
        self.audit = audit
        self.clock = clock
        self.bot = bot
        self.notify_days = notify_days
        self._backend_health = backend_health

    async def suspend_expired_keys(self) -> int:
        """Close the active keys whose term has passed (services/access_state.py) and tell their owners,
        each once. A backend that is down does not keep a key open here: the key is closed in the
        database, and the backend is told when it is back."""
        if self.access_state is None or self.keep_days <= 0:
            return 0
        now = self.clock.now()
        count = 0
        after: tuple[str, int] | None = None
        while True:
            batch, after = await self.vpn_keys.list_expired_active_page(now, _EXPIRY_BATCH, after=after)
            if batch:
                count += (await self.access_state.settle_many({key.owner_user_id for key in batch})).stopped
            if after is None:
                break
        while untold := await self.vpn_keys.list_expired_untold(now, _EXPIRY_BATCH):
            for key in untold:
                # Marked first: at most one message a key, whatever becomes of it. Not marked: an admin
                # has made its term longer since the page was read, and it is not over.
                if await self.vpn_keys.mark_expiry_notified(key.id, 0, term=key.expires_at):
                    await self._notify_owner_expired(key, "key_expired_suspended")
        return count

    async def revoke_expired_keys(self) -> int:
        """Revoke every active or suspended key whose expiry passed ``keep_days`` ago and
        notify the owners who have not been told that the key is closed.

        A key whose revoke fails keeps its status and its place at the head of the
        expiry order, so a single fixed-size batch would let a degraded backend's
        keys starve every later one. The walk is keyset-paginated: each page starts
        after the last row of the one before, so every expired key is tried once per
        run however many fail, and no read covers a key twice (the window that grew
        past each failure stopped at the repository's 500-row cap).
        """
        now = self.clock.now()
        due = _add_days(now, -self.keep_days) if self.keep_days > 0 else now
        count = 0
        failed = 0
        after: tuple[str, int] | None = None
        while True:
            batch, after = await self.vpn_keys.list_expired_active_page(due, _EXPIRY_BATCH, after=after, suspended=True)
            for key in batch:
                async with self._owner_lock(key):
                    if not await self._has_its_term(key):
                        continue
                    # A degraded backend fails every key alike: one traceback per run,
                    # one line for each later key (hundreds of tracebacks every run
                    # cost seconds of CPU on a 1-vCPU host).
                    revoked = await self._revoke_expired_key(key, with_traceback=failed == 0)
                if not revoked:
                    failed += 1
                    continue
                count += 1
                if self.access_state is None or not await self.vpn_keys.told_of_expiry(key.id):
                    await self._notify_owner_expired(key, "key_expired_revoked")
            if after is None:
                break
        if failed > 1:
            logger.warning("Истёкшие ключи: не удалось отозвать %d за этот проход (повтор в следующем)", failed)
        return count

    def _owner_lock(self, key: VpnKey) -> AbstractAsyncContextManager[None]:
        """The lock a longer term is set under (services/access_state.py)."""
        return nullcontext() if self.access_state is None else self.access_state.user_locks.lock(key.owner_user_id)

    async def _has_its_term(self, key: VpnKey) -> bool:
        """A page of keys is read long before the turn of its last one: an admin may have changed the term."""
        fresh = await self.vpn_keys.get_by_id(key.id)
        return fresh is not None and fresh.expires_at == key.expires_at

    async def _revoke_expired_key(self, key: VpnKey, *, with_traceback: bool = True) -> bool:
        """Revoke one expired key; False when that failed."""
        try:
            if key.key_type == VpnKeyType.XRAY:
                await self.xray.revoke_xray_key_system(key.id)  # type: ignore[attr-defined]
            elif key.key_type == VpnKeyType.HYSTERIA2:
                if self.hysteria is None:
                    raise RuntimeError("Hysteria2 service not wired for expiry revocation")
                await self.hysteria.revoke_hysteria2_key_system(key.id)  # type: ignore[attr-defined]
            else:
                await self.awg.revoke_awg_key_system(key.id)  # type: ignore[attr-defined]
        except Exception as exc:
            logger.warning(
                "Не удалось отозвать истёкший ключ key_id=%s owner_user_id=%s key_type=%s reason=%s",
                key.id,
                key.owner_user_id,
                key.key_type.value,
                exc,
                exc_info=with_traceback,
            )
            if self._backend_health is not None:
                record = getattr(self._backend_health, "record_skipped_revocation", None)
                if record is not None:
                    record()
            return False
        return True

    async def notify_expiring_keys(self) -> int:
        """Send reminders to owners of keys expiring within the configured lead times."""
        if not self.notify_days or self.bot is None:
            return 0
        now = self.clock.now()
        count = 0
        notified_this_run: set[int] = set()
        owners: dict[int, User | None] = {}
        # Ascending so a key gets a single reminder at the *smallest* threshold it
        # currently crosses, and the message states its real remaining time — never
        # a contradictory "expires in 7 days" for a key that actually expires
        # tomorrow, and never two reminders for the same key in one run.
        for days in sorted(self.notify_days):
            deadline = _add_days(now, days)
            keys = await self.vpn_keys.list_not_notified_expiring(now, deadline, days)
            for key in keys:
                if key.id in notified_this_run:
                    # Already reminded at a smaller threshold this run; record this
                    # larger threshold as handled so it never re-fires later.
                    await self.vpn_keys.mark_expiry_notified(key.id, days, term=key.expires_at)
                    continue
                owner = await self._owner(owners, key.owner_user_id)
                if owner is not None and not owner.expiry_notifications_enabled:
                    # Opted out of expiry reminders. Skip WITHOUT marking notified so
                    # the reminder can still fire if they re-enable before expiry.
                    continue
                if not await self._has_its_term(key):
                    continue
                remaining = self._remaining_days(now, key.expires_at)
                try:
                    await self._notify_owner_expiring_soon(key, remaining, owner)
                    # mark_expiry_notified is called only if send succeeded
                    await self.vpn_keys.mark_expiry_notified(key.id, days, term=key.expires_at)
                    notified_this_run.add(key.id)
                    count += 1
                except Exception:
                    logger.warning(
                        "Не удалось отправить уведомление об истечении key_id=%s owner_user_id=%s days=%s",
                        key.id,
                        key.owner_user_id,
                        days,
                        exc_info=True,
                    )
        return count

    @staticmethod
    def _remaining_days(now: str, expires_at: str | None) -> int:
        """Return the whole number of days left until expiry (>= 1)."""
        if not expires_at:
            return 1
        try:
            now_dt = datetime.fromisoformat(now)
            exp_dt = datetime.fromisoformat(expires_at)
        except ValueError:
            return 1
        if now_dt.tzinfo is None:
            now_dt = now_dt.replace(tzinfo=timezone.utc)
        if exp_dt.tzinfo is None:
            exp_dt = exp_dt.replace(tzinfo=timezone.utc)
        return max(1, round((exp_dt - now_dt).total_seconds() / 86400))

    async def _owner(self, cache: dict[int, User | None], owner_user_id: int) -> User | None:
        """Return the key owner, caching lookups within a single run."""
        if owner_user_id not in cache:
            cache[owner_user_id] = await self.users.get_by_id(owner_user_id)
        return cache[owner_user_id]

    async def _notify_owner_expiring_soon(self, key: VpnKey, days: int, owner: User | None) -> None:
        if self.bot is None:
            return
        type_label = key.key_type.value.upper()
        locale = owner.language if owner is not None else None
        with i18n.use_locale(locale):
            noun = days_noun_for(i18n.resolve_locale(), days)
            message = user_text("key_expiry_reminder", type=type_label, id=key.id, days=days, noun=noun)
            markup = with_ok()
        # Let send errors propagate so mark_expiry_notified is not called on failure.
        await self.bot.send_message(key.owner_user_id, message, reply_markup=markup)

    async def _notify_owner_expired(self, key: VpnKey, text: str) -> None:
        if self.bot is None:
            return
        type_label = key.key_type.value.upper()
        try:
            owner = await self.users.get_by_id(key.owner_user_id)
            locale = owner.language if owner is not None else None
            with i18n.use_locale(locale):
                message, markup = user_text(text, type=type_label, id=key.id), with_ok()
            await self.bot.send_message(key.owner_user_id, message, reply_markup=markup)
        except Exception:  # noqa: S110
            pass


def days_noun_for(locale: str, days: int) -> str:
    """Return the day-noun matching the given locale and count."""
    if locale == "en":
        return "day" if days == 1 else "days"
    return _days_noun(days)


def _days_noun(days: int) -> str:
    if days % 100 in range(11, 20):
        return "дней"
    rem = days % 10
    if rem == 1:
        return "день"
    if rem in (2, 3, 4):
        return "дня"
    return "дней"


async def key_expiry_loop(service: KeyExpiryService, interval: int) -> None:
    """Run the reminders, the closing of the expired keys and their revocation at the given interval."""
    while True:
        try:
            notify_count = await service.notify_expiring_keys()
            if notify_count:
                logger.info("Key expiry job: отправлено %d уведомлений об истечении", notify_count)
            closed = await service.suspend_expired_keys()
            if closed:
                logger.info("Key expiry job: отключено %d истёкших ключей", closed)
            count = await service.revoke_expired_keys()
            if count:
                logger.info("Key expiry job: отозвано %d истёкших ключей", count)
        except Exception:
            logger.warning("Key expiry job упал с ошибкой", exc_info=True)
        if service.retention is not None:
            try:
                await service.retention.prune_if_due()
            except Exception:
                logger.warning("data retention failed", exc_info=True)
        await asyncio.sleep(interval)
