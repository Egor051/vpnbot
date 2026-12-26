"""«🌐 Смена домена» screens (bot/handlers/admin_domain.py, bot/domain_views.py).

On the real DomainChangeService of tests/test_domain_change.py (the fallback mode's world):
what the superadmin sees — the counter during the grace, the separate confirmation of
«Завершить» with its warning — what each button starts, and that every change is behind TOTP.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from test_admin_fallback_ui import FakeCallback, FakeMessage, _callbacks
from test_domain_change import NEW, OLD, FakeRunner, world
from test_fallback_mode import ZONE, Fallback
from test_ip_change import FakeWizard
from test_relay import ADMIN

from bot.domain_views import counter_lines, finish_confirm_text
from bot.fsm.states import DomainStates
from bot.handlers import admin_domain
from bot.totp_gate import DANGEROUS_ACTIONS
from bot.wizard_views import final_keyboard, menu_keyboard
from i18n import t
from services.domain_change import META_SNI_COUNTS, META_STATE, META_SUB_HOSTS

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

    monkeypatch.setattr(admin_domain, "ensure_private_callback", yes)
    monkeypatch.setattr(admin_domain, "ensure_private_message", yes)


@pytest.fixture
async def ui(tmp_path: Any) -> Any:
    fb = await Fallback(tmp_path).start(hysteria2_sni=OLD, xray_sni=OLD)
    wizard = Wizard()
    service = world(fb, wizard=wizard, runner=FakeRunner({}))
    totp = Totp()
    services = SimpleNamespace(domain_change=service, wizard=wizard, users=fb.service.users, totp=totp,
                               settings=fb.settings)
    yield SimpleNamespace(world=fb, wizard=wizard, service=service, services=services, totp=totp)
    await fb.close()


async def _grace(ui: Any) -> None:
    await ui.world.db.set_meta(META_STATE, json.dumps({"state": "grace", "old": OLD, "new": NEW, "zone": ZONE,
                                                       "since": "2026-11-28T09:00:00+00:00", "run": 3}))
    await ui.world.db.set_meta(META_SNI_COUNTS, json.dumps({"2026-11-29": {OLD: 12, NEW: 30}, "2026-11-30": {OLD: 4}}))
    await ui.world.db.set_meta(META_SUB_HOSTS, json.dumps({"2026-11-30": {OLD: ["a", "b"], NEW: ["c"]}}))


def test_the_mode_is_dangerous_and_in_the_wizard() -> None:
    assert {"wizard_domain", "domain_finish", "domain_notice"} <= set(DANGEROUS_ACTIONS)
    assert "dom:menu" in _callbacks(menu_keyboard(active=None, daily=False))
    run = SimpleNamespace(id=5, mode="domain", state="succeeded", active=False, params={})
    assert "dom:menu" in _callbacks(final_keyboard(run))  # type: ignore[arg-type]


async def test_without_a_grace_the_screen_offers_the_new_domain(ui: Any) -> None:
    callback = FakeCallback("dom:menu")
    await admin_domain.domain_menu(callback, _fsm(), ui.services)  # type: ignore[arg-type]
    text, markup = callback.message.edits[-1]
    assert OLD in text and t("dom_no_grace") in text
    buttons = _callbacks(markup)
    assert "dom:new" in buttons and "dom:finish" not in buttons


async def test_the_new_domain_is_behind_totp_then_typed(ui: Any) -> None:
    state = _fsm()
    callback = FakeCallback("dom:new")
    await admin_domain.domain_new(callback, state, ui.services)  # type: ignore[arg-type]
    assert await state.get_state() != DomainStates.new_domain.state, "the code first"
    assert any(t("totp_gate_prompt", action=t("dangerous_wizard_domain")) in a for a, _ in callback.message.answers)
    ui.totp.elevated = True
    await admin_domain.domain_new(FakeCallback("dom:new"), state, ui.services)  # type: ignore[arg-type]
    assert await state.get_state() == DomainStates.new_domain.state
    await admin_domain.domain_new_input(FakeMessage("not a name"), state, ui.services)  # type: ignore[arg-type]
    assert ui.wizard.started == []
    await admin_domain.domain_new_input(FakeMessage(NEW.upper() + "."), state, ui.services)  # type: ignore[arg-type]
    assert ui.wizard.started == [{"stage": "add", "old": OLD, "new": NEW, "zone": ZONE}]
    assert await state.get_state() is None


async def test_the_grace_screen_shows_the_counter_and_what_it_does_not_see(ui: Any) -> None:
    await _grace(ui)
    callback = FakeCallback("dom:menu")
    await admin_domain.domain_menu(callback, _fsm(), ui.services)  # type: ignore[arg-type]
    text, markup = callback.message.edits[-1]
    assert t("dom_counter_day", day="2026-11-29", xo=12, xn=30, so=0, sn=0) in text
    assert t("dom_counter_day", day="2026-11-30", xo=4, xn=0, so=2, sn=1) in text
    assert t("dom_counter_blind") in text
    assert "dom:finish" in _callbacks(markup) and "dom:new" not in _callbacks(markup)


async def test_finish_asks_its_own_confirmation_with_the_counter_then_totp(ui: Any) -> None:
    await _grace(ui)
    callback = FakeCallback("dom:finish")
    await admin_domain.domain_finish(callback, ui.services)  # type: ignore[arg-type]
    text, markup = callback.message.edits[-1]
    assert t("dom_finish_counts", days=3, xo=16, so=2, keys=0, owners=0) in text
    assert t("dom_finish_warn_users") in text, "someone still comes with the old name"
    assert _callbacks(markup)[0] == "dom:finish:go"
    assert ui.wizard.started == [], "the confirmation screen starts nothing"
    go = FakeCallback("dom:finish:go")
    await admin_domain.domain_finish_go(go, _fsm(), ui.services)  # type: ignore[arg-type]
    assert ui.wizard.started == [], "the code first"
    assert any(t("totp_gate_prompt", action=t("dangerous_domain_finish")) in a for a, _ in go.message.answers)
    ui.totp.elevated = True
    await admin_domain.domain_finish_go(FakeCallback("dom:finish:go"), _fsm(), ui.services)  # type: ignore[arg-type]
    assert ui.wizard.started == [{"stage": "finish", "old": OLD, "new": NEW, "zone": ZONE}]


async def test_the_counter_lines_say_when_xray_logs_no_sni() -> None:
    from services.domain_change import Counter

    lines = counter_lines(Counter(days=(), keys_old=3, owners_old=2, loglevel="warning"), OLD, NEW)
    assert t("dom_counter_empty") in lines and t("dom_counter_loglevel", level=f"<code>{'warning'}</code>") in lines
    overview = SimpleNamespace(state={"old": OLD, "new": NEW}, counter=None)
    assert "dom_finish" not in finish_confirm_text(overview)  # type: ignore[arg-type]


async def test_the_menu_and_finish_answer_the_callback_before_the_slow_overview(ui: Any) -> None:
    """Z06-017 (a): the overview refreshes the old-domain counters, which can take
    longer than Telegram waits for the answer; the answer goes first."""
    await _grace(ui)
    order: list[str] = []
    real_overview = ui.service.overview

    async def slow_overview(*args: Any, **kwargs: Any) -> Any:
        order.append("overview")
        return await real_overview(*args, **kwargs)

    ui.service.overview = slow_overview
    for data, handler in (("dom:menu", admin_domain.domain_menu), ("dom:finish", admin_domain.domain_finish)):
        order.clear()
        callback = FakeCallback(data)
        real_answer = callback.answer

        async def answer(*args: Any, _real: Any = real_answer, **kwargs: Any) -> None:
            order.append("answer")
            await _real(*args, **kwargs)

        callback.answer = answer  # type: ignore[method-assign]
        if handler is admin_domain.domain_menu:
            await handler(callback, _fsm(), ui.services)  # type: ignore[operator]
        else:
            await handler(callback, ui.services)  # type: ignore[operator]
        assert order[:2] == ["answer", "overview"], data
        assert callback.message.edits, data


async def test_finish_without_a_grace_alerts_before_any_overview(ui: Any) -> None:
    calls: list[str] = []

    async def overview(*args: Any, **kwargs: Any) -> Any:
        calls.append("overview")
        raise AssertionError("no overview without a grace")

    ui.service.overview = overview
    callback = FakeCallback("dom:finish")
    await admin_domain.domain_finish(callback, ui.services)  # type: ignore[arg-type]
    assert callback.alerts == [(t("dom_err_no_grace"), True)]
    assert calls == []
