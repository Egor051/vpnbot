"""«✏️ Тексты бота» as the admin sees it (docs/user-texts.md): every tap and every typed line goes through the
real routers, their filters and the states of a real dispatcher, over a real database updated from schema 57.

* a text is changed, previewed on its whole screen, saved, brought back and put to its placeholder; it is seen
  at once;
* nothing that breaks a screen is saved: the length, a placeholder unknown or left out, the longest values;
* what somebody else changed meanwhile is not overwritten;
* only the superadmin; the audit log names the slot, never the text.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import make_relay, relay_services
from test_input_prompt import Phone
from test_key_bundle_reconcile import ADMIN, OWNER, _Audit, _Modules, _settings, _Users
from test_key_type_screens import Desk as KeyTypeDesk
from test_key_type_screens import Session
from test_schema_upgrade_path import _materialise

from bot import user_text_screens
from bot.availability import FULL_AVAILABILITY, Availability
from bot.bundle_choice import message_length
from bot.formatters import main_menu_text
from bot.handlers import admin_user_texts, callbacks
from bot.keyboards import admin_user_texts as kb
from bot.keyboards.admin import ADMIN_GROUPS, admin_group_keyboard
from bot.keyboards.common import FAQ_TOPICS
from bot.protocol_texts import automatic_faq_answer, faq_answer
from bot.user_text_screens import Place, longest_screen, preview, visible_now
from config.settings import Settings
from db.database import Database
from db.legacy_user_texts import LEGACY_USER_TEXTS
from i18n import en, ru, t, use_locale
from models.dto import User
from repositories.user_texts import UserTextRepository
from services.errors import AccessDenied, InvalidOperation
from services.key_templates import TemplateError
from services.protocol_availability import VPN_PROTOCOLS, Protocol
from services.relay import EMPTY_RELAYS
from services.template_text import LANGUAGES, fill_html, from_html, parse
from services.user_texts import ALERT, FAQ_PREFIX, HTML, RAW_MAX, SLOTS, UserTexts, UserTextService, drafted, show, shown, user_text
from services.user_texts_admin import BOTH, StaleText, UserTextAdmin


pytestmark = pytest.mark.timeout(60)
ROUTERS = (admin_user_texts, callbacks)
READER = SimpleNamespace(id=OWNER, first_name="Анна", username="anna")
OTHER = 4242


class _Admins(_Users):
    """Two superadmins; the rest as ever."""

    async def require_superadmin(self, user_id: int) -> User:
        return await super().require_superadmin(ADMIN if user_id == OTHER else user_id)


class _Clock:
    """A second later on every look."""

    def __init__(self) -> None:
        self.seconds = 0

    def now(self) -> str:
        self.seconds += 1
        return f"2026-12-31T00:{self.seconds // 60:02}:{self.seconds % 60:02}+00:00"


class Desk(KeyTypeDesk):
    """The bot at the hands of the superadmin."""

    def __init__(self, db: Database, settings: Settings) -> None:
        self.db, self.audit = db, _Audit()
        self.loader = UserTextService(UserTextRepository(db))
        users = _Admins()
        self.svc = UserTextAdmin(repo=UserTextRepository(db), texts=self.loader, users=users, audit=self.audit,  # type: ignore[arg-type]
                                 clock=_Clock())  # type: ignore[arg-type]
        self.services = SimpleNamespace(settings=settings, modules=_Modules(), users=users, user_texts=self.svc, relays=relay_services())

        async def longest(slot_id: str) -> int:
            return longest_screen(slot_id, await user_text_screens.current_place(self.services))  # type: ignore[arg-type]

        self.svc.longest = longest
        Phone.__init__(self, *(module.router for module in ROUTERS), services=self.services)
        self.chat = Session()
        for middleware in self.session.middleware:
            self.chat.middleware(middleware)
        self.session = self.bot.session = self.chat
        self.who = ADMIN
        self.panel("a panel")

    async def edit(self, slot: str, language: str, text: str) -> None:
        """From the card of *slot* to the preview of *text*."""
        await self.tap(f"utx:s:{slot}")
        await self.tap(self.button(f"utx:e:{slot}:{language}"))
        await self.type(text)

    async def rows(self, slot: str) -> dict[str, tuple[str | None, str | None]]:
        cur = await self.db.conn.execute("SELECT language, text, previous FROM user_texts WHERE slot = ?", (slot,))
        return {row["language"]: (row["text"], row["previous"]) for row in await cur.fetchall()}

    def seen(self, language: str = "ru") -> str:
        """The main menu of a user, now."""
        with use_locale(language):
            return main_menu_text(READER)  # type: ignore[arg-type]


async def _desk(tmp_path: Path, *, updated: bool) -> AsyncIterator[Desk]:
    path = tmp_path / "vpn.db"
    if updated:
        await _materialise(path, 57)
    db = Database(path)
    await db.connect()
    try:
        users = "INSERT OR IGNORE INTO users (telegram_user_id, role, created_at, updated_at) VALUES (?, 'SUPERADMIN', 't', 't')"
        if updated:
            await db.conn.execute(users, (ADMIN,))
            await db.commit()
        await db.bootstrap()
        for user_id in (ADMIN, OTHER):
            await db.conn.execute(users, (user_id,))
        await db.commit()
        made = Desk(db, _settings(tmp_path))
        await made.loader.load()
        yield made
    finally:
        for module in ROUTERS:
            module.router._parent_router = None
        await db.close()


@pytest.fixture
async def desk(tmp_path: Path) -> AsyncIterator[Desk]:
    async for made in _desk(tmp_path, updated=True):
        yield made


@pytest.fixture
async def new_desk(tmp_path: Path) -> AsyncIterator[Desk]:
    async for made in _desk(tmp_path, updated=False):
        yield made


# The slots younger than the texts a bot is updated with, and what an owner might write there.
SAID_SINCE = {
    "key_expired_suspended": "Ключ {type} #{id} отключён, продлить — @support",
    "quota_warning": "Осталось мало: {quota}. Нужно больше — @support",
    "quota_ended": "Лимит вышел: {quota}. Нужно больше — @support",
    "access_paused": "{reason}: {what}. Вопросы — @support",
    "access_resumed": "Снова работает: {what}",
    "access_term_changed": "Новый срок:\n{terms}",
}


# ── the way of a change ──────────────────────────────────────────────────────


@pytest.mark.parametrize("language", LANGUAGES)
async def test_from_the_menu_to_a_new_text_and_back(desk: Desk, language: str) -> None:
    before = desk.seen(language)
    # Every text the users read before the update is the owner's. The messages the bot has sent since are not yet.
    await desk.tap("utx:g:stub:0")
    assert [data for data in desk.buttons if data.startswith("utx:s:")] == [f"utx:s:{slot}" for slot in SAID_SINCE]
    await desk.tap("utx:menu")
    assert t("utx_menu_left", count=len(SAID_SINCE)) in desk.shown
    await desk.tap(desk.button("utx:g:menu"))
    await desk.tap(desk.button("utx:s:usage_rules"))
    assert "МАКС" in desk.shown and "MAX" in desk.shown and t("utx_where_menu") in desk.shown
    await desk.tap(desk.button(f"utx:e:usage_rules:{language}"))
    # The prompt, then the text to copy: exactly what the users read now.
    prompt, current = desk.texts[-2:]
    assert t("utx_ask_limit", max=2000) in prompt and prompt.split("\n\n")[1].endswith("</code>.")
    assert current.startswith("<pre>") and ("МАКС" if language == "ru" else "MAX") in current

    await desk.type("**Новые** правила & <b>")
    screen = desk.texts[-2]
    assert screen == before.replace(before.split("\n\n")[1], "<b>Новые</b> правила &amp; &lt;b&gt;").replace("Анна", "User")
    assert desk.shown == t("utx_confirm") and desk.seen(language) == before  # nothing is saved yet

    await desk.tap(desk.button("utx:w:usage_rules"))
    assert "<b>Новые</b> правила &amp; &lt;b&gt;" in desk.seen(language)
    other = "en" if language == "ru" else "ru"
    assert "Новые" not in desk.seen(other)
    assert "<b>Новые</b> правила" in desk.shown and await desk.state.get_state() is None

    # «Прошлый вариант» in one press; a second one takes it back.
    await desk.tap(desk.button(f"utx:u:usage_rules:{language}"))
    assert desk.seen(language) == before
    await desk.tap(desk.button(f"utx:u:usage_rules:{language}"))
    assert "Новые" in desk.seen(language)


async def test_with_every_text_written_no_placeholder_is_offered(desk: Desk) -> None:
    for slot, text in SAID_SINCE.items():
        await desk.edit(slot, "ru", text)
        await desk.tap(desk.button("utx:w:"))
    with use_locale("ru"):
        assert user_text("key_expired_suspended", type="AWG", id=5) == "Ключ AWG #5 отключён, продлить — @support"
    await desk.tap("utx:menu")
    assert t("utx_menu_none_left") in desk.shown and "utx:g:stub:0" not in desk.buttons


async def test_a_change_is_cancelled(desk: Desk) -> None:
    before = desk.seen()
    await desk.edit("usage_rules", "ru", "Новые")
    await desk.tap("utx:s:usage_rules")
    assert await desk.state.get_state() is None and desk.seen() == before
    # The button of the preview that is still in the chat has nothing to save.
    await desk.tap("utx:w:usage_rules")
    assert desk.told(t("utx_err_nothing")) and desk.seen() == before
    await desk.type("Просто сообщение")
    assert desk.seen() == before


async def test_a_new_bot_has_its_placeholders_apart(new_desk: Desk) -> None:
    desk = new_desk
    count = sum(not slot.automatic for slot in SLOTS.values())
    await desk.tap("utx:menu")
    assert t("utx_menu_left", count=count) in desk.shown
    await desk.tap(desk.button("utx:g:stub"))
    assert len([data for data in desk.buttons if data.startswith("utx:s:")]) == kb.PAGE and "utx:g:stub:1" in desk.buttons
    await desk.tap("utx:s:usage_rules")
    assert t("utx_is_placeholder") in desk.shown and ru.STRINGS["usage_rules"] in desk.shown
    assert "utx:g:stub:0" in desk.buttons  # «Назад» leads to where it was opened from
    assert not [data for data in desk.buttons if data.startswith(("utx:u:", "utx:r:"))]
    await desk.edit("usage_rules", "ru", "Мои правила")
    await desk.tap(desk.button("utx:w:"))
    assert "utx:g:stub:0" in desk.buttons and t("utx_is_other") in desk.shown  # the English reader gets the Russian text
    await desk.tap("utx:menu")
    assert t("utx_menu_left", count=count - 1) in desk.shown
    # From its group, «Назад» leads to the group.
    await desk.tap("utx:g:menu:0")
    await desk.tap("utx:s:usage_rules")
    assert "utx:g:menu:0" in desk.buttons
    assert await desk.rows("usage_rules") == {"ru": ("Мои правила", None)}


async def test_the_placeholder_again_and_the_text_back(desk: Desk) -> None:
    before = {language: desk.seen(language) for language in LANGUAGES}
    await desk.tap("utx:s:usage_rules")
    await desk.tap(desk.button("utx:r:"))
    # Asked first, with what the users will read; «Отмена» changes nothing.
    assert ru.STRINGS["usage_rules"] in desk.shown and en.STRINGS["usage_rules"] in desk.shown
    assert "utx:s:usage_rules" in desk.buttons and desk.seen() == before["ru"]
    await desk.tap(desk.button("utx:rr:"))
    assert ru.STRINGS["usage_rules"] in desk.seen() and en.STRINGS["usage_rules"] in desk.seen("en")
    assert not [data for data in desk.buttons if data.startswith("utx:r:")]
    # One button for the two languages: one press put them away.
    assert [data.split(":")[3] for data in desk.buttons if data.startswith("utx:u:")] == [BOTH]
    await desk.tap(desk.button("utx:u:"))
    assert {language: desk.seen(language) for language in LANGUAGES} == before


async def test_two_changes_are_brought_back_one_by_one(desk: Desk) -> None:
    for language in LANGUAGES:
        await desk.edit("usage_rules", language, f"Новые {language}")
        await desk.tap(desk.button("utx:w:"))
    undo = [data for data in desk.buttons if data.startswith("utx:u:")]
    assert [data.split(":")[3] for data in undo] == ["ru", "en"]
    await desk.tap(undo[0])
    assert "МАКС" in desk.seen() and "Новые en" in desk.seen("en")


async def test_what_two_admins_changed_in_one_second_is_brought_back_apart(desk: Desk) -> None:
    for who, language in ((ADMIN, "ru"), (OTHER, "en")):
        desk.svc._clock.seconds = 0  # type: ignore[attr-defined]
        await desk.svc.save(who, "usage_rules", language, f"Новые {language}", (await desk.svc.state(who, "usage_rules")).version(language))
    state = await desk.svc.state(ADMIN, "usage_rules")
    assert len({row.updated_at for row in state.rows.values()}) == 1 and state.undoable == ("ru", "en")


async def test_a_text_that_was_saved_is_the_one_that_is_seen(desk: Desk) -> None:
    """Links may take far more room than their words. The longest text the check lets in is not a damaged one
    for the reader of the table."""
    link = "[a](https://e.com/" + "y" * 400 + ") "
    longest = 0
    for slot in SLOTS.values():
        if slot.kind != HTML or slot.required:
            continue
        for count in range(RAW_MAX // len(link), 0, -1):
            text = (link * count).strip()
            try:
                await desk.svc.save(ADMIN, slot.id, "ru", text, (await desk.svc.state(ADMIN, slot.id)).version("ru"))
            except TemplateError:
                continue
            assert shown().own(slot.id, "ru") == text, slot.id
            longest = max(longest, len(text) - slot.max_len)
            break
    # Over what the reader once added to the words of a slot, and still seen.
    assert longest > 3000


async def test_a_text_is_hidden_and_shown(desk: Desk) -> None:
    before = desk.seen()
    await desk.tap("utx:s:usage_rules")
    await desk.tap(desk.button("utx:h:usage_rules:1"))
    assert t("utx_hidden") in desk.shown and "ПРАВИЛА" not in desk.seen() and "\n\n\n" not in desk.seen()
    await desk.tap("utx:v:usage_rules:ru")
    assert desk.shown == desk.seen().replace("Анна", "User")
    # A change of a hidden text is shown on its screen, and says that it stays hidden.
    await desk.edit("usage_rules", "ru", "Новые")
    assert "Новые" in desk.texts[-2] and t("utx_confirm_hidden") in desk.shown
    await desk.tap("utx:s:usage_rules")
    await desk.tap(desk.button("utx:h:usage_rules:0"))
    assert desk.seen() == before
    # What is a whole message has no such button, and a made-up press is refused.
    await desk.tap("utx:s:menu_footer")
    assert not [data for data in desk.buttons if data.startswith("utx:h:")]
    version = (await desk.svc.state(ADMIN, "menu_footer")).version()
    await desk.tap(f"utx:h:menu_footer:1:{version}")
    assert desk.told(t("utx_err_hide")) and "Выберите действие." in desk.seen()


async def test_an_answer_of_the_faq_as_a_whole(desk: Desk) -> None:
    await desk.tap("utx:g:faq:1")
    await desk.tap("utx:s:faq:support")
    assert t("utx_is_automatic") in desk.shown and not [data for data in desk.buttons if data.startswith("utx:r:")]
    await desk.tap(desk.button("utx:e:faq:support:ru"))
    # The automatic answer in marks, to be changed: it reads back as the very same answer.
    with use_locale("ru"):
        automatic = automatic_faq_answer("support", FULL_AVAILABILITY)
    assert desk.shown == f"<pre>{from_html(automatic).replace('&', '&amp;')}</pre>"
    await desk.type("**Пишите** @me")
    await desk.tap(desk.button("utx:w:"))
    with use_locale("ru"):
        assert faq_answer("support", FULL_AVAILABILITY) == "<b>Пишите</b> @me"
    assert t("utx_answer_fixed") in desk.shown
    # The pieces of the automatic answer say that nobody sees them now.
    await desk.tap("utx:s:faq_support_contact")
    assert t("utx_behind_answer") in desk.shown
    await desk.tap("utx:s:faq:support")
    await desk.tap(desk.button("utx:r:"))
    await desk.tap(desk.button("utx:rr:"))
    with use_locale("ru"):
        assert faq_answer("support", FULL_AVAILABILITY) == automatic
    # A hidden question is not in the list.
    await desk.tap(desk.button("utx:h:"))
    assert t("utx_topic_hidden") in desk.shown
    await desk.tap("utx:v:faq:support:ru")
    assert desk.shown == t("utx_view_hidden")


# ── what is not saved ────────────────────────────────────────────────────────


@pytest.mark.parametrize(("slot", "text", "key", "params"), [
    ("usage_rules", "x" * 2001, "utx_err_text_long", {"max": 2000, "got": 2001}),
    ("usage_rules", "Правила для {name}", "utx_err_bare_placeholder", {"name": "name"}),
    ("menu_greeting", "Привет, {nmae}", "utx_err_text_placeholder", {"name": "nmae", "known": "{name}"}),
    ("server_restart_warning", "Сервер перезагружается", "utx_err_missing", {"names": "{when}"}),
    ("server_restart_warning", "Сервер {wh**en}**", "utx_err_missing", {"names": "{when}"}),
    ("request_cooldown", "Через {hours} ч", "utx_err_missing", {"names": "{minutes}"}),
    ("key_expiry_reminder", "Ключ {type}: {days}", "utx_err_missing", {"names": "{id}"}),
    ("maintenance_broadcast_on", "Работы", "utx_err_missing", {"names": "{banner}"}),
    ("faq_connect_apps_links", "любое", "utx_err_missing", {"names": "{protocols}"}),
    ("usage_rules", "  \n ", "utx_err_empty", {}),
    ("blocked_callback", "x" * 201, "utx_err_bare", {"max": 200, "got": 201}),
    ("blocked_callback", "🔥" * 101, "utx_err_alert", {"max": 200, "over": 2}),
    ("btn_faq_device", "x" * 65, "utx_err_bare", {"max": 64, "got": 65}),
], ids=lambda value: value if isinstance(value, str) and value.startswith("utx_") else "")
async def test_a_text_that_breaks_its_screen_is_refused(desk: Desk, slot: str, text: str, key: str, params: dict[str, Any]) -> None:
    before = await desk.rows(slot)
    await desk.edit(slot, "ru", text)
    expected = t("utx_err_bare" if key == "utx_err_text_long" else key, **params)
    assert expected.replace("&", "&amp;") in desk.shown.replace("&#x27;", "'") and t("tpl_try_again") in desk.shown
    assert desk.buttons == [f"utx:s:{slot}"]
    # The input goes on: the next text is taken.
    assert await desk.state.get_state() is not None and await desk.rows(slot) == before


async def test_the_whole_screen_must_fit_with_the_longest_values(desk: Desk) -> None:
    # Within the limit of the slot, but a name is up to 64 characters and stands there forty times.
    await desk.edit("menu_greeting", "ru", "{name}" * 40)
    assert "4096" in desk.shown and desk.buttons == ["utx:s:menu_greeting"]
    # The banner an admin types is up to 3500 characters.
    await desk.edit("maintenance_broadcast_on", "en", "{banner} {banner}")
    assert "4096" in desk.shown
    # One place more on the same screen, taken by another slot.
    await desk.svc.save(ADMIN, "usage_rules", "en", "&" * 600, (await desk.svc.state(ADMIN, "usage_rules")).version("en"))
    with pytest.raises(InvalidOperation) as refused:
        await desk.svc.check(SLOTS["menu_footer"], "en", "x" * 700)
    assert refused.value.key == "utx_err_screen"
    # …also while that one is hidden: it may come back.
    await desk.svc.set_hidden(ADMIN, "usage_rules", True, (await desk.svc.state(ADMIN, "usage_rules")).version())
    with pytest.raises(InvalidOperation):
        await desk.svc.check(SLOTS["menu_footer"], "en", "x" * 700)


async def test_what_somebody_else_changed_is_not_overwritten(desk: Desk) -> None:
    await desk.edit("usage_rules", "ru", "Мои")
    state = await desk.svc.state(OTHER, "usage_rules")
    await desk.svc.save(OTHER, "usage_rules", "ru", "Чужие", state.version("ru"))
    await desk.tap("utx:w:usage_rules")
    assert desk.told(t("utx_err_stale")) and "Чужие" in desk.seen()
    # A card that is older than the change: none of its buttons does anything.
    for data in (f"utx:h:usage_rules:1:{state.version()}", f"utx:rr:usage_rules:{state.version()}", f"utx:u:usage_rules:ru:{state.version()}"):
        await desk.tap(data)
        assert desk.told(t("utx_err_stale")) and "Чужие" in desk.seen(), data
    # The other language is another text: it can be saved.
    await desk.svc.save(OTHER, "usage_rules", "en", "Theirs", state.version("en"))
    assert "Theirs" in desk.seen("en")


async def test_two_saves_at_once_are_not_mixed(desk: Desk) -> None:
    version = (await desk.svc.state(ADMIN, "usage_rules")).version("ru")
    done = await asyncio.gather(*(desk.svc.save(who, "usage_rules", "ru", f"Текст {who}", version) for who in (ADMIN, OTHER)),
                                return_exceptions=True)
    assert [type(result) for result in done if result is not None] == [StaleText]


# ── who, and what is left of it ──────────────────────────────────────────────


async def test_only_the_superadmin(desk: Desk) -> None:
    version = (await desk.svc.state(ADMIN, "usage_rules")).version()
    before = desk.seen()
    desk.as_user(OWNER)
    for data in ("utx:menu", "utx:g:menu:0", "utx:s:usage_rules", "utx:v:usage_rules:ru", "utx:e:usage_rules:ru", "utx:w:usage_rules",
                 f"utx:h:usage_rules:1:{version}", f"utx:u:usage_rules:ru:{version}", "utx:r:usage_rules", f"utx:rr:usage_rules:{version}"):
        desk.panel("a panel")
        await desk.tap(data, on=desk.last())
        assert desk.shown == "a panel", data
        assert [show_alert for _, show_alert in desk.chat.popups] == [True], data
    assert await desk.state.get_state() is None and desk.seen() == before
    with pytest.raises(AccessDenied):
        await desk.svc.save(OWNER, "usage_rules", "ru", "x", version)


async def test_the_audit_names_the_slot_and_never_the_text(desk: Desk) -> None:
    await desk.edit("usage_rules", "ru", "Секретные правила")
    await desk.tap("utx:w:usage_rules")
    await desk.tap(desk.button("utx:u:"))
    await desk.tap(desk.button("utx:h:"))
    await desk.tap(desk.button("utx:h:"))
    await desk.tap("utx:r:usage_rules")
    await desk.tap(desk.button("utx:rr:"))
    assert desk.audit.actions() == ["user_text_changed", "user_text_previous", "user_text_hidden", "user_text_shown", "user_text_placeholder"]
    assert [item["details"] for item in desk.audit.items][:2] == [
        {"slot": "usage_rules", "languages": ["ru"], "change": "changed"}, {"slot": "usage_rules", "languages": ["ru"], "change": "previous"}]
    assert "Секретные" not in str(desk.audit.items)


async def test_every_card_and_every_view_fits_telegram(desk: Desk) -> None:
    """Session checks the length of a message and of a button's data."""
    for slot in SLOTS:
        await desk.tap(f"utx:s:{slot}")
        assert t("utx_where", where=t(SLOTS[slot].where)) in desk.shown
        for language in LANGUAGES:
            await desk.tap(f"utx:v:{slot}:{language}")
            assert desk.shown and desk.buttons[-1] == f"utx:s:{slot}"
            await desk.tap(f"utx:e:{slot}:{language}")
            assert desk.shown.startswith("<pre>")
            await desk.tap(f"utx:s:{slot}")
        assert len(desk.chat.screen) < 5  # the prompts go with their steps


