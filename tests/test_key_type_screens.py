"""«🔧 Свои типы ключей» as the admin sees it (docs/key-types.md): every tap and every typed line goes
through the real routers, their filters and the states of a real dispatcher.

* a type is made, changed, used, copied and deleted from the screens alone;
* a type somebody has a key of shows «было → стало» and whom it reaches before it is saved; what was
  issued is served as it was until then;
* a stale button, an older difference, a type changed or deleted meanwhile change nothing;
* only the superadmin; a single key of a type is asked for its access again when it is issued;
* a fingerprint set by the type is not asked for, not offered to be changed, and counted;
* the test key is an ordinary single key for a day, and goes at once;
* every text and every button fits Telegram.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from html import unescape
from types import SimpleNamespace
from typing import Any

import pytest
from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import AnswerCallbackQuery, DeleteMessage, GetFile, SendDocument, SendPhoto
from aiogram.types import (
    CallbackQuery,
    Chat,
    Document,
    File,
    Message,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
    Update,
    User,
    WebAppData,
)
from conftest import make_relay
from test_input_prompt import ChatSession, Phone
from test_key_bundle_reconcile import ADMIN, OWNER, _Modules, _Users
from test_key_types import _asked, _TypeEstate, estate, types  # noqa: F401 (the fixtures)
from test_relay_subscriptions import _callbacks

from bot.bundles import bundle_fp_updated_text, bundle_has_vless
from bot.formatters import key_detail_text
from bot.handlers import (
    admin,
    admin_key_templates,
    admin_key_type_sources,
    admin_key_types,
    admin_miniapp,
    callbacks,
    key_bundles,
    keys,
)
from bot.key_type_texts import card_text, difference_text, import_text, new_type_text, setting_text, types_text
from bot.keyboards import admin_key_types as kb
from bot.keyboards.admin import admin_key_type_keyboard
from bot.keyboards.admin_key_templates import singles_keyboard, templates_menu_keyboard
from bot.keyboards.keys import create_key_keyboard, key_actions_keyboard
from bot.rate_limit import RateLimiter
from i18n import t, use_locale
from models.dto import VpnKey
from models.enums import VpnKeyStatus
from repositories.key_types import KeyHolder
from services.key_bundle_views import KeyBundleViewService
from services.key_templates import MEMBERS, ROUTE_DIRECT, TEMPLATE_MAX_CHARS, TemplateMember
from services.key_titles import key_type_title, member_title
from services.key_type_document import type_changes
from services.key_type_import import Imported
from services.key_types import SETTINGS, TYPE_NAME_MAX, TYPES_MAX, OwnType, ServerLimits, settings_of, type_version
from services.key_types_admin import TypeUsage, usual_settings
from services.vpn_keys import VpnKeyQueryService

pytestmark = pytest.mark.timeout(60)
LIMIT = 4096
ROUTERS = (admin_miniapp, admin_key_templates, admin_key_types, admin_key_type_sources, admin, keys, key_bundles, callbacks)


class Session(ChatSession):
    """The chat, with files and pop-ups; what does not fit Telegram fails here."""

    def __init__(self) -> None:
        super().__init__()
        self.popups: list[tuple[str, bool]] = []
        self.files: list[tuple[str, str]] = []
        self.photos = 0
        self.upload = b""
        self.undeletable: set[int] = set()
        self.keyboard: ReplyKeyboardMarkup | None = None  # the ordinary one, with the button of the mini app

    async def stream_content(self, *args: Any, **kwargs: Any) -> AsyncIterator[bytes]:
        yield self.upload

    def _put(self, message_id: int, text: str, markup: Any) -> Message:
        assert len(text) <= LIMIT, len(text)
        message = super()._put(message_id, text, markup)
        assert all(len(data.encode()) <= 64 for data in self.buttons[message_id])
        if isinstance(markup, ReplyKeyboardMarkup | ReplyKeyboardRemove):
            self.keyboard = markup if isinstance(markup, ReplyKeyboardMarkup) else None
        return message

    async def make_request(self, bot: Bot, method: Any, timeout: Any = None) -> Any:
        if isinstance(method, AnswerCallbackQuery):
            if method.text:
                assert len(method.text) <= 200
                self.popups.append((method.text, bool(method.show_alert)))
            return True
        if isinstance(method, SendDocument):
            self.files.append((method.document.filename, method.document.data.decode()))  # type: ignore[union-attr]
        if isinstance(method, SendPhoto):
            self.photos += 1
        if isinstance(method, (SendDocument, SendPhoto)):
            self.last_id += 1
            return self._put(self.last_id, method.caption or "", method.reply_markup).as_(bot)
        if isinstance(method, GetFile):
            return File(file_id="f", file_unique_id="f", file_path="f")
        if isinstance(method, DeleteMessage) and method.message_id in self.undeletable:
            raise TelegramBadRequest(method=method, message="Bad Request: message can't be deleted")
        return await super().make_request(bot, method, timeout)


class _Limiter(RateLimiter):
    def reset(self) -> None:
        self._windows.clear()


class Desk(Phone):
    """The bot of :class:`_TypeEstate`, at the hands of the superadmin or (*as_user*) of a user."""

    def __init__(self, estate: _TypeEstate) -> None:  # noqa: F811
        self.estate = estate
        settings, users = estate.settings, _Users()
        self.limiter = _Limiter()

        async def no_traffic(_keys: object) -> dict[int, object]:
            return {}

        self.services = SimpleNamespace(
            users=users, settings=settings, key_templates=estate.svc, key_types=estate.own, relays=estate.relays,
            key_bundles=estate.service, xray=estate.xray, hysteria=estate.hysteria, modules=_Modules(), awg=None, geo=None, routing=None, audit=estate.audit, miniapp=None,
            traffic_stats=SimpleNamespace(refresh_views=no_traffic, cached_for_keys=no_traffic),
            vpn_keys=VpnKeyQueryService(vpn_keys=estate.vpn_keys, users=users),  # type: ignore[arg-type]
            key_bundle_views=KeyBundleViewService(bundles=estate.bundle_repo, users=users,  # type: ignore[arg-type]
                                                  settings=settings, audit=estate.audit))
        super().__init__(*(module.router for module in ROUTERS), services=self.services, rate_limiter=self.limiter,
                         settings=settings, admin_flow_lock=None)
        self.chat = Session()
        for middleware in self.session.middleware:
            self.chat.middleware(middleware)
        self.session = self.bot.session = self.chat
        self.who = ADMIN
        self.panel("a panel")

    def time_passes(self) -> None:
        """The limit of how often keys are made is over."""
        self.limiter.reset()

    def as_user(self, user_id: int) -> None:
        self.who = user_id
        self.state = self.dp.fsm.get_context(self.bot, user_id, user_id)

    def _from(self) -> dict[str, Any]:
        return {"from_user": User(id=self.who, is_bot=False, first_name="User", username=f"user{self.who}")}

    def _message(self, message_id: int, **fields: Any) -> Message:
        return Message(message_id=message_id, date=datetime.now(timezone.utc), chat=Chat(id=self.who, type="private"), **fields)

    async def tap(self, data: str, on: int | None = None) -> None:
        """Press a button; the message under it is the last one with buttons."""
        assert len(data.encode()) <= 64, data
        self.chat.popups.clear()
        with_buttons = [i for i, held in self.chat.buttons.items() if held and i in self.chat.screen]
        message = self._message(on or max(with_buttons, default=self.last()), text="x")
        await self.dp.feed_update(self.bot, Update(update_id=1, callback_query=CallbackQuery(
            id="1", chat_instance="x", data=data, message=message, **self._from())))

    async def type(self, text: str) -> None:
        self.chat.last_id += 1
        self.chat.screen[self.chat.last_id] = text
        await self.dp.feed_update(self.bot, Update(update_id=1, message=self._message(
            self.chat.last_id, text=text, **self._from())))

    async def send_from_page(self, text: str) -> None:
        """``Telegram.WebApp.sendData`` of the page behind the keyboard's button."""
        self.chat.last_id += 1
        self.chat.screen[self.chat.last_id] = "data"
        await self.dp.feed_update(self.bot, Update(update_id=1, message=self._message(
            self.chat.last_id, web_app_data=WebAppData(data=text, button_text="x"), **self._from())))

    async def send_file(self, data: bytes) -> None:
        self.chat.last_id += 1
        self.chat.screen[self.chat.last_id], self.chat.upload = "file", data
        await self.dp.feed_update(self.bot, Update(update_id=1, message=self._message(
            self.chat.last_id, document=Document(file_id="f", file_unique_id="f", file_size=len(data)), **self._from())))

    @property
    def shown(self) -> str:
        return self.chat.screen[self.last()]

    @property
    def buttons(self) -> list[str]:
        return self.chat.buttons.get(self.last(), [])

    def told(self, text: str) -> bool:
        """In a pop-up, or in a message when the press had been answered before it failed."""
        return (text, True) in self.chat.popups or text in self.shown

    def button(self, prefix: str) -> str:
        return next(data for data in self.buttons if data.startswith(prefix))


