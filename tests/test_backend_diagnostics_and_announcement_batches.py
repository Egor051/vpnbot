
import asyncio
from types import SimpleNamespace

import pytest

from adapters.clock import ClockProvider
from bot.formatters import system_diagnostics_text
from bot.handlers.admin import admin_announcement_batches, admin_backend_diagnostics
from bot.keyboards.keys import key_actions_keyboard, keys_list_keyboard
from db.database import Database
from models.dto import TelegramUserProfile, User, VpnKey
from models.enums import ProxyAccessType, UserRole, VpnKeyStatus, VpnKeyType
from repositories.announcements import AnnouncementBatch, AnnouncementRepository
from repositories.users import UserRepository
from services.announcements import AnnouncementService
from services.backend_health import BackendHealth
from services.errors import AccessDenied
from services.health import HealthCheckResult, check_backends
from services.notices import with_ok
from services.xray import XrayService


def _key(owner_user_id: int = 100) -> VpnKey:
    return VpnKey(
        id=10,
        owner_user_id=owner_user_id,
        username="user",
        key_type=VpnKeyType.XRAY,
        status=VpnKeyStatus.ACTIVE,
        note=None,
        uuid="00000000-0000-4000-8000-000000000000",
        email_label="label",
        public_key=None,
        client_ip=None,
        payload={"short_id_managed": False},
        public_payload={},
        created_at="now",
        updated_at="now",
        revoked_at=None,
        deleted_at=None,
        created_by=owner_user_id,
        revoked_by=None,
        deleted_by=None,
    )


def _callbacks(markup: object) -> list[str | None]:
    return [button.callback_data for row in markup.inline_keyboard for button in row]


class _StrictUsers:
    async def require_approved_or_admin(self, actor_user_id: int) -> User:
        role = UserRole.SUPERADMIN if actor_user_id == 1 else UserRole.APPROVED_USER
        return User(actor_user_id, "user", "User", role, "now", "now", None)

    async def require_superadmin(self, actor_user_id: int) -> User:
        if actor_user_id != 1:
            raise AccessDenied("Недостаточно прав")
        return User(actor_user_id, "admin", "Admin", UserRole.SUPERADMIN, "now", "now", None)


class _Callback:
    def __init__(self, data: str, user_id: int = 1) -> None:
        self.from_user = SimpleNamespace(id=user_id, username="user", first_name="User")
        self.message = _Message()
        self.data = data
        self.answers: list[tuple[str, bool | None]] = []

    async def answer(self, text: str | None = None, show_alert: bool | None = None, **kwargs: object) -> None:
        self.answers.append((text or "", show_alert))


class _Message:
    def __init__(self) -> None:
        self.edits: list[tuple[str, object]] = []

    async def edit_text(self, text: str, reply_markup: object = None) -> None:
        self.edits.append((text, reply_markup))

    async def answer(self, text: str, reply_markup: object = None) -> None:
        self.edits.append((text, reply_markup))


class _AuditWithClock:
    def __init__(self) -> None:
        self.clock = ClockProvider()

    async def write(self, **kwargs: object) -> None:
        return None


def test_regular_key_actions_live_on_the_key_menu_not_in_the_list() -> None:
    callbacks = _callbacks(keys_list_keyboard([_key()]))
    detail_callbacks = _callbacks(key_actions_keyboard(_key()))

    # The list navigates; it no longer repeats the key's own menu under every entry.
    assert "key:open:10" in callbacks
    for action in ("show", "stats", "note", "revoke", "delete"):
        assert f"key:{action}:10" not in callbacks

    # config · note · fingerprint · revoke · delete, in that order and no other —
    # the one standard every manageable entity's menu follows.
    assert [c for c in detail_callbacks if c.startswith("key:") and not c.startswith("key:open:")] == [
        "key:show:10",
        "key:note:10",
        "key:fp:10",
        "key:revoke:10",
        "key:delete:10",
    ]
    # Traffic is printed on the key screen itself, so there is no stats button.
    assert "key:stats:10" not in detail_callbacks


