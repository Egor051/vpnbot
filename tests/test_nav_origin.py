"""«Назад» of THE relay screen leads to where the section was opened from (bot/nav.py).

The relay screen has two entries — the admin panel's «🧩 Протоколы и маршрутизация»
and «🧙 Мастер настройки». Its way out used to be hard-wired to the first one, so
«Мастер → 🛰 Relay → ⬅️ Назад» opened «Протоколы и маршрутизация». Pinned here:

* the origin rides in the callback data (``~w``), is stripped by the middleware before
  any filter sees the data, and is the current origin while the handler runs;
* a typed step keeps the origin of the button that started it (the FSM data), and a
  button of another message pressed meanwhile does not change it;
* every button of the section — the list, the card and everything under it, the
  pairing, «🛡 Отказоустойчивость», «🛡 Довести», «🧹 Убрать override», the TOTP gate's
  «▶️ Продолжить» and «Назад» — keeps the origin, and fits Telegram's 64 bytes;
* for each entry, «войти → два уровня вглубь → «Назад» до конца» ends in that entry —
  through the real middleware and the real handlers.
"""

from __future__ import annotations

import inspect
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import CallbackQuery, Chat, InlineKeyboardMarkup, Message
from aiogram.types import User as TgUser
from conftest import make_relay
from test_admin_fallback_ui import FakeCallback
from test_admin_fallback_ui import _services as fallback_services
from test_admin_panel_structure import ROUTERS, _resilience
from test_fallback_mode import Fallback, _ready
from test_relay import ADMIN
from test_relay_unified import Callback, Env, FakeTotp, Msg
from test_relay_unified import _services as relay_services

from bot import nav
from bot.fsm.states import AdminRelayStates, TotpStates
from bot.handlers import admin_fallback, admin_resilience, relay_hardening, ssh_port
from bot.handlers import admin_relays as ui
from bot.keyboards import admin as kb_admin
from bot.keyboards import admin_fallback as kb_fb
from bot.keyboards import admin_relays as kb_rel
from bot.keyboards import admin_resilience as kb_res
from bot.totp_gate import BACK_KEY, RESUME_KEY, require_totp, require_totp_in_place
from bot.wizard_views import menu_keyboard
from i18n import t
from models.dto import RelayAgent, RelayPairing
from models.failover_settings import FailoverSettings
from services.fallback import Candidate, FallbackOverview
from services.relay_drill import DrillOption
from services.relays import RelayOverview

pytestmark = pytest.mark.timeout(60)

BIG = 10**9 - 1  # the longest id a button carries (a relay, a pairing code)
TELEGRAM_CALLBACK_LIMIT = 64


def _fsm() -> FSMContext:
    return FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=ADMIN, user_id=ADMIN))


def _callbacks(markup: InlineKeyboardMarkup | None) -> list[str]:
    assert markup is not None
    return [str(b.callback_data) for row in markup.inline_keyboard for b in row]


def _data(markup: InlineKeyboardMarkup | None, label: str) -> str:
    assert markup is not None
    found = [str(b.callback_data) for row in markup.inline_keyboard for b in row if b.text == label]
    assert found, f"no «{label}» among {[b.text for row in markup.inline_keyboard for b in row]}"
    return found[-1]


def _first(markup: InlineKeyboardMarkup | None, prefix: str) -> str:
    """The first button whose callback (without the origin) is *prefix* or under it."""
    for data in _callbacks(markup):
        base = str(nav.split(data)[0])
        if base == prefix or base.startswith(prefix + ":"):
            return data
    raise AssertionError(f"no {prefix} among {_callbacks(markup)}")


def _callback_query(data: str) -> CallbackQuery:
    return CallbackQuery(
        id="1", from_user=TgUser(id=ADMIN, is_bot=False, first_name="a"), chat_instance="x", data=data
    )