@contextmanager
def _desk(estate: _TypeEstate) -> Any:  # noqa: F811
    try:
        yield Desk(estate)
    finally:
        for module in ROUTERS:
            module.router._parent_router = None


@pytest.fixture
def desk(types: _TypeEstate) -> Any:  # noqa: F811
    with _desk(types) as made:
        yield made


def _index(name: str) -> int:
    return kb.SETTING_NAMES.index(name)


def _choice(name: str, word: str) -> int:
    return SETTINGS[name].words.index(word)


async def _own(desk: Desk, code: str) -> OwnType:
    return await desk.estate.own.get(ADMIN, code)


async def _newest(desk: Desk) -> VpnKey:
    return max(await desk.estate.vpn_keys.list_by_owner(OWNER), key=lambda key: key.id)


def _audited(desk: Desk, action: str) -> list[dict[str, Any]]:
    return [dict(entry["details"]) for entry in desk.estate.audit.items if entry["action"] == action]


# ── the whole way ────────────────────────────────────────────────────────────


async def test_a_type_is_made_changed_and_deleted_from_the_screens(desk: Desk) -> None:
    await desk.tap("tpl:menu")
    await desk.tap(desk.button("kt:menu"))
    assert t("kt_menu_empty") in desk.shown and desk.buttons == ["kt:new", "tpl:menu"]

    await desk.tap("kt:new")
    assert desk.buttons == [*(f"kt:nb:{i}" for i in range(len(MEMBERS))), "kt:ni", "kt:nt", "kt:menu"]
    await desk.tap(f"kt:nb:{MEMBERS.index('xray_tcp')}")
    assert "VLESS TCP" in desk.shown
    for bad in ("Hysteria2", "x" * (TYPE_NAME_MAX + 1), " "):  # a factory name, too long, empty
        await desk.type(bad)
        assert t("tpl_try_again") in desk.shown and not (await desk.estate.own.types(ADMIN)).items
    await desk.type("VLESS Edge")
    assert desk.shown.startswith(t("kt_created")) and "VLESS Edge" in desk.shown
    assert await desk.state.get_state() is None
    own = await _own(desk, "vless-edge")
    assert (own.base, own.settings, own.visibility) == ("xray_tcp", {}, "admins")

    # The server's side is told and has no button.
    settings = desk.estate.settings
    for said in (settings.xray_public_host, str(settings.xray_public_port), settings.xray_sni, settings.xray_reality_public_key, settings.xray_flow):
        assert str(said) in desk.shown.partition(t("kt_locked_title"))[2]
    assert [data for data in desk.buttons if data.startswith("kt:s:")] == [f"kt:s:vless-edge:{_index(n)}" for n in settings_of("xray_tcp")]

    # A choice, then a typed value. Nobody has a key of it: saved at once.
    await desk.tap(f"kt:s:vless-edge:{_index('fingerprint')}")
    await desk.tap(desk.button(f"kt:v:vless-edge:{_index('fingerprint')}:{_choice('fingerprint', 'safari')}:"))
    assert desk.chat.popups == [(t("tpl_saved"), False)] and "<b>safari</b>" in desk.shown
    await desk.tap(f"kt:s:vless-edge:{_index('spiderX')}")
    await desk.type("news")
    assert t("tpl_try_again") in desk.shown, "a path starts with /"
    await desk.type("/news")
    assert (await _own(desk, "vless-edge")).settings == {"fingerprint": "safari", "spiderX": "/news"}
    await desk.tap(f"kt:s:vless-edge:{_index('spiderX')}")
    await desk.tap(desk.button(f"kt:v:vless-edge:{_index('spiderX')}:{kb.USUAL}:"))
    assert (await _own(desk, "vless-edge")).settings == {"fingerprint": "safari"}

    # The names and who may issue it.
    await desk.tap("kt:en:vless-edge")
    await desk.type("Edge  2")
    await desk.tap("kt:ec:vless-edge")
    assert "{type}" in desk.shown
    await desk.type("{flag} {type} {n}")
    assert t("tpl_try_again") in desk.shown, "a single key has no number"
    await desk.type("{type} {proto}")
    assert "<code>Edge 2 VLESS</code>" in desk.shown, "the example"
    await desk.tap(desk.button("kt:vis:vless-edge:e:"))
    own = await _own(desk, "vless-edge")
    assert (own.name, own.name_template, own.visibility) == ("Edge 2", "{type} {proto}", "approved")
    await desk.tap("kt:ec:vless-edge")
    await desk.tap(desk.button("kt:er:vless-edge:"))
    assert (await _own(desk, "vless-edge")).name_template is None
    assert len(_audited(desk, "key_type_updated")) == 7
    assert _audited(desk, "key_type_updated")[0]["new"] == {"fingerprint": "safari"}

    await desk.tap("kt:cp:vless-edge")
    copied = await _own(desk, "edge-2-copy")
    assert (copied.settings, copied.visibility) == ({"fingerprint": "safari"}, "admins")
    await desk.tap("kt:menu")
    assert [data for data in desk.buttons if data.startswith("kt:c:")] == ["kt:c:vless-edge", "kt:c:edge-2-copy"]

    await desk.tap("kt:d:edge-2-copy")
    await desk.tap(desk.button("kt:dok:edge-2-copy:"))
    assert desk.chat.popups == [(t("tpl_deleted"), False)]
    assert [own.code for own in (await desk.estate.own.types(ADMIN)).items] == ["vless-edge"]
    # A button of a deleted type.
    await desk.tap("kt:c:edge-2-copy")
    assert desk.chat.popups == [(t("kt_err_missing"), True)]


