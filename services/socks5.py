
import asyncio
import logging
import secrets
from collections.abc import Collection

from adapters.clock import ClockProvider
from adapters.dante_users import DanteUserAdapter
from adapters.errors import DanteUserNotFoundError
from config.settings import Settings
from models.dto import ProxyAccess, TelegramUserProfile
from models.enums import AuditEntityType, ProxyAccessStatus, ProxyAccessType, UserRole
from repositories.proxy_accesses import ProxyAccessRepository
from services.access_state import AccessGate
from services.audit import AuditService
from services.backend_health import CREATE_NOT_UNDONE, BackendHealth
from services.errors import AccessDenied, InvalidOperation, NotFound
from services.proxy_endpoint import ProxyEndpoints, socks5_tg_link, socks5_url
from services.user_locks import UserLockManager
from services.users import UserService

logger = logging.getLogger(__name__)

SOCKS5_ACCESS_MAY_EXIST_STATUSES = {
    ProxyAccessStatus.ACTIVE,
    ProxyAccessStatus.SUSPENDED,
    ProxyAccessStatus.PENDING_APPLY,
    ProxyAccessStatus.APPLY_FAILED,
    ProxyAccessStatus.PENDING_REVOKE,
    ProxyAccessStatus.PENDING_DELETE,
    ProxyAccessStatus.DELETE_FAILED,
}

# The statuses the unique index idx_proxy_accesses_one_live_per_user_type counts:
# an owner holds at most one SOCKS5 access in them.
SOCKS5_LIVE_STATUSES = {
    ProxyAccessStatus.ACTIVE,
    ProxyAccessStatus.SUSPENDED,
    ProxyAccessStatus.PENDING_APPLY,
    ProxyAccessStatus.PENDING_REVOKE,
}

SOCKS5_STARTUP_RECONCILE_STATUSES = {
    ProxyAccessStatus.PENDING_APPLY,
    ProxyAccessStatus.APPLY_FAILED,
    ProxyAccessStatus.PENDING_REVOKE,
    ProxyAccessStatus.PENDING_DELETE,
    ProxyAccessStatus.DELETE_FAILED,
}


