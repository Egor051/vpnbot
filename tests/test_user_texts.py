"""services/user_texts.py: what a slot shows, and what the list of slots promises (docs/user-texts.md)."""

from __future__ import annotations

import logging
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from bot.availability import FULL_AVAILABILITY, Availability
from bot.bundles import _subscription_block, bundle_notices
from bot.formatters import keys_page_text, main_menu_text, note_prompt_text, xhttp_profile_prompt, xray_config_text
from bot.keyboards.common import FAQ_TOPICS, faq_keyboard
from bot.protocol_texts import _FAQ_SPECS, _FAQ_VISIBLE, faq_answer, faq_topics
from db.database import Database
from db.legacy_user_texts import LEGACY_USER_TEXTS
from i18n import en, ru, t, use_locale
from repositories.user_texts import TEXT_BYTES_MAX, StoredText, UserTextRepository
from services.protocol_availability import ALL_PROTOCOLS, Protocol
from services.template_text import LANGUAGES, fill_html, plain
from services.user_texts import (
    ALERT,
    GROUPS,
    HTML,
    MESSAGE_MAX,
    RAW_MAX,
    SLOTS,
    UserTexts,
    UserTextService,
    faq_slot,
    readable,
    show,
    user_text,
)

CATALOGUES = {"ru": ru.STRINGS, "en": en.STRINGS}
WRITTEN = [slot for slot in SLOTS.values() if not slot.automatic]
PLACEHOLDER = re.compile(r"\{(\w+)\}")
USER = SimpleNamespace(id=100, first_name="Анна", username="anna")


def owner(hidden: tuple[str, ...] = (), **texts: str) -> None:
    """The owner's texts: ``slot__ru="…"``; ``faq_answer_<topic>__ru`` for a whole answer."""
    made = {}
    for name, text in texts.items():
        slot, _, language = name.rpartition("__")
        made[slot.replace("faq_answer_", "faq:"), language] = text
    show(UserTexts(made, frozenset(hidden)))


# ── the list ─────────────────────────────────────────────────────────────────


def test_the_slots_are_the_ones_the_owner_was_promised() -> None:
    counts = {group: len([slot for slot in WRITTEN if slot.group == group]) for group in GROUPS}
    assert counts == {"menu": 4, "keys": 13, "access": 15, "notify": 12, "faq": 9}
    # What the bot says since a later version: nobody has read another text there before.
    assert {slot.id for slot in WRITTEN} - LEGACY_USER_TEXTS.keys() == {
        "key_expired_suspended", "quota_warning", "quota_ended", "access_paused", "access_resumed", "access_term_changed"}
    assert {slot.group for slot in SLOTS.values()} == set(GROUPS)
    # Every topic of the FAQ has one answer to change, `device` its own piece.
    assert {faq_slot(topic) for topic, _ in FAQ_TOPICS} == {slot.id for slot in SLOTS.values() if slot.automatic} | {"faq_device"}
    assert {topic for topic, _ in FAQ_TOPICS} == set(_FAQ_SPECS)


@pytest.mark.parametrize("slot", WRITTEN, ids=lambda slot: slot.id)
@pytest.mark.parametrize("language", LANGUAGES)
def test_the_placeholder_and_the_old_text_fit_the_slot(slot: object, language: str) -> None:
    slot = SLOTS[slot.id]  # type: ignore[attr-defined]
    placeholder = CATALOGUES[language][slot.id]
    old = LEGACY_USER_TEXTS.get(slot.id, {}).get(language, placeholder)
    assert set(PLACEHOLDER.findall(placeholder)) == set(PLACEHOLDER.findall(old)) == set(slot.params)
    assert len(re.sub(r"<[^>]+>", "", placeholder)) <= slot.max_len and len(plain(old)) <= slot.max_len
    if slot.kind != HTML:
        assert "<" not in placeholder and plain(old) == old
    for catalogue in CATALOGUES.values():
        assert catalogue[slot.where]


