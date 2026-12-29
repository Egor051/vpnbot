"""One name for a key type wherever a person reads it (services/key_titles.py)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from bot.formatters import create_type_label, xhttp_profile_label
from bot.keyboards.admin_key_templates import member_keys_keyboard, member_servers_keyboard, singles_keyboard
from i18n import use_locale
from services.key_templates import MEMBERS
from services.key_templates_admin import SingleType
from services.key_titles import PROTOCOL_TITLES, member_title, slot_title
from services.protocol_availability import Protocol
from services.template_document import member_word

STRINGS = Path(__file__).resolve().parent.parent / "miniapp" / "strings.js"
TITLES = {
    "ru": {"xray_tcp": "VLESS TCP", "xray_http_base": "VLESS XHTTP · Базовый", "xray_http_multi": "VLESS XHTTP · Мультиподключение",
           "xray_http_antisib": "VLESS XHTTP · Антисибирский", "hysteria2": "Hysteria2"},
    "en": {"xray_tcp": "VLESS TCP", "xray_http_base": "VLESS XHTTP · Basic", "xray_http_multi": "VLESS XHTTP · Multi-connection",
           "xray_http_antisib": "VLESS XHTTP · Anti-blocking", "hysteria2": "Hysteria2"},
}


def _page_strings(language: str) -> dict[str, str]:
    """The strings of the page, as written: `key: 'text'`, one language after the other."""
    text = STRINGS.read_text(encoding="utf-8")
    ru, en = text.index("ru: {"), text.index("en: {")
    part = text[ru:en] if language == "ru" else text[en:]
    return {quoted or plain: said for quoted, plain, said in re.findall(r"(?:'([\w:]+)'|\b(\w+)): '((?:[^'\\]|\\.)*)'", part)}


@pytest.mark.parametrize("language", ["ru", "en"])
def test_the_names_are_the_agreed_ones_in_the_bot_and_on_the_page(language: str) -> None:
    page = _page_strings(language)
    with use_locale(language):
        assert {member: member_title(member) for member in MEMBERS} == TITLES[language]
        assert {member: page[member] for member in MEMBERS} == TITLES[language]
        # The groups of servers are named alike too.
        words = [button.text for row in member_servers_keyboard("x", "y").inline_keyboard for button in row][:-1]
    assert words == [page[key] for key in ("all", "direct", "relays", "relays:internal", "relays:external", "choose")]


def test_the_page_reads_its_strings_the_same_way() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed here (CI runs miniapp/tests)")
    code = f"import {{STRINGS}} from '{STRINGS.as_uri()}'; console.log(JSON.stringify(STRINGS))"
    done = subprocess.run([node, "--input-type=module", "-e", code], capture_output=True, text=True, timeout=60, check=True)
    said = json.loads(done.stdout)
    for language, titles in TITLES.items():
        assert {member: said[language][member] for member in MEMBERS} == titles
        assert said[language].items() >= _page_strings(language).items()


def test_every_screen_takes_the_name_from_there() -> None:
    assert [button.text for row in member_keys_keyboard("x", "y").inline_keyboard for button in row][:-1] == [*(TITLES["ru"][m] for m in MEMBERS)]
    singles = singles_keyboard({member: SingleType(member) for member in MEMBERS}).inline_keyboard
    assert [row[0].text.rpartition(" · ")[0] for row in singles][:len(MEMBERS)] == [TITLES["ru"][m] for m in MEMBERS]
    assert slot_title("xray_http_base_relay_ru1") == "VLESS XHTTP · Базовый · relay ru1"
    assert slot_title("hysteria2") == "Hysteria2"
    for profile in ("base", "multi", "antisib"):
        title = TITLES["ru"][f"xray_http_{profile}"]
        assert title.startswith(f"{PROTOCOL_TITLES[Protocol.XHTTP]} · ") and title in xhttp_profile_label(profile)
        assert create_type_label("xray", "http", profile) == title
    assert create_type_label("xray", "tcp", relay="ru1").startswith(TITLES["ru"]["xray_tcp"])
    assert create_type_label("hysteria2") == TITLES["ru"]["hysteria2"]


def test_the_text_writes_words_that_are_read_back() -> None:
    assert [member_word(member) for member in ("xray_tcp", "xray_http_base", "xray_http_multi", "xray_http_antisib", "hysteria2")] == [
        "vless-tcp", "vless-xhttp-base", "vless-xhttp-multi", "vless-xhttp-antisib", "hysteria2"]