def test_admin_key_actions_live_on_the_key_menu_not_in_the_list() -> None:
    callbacks = _callbacks(keys_list_keyboard([_key(owner_user_id=200)], owner_user_id=200))
    detail_callbacks = _callbacks(key_actions_keyboard(_key(owner_user_id=200), owner_user_id=200))

    assert "key:open:10:200:0" in callbacks
    assert "key:revoke:10:200:0" not in callbacks
    assert "key:delete:10:200:0" not in callbacks

    assert "key:revoke:10:200:0" in detail_callbacks
    assert "key:delete:10:200:0" in detail_callbacks


def test_user_cannot_revoke_or_delete_another_users_key_service(tmp_path) -> None:
    class Repo:
        async def get_by_id(self, key_id: int) -> VpnKey:
            return _key(owner_user_id=999)  # key belongs to user 999

    service = XrayService(
        vpn_keys=Repo(),  # type: ignore[arg-type]
        users=_StrictUsers(),  # type: ignore[arg-type]
        adapter=object(),  # type: ignore[arg-type]
        settings=object(),  # type: ignore[arg-type]
        clock=ClockProvider(),
        ids=object(),  # type: ignore[arg-type]
        audit=object(),  # type: ignore[arg-type]
    )

    async def run() -> None:
        with pytest.raises(AccessDenied, match="Нельзя управлять чужим ключом"):
            await service.revoke_xray_key(100, 10)  # user 100 tries to manage key owned by 999
        with pytest.raises(AccessDenied, match="Нельзя управлять чужим ключом"):
            await service.delete_xray_key(100, 10)

    asyncio.run(run())


def test_backend_diagnostics_redacts_secret_like_reason() -> None:
    health = BackendHealth()
    raw_secret = "0123456789abcdef0123456789abcdef"
    health.mark_degraded(VpnKeyType.XRAY, f"apply failed token=bot-token secret={raw_secret} password=hunter2")
    health.mark_degraded(ProxyAccessType.MTPROTO, "startup reconciliation failed")

    text = system_diagnostics_text(HealthCheckResult(
        overall="degraded", checks=tuple(check_backends(health.snapshot())), timestamp="2026-12-20T10:00:00+00:00"))

    # The whole text, with the technical details: the reason is there, the secrets are not.
    assert "Xray: есть ошибка" in text and "apply failed" in text
    assert "MTProto: есть ошибка" in text
    assert raw_secret not in text
    assert "bot-token" not in text
    assert "hunter2" not in text


def test_backend_diagnostics_handler_is_admin_only(monkeypatch: pytest.MonkeyPatch) -> None:
    async def allow_private(*args: object, **kwargs: object) -> bool:
        return True

    monkeypatch.setattr("bot.handlers.admin.ensure_private_callback", allow_private)

    async def run() -> None:
        callback = _Callback("admin:diagnostics", user_id=100)
        services = SimpleNamespace(
            users=_StrictUsers(),
            backend_health=BackendHealth(),
            settings=SimpleNamespace(mtproto_mode="managed"),
        )

        await admin_backend_diagnostics(callback, services)  # type: ignore[arg-type]

        # The button had its answer: the refusal is a message, and no diagnostics are shown.
        assert callback.message.edits == [("Недостаточно прав", with_ok())]

    asyncio.run(run())