def test_nothing_that_is_a_whole_message_can_be_hidden() -> None:
    fixed = {slot.id for slot in SLOTS.values() if not slot.can_hide}
    assert {slot.id for slot in SLOTS.values() if slot.kind == ALERT or slot.group in ("access", "notify")} <= fixed
    assert fixed - {slot.id for slot in SLOTS.values() if slot.group in ("access", "notify")} == {
        "menu_footer", "choose_relay_route", "rt_key_text", "faq_trouble_hy2", "btn_faq_device"}


def test_the_protocol_of_an_answer_is_the_one_its_topic_goes_with() -> None:
    for topic, _ in FAQ_TOPICS:
        protocol = SLOTS[faq_slot(topic)].protocol
        if protocol is not None:
            assert not _FAQ_VISIBLE[topic](Availability(ALL_PROTOCOLS - {protocol}, subscription_enabled=True))
            assert _FAQ_VISIBLE[topic](FULL_AVAILABILITY)


# ── the order ────────────────────────────────────────────────────────────────


def test_the_owners_text_then_the_other_language_then_the_placeholder() -> None:
    owner(usage_rules__ru="Правило", menu_footer__ru="Низ", menu_footer__en="Footer")
    with use_locale("en"):
        assert user_text("usage_rules") == "Правило"  # a rule in a foreign language is better than none
        assert user_text("menu_footer") == "Footer"
        assert user_text("menu_greeting", name="A") == "Hello, A!"
    with use_locale("ru"):
        assert (user_text("usage_rules"), user_text("menu_footer")) == ("Правило", "Низ")
    show(UserTexts())
    with use_locale("ru"):
        assert user_text("usage_rules") == ru.STRINGS["usage_rules"]


def test_an_answer_of_the_faq_has_no_placeholder() -> None:
    assert user_text("faq:connect") == ""
    with pytest.raises(KeyError):
        user_text("faq:device")
    with pytest.raises(KeyError):
        user_text("btn_help")


# ── what an admin or a user may write ────────────────────────────────────────


def test_a_name_is_never_read_as_marks_or_placeholders() -> None:
    owner(menu_greeting__ru="**{name}**, привет! {rules}", usage_rules__ru="<b>1</b> & <script>")
    user = SimpleNamespace(id=1, first_name="{rules} **x** <i>{name}</i> &", username=None)
    with use_locale("ru"):
        text = main_menu_text(user)  # type: ignore[arg-type]
    assert text.startswith("<b>{rules} **x** &lt;i&gt;{name}&lt;/i&gt; &amp;</b>, привет! {rules}\n\n"
                           "&lt;b&gt;1&lt;/b&gt; &amp; &lt;script&gt;\n\n")


def test_an_alert_and_a_button_are_plain_text() -> None:
    owner(blocked_callback__ru="Стоп <b> & **x**", btn_faq_device__ru="1 & 1?")
    with use_locale("ru"):
        assert user_text("blocked_callback") == "Стоп <b> & **x**"
        assert faq_keyboard(1).inline_keyboard[3][0].text == "1 & 1?"


def test_a_value_is_html_and_fills_every_place() -> None:
    assert fill_html("{banner} и **{banner}** {x}", {"banner": "<b>&amp;</b>{x}"}) == "<b>&amp;</b>{x} и <b><b>&amp;</b>{x}</b> {x}"


# ── a hidden text leaves no hole ─────────────────────────────────────────────


