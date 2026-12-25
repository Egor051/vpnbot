"""The switched DNS names' screens, «🛡 Отказоустойчивость» → «⚙️ Дополнительно»
(bot/handlers/admin_fallback.py, bot/fallback.py; the section itself: tests/test_resilience_ui.py).

Driven against the real FallbackService of tests/test_fallback_mode.py (SQLite,
the in-memory Cloudflare, the spare's fake agent): what the admin sees, what each
button does, and — above all — that the DNS API token typed into the chat is
deleted at once and never echoed back.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import InlineKeyboardMarkup
from relay_world import CertNames
from test_fallback_mode import SPARE, MAIN, ORIGIN, TOKEN, ZONE, Fallback, _ready
from test_ip_change import ip_world
from test_relay import ADMIN

from bot.fallback import names_text, preflight_text, report_text
from bot.fsm.states import AdminFallbackStates
from bot.handlers import admin_fallback, admin_ipchange, admin_resilience
from bot.ipchange_views import name_tag as ipc_tag
from bot.keyboards.admin_fallback import name_tag, names_keyboard
from bot.keyboards.admin_relays import relay_card_keyboard, relays_list_keyboard
from bot.resilience import relays_list_line
from i18n import t
from services.fallback import NameResult, Preflight, PreflightItem, SwitchReport
from services.relay_failover import RelayFailoverService

pytestmark = pytest.mark.timeout(60)


class FakeMessage:
    def __init__(self, text: str = "", message_id: int = 10) -> None:
        self.text = text
        self.message_id = message_id
        self.chat = SimpleNamespace(id=ADMIN, type="private")
        self.from_user = SimpleNamespace(id=ADMIN, username="admin")
        self.answers: list[tuple[str, Any]] = []
        self.edits: list[tuple[str, Any]] = []
        self.deleted = False
        self.children: list[FakeMessage] = []

    async def answer(self, text: str, reply_markup: Any = None, **_: Any) -> FakeMessage:
        self.answers.append((text, reply_markup))
        child = FakeMessage(message_id=self.message_id + 1 + len(self.children))
        self.children.append(child)
        return child

    async def edit_text(self, text: str, reply_markup: Any = None, **_: Any) -> None:
        self.edits.append((text, reply_markup))

    async def delete(self) -> None:
        self.deleted = True

    def everything(self) -> str:
        texts = [t for t, _ in self.answers] + [t for t, _ in self.edits]
        texts += [child.everything() for child in self.children]
        return "\n".join(texts)


class FakeCallback:
    def __init__(self, data: str) -> None:
        self.data = data
        self.from_user = SimpleNamespace(id=ADMIN, username="admin")
        self.message = FakeMessage()
        self.alerts: list[tuple[str | None, bool | None]] = []

    async def answer(self, text: str | None = None, show_alert: bool | None = None, **_: Any) -> None:
        self.alerts.append((text, show_alert))


def _fsm() -> FSMContext:
    return FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=ADMIN, user_id=ADMIN))


class _Failover(RelayFailoverService):
    """The relays' half with nothing pushed to them (that: tests/test_relay_failover_service.py)."""

    async def set_origin(self, actor: int, name: str, **stages: Any) -> Any:
        return await self.fallback.prepare_origin(actor, name, **stages)


def _failover(world: Fallback) -> _Failover:
    return _Failover(relays_repo=world.relays_repo, relays=world.relay_service, fallback=world.service, dns=world.dns_service,
                     users=world.service.users, audit=world.audit, clock=world.service.clock,  # type: ignore[arg-type]
                     settings=world.settings, coverage=CertNames([ZONE, f"*.{ZONE}"]))  # type: ignore[arg-type]


def _services(world: Fallback) -> Any:
    return SimpleNamespace(fallback=world.service, users=world.service.users, totp=None, settings=world.settings,
                           relay_failover=_failover(world))


def _callbacks(markup: InlineKeyboardMarkup) -> list[str]:
    return [str(button.callback_data) for row in markup.inline_keyboard for button in row]


