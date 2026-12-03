"""Role actions on the user card refuse targets their button does not fit.

Audit Z02-001: «Одобрить» (admin:userapprove) is ungated by TOTP on purpose — it is
the routine approval of a PENDING user — but it called set_role(APPROVED_USER) for
any role, so a stale or crafted button unblocked a blocked user or demoted a
moderator past the TOTP gates of those actions. Audit Z02-007: the moderator toggle
made a blocked or pending user a moderator.
"""

import asyncio
from types import SimpleNamespace

import pytest

from bot.handlers.admin import admin_set_moderator, admin_set_moderator_confirm, admin_user_approve
from i18n import t
from models.dto import User
from models.enums import UserRole

ACTOR_ID = 1
TARGET_ID = 200


class _Callback:
    def __init__(self, data: str) -> None:
        self.from_user = SimpleNamespace(id=ACTOR_ID, username="admin", first_name="Admin")
        self.message = SimpleNamespace(message_id=1)
        self.data = data
        self.answers: list[tuple[str, bool | None]] = []

    async def answer(self, text: str | None = None, show_alert: bool | None = None, **kwargs: object) -> None:
        self.answers.append((text or "", show_alert))


class _Users:
    def __init__(self, target_role: UserRole, blocked_at: str | None = None) -> None:
        self.target = User(TARGET_ID, "target", "Target", target_role, "now", "now", blocked_at)
        self.set_role_calls: list[UserRole] = []

    async def require_superadmin(self, telegram_user_id: int) -> User:
        return User(telegram_user_id, "admin", "Admin", UserRole.SUPERADMIN, "now", "now", None)

    async def get_user(self, telegram_user_id: int) -> User:
        return self.target

    async def set_role(self, actor_user_id: int, target_user_id: int, role: UserRole) -> None:
        self.set_role_calls.append(role)


class _TrialAccess:
    async def can_request_trial(self, user_id: int) -> bool:
        return True


async def _allow_private(*args: object, **kwargs: object) -> bool:
    return True


def _services(users: _Users) -> SimpleNamespace:
    return SimpleNamespace(users=users, trial_access=_TrialAccess())


@pytest.fixture
def edits(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    captured: list[str] = []

    async def fake_edit(message: object, text: str, **kwargs: object) -> None:
        captured.append(text)

    monkeypatch.setattr("bot.handlers.admin.ensure_private_callback", _allow_private)
    monkeypatch.setattr("bot.handlers.admin.safe_edit_message_text", fake_edit)
    return captured


@pytest.mark.parametrize(
    ("role", "blocked_at"),
    [
        (UserRole.BLOCKED_USER, "2026-01-01T00:00:00+00:00"),
        (UserRole.MODERATOR, None),
        (UserRole.APPROVED_USER, None),
    ],
)
def test_user_approve_refuses_a_target_that_is_not_pending(edits: list[str], role: UserRole, blocked_at: str | None) -> None:
    users = _Users(role, blocked_at)
    asyncio.run(admin_user_approve(_Callback(f"admin:userapprove:{TARGET_ID}"), _services(users)))  # type: ignore[arg-type]
    assert users.set_role_calls == []
    assert edits == [t("user_role_changed_since")]


def test_user_approve_approves_a_pending_user(edits: list[str]) -> None:
    users = _Users(UserRole.PENDING_USER)
    asyncio.run(admin_user_approve(_Callback(f"admin:userapprove:{TARGET_ID}"), _services(users)))  # type: ignore[arg-type]
    assert users.set_role_calls == [UserRole.APPROVED_USER]
    assert edits == [t("user_approved_msg")]


@pytest.mark.parametrize(
    ("role", "blocked_at"),
    [
        (UserRole.BLOCKED_USER, "2026-01-01T00:00:00+00:00"),
        (UserRole.PENDING_USER, None),
    ],
)
def test_set_moderator_refuses_blocked_or_pending_target(edits: list[str], role: UserRole, blocked_at: str | None) -> None:
    users = _Users(role, blocked_at)
    asyncio.run(admin_set_moderator(_Callback(f"admin:setmoderator:{TARGET_ID}:ok"), _services(users)))  # type: ignore[arg-type]
    assert users.set_role_calls == []
    assert edits == [t("user_role_changed_since")]


def test_set_moderator_confirm_refuses_blocked_target(edits: list[str]) -> None:
    users = _Users(UserRole.BLOCKED_USER, "2026-01-01T00:00:00+00:00")
    asyncio.run(admin_set_moderator_confirm(_Callback(f"admin:setmoderator:{TARGET_ID}"), _services(users)))  # type: ignore[arg-type]
    assert edits == [t("user_role_changed_since")]


@pytest.mark.parametrize(
    ("role", "expected"),
    [
        (UserRole.APPROVED_USER, UserRole.MODERATOR),
        (UserRole.MODERATOR, UserRole.APPROVED_USER),
    ],
)
def test_set_moderator_toggles_approved_and_moderator(edits: list[str], role: UserRole, expected: UserRole) -> None:
    users = _Users(role)
    asyncio.run(admin_set_moderator(_Callback(f"admin:setmoderator:{TARGET_ID}:ok"), _services(users)))  # type: ignore[arg-type]
    assert users.set_role_calls == [expected]
