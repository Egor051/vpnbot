"""«Отправьте …» goes away once it is answered, in every typed step (bot/input_prompt.py).

Driven through a real Dispatcher and a Bot whose session keeps the chat: what is on the screen
after each update is what the user would see. First the rules on a small router, then the real
certificate and DNS sections — a list of domain names typed for Cloudflare was the report —
and what holds for all handlers at once.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.session.base import BaseSession
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.methods import AnswerCallbackQuery, DeleteMessage, EditMessageText, SendMessage
from aiogram.types import (
    CallbackQuery,
    Chat,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    Update,
    User,
)
from test_admin_cert_ui import World, report
from test_admin_panel_structure import ROUTERS
from test_fallback_mode import TOKEN, ZONE, Fallback
from test_relay import ADMIN

from bot import input_prompt
from bot.fsm.states import CertStates, DnsStates, DomainStates, KeyTemplateStates, TotpStates
from bot.fsm.ttl_storage import TTLMemoryStorage
from bot.handlers import admin_cert, admin_dns
from bot.input_prompt import KEY, InputPromptMiddleware, ShownMessagesMiddleware, typed_states
from i18n import t
from services.notices import with_ok

pytestmark = pytest.mark.timeout(60)
USER = User(id=ADMIN, is_bot=False, first_name="a")
CHAT = Chat(id=ADMIN, type="private")
HANDLERS = Path(__file__).resolve().parents[1] / "bot" / "handlers"


class ChatSession(BaseSession):
    """The bot's side of the chat: message id → its text, for what is still there."""

    def __init__(self) -> None:
        super().__init__()
        self.screen: dict[int, str] = {}
        self.buttons: dict[int, list[str]] = {}
        self.labels: dict[int, list[str]] = {}  # as buttons, what is written on them
        self.last_id = 100

    async def close(self) -> None:
        return None

    async def stream_content(self, *args: Any, **kwargs: Any) -> AsyncIterator[bytes]:
        yield b""

    def _put(self, message_id: int, text: str, markup: Any) -> Message:
        self.screen[message_id] = text
        rows = markup.inline_keyboard if isinstance(markup, InlineKeyboardMarkup) else []
        self.buttons[message_id] = [str(b.callback_data) for row in rows for b in row]
        self.labels[message_id] = [b.text for row in rows for b in row]
        return Message(message_id=message_id, date=datetime.now(timezone.utc), chat=CHAT, text=text)

    async def make_request(self, bot: Bot, method: Any, timeout: Any = None) -> Any:
        if isinstance(method, SendMessage):
            self.last_id += 1
            # Bound to the bot, as aiogram returns it: message.delete() of it works.
            return self._put(self.last_id, method.text, method.reply_markup).as_(bot)
        if isinstance(method, EditMessageText):
            assert method.message_id is not None
            if method.message_id not in self.screen:
                raise TelegramBadRequest(method=method, message="Bad Request: message to edit not found")
            return self._put(method.message_id, method.text, method.reply_markup).as_(bot)
        if isinstance(method, DeleteMessage):
            if method.message_id not in self.screen:
                raise TelegramBadRequest(method=method, message="Bad Request: message to delete not found")
            del self.screen[method.message_id]
            return True
        assert isinstance(method, AnswerCallbackQuery), method
        return True


class Phone:
    """The user: taps and types; sees :attr:`texts`."""

    def __init__(self, *routers: Router, **data: Any) -> None:
        self.session = ChatSession()
        self.bot = Bot("1:t", session=self.session)
        self.bot.session.middleware(ShownMessagesMiddleware())
        self.dp = Dispatcher(storage=TTLMemoryStorage(), **data)
        for router in routers:
            self.dp.include_router(router)
        middleware = InputPromptMiddleware(typed_states(self.dp))
        self.dp.message.middleware(middleware)
        self.dp.callback_query.middleware(middleware)
        self.state: FSMContext = self.dp.fsm.get_context(self.bot, ADMIN, ADMIN)
        self.user_id = 1000

    @property
    def texts(self) -> list[str]:
        return [self.session.screen[i] for i in sorted(self.session.screen)]

    def panel(self, text: str) -> int:
        self.session.last_id += 1
        self.session._put(self.session.last_id, text, None)
        return self.session.last_id

    def last(self) -> int:
        return max(self.session.screen)

    async def tap(self, data: str, on: int | None = None) -> None:
        message = Message(message_id=on or self.last(), date=datetime.now(timezone.utc), chat=CHAT, text="x")
        await self.dp.feed_update(self.bot, Update(update_id=1, callback_query=CallbackQuery(
            id="1", from_user=USER, chat_instance="x", data=data, message=message)))

    async def type(self, text: str) -> None:
        self.user_id += 1
        await self.dp.feed_update(self.bot, Update(update_id=1, message=Message(
            message_id=self.user_id, date=datetime.now(timezone.utc), chat=CHAT, from_user=USER, text=text)))


