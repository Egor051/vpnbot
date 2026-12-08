"""«🌐 Смена IP» screens (bot/handlers/admin_ipchange.py, bot/ipchange_views.py).

On the real IpChangeService of tests/test_ip_change.py (the fallback mode's world): what
the superadmin sees, what each button starts — and that every change is behind TOTP.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from types import SimpleNamespace
from typing import Any

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from test_admin_fallback_ui import FakeCallback, FakeMessage, _callbacks
from test_fallback_mode import MAIN, Fallback
from test_ip_change import NEW, FakeBot, FakeShell, FakeWizard, _key, _run, _user, ip_world, prod_world
from test_relay import ADMIN

from bot.fsm.states import IpChangeStates
from bot.handlers import admin_ipchange
from bot.wizard_views import final_keyboard, menu_keyboard
from i18n import t
from services.ip_change import META_EXPECTED, META_NOTICE

pytestmark = pytest.mark.timeout(60)


class Wizard(FakeWizard):
    def __init__(self) -> None:
        super().__init__()
        self.lock = asyncio.Lock()
        self.started: list[dict[str, object]] = []

    def exclusive(self) -> asyncio.Lock:
        return self.lock

    async def start(self, actor: int, mode: str, params: dict[str, object], **kw: Any) -> Any:
        self.started.append(dict(params))
        return await super().start(actor, mode, params, **kw)


class Totp:
    def __init__(self) -> None:
        self.elevated = False

    async def is_enabled(self, user_id: int) -> bool:
        return True

    def is_elevated(self, user_id: int) -> bool:
        return self.elevated


def _fsm() -> FSMContext:
    return FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=ADMIN, user_id=ADMIN))


@pytest.fixture(autouse=True)
def _private_chat(monkeypatch: pytest.MonkeyPatch) -> None:
    async def yes(*_: Any) -> bool:
        return True

    monkeypatch.setattr(admin_ipchange, "ensure_private_callback", yes)
    monkeypatch.setattr(admin_ipchange, "ensure_private_message", yes)


@pytest.fixture
async def ui(tmp_path: Any) -> Any:
    world = await Fallback(tmp_path).start()
    wizard = Wizard()
    service = ip_world(world, shell=FakeShell(addresses=(NEW,)), egress=[NEW], wizard=wizard)
    totp = Totp()
    services = SimpleNamespace(ip_change=service, wizard=wizard, users=world.service.users, totp=totp,
                               settings=world.settings, fallback=world.service)
    yield SimpleNamespace(world=world, wizard=wizard, service=service, services=services, totp=totp)
    await world.close()


async def test_the_screen_shows_the_drift_and_offers_the_plan(ui: Any) -> None:
    await ui.world.db.set_meta(META_EXPECTED, MAIN)
    callback = FakeCallback("ipc:menu")
    await admin_ipchange.ipchange_menu(callback, _fsm(), ui.services)  # type: ignore[arg-type]
    text, markup = callback.message.edits[-1]
    assert MAIN in text and NEW in text and t("ipc_links_ip") in text
    buttons = _callbacks(markup)
    assert buttons[:2] == [f"ipc:plan:{NEW}", f"ipc:accept:{NEW}"]
    assert {"ipc:new", "ipc:links", "ipc:menu", "wiz:menu"} <= set(buttons)


async def test_the_plan_button_is_behind_totp_then_starts_the_run(ui: Any) -> None:
    await ui.world.db.set_meta(META_EXPECTED, MAIN)
    callback = FakeCallback(f"ipc:plan:{NEW}")
    await admin_ipchange.ipchange_plan(callback, _fsm(), ui.services)  # type: ignore[arg-type]
    assert ui.wizard.started == [], "the code first"
    assert any(t("totp_gate_prompt", action=t("dangerous_wizard_ipchange")) in a for a, _ in callback.message.answers)
    ui.totp.elevated = True
    callback = FakeCallback(f"ipc:plan:{NEW}")
    await admin_ipchange.ipchange_plan(callback, _fsm(), ui.services)  # type: ignore[arg-type]
    assert ui.wizard.started == [{"old": MAIN, "new": NEW}]
    text, _markup = callback.message.edits[-1]
    assert t("wizard_mode_ipchange") in text


async def test_a_typed_address_starts_the_run_and_junk_is_refused(ui: Any) -> None:
    ui.totp.elevated = True
    await ui.world.db.set_meta(META_EXPECTED, MAIN)
    state = _fsm()
    await admin_ipchange.ipchange_new(FakeCallback("ipc:new"), state, ui.services)  # type: ignore[arg-type]
    assert await state.get_state() == IpChangeStates.new_ip.state
    junk = FakeMessage("203.0.113.256")
    await admin_ipchange.ipchange_new_input(junk, state, ui.services)  # type: ignore[arg-type]
    assert ui.wizard.started == [] and await state.get_state() == IpChangeStates.new_ip.state
    message = FakeMessage("203.0.113.60")
    await admin_ipchange.ipchange_new_input(message, state, ui.services)  # type: ignore[arg-type]
    assert ui.wizard.started == [{"old": MAIN, "new": "203.0.113.60"}]
    assert await state.get_state() is None


async def test_accepting_the_new_address_quiets_the_detector(ui: Any) -> None:
    ui.totp.elevated = True
    await ui.world.db.set_meta(META_EXPECTED, MAIN)
    callback = FakeCallback(f"ipc:accept:{NEW}")
    await admin_ipchange.ipchange_accept(callback, _fsm(), ui.services)  # type: ignore[arg-type]
    assert await ui.service.expected() == NEW
    _text, markup = callback.message.edits[-1]
    assert f"ipc:plan:{NEW}" not in _callbacks(markup)


async def test_the_notice_is_confirmed_then_sent_in_the_background(ui: Any) -> None:
    ui.totp.elevated = True
    await prod_world(ui.world)
    owner = await _user(ui.world, 801)
    key = await _key(ui.world, owner, "xray")
    spec = {"reason": "ip", "run": 1, "old": MAIN, "new": NEW, "types": ["xray", "hysteria2"], "issued_before": None}
    await ui.world.db.set_meta(META_NOTICE, json.dumps(spec))
    users = FakeBot()
    ui.service.bot = users
    callback = FakeCallback("ipc:notify")
    await admin_ipchange.ipchange_notify(callback, ui.services)  # type: ignore[arg-type]
    text, markup = callback.message.edits[-1]
    assert t("ipc_notify_confirm", owners=1, keys=1) == text
    assert _callbacks(markup)[:2] == ["ipc:notify:go", "ipc:notify:drop"]
    admin = FakeBot()
    go = FakeCallback("ipc:notify:go")
    await admin_ipchange.ipchange_notify_go(go, _fsm(), ui.services, admin)  # type: ignore[arg-type]
    for task in list(admin_ipchange._SENDING):
        with contextlib.suppress(Exception):
            await task
    assert [chat for chat, _t, _m in users.sent] == [owner]
    assert f"key:open:{key}" in _callbacks(users.sent[0][2])
    assert admin.sent and t("ipc_notice_sent", owners=1, keys=1, sent=1, failed=0) == admin.sent[0][1]
    assert await ui.world.db.get_meta(META_NOTICE) == "", "sent once"


def test_the_wizard_shows_the_screen_and_the_report_leads_back_to_it() -> None:
    assert "ipc:menu" in _callbacks(menu_keyboard(active=None, daily=False))
    report = final_keyboard(_run(state="succeeded"))
    assert "ipc:menu" in _callbacks(report)


async def test_a_failed_broadcast_is_reported_in_its_own_words_and_never_raises_out_of_the_task() -> None:
    """Z06-004: the failure report showed only the class name, and a report that could not be
    sent either raised out of the background task."""
    from bot.handlers import admin_domain, admin_rotation
    from services.ip_change import IpChangeError

    class Busy:
        async def send_notice(self, *_: Any) -> Any:
            raise IpChangeError("рассылка уже идёт", key="ipc_notice_busy")

    class Unreachable(FakeBot):
        async def send_message(self, chat_id: int, text: str, reply_markup: Any = None, **_: Any) -> None:
            raise RuntimeError("Forbidden: bot was blocked by the user")

    async def busy_job() -> str:
        raise IpChangeError("рассылка уже идёт", key="ipc_notice_busy")

    want = t("ipc_notice_failed", error=t("ipc_notice_busy"))
    for bot in (FakeBot(), Unreachable()):
        admin_ipchange._send_in_background(bot, ADMIN, Busy(), ADMIN, None)  # type: ignore[arg-type]
        admin_domain._send_in_background(bot, ADMIN, Busy(), ADMIN)  # type: ignore[arg-type]
        admin_rotation._in_background(bot, ADMIN, job=busy_job())  # type: ignore[arg-type]
        tasks = [*admin_ipchange._SENDING, *admin_domain._SENDING, *admin_rotation._SENDING]
        done = await asyncio.gather(*tasks, return_exceptions=True)
        assert done == [None] * 3, "the task ends quietly"
        if not isinstance(bot, Unreachable):
            assert [text for _c, text, _m in bot.sent] == [want] * 3
