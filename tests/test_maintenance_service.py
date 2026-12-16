import asyncio
from pathlib import Path

import pytest

from db.database import Database
from i18n import t
from repositories.maintenance_settings import MaintenanceSettingsRepository
from services.errors import AccessDenied
from services.maintenance import MaintenanceService


class _FakeUsers:
    def __init__(self, *, allow: bool = True) -> None:
        self.allow = allow
        self.calls: list[int] = []

    async def require_superadmin(self, actor_id: int):
        self.calls.append(actor_id)
        if not self.allow:
            raise AccessDenied("nope")
        return None


class _FakeAudit:
    def __init__(self) -> None:
        self.records: list[dict] = []

    async def write_best_effort(self, **kwargs) -> None:
        self.records.append(kwargs)


def _build(tmp_path: Path, *, allow: bool = True):
    db = Database(tmp_path / "vpn.db")
    users = _FakeUsers(allow=allow)
    audit = _FakeAudit()
    return db, users, audit


def test_enable_disable_roundtrip_and_audit(tmp_path: Path) -> None:
    async def run() -> None:
        db, users, audit = _build(tmp_path)
        await db.connect()
        try:
            await db.bootstrap()
            service = MaintenanceService(MaintenanceSettingsRepository(db), users, audit)
            await service.load()
            assert service.is_enabled() is False

            await service.enable(1, "custom banner")
            assert service.is_enabled() is True
            assert service.banner_text() == "custom banner"
            assert service.snapshot().started_by == 1

            await service.disable(1)
            assert service.is_enabled() is False

            actions = [r["action"] for r in audit.records]
            assert actions == ["maintenance_enabled", "maintenance_disabled"]
        finally:
            await db.close()

    asyncio.run(run())


def test_banner_falls_back_to_default(tmp_path: Path) -> None:
    async def run() -> None:
        db, users, audit = _build(tmp_path)
        await db.connect()
        try:
            await db.bootstrap()
            service = MaintenanceService(MaintenanceSettingsRepository(db), users, audit)
            await service.load()
            # Empty/whitespace message → default banner from i18n.
            await service.enable(1, "   ")
            assert service.snapshot().message is None
            assert service.banner_text() == t("maintenance_default_banner")
        finally:
            await db.close()

    asyncio.run(run())


def test_banner_escapes_html_in_custom_message(tmp_path: Path) -> None:
    async def run() -> None:
        db, users, audit = _build(tmp_path)
        await db.connect()
        try:
            await db.bootstrap()
            service = MaintenanceService(MaintenanceSettingsRepository(db), users, audit)
            await service.load()
            await service.enable(1, "down until 5 < 6 & back")
            # Raw text is stored; banner_text() returns an HTML-safe rendering.
            assert service.snapshot().message == "down until 5 < 6 & back"
            assert service.banner_text() == "down until 5 &lt; 6 &amp; back"
        finally:
            await db.close()

    asyncio.run(run())


def test_enable_requires_superadmin(tmp_path: Path) -> None:
    async def run() -> None:
        db, users, audit = _build(tmp_path, allow=False)
        await db.connect()
        try:
            await db.bootstrap()
            service = MaintenanceService(MaintenanceSettingsRepository(db), users, audit)
            await service.load()
            with pytest.raises(AccessDenied):
                await service.enable(999, "x")
            # State unchanged, nothing audited.
            assert service.is_enabled() is False
            assert audit.records == []
        finally:
            await db.close()

    asyncio.run(run())


def test_load_restores_persisted_state(tmp_path: Path) -> None:
    async def run() -> None:
        db_path = tmp_path / "vpn.db"
        db = Database(db_path)
        await db.connect()
        try:
            await db.bootstrap()
            await MaintenanceSettingsRepository(db).set_state(enabled=True, message="brb", started_by=5)
        finally:
            await db.close()

        db2 = Database(db_path)
        users = _FakeUsers()
        audit = _FakeAudit()
        await db2.connect()
        try:
            await db2.bootstrap()
            service = MaintenanceService(MaintenanceSettingsRepository(db2), users, audit)
            await service.load()
            assert service.is_enabled() is True
            assert service.banner_text() == "brb"
        finally:
            await db2.close()

    asyncio.run(run())


