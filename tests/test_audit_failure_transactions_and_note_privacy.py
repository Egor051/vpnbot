
import asyncio
from pathlib import Path

import pytest

from adapters.clock import ClockProvider
from bot.keyboards.admin import user_actions_keyboard
from bot.keyboards.keys import confirm_keyboard, key_actions_keyboard, keys_list_keyboard
from config.settings import Settings
from db.database import Database
from models.dto import TelegramUserProfile, User, VpnKey
from models.enums import UserRole, VpnKeyStatus, VpnKeyType
from repositories.proxy_entries import ProxyRepository
from repositories.users import UserRepository
from repositories.vpn_keys import VpnKeyRepository
from services.audit import AuditService
from services.errors import AccessDenied
from services.notes import NotesService
from services.users import UserService
from repositories.audit_log import AuditLogRepository


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        bot_token="token",
        admin_ids=frozenset({1}),
        db_path=tmp_path / "vpn.db",
        log_dir=tmp_path / "logs",
        bot_lock_path=tmp_path / "bot.lock",
        bot_drop_pending_updates=False,
        xray_config_path=tmp_path / "xray.json",
        xray_service_name="xray",
        xray_apply_mode="restart",
        xray_inbound_tag="",
        xray_public_host="vpn.example.com",
        xray_public_port=443,
        xray_reality_public_key="public",
        xray_sni="example.com",
        xray_flow="xtls-rprx-vision",
        xray_fingerprint="chrome",
        xray_network_type="tcp",
        xray_short_id="abcd",
        xray_manage_short_ids=True,
        xray_allow_restart_on_rollback=False,
        xray_stats_server="",
        awg_config_path=tmp_path / "awg.conf",
        awg_interface="awg0",
        awg_network="10.0.0.0/24",
        awg_server_address="10.0.0.1",
        awg_endpoint_host="vpn.example.com",
        awg_endpoint_port=443,
        awg_server_public_key="server-public",
        awg_client_dns="1.1.1.1",
        awg_mtu=None,
        awg_allowed_ips="0.0.0.0/0, ::/0",
        awg_persistent_keepalive=25,
        awg_use_preshared_key=True,
        default_proxy_type="",
        default_proxy_host="",
        default_proxy_port=None,
        default_proxy_login="",
        default_proxy_password="",
        default_proxy_note="",
        audit_retention_days=180,
        config_backup_keep_last=20,
    )


def _key(owner_user_id: int = 100) -> VpnKey:
    return VpnKey(
        id=10,
        owner_user_id=owner_user_id,
        username="owner",
        key_type=VpnKeyType.XRAY,
        status=VpnKeyStatus.ACTIVE,
        note="private",
        uuid="uuid",
        email_label="xray_A7kQz",
        public_key=None,
        client_ip=None,
        payload={},
        public_payload={},
        created_at="now",
        updated_at="now",
        revoked_at=None,
        deleted_at=None,
        created_by=owner_user_id,
        revoked_by=None,
        deleted_by=None,
    )


class _FailingAudit:
    async def write(self, **kwargs: object) -> None:
        raise RuntimeError("audit down")


def test_note_update_succeeds_when_non_critical_audit_fails(tmp_path: Path) -> None:
    async def run() -> None:
        db = Database(tmp_path / "vpn.db")
        await db.connect()
        try:
            await db.bootstrap()
            users_repo = UserRepository(db)
            vpn_keys = VpnKeyRepository(db)
            users = UserService(users=users_repo, settings=_settings(tmp_path), clock=ClockProvider(), audit=_FailingAudit())  # type: ignore[arg-type]
            await users.bootstrap_admins()
            await users_repo.upsert_profile(TelegramUserProfile(100, "owner", "Owner"), UserRole.APPROVED_USER, "now")
            key = await vpn_keys.create_pending(
                owner_user_id=100,
                username="owner",
                key_type=VpnKeyType.XRAY,
                note="old",
                payload={},
                public_payload={},
                created_by=100,
                now="now",
                uuid="00000000-0000-4000-8000-000000000100",
                email_label="xray_A7kQz",
            )
            notes = NotesService(vpn_keys=vpn_keys, proxies=ProxyRepository(db), users=users, users_repo=users_repo, audit=_FailingAudit())  # type: ignore[arg-type]

            await notes.update_key_note(100, key.id, "new")

            refreshed = await vpn_keys.get_by_id(key.id)
            assert refreshed is not None
            assert refreshed.note == "new"
        finally:
            await db.close()

    asyncio.run(run())