def test_announcement_incomplete_batches_are_listed_and_cancelled(tmp_path) -> None:
    async def run() -> None:
        db = Database(tmp_path / "vpn.db")
        await db.connect()
        try:
            await db.bootstrap()
            users_repo = UserRepository(db)
            await users_repo.upsert_profile(TelegramUserProfile(1, "admin", "Admin"), UserRole.SUPERADMIN, "now")
            await users_repo.upsert_profile(TelegramUserProfile(2, "user", "User"), UserRole.APPROVED_USER, "now")
            repo = AnnouncementRepository(db)
            batch = await repo.create_batch(
                actor_user_id=1,
                from_chat_id=1,
                message_id=77,
                recipient_ids=[1, 2],
                now="2026-05-08T10:00:00+00:00",
            )
            await repo.mark_delivery(batch.id, 1, "sent", "2026-05-08T10:01:00+00:00")
            await repo.set_batch_status(batch.id, "failed", "2026-05-08T10:02:00+00:00")
            service = AnnouncementService(
                users=_StrictUsers(),  # type: ignore[arg-type]
                users_repo=users_repo,
                announcements=repo,
                audit=_AuditWithClock(),  # type: ignore[arg-type]
                delay_seconds=0,
            )

            batches = await service.list_incomplete_batches(1)
            assert [item.id for item in batches] == [batch.id]
            assert batches[0].success_count == 1

            with pytest.raises(AccessDenied):
                await service.list_incomplete_batches(100)

            result = await service.cancel_batch(actor_user_id=1, announcement_id=batch.id)
            assert result.changed is True
            assert result.batch.status == "cancelled"
            repeat = await service.cancel_batch(actor_user_id=1, announcement_id=batch.id)
            assert repeat.changed is False
            assert repeat.batch.status == "cancelled"
            assert await service.list_incomplete_batches(1) == []
        finally:
            await db.close()

    asyncio.run(run())


def test_admin_announcement_batches_handler_lists_actions(monkeypatch: pytest.MonkeyPatch) -> None:
    async def allow_private(*args: object, **kwargs: object) -> bool:
        return True

    monkeypatch.setattr("bot.handlers.admin.ensure_private_callback", allow_private)

    batch = AnnouncementBatch(
        id=7,
        actor_user_id=1,
        from_chat_id=1,
        message_id=77,
        status="failed",
        total_count=3,
        success_count=1,
        failed_count=1,
        skipped_count=0,
        created_at="2026-05-08T10:00:00+00:00",
        updated_at="2026-05-08T10:02:00+00:00",
        completed_at=None,
    )

    class Announcements:
        async def list_incomplete_batches(self, actor_user_id: int, *, limit: int) -> list[AnnouncementBatch]:
            assert actor_user_id == 1
            assert limit == 10
            return [batch]

    async def run() -> None:
        callback = _Callback("admin:announce_batches", user_id=1)
        services = SimpleNamespace(users=_StrictUsers(), announcements=Announcements())

        await admin_announcement_batches(callback, services)  # type: ignore[arg-type]

        text, markup = callback.message.edits[-1]
        callbacks = _callbacks(markup)
        assert "Незавершённые объявления" in text
        assert "Рассылка #7" in text
        assert "admin:announce:retry:7" in callbacks
        assert "admin:announce:cancelbatch:7" in callbacks

    asyncio.run(run())


def test_copy_message_does_not_wait_out_a_long_flood_back_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """Audit Z02-015: retry_after was slept unbounded, under the batch lock and in
    the admin's handler — Telegram can ask for hours. A long back-off fails the
    delivery at once (it is retried later with «Повторить»)."""
    from aiogram.exceptions import TelegramRetryAfter

    import services.announcements as announcements_module

    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr(announcements_module.asyncio, "sleep", fake_sleep)

    class _AuditWithClock:
        clock = ClockProvider()

        async def write(self, **kwargs: object) -> None:
            return None

    class _SlowFloodBot:
        calls = 0

        async def copy_message(self, *, chat_id: int, from_chat_id: int, message_id: int, reply_markup: object = None) -> None:
            self.calls += 1
            raise TelegramRetryAfter(
                method=SimpleNamespace(), message="Too Many Requests: retry after 3600", retry_after=3600
            )

    async def run() -> None:
        service = AnnouncementService(
            users=SimpleNamespace(),  # type: ignore[arg-type]
            users_repo=SimpleNamespace(),  # type: ignore[arg-type]
            announcements=None,
            audit=_AuditWithClock(),  # type: ignore[arg-type]
            delay_seconds=0,
        )
        bot = _SlowFloodBot()
        sent, error = await service._copy_message(bot, 5, 1, 77)  # type: ignore[arg-type]
        assert sent is False and error is not None
        assert bot.calls == 1
        assert sleeps == []

    asyncio.run(run())
