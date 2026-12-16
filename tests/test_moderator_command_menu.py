"""Z02-024: a moderator gets the /moderator command menu in their own chat.

The menu follows the role: published (BotCommandScopeChat, default + ru + en)
when the role is given, deleted when it is taken or the moderator is blocked,
and published at startup for every current moderator, paged and paced for
Telegram's flood limits. Superadmins keep their admin menu untouched.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiogram.exceptions import TelegramRetryAfter

import bot.commands as commands
from bot.commands import clear_moderator_commands, publish_moderator_commands, publish_moderator_menus
from bot.handlers.admin import admin_set_moderator
from db.database import Database
from models.dto import TelegramUserProfile, User
from models.enums import UserRole
from repositories.users import UserRepository

ADMIN = 1


class _Bot:
    def __init__(self, *, flood: list[int] | None = None) -> None:
        self.set_calls: list[tuple[int, str | None, list[str]]] = []
        self.delete_calls: list[tuple[int, str | None]] = []
        self.flood = list(flood or [])

    async def set_my_commands(self, commands: list[Any], scope: Any, language_code: str | None = None) -> None:
        if self.flood:
            raise TelegramRetryAfter(method=SimpleNamespace(), message="flood", retry_after=self.flood.pop(0))  # type: ignore[arg-type]
        self.set_calls.append((scope.chat_id, language_code, [c.command for c in commands]))

    async def delete_my_commands(self, scope: Any, language_code: str | None = None) -> None:
        self.delete_calls.append((scope.chat_id, language_code))


def _settings() -> SimpleNamespace:
    return SimpleNamespace(admin_ids=frozenset({ADMIN}), bot_language="ru")


async def test_a_new_moderator_gets_the_moderator_menu_in_every_language() -> None:
    bot = _Bot()
    await publish_moderator_commands(bot, _settings(), 200)  # type: ignore[arg-type]
    assert [(chat, lang) for chat, lang, _ in bot.set_calls] == [(200, None), (200, "ru"), (200, "en")]
    for _chat, _lang, names in bot.set_calls:
        assert "moderator" in names and "start" in names
        assert "admin" not in names and "warp_split_add" not in names


async def test_a_removed_moderator_loses_the_chat_menu() -> None:
    bot = _Bot()
    await clear_moderator_commands(bot, _settings(), 200)  # type: ignore[arg-type]
    assert bot.delete_calls == [(200, None), (200, "ru"), (200, "en")]


async def test_a_superadmin_keeps_the_admin_menu() -> None:
    bot = _Bot()
    await publish_moderator_commands(bot, _settings(), ADMIN)  # type: ignore[arg-type]
    await clear_moderator_commands(bot, _settings(), ADMIN)  # type: ignore[arg-type]
    assert bot.set_calls == [] and bot.delete_calls == []


async def test_a_telegram_error_never_escapes() -> None:
    class Broken(_Bot):
        async def delete_my_commands(self, scope: Any, language_code: str | None = None) -> None:
            raise RuntimeError("network")

    await clear_moderator_commands(Broken(), _settings(), 200)  # type: ignore[arg-type]


@pytest.fixture
async def moderators(tmp_path: Path) -> Any:
    db = Database(tmp_path / "vpn.db")
    await db.connect()
    await db.bootstrap()
    repo = UserRepository(db)
    for user_id, role in {ADMIN: UserRole.MODERATOR, 200: UserRole.MODERATOR, 300: UserRole.APPROVED_USER,
                          400: UserRole.MODERATOR, 500: UserRole.MODERATOR}.items():
        await repo.upsert_profile(TelegramUserProfile(user_id, f"u{user_id}", "U"), role, "now")
    await repo.set_role(500, UserRole.MODERATOR, "now", blocked_at="2026-01-01T00:00:00+00:00")
    try:
        yield repo
    finally:
        await db.close()


async def test_startup_publishes_every_current_moderator_in_pages(moderators: UserRepository, monkeypatch: pytest.MonkeyPatch) -> None:
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr(commands.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(commands, "_MODERATOR_PAGE", 1)  # one moderator per page
    bot = _Bot()

    published = await publish_moderator_menus(bot, _settings(), moderators.list_moderator_ids_after)  # type: ignore[arg-type]

    # The superadmin (also a moderator row), the approved user and the blocked
    # moderator get nothing.
    assert published == 2
    assert sorted({chat for chat, _lang, _names in bot.set_calls}) == [200, 400]
    # A pause after each moderator keeps the calls under the flood limit.
    assert sleeps == [commands._MODERATOR_PAUSE_SECONDS] * 2


async def test_startup_waits_out_one_flood_answer_and_stops_at_a_second(
    moderators: UserRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr(commands.asyncio, "sleep", fake_sleep)
    bot = _Bot(flood=[3])
    assert await publish_moderator_menus(bot, _settings(), moderators.list_moderator_ids_after) == 2  # type: ignore[arg-type]
    assert sleeps[0] == 3

    sleeps.clear()
    stubborn = _Bot(flood=[3, 3])
    assert await publish_moderator_menus(stubborn, _settings(), moderators.list_moderator_ids_after) == 0  # type: ignore[arg-type]
    assert stubborn.set_calls == []

    too_long = _Bot(flood=[commands._MAX_FLOOD_WAIT_SECONDS + 1])
    assert await publish_moderator_menus(too_long, _settings(), moderators.list_moderator_ids_after) == 0  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("role", "published", "cleared"),
    [(UserRole.APPROVED_USER, True, False), (UserRole.MODERATOR, False, True)],
    ids=["assign", "remove"],
)
def test_the_role_toggle_moves_the_menu(monkeypatch: pytest.MonkeyPatch, role: UserRole, published: bool, cleared: bool) -> None:
    async def allow(*args: object, **kwargs: object) -> bool:
        return True

    async def fake_edit(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr("bot.handlers.admin.ensure_private_callback", allow)
    monkeypatch.setattr("bot.handlers.admin.safe_edit_message_text", fake_edit)
    monkeypatch.setattr("bot.handlers.admin.require_totp", allow)

    class Users:
        async def require_superadmin(self, user_id: int) -> User:
            return User(user_id, "a", "A", UserRole.SUPERADMIN, "now", "now", None)

        async def get_user(self, user_id: int) -> User:
            return User(user_id, "t", "T", role, "now", "now", None)

        async def set_role(self, *args: object) -> None:
            return None

    class Trial:
        async def can_request_trial(self, user_id: int) -> bool:
            return True

    class Callback:
        from_user = SimpleNamespace(id=ADMIN, username="a", first_name="A")
        message = SimpleNamespace(message_id=1)
        data = "admin:setmoderator:200:ok"

        async def answer(self, *args: object, **kwargs: object) -> None:
            return None

    bot = _Bot()
    services = SimpleNamespace(users=Users(), trial_access=Trial(), settings=_settings())
    asyncio.run(admin_set_moderator(Callback(), services, bot=bot))  # type: ignore[arg-type]
    assert bool(bot.set_calls) is published
    assert bool(bot.delete_calls) is cleared


async def test_startup_goes_on_after_one_chat_fails(moderators: UserRepository, monkeypatch: pytest.MonkeyPatch) -> None:
    """A chat-specific refusal (a moderator who never opened the bot) skips that moderator only."""
    from aiogram.exceptions import TelegramBadRequest

    async def fake_sleep(seconds: float) -> None:
        return None

    monkeypatch.setattr(commands.asyncio, "sleep", fake_sleep)

    class OneChatGone(_Bot):
        async def set_my_commands(self, commands: list[Any], scope: Any, language_code: str | None = None) -> None:
            if scope.chat_id == 200:
                raise TelegramBadRequest(method=SimpleNamespace(), message="Bad Request: chat not found")  # type: ignore[arg-type]
            await super().set_my_commands(commands, scope, language_code)

    bot = OneChatGone()
    assert await publish_moderator_menus(bot, _settings(), moderators.list_moderator_ids_after) == 1  # type: ignore[arg-type]
    assert sorted({chat for chat, _lang, _names in bot.set_calls}) == [400]