def _message(text: str) -> Message:
    return Message(
        message_id=1, date=datetime.now(timezone.utc), chat=Chat(id=ADMIN, type="private"),
        from_user=TgUser(id=ADMIN, is_bot=False, first_name="a"), text=text,
    )


# ── the helpers ────────────────────────────────────────────────────────────────


def test_split_and_cb() -> None:
    assert nav.split("admin:relay:5~w") == ("admin:relay:5", nav.WIZARD)
    assert nav.split("admin:relay:5") == ("admin:relay:5", nav.ROUTING)
    assert nav.split(None) == (None, nav.ROUTING)
    assert nav.cb("admin:relay:5") == "admin:relay:5", "the default origin adds nothing"
    assert nav.cb("admin:relay:5", nav.WIZARD) == "admin:relay:5~w"
    assert nav.cb("admin:relay:5~w", nav.WIZARD) == "admin:relay:5~w", "never twice"
    with nav.origin_scope(nav.WIZARD):
        assert nav.cb("admin:relays") == "admin:relays~w"
        # Leaving the section never carries the origin along.
        assert nav.cb("wiz:menu") == "wiz:menu" and nav.cb("admin:panel") == "admin:panel"
        assert nav.relays_back() == "wiz:menu"
    assert nav.relays_back() == "admin:grp:infra"
    assert nav.current() == nav.ROUTING, "the scope ends with its block"


# ── the middleware ─────────────────────────────────────────────────────────────


async def test_the_middleware_strips_the_origin_and_makes_it_current() -> None:
    seen: list[tuple[str | None, str]] = []

    async def handler(event: Any, data: dict[str, Any]) -> str:
        seen.append((event.data, nav.current()))
        return "done"

    mw = nav.NavOriginMiddleware()
    assert await mw(handler, _callback_query("admin:relay:5~w"), {"state": _fsm()}) == "done"
    await mw(handler, _callback_query("admin:relay:5"), {"state": _fsm()})
    assert seen == [("admin:relay:5", nav.WIZARD), ("admin:relay:5", nav.ROUTING)]
    assert nav.current() == nav.ROUTING, "nothing leaks past the update"


async def test_a_typed_step_keeps_the_origin_of_the_button_that_started_it() -> None:
    state = _fsm()
    mw = nav.NavOriginMiddleware()

    async def start_step(event: Any, data: dict[str, Any]) -> None:
        await state.set_state(AdminRelayStates.edit_label)

    async def other_button(event: Any, data: dict[str, Any]) -> None:
        pass  # a button of another message: the step is still waiting

    origins: list[str] = []

    async def answer_step(event: Any, data: dict[str, Any]) -> None:
        origins.append(nav.current())

    await mw(start_step, _callback_query("admin:relay:5:edit:label~w"), {"state": state})
    assert (await state.get_data())[nav.FSM_KEY] == nav.WIZARD
    await mw(other_button, _callback_query("admin:dashboard"), {"state": state})
    await mw(answer_step, _message("new label"), {"state": state})
    assert origins == [nav.WIZARD]

    # The same step started from the admin panel: no key at all, the default origin.
    await state.clear()
    await mw(start_step, _callback_query("admin:relay:5:edit:label"), {"state": state})
    assert nav.FSM_KEY not in await state.get_data()
    await mw(answer_step, _message("new label"), {"state": state})
    assert origins == [nav.WIZARD, nav.ROUTING]


async def test_a_message_without_a_step_has_the_default_origin() -> None:
    state = _fsm()
    await state.update_data({nav.FSM_KEY: nav.WIZARD})  # a leftover, no state
    origins: list[str] = []

    async def handler(event: Any, data: dict[str, Any]) -> None:
        origins.append(nav.current())

    await nav.NavOriginMiddleware()(handler, _message("/start"), {"state": state})
    assert origins == [nav.ROUTING]


# ── the TOTP gate keeps the origin ─────────────────────────────────────────────


