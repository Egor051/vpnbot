
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone

from adapters.clock import ClockProvider
from config.settings import Settings
from i18n import t
from models.access import is_blocked_user
from models.dto import BlockUserResult, KeyOperationError, ProxyAccess, TelegramUserProfile, UnblockUserWarning, User, VpnKey
from models.enums import AuditEntityType, ProxyAccessStatus, ProxyAccessType, UserRole, VpnKeyStatus, VpnKeyType
from repositories.proxy_accesses import ProxyAccessRepository
from repositories.users import UserRepository
from repositories.vpn_keys import VpnKeyRepository
from services.audit import AuditService
from services.errors import AccessDenied, InvalidOperation, NotFound
from services.user_locks import UserLockManager

KeyRevoker = Callable[[int, int], Awaitable[VpnKey]]
ProxyRevoker = Callable[[int, int, str | None], Awaitable[ProxyAccess]]
StateClearer = Callable[[int], Awaitable[None]]
logger = logging.getLogger(__name__)

UNBLOCK_ACCESS_MAY_EXIST_STATUSES = {
    VpnKeyStatus.ACTIVE,
    VpnKeyStatus.SUSPENDED,
    VpnKeyStatus.PENDING_APPLY,
    VpnKeyStatus.APPLY_FAILED,
    VpnKeyStatus.PENDING_REVOKE,
    VpnKeyStatus.PENDING_DELETE,
    VpnKeyStatus.DELETE_FAILED,
}
BLOCK_REVOKE_ERROR_ACTIONS = {"user_blocked_with_revoke_errors", "user_block_failed"}
BLOCK_REVOKE_LOOKUP_ACTIONS = BLOCK_REVOKE_ERROR_ACTIONS | {"user_blocked"}


