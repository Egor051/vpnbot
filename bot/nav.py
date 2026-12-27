"""Where a section of the admin panel was opened from, so that its «⬅️ Назад» leads there.

Several screens have more than one entry: THE relay screen (the admin panel's «🧩 Протоколы и
маршрутизация» and «🧙 Мастер настройки»), «🗓 Расписание» («🛠 Обслуживание» and the packages),
«💾 Бэкап», «📋 Заявки» … A way out that is hard-wired to one of them lands the others in a
section they never opened. The section's ORIGIN travels with it instead:

* in the BUTTONS. Every callback of a section carries the way it was opened as a suffix
  (``admin:relay:5`` → ``admin:relay:5~w``, ``sched:menu`` → ``sched:menu~p``); a callback
  without one means the section's default entry, so every button already in a chat's history keeps
  working as before. The origin is a property of the message, not of the user: two messages of the
  same section, one opened from each entry, each keep their own way back. There is no per-user
  "last menu".
* through a TYPED STEP. A button that starts one (rename, a time zone, the TOTP code …) leaves the
  origin in the step's FSM data (:data:`FSM_KEY`), and the message that answers it runs with it.

An origin is the PATH of the entries taken, one letter each, the last one innermost: a server's
page opened from a relay's card, opened from the wizard, is ``~wc`` — its «Назад» is the card, and
the card's is the relay list, whose way out is the wizard. A section knows only its own letters
(:data:`SECTIONS`): what lies deeper than the letter it knows belongs to a section left behind and
is dropped.

How it works — one middleware and a few helpers, nothing per handler:

* :class:`NavOriginMiddleware` (an outer middleware of every callback and message) strips the
  suffix before any filter sees the data, so the handlers and their regexps never know it exists,
  and makes the origin the CURRENT one for the update (a :class:`~contextvars.ContextVar`: this
  update only, the tasks it starts included);
* a keyboard builds the buttons INSIDE a section (and its links to another one) with :func:`cb`,
  the button that OPENS a section from another place with :func:`enter`, and the section's own way
  out with :func:`way_out`;
* the TOTP gate (bot/totp_gate.py) stores the button it resumes, and its «Назад», through
  :func:`cb` as well.

To give a screen a second entry: a letter in its section below, :func:`enter` in the keyboard that
opens it, :func:`way_out` in its own. Telegram caps callback data at 64 bytes; the suffix is at
most 1 + :data:`MAX_PATH` (tests/test_nav_origin.py checks the buttons with the longest ids).
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

try:
    from typing import override
except ImportError:  # pragma: no cover - Python < 3.12
    from typing_extensions import override

from aiogram import BaseMiddleware
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message, TelegramObject

# No suffix: every section's default entry (the relay screen's: «🧩 Протоколы и маршрутизация»).
ROUTING = ""
# The entries. A letter means the same place in every section that knows it.
WIZARD = "w"  # «🧙 Мастер настройки»
OPS = "o"  # «🛠 Обслуживание»
PACKAGES = "p"  # the packages
SECURITY = "s"  # «🔒 Кто ставит security»
PANEL = "a"  # the admin panel itself (its shortcut row, «🛰 Relay»)
DASHBOARD = "d"  # «📈 Дашборд»
RELAYS = "r"  # the list of relays
CARD = "c"  # a relay's card
DNS = "n"  # «🌐 DNS-записи»
HISTORY = "h"  # the wizard's history
PARAMS = "m"  # «⚙️ Параметры»

MARK = "~"
SUFFIX = MARK + WIZARD
FSM_KEY = "nav_origin"
MAX_PATH = 4


@dataclass(frozen=True, slots=True)
class Section:
    """Screens that share one way out. *prefixes*: their callbacks (and the ones of the screens
    nested in them); only these carry an origin, so it never leaks into a section entered
    afterwards. *exits*: entry → the callback «Назад» leads to. *default*: the entry a callback
    without a suffix stands for; *implied*: another one for some prefixes — a button that had only
    one meaning before the section got its second entry."""

    prefixes: tuple[str, ...]
    exits: Mapping[str, str]
    default: str = ROUTING
    implied: Mapping[str, str] = field(default_factory=dict)

    def holds(self, data: str) -> bool:
        return data.startswith(self.prefixes)


# The relay list, a relay's card and everything under it, the pairing codes, «🛡 Отказоустойчивость»
# (and the buttons of the two screens before it, admin:fb and admin:rf), «🛡 Довести до нормы» and
# «🧹 Убрать чужую настройку входа».
RELAY = Section(
    ("admin:relays", "admin:relay:", "admin:rpair:", "admin:ft", "admin:fb", "admin:rf", "rhard:", "rsov:"),
    {ROUTING: "admin:grp:infra", WIZARD: "wiz:menu", PANEL: "admin:panel"})
# «🖥 Серверы»: opened from «🔗 All-in-One», from the relay list, or — one server — from its card
# (that way back is the card's own id, bot/keyboards/servers.py). WIZARD alone: a button from
# before the relay list was an entry of its own.
SERVERS = Section(("srv:",), {ROUTING: "admin:aio", RELAYS: "admin:relays", WIZARD: "admin:relays", CARD: "admin:relays"})
# «🗓 Расписание», the maintenance window and «🕒 Часовой пояс». The window's buttons came only
# from the packages before.
SCHEDULE = Section(
    ("sched:", "tz:", "pkg:win", "pkg:wl:", "pkg:ws:"),
    {OPS: "admin:grp:ops", PACKAGES: "pkg:menu", SECURITY: "pkg:sec"}, default=OPS,
    implied={"pkg:win": PACKAGES, "pkg:wl:": PACKAGES, "pkg:ws:": PACKAGES})
BACKUP = Section(("bkp:",), {WIZARD: "wiz:menu", OPS: "admin:grp:ops"}, default=WIZARD)
# The queues of requests: from «👥 Люди и доступ», the panel's shortcut row and the dashboard.
QUEUES = Section(("admin:reqs", "admin:req:", "admin:approve:", "admin:reject:", "admin:trial"),
                 {ROUTING: "admin:grp:people", PANEL: "admin:panel", DASHBOARD: "admin:dashboard"})
MONITORING = Section(("admin:diagnostics", "admin:audit", "bh:"), {ROUTING: "admin:grp:mon", DASHBOARD: "admin:dashboard"})
TOKEN = Section(("cert:token", "cert:tok:"), {ROUTING: "cert:menu", DNS: "dns:zones", PARAMS: "cert:menu"})
# What «⚙️ Параметры» does not change itself but leads to: the wizard's screens of the certificate
# (with the DNS records under it), the address and the domain, the relays' SSH port, the protocols.
CERT = Section(("cert:menu", "cert:issue", "cert:names", "cert:wild", "cert:go:", "cert:adopt", "dns:"),
               {WIZARD: "wiz:menu", PARAMS: "prm:menu"}, default=WIZARD)
ADDRESS = Section(("ipc:",), {WIZARD: "wiz:menu", PARAMS: "prm:menu"}, default=WIZARD)
DOMAIN = Section(("dom:",), {WIZARD: "wiz:menu", PARAMS: "prm:menu"}, default=WIZARD)
SSH_PORT = Section(("admin:sshp",), {WIZARD: "wiz:menu", PARAMS: "prm:menu"}, default=WIZARD)
MODULES = Section(("admin:modules", "admin:module:"), {ROUTING: "admin:grp:infra", PARAMS: "prm:menu"})
RUN = Section(("wiz:run:",), {WIZARD: "wiz:menu", HISTORY: "wiz:hist:0"}, default=WIZARD)
SECTIONS = (RELAY, SERVERS, SCHEDULE, BACKUP, QUEUES, MONITORING, TOKEN, RUN, CERT, ADDRESS, DOMAIN, SSH_PORT, MODULES)

LETTERS = frozenset(letter for section in SECTIONS for letter in section.exits if letter)
_PATH_RE = re.compile(rf"[{''.join(sorted(LETTERS))}]{{1,{MAX_PATH}}}")

_current: ContextVar[str] = ContextVar("nav_origin", default=ROUTING)


def valid(path: object) -> bool:
    """*path* is an origin: nothing, or the letters of known entries."""
    return isinstance(path, str) and (not path or _PATH_RE.fullmatch(path) is not None)


def current() -> str:
    """The origin of the update being handled (:data:`ROUTING` outside of one)."""
    return _current.get()


@contextmanager
def origin_scope(origin: str) -> Iterator[None]:
    """Make *origin* the current one inside the block (the middleware, the wizard's
    legacy buttons, tests)."""
    token = _current.set(origin if valid(origin) else ROUTING)
    try:
        yield
    finally:
        _current.reset(token)


def section_of(data: str) -> Section | None:
    return next((section for section in SECTIONS if section.holds(data)), None)


def in_section(data: str) -> bool:
    return section_of(data) is not None


def _implied(section: Section, data: str) -> str:
    """The entry *data* stands for when it carries no suffix."""
    return next((entry for prefix, entry in section.implied.items() if data.startswith(prefix)), section.default)


def split(data: str | None) -> tuple[str | None, str]:
    """``(data without the suffix, origin)`` of a callback."""
    if data is None:
        return None, ROUTING
    base, mark, path = data.rpartition(MARK)
    if mark and path and valid(path) and in_section(base):
        return base, path
    section = section_of(data)
    entry = _implied(section, data) if section is not None else ROUTING
    # The default entry is no news: only the one a prefix stands for by itself is.
    return data, entry if section is not None and entry != section.default else ROUTING


def _fit(section: Section, path: str) -> str:
    """*path* as *section* knows it: what lies deeper than its own entry was left behind."""
    while path and path[-1] not in section.exits:
        path = path[:-1]
    return path


def _entry(section: Section, path: str) -> str:
    fitted = _fit(section, path)
    return fitted[-1] if fitted else section.default


def cb(data: str, origin: str | None = None) -> str:
    """*data* as a button of its section, opened from *origin* (default: the current one).
    Callbacks outside the sections, and data that already carries a suffix, are returned as
    they are."""
    section = section_of(data)
    if section is None or MARK in data:
        return data
    path = _fit(section, current() if origin is None else origin)
    if not path and _implied(section, data) != section.default:
        path = section.default  # without a suffix this one would mean another entry
    return f"{data}{MARK}{path}" if path else data


def enter(entry: str, data: str) -> str:
    """*data* as the button that opens its section from *entry* — one level below where we are."""
    return cb(data, (current() + entry)[-MAX_PATH:])


def button(text: str, data: str) -> InlineKeyboardButton:
    """An inline button whose callback is :func:`cb` of *data*."""
    return InlineKeyboardButton(text=text, callback_data=cb(data))


def way_out(section: Section) -> str:
    """Where «⬅️ Назад» of *section* leads: where it was opened from."""
    return cb(section.exits[_entry(section, current())])


def opened_from(section: Section, entry: str) -> bool:
    return _entry(section, current()) == entry


def relays_back() -> str:
    """Where «⬅️ Назад» of the relay list leads: where the section was opened from."""
    return way_out(RELAY)


async def _stored_origin(state: FSMContext | None) -> str:
    if state is None or await state.get_state() is None:
        return ROUTING
    value = (await state.get_data()).get(FSM_KEY)
    return value if isinstance(value, str) and valid(value) else ROUTING


async def _remember(state: FSMContext, origin: str) -> None:
    """Keep *origin* in the FSM data of the step that just started — only one that says
    something is written: a step of the default origin carries no key (and loses one
    a previous step left)."""
    data = await state.get_data()
    if origin != ROUTING:
        if data.get(FSM_KEY) != origin:
            await state.update_data({FSM_KEY: origin})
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