def test_the_section_is_one_more_button_and_nothing_else() -> None:
    def shown_in(group: str) -> list[str]:
        return [str(button.callback_data) for row in admin_group_keyboard(group).inline_keyboard for button in row]

    assert shown_in("comms") == ["admin:announce", "admin:announce_batches", "utx:menu", "admin:panel"]
    assert not [group for group in ADMIN_GROUPS if group != "comms" and "utx:menu" in shown_in(group)]


# ── the screens of the preview and of the check ──────────────────────────────


def _place(settings: Settings, available: Availability = FULL_AVAILABILITY) -> Place:
    return Place(settings, available, EMPTY_RELAYS)


@pytest.mark.parametrize("slot", list(SLOTS))
def test_the_preview_shows_the_text_and_the_check_measures_it(slot: str, tmp_path: Path, owner_texts: None) -> None:
    place = _place(_settings(tmp_path))
    mark = "ЭТОТ" + "".join(f" {{{name}}}" for name in SLOTS[slot].params)
    for language in LANGUAGES:
        with use_locale(language), drafted(shown().with_text(slot, language, mark)):
            assert "ЭТОТ" in preview(slot, place, READER)  # type: ignore[arg-type]
            # What is switched off can be read all the same.
            assert "ЭТОТ" in preview(slot, _place(place.settings, Availability(frozenset())), READER)  # type: ignore[arg-type]
    short = longest_screen(slot, place)
    assert short <= (200 if SLOTS[slot].kind == ALERT else 4096)
    with drafted(shown().with_text(slot, "ru", mark + "x" * 5000)):
        assert longest_screen(slot, place) >= 5000