async def test_a_type_in_use_says_whom_a_change_reaches_before_it_is_saved(desk: Desk) -> None:
    estate = desk.estate  # noqa: F811
    own = await estate.type("Свой")
    template, first = await estate.subscription("xray_tcp", own.member)
    second = await estate.create_from(template)
    single = await estate.single(own)
    before = {bundle.id: await estate.served(bundle) for bundle in (first, second)}
    index, safari = _index("fingerprint"), _choice("fingerprint", "safari")

    await desk.tap(f"kt:s:svoy:{index}")
    await desk.tap(f"kt:v:svoy:{index}:{safari}:{type_version(own)}")
    assert t("tpl_doc_diff_title", name="Свой") in desk.shown
    assert t("kt_reach_subscriptions", count=2) in desk.shown and t("kt_reach_singles", count=1) in desk.shown
    assert (await _own(desk, "svoy")).settings == {}, "nothing is saved yet"
    assert {bundle.id: await estate.served(bundle) for bundle in (first, second)} == before
    old_save = desk.button("kt:ok:")

    # Another difference takes its place: the button of the first one saves nothing.
    await desk.tap(f"kt:v:svoy:{index}:{_choice('fingerprint', 'chrome')}:{type_version(own)}")
    await desk.tap(old_save)
    assert desk.chat.popups == [(t("tpl_nothing_pending"), True)] and (await _own(desk, "svoy")).settings == {}

    await desk.tap(f"kt:v:svoy:{index}:{safari}:{type_version(own)}")
    await desk.tap(desk.button("kt:ok:"))
    assert (await _own(desk, "svoy")).settings == {"fingerprint": "safari"}
    assert _audited(desk, "key_type_updated")[-1]["new"] == {"fingerprint": "safari"}
    after = await estate.served(first)
    assert [link for link in after if link not in before[first.id]] == [link for link in after if _asked(link)["fp"] == "safari"]
    assert len(after) == 2 and len(set(after) & set(before[first.id])) == 1, "the factory key next to it is as it was"
    assert _asked(estate.xray.connection_link(await estate.vpn_keys.get_by_id(single.id)))["fp"] == "safari"
    # The same button again: there is nothing left to save.
    await desk.tap(old_save)
    assert desk.chat.popups == [(t("tpl_nothing_pending"), True)]

    # Who may issue it changes nothing that is issued: saved at once.
    await desk.tap("kt:c:svoy")
    await desk.tap(desk.button("kt:vis:svoy:e:"))
    assert (await _own(desk, "svoy")).visibility == "approved" and desk.chat.popups == [(t("tpl_saved"), False)]
    # A name nobody's client shows: asked, and said so.
    await desk.tap("kt:en:svoy")
    await desk.type("Другой")
    assert t("kt_reach_nobody") in desk.shown
    await desk.tap(desk.button("kt:ok:"))
    assert (await _own(desk, "svoy")).name == "Другой" and await estate.served(first) == after


