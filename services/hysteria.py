
import asyncio
import logging
import secrets
from collections.abc import Collection

from adapters.clock import ClockProvider
from adapters.hysteria_stats import HysteriaStatsAdapter, HysteriaStatsUnavailable, label_of, new_auth_id
from adapters.id_generator import IdGenerator
from bot.formatters import (
    key_config_card,
    key_note_for_viewer,
    relay_label,
    relay_unavailable_config_text,
)
from config.settings import Settings
from i18n import t
from models.dto import TelegramUserProfile, VpnKey, VpnKeyCreateResult
from models.enums import AuditEntityType, UserRole, VpnKeyStatus, VpnKeyType
from repositories.vpn_keys import VpnKeyRepository
from services.access_state import AccessGate
from services.audit import AuditService
from services.client_nodes import hysteria2_node
from services.devices import DeviceService
from services.errors import AccessDenied, InvalidOperation, NotFound
from services.hysteria_sessions import HysteriaSessions
from services.key_naming import SingleNames
from services.key_types import KeyTypeCatalog, require_type_for_issue
from services.notes import normalize_note
from services.protocol_modules import ProtocolModulesService
from services.relay import RelayCatalog, RelayUnavailable, require_relay_for_issue, require_server_for_issue
from services.user_locks import UserLockManager
from services.users import UserService

logger = logging.getLogger(__name__)

# A Hysteria2 key whose access may still need revoking. There is no apply step
# (the hy2_auth endpoint reads the live DB), so in practice a key is ACTIVE
# almost immediately; PENDING_APPLY only exists in the tiny window of issue().
HYSTERIA2_REVOCABLE_STATUSES: set[VpnKeyStatus] = {
    VpnKeyStatus.ACTIVE,
    VpnKeyStatus.SUSPENDED,
    VpnKeyStatus.PENDING_APPLY,
    VpnKeyStatus.APPLY_FAILED,
}