def test_role_change_rolls_back_when_security_audit_fails(tmp_path: Path) -> None:
    async def run() -> None:
        db = Database(tmp_path / "vpn.db")
        await db.connect()
        try:
            await db.bootstrap()
            users_repo = UserRepository(db)
            audit = AuditService(AuditLogRepository(db), ClockProvider())
            users = UserService(users=users_repo, settings=_settings(tmp_path), clock=ClockProvider(), audit=audit)
            await users.bootstrap_admins()
            await users_repo.upsert_profile(TelegramUserProfile(200, "user", "User"), UserRole.PENDING_USER, "now")
            users.audit = _FailingAudit()  # type: ignore[assignment]

            with pytest.raises(RuntimeError, match="audit down"):
                await users.set_role(1, 200, UserRole.APPROVED_USER)

            refreshed = await users_repo.get_by_id(200)
            assert refreshed is not None
            assert refreshed.role == UserRole.PENDING_USER
        finally:
            await db.close()

    asyncio.run(run())


def test_superadmin_cannot_update_foreign_private_note(tmp_path: Path) -> None:
    async def run() -> None:
        db = Database(tmp_path / "vpn.db")
        await db.connect()
        try:
            await db.bootstrap()
            users_repo = UserRepository(db)
            vpn_keys = VpnKeyRepository(db)
            audit = AuditService(AuditLogRepository(db), ClockProvider())
            users = UserService(users=users_repo, settings=_settings(tmp_path), clock=ClockProvider(), audit=audit)
            await users.bootstrap_admins()
            await users_repo.upsert_profile(TelegramUserProfile(100, "owner", "Owner"), UserRole.APPROVED_USER, "now")
            key = await vpn_keys.create_pending(
                owner_user_id=100,
                username="owner",
                key_type=VpnKeyType.XRAY,
                note="private",
                payload={},
                public_payload={},
                created_by=100,
                now="now",
                uuid="00000000-0000-4000-8000-000000000101",
                email_label="xray_Z7kQz",
            )
            notes = NotesService(vpn_keys=vpn_keys, proxies=ProxyRepository(db), users=users, users_repo=users_repo, audit=audit)

            with pytest.raises(AccessDenied):
                await notes.update_key_note(1, key.id, "admin overwrite")

            refreshed = await vpn_keys.get_by_id(key.id)
            assert refreshed is not None
            assert refreshed.note == "private"
        finally:
            await db.close()

    asyncio.run(run())


def test_note_buttons_hidden_for_admin_foreign_key_context() -> None:
    key = _key(owner_user_id=100)
    detail_markup = key_actions_keyboard(key, owner_user_id=100)
    list_markup = keys_list_keyboard([key], owner_user_id=100)

    detail_callbacks = [button.callback_data for row in detail_markup.inline_keyboard for button in row]
    list_callbacks = [button.callback_data for row in list_markup.inline_keyboard for button in row]

    assert f"key:note:{key.id}" not in detail_callbacks
    assert f"key:note:{key.id}" not in list_callbacks


def test_user_actions_keyboard_hides_issue_key_for_pending_and_blocked_users() -> None:
    pending = User(200, "pending", "Pending", UserRole.PENDING_USER, "now", "now", None)
    blocked = User(300, "blocked", "Blocked", UserRole.BLOCKED_USER, "now", "now", "now")
    approved = User(400, "approved", "Approved", UserRole.APPROVED_USER, "now", "now", None)
    superadmin = User(1, "admin", "Admin", UserRole.SUPERADMIN, "now", "now", None)

    def callbacks(user: User) -> set[str | None]:
        return {
            button.callback_data
            for row in user_actions_keyboard(user, actor_role=UserRole.SUPERADMIN).inline_keyboard
            for button in row
        }

    # Admins can now issue keys to PENDING users (trial/early access)
    assert f"admin:issue:{pending.telegram_user_id}" in callbacks(pending)
    assert f"admin:issue:{blocked.telegram_user_id}" not in callbacks(blocked)
    assert f"admin:issue:{approved.telegram_user_id}" in callbacks(approved)
    assert f"admin:issue:{superadmin.telegram_user_id}" in callbacks(superadmin)

    # Fail-closed default: when the actor role is omitted the keyboard must
    # hide superadmin-only actions instead of exposing them.
    default_callbacks = {
        button.callback_data
        for row in user_actions_keyboard(approved).inline_keyboard
        for button in row
    }
    assert f"admin:issue:{approved.telegram_user_id}" not in default_callbacks
    assert f"admin:setmoderator:{approved.telegram_user_id}" not in default_callbacks