class _GateCallback:
    def __init__(self, data: str) -> None:
        self.data = data
        self.from_user = SimpleNamespace(id=ADMIN)
        self.message = Msg()

    async def answer(self, *_: Any, **__: Any) -> None:
        return None


async def test_the_gate_resumes_and_leads_back_with_the_origin() -> None:
    services = SimpleNamespace(totp=FakeTotp(enabled=True))
    state = _fsm()
    with nav.origin_scope(nav.WIZARD):
        assert not await require_totp(_GateCallback("admin:relay:5:basic"), state, services, action="relay_edit")  # type: ignore[arg-type]
    assert (await state.get_data())[RESUME_KEY] == "admin:relay:5:basic~w"

    async def edit(*_: Any, **__: Any) -> bool:
        return True

    state = _fsm()
    with nav.origin_scope(nav.WIZARD):
        assert not await require_totp_in_place(
            _GateCallback("admin:relay:5:ag:up"), state, services, action="relay_update",  # type: ignore[arg-type]
            screen="plan", resume="admin:relay:5:ag:up:ok", back="admin:relay:5", edit=edit,
        )
    data = await state.get_data()
    assert data[BACK_KEY] == "admin:relay:5~w"
    assert data[RESUME_KEY] == "admin:relay:5:ag:up:ok", "the resumer's key stays matchable"
    assert await state.get_state() == TotpStates.gate_code.state


# ── every button of the section keeps the origin and fits 64 bytes ─────────────


def _agent(**status: object) -> RelayAgent:
    return RelayAgent(
        "203.0.113.5", 22, "ssh-ed25519 AAAA", "vpn.example.com", (443,), (443,), "9", "2026-01-01T00:00:00+00:00",
        last_status={"input_status": "off", "ssh_ports": [22], **status},
    )


def _relay(**changes: Any) -> Any:
    relay = make_relay(BIG, "relay-with-a-long-name", label="R" * 20)
    return replace(relay, **changes)


def _pairing(kind: str) -> RelayPairing:
    return RelayPairing(
        BIG, "r2", "t" * 43, "vpn.example.com", (443,), (443,), "pending", 2_000_000_000, 1, "now",
        BIG if kind == "attach" else None, None, kind, "relay2.example.net" if kind == "new" else None,
    )


def _overview(**changes: Any) -> FallbackOverview:
    spare = _relay(agent=_agent(), location="external")
    values: dict[str, Any] = dict(
        mode_on=False, mode_at=None, spares=(spare,), spare=spare, main_ipv4="198.51.100.1", spare_ipv4="198.51.100.2",
        origin="origin.example.com", names=(), token_set=True, token_fingerprint="abcd", sub_fallback_url=False,
        direct_host=None, direct_keys=2, direct_people=1, proxy_notice=("socks5",), switching=True,
    )
    values.update(changes)
    return FallbackOverview(**values)


