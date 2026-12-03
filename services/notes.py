
import logging

from models.enums import AuditEntityType
from repositories.proxy_entries import ProxyRepository
from repositories.users import UserRepository
from repositories.vpn_keys import VpnKeyRepository
from services.audit import AuditService
from services.errors import AccessDenied, InvalidOperation, NotFound
from services.users import UserService


MAX_NOTE_LENGTH = 256
logger = logging.getLogger(__name__)


class NoteValidationError(InvalidOperation, ValueError):
    """A note the service refuses.

    An InvalidOperation with an i18n key, so the bot shows the reason (a bare
    ValueError is not a user-safe error and surfaced as «internal error»); still a
    ValueError for the callers that catch one.
    """


def normalize_note(note: str | None) -> str | None:
    """Trim and validate a note, returning None for empty values."""
    if note is None:
        return None
    value = note.strip()
    if value in {"", "-"}:
        return None
    if "\n" in value or "\r" in value:
        raise NoteValidationError("Заметка не должна содержать переводы строк", key="note_no_newlines")
    if len(value) > MAX_NOTE_LENGTH:
        raise NoteValidationError(
            f"Заметка не должна быть длиннее {MAX_NOTE_LENGTH} символов",
            key="note_too_long",
            params={"max": MAX_NOTE_LENGTH},
        )
    return value


class NotesService:
    def __init__(
        self,
        *,
        vpn_keys: VpnKeyRepository,
        proxies: ProxyRepository,
        users: UserService,
        users_repo: UserRepository,
        audit: AuditService,
    ) -> None:
        self.vpn_keys = vpn_keys
        self.proxies = proxies
        self.users = users
        self.users_repo = users_repo
        self.audit = audit

    async def update_key_note(self, actor_user_id: int, key_id: int, note: str | None) -> None:
        """Update the note on a VPN key owned by the requester."""
        # Authorize before touching the repository, mirroring update_user_note /
        # update_proxy_note. Checking existence first would let an unapproved caller
        # distinguish real key ids (NotFound) from ones they may not touch
        # (AccessDenied) — a key-id enumeration oracle.
        await self.users.require_approved_or_admin(actor_user_id)
        key = await self.vpn_keys.get_by_id(key_id)
        if key is None:
            raise NotFound("Ключ не найден", key="err_key_not_found")
        if key.owner_user_id != actor_user_id:
            raise AccessDenied("Можно менять заметку только своих ключей", key="err_note_own_only")
        clean_note = normalize_note(note)
        await self.vpn_keys.update_note(key_id, clean_note, self.users.clock.now())
        await self._write_audit_best_effort(
            actor_user_id=actor_user_id,
            action="note_updated",
            entity_type=AuditEntityType.VPN_KEY,
            entity_id=key_id,
            details={"key_type": key.key_type.value},
        )

    async def update_user_note(self, actor_user_id: int, target_user_id: int, note: str | None) -> None:
        """Update the admin note on a user; requires superadmin."""
        await self.users.require_superadmin(actor_user_id)
        user = await self.users_repo.get_by_id(target_user_id)
        if user is None:
            raise NotFound("Пользователь не найден", key="err_user_not_found")
        clean_note = normalize_note(note)
        await self.users_repo.update_note(target_user_id, clean_note, self.users.clock.now())
        await self._write_audit_best_effort(
            actor_user_id=actor_user_id,
            action="user_note_updated",
            entity_type=AuditEntityType.USER,
            entity_id=target_user_id,
            details={},
        )

    async def update_proxy_note(self, actor_user_id: int, proxy_id: int, note: str | None) -> None:
        """Update the note on a proxy entry; requires superadmin."""
        await self.users.require_superadmin(actor_user_id)
        proxy = await self.proxies.get_by_id(proxy_id)
        if proxy is None:
            raise NotFound("Прокси не найден", key="err_proxy_not_found")
        clean_note = normalize_note(note)
        await self.proxies.update_note(proxy_id, clean_note, self.users.clock.now())
        await self._write_audit_best_effort(
            actor_user_id=actor_user_id,
            action="proxy_note_updated",
            entity_type=AuditEntityType.PROXY,
            entity_id=proxy_id,
            details={},
        )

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
            logger.warning("Audit write failed after note operation: action=%s entity_id=%s", action, entity_id, exc_info=True)
