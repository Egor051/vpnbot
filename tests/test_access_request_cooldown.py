"""Z02-022: after a rejection, /start files no new access request for 24 h.

A rejected user stays ``pending_user``; before, every /start filed a fresh
request and pinged every admin. Now, within ACCESS_REQUEST_COOLDOWN of the
rejection, the service returns ``retry_after_seconds`` instead, and /start
answers a neutral text with the time left — no request, no admin ping.

Real: Database (tmp_path), repositories, UserService, AccessApprovalService.
Fake: the clock, the Telegram message and bot.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiogram.enums import ChatType

import i18n
from bot.handlers.start import start_command
from db.database import Database
from models.dto import TelegramUserProfile
from models.enums import AccessRequestStatus, UserRole
from repositories.access_requests import AccessRequestRepository
from repositories.audit_log import AuditLogRepository
from repositories.users import UserRepository
from services.access_approval import ACCESS_REQUEST_COOLDOWN, AccessApprovalService
from services.audit import AuditService
from services.users import UserService
from tests.test_key_naming_and_backend_recovery import _settings

ADMIN, ALICE = 1, 100
PROFILE = TelegramUserProfile(ALICE, "alice", "Alice")


class _Clock:
    def __init__(self) -> None:
        self.value = "2026-05-01T10:00:00+00:00"

    def now(self) -> str:
        return self.value


@pytest.fixture
async def world(tmp_path: Path) -> AsyncIterator[tuple[Database, AccessApprovalService, _Clock]]:
    db = Database(tmp_path / "vpn.db")
    await db.connect()
    await db.bootstrap()
    clock = _Clock()
    audit = AuditService(AuditLogRepository(db), clock)  # type: ignore[arg-type]
    users = UserService(users=UserRepository(db), settings=_settings(tmp_path), clock=clock, audit=audit)  # type: ignore[arg-type]
    await users.bootstrap_admins()
    service = AccessApprovalService(requests=AccessRequestRepository(db), users=users, clock=clock, audit=audit)  # type: ignore[arg-type]
    try:
        yield db, service, clock
    finally:
        await db.close()


async def _count_requests(db: Database) -> int:
    rows = await db.conn.execute_fetchall("SELECT COUNT(*) AS n FROM access_requests WHERE telegram_user_id = ?", (ALICE,))
    return int(rows[0]["n"])


async def test_no_new_request_within_the_cooldown_after_a_rejection(world: tuple[Database, AccessApprovalService, _Clock]) -> None:
    db, service, clock = world
    first = await service.create_or_get_request(PROFILE)
    assert first.created is True and first.request is not None
    rejected, changed = await service.reject(ADMIN, first.request.id)
    assert changed and rejected.status == AccessRequestStatus.REJECTED

    # One hour later: no request, 23 h left.
    clock.value = "2026-05-01T11:00:00+00:00"
    during = await service.create_or_get_request(PROFILE)
    assert (during.request, during.created) == (None, False)
    assert during.retry_after_seconds == 23 * 3600
    assert await _count_requests(db) == 1

    # One second before the end: still refused.
    clock.value = "2026-05-02T09:59:59+00:00"
    assert (await service.create_or_get_request(PROFILE)).retry_after_seconds == 1

    # Once the cooldown is over, /start files a request as before.
    clock.value = "2026-05-02T10:00:00+00:00"
    after = await service.create_or_get_request(PROFILE)
    assert after.created is True and after.retry_after_seconds is None
    assert await _count_requests(db) == 2


async def test_an_approval_or_a_pending_request_has_no_cooldown(world: tuple[Database, AccessApprovalService, _Clock]) -> None:
    _db, service, _clock = world
    first = await service.create_or_get_request(PROFILE)
    again = await service.create_or_get_request(PROFILE)
    assert again.retry_after_seconds is None and again.request is not None and again.created is False
    assert first.request is not None
    await service.approve(ADMIN, first.request.id)
    approved = await service.create_or_get_request(PROFILE)
    assert approved.retry_after_seconds is None and approved.user.role == UserRole.APPROVED_USER


def test_the_cooldown_is_one_day() -> None:
    assert ACCESS_REQUEST_COOLDOWN.total_seconds() == 24 * 3600


async def test_start_during_the_cooldown_answers_the_time_left_and_pings_no_admin(
    world: tuple[Database, AccessApprovalService, _Clock],
) -> None:
    _db, service, clock = world
    first = await service.create_or_get_request(PROFILE)
    assert first.request is not None
    await service.reject(ADMIN, first.request.id)
    clock.value = "2026-05-01T12:29:30+00:00"  # 21 h 30 min 30 s left -> 21 h 31 min

    answers: list[str] = []

    class Message:
        from_user = SimpleNamespace(id=ALICE, username="alice", first_name="Alice", language_code="ru")
        chat = SimpleNamespace(type=ChatType.PRIVATE)

        async def answer(self, text: str, reply_markup: object = None) -> None:
            answers.append(text)

    class Bot:
        async def send_message(self, *args: object, **kwargs: object) -> None:
            raise AssertionError("no admin ping during the cooldown")

    class Trial:
        async def can_request_trial(self, user_id: int) -> bool:
            raise AssertionError("the cooldown answer is the whole reply")

    services = SimpleNamespace(access=service, superadmin_claim=None, trial_access=Trial(), settings=SimpleNamespace(admin_ids=[ADMIN]))
    with i18n.use_locale("ru"):
        await start_command(Message(), services, Bot())  # type: ignore[arg-type]
    assert answers == ["Новую заявку на доступ можно будет отправить через 21 ч 31 мин."]