RELAY_KEYBOARDS: dict[str, Any] = {
    "relays_list_keyboard": lambda: kb_rel.relays_list_keyboard(
        [RelayOverview(_relay(), 3), RelayOverview(_relay(agent=_agent()), 0)], {},
        [_pairing("new"), _pairing("attach")], servers=True, resilience=True,
    ),
    "relay_card_keyboard": lambda: kb_rel.relay_card_keyboard(
        _relay(agent=_agent(), location="internal"), suggest_source_ip="203.0.113.255", fallback=True,
    ),
    "relay_card_keyboard:attach": lambda: kb_rel.relay_card_keyboard(_relay(), pending_attach=_pairing("attach")),
    "relay_cancel_keyboard": lambda: kb_rel.relay_cancel_keyboard(f"admin:relay:{BIG}"),
    "relay_back_keyboard": lambda: kb_rel.relay_back_keyboard(BIG),
    "relay_toggle_confirm_keyboard": lambda: kb_rel.relay_toggle_confirm_keyboard(BIG, "enabled"),
    "relay_delete_keyboard": lambda: kb_rel.relay_delete_keyboard(_relay(agent=_agent()), has_keys=True),
    "relay_unreachable_keyboard": lambda: kb_rel.relay_unreachable_keyboard(BIG, with_keys=True),
    "relay_detach_keyboard": lambda: kb_rel.relay_detach_keyboard(_relay(agent=_agent())),
    "relay_ssh_key_done_keyboard": lambda: kb_rel.relay_ssh_key_done_keyboard(BIG, "0123456789", others=True),
    "relay_reboot_keyboard": lambda: kb_rel.relay_reboot_keyboard(BIG, can_set=True),
    "pairing_keyboard": lambda: kb_rel.pairing_keyboard(_pairing("attach")),
    "host_key_keyboard": lambda: kb_rel.host_key_keyboard(BIG, "f" * 16),
    "pairing_retry_keyboard": lambda: kb_rel.pairing_retry_keyboard(BIG),
    "add_name_keyboard": lambda: kb_rel.add_name_keyboard("relay2"),
    "add_ipv4_keyboard": lambda: kb_rel.add_ipv4_keyboard("203.0.113.9"),
    "target_keyboard": lambda: kb_rel.target_keyboard("vpn.example.com", "admin:relay:add:tg", "admin:relays"),
}
FALLBACK_KEYBOARDS: dict[str, Any] = {
    "result_keyboard": lambda: kb_fb.result_keyboard(partial=True, notice=True),
    "candidates_keyboard": lambda: kb_fb.candidates_keyboard(
        [Candidate("a-long-name.example.com", ("sni",))], [], ctx="o", confirm_text="ok",
        confirm_data="admin:ft:go:names", skip_data="admin:ft:setup:skip",
    ),
    "fix_keyboard": lambda: kb_fb.fix_keyboard(
        ["fb_pf_token", "fb_pf_agent", "fb_pf_names", "fb_err_no_spare"], spare_id=BIG
    ),
    "confirm_keyboard": lambda: kb_fb.confirm_keyboard("back"),
    "proxy_notice_keyboard": kb_fb.proxy_notice_keyboard,
    "back_keyboard": kb_fb.back_keyboard,
    "cancel_keyboard": kb_fb.cancel_keyboard,
    "names_keyboard": lambda: kb_fb.names_keyboard(_overview(), ["a-long-name.example.com"]),
    "token_keyboard": lambda: kb_fb.token_keyboard(True),
    "origin_keyboard": lambda: kb_fb.origin_keyboard("origin.example.com"),
}
RESILIENCE_KEYBOARDS: dict[str, Any] = {
    "main_keyboard": lambda: kb_res.main_keyboard(_resilience()),
    "more_keyboard": lambda: kb_res.more_keyboard(_resilience(backup=True)),
    "places_keyboard": lambda: kb_res.places_keyboard([_relay()]),
    "confirm_keyboard:drill": lambda: kb_res.confirm_keyboard("ok", f"admin:ft:drill:{BIG}:{BIG}:ok"),
    "numbers_keyboard": lambda: kb_res.numbers_keyboard(FailoverSettings()),
    "order_keyboard": lambda: kb_res.order_keyboard([_relay()]),
    "proxy_keyboard": lambda: kb_res.proxy_keyboard(on=True, notice=True),
    "checks_keyboard": lambda: kb_res.checks_keyboard(cert=True),
    "drill_keyboard": lambda: kb_res.drill_keyboard([DrillOption(_relay(), _relay())]),
    "back_keyboard:resilience": kb_res.back_keyboard,
}
HANDLER_KEYBOARDS: dict[str, Any] = {
    "update_log": lambda: ui._update_log_keyboard(BIG),
    "override_rows": lambda: InlineKeyboardMarkup(inline_keyboard=ui._override_rows(
        _relay(agent=_agent()), ("/etc/ssh/sshd_config.d/50-cloud-init.conf",)
    )),
    "harden_plan": lambda: relay_hardening.plan_screen(_relay(agent=_agent()))[1],
}