@contextmanager
def attached(*routers: Router, **data: Any) -> Iterator[Phone]:
    """The module-level routers attach to one Dispatcher; they are let go for the other tests."""
    try:
        yield Phone(*routers, **data)
    finally:
        for router in routers:
            router._parent_router = None


def _kb(data: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=data, callback_data=data)]])


def _sample() -> Router:
    router = Router()

    @router.callback_query(F.data == "edit")
    async def ask_in_place(callback: CallbackQuery, state: FSMContext) -> None:
        assert isinstance(callback.message, Message)
        await state.set_state(DomainStates.new_domain)
        await callback.message.edit_text("ask", reply_markup=_kb("cancel"))

    @router.callback_query(F.data == "under")
    async def ask_under(callback: CallbackQuery, state: FSMContext) -> None:
        assert isinstance(callback.message, Message)
        await state.set_state(DomainStates.new_domain)
        input_prompt.replaces(callback.message)
        await callback.message.answer("ask", reply_markup=_kb("cancel"))

    @router.callback_query(F.data == "ask")
    async def ask_again(callback: CallbackQuery, state: FSMContext) -> None:
        assert isinstance(callback.message, Message)
        await state.set_state(DomainStates.new_domain)
        await callback.message.answer("ask again", reply_markup=_kb("cancel"))

    @router.callback_query(F.data == "document")
    async def ask_document(callback: CallbackQuery, state: FSMContext) -> None:
        assert isinstance(callback.message, Message)
        await state.set_state(KeyTemplateStates.document)
        await callback.message.edit_text("ask", reply_markup=_kb("cancel"))
        await callback.message.answer("the text to change")

    @router.callback_query(F.data == "cancel")
    async def cancel(callback: CallbackQuery, state: FSMContext) -> None:
        assert isinstance(callback.message, Message)
        await state.clear()
        await callback.message.edit_text("panel", reply_markup=_kb("under"))

    @router.callback_query(F.data == "elsewhere")
    async def elsewhere(callback: CallbackQuery) -> None:
        """Another screen in the same message; the step is not left."""
        assert isinstance(callback.message, Message)
        await callback.message.edit_text("another screen", reply_markup=_kb("x"))

    @router.message(Command("menu"))
    async def menu(message: Message) -> None:
        await message.answer("menu", reply_markup=_kb("x"))

    @router.message(Command("cancel"))
    async def cancel_command(message: Message, state: FSMContext) -> None:
        await state.clear()
        await message.answer("cancelled", reply_markup=_kb("x"))

    @router.message(Command("quiet"))
    async def quiet_command(message: Message, state: FSMContext) -> None:
        await state.clear()
        await message.answer("bye")

    @router.message(Command("refused"))
    async def refused_command(message: Message, state: FSMContext) -> None:
        await state.clear()
        await message.answer("no access", reply_markup=with_ok())

    @router.message(DomainStates.new_domain)
    async def typed(message: Message, state: FSMContext) -> None:
        if message.text == "bad":
            await message.answer("wrong", reply_markup=_kb("cancel"))
            return
        if message.text == "secret":
            input_prompt.keep(await message.answer("delete it by hand"))
        if message.text == "next":
            await state.set_state(KeyTemplateStates.name)
            await message.answer("ask 2", reply_markup=_kb("cancel"))
            return
        await state.clear()
        await message.answer("done", reply_markup=_kb("x"))

    @router.message(KeyTemplateStates.name)
    async def typed_name(message: Message, state: FSMContext) -> None:
        await state.clear()
        await message.answer("done 2", reply_markup=_kb("x"))

    @router.message(KeyTemplateStates.document)
    async def typed_document(message: Message) -> None:
        if message.text == "bad":
            await message.answer("wrong", reply_markup=_kb("cancel"))
            return
        input_prompt.accepted(answer_stays=message.text == "look")
        await message.answer(f"draft {message.text}", reply_markup=_kb("cancel"))

    return router


@pytest.fixture
def phone() -> Phone:
    return Phone(_sample())


# ── the rules ──────────────────────────────────────────────────────────────────


async def test_an_answered_prompt_goes(phone: Phone) -> None:
    phone.panel("panel")
    await phone.tap("edit")
    assert phone.texts == ["ask"]
    await phone.type("ok")
    assert phone.texts == ["done"]
    assert KEY not in await phone.state.get_data()