@pytest.fixture(autouse=True)
def _private_chat(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fakes are not aiogram Messages; the private-chat guard is tested elsewhere."""

    async def yes(*_: Any) -> bool:
        return True

    monkeypatch.setattr(admin_fallback, "ensure_private_callback", yes)
    monkeypatch.setattr(admin_fallback, "ensure_private_message", yes)
    monkeypatch.setattr(admin_ipchange, "ensure_private_callback", yes)
    monkeypatch.setattr(admin_resilience, "ensure_private_callback", yes)


@pytest.fixture
async def world(tmp_path: Any) -> Any:
    w = await Fallback(tmp_path).start()
    yield w
    await w.close()


# ── the token: deleted at once, never echoed ──────────────────────────────────


async def test_the_token_message_is_deleted_first_and_never_echoed(world: Fallback) -> None:
    world.token_file.delete()
    state = _fsm()
    await state.set_state(AdminFallbackStates.token)
    message = FakeMessage(TOKEN)
    await admin_fallback.fallback_token_input(message, state, _services(world))  # type: ignore[arg-type]
    assert message.deleted
    assert world.token_file.load() == TOKEN
    assert TOKEN not in message.everything()
    assert await state.get_state() is None
    assert TOKEN not in json.dumps([row["details"] for row in world.audit.rows], default=str)


async def test_a_refused_token_is_deleted_too_and_the_step_asks_again(world: Fallback) -> None:
    world.token_file.delete()
    world.cf.reject_token = True
    state = _fsm()
    await state.set_state(AdminFallbackStates.token)
    message = FakeMessage(TOKEN)
    await admin_fallback.fallback_token_input(message, state, _services(world))  # type: ignore[arg-type]
    assert message.deleted and not world.token_file.exists()
    assert TOKEN not in message.everything()
    assert await state.get_state() == AdminFallbackStates.token.state


async def test_a_message_that_cannot_be_deleted_says_so(world: Fallback) -> None:
    class Stuck(FakeMessage):
        async def delete(self) -> None:
            raise RuntimeError("message can't be deleted")

    state = _fsm()
    await state.set_state(AdminFallbackStates.token)
    message = Stuck(TOKEN)
    await admin_fallback.fallback_token_input(message, state, _services(world))  # type: ignore[arg-type]
    assert "удалите его вручную" in message.everything() or "delete it by hand" in message.everything()
    assert TOKEN not in message.everything()


# ── the screen and its buttons ────────────────────────────────────────────────


async def test_the_advanced_screen_and_every_callback_fits_telegram(world: Fallback) -> None:
    await _ready(world)
    callback = FakeCallback("admin:ft:more")
    await admin_resilience.resilience_more(callback, _fsm(), _services(world))  # type: ignore[arg-type]
    text, markup = callback.message.edits[-1]
    assert ORIGIN in text and MAIN in text and SPARE in text and t("ft_now_names_main", count=2) in text
    for data in _callbacks(markup):
        assert len(data.encode()) <= 64, data
    overview = await world.service.overview(ADMIN)
    candidates = ["a" * 60 + ".example.net"]
    for data in _callbacks(names_keyboard(overview, candidates)):
        assert len(data.encode()) <= 64, data


async def test_the_names_there_and_back_through_the_buttons_and_the_relay_list_says_so(world: Fallback) -> None:
    await _ready(world)
    services = _services(world)
    confirm = FakeCallback("admin:ft:go")
    await admin_fallback.fallback_confirm(confirm, services)  # type: ignore[arg-type]
    assert _callbacks(confirm.message.edits[-1][1])[0] == "admin:ft:go:ok"
    run = FakeCallback("admin:ft:go:ok")
    await admin_fallback.fallback_switch(run, _fsm(), services)  # type: ignore[arg-type]
    final = run.message.edits[-1][0]
    assert ZONE in final and SPARE in final
    overview = await world.service.overview(ADMIN)
    assert overview.state == "on"
    assert "he1" in relays_list_line(await services.relay_failover.overview(ADMIN), overview)
    panel = FakeCallback("admin:ft")
    await admin_resilience.resilience_panel(panel, _fsm(), services)  # type: ignore[arg-type]
    assert "admin:ft:back" in _callbacks(panel.message.edits[-1][1])
    off = FakeCallback("admin:ft:back:ok")
    await admin_fallback.fallback_switch(off, _fsm(), services)  # type: ignore[arg-type]
    assert (await world.service.overview(ADMIN)).state == "off"


async def test_a_failing_preflight_is_shown_and_nothing_is_switched(world: Fallback) -> None:
    await _ready(world)
    world.cf.token_status = "disabled"
    callback = FakeCallback("admin:ft:pf")
    await admin_fallback.fallback_preflight(callback, _services(world))  # type: ignore[arg-type]
    assert "❌" in callback.message.edits[-1][0]
    run = FakeCallback("admin:ft:go:ok")
    await admin_fallback.fallback_switch(run, _fsm(), _services(world))  # type: ignore[arg-type]
    assert (await world.service.overview(ADMIN)).state == "off"


async def test_names_through_the_buttons(world: Fallback) -> None:
    await world.spare()
    services = _services(world)
    screen = FakeCallback("admin:ft:names")
    await admin_fallback.fallback_names(screen, _fsm(), services)  # type: ignore[arg-type]
    assert f"admin:ft:nadd:{name_tag(ZONE)}" in _callbacks(screen.message.edits[-1][1])
    add = FakeCallback(f"admin:ft:nadd:{name_tag(ZONE)}")
    await admin_fallback.fallback_name_add_suggested(add, _fsm(), services)  # type: ignore[arg-type]
    names = await world.repo.list_names()
    assert [n.name for n in names] == [ZONE]
    stale = FakeCallback(f"admin:ft:nadd:{name_tag('gone.example.net')}")
    await admin_fallback.fallback_name_add_suggested(stale, _fsm(), services)  # type: ignore[arg-type]
    assert stale.alerts and stale.alerts[0][1] is True
    state = _fsm()
    await state.set_state(AdminFallbackStates.name)
    typed = FakeMessage(ORIGIN)
    await admin_fallback.fallback_name_input(typed, state, services)  # type: ignore[arg-type]
    assert [n.name for n in await world.repo.list_names()] == [ZONE], "the origin can never join the set"
    assert await state.get_state() == AdminFallbackStates.name.state
    remove = FakeCallback(f"admin:ft:nrm:{names[0].id}")
    await admin_fallback.fallback_name_remove(remove, _fsm(), services)  # type: ignore[arg-type]
    assert await world.repo.list_names() == []


async def test_the_origin_in_one_tap(world: Fallback) -> None:
    services = _services(world)
    ask = FakeCallback("admin:ft:origin")
    await admin_fallback.fallback_origin(ask, _fsm(), services)  # type: ignore[arg-type]
    text, markup = ask.message.edits[-1]
    assert t("fb_origin_none") in text and "admin:ft:origin:sug" in _callbacks(markup)
    go = FakeCallback("admin:ft:origin:sug")
    await admin_fallback.fallback_origin(go, _fsm(), services)  # type: ignore[arg-type]
    assert await world.service.origin() == ORIGIN and world.cf.a(ORIGIN)[0]["content"] == MAIN
    assert ORIGIN in go.message.edits[-1][0]


async def test_origin_typed_by_hand_and_a_refusal(world: Fallback) -> None:
    await world.repo.add_name(ORIGIN, now="x", created_by=None)
    services = _services(world)
    state = _fsm()
    await admin_fallback.fallback_origin(FakeCallback("admin:ft:origin:type"), state, services)  # type: ignore[arg-type]
    assert await state.get_state() == AdminFallbackStates.origin.state
    message = FakeMessage(ORIGIN)
    await admin_fallback.fallback_origin_input(message, state, services)  # type: ignore[arg-type]
    assert "❌" in message.everything() and await world.service.origin() is None
    message = FakeMessage("main.example.net")
    await admin_fallback.fallback_origin_input(message, state, services)  # type: ignore[arg-type]
    assert await world.service.origin() == "main.example.net"


async def test_settings_steps(world: Fallback) -> None:
    services = _services(world)
    world.cf.add(ZONE, MAIN)
    await world.spare()
    for which, value in (("main", "8.8.8.8"), ("spare", "-")):
        state = _fsm()
        await state.set_state(AdminFallbackStates.main_ipv4 if which == "main" else AdminFallbackStates.spare_ipv4)
        await admin_fallback.fallback_address_input(FakeMessage(value), state, services)  # type: ignore[arg-type]
        assert await state.get_state() is None
    assert await world.service.main_ipv4() == "8.8.8.8"
    state = _fsm()
    await state.set_state(AdminFallbackStates.main_ipv4)
    await admin_fallback.fallback_address_input(FakeMessage("10.1.1.1"), state, services)  # type: ignore[arg-type]
    assert await state.get_state() == AdminFallbackStates.main_ipv4.state
    await world.service.set_address(ADMIN, "main", "-")
    # «🔗 Host прямых ссылок» is the confirmed step of «🌐 Смена IP» (no typed value here):
    # the names the bot rewrites, the impact, then «✅ Перевести ссылки».
    await world.service.add_name(ADMIN, ZONE)
    services.ip_change = ip_world(world)
    direct = FakeCallback("admin:ft:direct")
    await admin_fallback.fallback_direct(direct, _fsm(), services)  # type: ignore[arg-type]
    text, markup = direct.message.edits[-1]
    assert ZONE in text and f"ipc:lk:{ipc_tag(ZONE)}" in _callbacks(markup)
    go = FakeCallback(f"ipc:lkgo:{ipc_tag(ZONE)}")
    await admin_ipchange.ipchange_links_go(go, _fsm(), services, bot=None)  # type: ignore[arg-type]
    assert world.catalog.snapshot.direct_host == ZONE
    assert "links_to_name" in world.audit.actions()
    header = FakeCallback("admin:ft:subfb")
    await admin_fallback.fallback_sub_header(header, _fsm(), services)  # type: ignore[arg-type]
    assert await world.repo.sub_fallback_url() is True


async def test_the_relay_list_offers_the_screen_only_when_wired(world: Fallback) -> None:
    assert "admin:ft" in _callbacks(relays_list_keyboard([], resilience=True))
    assert "admin:ft" not in _callbacks(relays_list_keyboard([]))


# ── rendering ─────────────────────────────────────────────────────────────────


def test_reports_and_preflight_render() -> None:
    preflight = Preflight((
        PreflightItem("fb_pf_names", True, {"count": 2}),
        PreflightItem("fb_pf_record_aaaa", False, {"name": "<x>", "count": 1}, warning=True),
        PreflightItem("fb_pf_record_proxied", False, {"name": ZONE}),
    ))
    text = preflight_text(preflight)
    assert "❌" in text and "⚠️" in text and "&lt;x&gt;" in text
    blocked = report_text(SwitchReport(target="failover", preflight=preflight))
    assert ZONE in blocked
    done = report_text(SwitchReport(target="failover", preflight=None, results=(
        NameResult(name=ZONE, ok=True, ipv4=SPARE),
        NameResult(name="relay.example.net", ok=False, ipv4=SPARE, error="boom <b>"),
    )))
    assert "relay.example.net" in done and "boom &lt;b&gt;" in done


async def test_texts_of_a_partial_switch(world: Fallback) -> None:
    await _ready(world)
    world.cf.fail_writes.add("relay.example.net")
    await world.service.enable(ADMIN)
    overview = await world.service.overview(ADMIN)
    failover = await _failover(world).overview(ADMIN)
    assert relays_list_line(failover, overview) == t("ft_line_partial", count=1)
    assert "relay.example.net" in names_text(overview, [])


async def test_opening_a_relay_card_leaves_the_origin_step() -> None:
    """A relay's page opened while the origin is being typed abandons that step, so the next
    message is not taken as an origin."""
    from bot.handlers.admin_relays import _leave_relay_wizard

    state = _fsm()
    await state.set_state(AdminFallbackStates.origin)
    await state.update_data({"any": 7})
    await _leave_relay_wizard(state)
    assert await state.get_state() is None
    assert await state.get_data() == {}
