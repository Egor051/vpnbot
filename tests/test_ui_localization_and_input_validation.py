"""User-interface regression tests.

Covers: localized service errors, note input validation, friendly key-type
labels in stats, TTL storage not resurrecting cleared sessions, protocol-
availability gating, and locale-aware blocked-user banners.
"""
import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from aiogram.enums import ChatType
from aiogram.fsm.storage.base import StorageKey
from aiogram.types import Chat, Message, User as TgUser

import i18n
from bot.fsm.ttl_storage import TTLMemoryStorage
from bot.formatters import key_screen_text
from bot.handlers.common import service_error_text
from bot.handlers.keys import _note_input_error, _protocol_enabled
from bot.middlewares.access import BlockedUserMiddleware
from models.dto import User, VpnKey
from models.enums import UserRole, VpnKeyStatus, VpnKeyType
from services.errors import AccessDenied
from services.notes import MAX_NOTE_LENGTH


# ── service errors rendered in the actor's active locale ──────────────
def test_service_error_text_renders_key_in_active_locale() -> None:
    exc = AccessDenied("Нельзя смотреть чужой ключ", key="err_foreign_key_view")
    with i18n.use_locale("en"):
        assert service_error_text(exc) == i18n.t("err_foreign_key_view")
        assert service_error_text(exc) != str(exc)  # localized, not the raw ru message
    with i18n.use_locale("ru"):
        assert service_error_text(exc) == i18n.t("err_foreign_key_view")


def test_service_error_text_falls_back_to_message_without_key() -> None:
    # Un-migrated raises (no key) keep the pre-i18n behaviour: show str(exc).
    exc = AccessDenied("Некий сырой текст")
    with i18n.use_locale("en"):
        assert service_error_text(exc) == "Некий сырой текст"


# ── note validation happens at input, with a fixable message ──────────
def test_note_input_error_rejects_too_long() -> None:
    assert _note_input_error("a" * (MAX_NOTE_LENGTH + 1)) == i18n.t("note_too_long", max=MAX_NOTE_LENGTH)


def test_note_input_error_rejects_newlines() -> None:
    assert _note_input_error("line1\nline2") == i18n.t("note_no_newlines")
    assert _note_input_error("line1\rline2") == i18n.t("note_no_newlines")


def test_note_input_error_accepts_valid_and_empty() -> None:
    assert _note_input_error("a normal note") is None
    assert _note_input_error("a" * MAX_NOTE_LENGTH) is None
    assert _note_input_error(None) is None


# ── stats show friendly protocol labels, not the raw enum ─────────────
def _key(key_type: VpnKeyType) -> VpnKey:
    return VpnKey(
        id=10,
        owner_user_id=100,
        username="owner",
        key_type=key_type,
        status=VpnKeyStatus.ACTIVE,
        note=None,
        uuid=None,
        email_label="label",
        public_key=None,
        client_ip=None,
        payload={},
        public_payload={},
        created_at="2026-04-28T12:00:00+00:00",
        updated_at="2026-04-28T12:00:00+00:00",
        revoked_at=None,
        deleted_at=None,
        created_by=100,
        revoked_by=None,
        deleted_by=None,
    )


def test_key_screen_uses_friendly_key_type_labels() -> None:
    xray = key_screen_text(_key(VpnKeyType.XRAY), viewer_user_id=100, stats=None)
    assert "VLESS (TCP)" in xray
    assert "XRAY" not in xray  # the raw enum value must not leak into the UI

    awg = key_screen_text(_key(VpnKeyType.AWG), viewer_user_id=100, stats=None)
    assert "AmneziaWG" in awg
    assert "AWG ·" not in awg


# ── clearing a session must not resurrect it in the TTL tracker ───────
def test_ttl_storage_cleared_session_not_tracked() -> None:
    async def run() -> None:
        storage = TTLMemoryStorage(ttl_seconds=1800)
        key = StorageKey(bot_id=1, chat_id=100, user_id=100)
        await storage.set_state(key, "CreateKeyStates:waiting_note")
        await storage.set_data(key, {"key_type": "xray"})
        assert key in storage._touched
        # Mirror aiogram's FSMContext.clear(): set_state(None) then set_data({}).
        await storage.set_state(key, None)
        await storage.set_data(key, {})
        assert key not in storage._touched
        # An empty-data write must never (re-)register a session either.
        await storage.set_data(key, {})
        assert key not in storage._touched

    asyncio.run(run())


