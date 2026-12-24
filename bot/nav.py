"""Where a section of the admin panel was opened from, so that its «⬅️ Назад» leads there.

THE relay screen (bot/handlers/admin_relays.py) has two entries: the admin panel's
«🧩 Протоколы и маршрутизация» and «🧙 Мастер настройки». Its way out used to be
hard-wired to the first one, so «Мастер → 🛰 Relay → ⬅️ Назад» landed in «Протоколы и
маршрутизация». The section's ORIGIN now travels with it:

* in the BUTTONS. Every callback of the section opened from the wizard carries the
  suffix :data:`SUFFIX` (``admin:relay:5`` → ``admin:relay:5~w``); one opened from the
  admin panel carries none (:data:`ROUTING`, the default — every button already in a
  chat's history keeps working as before). The origin is a property of the message,
  not of the user: two messages of the same section, one opened from each entry, each
  keep their own way back. There is no per-user "last menu".
* through a TYPED STEP. A button that starts one (rename, the pairing's address, the
  TOTP code …) leaves the origin in the step's FSM data (:data:`FSM_KEY`), and the
  message that answers the step runs with it.

How it works — one middleware and one helper, nothing per handler:

* :class:`NavOriginMiddleware` (an outer middleware of every callback and message)
  strips the suffix before any filter sees the data, so the handlers and their
  regexps never know it exists, and makes the origin the CURRENT one for the update
  (a :class:`~contextvars.ContextVar`: this update only, the tasks it starts included);
* the section's keyboards build their callbacks with :func:`cb`, which puts the
  suffix back on every callback of the section (:data:`SECTION_PREFIXES`) while the
  current origin is the wizard; the section's own way out is :func:`relays_back`;
* the TOTP gate (bot/totp_gate.py) stores the button it resumes, and its «Назад»,
  through :func:`cb` as well.

Telegram caps callback data at 64 bytes; the suffix is 2 (tests/test_nav_origin.py
checks every button of the section with the longest ids).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

try:
    from typing import override
except ImportError:  # pragma: no cover - Python < 3.12
    from typing_extensions import override

from aiogram import BaseMiddleware
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message, TelegramObject

# The admin panel's «🧩 Протоколы и маршрутизация» (no suffix: the default).
ROUTING = "routing"
# «🧙 Мастер настройки».
WIZARD = "wizard"
ORIGINS = (ROUTING, WIZARD)
SUFFIX = "~w"
FSM_KEY = "nav_origin"

# The callbacks of THE relay screen and of the screens nested in it: the list, a
# relay's card and everything under it, the pairing codes, «🛡 Отказоустойчивость» (and the
# buttons of the two screens before it, admin:fb and admin:rf), «🛡 Довести до нормы» and «🧹 Убрать чужую настройку входа» — and «🖥 Серверы», which a
# relay's page leads to and which leads back to it. Only these carry the origin:
# a button that leaves the section (the wizard's menu, the admin panel) does not, so
# the origin never leaks into a section entered afterwards.
SECTION_PREFIXES = ("admin:relays", "admin:relay:", "admin:rpair:", "admin:ft", "admin:fb", "admin:rf", "rhard:", "rsov:", "srv:")

# Where «⬅️ Назад» of the relay list leads, by origin.
RELAYS_EXIT = {ROUTING: "admin:grp:infra", WIZARD: "wiz:menu"}

_current: ContextVar[str] = ContextVar("nav_origin", default=ROUTING)


def current() -> str:
    """The origin of the update being handled (:data:`ROUTING` outside of one)."""
    return _current.get()


@contextmanager
def origin_scope(origin: str) -> Iterator[None]:
    """Make *origin* the current one inside the block (the middleware, the wizard's
    legacy buttons, tests)."""
    token = _current.set(origin if origin in ORIGINS else ROUTING)
    try:
        yield
    finally:
        _current.reset(token)


def split(data: str | None) -> tuple[str | None, str]:
    """``(data without the suffix, origin)`` of a callback."""
    if data is not None and data.endswith(SUFFIX):
        return data[: -len(SUFFIX)], WIZARD
    return data, ROUTING


def in_section(data: str) -> bool:
    return data.startswith(SECTION_PREFIXES)


def cb(data: str, origin: str | None = None) -> str:
    """*data* as a button of the section opened from *origin* (default: the current
    one). Callbacks outside the section, and data that already carries the suffix,
    are returned as they are."""
    origin = current() if origin is None else origin
    if origin != WIZARD or not in_section(data) or data.endswith(SUFFIX):
        return data
    return data + SUFFIX


def button(text: str, data: str) -> InlineKeyboardButton:
    """An inline button whose callback is :func:`cb` of *data*."""
    return InlineKeyboardButton(text=text, callback_data=cb(data))


def relays_back() -> str:
    """Where «⬅️ Назад» of the relay list leads: where the section was opened from."""
    return RELAYS_EXIT.get(current(), RELAYS_EXIT[ROUTING])


async def _stored_origin(state: FSMContext | None) -> str:
    if state is None or await state.get_state() is None:
        return ROUTING
    value = (await state.get_data()).get(FSM_KEY)
    return value if isinstance(value, str) and value in ORIGINS else ROUTING


async def _remember(state: FSMContext, origin: str) -> None:
    """Keep *origin* in the FSM data of the step that just started — only the
    wizard's is written: a step of the default origin carries no key (and loses one
    a previous step left)."""
    data = await state.get_data()
    if origin == WIZARD:
        if data.get(FSM_KEY) != WIZARD:
            await state.update_data({FSM_KEY: WIZARD})
    elif FSM_KEY in data:
        data.pop(FSM_KEY)
        await state.set_data(data)


class NavOriginMiddleware(BaseMiddleware):
    """Strip the origin off a callback and make it the update's current origin; carry
    it through a typed step (see the module's docstring).

    A step's origin is written when a handler moves the FSM to a new state, and only
    then: a button of another message pressed while the step waits does not change
    where the step came from.
    """

    @override
    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        state = data.get("state")
        fsm = state if isinstance(state, FSMContext) else None
        if isinstance(event, CallbackQuery):
            stripped, origin = split(event.data)
            if stripped != event.data:
                event = event.model_copy(update={"data": stripped})
        elif isinstance(event, Message):
            origin = await _stored_origin(fsm)
        else:
            return await handler(event, data)
        before = await fsm.get_state() if fsm is not None else None
        with origin_scope(origin):
            result = await handler(event, data)
            if fsm is not None:
                after = await fsm.get_state()
                if after is not None and after != before:
                    await _remember(fsm, origin)
        return result
