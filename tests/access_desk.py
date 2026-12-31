"""The bot over the world of tests/access_world.py. Every tap and every typed line goes through the real
routers, their filters and the states of a real dispatcher, to the real services."""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from html import unescape
from types import SimpleNamespace
from typing import Any

from access_world import ANN, World
from aiogram.types import CallbackQuery, Chat, Message, Update, User
from test_input_prompt import Phone
from test_key_type_screens import Session, _Limiter

from bot.handlers import admin, admin_access, callbacks, devices, key_bundles, keys, proxy, settings
from services.key_bundle_views import KeyBundleViewService
from services.proxy import ProxyService
from services.vpn_keys import VpnKeyQueryService

ROUTERS = (admin, admin_access, devices, keys, key_bundles, proxy, settings, callbacks)


class Desk(Phone):
    """The chat of one person at a time (:meth:`by`) with the bot."""

    def __init__(self, world: World) -> None:
        self.world = world
        self.limiter = _Limiter()

        async def no_trial(_user_id: int) -> bool:
            return False

        self.services = SimpleNamespace(
            users=world.users, settings=world.settings, relays=world.relays, xray=world.xray, awg=world.awg,
            hysteria=world.hysteria, socks5=world.socks5, key_bundles=world.bundles, audit=world.audit, health=world.health,
            modules=world.xray.modules, traffic_stats=world.polls, access_state=world.access, devices=world.devices,
            key_templates=None,
            trial_access=SimpleNamespace(can_request_trial=no_trial),
            proxy=ProxyService(accesses=world.accesses, users=world.users, settings=world.settings),
            vpn_keys=VpnKeyQueryService(vpn_keys=world.vpn_keys, users=world.users),
            key_bundle_views=KeyBundleViewService(bundles=world.bundles_repo, users=world.users, settings=world.settings,
                                                  audit=world.audit))
        super().__init__(*(module.router for module in ROUTERS), services=self.services, rate_limiter=self.limiter,
                         settings=world.settings)
        self.chat = Session()
        for middleware in self.session.middleware:
            self.chat.middleware(middleware)
        self.session = self.bot.session = self.chat
        self.by(ANN)
        self.panel("a panel")

    def by(self, user_id: int) -> Desk:
        """Whoever has the phone now."""
        self.who = user_id
        self.state = self.dp.fsm.get_context(self.bot, user_id, user_id)
        return self

    def _update(self, message_id: int, **fields: Any) -> dict[str, Any]:
        chat = Chat(id=self.who, type="private")
        return {"message": Message(message_id=message_id, date=datetime.now(timezone.utc), chat=chat, **fields)}

    async def tap(self, data: str, on: int | None = None) -> str:  # type: ignore[override]
        """Press a button; what is on the screen then."""
        assert len(data.encode()) <= 64, data
        self.chat.popups.clear()
        user = User(id=self.who, is_bot=False, first_name="User", username=f"user{self.who}")
        await self.dp.feed_update(self.bot, Update(update_id=1, callback_query=CallbackQuery(
            id="1", chat_instance="x", data=data, from_user=user, **self._update(on or self.last(), text="x"))))
        return self.shown

    async def type(self, text: str) -> str:  # type: ignore[override]
        self.chat.last_id += 1
        self.chat.screen[self.chat.last_id] = text
        user = User(id=self.who, is_bot=False, first_name="User", username=f"user{self.who}")
        await self.dp.feed_update(self.bot, Update(update_id=1, **self._update(self.chat.last_id, text=text, from_user=user)))
        return self.shown

    @property
    def shown(self) -> str:
        """The last message, as it is read."""
        return unescape(re.sub(r"<[^<>]*>", "", self.chat.screen[self.last()]))

    @property
    def buttons(self) -> list[str]:
        return self.chat.buttons.get(self.last(), [])

    @property
    def labels(self) -> list[str]:
        """What is written on :attr:`buttons`."""
        return self.chat.labels.get(self.last(), [])

    def line(self, start: str) -> str:
        """The line of the screen that begins with *start*; "" without one."""
        return next((line for line in self.shown.splitlines() if line.startswith(start)), "")


@contextmanager
def desk_of(world: World) -> Iterator[Desk]:
    """The module-level routers attach to one Dispatcher; they are let go for the other tests."""
    try:
        yield Desk(world)
    finally:
        for module in ROUTERS:
            module.router._parent_router = None