# ── reading a state must not leave a record behind for ever (audit Z02-005) ──
def test_ttl_storage_drops_records_left_by_reads_and_expiry() -> None:
    """MemoryStorage is a defaultdict and aiogram reads the state of every update,
    so each user who ever wrote got a record that the cleanup only reset: the
    storage grew by one record per distinct user until a restart."""

    async def run() -> None:
        storage = TTLMemoryStorage(ttl_seconds=0)
        readers = [StorageKey(bot_id=1, chat_id=uid, user_id=uid) for uid in range(1000, 1050)]
        for key in readers:
            assert await storage.get_state(key) is None
            assert await storage.get_data(key) == {}
        stale = StorageKey(bot_id=1, chat_id=7, user_id=7)
        await storage.set_state(stale, "CreateKeyStates:waiting_note")
        await storage.set_data(stale, {"key_type": "xray"})
        assert len(storage.storage) == len(readers) + 1

        await asyncio.sleep(0.01)
        assert await storage.expire_stale() == 1
        assert len(storage.storage) == 0
        assert await storage.get_state(stale) is None

    asyncio.run(run())


def test_ttl_storage_keeps_live_sessions() -> None:
    async def run() -> None:
        storage = TTLMemoryStorage(ttl_seconds=1800)
        live = StorageKey(bot_id=1, chat_id=8, user_id=8)
        await storage.set_state(live, "CreateKeyStates:waiting_note")
        await storage.set_data(live, {"key_type": "xray"})
        data_only = StorageKey(bot_id=1, chat_id=9, user_id=9)
        await storage.set_data(data_only, {"cancel_target": "menu:main"})
        await storage.get_state(StorageKey(bot_id=1, chat_id=10, user_id=10))

        assert await storage.expire_stale() == 0
        assert set(storage.storage) == {live, data_only}
        assert await storage.get_state(live) == "CreateKeyStates:waiting_note"
        assert await storage.get_data(data_only) == {"cancel_target": "menu:main"}

    asyncio.run(run())


# ── a stale/crafted create callback for a disabled protocol is gated ──
def test_protocol_enabled_honors_module_and_settings_flags() -> None:
    async def run() -> None:
        class Modules:
            def __init__(self, enabled: bool) -> None:
                self._enabled = enabled

            async def is_enabled(self, name: str) -> bool:
                return self._enabled

        off = SimpleNamespace(modules=Modules(False), settings=SimpleNamespace())
        on = SimpleNamespace(modules=Modules(True), settings=SimpleNamespace())
        assert await _protocol_enabled(off, VpnKeyType.XRAY.value) is False
        assert await _protocol_enabled(on, VpnKeyType.XRAY.value) is True
        assert await _protocol_enabled(on, VpnKeyType.AWG.value) is True

        ready = SimpleNamespace(hysteria2_enabled=True, is_hysteria2_ready=lambda: True)
        assert await _protocol_enabled(SimpleNamespace(modules=Modules(True), settings=ready), VpnKeyType.HYSTERIA2.value) is True
        not_ready = SimpleNamespace(hysteria2_enabled=False, is_hysteria2_ready=lambda: True)
        assert await _protocol_enabled(SimpleNamespace(modules=Modules(True), settings=not_ready), VpnKeyType.HYSTERIA2.value) is False
        # Unknown protocol token is never enabled.
        assert await _protocol_enabled(on, "nope") is False

    asyncio.run(run())


# ── the blocked-user banner renders in the user's active locale ───────
def test_blocked_banner_uses_active_locale(monkeypatch: pytest.MonkeyPatch) -> None:
    answers: list[str] = []

    async def fake_answer(self: Message, text: str, **kwargs: object) -> None:
        answers.append(text)

    monkeypatch.setattr(Message, "answer", fake_answer)

    class Users:
        async def get_user(self, telegram_user_id: int) -> User:
            return User(telegram_user_id, "blocked", "Blocked", UserRole.BLOCKED_USER, "now", "now", "now")

    async def run() -> None:
        middleware = BlockedUserMiddleware(Users())  # type: ignore[arg-type]
        user = TgUser(id=100, is_bot=False, first_name="Blocked", username="blocked")
        message = Message(
            message_id=1,
            date=datetime.now(timezone.utc),
            chat=Chat(id=100, type=ChatType.PRIVATE),
            from_user=user,
            text="hi",
        )

        async def handler(event: object, data: dict[str, object]) -> None:
            pass

        with i18n.use_locale("en"):
            await middleware(handler, message, {"event_from_user": user, "state": None})

    ru_text = i18n.t("blocked_message")  # process default is ru
    asyncio.run(run())
    assert len(answers) == 1
    assert answers[0] != ru_text
    assert "blocked" in answers[0].lower()


