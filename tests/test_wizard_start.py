"""A run of the wizard and the message it lives in: bot/wizard_start.py, and «открыть запуск»."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from fake_timer import FakeTimer
from test_admin_wizard_handlers import UID, Callback, FakeWizard, Msg, wizard_run

from bot.handlers import admin_wizard
from bot.progress import SHOW_AFTER_SECONDS, working
from bot.wizard_start import run_title, start_run
from i18n import t

pytestmark = pytest.mark.timeout(30)


class _Typed(Msg):
    """A message of the user's: the answers under it are kept with the numbers they get."""

    def __init__(self) -> None:
        super().__init__()
        self.sent: list[Msg] = []

    async def answer(self, text: str, reply_markup: Any = None, **_: Any) -> Msg:
        child = Msg()
        child.message_id, child.edits = 20 + len(self.sent), [text]
        self.sent.append(child)
        return child


class _Wizard(FakeWizard):
    def __init__(self) -> None:
        super().__init__()
        self.attached: list[tuple[int, int, int]] = []
        self.told: list[tuple[int, int | None]] = []

    async def attach_message(self, *where: Any) -> None:
        assert self.lock.locked(), "nobody draws the run elsewhere meanwhile"
        self.attached.append(where)  # type: ignore[arg-type]

    async def begin(self, chat: int, message_id: int | None) -> Any:
        assert self.lock.locked()
        self.told.append((chat, message_id))
        return wizard_run(mode="site", message_id=message_id)


async def test_the_run_takes_the_message_of_the_button() -> None:
    wizard, screen = _Wizard(), Msg()
    async with working(screen, run_title("site"), "A") as view:  # type: ignore[arg-type]
        pass
    assert await start_run(view, wizard, wizard.begin, None, before="BEFORE\n\n")  # type: ignore[arg-type]
    assert wizard.told == [(UID, 10)] and wizard.attached == [], "it knew its message from the start"
    assert screen.answers == [] and len(screen.edits) == 1
    assert screen.edits[0].startswith("BEFORE\n\n") and t("wizard_mode_site") in screen.edits[0]


async def test_the_run_moves_into_the_message_its_preparations_were_shown_in(fake_timer: FakeTimer) -> None:
    wizard, typed = _Wizard(), _Typed()
    async with working(typed, run_title("site"), "A", reply=True) as view:  # type: ignore[arg-type]
        await fake_timer.parked(1)
        await fake_timer.advance(SHOW_AFTER_SECONDS)
    assert await start_run(view, wizard, wizard.begin, None)  # type: ignore[arg-type]
    assert wizard.told == [(UID, 20)] and wizard.attached == []
    assert len(typed.sent) == 1 and len(typed.sent[0].edits) == 2, "one message: the progress, then the run"


async def test_a_run_started_at_once_is_told_of_its_new_message() -> None:
    wizard, typed = _Wizard(), _Typed()
    async with working(typed, run_title("site"), "A", reply=True) as view:  # type: ignore[arg-type]
        pass
    assert await start_run(view, wizard, wizard.begin, None)  # type: ignore[arg-type]
    assert wizard.told == [(UID, None)] and wizard.attached == [(5, UID, 20)]
    assert len(typed.sent) == 1


async def test_another_run_is_said_and_nothing_starts() -> None:
    wizard, screen = _Wizard(), Msg()
    wizard.running = wizard_run(id=6, mode="update")
    async with working(screen, run_title("site"), "A") as view:  # type: ignore[arg-type]
        pass
    assert not await start_run(view, wizard, wizard.begin, None)  # type: ignore[arg-type]
    assert wizard.told == [] and screen.edits == [t("wizard_already_running", id=6, mode=t("wizard_mode_update"))]


@pytest.mark.parametrize("over, moves", [
    ({}, True),
    ({"chat_id": None}, True),
    ({"chat_id": UID + 1, "started_by": UID + 1}, False),
    ({"origin": "scheduled"}, False),
    ({"active": False, "state": "succeeded"}, False),
    ({"plan_ready": True, "state": "planned"}, False),
], ids=["own", "own_without_a_chat", "another_admins", "scheduled", "over", "waits_for_a_yes"])
async def test_a_run_opened_again_goes_on_in_that_message(
    over: dict[str, Any], moves: bool, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def private(*_: Any) -> bool:
        return True

    monkeypatch.setattr(admin_wizard, "ensure_private_callback", private)
    wizard = _Wizard()
    wizard.planned = wizard_run(**over)

    class Users:
        async def require_superadmin(self, _user_id: int) -> None:
            return None

    callback = Callback("wiz:run:5")
    await admin_wizard.wizard_run_card(callback, SimpleNamespace(wizard=wizard, users=Users()))  # type: ignore[arg-type]
    assert wizard.attached == ([(5, UID, 10)] if moves else [])
    assert len(callback.message.edits) == 1