async def test_a_prompt_under_a_screen_goes_with_the_old_screen(phone: Phone) -> None:
    phone.panel("panel")
    await phone.tap("under")
    assert phone.texts == ["panel", "ask"]
    await phone.type("ok")
    assert phone.texts == ["done"]


async def test_a_refused_input_keeps_the_prompt_and_one_refusal(phone: Phone) -> None:
    phone.panel("panel")
    await phone.tap("under")
    await phone.type("bad")
    await phone.type("bad")
    assert phone.texts == ["panel", "ask", "wrong"]
    await phone.type("ok")
    assert phone.texts == ["done"]


async def test_the_next_steps_prompt_takes_the_place_of_the_first(phone: Phone) -> None:
    phone.panel("panel")
    await phone.tap("edit")
    await phone.type("next")
    assert phone.texts == ["ask 2"]
    await phone.type("ok")
    assert phone.texts == ["done 2"]


async def test_cancel_leaves_one_screen(phone: Phone) -> None:
    panel = phone.panel("panel")
    await phone.tap("under")
    await phone.type("bad")
    await phone.tap("cancel")  # of the refusal, the last message
    assert phone.texts == ["panel"] and panel not in phone.session.screen


async def test_a_button_of_the_screen_above_takes_the_prompt_away(phone: Phone) -> None:
    panel = phone.panel("panel")
    await phone.tap("under")
    await phone.tap("cancel", on=panel)
    assert phone.texts == ["panel"] and panel in phone.session.screen


async def test_a_button_of_a_third_message_does_not_take_the_screen(phone: Phone) -> None:
    other = phone.panel("other")
    phone.panel("screen")
    await phone.tap("under")
    await phone.tap("cancel", on=other)
    assert phone.texts == ["panel", "screen"]


async def test_the_same_button_twice_leaves_one_prompt(phone: Phone) -> None:
    panel = phone.panel("panel")
    await phone.tap("under")
    await phone.tap("under", on=panel)
    assert phone.texts == ["panel", "ask"]


async def test_asking_again_from_a_refusal_takes_the_refusal_away(phone: Phone) -> None:
    phone.panel("panel")
    await phone.tap("under")
    await phone.type("bad")
    await phone.tap("ask")
    assert phone.texts == ["ask again"]


async def test_every_message_of_a_prompt_goes(phone: Phone) -> None:
    phone.panel("panel")
    await phone.tap("document")
    assert phone.texts == ["ask", "the text to change"]
    await phone.type("bad")
    assert phone.texts == ["ask", "the text to change", "wrong"]
    await phone.type("one")
    assert phone.texts == ["draft one"], "taken, though the step waits for another text"
    await phone.type("two")
    assert phone.texts == ["draft two"]


async def test_results_of_an_open_step_stay(phone: Phone) -> None:
    phone.panel("panel")
    await phone.tap("document")
    await phone.type("look")
    await phone.type("look")
    assert phone.texts == ["draft look", "draft look"]


async def test_a_command_is_no_answer(phone: Phone) -> None:
    phone.panel("panel")
    await phone.tap("edit")
    await phone.type("/menu")
    assert phone.texts == ["ask", "menu"]
    await phone.type("ok")
    assert phone.texts == ["menu", "done"]


async def test_a_command_that_ends_the_step_takes_the_prompt_only_when_it_gives_buttons(phone: Phone) -> None:
    phone.panel("panel")
    await phone.tap("edit")
    await phone.type("/cancel")
    assert phone.texts == ["cancelled"]
    await phone.tap("edit")
    await phone.type("/quiet")
    assert phone.texts == ["ask", "bye"], "the last buttons stay in the chat"


async def test_the_ok_button_alone_is_no_way_out(phone: Phone) -> None:
    """«✅ Ок» only closes its message (services/notices.py): it does not replace the prompt's buttons."""
    phone.panel("panel")
    await phone.tap("edit")
    await phone.type("/refused")
    assert phone.texts == ["ask", "no access"]


async def test_a_message_that_became_another_screen_is_no_prompt_any_more(phone: Phone) -> None:
    phone.panel("panel")
    await phone.tap("edit")
    await phone.tap("elsewhere")
    await phone.type("ok")
    assert phone.texts == ["another screen", "done"]


async def test_a_request_to_delete_a_secret_by_hand_stays(phone: Phone) -> None:
    phone.panel("panel")
    await phone.tap("edit")
    await phone.type("secret")
    assert phone.texts == ["delete it by hand", "done"]