async def test_a_change_under_an_open_screen_is_never_lost(desk: Desk) -> None:
    estate = desk.estate  # noqa: F811
    own = await estate.type("Свой")
    index = _index("fingerprint")
    old = f"kt:v:svoy:{index}:{_choice('fingerprint', 'safari')}:{type_version(own)}"
    changed = await estate.change(own, settings={"spiderX": "/a"})
    for stale in (old, f"kt:v:svoy:{index}:{kb.USUAL}:{type_version(own)}", f"kt:vis:svoy:e:{type_version(own)}",
                  f"kt:er:svoy:{type_version(own)}", f"kt:dok:svoy:{type_version(own)}"):
        await desk.tap(stale)
        assert desk.chat.popups == [(t("tpl_doc_err_stale"), True)], stale
    assert await _own(desk, "svoy") == changed

    # A value typed under an older screen.
    await desk.tap(f"kt:s:svoy:{_index('spiderX')}")
    changed = await estate.change(changed, settings={"spiderX": "/b"})
    await desk.type("/mine")
    assert t("tpl_doc_err_stale") in desk.shown and await _own(desk, "svoy") == changed
    assert await desk.state.get_state() is None

    # The difference is on the screen, somebody else saves: it is shown anew over what there is now.
    await estate.single(own)
    await desk.tap(f"kt:v:svoy:{index}:{_choice('fingerprint', 'safari')}:{type_version(changed)}")
    await estate.change(changed, settings={"spiderX": "/c"})
    await desk.tap(desk.button("kt:ok:"))
    assert desk.chat.popups == [(t("tpl_doc_err_stale"), True)] and desk.shown.startswith(t("tpl_doc_stale"))
    assert "<code>/c</code>" in desk.shown and (await _own(desk, "svoy")).settings == {"spiderX": "/c"}
    await desk.tap(desk.button("kt:ok:"))
    assert (await _own(desk, "svoy")).settings == {"fingerprint": "safari", "spiderX": "/b"}


async def test_a_value_the_server_would_refuse_is_told_at_once(desk: Desk) -> None:
    await desk.estate.type("Свой", "xray_http_multi")
    before = await _own(desk, "svoy")
    for name, typed in (("xPaddingBytes", "50-200"), ("scMaxEachPostBytes", "2000000"), ("xmux.maxConcurrency", "8"),
                        ("xmux.hMaxReusableSecs", "много"), ("spiderX", "")):
        await desk.tap(f"kt:s:svoy:{_index(name)}")
        assert f"<code>{name}</code>" in desk.shown
        await desk.type(typed)
        assert t("tpl_try_again") in desk.shown, name
        assert await _own(desk, "svoy") == before
    # An empty message is no way to clear a name: there is a button for that.
    await desk.estate.change(before, name_template="{type}")
    for ask in ("kt:en:svoy", "kt:ec:svoy"):
        await desk.tap(ask)
        await desk.type(" ")
        assert t("tpl_try_again") in desk.shown
    assert (await _own(desk, "svoy")).name_template == "{type}"
    # A number no button has, and a setting the base does not have.
    await desk.tap(f"kt:s:svoy:{len(kb.SETTING_NAMES)}")
    assert desk.chat.popups == [(t("invalid_callback_btn"), True)]
    await desk.estate.type("Быстрый", "hysteria2")
    await desk.tap(f"kt:s:bystryy:{_index('fingerprint')}")
    assert desk.chat.popups == [(t("invalid_callback_btn"), True)]
    await desk.tap("kt:im:bystryy")
    assert desk.chat.popups == [(t("kt_card_no_settings"), True)]
    await desk.tap("kt:nb:9")
    assert desk.chat.popups == [(t("invalid_callback_btn"), True)]