def test_every_keyboard_of_the_section_is_checked() -> None:
    """A new keyboard of the section is added to this file, or this test fails."""
    for module, checked in ((kb_rel, RELAY_KEYBOARDS), (kb_fb, FALLBACK_KEYBOARDS), (kb_res, RESILIENCE_KEYBOARDS)):
        public = {name for name, fn in inspect.getmembers(module, inspect.isfunction)
                  if name.endswith("_keyboard") and fn.__module__ == module.__name__}
        assert public <= {name.split(":")[0] for name in checked}, public - set(checked)


@pytest.mark.parametrize(
    "factory", [*RELAY_KEYBOARDS.values(), *FALLBACK_KEYBOARDS.values(), *RESILIENCE_KEYBOARDS.values(), *HANDLER_KEYBOARDS.values()],
    ids=[*RELAY_KEYBOARDS, *FALLBACK_KEYBOARDS, *RESILIENCE_KEYBOARDS, *HANDLER_KEYBOARDS],
)
def test_from_the_wizard_every_button_of_the_section_keeps_the_origin(factory: Any) -> None:
    with nav.origin_scope(nav.WIZARD):
        buttons = _callbacks(factory())
    for data in buttons:
        assert len(data.encode("utf-8")) <= TELEGRAM_CALLBACK_LIMIT, data
        base, origin = nav.split(data)
        assert base is not None
        if nav.in_section(base):
            assert origin.startswith(nav.WIZARD), f"{data}: the origin is lost"
        else:
            assert origin == nav.ROUTING and base in {"wiz:menu", "cert:wild"}, f"{data}: leaves the section with the origin"
    # From the admin panel no button of the relay section carries a suffix («🖥 Серверы» says that
    # it was opened from here).
    assert not any(nav.MARK in data for data in _callbacks(factory()) if not data.startswith("srv:"))


def test_the_list_leads_back_to_its_entry() -> None:
    assert _data(kb_rel.relays_list_keyboard([]), t("btn_back")) == "admin:grp:infra"
    with nav.origin_scope(nav.WIZARD):
        assert _data(kb_rel.relays_list_keyboard([]), t("btn_back")) == "wiz:menu"


def test_the_wizard_opens_the_section_with_its_origin() -> None:
    assert _data(menu_keyboard(active=None, daily=False), t("btn_wizard_relay")) == "admin:relays~w"
    assert _data(kb_admin.admin_group_keyboard("infra"), t("btn_relays")) == "admin:relays"


def test_the_wizards_own_relay_screens_lead_into_the_section_from_the_wizard() -> None:
    """«🔑 SSH-порт relay» and «🛡 Входной фильтр relay» are the wizard's: «Довести» → «к
    карточке relay» → «Назад» comes back to the wizard, whatever opened them."""
    relay = _relay(agent=_agent())
    for markup in (ssh_port.relay_ssh_keyboard(relay), relay_hardening.filter_screen([relay])[1]):
        assert f"rhard:go:{BIG}~w" in _callbacks(markup)


# ── the chains: enter → two levels down → «Назад» to the end ───────────────────


async def _route(observer: str, event: Any, state: FSMContext) -> Any:
    """The handler aiogram runs for *event* (bot/app.py's router order)."""
    raw_state = await state.get_state()
    for module in ROUTERS:
        for handler in getattr(module.router, observer).handlers:
            ok, _ = await handler.check(event, raw_state=raw_state, event_from_user=event.from_user, bot=None)
            if ok:
                return handler
    raise AssertionError(f"no handler for {event!r}")


def _name(handler: Any) -> str:
    return f"{handler.callback.__module__.rsplit('.', 1)[-1]}.{handler.callback.__name__}"