# ── a rate limit speaks the user's language (audit Z02-009) ──
@pytest.mark.parametrize("locale", ["ru", "en"])
def test_rate_limit_error_is_rendered_in_the_active_locale(locale: str) -> None:
    from bot.handlers.common import service_error_text
    from bot.rate_limit import RateLimitExceeded
    from i18n import t, use_locale

    exc = RateLimitExceeded(7)
    with use_locale(locale):
        assert service_error_text(exc) == t("err_rate_limited", seconds=7)
    with use_locale("en"):
        assert "Слишком" not in service_error_text(exc)
    # The log text is unchanged.
    assert str(exc) == "Слишком часто. Повторите через 7 сек."


# ── a notice to another user is in that user's language (audit Z02-011) ──
class _LangUsers:
    def __init__(self, languages: dict[int, str | None]) -> None:
        self.languages = languages

    async def get_user(self, user_id: int) -> SimpleNamespace:
        if user_id not in self.languages:
            from services.errors import NotFound

            raise NotFound("missing")
        return SimpleNamespace(language=self.languages[user_id])


class _SendBot:
    def __init__(self) -> None:
        self.sent: list[tuple[int, str]] = []

    async def send_message(self, chat_id: int, text: str, **kwargs: object) -> None:
        self.sent.append((chat_id, text))

    async def send_document(self, chat_id: int, **kwargs: object) -> None:
        self.sent.append((chat_id, "<document>"))


def test_access_decision_notice_uses_the_recipients_language() -> None:
    from bot.handlers.admin import _safe_notify
    from i18n import t, use_locale

    async def run() -> None:
        bot = _SendBot()
        services = SimpleNamespace(users=_LangUsers({200: "en", 300: None}))
        with use_locale("ru"):  # the deciding admin's locale
            await _safe_notify(bot, services, 200, "notify_approved")  # type: ignore[arg-type]
            await _safe_notify(bot, services, 300, "notify_approved")  # type: ignore[arg-type]
            await _safe_notify(bot, services, 404, "notify_user_blocked")  # type: ignore[arg-type]
        with use_locale("en"):
            expected_en = t("notify_approved")
        with use_locale(None):
            expected_default = t("notify_approved")
            expected_default_blocked = t("notify_user_blocked")
        assert bot.sent == [(200, expected_en), (300, expected_default), (404, expected_default_blocked)]

    asyncio.run(run())


def test_new_request_reaches_each_admin_in_their_language() -> None:
    from bot.handlers.start import _notify_admins
    from i18n import t, use_locale

    async def run() -> None:
        bot = _SendBot()
        services = SimpleNamespace(
            users=_LangUsers({1: "en", 2: "ru"}),
            settings=SimpleNamespace(admin_ids=(1, 2)),
        )
        with use_locale("ru"):  # the requester's locale
            await _notify_admins(services, bot, 5, 100, "alice")  # type: ignore[arg-type]
        texts = dict(bot.sent)
        with use_locale("en"):
            assert texts[1] == t("notify_admin_new_request", user_id=100, username="@alice", request_id=5)
        with use_locale("ru"):
            assert texts[2] == t("notify_admin_new_request", user_id=100, username="@alice", request_id=5)

    asyncio.run(run())


def test_key_for_a_pending_owner_is_in_the_owners_language() -> None:
    from bot.handlers.admin import _deliver_key_to_pending_user
    from i18n import t, use_locale

    async def run() -> None:
        bot = _SendBot()
        result = SimpleNamespace(key=SimpleNamespace(id=7, key_type=VpnKeyType.XRAY), config_text="<code>vless://x</code>")
        with use_locale("ru"):  # the issuing admin's locale
            await _deliver_key_to_pending_user(bot, result, 200, language="en")  # type: ignore[arg-type]
        with use_locale("en"):
            assert bot.sent == [(200, t("admin_delivered_xray", id=7, config_text="<code>vless://x</code>"))]

    asyncio.run(run())


# ── the truncation marker follows the reader's language (audit Z02-018) ──
@pytest.mark.parametrize("locale", ["ru", "en"])
def test_truncation_suffix_is_localized(locale: str) -> None:
    from bot.messages import cap_telegram_html
    from i18n import t, use_locale

    with use_locale(locale):
        capped = cap_telegram_html("x" * 5000, 100)
        assert capped.endswith(t("message_truncated_suffix"))
    assert len(capped) <= 100
