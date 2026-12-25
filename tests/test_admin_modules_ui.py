"""Protocol-modules admin panel: the disable result shown to the superadmin.

The handler runs against a real ProtocolModulesService on a temp DB; only the
per-protocol purger is faked, so the (deleted, failed) counts come from the
service exactly as in production.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from stage_log import StageLog

import bot.handlers.admin_modules as handlers
from adapters.clock import ClockProvider
from db.database import Database
from i18n import t
from models.dto import TelegramUserProfile
from models.enums import UserRole, VpnKeyStatus, VpnKeyType
from repositories.audit_log import AuditLogRepository
from repositories.protocol_modules import PROTOCOL_DISPLAY, ProtocolModulesRepository
from repositories.proxy_accesses import ProxyAccessRepository
from repositories.users import UserRepository
from repositories.vpn_keys import VpnKeyRepository
from services.audit import AuditService
from services.errors import InvalidOperation
from services.protocol_modules import ProtocolModulesService
from services.users import UserService

from test_proxy_services import _settings

ADMIN = 1
OWNER = 100
XRAY_LABEL = PROTOCOL_DISPLAY["xray"]


class _Message:
    def __init__(self) -> None:
        self.sent: list[tuple[str, Any]] = []

    async def edit_text(self, text: str, reply_markup: Any = None, **kwargs: object) -> None:
        self.sent.append((text, reply_markup))

    @property
    def last_text(self) -> str:
        return self.sent[-1][0]


class _Callback:
    def __init__(self, data: str, user_id: int = ADMIN) -> None:
        self.from_user = SimpleNamespace(id=user_id, username="admin", first_name="Admin")
        self.message = _Message()
        self.data = data
        self.answers: list[tuple[str, bool | None]] = []

    async def answer(self, text: str | None = None, show_alert: bool | None = None, **kwargs: object) -> None:
        self.answers.append((text or "", show_alert))

    @property
    def alerts(self) -> list[str]:
        return [text for text, show_alert in self.answers if show_alert]


@pytest.fixture(autouse=True)
def _allow_private(monkeypatch: pytest.MonkeyPatch) -> None:
    async def allow(*args: object, **kwargs: object) -> bool:
        return True

    monkeypatch.setattr(handlers, "ensure_private_callback", allow)


async def _world(tmp_path: Path, *, fail_on: set[int]) -> tuple[Database, Any, VpnKeyRepository, list[int]]:
    """Three active Xray keys; the purger raises for the 0-based indices in *fail_on*."""
    db = Database(tmp_path / "vpn.db")
    await db.connect()
    await db.bootstrap()
    users_repo = UserRepository(db)
    for uid, role in ((ADMIN, UserRole.SUPERADMIN), (OWNER, UserRole.APPROVED_USER)):
        await users_repo.upsert_profile(TelegramUserProfile(uid, f"u{uid}", f"U{uid}"), role, "now")
    keys_repo = VpnKeyRepository(db)
    key_ids: list[int] = []
    for i in range(3):
        key = await keys_repo.create_pending(
            owner_user_id=OWNER, username=f"u{OWNER}", key_type=VpnKeyType.XRAY, note=None,
            payload={}, public_payload={}, created_by=OWNER, now="now",
            uuid=f"00000000-0000-4000-8000-{i:012d}", email_label=f"xray_{i:05d}",
        )
        await keys_repo.mark_active(key.id, "now")
        key_ids.append(key.id)
    failing = {key_ids[i] for i in fail_on}

    async def xray_purger(actor_id: int, key_id: int) -> None:
        # Mirrors delete_xray_key: a backend failure leaves the row DELETE_FAILED and raises.
        if key_id in failing:
            await keys_repo.set_status(key_id, VpnKeyStatus.DELETE_FAILED, "now")
            raise RuntimeError("xray remove_client failed")
        await keys_repo.hard_delete_with_stats(key_id, "now")

    audit = AuditService(AuditLogRepository(db), ClockProvider(), users=users_repo)
    user_service = UserService(users=users_repo, settings=_settings(tmp_path), clock=ClockProvider(), audit=audit)
    modules = ProtocolModulesService(ProtocolModulesRepository(db), db)
    modules.attach_purge_handlers(
        users=user_service, audit=audit, vpn_keys=keys_repo,
        proxy_accesses=ProxyAccessRepository(db),
        key_purgers={VpnKeyType.XRAY: xray_purger}, proxy_purgers={},
    )
    services = SimpleNamespace(users=user_service, modules=modules)
    return db, services, keys_repo, key_ids


async def test_disable_warns_when_a_purger_fails(tmp_path: Path) -> None:
    db, services, keys_repo, key_ids = await _world(tmp_path, fail_on={1})
    try:
        callback = _Callback("admin:module:disable:xray:exec")
        await handlers.admin_module_disable_exec(callback, services)  # type: ignore[arg-type]

        assert callback.alerts == []
        text = callback.message.last_text
        assert t("module_disabled_ok", label=XRAY_LABEL, deleted=2) in text
        assert t("module_disabled_partial", failed=1) in text
        # The failed row is kept (not orphaned) in DELETE_FAILED; the others are gone.
        failed_row = await keys_repo.get_by_id(key_ids[1])
        assert failed_row is not None and failed_row.status == VpnKeyStatus.DELETE_FAILED
        assert await keys_repo.get_by_id(key_ids[0]) is None
        assert await keys_repo.get_by_id(key_ids[2]) is None
        assert await services.modules.is_enabled("xray") is False
    finally:
        await db.close()


async def test_the_module_is_off_before_the_purge_starts(tmp_path: Path) -> None:
    """A key created while the purge runs would outlive the disable (its id was not collected):
    the module goes off first, so the create paths refuse while the purge runs (Z05-003)."""
    db, services, _keys_repo, key_ids = await _world(tmp_path, fail_on=set())
    try:
        modules = services.modules
        seen: list[bool] = []
        inner = modules._key_purgers[VpnKeyType.XRAY]

        async def purger(actor_id: int, key_id: int) -> object:
            seen.append(await modules.is_enabled("xray"))
            return await inner(actor_id, key_id)

        modules._key_purgers[VpnKeyType.XRAY] = purger
        stages = StageLog()
        assert await modules.disable_protocol("xray", ADMIN, on_stage=stages) == (3, 0)
        assert stages == [("purge", number, 3) for number in range(3)]
        assert seen == [False] * len(key_ids)
    finally:
        await db.close()


async def test_disable_without_a_purger_changes_nothing(tmp_path: Path) -> None:
    db, services, _keys_repo, key_ids = await _world(tmp_path, fail_on=set())
    try:
        modules = services.modules
        modules._key_purgers.clear()
        with pytest.raises(InvalidOperation):
            await modules.disable_protocol("xray", ADMIN)
        assert await modules.is_enabled("xray") is True
        assert len(key_ids) == 3
    finally:
        await db.close()


async def test_an_error_after_the_answer_goes_into_the_message(tmp_path: Path) -> None:
    """The callback is answered before the work: a second answer would be dropped as
    stale and the error lost — it is written into the message instead (Z05-011)."""
    from bot.handlers.common import service_error_text

    db, services, _keys_repo, _key_ids = await _world(tmp_path, fail_on=set())
    try:
        services.modules._key_purgers.clear()
        callback = _Callback("admin:module:disable:xray:exec")
        await handlers.admin_module_disable_exec(callback, services)  # type: ignore[arg-type]
        assert callback.answers == [("", None)], "answered once"
        assert callback.message.sent, "the error is in the message"
        text, markup = callback.message.sent[-1]
        assert text == service_error_text(InvalidOperation(
            "Очистка протокола не подключена", key="err_protocol_cleanup_off"))
        assert markup is not None

        async def boom(name: str, actor_id: int) -> None:
            raise RuntimeError("the firewall helper is gone")

        services.modules.enable_protocol = boom
        callback = _Callback("admin:module:enable:xray:exec")
        await handlers.admin_module_enable_exec(callback, services)  # type: ignore[arg-type]
        assert callback.answers == [("", None)]
        assert callback.message.last_text == t("internal_error")
    finally:
        await db.close()


async def test_disable_without_failures_shows_no_warning(tmp_path: Path) -> None:
    db, services, _keys_repo, _key_ids = await _world(tmp_path, fail_on=set())
    try:
        callback = _Callback("admin:module:disable:xray:exec")
        await handlers.admin_module_disable_exec(callback, services)  # type: ignore[arg-type]

        assert callback.alerts == []
        assert callback.message.last_text == t("module_disabled_ok", label=XRAY_LABEL, deleted=3)
    finally:
        await db.close()