class HysteriaService:
    """Issue/revoke Hysteria2 (apernet v2) keys with NO data-plane apply step.

    Hysteria authenticates each handshake against the hy2_auth endpoint, which
    live-reads vpn.db. So issuance is a pure DB write (flip a row to ACTIVE) and
    revocation is a pure DB write (flip it to REVOKED) — there is no config file
    to mutate and no service to restart. The vpn_key secret lives only in
    payload_json; public_payload_json never carries it.
    """

    # The single keys' name templates (key templates); None: today's names.
    single_names: SingleNames | None = None

    def __init__(
        self,
        *,
        vpn_keys: VpnKeyRepository,
        users: UserService,
        settings: Settings,
        clock: ClockProvider,
        ids: IdGenerator,
        audit: AuditService,
        modules: ProtocolModulesService,
        user_locks: UserLockManager | None = None,
        stats: HysteriaStatsAdapter | None = None,
        relays: RelayCatalog | None = None,
        types: KeyTypeCatalog | None = None,
    ) -> None:
        self.vpn_keys = vpn_keys
        # The admin's own key types (docs/key-types.md): on Hysteria2 one is a name only.
        self.types = types if types is not None else KeyTypeCatalog()
        # The relays a key's link may point at (see services.relay); empty by
        # default, which refuses every relay key and leaves direct keys unchanged.
        self.relays = relays if relays is not None else RelayCatalog()
        self.users = users
        self.settings = settings
        self.clock = clock
        self.ids = ids
        self.audit = audit
        self.modules = modules
        # Traffic Stats API client. None: it is not configured, and a live session survives
        # its key until the client reconnects.
        self.stats = stats
        # Ends the live sessions of a key that was revoked, deleted or given another secret,
        # in the background (main.py runs its loop).
        self.sessions = HysteriaSessions(stats=stats, vpn_keys=vpn_keys) if stats is not None else None
        self.user_locks: UserLockManager = (
            user_locks if user_locks is not None else getattr(users, "user_locks", UserLockManager())
        )
        self._lock = asyncio.Lock()
        # services/access_state.py: whether the person is stopped, asked before anything new is issued,
        # and the last traffic of a key that is taken away.
        self.access: AccessGate | None = None
        # services/devices.py: a single key takes a place of the person's device limit.
        self.devices: DeviceService | None = None

    async def create_key(self, actor_user_id: int, owner: TelegramUserProfile, note: str | None) -> VpnKeyCreateResult:
        """Create a new Hysteria2 key for the owner."""
        return await self.issue(actor_user_id, owner, note)

    async def issue(
        self,
        actor_user_id: int,
        owner: TelegramUserProfile,
        note: str | None,
        expires_at: str | None = None,
        allow_pending_owner: bool = False,
        relay: str | None = None,
        in_bundle: bool = False,
        own_type: str | None = None,
    ) -> VpnKeyCreateResult:
        """Generate a label + secret, persist the key as ACTIVE, and return its link.

        There is no apply phase: the hy2_auth endpoint reads the live DB, so a row
        flipped to ACTIVE is authenticatable on the very next handshake.

        *relay* (``None`` = direct key) only changes the host in the key's link.
        The row keeps key_type ``hysteria2`` and the ``hy2_*`` label, so hy2_auth
        authenticates it with exactly the same query as any other key. *in_bundle*: a
        subscription's key — the server's policy is asked about those. *own_type*: the code of
        the admin's own key type (services/key_types.py).
        """
        await self._ensure_module_enabled()
        self.settings.validate_hysteria2_ready()
        relay = require_relay_for_issue(self.relays.snapshot, relay)
        clean_note = normalize_note(note)

        async with self.user_locks.lock(owner.telegram_user_id):
            await self._ensure_can_create(actor_user_id, owner.telegram_user_id, allow_pending_owner=allow_pending_owner)
            if self.devices is not None and not in_bundle:
                await self.devices.require_place(owner.telegram_user_id)
            async with self._lock:
                await self._ensure_can_create(
                    actor_user_id, owner.telegram_user_id, allow_pending_owner=allow_pending_owner
                )
                await self._ensure_server_issues(actor_user_id, relay, "hysteria2", in_bundle=in_bundle, own_type=own_type)
                label = await self._generate_unique_label()
                # token_hex is deliberate: hex has no '+', '/', '=' or ':' so the
                # secret drops cleanly into the URI userinfo without escaping.
                secret = secrets.token_hex(24)
                payload: dict[str, object] = {"secret": secret, "email_label": label}
                # public_payload_json must never carry the secret (it is not redacted
                # in VpnKey.__repr__); the link is rebuilt on demand from settings.
                public_payload: dict[str, object] = {"email_label": label}
                key = await self.vpn_keys.create_pending(
                    owner_user_id=owner.telegram_user_id,
                    username=owner.username,
                    key_type=VpnKeyType.HYSTERIA2,
                    note=clean_note,
                    payload=payload,
                    public_payload=public_payload,
                    created_by=actor_user_id,
                    now=self.clock.now(),
                    email_label=label,
                    expires_at=expires_at,
                    relay=relay,
                    own_type=own_type,
                )
                # Flip straight to ACTIVE: mark_active transitions PENDING_APPLY ->
                # ACTIVE, so the status guard stays intact even though there is no
                # backend apply between the two writes.
                try:
                    await self.vpn_keys.mark_active(
                        key.id, self.clock.now(), payload=payload, public_payload=public_payload
                    )
                except Exception as exc:
                    # There is no backend artefact to unwind (the hy2_auth endpoint
                    # authenticates only ACTIVE rows, so a stuck PENDING_APPLY key is
                    # never usable). Best-effort mark it APPLY_FAILED so it does not
                    # linger as a dangling PENDING_APPLY row (Hysteria has no startup
                    # reconcile), then re-raise.
                    try:
                        await self.vpn_keys.set_status(key.id, VpnKeyStatus.APPLY_FAILED, self.clock.now())
                    except Exception:
                        logger.warning(
                            "Hysteria2 mark_active failed and could not mark key apply_failed key_id=%s",
                            key.id,
                            exc_info=True,
                        )
                    await self._write_audit_best_effort(
                        actor_user_id=actor_user_id,
                        action="hysteria2_apply_failed",
                        entity_id=key.id,
                        details={"owner_user_id": owner.telegram_user_id, "label": label, "error": str(exc)},
                    )
                    raise
                await self._write_audit_best_effort(
                    actor_user_id=actor_user_id,
                    action="hysteria2_key_created",
                    entity_id=key.id,
                    details={
                        "owner_user_id": owner.telegram_user_id,
                        "owner_username": owner.username,
                        "label": label,
                        "expires_at": expires_at,
                        **({"own_type": own_type} if own_type is not None else {}),
                    },
                )
                active_key = await self._get_key(key.id)
                # The key is live: a relay switched off since the row was written
                # must not turn this into an error, or a bundle would never get the
                # child back to own or roll back (see XrayService._created_config_text).
                try:
                    config_text = self._format_config(active_key, viewer_user_id=actor_user_id)
                except RelayUnavailable as exc:
                    config_text = relay_unavailable_config_text(
                        relay_label(t("config_card_title_hy2", id=active_key.id), active_key.relay), exc
                    )
                return VpnKeyCreateResult(key=active_key, config_text=config_text)

    async def settle(self) -> None:
        """Wait until a key that is being issued now, if any, is written: whatever starts after
        it sees the servers' policies as they are now (services/servers.py)."""
        async with self._lock:
            pass

    async def revoke(self, actor_user_id: int, key_id: int) -> VpnKey:
        """Revoke a Hysteria2 key by id, enforcing ownership (IDOR-safe).

        Semantics: flipping the row to REVOKED blocks every NEW handshake
        immediately (the endpoint matches only ACTIVE rows on its live read). The
        already-established sessions, every one of them, are ended in the background
        through the Traffic Stats API when it is configured
        (services/hysteria_sessions.py); without that API a live session survives
        until the client reconnects (the original no-data-plane behaviour).
        """
        async with self._lock:
            key = await self._get_key_for_manage(actor_user_id, key_id)
            if key.status in {VpnKeyStatus.REVOKED, VpnKeyStatus.DELETED}:
                return key
            if key.status not in HYSTERIA2_REVOCABLE_STATUSES:
                raise InvalidOperation("Отозвать можно только активный Hysteria2-ключ", key="err_revoke_active_hy2_only")
            await self.vpn_keys.mark_revoked(key_id, actor_user_id, self.clock.now())
            self._end_sessions()
            await self._count_leaving(key)
            await self._write_audit_best_effort(
                actor_user_id=actor_user_id,
                action="hysteria2_key_revoked",
                entity_id=key_id,
                details={"owner_user_id": key.owner_user_id, "label": key.email_label},
            )
            return await self._get_key(key_id)

    async def revoke_hysteria2_key_system(
        self,
        key_id: int,
        *,
        actor_user_id: int | None = None,
        action: str = "hysteria2_key_revoked",
    ) -> VpnKey:
        """Revoke without an interactive role check — for trusted callers.

        Used by the expiry job and the block-user flow, both of which authorise
        the operation themselves. When *actor_user_id* is given it is recorded as
        the revoker; otherwise the key's creator is recorded.
        """
        async with self._lock:
            key = await self._get_key(key_id)
            if key.key_type != VpnKeyType.HYSTERIA2:
                raise InvalidOperation("Это не Hysteria2-ключ", key="err_not_hy2_key")
            if key.status in {VpnKeyStatus.REVOKED, VpnKeyStatus.DELETED}:
                return key
            if key.status not in HYSTERIA2_REVOCABLE_STATUSES:
                raise InvalidOperation("Отозвать можно только активный Hysteria2-ключ", key="err_revoke_active_hy2_only")
            revoked_by = actor_user_id if actor_user_id is not None else key.created_by
            await self.vpn_keys.mark_revoked(key_id, revoked_by, self.clock.now())
            self._end_sessions()
            await self._count_leaving(key)
            await self._write_audit_best_effort(
                actor_user_id=actor_user_id,
                action=action,
                entity_id=key_id,
                details={"owner_user_id": key.owner_user_id, "expires_at": key.expires_at, "label": key.email_label},
            )
            return await self._get_key(key_id)

    async def close_suspended(self, key_ids: Collection[int]) -> dict[int, Exception]:
        """End the live sessions of the suspended keys of *key_ids* and note which have none left. What
        did not go through, by key id (services/access_state.py). A new handshake is refused already:
        hy2_auth takes active keys only. Without the Traffic Stats API a session lives until its client
        reconnects, as after a revoke.

        A kick ends one session of the key, at its next traffic, and one that nobody takes waits: it
        would cut the first connection after the return. So only a key that is online is kicked, and it
        counts as closed once it is not: the next pass looks again.

        Without the lock of the service, or a revoke would wait for the API. A key that is revoked meanwhile
        is not confirmed: only a suspended one is."""
        keys = await self.vpn_keys.list_suspended(VpnKeyType.HYSTERIA2, key_ids)
        live: list[str] = []
        if self.stats is not None and keys:
            labels = {key.email_label for key in keys}
            try:
                online = await self.stats.query_online_ids()
                live = sorted(auth_id for auth_id, count in online.items() if count and label_of(auth_id) in labels)
                await self.stats.kick(live)
            except HysteriaStatsUnavailable as exc:
                return {key.id: exc for key in keys}
        still = {label_of(auth_id) for auth_id in live}
        await self.vpn_keys.confirm_suspended([key.id for key in keys if key.email_label not in still], self.clock.now())
        return {}

    async def reopen(self, key_ids: Collection[int]) -> dict[int, Exception]:
        """Make the suspended keys of *key_ids* active again: hy2_auth reads the live database."""
        async with self._lock:
            keys = await self.vpn_keys.list_suspended(VpnKeyType.HYSTERIA2, key_ids)
            await self.vpn_keys.mark_resumed([key.id for key in keys], self.clock.now())
            return {}

    async def delete_hysteria2_key(self, actor_user_id: int, key_id: int) -> None:
        """Hard-delete a Hysteria2 key (used by the UI and by protocol-disable).

        There is no backend artefact to remove — dropping the DB row is what
        stops the endpoint from authenticating the secret — so this is the
        purger contract for the hysteria2 protocol module.
        """
        async with self._lock:
            key = await self._get_key_for_manage(actor_user_id, key_id)
            previous_status = key.status
            await self._count_leaving(key)
            await self.vpn_keys.hard_delete_with_stats(key_id, self.clock.now())
            self._end_sessions()
            await self._write_audit_best_effort(
                actor_user_id=actor_user_id,
                action="hysteria2_key_hard_deleted",
                entity_id=key_id,
                details={
                    "owner_user_id": key.owner_user_id,
                    "previous_status": previous_status.value,
                    "label": key.email_label,
                },
            )

    async def get_config(self, actor_user_id: int, key_id: int) -> str:
        """Return the formatted Hysteria2 link for an active key owned/managed by the actor."""
        async with self._lock:
            key = await self._get_key_for_manage(actor_user_id, key_id, allow_read=True)
            if key.status != VpnKeyStatus.ACTIVE:
                raise InvalidOperation("Конфигурация доступна только для активного ключа", key="err_config_active_only")
            await self._write_audit_best_effort(
                actor_user_id=actor_user_id,
                action="hysteria2_config_shown",
                entity_id=key_id,
                details={"owner_user_id": key.owner_user_id, "label": key.email_label},
            )
            return self._format_config(key, viewer_user_id=actor_user_id)

    async def list_user_keys(
        self,
        actor_user_id: int,
        owner_user_id: int | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> list[VpnKey]:
        """Return a paginated list of a user's Hysteria2 keys, enforcing ownership."""
        actor = await self.users.require_approved_or_admin(actor_user_id)
        target = owner_user_id or actor_user_id
        if actor.role != UserRole.SUPERADMIN and target != actor_user_id:
            raise AccessDenied("Нельзя смотреть чужие ключи", key="err_foreign_keys_view")
        return await self.vpn_keys.list_by_owner_and_type(target, VpnKeyType.HYSTERIA2, limit=limit, offset=offset)

    async def _ensure_module_enabled(self) -> None:
        if not self.settings.hysteria2_enabled:
            raise InvalidOperation("Hysteria2 сейчас отключён", key="err_hy2_disabled")
        if not await self.modules.is_enabled("hysteria2"):
            raise InvalidOperation("Hysteria2 сейчас отключён", key="err_hy2_disabled")

    async def _ensure_can_create(
        self, actor_user_id: int, owner_user_id: int, *, allow_pending_owner: bool = False
    ) -> None:
        actor = await self.users.require_approved_or_admin(actor_user_id)
        if actor.role != UserRole.SUPERADMIN and actor_user_id != owner_user_id:
            raise AccessDenied("Нельзя создавать ключи для другого пользователя", key="err_create_for_other")
        if allow_pending_owner:
            if actor.role != UserRole.SUPERADMIN:
                raise AccessDenied("Только администратор может выдавать ключи гостям", key="err_guest_admin_only")
            owner = await self.users.get_user(owner_user_id)
            from models.access import is_blocked_user

            if is_blocked_user(owner):
                raise AccessDenied("Нельзя выдать ключ заблокированному пользователю", key="err_issue_to_blocked")
        else:
            owner = await self.users.require_approved_or_admin(owner_user_id)
            if owner.role not in {UserRole.SUPERADMIN, UserRole.APPROVED_USER}:
                raise AccessDenied("Владелец ключа не имеет доступа", key="err_owner_no_access")
        if self.access is not None:
            await self.access.require_not_stopped(owner_user_id)

    async def _ensure_server_issues(
        self, actor_user_id: int, relay: str | None, member: str, *, in_bundle: bool, own_type: str | None = None,
    ) -> None:
        """The policy of the server (docs/servers.md) and the admin's own key type (docs/key-types.md),
        read under the lock the key is written under."""
        actor = await self.users.require_approved_or_admin(actor_user_id)
        admin = actor.role is not UserRole.APPROVED_USER
        require_server_for_issue(self.relays.snapshot, relay, member, admin=admin, in_bundle=in_bundle)
        require_type_for_issue(self.types.snapshot, own_type, member, admin=admin, in_bundle=in_bundle)

    async def _get_key_for_manage(self, actor_user_id: int, key_id: int, allow_read: bool = False) -> VpnKey:
        actor = await self.users.require_approved_or_admin(actor_user_id)
        key = await self._get_key(key_id)
        if key.key_type != VpnKeyType.HYSTERIA2:
            raise InvalidOperation("Это не Hysteria2-ключ", key="err_not_hy2_key")
        if actor.role != UserRole.SUPERADMIN and key.owner_user_id != actor_user_id:
            raise AccessDenied("Нельзя управлять чужим ключом", key="err_foreign_key_manage")
        return key

    async def _get_key(self, key_id: int) -> VpnKey:
        key = await self.vpn_keys.get_by_id(key_id)
        if key is None:
            raise NotFound("Ключ не найден", key="err_key_not_found")
        return key

    async def rotate_secret(self, key_id: int) -> VpnKey:
        """A new password for an active or a suspended Hysteria2 key («🚨 Компрометация»,
        docs/compromise.md): a pure DB write — hy2_auth reads the live database, so the old password
        stops at the next handshake, and a suspended key returns with the new one. The label stays; the
        auth id changes with the password, so the sessions that came in with the old one have no key any
        more and are ended, in the background."""
        async with self._lock:
            key = await self._get_key(key_id)
            if key.key_type != VpnKeyType.HYSTERIA2 or key.status not in {VpnKeyStatus.ACTIVE, VpnKeyStatus.SUSPENDED}:
                raise InvalidOperation("Hysteria2-ключ не активен", key="err_hy2_not_active")
            payload = {**key.payload, "secret": secrets.token_hex(24)}
            if key.email_label:
                payload["auth_id"] = new_auth_id(key.email_label)
            await self.vpn_keys.update_payload(key.id, payload, dict(key.public_payload), self.clock.now())
            self._end_sessions()
        await self._write_audit_best_effort(
            actor_user_id=None, action="hysteria2_secret_rotated", entity_id=key.id,
            details={"owner_user_id": key.owner_user_id, "label": key.email_label},
        )
        return await self._get_key(key.id)

    async def _count_leaving(self, key: VpnKey) -> None:
        if self.access is not None:
            await self.access.count_leaving(key)

    def _end_sessions(self) -> None:
        """The database has let a key or its secret go: the live sessions end in the background. Nothing
        here waits for the Traffic Stats API or fails with it."""
        if self.sessions is not None:
            self.sessions.changed()

    async def _generate_unique_label(self) -> str:
        for _ in range(5):
            label = self.ids.hysteria2_label()
            if await self.vpn_keys.find_by_email_label(label) is None:
                return label
        raise InvalidOperation("Не удалось сгенерировать уникальную метку для Hysteria2-ключа", key="err_hy2_no_unique_label")

    def connection_link(self, key: VpnKey) -> str:
        """Return the ``hysteria2://`` URI for ``key`` — the string the user connects with.

        The single place that derives a key's link, shared by the config screen
        (which wraps it in ``<code>``) and the QR renderer, so the code a user scans
        and the text they can copy are the same string by construction rather than
        by two call sites agreeing.
        """
        names = self.single_names
        name = names.name(key, self.settings, self.relays.snapshot) if names is not None else None
        return hysteria2_node(key, self.settings, self.relays.snapshot, name=name).link

    def _format_config(self, key: VpnKey, *, viewer_user_id: int | None = None) -> str:
        label = key.email_label or ""
        link = self.connection_link(key)
        visible_note = key_note_for_viewer(key, viewer_user_id) if viewer_user_id is not None else None
        title = relay_label(t("config_card_title_hy2", id=key.id), key.relay)
        return key_config_card(title, key, link, label=label, note=visible_note)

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
                entity_type=AuditEntityType.VPN_KEY,
                entity_id=entity_id,
                details=details,
            )
            return
        try:
            await self.audit.write(
                actor_user_id=actor_user_id,
                action=action,
                entity_type=AuditEntityType.VPN_KEY,
                entity_id=entity_id,
                details=details,
            )
        except Exception:
            logger.warning(
                "Audit write failed after Hysteria2 operation: action=%s entity_id=%s", action, entity_id, exc_info=True
            )