@pytest.mark.parametrize("locale", ["ru", "en"])
def test_default_alert_fits_a_callback_answer(tmp_path: Path, locale: str) -> None:
    """Audit Z02-002: the default banner (211/204 characters) exceeded the
    200-character answerCallbackQuery limit, so every button press during
    maintenance failed with MESSAGE_TOO_LONG. The alert has a short form."""
    from i18n import use_locale

    async def run() -> None:
        db, users, audit = _build(tmp_path)
        await db.connect()
        try:
            await db.bootstrap()
            service = MaintenanceService(MaintenanceSettingsRepository(db), users, audit)
            await service.load()
            await service.enable(1, None)
            with use_locale(locale):
                alert = service.alert_text()
                assert alert == t("maintenance_default_alert")
            assert len(alert.encode("utf-16-le")) // 2 <= 200
        finally:
            await db.close()

    asyncio.run(run())


def test_alert_is_the_unescaped_custom_message(tmp_path: Path) -> None:
    """An alert is plain text: the custom banner must not show HTML entities."""

    async def run() -> None:
        db, users, audit = _build(tmp_path)
        await db.connect()
        try:
            await db.bootstrap()
            service = MaintenanceService(MaintenanceSettingsRepository(db), users, audit)
            await service.load()
            await service.enable(1, "down until 5 < 6 & back")
            assert service.alert_text() == "down until 5 < 6 & back"
        finally:
            await db.close()

    asyncio.run(run())


@pytest.mark.parametrize(
    ("text", "ok"),
    [
        pytest.param(None, False, id="no_text"),  # a sticker / photo: no text
        pytest.param("   ", False, id="blank"),
        pytest.param("/oops", False, id="command"),  # an unknown command would be broadcast to everyone
        # Explicit ids: without them the 3500-character text went into the node id.
        pytest.param("x" * 3501, False, id="over_limit"),
        pytest.param("Работы до 18:00", True, id="text"),
        pytest.param("x" * 3500, True, id="at_limit"),
    ],
)
def test_banner_input_is_text_not_a_command_within_the_limit(text: str | None, ok: bool) -> None:
    """Audit Z02-013."""
    from services.maintenance import banner_input_ok

    assert banner_input_ok(text) is ok


def test_typed_banner_handler_keeps_the_step_on_bad_input(monkeypatch: pytest.MonkeyPatch) -> None:
    """Audit Z02-013: a sticker switched maintenance on (default banner) and
    broadcast it at once; an unknown /command became the banner. The step now
    asks again and nothing is enabled or sent."""
    from types import SimpleNamespace

    from bot.handlers import admin_maintenance

    async def allow(*args: object, **kwargs: object) -> bool:
        return True

    monkeypatch.setattr(admin_maintenance, "ensure_private_message", allow)
    answers: list[str] = []
    enabled: list[object] = []

    async def answer(text: str, **kwargs: object) -> None:
        answers.append(text)

    class State:
        cleared = False

        async def clear(self) -> None:
            self.cleared = True

    async def enable(*args: object) -> None:
        enabled.append(args)

    services = SimpleNamespace(maintenance=SimpleNamespace(enable=enable))
    for text in (None, "/oops"):
        state = State()
        message = SimpleNamespace(from_user=SimpleNamespace(id=1), chat=SimpleNamespace(id=1), text=text, answer=answer)
        asyncio.run(admin_maintenance.admin_maintenance_enable_message(message, state, services, SimpleNamespace()))  # type: ignore[arg-type]
        assert state.cleared is False
    assert enabled == []
    assert answers == [t("maintenance_banner_invalid", max=3500)] * 2