def test_a_hidden_text_leaves_no_hole(owner_texts: None) -> None:
    hideable = frozenset(slot.id for slot in SLOTS.values() if slot.can_hide)
    show(UserTexts({}, hideable))
    settings = SimpleNamespace(subscription_public_port=2096, hysteria2_sni="sub.example.org", hysteria2_host="203.0.113.10")
    with use_locale("ru"):
        assert main_menu_text(USER) == t("menu_footer")  # type: ignore[arg-type]
        assert keys_page_text([], 0, viewer_user_id=100) == f"{t('keys_my_title')}\n\n{t('keys_page_empty')}"
        assert note_prompt_text() == t("key_note_prompt")
        assert xray_config_text("vless://x") == "vless://x"
        assert not re.search(r"\n\n\n|\n$|>\n\n<b>[^\n]+</b>\n(?!\n)", xhttp_profile_prompt())
        notices = bundle_notices(FULL_AVAILABILITY)
        assert notices == [t("bundle_awg_separate")]
        block = _subscription_block(SimpleNamespace(token="t"), settings, "ru1.example.net")  # type: ignore[arg-type]
        assert block[0].startswith("<code>https://sub.example.org") and len(block) == 4 and block[-1].startswith("<code>")
        assert len(_subscription_block(SimpleNamespace(token="t"), settings)) == 1  # type: ignore[arg-type]
        assert faq_topics(FULL_AVAILABILITY) == [] and faq_answer("connect", FULL_AVAILABILITY) is None


def test_hidden_pieces_of_an_answer_leave_the_rest(owner_texts: None) -> None:
    show(UserTexts({}, frozenset({"faq_connect_apps_awg", "faq_connect_apps_links", "faq_support_contact", "faq_security_logs"})))
    with use_locale("ru"):
        connect, support = faq_answer("connect", FULL_AVAILABILITY), faq_answer("support", FULL_AVAILABILITY)
        security = faq_answer("security", FULL_AVAILABILITY)
    assert connect is not None and "Рекомендуемые приложения" not in connect and "\n\n\n" not in connect
    assert support is not None and support.startswith(ru.STRINGS["faq_support_include"])
    assert security is not None and security.startswith("<b>Шифрование.</b>")
    show(UserTexts({}, frozenset({"faq_connect_apps_awg"})))
    with use_locale("ru"):
        connect = faq_answer("connect", FULL_AVAILABILITY)
    assert connect is not None and "приложения:</b> для Xray и Hysteria2 — " in connect


# ── the FAQ ──────────────────────────────────────────────────────────────────


def test_a_whole_answer_of_the_owner_and_the_topics_visibility() -> None:
    owner(faq_answer_mtu__ru="**Своё** про MTU", faq_answer_server_restart__ru="Ночью, {when}.")
    no_awg = Availability(ALL_PROTOCOLS - {Protocol.AWG}, subscription_enabled=True)
    with use_locale("ru"):
        assert faq_answer("mtu", FULL_AVAILABILITY) == "<b>Своё</b> про MTU"
        # The answer is the owner's, the topic still goes with its protocol.
        assert faq_answer("mtu", no_awg) is None
        assert "mtu" not in dict(faq_topics(no_awg))
        assert (faq_answer("server_restart", FULL_AVAILABILITY) or "").startswith("Ночью, по числам")
        assert "Xray" in (faq_answer("connect", FULL_AVAILABILITY) or "")
    with use_locale("en"):
        assert faq_answer("mtu", FULL_AVAILABILITY) == "<b>Своё</b> про MTU"


def test_a_hidden_topic_is_not_in_the_list() -> None:
    owner(hidden=("faq:security", "faq_device"), faq_answer_security__ru="Своё")
    topics = dict(faq_topics(FULL_AVAILABILITY))
    assert "security" not in topics and "device" not in topics and len(topics) == len(FAQ_TOPICS) - 2
    assert faq_answer("security", FULL_AVAILABILITY) is None and faq_answer("device", FULL_AVAILABILITY) is None


# ── what is stored ───────────────────────────────────────────────────────────


def _row(slot: str, text: str | None, language: str = "ru") -> StoredText:
    return StoredText(slot, language, text, None, "t", None)