async def test_a_type_in_use_is_not_deleted_and_shows_where_it_is(desk: Desk) -> None:
    estate = desk.estate  # noqa: F811
    own = await estate.type("Свой")
    template, bundle = await estate.subscription("xray_tcp", own.member)
    single = await estate.single(own)
    theirs = await estate.single(own, actor=ADMIN)
    await desk.tap("kt:d:svoy")
    assert "Свой" in desk.shown
    places = desk.buttons
    assert places[0] == f"tpl:t:{template.id}" and f"bundle:open:{bundle.id}" in places
    for place in places[:-1]:  # each of them opens
        await desk.tap(place)
        assert not desk.chat.popups, place
    # The question was asked while nobody had it.
    await desk.tap(f"kt:dok:svoy:{type_version(own)}")
    assert f"tpl:t:{template.id}" in desk.buttons and (await _own(desk, "svoy")) == own

    await estate.svc.update(ADMIN, template.id, members=[TemplateMember("xray_tcp", ROUTE_DIRECT)], confirmed=True)
    await estate.svc.apply(ADMIN, template.id)
    for key in (single, theirs):
        await estate.xray.revoke_xray_key(ADMIN, key.id)
    await desk.tap("kt:d:svoy")
    await desk.tap(desk.button("kt:dok:svoy:"))
    assert not (await estate.own.types(ADMIN)).items
    # A revoked key of it still opens, called by its base.
    await desk.tap(f"key:open:{single.id}:{OWNER}:0")
    assert not desk.chat.popups and "VLESS TCP" in desk.shown


# ── who may ──────────────────────────────────────────────────────────────────


async def test_the_section_is_the_superadmins_alone(desk: Desk) -> None:
    own = await desk.estate.type("Свой")
    version, mark = type_version(own), "0" * 12
    buttons = ["kt:menu", "kt:new", "kt:nb:0", "kt:ni", "kt:nt", f"kt:nc:{mark}", "kt:c:svoy", "kt:s:svoy:0", f"kt:v:svoy:0:0:{version}",
               "kt:en:svoy", "kt:ec:svoy", f"kt:er:svoy:{version}", f"kt:vis:svoy:e:{version}", "kt:tx:svoy", "kt:im:svoy", "kt:cp:svoy",
               "kt:d:svoy", f"kt:dok:svoy:{version}", f"kt:ok:{mark}", "kt:t:svoy", "kt:tg:svoy:d", "kt:tr:1"]
    handlers = [h for module in (admin_key_types, admin_key_type_sources) for h in module.router.callback_query.handlers]
    assert len(handlers) == len(buttons) - 2, "one button each; the names and the import share a handler"
    desk.as_user(OWNER)
    for data in buttons:
        await desk.tap(data)
        assert desk.chat.popups == [(t("err_insufficient_rights"), True)], data
    for state in admin_key_types.KeyTypeStates.__all_states__:
        await desk.state.set_state(state)
        await desk.type("/news")
        assert t("err_insufficient_rights") in desk.shown, state
    assert (await _own(desk, "svoy")) == own and not _audited(desk, "key_type_updated")


# ── single keys: both wizards ────────────────────────────────────────────────


async def _wizard(desk: Desk, first: str, *, fingerprint: str | None) -> str:
    """Through the note, the fingerprint when it is asked for and «no end»; the confirm screen."""
    prefix = "keys:route" if first.startswith("keys:") else "admin:croute"
    await desk.tap(first)
    if any(data.startswith(prefix) for data in desk.buttons):
        await desk.tap(next(data for data in desk.buttons if data.startswith(prefix)))
    await desk.type("заметка")
    if fingerprint is not None:
        await desk.tap(f"fp:{fingerprint}")
    assert "expiry:permanent" in desk.buttons, desk.shown
    await desk.tap("expiry:permanent")
    return desk.shown