def test_what_is_switched_off_is_said_on_the_card(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    nothing = Availability(frozenset({Protocol.XRAY}), subscription_enabled=False)
    hidden = {slot for slot in SLOTS if not visible_now(slot, _place(settings, nothing))}
    assert {"awg_config_hint", "hy2_config_hint", "bundle_config_hint", "choose_relay_route", "faq_trouble_hy2", "faq:mtu"} <= hidden
    assert not {"usage_rules", "xray_config_hint", "faq_connect_apps_links", "faq:connect", "blocked_message"} & hidden
    relays = relay_services(make_relay(1, "ru1")).snapshot
    assert visible_now("choose_relay_route", Place(settings, nothing, relays))


@pytest.mark.parametrize("language", LANGUAGES)
def test_every_automatic_text_reads_back_from_its_marks(language: str, owner_texts: None) -> None:
    catalogue = ru.STRINGS if language == "ru" else en.STRINGS
    texts = [catalogue[slot.id] for slot in SLOTS.values() if not slot.automatic and slot.kind == HTML]
    with use_locale(language):
        texts += [automatic_faq_answer(topic, FULL_AVAILABILITY) for topic, _ in FAQ_TOPICS]
    texts += ["a*<b>b</b>_<i>c</i>", "[x](https://e.com) **y** \\* &lt;b&gt;", "<b>*x*</b>"]
    for text in texts:
        assert fill_html(from_html(text), {}) == text
    assert parse(from_html("**x**")) == parse("\\*\\*x\\*\\*")


async def test_what_is_sent_to_be_copied_can_be_sent_back_as_it_is(desk: Desk) -> None:
    """The texts there were before, the placeholders, the automatic answers with any protocols: to change one
    word in one of them, it must be taken without that change."""
    availabilities = [FULL_AVAILABILITY, *(Availability(frozenset({protocol}), subscription_enabled=False) for protocol in VPN_PROTOCOLS)]
    for slot in SLOTS.values():
        for language in LANGUAGES:
            with use_locale(language):
                if slot.automatic:
                    answers = [automatic_faq_answer(slot.id.removeprefix(FAQ_PREFIX), available) for available in availabilities]
                    texts = [from_html(answer) for answer in answers if answer]
                else:
                    texts = [LEGACY_USER_TEXTS.get(slot.id, {}).get(language), from_html(t(slot.id)) if slot.kind == HTML else t(slot.id)]
            for text in dict.fromkeys(text for text in texts if text is not None):
                assert await desk.svc.check(slot, language, text) == text


async def test_a_draft_is_seen_by_its_own_task_alone() -> None:
    show(UserTexts({("menu_footer", "ru"): "Старый"}))
    seen: list[str] = []

    async def reader() -> None:
        with use_locale("ru"):
            seen.append(user_text("menu_footer"))

    waiting = asyncio.create_task(asyncio.sleep(0))
    with use_locale("ru"), drafted(shown().with_text("menu_footer", "ru", "Новый")):
        assert user_text("menu_footer") == "Новый"
        await waiting
    await asyncio.create_task(reader())
    assert seen == ["Старый"]


def test_the_longest_menu_of_a_new_bot_has_room() -> None:
    with use_locale("ru"):
        assert message_length(main_menu_text(READER)) < 1000  # type: ignore[arg-type]