def test_a_damaged_row_is_logged_and_its_placeholder_shown(caplog: pytest.LogCaptureFixture) -> None:
    rows = [_row("usage_rules", "  "), _row("menu_footer", "a\x00b"), _row("menu_greeting", "x" * (RAW_MAX + 1)),
            _row("no_such_slot", "x"), _row("one_key_one_device", "Правило"), _row("trial_offer", None)]
    with caplog.at_level(logging.WARNING):
        texts = readable(rows, frozenset({"usage_rules", "menu_footer", "gone"}))
    assert dict(texts.texts) == {("one_key_one_device", "ru"): "Правило"}
    # A text that cannot be hidden is shown whatever the table says.
    assert texts.hidden == {"usage_rules"}
    for name in ("usage_rules", "menu_footer", "menu_greeting", "no_such_slot"):
        assert name in caplog.text
    assert "trial_offer" not in caplog.text and "a\x00b" not in caplog.text


def test_the_room_for_the_marks_is_not_for_the_words() -> None:
    """A text that is too long for its slot is damaged; its marks and the address of a link do not count."""
    link = f"[{'x' * 300}](https://e.com/{'y' * 400})" + "x" * (MESSAGE_MAX - 300)
    assert len(link) > MESSAGE_MAX
    rows = [_row("trial_offer", "x" * (MESSAGE_MAX + 1)), _row("trial_offer", link, "en"),
            _row("blocked_callback", "x" * 201), _row("blocked_callback", "x" * 200, "en")]
    assert readable(rows, frozenset()).texts.keys() == {("trial_offer", "en"), ("blocked_callback", "en")}


async def test_a_damaged_table_does_not_stop_the_bot(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    db = Database(tmp_path / "vpn.db")
    await db.connect()
    try:
        await db.bootstrap()
        await db.conn.execute("INSERT INTO user_texts (slot, language, text, updated_at) VALUES ('usage_rules', 'ru', x'ff00', 't')")
        await db.conn.execute("INSERT INTO user_texts (slot, language, text, updated_at) VALUES ('menu_footer', 'ru', 'Низ', 't')")
        await db.conn.execute("INSERT INTO user_text_flags (slot, hidden) VALUES ('faq:stats', 1), ('faq:mtu', 0)")
        await db.commit()
        with caplog.at_level(logging.WARNING):
            await UserTextService(UserTextRepository(db)).load()
    finally:
        await db.close()
    with use_locale("ru"):
        assert user_text("usage_rules") == ru.STRINGS["usage_rules"]
        assert user_text("menu_footer") == "Низ"
        topics = dict(faq_topics(FULL_AVAILABILITY))
        assert "stats" not in topics and "mtu" in topics
    assert "usage_rules" in caplog.text


async def test_a_value_too_long_is_not_read_at_all(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    longest = RAW_MAX
    assert longest * 4 == TEXT_BYTES_MAX and longest > max(slot.max_len for slot in SLOTS.values())
    db = Database(tmp_path / "vpn.db")
    await db.connect()
    try:
        await db.bootstrap()
        for slot, text, previous in (("usage_rules", "x" * (TEXT_BYTES_MAX + 1), None), ("trial_offer", "😀" * longest, None),
                                     ("menu_footer", "Низ", "x" * (TEXT_BYTES_MAX + 1)), ("s" * 101, "x", None)):
            await db.conn.execute(
                "INSERT INTO user_texts (slot, language, text, previous, updated_at) VALUES (?, 'ru', ?, ?, 't')", (slot, text, previous))
        await db.conn.execute("INSERT INTO user_text_flags (slot, hidden) VALUES (?, 1), ('faq:stats', 1)", ("s" * 101,))
        await db.commit()
        repo = UserTextRepository(db)
        with caplog.at_level(logging.WARNING):
            rows = {row.slot: (row.text, row.previous) for row in await repo.texts()}
            hidden = await repo.hidden()
    finally:
        await db.close()
    assert rows == {"usage_rules": (None, None), "trial_offer": ("😀" * longest, None), "menu_footer": ("Низ", None), "b''": ("x", None)}
    assert "faq:stats" in hidden and not [name for name in hidden if len(name) > 100]
    assert "usage_rules" in caplog.text and "menu_footer" in caplog.text