async def test_a_user_issues_a_key_of_a_type_that_is_for_them(desk: Desk) -> None:
    estate = desk.estate  # noqa: F811
    own = await estate.type("VLESS Edge", settings={"fingerprint": "safari"}, visibility="approved")
    plain = await estate.type("Без отпечатка", visibility="approved")
    await estate.type("Скрытый")
    desk.as_user(OWNER)
    await desk.tap("keys:create")
    offered = [data for data in desk.buttons if data.startswith("keys:create:own:")]
    assert offered == ["keys:create:own:vless-edge", f"keys:create:own:{plain.code}"] == desk.buttons[-3:-1], "behind the factory ones"

    shown = await _wizard(desk, "keys:create:own:vless-edge", fingerprint=None)
    assert "VLESS Edge" in shown and t("kt_fingerprint_fixed", fingerprint="safari") in shown
    await desk.tap("create:confirm")
    key = await _newest(desk)
    assert (key.own_type, key.payload.get("fingerprint")) == (own.code, None), "nobody chose one: the type's is not written down as a choice"
    assert _asked(estate.xray.connection_link(key))["fp"] == "safari"

    desk.time_passes()
    shown = await _wizard(desk, f"keys:create:own:{plain.code}", fingerprint="chrome")
    assert "Fingerprint: chrome" in shown
    await desk.tap("create:confirm")
    key = await _newest(desk)
    assert (key.own_type, key.payload["fingerprint"]) == (plain.code, "chrome")

    # Not theirs, not there, and not theirs any more while the confirm screen is open.
    for gone in ("keys:create:own:skrytyy", "keys:create:own:nope"):
        await desk.tap(gone)
        assert desk.chat.popups == [(t("kt_err_gone"), True)]
    desk.time_passes()
    await _wizard(desk, "keys:create:own:vless-edge", fingerprint=None)
    await estate.change(own, visibility="admins")
    count = len(await estate.vpn_keys.list_by_owner(OWNER))
    await desk.tap("create:confirm")
    assert desk.chat.popups == [(t("kt_err_gone"), True)]
    assert len(await estate.vpn_keys.list_by_owner(OWNER)) == count
    await desk.tap("keys:create")
    assert "keys:create:own:vless-edge" not in desk.buttons


async def test_an_abandoned_wizard_leaves_nothing_of_a_type_to_the_next(desk: Desk) -> None:
    estate = desk.estate  # noqa: F811
    await estate.type("VLESS Edge", settings={"fingerprint": "safari"}, visibility="approved")
    desk.as_user(OWNER)
    await desk.tap("keys:create:own:vless-edge")
    shown = await _wizard(desk, "keys:create:xray", fingerprint="chrome")
    assert "VLESS TCP" in shown and "Edge" not in shown and "Fingerprint: chrome" in shown
    await desk.tap("create:confirm")
    key = await _newest(desk)
    assert (key.own_type, key.payload["fingerprint"]) == (None, "chrome")


async def test_a_type_goes_with_the_protocol_of_its_base(desk: Desk) -> None:
    estate = desk.estate  # noqa: F811
    await estate.type("Быстрый", "hysteria2", visibility="approved")
    await estate.type("VLESS Edge", visibility="approved")
    desk.as_user(OWNER)
    await desk.tap("keys:create")
    assert "keys:create:own:bystryy" in desk.buttons
    await estate.set_policy(None, protocols_off=frozenset({"hysteria2"}))
    await desk.tap("keys:create")
    assert "keys:create:own:vless-edge" in desk.buttons and "keys:create:own:bystryy" not in desk.buttons
    await desk.tap("keys:create:own:bystryy")
    assert desk.chat.popups == [(t("kt_err_gone"), True)]


async def test_the_admin_issues_a_key_of_a_type_to_somebody(desk: Desk) -> None:
    estate = desk.estate  # noqa: F811
    own = await estate.type("Свой", settings={"fingerprint": "safari"})
    await desk.state.set_state(admin.AdminCreateKeyStates.choosing_type)
    await desk.state.update_data(owner_user_id=OWNER)
    shown = await _wizard(desk, f"admin:cown:svoy:{OWNER}", fingerprint=None)
    assert "Свой" in shown and t("kt_fingerprint_fixed", fingerprint="safari") in shown
    await desk.tap("admin:cconfirm")
    key = await _newest(desk)
    assert (key.own_type, key.owner_user_id, key.created_by) == (own.code, OWNER, ADMIN)
    # A button of another person's screen.
    await desk.state.set_state(admin.AdminCreateKeyStates.choosing_type)
    await desk.state.update_data(owner_user_id=OWNER + 1)
    await desk.tap(f"admin:cown:svoy:{OWNER}")
    assert desk.chat.popups == [(t("action_stale"), True)]


# ── the fingerprint ──────────────────────────────────────────────────────────


async def test_a_fingerprint_of_the_type_is_told_not_changed(desk: Desk) -> None:
    estate = desk.estate  # noqa: F811
    own = await estate.type("Свой", visibility="approved")
    key = await estate.single(own)
    assert f"key:fp:{key.id}" in _callbacks(key_actions_keyboard(key))
    own = await estate.change(own, settings={"fingerprint": "safari"})
    assert f"key:fp:{key.id}" not in _callbacks(key_actions_keyboard(key))
    card = key_detail_text(key, viewer_user_id=OWNER)
    assert t("kt_fingerprint_fixed", fingerprint="safari") in card and "Свой" in card and t("kt_card_base", base="VLESS TCP") in card
    # The button of a card drawn before; the choice of a screen opened before.
    desk.as_user(OWNER)
    refused = t("kt_err_fingerprint_fixed", fingerprint="safari")
    await desk.tap(f"key:fp:{key.id}")
    assert desk.told(refused) and await desk.state.get_state() is None
    await estate.change(own, settings={})
    await desk.tap(f"key:fp:{key.id}")
    await estate.change(await _own(desk, "svoy"), settings={"fingerprint": "safari"})
    await desk.tap("fp:chrome")
    assert desk.told(refused)
    assert (await estate.vpn_keys.get_by_id(key.id)).payload["fingerprint"] == key.payload["fingerprint"]


