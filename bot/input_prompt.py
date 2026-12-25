"""The bot's «send me …» message goes away once it is answered — in every typed step.

A typed step (a name, a domain, a token, a file) starts with a message that asks for it. When
the admin has sent what was asked, that message is litter: only the answer to it matters. The
handlers used to delete it themselves, and only seven of them did. Now nothing is written per
handler: the prompt is whatever the bot showed while it moved the dialog to a typed state.

* :class:`ShownMessagesMiddleware` (the bot's session) sees every message the bot sends or
  edits, :class:`~bot.fsm.ttl_storage.TTLMemoryStorage` tells every state a handler sets
  (:func:`note_state`) — both for the update being handled only (a ContextVar).
* :class:`InputPromptMiddleware` (an INNER middleware of messages and callbacks: it runs for the
  handler that took the update) compares the dialog before and after:

  - a typed state was set → what was shown is its prompt, kept in the FSM data (:data:`KEY`);
    the previous step's prompt goes;
  - the step goes on after a typed message → the input was refused: the prompt stays (it says
    what is wanted and has «Отмена»), the refusal before this one goes;
  - the step ended → its prompt and its refusals go. A message a handler edited in this update,
    and the one whose button was pressed, are screens now and stay;
  - the code of the TOTP gate interrupts a step and does not end it. The gate's own prompt is
    edited in place by bot/handlers/security.py.

What a handler may have to say (each does nothing outside of an update):

* :func:`accepted` — the input was taken although the step stays open for another one;
* :func:`replaces` — the prompt is a message of its own under a screen, and the answer shows that
  screen anew: the old one goes with the prompt;
* :func:`keep` — this message is not part of the prompt (a secret to be deleted by hand).
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Iterable
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

try:
    from typing import override
except ImportError:  # pragma: no cover - Python < 3.12
    from typing_extensions import override

from aiogram import BaseMiddleware, Router
from aiogram.client.session.middlewares.base import BaseRequestMiddleware
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State
from aiogram.methods import (
    DeleteMessage,
    EditMessageCaption,
    EditMessageMedia,
    EditMessageReplyMarkup,
    EditMessageText,
    TelegramMethod,
)
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message, TelegramObject

from bot.fsm.states import TotpStates

if TYPE_CHECKING:
    from aiogram import Bot
    from aiogram.client.session.middlewares.base import NextRequestMiddlewareType
    from aiogram.methods.base import Response, TelegramType

logger = logging.getLogger(__name__)

# The FSM data: {"state", "ids": the prompt, "notes": the last refusal, "screens": see replaces()}.
KEY = "input_prompt"
_EDITS = (EditMessageText, EditMessageCaption, EditMessageMedia, EditMessageReplyMarkup)
_GATE = f"{TotpStates.__name__}:"


@dataclass(slots=True)
class _Update:
    """What the bot did in one chat while one update was handled."""

    chat_id: int
    # message id → it has inline buttons.
    shown: dict[int, bool] = field(default_factory=dict)
    kept: set[int] = field(default_factory=set)
    screens: set[int] = field(default_factory=set)
    gone: set[int] = field(default_factory=set)
    asked: bool = False
    accepted: bool = False
    answer_stays: bool = False
    # A task the handler started has a copy of the context and outlives the update.
    open: bool = True

    def saw(self, method: TelegramMethod[Any], response: object) -> None:
        if isinstance(method, _EDITS):
            if method.chat_id == self.chat_id and method.message_id is not None:
                self.shown[method.message_id] = isinstance(method.reply_markup, InlineKeyboardMarkup)
        elif isinstance(method, DeleteMessage):
            if method.chat_id == self.chat_id:
                self.shown.pop(method.message_id, None)
                self.gone.add(method.message_id)
        else:
            for message in response if isinstance(response, list) else [response]:
                if isinstance(message, Message) and message.chat.id == self.chat_id:
                    self.shown[message.message_id] = isinstance(
                        getattr(method, "reply_markup", None), InlineKeyboardMarkup)

    def prompt(self) -> list[int]:
        return [i for i in self.shown if i not in self.kept]


_current: ContextVar[_Update | None] = ContextVar("input_prompt_update", default=None)


def _open_update() -> _Update | None:
    update = _current.get()
    return update if update is not None and update.open else None


def note_state(chat_id: int, state: object) -> None:
    """A handler set *state* (bot/fsm/ttl_storage.py): the same one again is a new step too."""
    update = _open_update()
    if update is not None and update.chat_id == chat_id:
        update.asked = state is not None


def accepted(*, answer_stays: bool = False) -> None:
    """The typed input was taken, though the step stays open: its prompt goes. What the handler
    answered goes with the next input, unless *answer_stays* (it is a result, not a draft)."""
    update = _open_update()
    if update is not None:
        update.accepted, update.answer_stays = True, answer_stays


def replaces(message: object) -> None:
    """The answer to the prompt being sent shows the screen *message* anew: they go together."""
    update, message_id = _open_update(), getattr(message, "message_id", None)
    if update is not None and isinstance(message_id, int):
        update.screens.add(message_id)


def keep(message: object) -> None:
    """*message*, just sent, is never deleted as a part of a prompt."""
    update, message_id = _open_update(), getattr(message, "message_id", None)
    if update is not None and isinstance(message_id, int):
        update.kept.add(message_id)


class ShownMessagesMiddleware(BaseRequestMiddleware):
    """Tell the update being handled what the bot showed."""

    async def __call__(
        self,
        make_request: NextRequestMiddlewareType[TelegramType],
        bot: Bot,
        method: TelegramMethod[TelegramType],
    ) -> Response[TelegramType]:
        response = await make_request(bot, method)
        update = _open_update()
        if update is not None:
            update.saw(method, response)
        return response


def _states_of(filters: Iterable[Any] | None) -> set[str]:
    found = {f.callback.state for f in filters or () if isinstance(f.callback, State)}
    return {state for state in found if state and not state.startswith(_GATE)}


def typed_states(root: Router) -> frozenset[str]:
    """Every state a message handler under *root* waits for; the TOTP's own are left out."""
    return frozenset(
        state for router in root.chain_tail for handler in router.message.handlers for state in _states_of(handler.filters))