class Socks5Service:
    def __init__(
        self,
        *,
        accesses: ProxyAccessRepository,
        users: UserService,
        adapter: DanteUserAdapter,
        settings: Settings,
        clock: ClockProvider,
        audit: AuditService,
        user_locks: UserLockManager | None = None,
        backend_health: BackendHealth | None = None,
        endpoints: ProxyEndpoints | None = None,
    ) -> None:
        self.accesses = accesses
        self.users = users
        self.adapter = adapter
        self.settings = settings
        # THE public address of the proxy now (services/proxy_endpoint.py): the spare
        # server's IPv4 while the DNS names are there, SOCKS5_HOST otherwise.
        self.endpoints = endpoints or ProxyEndpoints(settings)
        self.clock = clock
        self.audit = audit
        self.user_locks: UserLockManager = user_locks if user_locks is not None else getattr(users, "user_locks", UserLockManager())
        self.backend_health = backend_health or BackendHealth()
        self._lock = asyncio.Lock()
        # Whether the person is stopped (services/access_state.py): asked before anything new is issued.
        self.access: AccessGate | None = None

    async def issue_socks5_proxy(self, actor_user_id: int, profile: TelegramUserProfile) -> ProxyAccess:
        """Issue or return a SOCKS5 proxy access, provisioning the backend user."""
        self._ensure_enabled()
        self.backend_health.require_mutation_allowed(ProxyAccessType.SOCKS5)
        async with self.user_locks.lock(profile.telegram_user_id):
            await self._ensure_can_issue(actor_user_id, profile.telegram_user_id)
            existing = await self._active_access(profile.telegram_user_id)
            if existing is not None:
                await self._mark_shown(existing, actor_user_id)
                return await self._get_access(existing.id)
            await self._require_none_suspended(profile.telegram_user_id)
            # _lock serialises Dante adapter calls against concurrent revoke/delete.
            # Lock order: user_lock (per-user dedup) → _lock (Dante serialisation).
            async with self._lock:
                # Re-check under the serialization lock: the backend may have been
                # marked degraded while we waited to acquire _lock, after the
                # pre-lock check above passed.
                self.backend_health.require_mutation_allowed(ProxyAccessType.SOCKS5)
                await self._ensure_can_issue(actor_user_id, profile.telegram_user_id)
                login = await self._unique_login(profile.telegram_user_id)
                password = self._generate_password()
                payload = self._payload(login, password)
                public_payload = self._public_payload(login)
                access = await self.accesses.create(
                    owner_user_id=profile.telegram_user_id,
                    username=profile.username,
                    access_type=ProxyAccessType.SOCKS5,
                    status=ProxyAccessStatus.PENDING_APPLY,
                    payload=payload,
                    public_payload=public_payload,
                    created_by=actor_user_id,
                    now=self.clock.now(),
                )
                try:
                    await self._ensure_can_issue(actor_user_id, profile.telegram_user_id)
                    await self.adapter.create_user(login, password)
                except Exception as exc:
                    error = self._redact_value(str(exc), password)
                    await self.accesses.set_status(
                        access.id,
                        ProxyAccessStatus.APPLY_FAILED,
                        self.clock.now(),
                        error=error,
                    )
                    await self._write_audit_best_effort(
                        actor_user_id=actor_user_id,
                        action="socks5_proxy_apply_failed",
                        entity_id=access.id,
                        details={"owner_user_id": profile.telegram_user_id, "login": login, "error": error},
                    )
                    if error != str(exc):
                        raise InvalidOperation(
                            "SOCKS5 apply failed; raw password was redacted. Contact admin.",
                            key="err_socks5_create_failed",
                        ) from None
                    raise
                try:
                    await self.accesses.mark_active(access.id, self.clock.now(), payload=payload, public_payload=public_payload)
                except Exception as exc:
                    await self._compensate_failed_create_after_apply(
                        actor_user_id=actor_user_id,
                        access_id=access.id,
                        owner_user_id=profile.telegram_user_id,
                        login=login,
                        original_error=exc,
                    )
                    raise

                await self._write_audit_best_effort(
                    actor_user_id=actor_user_id,
                    action="socks5_proxy_created",
                    entity_id=access.id,
                    details={"owner_user_id": profile.telegram_user_id, "login": login, "host": self.endpoints.socks5().host},
                )
                active = await self._get_access(access.id)
                await self._mark_shown(active, actor_user_id)
                return await self._get_access(access.id)

    async def get_socks5_proxy_config(self, actor_user_id: int) -> ProxyAccess:
        """Return the user's active SOCKS5 proxy access."""
        await self.users.require_approved_or_admin(actor_user_id)
        access = await self._active_access(actor_user_id)
        if access is None:
            await self._require_none_suspended(actor_user_id)
            raise NotFound("SOCKS5-доступ не найден", key="err_socks5_access_not_found")
        await self._mark_shown(access, actor_user_id)
        return self.endpoints.current(await self._get_access(access.id))

    async def list_user_proxy_accesses(self, actor_user_id: int) -> list[ProxyAccess]:
        """Return all proxy accesses owned by the requesting user."""
        await self.users.require_approved_or_admin(actor_user_id)
        return await self.accesses.list_by_owner(actor_user_id)

    async def revoke_socks5_proxy(self, actor_user_id: int, access_id: int, reason: str | None = None) -> ProxyAccess:
        """Revoke a SOCKS5 proxy access by locking its backend user; requires superadmin."""
        await self.users.require_superadmin(actor_user_id)
        return await self._revoke_socks5_proxy(actor_user_id, access_id, reason)

    async def revoke_socks5_proxy_system(self, actor_user_id: int, access_id: int, reason: str | None = None) -> ProxyAccess:
        """Revoke without a role check — for trusted callers (e.g. block_user).

        The caller is responsible for authorising the operation. *actor_user_id*
        is recorded as the revoker for audit/attribution purposes. An access that
        cannot be locked now is PENDING_REVOKE from here on: the next reconcile
        locks it.
        """
        return await self._revoke_socks5_proxy(actor_user_id, access_id, reason, owed=True)

    async def _revoke_socks5_proxy(
        self, actor_user_id: int, access_id: int, reason: str | None = None, *, owed: bool = False
    ) -> ProxyAccess:
        access = await self._get_access(access_id)
        if access.access_type != ProxyAccessType.SOCKS5:
            raise InvalidOperation("Это не SOCKS5-доступ", key="err_not_socks5_access")
        # _lock serialises revoke against concurrent issue/delete.
        # Does NOT acquire user_lock: block_user already holds user_lock for
        # the owner and would deadlock if we tried to re-acquire it here.
        async with self._lock:
            access = await self._get_access(access_id)  # re-fetch under lock
            if access.status in {ProxyAccessStatus.REVOKED, ProxyAccessStatus.INACTIVE, ProxyAccessStatus.DELETED}:
                return access
            if access.status in {ProxyAccessStatus.PENDING_DELETE, ProxyAccessStatus.DELETE_FAILED}:
                # A delete was already asked for and did not finish. Revoking would
                # turn the row REVOKED, and nothing retries the delete of a REVOKED
                # row: the Linux user would stay for good. Finish the delete instead.
                return await self._delete_locked(actor_user_id, access, reason or access.reason)
            try:
                self.backend_health.require_mutation_allowed(ProxyAccessType.SOCKS5)
            except InvalidOperation:
                if owed:
                    await self.accesses.set_status(access.id, ProxyAccessStatus.PENDING_REVOKE, self.clock.now(), reason=reason)
                raise
            previous_status = access.status
            await self.accesses.set_status(access.id, ProxyAccessStatus.PENDING_REVOKE, self.clock.now(), reason=reason)
            login = str(access.payload.get("login") or "")
            try:
                if login:
                    await self.adapter.lock_user(login)
            except DanteUserNotFoundError:
                pass
            except Exception as exc:
                left = ProxyAccessStatus.PENDING_REVOKE if owed else previous_status
                await self.accesses.set_status(access.id, left, self.clock.now(), error=str(exc), reason=reason)
                await self._write_audit_best_effort(
                    actor_user_id=actor_user_id,
                    action="socks5_proxy_revoke_failed",
                    entity_id=access.id,
                    details={"owner_user_id": access.owner_user_id, "login": login, "error": str(exc)},
                )
                raise
            await self.accesses.mark_revoked(access.id, actor_user_id, self.clock.now(), reason=reason)
            await self._write_audit_best_effort(
                actor_user_id=actor_user_id,
                action="socks5_proxy_revoked",
                entity_id=access.id,
                details={"owner_user_id": access.owner_user_id, "login": login, "reason": reason},
            )
            return await self._get_access(access.id)

    async def close_suspended(self, access_ids: Collection[int]) -> dict[int, Exception]:
        """Lock the Linux users of the suspended accesses of *access_ids* and note which are closed. What
        did not go through, by access id (services/access_state.py)."""
        self.backend_health.require_mutation_allowed(ProxyAccessType.SOCKS5)
        async with self._lock:
            # Re-check under the lock (degraded may have been set while we waited).
            self.backend_health.require_mutation_allowed(ProxyAccessType.SOCKS5)
            failed: dict[int, Exception] = {}
            for access in await self._suspended(access_ids):
                login = str(access.payload.get("login") or "")
                try:
                    if login:
                        await self.adapter.lock_user(login)
                except DanteUserNotFoundError:
                    pass  # nobody to log in as
                except Exception as exc:
                    failed[access.id] = exc
                    continue
                await self.accesses.confirm_suspended([access.id], self.clock.now())
            return failed

    async def reopen(self, access_ids: Collection[int]) -> dict[int, Exception]:
        """Give the suspended accesses of *access_ids* their stored password again, which takes the lock
        off, and only then make them active. A Linux user that is gone is created anew under the same
        name. What did not go through, by access id."""
        self.backend_health.require_mutation_allowed(ProxyAccessType.SOCKS5)
        async with self._lock:
            # Re-check under the lock (degraded may have been set while we waited).
            self.backend_health.require_mutation_allowed(ProxyAccessType.SOCKS5)
            failed: dict[int, Exception] = {}
            for access in await self._suspended(access_ids):
                login, password = str(access.payload.get("login") or ""), str(access.payload.get("password") or "")
                try:
                    try:
                        await self.adapter.set_password(login, password)
                    except DanteUserNotFoundError:
                        await self.adapter.create_user(login, password)
                except Exception as exc:
                    failed[access.id] = InvalidOperation(self._redact_value(str(exc), password))
                    continue
                await self.accesses.mark_resumed([access.id], self.clock.now())
            return failed

    async def _suspended(self, access_ids: Collection[int]) -> list[ProxyAccess]:
        """Those of *access_ids* that are suspended, read anew under the lock."""
        found = [await self.accesses.get_by_id(access_id) for access_id in sorted(access_ids)]
        return [access for access in found if access is not None
                and access.access_type is ProxyAccessType.SOCKS5 and access.status is ProxyAccessStatus.SUSPENDED]

    async def delete_socks5_proxy(self, actor_user_id: int, access_id: int, reason: str | None = None) -> ProxyAccess:
        """Delete a SOCKS5 proxy access and remove its backend user."""
        await self.users.require_superadmin(actor_user_id)
        access = await self._get_access(access_id)
        if access.access_type != ProxyAccessType.SOCKS5:
            raise InvalidOperation("Это не SOCKS5-доступ", key="err_not_socks5_access")
        # _lock serialises delete against concurrent issue/revoke.
        # Does NOT acquire user_lock: block_user already holds user_lock for
        # the owner and would deadlock if we tried to re-acquire it here.
        async with self._lock:
            access = await self._get_access(access_id)  # re-fetch under lock
            if access.status == ProxyAccessStatus.DELETED:
                return access
            return await self._delete_locked(actor_user_id, access, reason)

    async def _delete_locked(self, actor_user_id: int, access: ProxyAccess, reason: str | None) -> ProxyAccess:
        """Remove the Linux user and mark the access DELETED; the caller holds ``_lock``."""
        self.backend_health.require_mutation_allowed(ProxyAccessType.SOCKS5)
        await self.accesses.set_status(access.id, ProxyAccessStatus.PENDING_DELETE, self.clock.now(), reason=reason)
        login = str(access.payload.get("login") or "")
        try:
            if login:
                await self.adapter.delete_user(login)
        except Exception as exc:
            await self.accesses.set_status(access.id, ProxyAccessStatus.DELETE_FAILED, self.clock.now(), error=str(exc), reason=reason)
            await self._write_audit_best_effort(
                actor_user_id=actor_user_id,
                action="socks5_proxy_delete_failed",
                entity_id=access.id,
                details={"owner_user_id": access.owner_user_id, "login": login, "error": str(exc)},
            )
            raise
        await self.accesses.mark_deleted(access.id, actor_user_id, self.clock.now(), reason=reason)
        await self._write_audit_best_effort(
            actor_user_id=actor_user_id,
            action="socks5_proxy_deleted",
            entity_id=access.id,
            details={"owner_user_id": access.owner_user_id, "login": login, "reason": reason},
        )
        return await self._get_access(access.id)

    async def reconcile_socks5_state(self) -> dict[str, int]:
        """Idempotent startup reconcile: brings SOCKS5 DB state in line with the Linux user database.

        Safe to call multiple times. Acquires _lock so it is serialised against
        concurrent issue/revoke/delete operations.
        """
        summary = {"checked": 0, "recovered": 0, "failed": 0}
        async with self._lock:
            last_id = 0
            while True:
                accesses = await self.accesses.list_by_type_statuses(
                    ProxyAccessType.SOCKS5,
                    SOCKS5_STARTUP_RECONCILE_STATUSES,
                    limit=500,
                    after_id=last_id,
                )
                if not accesses:
                    break
                for access in accesses:
                    last_id = access.id
                    summary["checked"] += 1
                    try:
                        changed = await self._startup_reconcile_access(access)
                        if changed:
                            summary["recovered"] += 1
                    except Exception as exc:
                        summary["failed"] += 1
                        logger.warning(
                            "SOCKS5 reconcile failed for access_id=%s owner_user_id=%s: %s",
                            access.id,
                            access.owner_user_id,
                            exc,
                            exc_info=True,
                        )
        return summary

    async def _startup_mark_apply_failed(self, access: ProxyAccess, login: str, error: str) -> bool:
        """Leave an apply that cannot be completed as APPLY_FAILED; True when the status changed."""
        if access.status != ProxyAccessStatus.APPLY_FAILED:
            await self.accesses.set_status(access.id, ProxyAccessStatus.APPLY_FAILED, self.clock.now(), error=error)
        logger.warning(
            "SOCKS5 reconcile: access_id=%s owner_user_id=%s login=%s — %s, marked APPLY_FAILED for admin review",
            access.id,
            access.owner_user_id,
            login,
            error,
        )
        return access.status != ProxyAccessStatus.APPLY_FAILED

    async def _startup_remove_orphan(self, access: ProxyAccess, login: str, live_access_id: int) -> bool:
        """Remove the Linux user of a failed apply superseded by another live access.

        The row stays APPLY_FAILED as the record of the failure. A userdel that
        fails is logged and audited, not raised: it must not mark the whole SOCKS5
        backend degraded over one leftover account with no working password.
        """
        details: dict[str, object] = {
            "owner_user_id": access.owner_user_id,
            "login": login,
            "live_access_id": live_access_id,
            "previous_status": access.status.value,
        }
        try:
            await self.adapter.delete_user(login)
        except Exception as exc:
            logger.warning(
                "SOCKS5 reconcile: access_id=%s login=%s — leftover Linux user of a failed apply not removed: %s",
                access.id,
                login,
                exc,
                exc_info=True,
            )
            await self._write_audit_best_effort(
                actor_user_id=None,
                action="socks5_startup_orphan_remove_failed",
                entity_id=access.id,
                details={**details, "error": str(exc)},
            )
            return False
        if access.status != ProxyAccessStatus.APPLY_FAILED:
            await self.accesses.set_status(
                access.id,
                ProxyAccessStatus.APPLY_FAILED,
                self.clock.now(),
                error="startup reconciliation: superseded by another live access",
            )
        await self._write_audit_best_effort(
            actor_user_id=None,
            action="socks5_startup_orphan_removed",
            entity_id=access.id,
            details=details,
        )
        return True

    async def _startup_reconcile_access(self, access: ProxyAccess) -> bool:
        login = str(access.payload.get("login") or "")
        if not login:
            logger.warning(
                "SOCKS5 reconcile: access_id=%s owner_user_id=%s has no login in payload — skipping",
                access.id,
                access.owner_user_id,
            )
            return False

        linux_user_exists = await self.adapter.exists(login)

        if access.status in {ProxyAccessStatus.PENDING_APPLY, ProxyAccessStatus.APPLY_FAILED}:
            if linux_user_exists:
                live = await self.accesses.find_user_access_by_type_statuses(
                    access.owner_user_id, ProxyAccessType.SOCKS5, SOCKS5_LIVE_STATUSES
                )
                if live is not None and live.id != access.id:
                    # The owner was issued a new access after this one failed: its Linux
                    # user is the leftover of the failed apply, not a second proxy. The
                    # schema allows one live access per owner, so activating this row
                    # would fail on every start and mark SOCKS5 degraded.
                    return await self._startup_remove_orphan(access, login, live.id)
                password = str(access.payload.get("password") or "")
                if not password:
                    return await self._startup_mark_apply_failed(
                        access, login, "startup reconciliation: no stored password to apply"
                    )
                # The apply may have stopped between the user and its password (a
                # crash, a failed set-password): set it again before calling the
                # access active, so the credentials shown to the user work.
                try:
                    await self.adapter.set_password(login, password)
                except DanteUserNotFoundError:
                    return await self._startup_mark_apply_failed(
                        access, login, "startup reconciliation: Linux user not found"
                    )
                except Exception as exc:
                    raise InvalidOperation(
                        f"SOCKS5 {login}: {self._redact_value(str(exc), password)}",
                        key="err_socks5_failed", params={"login": login, "error": self._redact_value(str(exc), password)},
                    ) from None
                await self.accesses.mark_active(
                    access.id,
                    self.clock.now(),
                    payload=access.payload,
                    public_payload=access.public_payload,
                )
                await self._write_audit_best_effort(
                    actor_user_id=None,
                    action="socks5_startup_apply_recovered",
                    entity_id=access.id,
                    details={
                        "owner_user_id": access.owner_user_id,
                        "login": login,
                        "previous_status": access.status.value,
                    },
                )
                return True
            return await self._startup_mark_apply_failed(
                access, login, "startup reconciliation: Linux user not found"
            )

        if access.status in {ProxyAccessStatus.PENDING_REVOKE}:
            if linux_user_exists:
                try:
                    await self.adapter.lock_user(login)
                except DanteUserNotFoundError:
                    linux_user_exists = False
            actor_user_id = access.revoked_by or access.created_by
            await self.accesses.mark_revoked(access.id, actor_user_id, self.clock.now(), reason=access.reason)
            await self._write_audit_best_effort(
                actor_user_id=None,
                action="socks5_startup_revoke_completed",
                entity_id=access.id,
                details={
                    "owner_user_id": access.owner_user_id,
                    "login": login,
                    "linux_user_existed": linux_user_exists,
                    "previous_status": access.status.value,
                },
            )
            return True

        if access.status in {ProxyAccessStatus.PENDING_DELETE, ProxyAccessStatus.DELETE_FAILED}:
            if linux_user_exists:
                try:
                    await self.adapter.delete_user(login)
                except DanteUserNotFoundError:
                    linux_user_exists = False
            actor_user_id = access.deleted_by or access.revoked_by or access.created_by
            await self.accesses.mark_deleted(access.id, actor_user_id, self.clock.now(), reason=access.reason)
            await self._write_audit_best_effort(
                actor_user_id=None,
                action="socks5_startup_delete_completed",
                entity_id=access.id,
                details={
                    "owner_user_id": access.owner_user_id,
                    "login": login,
                    "linux_user_existed": linux_user_exists,
                    "previous_status": access.status.value,
                },
            )
            return True

        return False

    async def _ensure_can_issue(self, actor_user_id: int, owner_user_id: int) -> None:
        actor = await self.users.require_approved_or_admin(actor_user_id)
        owner = await self.users.require_approved_or_admin(owner_user_id)
        if actor.role != UserRole.SUPERADMIN and actor_user_id != owner_user_id:
            raise AccessDenied("Нельзя создавать прокси для другого пользователя", key="err_create_proxy_for_other")
        if owner.role not in {UserRole.SUPERADMIN, UserRole.APPROVED_USER}:
            raise AccessDenied("Владелец прокси не имеет доступа", key="err_proxy_owner_no_access")
        if self.access is not None:
            await self.access.require_not_stopped(owner_user_id)

    async def _require_none_suspended(self, owner_user_id: int) -> None:
        """A suspended access comes back by itself, as it was: there is nothing to issue next to it."""
        suspended = await self.accesses.find_user_access_by_type_statuses(
            owner_user_id, ProxyAccessType.SOCKS5, {ProxyAccessStatus.SUSPENDED})
        if suspended is not None:
            raise InvalidOperation("SOCKS5-доступ приостановлен", key="err_socks5_suspended")

    async def _active_access(self, owner_user_id: int) -> ProxyAccess | None:
        return await self.accesses.find_user_access_by_type_statuses(
            owner_user_id,
            ProxyAccessType.SOCKS5,
            {ProxyAccessStatus.ACTIVE},
        )

    async def _unique_login(self, owner_user_id: int) -> str:
        prefix = self.settings.socks5_login_prefix
        max_suffix_len = 32 - len(prefix) - len(str(owner_user_id)) - 1
        if max_suffix_len < 4:
            raise InvalidOperation("SOCKS5_LOGIN_PREFIX слишком длинный для Linux login", key="err_socks5_prefix_long")
        for _ in range(10):
            suffix = secrets.token_hex(min(4, max_suffix_len // 2))
            login = f"{prefix}{owner_user_id}_{suffix}"
            if await self.accesses.find_by_socks5_login(login) is None and not await self.adapter.exists(login):
                return login
        raise InvalidOperation("Не удалось сгенерировать уникальный SOCKS5 login", key="err_socks5_no_unique_login")

    def _payload(self, login: str, password: str) -> dict[str, object]:
        self._port()
        endpoint = self.endpoints.socks5()
        return {
            "type": ProxyAccessType.SOCKS5.value,
            "host": endpoint.host,
            "port": endpoint.port,
            "login": login,
            "password": password,
            "url": socks5_url(endpoint, login, password),
            "tg_link": socks5_tg_link(endpoint, login, password),
            "public_name": self.settings.socks5_public_name,
            "note": self.settings.socks5_note,
        }

    def _public_payload(self, login: str) -> dict[str, object]:
        endpoint = self.endpoints.socks5()
        return {
            "type": ProxyAccessType.SOCKS5.value,
            "host": endpoint.host,
            "port": self._port(),
            "login": login,
            "public_name": self.settings.socks5_public_name,
            "note": self.settings.socks5_note,
        }

    async def rotate_password(self, access_id: int) -> ProxyAccess:
        """A new password for an active or a suspended SOCKS5 access («🚨 Компрометация»,
        docs/compromise.md): the Linux user's password first (stdin, never an argv), then the stored
        link. A failure of the first leaves the access as it was; of the second, the next rotation
        repeats both. A suspended access gets the stored one only: a password set on its Linux user
        would unlock it, and it is given back with the stored one."""
        async with self._lock:
            access = await self._get_access(access_id)
            if access.access_type != ProxyAccessType.SOCKS5 or access.status not in {
                ProxyAccessStatus.ACTIVE, ProxyAccessStatus.SUSPENDED,
            }:
                raise InvalidOperation("SOCKS5-доступ не активен", key="err_socks5_not_active")
            login = str(access.payload.get("login") or "")
            password = self._generate_password()
            try:
                if access.status is ProxyAccessStatus.ACTIVE:
                    await self.adapter.set_password(login, password)
            except Exception as exc:
                raise InvalidOperation(
                    f"SOCKS5 {login}: {self._redact_value(str(exc), password)}",
                    key="err_socks5_failed", params={"login": login, "error": self._redact_value(str(exc), password)},
                ) from None
            payload = {**access.payload, **self._payload(login, password)}
            await self.accesses.update_payloads(access.id, self.clock.now(), payload=payload,
                                                public_payload={**access.public_payload, **self._public_payload(login)})
            await self._write_audit_best_effort(
                actor_user_id=None, action="socks5_password_rotated", entity_id=access.id,
                details={"owner_user_id": access.owner_user_id, "login": login},
            )
            fresh = await self.accesses.get_by_id(access.id)
            return fresh if fresh is not None else access

    def _generate_password(self) -> str:
        return secrets.token_urlsafe(24)

    def _port(self) -> int:
        if self.settings.socks5_port is None:
            raise InvalidOperation("SOCKS5_PORT не настроен", key="err_socks5_no_port")
        return self.settings.socks5_port

    def _ensure_enabled(self) -> None:
        if not self.settings.socks5_enabled:
            raise InvalidOperation("SOCKS5 сейчас недоступен", key="err_socks5_unavailable")
        if not self.settings.socks5_host or self.settings.socks5_port is None:
            raise InvalidOperation("SOCKS5 не настроен", key="err_socks5_not_configured")

    async def _get_access(self, access_id: int) -> ProxyAccess:
        access = await self.accesses.get_by_id(access_id)
        if access is None:
            raise NotFound("Прокси-доступ не найден", key="err_proxy_access_not_found")
        return access

    async def _mark_shown(self, access: ProxyAccess, actor_user_id: int) -> None:
        await self.accesses.mark_shown(access.id, self.clock.now())
        await self._write_audit_best_effort(
            actor_user_id=actor_user_id,
            action="socks5_proxy_shown",
            entity_id=access.id,
            details={"owner_user_id": access.owner_user_id, "login": access.payload.get("login")},
        )

    async def _compensate_failed_create_after_apply(
        self,
        *,
        actor_user_id: int,
        access_id: int,
        owner_user_id: int,
        login: str,
        original_error: Exception,
    ) -> None:
        logger.critical(
            "SOCKS5 Linux user created, but DB mark_active failed for access_id=%s login=%s; attempting compensation",
            access_id,
            login,
            exc_info=True,
        )
        compensation_method = ""
        try:
            await self.adapter.delete_user(login)
            compensation_method = "delete_user"
        except Exception as delete_error:
            try:
                await self.adapter.lock_user(login)
                compensation_method = "lock_user"
            except Exception as lock_error:
                self.backend_health.mark_degraded(
                    ProxyAccessType.SOCKS5,
                    CREATE_NOT_UNDONE,
                )
                logger.critical(
                    "SOCKS5 create compensation failed after DB mark_active failure for access_id=%s login=%s",
                    access_id,
                    login,
                    exc_info=True,
                )
                await self._write_audit_best_effort(
                    actor_user_id=actor_user_id,
                    action="socks5_create_compensation_failed",
                    entity_id=access_id,
                    details={
                        "owner_user_id": owner_user_id,
                        "login": login,
                        "original_error_type": type(original_error).__name__,
                        "delete_error_type": type(delete_error).__name__,
                        "lock_error_type": type(lock_error).__name__,
                        "backend_degraded": True,
                    },
                )
                return

        try:
            await self.accesses.set_status(
                access_id,
                ProxyAccessStatus.APPLY_FAILED,
                self.clock.now(),
                error="db mark_active failed after server-side apply; server-side SOCKS5 user was disabled",
            )
        except Exception:
            logger.warning(
                "SOCKS5 create compensation succeeded, but failed to mark access apply_failed access_id=%s",
                access_id,
                exc_info=True,
            )

        await self._write_audit_best_effort(
            actor_user_id=actor_user_id,
            action="socks5_create_compensated_after_db_failure",
            entity_id=access_id,
            details={
                "owner_user_id": owner_user_id,
                "login": login,
                "compensation_method": compensation_method,
                "original_error_type": type(original_error).__name__,
            },
        )

    def _redact_value(self, text: str, value: str) -> str:
        return text.replace(value, "***") if value else text

    async def _write_audit_best_effort(
        self,
        *,
        actor_user_id: int | None,
        action: str,
        entity_id: str | int | None,
        details: dict[str, object] | None = None,
    ) -> None:
        writer = getattr(self.audit, "write_best_effort", None)
        if writer is not None:
            await writer(
                actor_user_id=actor_user_id,
                action=action,
                entity_type=AuditEntityType.PROXY,
                entity_id=entity_id,
                details=details,
            )
            return
        await self.audit.write(
            actor_user_id=actor_user_id,
            action=action,
            entity_type=AuditEntityType.PROXY,
            entity_id=entity_id,
            details=details,
        )
