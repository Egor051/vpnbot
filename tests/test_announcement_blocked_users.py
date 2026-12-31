"""Z02-023: a recipient who blocked the bot is «пропущен», not a failure.

Telegram answers 403 (``TelegramForbiddenError``) once a user blocks the bot.
Such a delivery is final: it is marked ``skipped`` with ``BLOCKED_BY_USER_ERROR``,
«Повторить» (``retry_failed=True``) never sends to it again, it does not keep
the batch «failed», and the batch card counts it on its own line.

Real: Database (tmp_path), AnnouncementRepository, UserRepository. Fake: the bot.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from stage_log import StageLog

import i18n
from adapters.clock import ClockProvider
from bot.formatters import announcement_batches_text
from db.database import Database
from models.dto import TelegramUserProfile, User
from models.enums import UserRole
from repositories.announcements import BLOCKED_BY_USER_ERROR, AnnouncementRepository
from repositories.users import UserRepository
from services.announcements import AnnouncementService

ADMIN = 1
OK_USER, BLOCKER, FLAKY = 2, 3, 4


class _Users:
    async def require_superadmin(self, actor_user_id: int) -> User:
        return User(actor_user_id, "admin", "Admin", UserRole.SUPERADMIN, "now", "now", None)


class _Audit:
    clock = ClockProvider()

    async def write(self, **kwargs: object) -> None:
        return None


class _Bot:
    """BLOCKER always answers 403; FLAKY fails the first ``flaky_failures`` sends."""

    def __init__(self, *, flaky_failures: int = 1) -> None:
        self.copies: list[int] = []
        self.texts: list[int] = []
        self.flaky_failures = flaky_failures

    def _answer(self, chat_id: int) -> None:
        if chat_id == BLOCKER:
            raise TelegramForbiddenError(method=SimpleNamespace(), message="Forbidden: bot was blocked by the user")  # type: ignore[arg-type]
        if chat_id == FLAKY and self.flaky_failures > 0:
            self.flaky_failures -= 1
            raise TelegramBadRequest(method=SimpleNamespace(), message="Bad Request: something went wrong")  # type: ignore[arg-type]

    async def copy_message(self, *, chat_id: int, from_chat_id: int, message_id: int, reply_markup: object = None) -> None:
        self.copies.append(chat_id)
        self._answer(chat_id)

    async def send_message(self, *, chat_id: int, text: str, reply_markup: object = None) -> None:
        self.texts.append(chat_id)
        self._answer(chat_id)


@pytest.fixture
async def world(tmp_path: Path) -> AsyncIterator[tuple[Database, AnnouncementRepository, AnnouncementService]]:
    db = Database(tmp_path / "vpn.db")
    await db.connect()
    await db.bootstrap()
    users_repo = UserRepository(db)
    await users_repo.upsert_profile(TelegramUserProfile(ADMIN, "admin", "A"), UserRole.SUPERADMIN, "now")
    for user_id in (OK_USER, BLOCKER, FLAKY):
        await users_repo.upsert_profile(TelegramUserProfile(user_id, f"u{user_id}", "U"), UserRole.APPROVED_USER, "now")
    repo = AnnouncementRepository(db)
    service = AnnouncementService(
        users=_Users(),  # type: ignore[arg-type]
        users_repo=users_repo,
        announcements=repo,
        audit=_Audit(),  # type: ignore[arg-type]
        delay_seconds=0,
    )
    try:
        yield db, repo, service
    finally:
        await db.close()


async def _statuses(db: Database, batch_id: int) -> dict[int, tuple[str, str | None]]:
    rows = await db.conn.execute_fetchall(
        "SELECT user_id, status, error_text FROM announcement_deliveries WHERE announcement_id = ?", (batch_id,)
    )
    return {int(r["user_id"]): (str(r["status"]), r["error_text"]) for r in rows}


async def test_a_blocked_recipient_is_skipped_and_retry_leaves_it_alone(world: tuple[Database, AnnouncementRepository, AnnouncementService]) -> None:
    db, repo, service = world
    bot = _Bot(flaky_failures=1)

    result = await service.send_to_all(actor_user_id=ADMIN, bot=bot, from_chat_id=ADMIN, message_id=77)  # type: ignore[arg-type]

    assert result.announcement_id is not None
    assert result.blocked_user_ids == (BLOCKER,) and result.blocked == 1
    assert result.failed_user_ids == (FLAKY,)
    assert BLOCKER not in result.failed_user_ids and BLOCKER not in result.skipped_user_ids
    statuses = await _statuses(db, result.announcement_id)
    assert statuses[BLOCKER] == ("skipped", BLOCKED_BY_USER_ERROR)
    assert statuses[FLAKY][0] == "failed"
    batch = await repo.get_batch(result.announcement_id)
    assert batch is not None and batch.status == "failed"
    assert (batch.skipped_count, batch.blocked_count, batch.failed_count) == (1, 1, 1)

    # «Повторить»: only the failed delivery is sent again, never the blocked one.
    bot.copies.clear()
    retry = await service.resume_batch(
        actor_user_id=ADMIN, bot=bot, announcement_id=result.announcement_id, retry_failed=True  # type: ignore[arg-type]
    )
    assert bot.copies == [FLAKY]
    assert retry.blocked_user_ids == (BLOCKER,)
    assert retry.failed_user_ids == ()
    finished = await repo.get_batch(result.announcement_id)
    # A blocked recipient does not keep the batch «failed».
    assert finished is not None and finished.status == "completed"
    assert finished.blocked_count == 1


async def test_the_batch_card_counts_the_blocked_apart(world: tuple[Database, AnnouncementRepository, AnnouncementService]) -> None:
    _db, repo, service = world
    batch = await repo.create_batch(
        actor_user_id=ADMIN, from_chat_id=ADMIN, message_id=77,
        recipient_ids=[OK_USER, BLOCKER, FLAKY], now="2026-05-08T10:00:00+00:00",
    )
    await repo.mark_delivery(batch.id, OK_USER, "skipped", "2026-05-08T10:01:00+00:00", "recipient no longer eligible")
    await repo.mark_delivery(batch.id, BLOCKER, "skipped", "2026-05-08T10:01:00+00:00", BLOCKED_BY_USER_ERROR)
    await repo.refresh_batch_counts(batch.id, "2026-05-08T10:02:00+00:00")
    await repo.set_batch_status(batch.id, "failed", "2026-05-08T10:02:00+00:00")

    (listed,) = await service.list_incomplete_batches(ADMIN)
    assert (listed.skipped_count, listed.blocked_count) == (2, 1)

    with i18n.use_locale("ru"):
        text = announcement_batches_text([listed])
    assert "Рассылка #" in text
    assert "Пропущено: 1" in text
    assert "Заблокировали бота: 1" in text
    assert "В очереди: 1" in text
    with i18n.use_locale("en"):
        text = announcement_batches_text([listed])
    assert "Skipped: 1" in text and "Blocked the bot: 1" in text and "Queued: 1" in text
    assert "Created:" in text and "Updated:" in text


async def test_only_blocked_recipients_leave_the_batch_completed(world: tuple[Database, AnnouncementRepository, AnnouncementService]) -> None:
    _db, repo, service = world
    batch = await repo.create_batch(
        actor_user_id=ADMIN, from_chat_id=ADMIN, message_id=77, recipient_ids=[BLOCKER], now="2026-05-08T10:00:00+00:00",
    )

    result = await service.resume_batch(actor_user_id=ADMIN, bot=_Bot(), announcement_id=batch.id, retry_failed=False)  # type: ignore[arg-type]

    assert result.blocked == 1 and result.failed == 0
    stored = await repo.get_batch(batch.id)
    assert stored is not None and stored.status == "completed"


async def test_the_text_broadcast_counts_the_blocked_apart(world: tuple[Database, AnnouncementRepository, AnnouncementService]) -> None:
    _db, _repo, service = world
    bot = _Bot(flaky_failures=1)

    stages = StageLog()
    result = await service.send_text_to_all(actor_user_id=ADMIN, bot=bot, text="maintenance", on_stage=stages)  # type: ignore[arg-type]
    assert stages == [("send", number, 4) for number in range(4)]

    assert result.blocked_user_ids == (BLOCKER,)
    assert result.failed_user_ids == (FLAKY,) and result.failed == 1
    assert result.delivered_user_ids == (ADMIN, OK_USER)


async def test_a_text_as_a_function_is_read_in_every_recipients_language(
    world: tuple[Database, AnnouncementRepository, AnnouncementService],
) -> None:
    """«Включены технические работы» in the language of the reader, not of the admin (docs/user-texts.md)."""
    db, _repo, service = world
    await db.conn.execute("UPDATE users SET language = 'en' WHERE telegram_user_id = ?", (OK_USER,))
    await db.conn.commit()
    said: dict[int, str] = {}

    class Reader(_Bot):
        async def send_message(self, *, chat_id: int, text: str, reply_markup: object = None) -> None:
            said[chat_id] = text
            await super().send_message(chat_id=chat_id, text=text, reply_markup=reply_markup)

    with i18n.use_locale("ru"):
        await service.send_text_to_all(  # type: ignore[arg-type]
            actor_user_id=ADMIN, bot=Reader(), text=lambda: i18n.t("menu_footer"))
    assert said[ADMIN] == i18n.ru.STRINGS["menu_footer"] and said[OK_USER] == i18n.en.STRINGS["menu_footer"]


async def test_a_403_is_not_retried(world: tuple[Database, AnnouncementRepository, AnnouncementService]) -> None:
    _db, _repo, service = world
    bot = _Bot()

    sent, error = await service._copy_message(bot, BLOCKER, ADMIN, 77)  # type: ignore[arg-type]

    assert (sent, error) == (False, BLOCKED_BY_USER_ERROR)
    assert bot.copies == [BLOCKER]


async def test_the_cancellation_check_reads_the_status_alone(
    world: tuple[Database, AnnouncementRepository, AnnouncementService], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The send loop checks for a cancel before every recipient; that check must not load the
    batch with its ``blocked_count`` (a count over the skipped deliveries), or a broadcast with
    many blocked recipients does work quadratic in their number."""
    db, repo, service = world
    users_repo = UserRepository(db)
    extra = list(range(100, 130))
    for user_id in extra:
        await users_repo.upsert_profile(TelegramUserProfile(user_id, f"u{user_id}", "U"), UserRole.APPROVED_USER, "now")
    loads: list[int] = []
    real_get_batch = repo.get_batch

    async def counting_get_batch(announcement_id: int) -> object:
        loads.append(announcement_id)
        return await real_get_batch(announcement_id)

    monkeypatch.setattr(repo, "get_batch", counting_get_batch)

    result = await service.send_to_all(actor_user_id=ADMIN, bot=_Bot(flaky_failures=0), from_chat_id=ADMIN, message_id=77)  # type: ignore[arg-type]

    assert result.announcement_id is not None
    assert len(result.delivered_user_ids) > len(extra)
    # A handful of loads for the whole broadcast, not one per recipient.
    assert len(loads) < 5, loads
    assert await repo.get_batch_status(result.announcement_id) == "completed"
    assert await repo.get_batch_status(10_000) is None