def test_confirm_cancel_keeps_admin_owner_and_page_context() -> None:
    admin_keyboard = confirm_keyboard("delete", 10, owner_user_id=100, page=2)
    user_keyboard = confirm_keyboard("delete", 10)

    admin_callbacks = [button.callback_data for row in admin_keyboard.inline_keyboard for button in row]
    user_callbacks = [button.callback_data for row in user_keyboard.inline_keyboard for button in row]

    assert "confirm:delete:10:100:2" in admin_callbacks
    assert "key:open:10:100:2" in admin_callbacks
    assert "confirm:delete:10" in user_callbacks
    assert "key:open:10" in user_callbacks


# ── audit Z02-006: a refused note says why instead of «internal error» ──
@pytest.mark.parametrize(
    ("note", "key"),
    [("x" * 257, "note_too_long"), ("one\ntwo", "note_no_newlines")],
)
@pytest.mark.parametrize("locale", ["ru", "en"])
def test_refused_note_is_a_user_safe_localized_error(note: str, key: str, locale: str) -> None:
    from bot.handlers.common import service_error_text
    from i18n import t, use_locale
    from services.errors import InvalidOperation
    from services.notes import MAX_NOTE_LENGTH, NoteValidationError, normalize_note

    with pytest.raises(NoteValidationError) as caught:
        normalize_note(note)
    exc = caught.value
    # Still a ValueError for the callers that catch one; now also user-safe.
    assert isinstance(exc, ValueError) and isinstance(exc, InvalidOperation)
    with use_locale(locale):
        assert service_error_text(exc) == t(key, max=MAX_NOTE_LENGTH)
        assert service_error_text(exc) != t("internal_error")


def _note_message(text: str):
    from types import SimpleNamespace

    answers: list[str] = []

    async def answer(value: str, **kwargs: object) -> None:
        answers.append(value)

    message = SimpleNamespace(
        from_user=SimpleNamespace(id=1),
        chat=SimpleNamespace(id=1, type="private"),
        text=text,
        answer=answer,
    )
    return message, answers


class _NoteState:
    def __init__(self, data: dict) -> None:
        self.data = dict(data)
        self.cleared = False

    async def get_data(self) -> dict:
        return dict(self.data)

    async def update_data(self, *args: object, **kwargs: object) -> None:
        self.data.update(kwargs)

    async def set_state(self, value: object) -> None:
        self.data["__state__"] = value

    async def clear(self) -> None:
        self.cleared = True


def test_user_note_input_keeps_the_step_on_a_refused_note(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from bot.handlers import admin
    from i18n import t
    from services.notes import MAX_NOTE_LENGTH, normalize_note

    async def allow(*args: object, **kwargs: object) -> bool:
        return True

    monkeypatch.setattr(admin, "ensure_private_message", allow)

    class Notes:
        async def update_user_note(self, actor: int, target: int, note: str | None) -> None:
            normalize_note(note)

    class Users:
        async def require_superadmin(self, uid: int) -> User:
            return User(uid, "a", "A", UserRole.SUPERADMIN, "now", "now", None)

    deleted: list[int] = []

    async def delete_message(**kwargs: object) -> None:
        deleted.append(int(kwargs["message_id"]))  # type: ignore[call-overload]

    message, answers = _note_message("x" * (MAX_NOTE_LENGTH + 1))
    state = _NoteState({"target_user_id": 200, "note_prompt_msg_id": 55})
    services = SimpleNamespace(notes=Notes(), users=Users())
    bot = SimpleNamespace(delete_message=delete_message)
    asyncio.run(admin.admin_edit_user_note_input(message, state, services, bot))  # type: ignore[arg-type]
    assert answers == [t("note_too_long", max=MAX_NOTE_LENGTH)]
    assert deleted == [] and state.cleared is False


def test_issue_wizard_refuses_a_bad_note_at_its_step(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from bot.handlers import admin
    from i18n import t

    async def allow(*args: object, **kwargs: object) -> bool:
        return True

    monkeypatch.setattr(admin, "ensure_private_message", allow)

    class Users:
        async def require_superadmin(self, uid: int) -> User:
            return User(uid, "a", "A", UserRole.SUPERADMIN, "now", "now", None)

    message, answers = _note_message("first line\nsecond line")
    state = _NoteState({"key_type": "xray", "owner_user_id": 200})
    bot = SimpleNamespace()
    asyncio.run(admin.admin_issue_note(message, state, SimpleNamespace(users=Users()), bot))  # type: ignore[arg-type]
    assert answers == [t("note_no_newlines")]
    assert "note" not in state.data and "__state__" not in state.data and state.cleared is False