class Driver:
    """Presses buttons and types text the way the dispatcher delivers them: through
    the real NavOriginMiddleware, to the handler the real routers pick."""

    def __init__(self, services: Any, state: FSMContext, fake: Any = Callback) -> None:
        self.services = services
        self.state = state
        self.fake = fake
        self.mw = nav.NavOriginMiddleware()
        self.trail: list[str] = []

    async def press(self, data: str) -> Any:
        async def inner(event: Any, _: dict[str, Any]) -> Any:
            handler = await _route("callback_query", event, self.state)
            self.trail.append(_name(handler))
            fake = self.fake(event.data)
            await handler.call(fake, state=self.state, services=self.services)
            return fake

        return await self.mw(inner, _callback_query(data), {"state": self.state})

    async def type(self, text: str) -> Msg:
        async def inner(event: Any, _: dict[str, Any]) -> Msg:
            handler = await _route("message", event, self.state)
            self.trail.append(_name(handler))
            fake = Msg(text)
            await handler.call(fake, state=self.state, services=self.services)
            return fake

        result: Msg = await self.mw(inner, _message(text), {"state": self.state})
        return result

    async def resolve(self, data: str) -> str:
        """Which screen *data* opens (without running it): the parent's handler."""
        stripped, _ = nav.split(data)
        return _name(await _route("callback_query", _callback_query(str(stripped)), self.state))


def _shown(callback: Callback) -> InlineKeyboardMarkup:
    """The keyboard a press left on screen: an edit, else a message under it."""
    message = callback.message
    if message.answers:
        return message.answers[-1].markups[-1]  # type: ignore[no-any-return]
    return message.markups[-1]  # type: ignore[no-any-return]


ENTRIES = {
    # entry → (the button that opens the section, where its «Назад» ends, that screen's handler)
    "wizard": (lambda: _data(menu_keyboard(active=None, daily=False), t("btn_wizard_relay")),
               "wiz:menu", "admin_wizard.wizard_menu"),
    "routing": (lambda: _data(kb_admin.admin_group_keyboard("infra"), t("btn_relays")),
                "admin:grp:infra", "admin.admin_group"),
}


@pytest.fixture(autouse=True)
def _patch(monkeypatch: pytest.MonkeyPatch) -> None:
    async def ok(*_: Any) -> bool:
        return True

    async def edit(message: Any, text: str, reply_markup: Any = None, **_: Any) -> bool:
        message.edits.append(text)
        message.markups.append(reply_markup)
        return True

    monkeypatch.setattr(ui, "ensure_private_callback", ok)
    monkeypatch.setattr(ui, "ensure_private_message", ok)
    monkeypatch.setattr(ui, "safe_edit_message_text", edit)
    monkeypatch.setattr(admin_fallback, "ensure_private_callback", ok)
    monkeypatch.setattr(admin_fallback, "ensure_private_message", ok)
    monkeypatch.setattr(admin_resilience, "ensure_private_callback", ok)


@pytest.fixture
async def prod(tmp_path: Path) -> Any:
    world = await Env(tmp_path).start(production=True)
    yield world
    await world.close()


async def _leave_the_section(drive: Driver, listing: Callback, entry: str) -> None:
    """The list's «Назад» ends in the screen the section was opened from."""
    _, exit_data, exit_screen = ENTRIES[entry]
    back = _data(_shown(listing), t("btn_back"))
    assert back == exit_data
    assert await drive.resolve(back) == exit_screen


@pytest.mark.parametrize("entry", list(ENTRIES))
async def test_card_edit_then_back_to_the_entry(prod: Env, entry: str) -> None:
    """list → card → «Изменить host» (a typed step) → «Отмена» → card → «to the list» → «Назад»."""
    drive = Driver(relay_services(prod), _fsm())
    listing = await drive.press(ENTRIES[entry][0]())
    card = await drive.press(_first(_shown(listing), "admin:relay:1"))
    prompt = await drive.press(_data(_shown(card), t("btn_relay_edit_host")))
    assert await drive.state.get_state() == AdminRelayStates.edit_host.state
    card = await drive.press(_data(_shown(prompt), t("btn_cancel")))
    listing = await drive.press(_data(_shown(card), t("btn_relays_back")))
    await _leave_the_section(drive, listing, entry)
    assert drive.trail == [
        "admin_relays.relays_panel", "admin_relays.relay_card", "admin_relays.relay_edit_start",
        "admin_relays.relay_card", "admin_relays.relays_panel",
    ]