@dataclass(slots=True)
class _Prompt:
    state: str
    ids: list[int]
    notes: list[int]
    screens: list[int]

    @classmethod
    def read(cls, raw: object) -> _Prompt | None:
        if not isinstance(raw, dict) or not isinstance(raw.get("state"), str):
            return None
        return cls(raw["state"], *([i for i in raw.get(k) or [] if isinstance(i, int)] for k in ("ids", "notes", "screens")))

    def dump(self) -> dict[str, Any]:
        return {"state": self.state, "ids": self.ids, "notes": self.notes, "screens": self.screens}

    @property
    def all(self) -> set[int]:
        return {*self.ids, *self.notes, *self.screens}


class InputPromptMiddleware(BaseMiddleware):
    """Delete the prompt of a typed step that is over (see the module's docstring)."""

    def __init__(self, states: frozenset[str]) -> None:
        self.states = states

    @override
    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        state = data.get("state")
        message = event.message if isinstance(event, CallbackQuery) else event
        chat = getattr(message, "chat", None)
        if not isinstance(state, FSMContext) or chat is None or chat.type != ChatType.PRIVATE:
            return await handler(event, data)
        before, prompt = await state.get_state(), _Prompt.read((await state.get_data()).get(KEY))
        update = _Update(chat.id)
        token = _current.set(update)
        try:
            result = await handler(event, data)
        finally:
            update.open = False
            _current.reset(token)
        pressed = getattr(message, "message_id", None) if isinstance(event, CallbackQuery) else None
        typed = pressed is None and before is not None and before in _states_of(getattr(data.get("handler"), "filters", None))
        doomed = await self._settle(state, update, prompt, before, pressed=pressed, typed=typed)
        bot = data.get("bot")
        for message_id in sorted(doomed - update.gone - update.kept):
            try:
                await bot.delete_message(chat_id=chat.id, message_id=message_id)  # type: ignore[union-attr]
            except TelegramAPIError as exc:
                # Deleted by hand meanwhile, or the network: litter at worst.
                logger.debug("The prompt %d was not deleted: %s", message_id, exc)
        return result

    async def _settle(
        self, state: FSMContext, update: _Update, prompt: _Prompt | None, before: str | None, *,
        pressed: int | None, typed: bool,
    ) -> set[int]:
        """Store what the dialog waits for now; the messages that are over."""
        after = await state.get_state()
        gate_was = before is not None and before.startswith(_GATE)
        if after is not None and after.startswith(_GATE):
            return set()  # a code is asked in between: the step may come back
        if gate_was and prompt is not None and after == prompt.state:
            return set()  # and it did
        old = prompt.all if prompt is not None else set()
        stay = {*update.shown, *([pressed] if pressed is not None else [])}

        if after in self.states and after is not None and update.asked:
            ids = update.prompt() or ([pressed] if pressed is not None else [])
            screens = sorted(update.screens - set(ids))
            await state.update_data({KEY: _Prompt(after, ids, [], screens).dump()})
            # «Ещё раз» under a refusal asks in a new message: the refusal goes though it was pressed.
            asked_before = {*prompt.ids, *prompt.notes} if prompt is not None else set()
            return ((old - stay) | (asked_before - set(update.shown))) - {*ids, *screens}

        if prompt is not None and after == prompt.state:
            if pressed is not None:
                if pressed in old and pressed in update.shown:
                    # A button turned it into another screen, and the step was not left.
                    prompt = _Prompt(prompt.state, *([i for i in part if i != pressed] for part in (
                        prompt.ids, prompt.notes, prompt.screens)))
                    await state.update_data({KEY: prompt.dump()})
                return set()
            if not typed or not update.shown:
                return set()  # a command, or nothing was answered
            if update.accepted:
                ids, notes, screens, over = [] if update.answer_stays else update.prompt(), [], [], old
            else:
                ids, notes, screens, over = prompt.ids, update.prompt(), prompt.screens, set(prompt.notes)
            await state.update_data({KEY: _Prompt(prompt.state, ids, notes, screens).dump()})
            return over - stay

        # The step is over: answered, cancelled, or left for another one.
        if KEY in (stored := await state.get_data()):
            await state.set_data({k: v for k, v in stored.items() if k != KEY})
        if prompt is None:
            return set()
        if pressed is not None:
            # A button of a third message: the prompt is dead, the screen above it is not.
            return old - stay - (set() if pressed in {*prompt.ids, *prompt.notes} else set(prompt.screens))
        # Left by a command (or by a code): never take the last buttons off the chat.
        return old - stay if (update.shown if typed else any(update.shown.values())) else set()