async def test_a_prompt_deleted_by_hand_breaks_nothing(phone: Phone) -> None:
    phone.panel("panel")
    await phone.tap("edit")
    phone.session.screen.clear()
    await phone.type("ok")
    assert phone.texts == ["done"]


async def test_the_code_of_the_totp_gate_does_not_end_the_step(phone: Phone) -> None:
    router = Router()

    @router.callback_query(F.data == "gate")
    async def gate(callback: CallbackQuery, state: FSMContext) -> None:
        assert isinstance(callback.message, Message)
        await state.set_state(TotpStates.gate_code)
        await callback.message.answer("code?", reply_markup=_kb("x"))

    @router.message(TotpStates.gate_code)
    async def code(message: Message, state: FSMContext) -> None:
        await state.set_state(KeyTemplateStates.document)
        await message.answer("code ok", reply_markup=_kb("cancel"))

    phone.dp.include_router(router)
    phone.panel("panel")
    await phone.tap("document")
    await phone.tap("gate", on=phone.panel("save"))
    await phone.type("123456")
    assert phone.texts == ["ask", "the text to change", "save", "code?", "code ok"]
    await phone.tap("cancel")
    assert phone.texts == ["save", "code?", "panel"]


async def test_a_task_that_outlives_the_update_adds_nothing(phone: Phone) -> None:
    update = input_prompt._Update(ADMIN)
    update.open = False
    token = input_prompt._current.set(update)
    try:
        input_prompt.accepted()
        input_prompt.note_state(ADMIN, "x")
        await phone.bot.send_message(ADMIN, "later")
    finally:
        input_prompt._current.reset(token)
    assert update.shown == {} and not update.asked and not update.accepted


# ── the real sections ──────────────────────────────────────────────────────────


@pytest.fixture
async def world(tmp_path: Path) -> AsyncIterator[World]:
    fb = await Fallback(tmp_path).start()
    yield World(fb, tmp_path, report())
    await fb.close()


async def test_the_names_of_a_certificate(world: World) -> None:
    """The report: the names typed, «Отправьте имена …» stayed above the answer."""
    with attached(admin_cert.router, services=world.services) as phone:
        phone.panel("🔐")
        await phone.tap("cert:names")
        assert phone.texts == ["🔐", t("cert_ask_names")]
        await phone.type("not a name!")
        assert len(phone.texts) == 3 and await phone.state.get_state() == CertStates.names.state
        await phone.type(f"{ZONE}, www.{ZONE}")
        assert len(phone.texts) == 1 and f"www.{ZONE}" in phone.texts[0]


async def test_a_dns_record_added_in_two_typed_steps(world: World) -> None:
    await world.fb.dns_service.set_token(ADMIN, TOKEN, [ZONE])
    with attached(admin_dns.router, services=world.services) as phone:
        phone.panel("🌐")
        zones = await world.fb.dns_service.zones(1)
        await phone.state.update_data({admin_dns._ZONE: [zones.items[0].id, zones.items[0].name]})
        await phone.tap("dns:add:A")
        assert await phone.state.get_state() == DnsStates.add_name.state and len(phone.texts) == 2
        await phone.type("new")
        assert await phone.state.get_state() == DnsStates.add_content.state and len(phone.texts) == 1
        await phone.type("192.0.2.77")
        assert await phone.state.get_state() == DnsStates.plan.state
        assert len(phone.texts) == 1 and "192.0.2.77" in phone.texts[0]


# ── every handler ──────────────────────────────────────────────────────────────


def test_every_typed_state_is_covered() -> None:
    """A state a handler of messages waits for is known; the TOTP edits its own prompt in place."""
    known = frozenset[str]().union(*(typed_states(module.router) for module in ROUTERS))
    source = "\n".join(path.read_text(encoding="utf-8") for path in HANDLERS.glob("*.py"))
    waited = {f"{group}:{name}" for group, name in re.findall(r"@router\.message\((\w+States)\.(\w+)", source)}
    assert {s for s in waited if not s.startswith("TotpStates:")} == known
    assert not any(s.startswith("TotpStates:") for s in known)
    assert {"CertStates:names", "MiniAppStates:name", "CreateKeyStates:waiting_custom_days"} <= known


def test_no_handler_cleans_up_its_prompt_by_itself() -> None:
    """One mechanism: a second one in a handler is a step the first does not see."""
    own = [path.name for path in HANDLERS.glob("*.py") if ".delete_message(" in path.read_text(encoding="utf-8")]
    assert own == ["security.py"], "the QR and the secret of the TOTP"