async def test_a_subscription_says_how_many_keys_took_the_fingerprint(desk: Desk) -> None:
    estate = desk.estate  # noqa: F811
    own = await estate.type("Свой", settings={"fingerprint": "safari"})
    free = await estate.type("Свободный")
    _template, bundle = await estate.subscription("xray_tcp", own.member, free.member, "hysteria2")
    desk.as_user(OWNER)
    await desk.tap(f"bundle:fp:{bundle.id}")
    await desk.tap("fp:chrome")
    assert t("bundle_fp_updated", count=2) in desk.shown and t("bundle_fp_kept", count=1) in desk.shown
    links = await estate.served(bundle)
    assert sorted(_asked(link)["fp"] for link in links if link.startswith("vless")) == ["chrome", "chrome", "safari"]
    children = await estate.children(bundle.id)
    assert bundle_fp_updated_text([key for key in children if key.own_type is None], 1) == t("bundle_fp_updated", count=1)

    # Every VLESS key has it from its type: no row, and a button of an older card says why.
    _other, fixed = await estate.subscription(own.member, "hysteria2")
    assert not bundle_has_vless(await estate.children(fixed.id))
    await desk.tap(f"bundle:open:{fixed.id}")
    assert f"bundle:fp:{fixed.id}" not in desk.buttons
    await desk.tap(f"bundle:fp:{fixed.id}")
    assert desk.chat.popups == [(t("err_bundle_fp_nothing"), True)]


@pytest.mark.parametrize("asks", [True, False], ids=["a free key", "all fixed"])
async def test_the_wizard_of_a_subscription_asks_only_for_what_counts(desk: Desk, asks: bool) -> None:
    estate = desk.estate  # noqa: F811
    own = await estate.type("Свой", settings={"fingerprint": "safari"})
    template = await estate.make("basic", members=[TemplateMember(own.member), TemplateMember("xray_tcp" if asks else "hysteria2")])
    data = {"key_type": keys.BUNDLE_KEY_TYPE, "bundle_kind": "basic", "bundle_template": template.id}
    assert await keys._bundle_takes_fingerprint(desk.services, OWNER, data) is asks  # type: ignore[arg-type]
    assert await keys._bundle_takes_fingerprint(desk.services, OWNER, {**data, "bundle_template": None})  # type: ignore[arg-type]


# ── the test key ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("base", "scheme"), [("xray_tcp", "vless"), ("xray_http_antisib", "vless"), ("hysteria2", "hysteria2")])
async def test_the_test_key_is_a_single_key_for_a_day(desk: Desk, base: str, scheme: str) -> None:
    estate = desk.estate  # noqa: F811
    await estate.add_relay("ru1")
    relay = await estate.relay("ru1")
    own = await estate.type("Свой <1>", base)
    await desk.tap(f"kt:c:{own.code}")
    await desk.tap(f"kt:t:{own.code}")
    assert desk.buttons == [f"kt:tg:{own.code}:d", f"kt:tg:{own.code}:{relay.id}", f"kt:c:{own.code}"]
    await desk.tap(f"kt:tg:{own.code}:{relay.id}")
    key, = await estate.vpn_keys.list_by_owner(ADMIN)
    assert (key.own_type, key.relay, key.note, key.status) == (own.code, "ru1", "Тест: Свой <1>", VpnKeyStatus.ACTIVE)
    left = datetime.fromisoformat(str(key.expires_at)) - datetime.now(timezone.utc)
    assert timedelta(hours=23, minutes=58) < left <= timedelta(hours=24)
    said = "\n".join(desk.texts)
    assert f"{scheme}://" in said and t("kt_test_check", hours=24) in said and desk.chat.photos == 1, "the link, what to check, the QR"
    revoke = next(data for held in desk.chat.buttons.values() for data in held if data.startswith("kt:tr:"))
    assert revoke == f"kt:tr:{key.id}"
    # Until the button, or the expiry job that ends every key.
    assert [due.id for due in await estate.vpn_keys.list_expired_active((datetime.now(timezone.utc) + timedelta(hours=25)).isoformat())] == [key.id]
    await desk.tap(revoke)
    assert (await estate.vpn_keys.get_by_id(key.id)).status is VpnKeyStatus.REVOKED
    assert t("kt_test_revoked") in "\n".join(desk.texts)
    await desk.tap(revoke)  # twice is once
    assert not desk.chat.popups
    # The limit of the ordinary wizard counts it.
    await desk.tap(f"kt:tg:{own.code}:d")
    assert desk.chat.popups[0][1] and len(await estate.vpn_keys.list_by_owner(ADMIN)) == 1


