
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Protocol

from db.database import Database
from models.enums import (
    AuditEntityType,
    ProxyAccessStatus,
    ProxyAccessType,
    VpnKeyStatus,
    VpnKeyType,
)
from repositories.protocol_modules import ProtocolModule, ProtocolModulesRepository
from repositories.proxy_accesses import ProxyAccessRepository
from repositories.vpn_keys import VpnKeyRepository
from services.errors import InvalidOperation
from services.ufw import UfwApplier, UfwApplyResult
from utils.stages import OnStage, nobody

logger = logging.getLogger(__name__)

_VPN_KEY_TYPES = {"xray", "awg", "hysteria2"}
_PROXY_TYPES = {"socks5", "mtproto"}

# Purger contracts: each removes the backend artefact (Xray client / AWG peer /
# Dante user / MTProto secret) AND deletes the DB row (hard delete for VPN keys,
# mark_deleted soft delete for proxy accesses). On backend failure
# they raise and leave the row in a *_FAILED state, so disabling never silently
# orphans live access.
KeyPurger = Callable[[int, int], Awaitable[object]]
ProxyPurger = Callable[[int, int, str | None], Awaitable[object]]


class _UninstalledView(Protocol):
    def is_uninstalled(self, name: str) -> bool: ...


class ProtocolModulesService:
    def __init__(self, repo: ProtocolModulesRepository, db: Database) -> None:
        self._repo = repo
        self._db = db
        self._users: object | None = None
        self._audit: object | None = None
        self._vpn_keys_repo: VpnKeyRepository | None = None
        self._proxy_accesses_repo: ProxyAccessRepository | None = None
        self._key_purgers: dict[VpnKeyType, KeyPurger] = {}
        self._proxy_purgers: dict[ProxyAccessType, ProxyPurger] = {}
        # services.protocol_uninstall.UninstallRegistry: a protocol removed from
        # the host is off whatever the database says, and cannot be switched on.
        self._uninstalled: _UninstalledView | None = None
        # services.ufw.UfwApplier: switching a protocol on re-runs vpn-bot-ufw-apply
        # (docs/host-state.md#the-firewall-ufw). None in test doubles: no firewall.
        self._firewall: UfwApplier | None = None

    def attach_uninstall_registry(self, registry: _UninstalledView) -> None:
        self._uninstalled = registry

    def attach_firewall(self, firewall: UfwApplier) -> None:
        self._firewall = firewall

    def is_uninstalled(self, name: str) -> bool:
        return self._uninstalled is not None and self._uninstalled.is_uninstalled(name)

    def attach_purge_handlers(
        self,
        *,
        users: object,
        audit: object,
        vpn_keys: VpnKeyRepository,
        proxy_accesses: ProxyAccessRepository,
        key_purgers: dict[VpnKeyType, KeyPurger],
        proxy_purgers: dict[ProxyAccessType, ProxyPurger],
    ) -> None:
        """Wire in RBAC, audit, repositories and per-protocol purgers.

        Called after the protocol services exist (they are constructed later than
        this service), mirroring UserService.attach_key_management.
        """
        self._users = users
        self._audit = audit
        self._vpn_keys_repo = vpn_keys
        self._proxy_accesses_repo = proxy_accesses
        self._key_purgers = dict(key_purgers)
        self._proxy_purgers = dict(proxy_purgers)

    async def get_all(self) -> list[ProtocolModule]:
        return await self._repo.get_all()

    async def is_enabled(self, name: str) -> bool:
        if self.is_uninstalled(name):
            return False
        return await self._repo.is_enabled(name)

    async def disable_protocol(self, name: str, actor_id: int, *, on_stage: OnStage = nobody) -> tuple[int, int]:
        """Disable a protocol: mark the module disabled, then revoke all backend
        access and delete the DB rows.

        The module goes off FIRST, so no key or access is created while the purge
        runs (the create paths check the module): one made after the ids were
        collected would outlive the disable, live on a backend an uninstall then
        removes. The purge's wiring is checked before anything changes.

        Returns ``(deleted, failed)``: records fully purged, and records whose
        purge raised. Failed records stay in the DB (usually in a *_FAILED state,
        so they are not orphaned) and may still have live access; they are
        reported via audit and logged with a traceback. *on_stage*: ``purge``, the records
        counted.
        """
        await self._require_superadmin(actor_id)
        now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        deleted = 0
        failed = 0
        if name in _VPN_KEY_TYPES:
            self._key_purge_wiring(name)
        elif name in _PROXY_TYPES:
            self._proxy_purge_wiring(name)
        await self._repo.set_enabled(name, enabled=False, disabled_by=actor_id, disabled_at=now)
        if name in _VPN_KEY_TYPES:
            deleted, failed = await self._purge_vpn_keys(name, actor_id, on_stage)
        elif name in _PROXY_TYPES:
            deleted, failed = await self._purge_proxy_accesses(name, actor_id, on_stage)
        await self._write_audit(
            actor_id,
            "protocol_disabled",
            {"protocol": name, "deleted": deleted, "failed": failed},
        )
        logger.info(
            "Protocol %s disabled by user %d; %d records purged, %d failed",
            name, actor_id, deleted, failed,
        )
        return deleted, failed

    async def enable_protocol(self, name: str, actor_id: int) -> UfwApplyResult | None:
        """Switch a protocol on, then converge the firewall on the set (vpn-bot-ufw-apply
        apply). Returns its result — None when no firewall is wired. A failing apply does
        not undo the switch: the next deploy converges the firewall anyway."""
        await self._require_superadmin(actor_id)
        if self.is_uninstalled(name):
            raise InvalidOperation(
                "Протокол удалён с сервера, нужна переустановка",
                key="module_enable_blocked_uninstalled",
            )
        await self._repo.set_enabled(name, enabled=True)
        await self._write_audit(actor_id, "protocol_enabled", {"protocol": name})
        logger.info("Protocol %s enabled by user %d", name, actor_id)
        if self._firewall is None:
            return None
        return await self._firewall.apply(f"enabling {name}")

    async def _require_superadmin(self, actor_id: int) -> None:
        users = self._users
        if users is None:
            # Fail closed: without the RBAC dependency wired we cannot verify the
            # actor, so refuse rather than silently authorising enable/disable.
            raise InvalidOperation("Protocol RBAC не подключён", key="err_protocol_rights_off")
        require = getattr(users, "require_superadmin", None)
        if require is not None:
            await require(actor_id)

    def _key_purge_wiring(self, name: str) -> tuple[KeyPurger, VpnKeyRepository]:
        purger = self._key_purgers.get(VpnKeyType(name))
        repo = self._vpn_keys_repo
        if repo is None or purger is None:
            raise InvalidOperation(
                "Очистка протокола не подключена: невозможно безопасно отозвать доступ на бэкенде.",
                key="err_protocol_cleanup_off",
            )
        return purger, repo

    def _proxy_purge_wiring(self, name: str) -> tuple[ProxyPurger, ProxyAccessRepository]:
        purger = self._proxy_purgers.get(ProxyAccessType(name))
        repo = self._proxy_accesses_repo
        if repo is None or purger is None:
            raise InvalidOperation(
                "Очистка протокола не подключена: невозможно безопасно отозвать доступ на бэкенде.",
                key="err_protocol_cleanup_off",
            )
        return purger, repo

    async def _purge_vpn_keys(self, name: str, actor_id: int, on_stage: OnStage) -> tuple[int, int]:
        key_type = VpnKeyType(name)
        purger, repo = self._key_purge_wiring(name)
        statuses: set[VpnKeyStatus] = set(VpnKeyStatus)
        statuses.discard(VpnKeyStatus.DELETED)
        # Collect ids up-front so deletions don't disturb keyset pagination.
        ids: list[int] = []
        after_id = 0
        while True:
            batch = await repo.list_by_type_statuses(key_type, statuses, limit=500, after_id=after_id)
            if not batch:
                break
            ids.extend(key.id for key in batch)
            after_id = batch[-1].id
        deleted = 0
        failed = 0
        for number, key_id in enumerate(ids):
            on_stage("purge", number, len(ids))
            try:
                await purger(actor_id, key_id)
                deleted += 1
            except Exception:
                failed += 1
                logger.warning(
                    "Protocol disable: failed to purge %s key id=%s (left for retry)",
                    name, key_id, exc_info=True,
                )
        return deleted, failed

    async def _purge_proxy_accesses(self, name: str, actor_id: int, on_stage: OnStage) -> tuple[int, int]:
        access_type = ProxyAccessType(name)
        purger, repo = self._proxy_purge_wiring(name)
        statuses: set[ProxyAccessStatus] = set(ProxyAccessStatus)
        statuses.discard(ProxyAccessStatus.DELETED)
        ids: list[int] = []
        after_id = 0
        while True:
            batch = await repo.list_by_type_statuses(access_type, statuses, limit=500, after_id=after_id)
            if not batch:
                break
            ids.extend(access.id for access in batch)
            after_id = batch[-1].id
        deleted = 0
        failed = 0
        for number, access_id in enumerate(ids):
            on_stage("purge", number, len(ids))
            try:
                await purger(actor_id, access_id, "protocol_disabled")
                deleted += 1
            except Exception:
                failed += 1
                logger.warning(
                    "Protocol disable: failed to purge %s access id=%s (left for retry)",
                    name, access_id, exc_info=True,
                )
        return deleted, failed

    async def _write_audit(self, actor_id: int, action: str, details: dict[str, object]) -> None:
        audit = self._audit
        if audit is None:
            return
        writer = getattr(audit, "write_best_effort", None) or getattr(audit, "write", None)
        if writer is None:
            return
        try:
            await writer(
                actor_user_id=actor_id,
                action=action,
                entity_type=AuditEntityType.SYSTEM,
                entity_id=None,
                details=details,
            )
        except Exception:
            logger.warning("Audit write failed for protocol action=%s", action, exc_info=True)