class UserService:
    def __init__(
        self,
        *,
        users: UserRepository,
        settings: Settings,
        clock: ClockProvider,
        audit: AuditService,
        user_locks: UserLockManager | None = None,
    ) -> None:
        self.users = users
        self.settings = settings
        self.clock = clock
        self.audit = audit
        self.user_locks = user_locks or UserLockManager()
        self._vpn_keys: VpnKeyRepository | None = None
        self._key_revokers: dict[VpnKeyType, KeyRevoker] = {}
        self._proxy_accesses: ProxyAccessRepository | None = None
        self._proxy_revokers: dict[ProxyAccessType, ProxyRevoker] = {}
        self._state_clearer: StateClearer | None = None

    def attach_key_management(self, vpn_keys: VpnKeyRepository, revokers: dict[VpnKeyType, KeyRevoker]) -> None:
        """Wire in the VPN key repository and per-type revokers."""
        self._vpn_keys = vpn_keys
        self._key_revokers = dict(revokers)

    def attach_proxy_access_management(
        self,
        proxy_accesses: ProxyAccessRepository,
        revokers: dict[ProxyAccessType, ProxyRevoker],
    ) -> None:
        """Wire in the proxy access repository and per-type revokers."""
        self._proxy_accesses = proxy_accesses
        self._proxy_revokers = dict(revokers)

    def attach_state_clearer(self, clearer: StateClearer) -> None:
        """Wire in the callback used to clear a user's FSM state."""
        self._state_clearer = clearer

    async def bootstrap_admins(self) -> None:
        """Create placeholder records for all configured admin IDs."""
        await self.users.create_admin_placeholders(self.settings.admin_ids, self.clock.now())

    async def clear_user_state(self, telegram_user_id: int) -> None:
        """Clear the user's FSM state, ignoring failures."""
        if self._state_clearer is None:
            return
        try:
            await self._state_clearer(telegram_user_id)
        except Exception:
            logger.warning("Не удалось очистить FSM-состояние пользователя %s", telegram_user_id, exc_info=True)

    async def ensure_user(self, profile: TelegramUserProfile) -> User:
        """Create or update the user record from a Telegram profile and return it."""
        existing = await self.users.get_by_id(profile.telegram_user_id)
        if profile.telegram_user_id in self.settings.admin_ids:
            role = UserRole.SUPERADMIN
        elif existing is None:
            role = UserRole.PENDING_USER
        else:
            role = existing.role
        user = await self.users.upsert_profile(profile, role, self.clock.now())
        if profile.telegram_user_id in self.settings.admin_ids and user.role != UserRole.SUPERADMIN:
            await self.users.set_role(profile.telegram_user_id, UserRole.SUPERADMIN, self.clock.now(), blocked_at=None)
            user = await self.get_user(profile.telegram_user_id)
        return user

    async def get_user(self, telegram_user_id: int) -> User:
        """Return the user by Telegram ID or raise NotFound."""
        user = await self.users.get_by_id(telegram_user_id)
        if user is None:
            raise NotFound("Пользователь не найден", key="err_user_not_found")
        return user

    async def set_language(self, actor_user_id: int, language: str | None) -> User:
        """Set the actor's own language override (None follows the global default)."""
        await self.require_approved_or_admin(actor_user_id)
        if language is not None and language not in {"ru", "en"}:
            raise InvalidOperation("Неподдерживаемый язык", key="err_language_unsupported")
        await self.users.set_language(actor_user_id, language, self.clock.now())
        return await self.get_user(actor_user_id)

    async def set_expiry_notifications(self, actor_user_id: int, enabled: bool) -> User:
        """Toggle the actor's own expiry-reminder opt-out."""
        await self.require_approved_or_admin(actor_user_id)
        await self.users.set_expiry_notifications_enabled(actor_user_id, enabled, self.clock.now())
        return await self.get_user(actor_user_id)

    async def require_superadmin(self, actor_user_id: int) -> User:
        """Return the actor only if they are a superadmin, else raise AccessDenied."""
        user = await self.get_user(actor_user_id)
        if user.role != UserRole.SUPERADMIN:
            raise AccessDenied("Недостаточно прав", key="err_insufficient_rights")
        return user

    async def require_moderator_or_admin(self, actor_user_id: int) -> User:
        """Return the actor only if they are a moderator or superadmin."""
        user = await self.get_user(actor_user_id)
        if user.role in {UserRole.SUPERADMIN, UserRole.MODERATOR}:
            return user
        raise AccessDenied("Недостаточно прав", key="err_insufficient_rights")

    async def require_approved_or_admin(self, actor_user_id: int) -> User:
        """Return the actor only if they are approved, a moderator, or a superadmin."""
        user = await self.get_user(actor_user_id)
        if user.role in {UserRole.SUPERADMIN, UserRole.MODERATOR}:
            return user
        if is_blocked_user(user):
            raise AccessDenied("Доступ заблокирован", key="err_access_blocked")
        if user.role != UserRole.APPROVED_USER:
            raise AccessDenied("Доступ не одобрен", key="access_not_approved")
        return user

    async def can_manage_owner(self, actor_user_id: int, owner_user_id: int) -> bool:
        """Return whether the actor may manage resources owned by the given user."""
        user = await self.get_user(actor_user_id)
        return user.role == UserRole.SUPERADMIN or actor_user_id == owner_user_id

    async def set_role(self, actor_user_id: int, target_user_id: int, role: UserRole) -> None:
        """Change a target user's role, enforcing superadmin protections."""
        await self.require_superadmin(actor_user_id)
        if role == UserRole.BLOCKED_USER:
            # Blocking must go through block_user() so that the user's keys and
            # proxy accesses are revoked on the backend. set_role() only flips
            # the DB role and would otherwise leave live access dangling.
            raise InvalidOperation("Для блокировки используйте block_user, чтобы отозвать доступ", key="err_role_use_block")
        if target_user_id in self.settings.admin_ids and role != UserRole.SUPERADMIN:
            raise InvalidOperation("Нельзя изменить роль superadmin из ADMIN_IDS", key="err_superadmin_role_env")
        current = await self.get_user(target_user_id)
        if current.role == UserRole.SUPERADMIN and role != UserRole.SUPERADMIN:
            raise InvalidOperation("Нельзя изменить роль superadmin", key="err_superadmin_role")
        # role is never BLOCKED_USER here (guarded above), so the role change
        # always clears any prior block.
        action = "user_unblocked" if role == UserRole.APPROVED_USER and is_blocked_user(current) else "user_role_changed"
        async with self.users.db.transaction():
            await self.users.set_role(target_user_id, role, self.clock.now(), blocked_at=None)
            await self.audit.write(
                actor_user_id=actor_user_id,
                action=action,
                entity_type=AuditEntityType.USER,
                entity_id=target_user_id,
                details={"role": role.value},
            )
        if role in {UserRole.APPROVED_USER, UserRole.PENDING_USER}:
            await self.clear_user_state(target_user_id)

    async def approve_access_request_user(
        self,
        actor_user_id: int,
        target_user_id: int,
        *,
        requested_at: str,
    ) -> tuple[User, bool, bool]:
        """Approve a user's access request and return the user with status flags."""
        await self.require_moderator_or_admin(actor_user_id)
        current = await self.get_user(target_user_id)
        if target_user_id in self.settings.admin_ids or current.role == UserRole.SUPERADMIN:
            return current, False, False
        repeat_after_block = is_blocked_user(current)
        if repeat_after_block and not self._request_is_after_block(current.blocked_at, requested_at):
            raise InvalidOperation("Пользователь заблокирован. Сначала разблокируйте пользователя.", key="err_user_blocked_unblock_first")
        if current.role == UserRole.APPROVED_USER and not repeat_after_block:
            return current, False, False
        # A request filed by a moderator (older builds let /start do that) closes
        # without a role change: approving must not demote them to APPROVED_USER.
        if current.role == UserRole.MODERATOR:
            return current, False, False
        if current.role not in {UserRole.PENDING_USER, UserRole.APPROVED_USER, UserRole.BLOCKED_USER}:
            raise InvalidOperation("Нельзя одобрить пользователя в текущей роли", key="err_approve_wrong_role")
        await self.users.set_role(target_user_id, UserRole.APPROVED_USER, self.clock.now(), blocked_at=None)
        await self.clear_user_state(target_user_id)
        return await self.get_user(target_user_id), True, repeat_after_block

    async def reject_access_request_user(self, actor_user_id: int, target_user_id: int) -> tuple[User | None, bool]:
        """Reject a user's pending access request."""
        await self.require_moderator_or_admin(actor_user_id)
        user = await self.users.get_by_id(target_user_id)
        if user is None:
            return None, False
        if user.role in {UserRole.SUPERADMIN, UserRole.MODERATOR, UserRole.APPROVED_USER} or is_blocked_user(user):
            return user, False
        if user.role != UserRole.PENDING_USER:
            raise InvalidOperation("Нельзя отклонить пользователя в текущей роли", key="err_reject_wrong_role")
        return user, False

    async def block_user(
        self,
        actor_user_id: int,
        target_user_id: int,
        revoke_active_keys: bool = True,
    ) -> BlockUserResult:
        """Block a user and optionally revoke their active keys and proxy accesses."""
        actor = await self.require_moderator_or_admin(actor_user_id)
        async with self.user_locks.lock(target_user_id):
            await self._require_may_block(actor, target_user_id)
            now = self.clock.now()
            await self.users.set_role(target_user_id, UserRole.BLOCKED_USER, now, blocked_at=now)
            await self._write_audit_best_effort(
                actor_user_id=actor_user_id,
                action="user_blocked",
                entity_type=AuditEntityType.USER,
                entity_id=target_user_id,
                details={
                    "revoke_active_keys": revoke_active_keys,
                    "bot_access_blocked": True,
                    "revoke_pending": revoke_active_keys,
                },
            )
            await self.clear_user_state(target_user_id)
            return await self._revoke_access_of(actor_user_id, target_user_id, revoke_active_keys)

    async def finish_block(self, actor_user_id: int, target_user_id: int) -> BlockUserResult:
        """«🔁 Снять оставшийся доступ»: revoke what a block could not (its backend was in trouble).
        The rights of a block; refused for a user who is not blocked."""
        actor = await self.require_moderator_or_admin(actor_user_id)
        async with self.user_locks.lock(target_user_id):
            if not is_blocked_user(await self._require_may_block(actor, target_user_id)):
                raise InvalidOperation("the user is not blocked", key="err_finish_block_not_blocked")
            return await self._revoke_access_of(actor_user_id, target_user_id, True)

    async def _require_may_block(self, actor: User, target_user_id: int) -> User:
        if target_user_id in self.settings.admin_ids:
            raise InvalidOperation("Нельзя заблокировать superadmin из ADMIN_IDS", key="err_superadmin_block_env")
        target = await self.get_user(target_user_id)
        if target.role == UserRole.SUPERADMIN:
            raise InvalidOperation("Нельзя заблокировать superadmin", key="err_superadmin_block")
        if actor.role == UserRole.MODERATOR and target.role == UserRole.MODERATOR:
            raise AccessDenied("Модератор не может заблокировать другого модератора", key="err_moderator_blocks_moderator")
        return target

    async def require_may_pause(self, actor_user_id: int, target_user_id: int) -> User:
        """The target, when the actor may stop and return their access (services/access_state.py): a
        superadmin anybody's, a moderator that of the people who are not staff."""
        actor = await self.require_moderator_or_admin(actor_user_id)
        target = await self.get_user(target_user_id)
        staff = target.role in {UserRole.SUPERADMIN, UserRole.MODERATOR} or target_user_id in self.settings.admin_ids
        if staff and actor.role != UserRole.SUPERADMIN:
            raise AccessDenied("Модератор не может приостановить доступ сотрудника", key="err_moderator_pauses_staff")
        return target

    async def _revoke_access_of(self, actor_user_id: int, target_user_id: int, revoke_active_keys: bool) -> BlockUserResult:
        """Revoke every key and proxy access of a user who is blocked by now, and record how it went."""
        revoked_key_ids: list[int] = []
        revoked_proxy_ids: list[int] = []
        errors: list[KeyOperationError] = []
        proxy_wired = self._proxy_accesses is not None and bool(self._proxy_revokers)
        if revoke_active_keys:
            if self._vpn_keys is None or not self._key_revokers:
                errors.append(KeyOperationError(0, VpnKeyType.XRAY, "Сервисы отзыва ключей не подключены"))
            else:
                await self._revoke_all_access_keys(actor_user_id, target_user_id, revoked_key_ids, errors)
            if proxy_wired:
                await self._revoke_all_proxy_accesses(actor_user_id, target_user_id, revoked_proxy_ids, errors)

        # Report VPN and proxy completeness independently, keyed off the error's
        # backend family, so a proxy-only failure does not flag VPN as incomplete
        # and vice versa. Proxy revocation counts as complete only when it was
        # actually wired/attempted — otherwise residual proxy access may remain.
        proxy_error_types = {ProxyAccessType.SOCKS5, ProxyAccessType.MTPROTO}
        proxy_errors = [item for item in errors if item.key_type in proxy_error_types]
        vpn_errors = [item for item in errors if item.key_type not in proxy_error_types]
        proxy_attempted = revoke_active_keys and proxy_wired

        await self._write_audit_best_effort(
            actor_user_id=actor_user_id,
            action="user_blocked_with_revoke_errors" if errors else "user_blocked",
            entity_type=AuditEntityType.USER,
            entity_id=target_user_id,
            details={
                "revoke_active_keys": revoke_active_keys,
                "revoked_key_ids": revoked_key_ids,
                "revoked_proxy_ids": revoked_proxy_ids,
                "error_count": len(errors),
                "errors": [{"key_id": item.key_id, "key_type": item.key_type.value, "error": item.error} for item in errors],
                "bot_access_blocked": True,
                "vpn_revoke_complete": not vpn_errors,
                "proxy_revoke_complete": proxy_attempted and not proxy_errors,
            },
        )
        user = await self.get_user(target_user_id)
        return BlockUserResult(
            user=user,
            revoked_key_ids=tuple(revoked_key_ids),
            errors=tuple(errors),
            revoked_proxy_ids=tuple(revoked_proxy_ids),
        )

    async def _revoke_all_access_keys(
        self,
        actor_user_id: int,
        target_user_id: int,
        revoked_key_ids: list[int],
        errors: list[KeyOperationError],
    ) -> None:
        if self._vpn_keys is None:
            errors.append(KeyOperationError(0, VpnKeyType.XRAY, "Сервисы отзыва ключей не подключены"))
            return
        statuses = {
            VpnKeyStatus.ACTIVE,
            # A pause ends by itself: left alone, the key would be back.
            VpnKeyStatus.SUSPENDED,
            VpnKeyStatus.PENDING_APPLY,
            VpnKeyStatus.APPLY_FAILED,
            VpnKeyStatus.PENDING_REVOKE,
            VpnKeyStatus.PENDING_DELETE,
            VpnKeyStatus.DELETE_FAILED,
        }
        succeeded_ids: set[int] = set()
        failed_ids: set[int] = set()
        while True:
            keys = await self._vpn_keys.list_by_owner_statuses(target_user_id, statuses, limit=500)
            if not keys:
                return
            # Attempt every key that has not yet been tried this run. A single
            # backend failure must NOT abort revocation of the remaining keys —
            # otherwise a user stays blocked at the bot level with live VPN keys.
            pending = [key for key in keys if key.id not in succeeded_ids and key.id not in failed_ids]
            if not pending:
                # Remaining keys were all attempted but still surface in the
                # active-status list. Report keys we revoked yet remain active as
                # stuck; failed keys were already reported once.
                for key in keys:
                    if key.id in succeeded_ids:
                        errors.append(KeyOperationError(key.id, key.key_type, "Ключ застрял в активном статусе после отзыва (stuck in re-list)"))
                return
            for key in pending:
                revoker = self._key_revokers.get(key.key_type)
                if revoker is None:
                    failed_ids.add(key.id)
                    errors.append(KeyOperationError(key.id, key.key_type, "Нет сервиса для отзыва ключа"))
                    continue
                try:
                    await revoker(actor_user_id, key.id)
                    revoked_key_ids.append(key.id)
                    succeeded_ids.add(key.id)
                except Exception as exc:
                    failed_ids.add(key.id)
                    errors.append(KeyOperationError(key.id, key.key_type, str(exc)))

    async def _revoke_all_proxy_accesses(
        self,
        actor_user_id: int,
        target_user_id: int,
        revoked_proxy_ids: list[int],
        errors: list[KeyOperationError],
    ) -> None:
        if self._proxy_accesses is None:
            return
        statuses = {
            ProxyAccessStatus.ACTIVE,
            ProxyAccessStatus.SUSPENDED,
            ProxyAccessStatus.PENDING_APPLY,
            ProxyAccessStatus.APPLY_FAILED,
            ProxyAccessStatus.PENDING_REVOKE,
            ProxyAccessStatus.REVOKE_FAILED,
            ProxyAccessStatus.PENDING_DELETE,
            ProxyAccessStatus.DELETE_FAILED,
        }
        succeeded_ids: set[int] = set()
        failed_ids: set[int] = set()
        while True:
            accesses = await self._proxy_accesses.list_by_owner_statuses(target_user_id, statuses, limit=500)
            if not accesses:
                return
            pending = [access for access in accesses if access.id not in succeeded_ids and access.id not in failed_ids]
            if not pending:
                for access in accesses:
                    if access.id in succeeded_ids:
                        errors.append(KeyOperationError(access.id, access.access_type, "Прокси-доступ застрял в активном статусе после отзыва (stuck in re-list)"))
                return
            for access in pending:
                revoker = self._proxy_revokers.get(access.access_type)
                if revoker is None:
                    failed_ids.add(access.id)
                    errors.append(KeyOperationError(access.id, access.access_type, "Нет сервиса для отзыва прокси-доступа"))
                    continue
                try:
                    await revoker(actor_user_id, access.id, "hard_block")
                    revoked_proxy_ids.append(access.id)
                    succeeded_ids.add(access.id)
                except Exception as exc:
                    failed_ids.add(access.id)
                    errors.append(KeyOperationError(access.id, access.access_type, str(exc)))

    async def unblock_user(self, actor_user_id: int, target_user_id: int) -> User:
        """Unblock a user by restoring their approved role."""
        await self.require_moderator_or_admin(actor_user_id)
        if target_user_id in self.settings.admin_ids:
            raise InvalidOperation("Нельзя изменить роль superadmin из ADMIN_IDS", key="err_superadmin_role_env")
        target = await self.get_user(target_user_id)
        if target.role == UserRole.SUPERADMIN:
            raise InvalidOperation("Нельзя изменить роль superadmin", key="err_superadmin_role")
        async with self.users.db.transaction():
            # Unblocking restores APPROVED_USER, so on anyone not blocked it would
            # demote a moderator (a moderator could do it to another) or approve a
            # pending user. Checked inside the write transaction, not only by the
            # handler's earlier look.
            if not is_blocked_user(await self.get_user(target_user_id)):
                raise InvalidOperation("Пользователь не заблокирован", key="user_already_unblocked")
            await self.users.set_role(target_user_id, UserRole.APPROVED_USER, self.clock.now(), blocked_at=None)
            await self.audit.write(
                actor_user_id=actor_user_id,
                action="user_unblocked",
                entity_type=AuditEntityType.USER,
                entity_id=target_user_id,
                details={"role": UserRole.APPROVED_USER.value},
            )
        await self.clear_user_state(target_user_id)
        return await self.get_user(target_user_id)

    async def inspect_unblock_risk(self, actor_user_id: int, target_user_id: int) -> UnblockUserWarning:
        """Assess whether unblocking a user may leave residual access and return a warning."""
        await self.require_moderator_or_admin(actor_user_id)
        if target_user_id in self.settings.admin_ids:
            raise InvalidOperation("Нельзя изменить роль superadmin из ADMIN_IDS", key="err_superadmin_role_env")
        target = await self.get_user(target_user_id)
        if target.role == UserRole.SUPERADMIN:
            raise InvalidOperation("Нельзя изменить роль superadmin", key="err_superadmin_role")

        active_or_problem_key_count = 0
        if self._vpn_keys is not None:
            active_or_problem_key_count = await self._vpn_keys.count_by_owner_statuses(
                target_user_id,
                UNBLOCK_ACCESS_MAY_EXIST_STATUSES,
            )
        inactive_static_mtproto_count = 0
        if self._proxy_accesses is not None:
            proxy_accesses = await self._proxy_accesses.list_by_owner_statuses(
                target_user_id,
                {
                    ProxyAccessStatus.ACTIVE,
                    ProxyAccessStatus.SUSPENDED,
                    ProxyAccessStatus.PENDING_APPLY,
                    ProxyAccessStatus.APPLY_FAILED,
                    ProxyAccessStatus.PENDING_REVOKE,
                    ProxyAccessStatus.REVOKE_FAILED,
                    ProxyAccessStatus.PENDING_DELETE,
                    ProxyAccessStatus.DELETE_FAILED,
                    # INACTIVE is produced only by static-MTProto deactivation, where
                    # the shared MTPROTO_SECRET keeps working until it is rotated — a
                    # residual-access signal the admin must see before unblocking.
                    ProxyAccessStatus.INACTIVE,
                },
                limit=500,
            )
            active_or_problem_key_count += len(proxy_accesses)
            inactive_static_mtproto_count = sum(
                1
                for access in proxy_accesses
                if access.status == ProxyAccessStatus.INACTIVE and access.access_type == ProxyAccessType.MTPROTO
            )
        previous_revoke_error_count, last_block_error_at = await self._last_block_revoke_error(target_user_id)

        # Shown on the unblock confirmation, so rendered in the actor's locale.
        reasons: list[str] = []
        if previous_revoke_error_count:
            reasons.append(t("unblock_reason_revoke_errors", count=previous_revoke_error_count))
        if active_or_problem_key_count:
            reasons.append(t("unblock_reason_live_access", count=active_or_problem_key_count))
        if inactive_static_mtproto_count:
            reasons.append(t("unblock_reason_static_mtproto", count=inactive_static_mtproto_count))
        return UnblockUserWarning(
            user=target,
            has_warning=bool(reasons),
            active_or_problem_key_count=active_or_problem_key_count,
            previous_revoke_error_count=previous_revoke_error_count,
            last_block_error_at=last_block_error_at,
            reasons=tuple(reasons),
            can_finish_block=previous_revoke_error_count > 0 or active_or_problem_key_count > inactive_static_mtproto_count,
        )

    async def count_users(self, actor_user_id: int) -> int:
        """Return the total number of registered users."""
        await self.require_moderator_or_admin(actor_user_id)
        return await self.users.count_users()

    async def list_users(self, actor_user_id: int, limit: int = 20, offset: int = 0) -> list[User]:
        """Return a paginated list of users."""
        await self.require_moderator_or_admin(actor_user_id)
        return await self.users.list_users(limit=limit, offset=offset)

    async def search_users(self, actor_user_id: int, query: str, limit: int = 10) -> list[User]:
        """Find users by Telegram id or username for the admin «🔎 Найти»."""
        await self.require_moderator_or_admin(actor_user_id)
        return await self.users.search_users(query, limit=limit)

    async def count_keys_for_users(self, actor_user_id: int, user_ids: list[int]) -> dict[int, int]:
        """Return the key count per user for the given user IDs."""
        await self.require_moderator_or_admin(actor_user_id)
        if self._vpn_keys is None:
            return {}
        return await self._vpn_keys.count_by_owners(user_ids)

    async def _last_block_revoke_error(self, target_user_id: int) -> tuple[int, str | None]:
        # Use the unchecked internal reader: this is a trusted server-side lookup
        # (no interactive actor), distinct from the access-gated public method.
        reader = getattr(self.audit, "recent_for_entity_internal", None)
        if reader is None:
            return 0, None
        items = await reader(
            entity_type=AuditEntityType.USER,
            entity_id=target_user_id,
            actions=BLOCK_REVOKE_LOOKUP_ACTIONS,
            limit=5,
        )
        for item in items:
            action = str(item.get("action") or "")
            details = item.get("details")
            details_dict = details if isinstance(details, dict) else {}
            error_count = self._positive_int(details_dict.get("error_count"))
            if action in BLOCK_REVOKE_ERROR_ACTIONS or error_count > 0:
                return max(error_count, 1), str(item.get("created_at") or "") or None
            if "error_count" in details_dict:
                break  # a block, or the rest of one, that went through since: the older errors are over
        return 0, None

    def _positive_int(self, value: object) -> int:
        try:
            result = int(value) if value is not None else 0  # type: ignore[call-overload]
        except (TypeError, ValueError):
            return 0
        return max(result, 0)

    def _request_is_after_block(self, blocked_at: str | None, requested_at: str) -> bool:
        if not blocked_at:
            return False
        try:
            blocked = datetime.fromisoformat(blocked_at)
            requested = datetime.fromisoformat(requested_at)
        except ValueError:
            return False
        # Normalise to aware UTC so a naive/aware mismatch (e.g. legacy data)
        # cannot raise TypeError when the two datetimes are compared.
        if blocked.tzinfo is None:
            blocked = blocked.replace(tzinfo=timezone.utc)
        if requested.tzinfo is None:
            requested = requested.replace(tzinfo=timezone.utc)
        return requested > blocked

    async def _write_audit_best_effort(
        self,
        *,
        actor_user_id: int | None,
        action: str,
        entity_type: AuditEntityType,
        entity_id: str | int | None,
        details: dict[str, object] | None = None,
    ) -> None:
        writer = getattr(self.audit, "write_best_effort", None)
        if writer is not None:
            await writer(
                actor_user_id=actor_user_id,
                action=action,
                entity_type=entity_type,
                entity_id=entity_id,
                details=details,
            )
            return
        try:
            await self.audit.write(
                actor_user_id=actor_user_id,
                action=action,
                entity_type=entity_type,
                entity_id=entity_id,
                details=details,
            )
        except Exception:
            logger.warning("Audit write failed after user operation: action=%s entity_id=%s", action, entity_id, exc_info=True)