@pytest.mark.parametrize("entry", list(ENTRIES))
async def test_a_typed_value_keeps_the_way_back(prod: Env, entry: str) -> None:
    """list → card → «Изменить заметку» → the note typed → card → «to the list» → «Назад»."""
    drive = Driver(relay_services(prod), _fsm())
    listing = await drive.press(ENTRIES[entry][0]())
    card = await drive.press(_first(_shown(listing), "admin:relay:1"))
    await drive.press(_data(_shown(card), t("btn_relay_edit_note")))
    typed = await drive.type("a note")
    assert await drive.state.get_state() is None
    card_markup = typed.answers[-1].markups[-1]
    listing = await drive.press(_data(card_markup, t("btn_relays_back")))
    await _leave_the_section(drive, listing, entry)


@pytest.mark.parametrize("entry", list(ENTRIES))
async def test_delete_prompt_then_back_to_the_entry(prod: Env, entry: str) -> None:
    """list → card → «Удалить» → «Отмена» → card → «to the list» → «Назад»."""
    drive = Driver(relay_services(prod), _fsm())
    listing = await drive.press(ENTRIES[entry][0]())
    card = await drive.press(_first(_shown(listing), "admin:relay:1"))
    prompt = await drive.press(_data(_shown(card), t("btn_relay_delete")))
    card = await drive.press(_data(_shown(prompt), t("btn_cancel")))
    listing = await drive.press(_data(_shown(card), t("btn_relays_back")))
    await _leave_the_section(drive, listing, entry)


@pytest.mark.parametrize("entry", list(ENTRIES))
async def test_add_a_relay_then_cancel_back_to_the_entry(prod: Env, entry: str) -> None:
    """list → «Добавить relay» → the name typed → «Отмена» → list → «Назад»."""
    drive = Driver(relay_services(prod), _fsm())
    listing = await drive.press(ENTRIES[entry][0]())
    await drive.press(_data(_shown(listing), t("btn_relay_add")))
    typed = await drive.type("ru2")
    assert await drive.state.get_state() == AdminRelayStates.add_host.state
    listing = await drive.press(_data(typed.answers[-1].markups[-1], t("btn_cancel")))
    await _leave_the_section(drive, listing, entry)


@pytest.fixture
async def fb_world(tmp_path: Path) -> Any:
    world = await Fallback(tmp_path).start()
    yield world
    await world.close()


@pytest.mark.parametrize("entry", list(ENTRIES))
async def test_the_advanced_screen_then_back_to_the_relay_list(fb_world: Fallback, entry: str) -> None:
    """«🛡 Отказоустойчивость» → «⚙️ Дополнительно» → «Назад» → «to the relay list»: the list of the
    same origin (whose «Назад» the other chains follow to the entry)."""
    await _ready(fb_world)
    drive = Driver(fallback_services(fb_world), _fsm(), fake=FakeCallback)
    opened = nav.cb("admin:ft", nav.WIZARD if entry == "wizard" else nav.ROUTING)
    panel = await drive.press(opened)
    settings = await drive.press(_data(panel.message.edits[-1][1], t("btn_ft_more")))
    panel = await drive.press(_data(settings.message.edits[-1][1], t("btn_ft_back")))
    to_list = _data(panel.message.edits[-1][1], t("btn_relays_back"))
    assert to_list == nav.cb("admin:relays", nav.WIZARD if entry == "wizard" else nav.ROUTING)
    assert await drive.resolve(to_list) == "admin_relays.relays_panel"
    assert drive.trail == ["admin_resilience.resilience_panel", "admin_resilience.resilience_more",
                           "admin_resilience.resilience_panel"]