async def test_the_test_key_goes_round_no_rule(desk: Desk) -> None:
    estate = desk.estate  # noqa: F811
    own = await estate.type("Свой")
    await estate.add_relay("ru1")
    relay = await estate.relay("ru1")
    await estate.relays.delete(ADMIN, relay.id, with_keys=False)
    await desk.tap(f"kt:tg:svoy:{relay.id}")
    assert desk.chat.popups == [(t("relay_unavailable"), True)] and not await estate.vpn_keys.list_by_owner(ADMIN)
    # «Отозвать» of a key that is no test key: a factory one, somebody's, one of a subscription.
    _template, bundle = await estate.subscription("xray_tcp", own.member)
    child = next(key for key in await estate.children(bundle.id) if key.own_type)
    for key in (await estate.single(), await estate.single(own), child):
        await desk.tap(f"kt:tr:{key.id}")
        assert desk.chat.popups == [(t("tpl_nothing_pending"), True)]
        assert (await estate.vpn_keys.get_by_id(key.id)).status is VpnKeyStatus.ACTIVE


# ── what fits ────────────────────────────────────────────────────────────────


def _worst(base: str, letter: str) -> OwnType:
    """As long as they come."""
    full = {"fingerprint": "firefox", "spiderX": "/" + letter * 127, "mode": "packet-up", "xPaddingBytes": "1000-1000", "noGRPCHeader": True,
            "scMaxEachPostBytes": "100000-1000000", "scMinPostsIntervalMs": "100-1000", "xmux.maxConnections": "10-16",
            "xmux.cMaxReuseTimes": "1000-10000", "xmux.hMaxRequestTimes": "10000-100000", "xmux.hMaxReusableSecs": "10000-86400",
            "xmux.hKeepAlivePeriod": 3600}
    return OwnType(code="c" * 20, name=letter * TYPE_NAME_MAX, base=base, name_template=letter * TEMPLATE_MAX_CHARS, visibility="approved",
                   settings={name: value for name, value in full.items() if name in settings_of(base)})


@pytest.mark.parametrize("language", ["ru", "en"])
@pytest.mark.parametrize("letter", ["Щ", "<"], ids=["a letter", "a mark that is escaped"])
@pytest.mark.parametrize("base", MEMBERS)
def test_every_text_and_button_fits_telegram(base: str, letter: str, language: str, types: _TypeEstate) -> None:  # noqa: F811
    settings, limits = types.settings, ServerLimits()
    own = _worst(base, letter)
    usage = TypeUsage(9_999, 9_999, 9_999, ())
    bare = replace(own, settings={}, name="x", name_template=None, visibility="admins")
    relays = [make_relay(999_999_990 + i, f"r{i}") for i in range(3)]
    holders = [KeyHolder(999_999_999, 9_999_999_999, None), KeyHolder(999_999_999, 9_999_999_999, 999_999_999)]
    found = Imported(base=base, settings=own.settings, states=frozenset(), skipped=("s" * 40,) * 64, unsupported=("u" * 40,) * 64)
    with use_locale(language):
        texts = [
            types_text([(own, 9_999)] * TYPES_MAX), card_text(own, usage, settings, "&" * 200),
            new_type_text(own, settings), *(setting_text(own, name, settings, limits) for name in settings_of(base)),
            difference_text(own, type_changes(bare, own), usage, settings, shown=True, stale=True),
        ]
        answer = f"{import_text(found)}\n\n{difference_text(own, type_changes(bare, own), usage, settings, shown=True)}"
        markups = [
            kb.types_keyboard([(own, 9_999)]), kb.new_type_keyboard(), kb.type_card_keyboard(own), kb.client_name_keyboard(own),
            *(kb.setting_keyboard(own, name, SETTINGS[name].words) for name in settings_of(base)), kb.delete_keyboard(own),
            kb.in_use_keyboard(own, (), holders, ADMIN), kb.test_servers_keyboard(own, relays, direct=True),
            kb.test_key_keyboard(999_999_999, own.code), kb.confirm_keyboard("0" * 12, f"kt:c:{own.code}"),
            kb.import_new_keyboard("0" * 12), create_key_keyboard(own=[own]), admin_key_type_keyboard(9_999_999_999, own=[own]),
        ]
    # Telegram counts what is left of the HTML; the bot's own cap of an edited screen counts all of it.
    assert max(len(unescape(re.sub(r"<[^<>]+>", "", text))) for text in [*texts, answer]) <= LIMIT
    assert letter == "<" or max(len(text) for text in texts) <= LIMIT
    for markup in markups:
        assert all(len(data.encode()) <= 64 for data in _callbacks(markup))
        assert all(button.text.strip() and len(button.text) <= 64 for row in markup.inline_keyboard for button in row)


async def test_the_single_keys_lead_to_the_types(desk: Desk) -> None:
    own = await desk.estate.type("Свой", name_template="{type}!")
    await desk.tap("tpl:sg")
    assert t("tpl_sg_own") in desk.shown and "{type}!" in desk.shown and "kt:c:svoy" in desk.buttons
    assert [data for data in _callbacks(singles_keyboard(await desk.estate.svc.single_types())) if data.startswith("kt:")] == [f"kt:c:{own.code}"]
    assert "kt:menu" in _callbacks(templates_menu_keyboard([]))
    # Its key is called by its name wherever a key is.
    key = await desk.estate.single(own)
    assert key_type_title(key) == "Свой" != member_title("xray_tcp")
