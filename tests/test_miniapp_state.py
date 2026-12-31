"""What the bot and the page of the template editor say to each other (services/miniapp_state.py).

miniapp/tests/samples.json is read by the page's tests too (miniapp/tests/core.test.mjs, run by CI and,
where node is installed, from here): the names a person sees, the text that comes back and the address
are the same on both sides.
"""

from __future__ import annotations

import base64
import json
import shutil
import subprocess
import zlib
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from models.dto import SUBS_OFF, SUBS_ON, Relay, ServerPolicy
from services.key_naming import PREFERENCE_MARKS, NameStyle, style_display_name
from services.key_templates import (
    FACTORY_MEMBERS,
    BundleTemplate,
    NameContext,
    Placeholder,
    TemplateMember,
    expand,
    render_name,
)
from services.key_templates_admin import SAMPLE_RAND, _label_prefix
from services.key_types import KeyTypes, OwnType
from services.miniapp_state import PROTOCOL, SEND_MAX_BYTES, URL_MAX, page_state, page_url, template_of
from services.relay import RelaySnapshot
from services.template_document import apply_document, parse_template, template_changes, template_version, write_template

MINIAPP = Path(__file__).resolve().parent.parent / "miniapp"
FLAG = "🇳🇱"


def _relay(number: int, name: str, label: str, location: str, *, served: bool = True) -> Relay:
    return Relay(id=number, name=name, label=label, host="192.0.2.77", source_ips=(), enabled=True, note=None, created_at="", updated_at="",
                 created_by=None, updated_by=None, location=location, policy=ServerPolicy(subs=SUBS_ON if served else SUBS_OFF))


RELAYS = RelaySnapshot.of([
    _relay(1, "ru1", "🇷🇺➜", "internal"), _relay(2, "de", "de ", "external"), _relay(3, "off", "off_", "external", served=False),
])
HOLDERS = (Placeholder("city", "Амстердам", {"ru1": "Москва"}), Placeholder("tail", ""))
TYPES = KeyTypes((
    OwnType("vless-edge", "VLESS Edge", "xray_tcp", {"fingerprint": "safari"}, "{flag} {type} {rand:3}"),
    OwnType("tihiy", "Тихий | дом", "xray_http_antisib", {"mode": "packet-up"}, visibility="approved"),
    OwnType("hy", "Второй", "hysteria2"),
))

TEMPLATES = {
    "own names and descriptions": BundleTemplate(
        id=7, name="Семья | дом", kind="basic", visibility="approved",
        description="Для **дома**\n\n# не примечание\nстиль: тоже нет | да", description_en="For the [house](https://example.com/a)",
        members=(
            TemplateMember("xray_tcp", "direct", "{flag} Основной {rand}"), TemplateMember("hysteria2", "direct", None),
            TemplateMember("xray_tcp", "relay:ru1", "{relay}{city} | {proto} {n}"), TemplateMember("hysteria2", "relays:external", "{route} {rand:8}{mark}"),
            TemplateMember("xray_http_multi", "relays", "{city} {profile} {label}"), TemplateMember("xray_http_base", "relays", None),
            TemplateMember("xray_tcp", "relay:off", "никогда"))),
    "the factory composition": BundleTemplate(id=2, name="extended", slug="extended", kind="extended", members=FACTORY_MEMBERS["extended"]),
    "all the servers, by protocol": BundleTemplate(
        id=8, name="По протоколам", kind="basic", order="protocol", members=(
            TemplateMember("xray_tcp", "all", "{proto} {route} {n}"), TemplateMember("hysteria2", "all", None),
            TemplateMember("xray_http_multi", "servers:direct,relay:de,relay:off", "{profile} {n}"),
            TemplateMember("xray_tcp", "relay:ru1", "никогда"), TemplateMember("xray_http_base", "relays:internal", None))),
    "chosen servers, by server": BundleTemplate(
        id=9, name="Выбранные", kind="extended", members=(
            TemplateMember("xray_tcp", "servers:direct,relay:de", "{proto} {route} {n}"), TemplateMember("xray_tcp", "all", "все {route}"),
            TemplateMember("hysteria2", "servers:direct,relay:de", None), TemplateMember("hysteria2", "all", "{city} {n}"),
            TemplateMember("xray_http_base", "servers:relay:de,relay:ru1", None))),
    "own key types": BundleTemplate(
        id=10, name="Свои", kind="basic", members=(
            TemplateMember("own:vless-edge", "all", None), TemplateMember("xray_tcp", "all", None),
            TemplateMember("own:tihiy", "direct", None), TemplateMember("own:tihiy", "relay:ru1", "{type}: {proto} {profile} {mark} {n}"),
            TemplateMember("own:hy", "servers:direct,relay:de", None), TemplateMember("hysteria2", "direct", "[{type}] {label}"))),
    "a new one": BundleTemplate(id=0, name="Новый", kind="basic", visibility="admins", members=(TemplateMember("hysteria2", "relays:internal", "#1 {tail}HY"),)),
}
_ONE = BundleTemplate(id=5, name="T", kind="basic", members=(TemplateMember("xray_tcp"),))


def _named(text: str, route: str = "direct") -> BundleTemplate:
    return replace(_ONE, members=(TemplateMember("xray_tcp", route, text),))


# What is wrong: [where, code]. The bot refuses the same (test_the_page_finds_what_the_bot_refuses).
WRONG: dict[str, tuple[BundleTemplate, list[list[object]]]] = {
    "empty": (replace(_ONE, members=()), [[None, "no_members"]]),
    "name": (replace(_ONE, name="я" * 41), [["name", "title"]]),
    "description": (replace(_ONE, description="о" * 501), [["description", "description"]]),
    "twice": (replace(_ONE, members=(TemplateMember("xray_tcp"), TemplateMember("xray_tcp", name="x"))), [[1, "twice"]]),
    "relay": (_named("x", "relay:gone"), [[0, "route"]]),
    "a type that is gone": (replace(_ONE, members=(TemplateMember("own:gone"),)), [[0, "type"]]),
    "a relay of the list": (_named("x", "servers:direct,relay:gone,relay:ru1"), [[0, "route"]]),
    "renders empty on main of all": (_named("{relay}", "all"), [[0, "renders_empty"]]),
    "renders empty on main of the list": (_named("{relay}", "servers:direct,relay:ru1"), [[0, "renders_empty"]]),
    "long": (_named("x" * 121), [[0, "name_long"]]),
    "braces": (_named("{rand"), [[0, "braces"]]),
    "unknown": (_named("{nope} x"), [[0, "unknown"]]),
    "rand": (_named("{rand:13}"), [[0, "rand"]]),
    "renders empty": (_named("{tail}"), [[0, "renders_empty"]]),
    "renders empty on one server": (_named("{relay}"), [[0, "renders_empty"]]),
    "renders long": (_named("x" * 65), [[0, "renders_long"]]),
    "too many bytes": (_named("🟢" * 22), [[0, "renders_bytes"]]),
}


def names_of(template: BundleTemplate, types: KeyTypes = TYPES) -> list[str]:
    """The names a person sees, by the bot's own rules (KeyTemplateService.preview)."""
    out = []
    for n, slot in enumerate(expand(
            template.members, [r.name for r in RELAYS.for_subscriptions], RELAYS.locations, template.order), start=1):
        marker = next((r.label for r in RELAYS.relays if r.name == slot.relay), "")
        own, base = types.of(slot.member), types.base(slot.member)
        assert base is not None
        label = f"{_label_prefix(base)}_{SAMPLE_RAND[:5]}"
        text = slot.name if slot.name is not None or own is None else own.name_template
        out.append(
            style_display_name(label, base, marker if slot.relay else None, NameStyle(template.kind), FLAG)
            if text is None else
            render_name(text, NameContext(base, label, SAMPLE_RAND, slot.relay, marker, FLAG, PREFERENCE_MARKS[base], n, own.name if own else ""), HOLDERS))
    return out


def _samples() -> dict[str, Any]:
    return dict(json.loads((MINIAPP / "tests" / "samples.json").read_text(encoding="utf-8")))


# ── there ────────────────────────────────────────────────────────────────────


def test_the_samples_are_what_the_bot_sends() -> None:
    """Changed on purpose: write miniapp/tests/samples.json anew and look at the page's tests."""
    samples = _samples()
    assert {case["title"] for case in samples["cases"]} == set(TEMPLATES)
    for case in samples["cases"]:
        template = TEMPLATES[case["title"]]
        assert case["state"] == page_state(template, RELAYS, HOLDERS, flag=FLAG, language="ru", types=TYPES)
        assert case["names"] == names_of(template)
    for case in samples["wrong"]:
        template, problems = WRONG[case["title"]]
        assert case["problems"] == problems
        assert case["state"] == page_state(
            template, RELAYS, HOLDERS, flag=FLAG, language="en", types=TYPES, needs_members=case["title"] == "empty")


def _unpacked(url: str) -> dict[str, Any]:
    packed = url.partition("#t=")[2]
    return dict(json.loads(zlib.decompress(base64.urlsafe_b64decode(packed + "=" * (-len(packed) % 4)), -15)))


def test_the_template_is_behind_the_hash_and_short() -> None:
    state = page_state(TEMPLATES["own names and descriptions"], RELAYS, HOLDERS, flag=FLAG, language="ru", types=TYPES)
    url = page_url("https://app.example.net/x/", state)
    # Everything before the «#» is what the hosting sees.
    assert url.startswith("https://app.example.net/x/#t=") and url.count("#") == 1
    assert _unpacked(url) == state == _unpacked(_samples()["address"])
    assert len(url) < 1200 < URL_MAX


def test_no_address_and_nobodys_name_goes_to_the_page() -> None:
    relays = RelaySnapshot.of([_relay(1, "ru1", "relay 192.0.2.77 ", "internal")])
    holders = (Placeholder("at", "2001:db8::1", {"ru1": "198.51.100.4"}), Placeholder("time", "12:30:45"), Placeholder("v", "1.2.3"))
    text = json.dumps(page_state(TEMPLATES["the factory composition"], relays, holders, flag=FLAG, language="en"), ensure_ascii=False)
    for secret in ("192.0.2.77", "2001:db8", "198.51.100"):
        assert secret not in text
    assert "12:30:45" in text and "1.2.3" in text


# ── back ─────────────────────────────────────────────────────────────────────


def _node() -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed here (CI runs miniapp/tests)")
    return node


def test_the_pages_own_tests_pass() -> None:
    done = subprocess.run([_node(), "--test", str(MINIAPP / "tests" / "core.test.mjs")], capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-1000:]


def test_the_page_and_the_text_make_the_same_template() -> None:
    """The document the page writes and the one the bot writes are read as the same template: the one
    that was opened."""
    script = ("import {{documentOf, stateOf}} from '{core}'; import {{readFileSync}} from 'node:fs';"
              "const all = JSON.parse(readFileSync('{samples}', 'utf8')).cases;"
              "console.log(JSON.stringify(all.map((one) => documentOf(stateOf(one.state)))))")
    code = script.format(core=(MINIAPP / "core.js").as_uri(), samples=MINIAPP / "tests" / "samples.json")
    done = subprocess.run([_node(), "--input-type=module", "-e", code], capture_output=True, text=True, timeout=60, check=True)
    for case, text in zip(_samples()["cases"], json.loads(done.stdout), strict=True):
        template = TEMPLATES[case["title"]]
        doc, problems = parse_template(text)
        assert not problems and template_of(text) == template.id
        assert (doc.version or "") == (template_version(template) if template.id else "")
        by_text, _ = parse_template(write_template(template, []))
        old = template if template.id else None
        assert apply_document(doc, old) == apply_document(by_text, old)
        if old is not None:
            assert template_changes(old, apply_document(doc, old)) == []
        assert len(text.encode()) < SEND_MAX_BYTES


@pytest.mark.parametrize(("text", "expected"), [
    ("# id: 12\nname: x", 12), ("\n #id:0\nname: x", 0), ("name: x\n# id: 12", None), ("# id: 99999999999\n", None), ("", None), ("# id: x", None),
])
def test_which_template_it_was(text: str, expected: int | None) -> None:
    assert template_of(text) == expected


def test_the_page_says_which_bots_it_understands() -> None:
    said = json.loads((MINIAPP / "miniapp.json").read_text(encoding="utf-8"))
    core = (MINIAPP / "core.js").read_text(encoding="utf-8")
    assert said["app"] == "vpnbot-template-editor" and said["protocols"][-1] == PROTOCOL
    assert f"export const PROTOCOL = {PROTOCOL};" in core and f"export const PROTOCOLS = {said['protocols']};" in core


# What the reader of v3.9.0 knew (its MEMBER_WORDS, the routes of its catalogue, the fields): the page
# is published before the bot is updated, so what it writes for protocol 1 is made of these alone.
OLD_FIELDS = {"name", "version", "style", "access", "description ru", "description en"}
OLD_MEMBERS = {"vless", "vless-tcp", "xhttp-base", "xhttp-multi", "xhttp-antisib", "hysteria2"}
OLD_ROUTES = {"direct", "relays", "relays:internal", "relays:external"}


def test_the_page_still_speaks_to_a_bot_that_was_not_updated() -> None:
    """samples.json `old`: states the bots of the earlier protocols sent and the texts their own page
    answered with. The page writes them still (core.test.mjs) — and this bot reads them as well: the
    text may come from an editor that was open while the bot was updated."""
    old = _samples()["old"]
    assert sorted({case["state"]["p"] for case in old}) == list(range(1, PROTOCOL))
    assert all(("o" in case["state"]) == (case["state"]["p"] > 1) and ("t" in case["state"]) == (case["state"]["p"] > 2) for case in old)
    for case in old:
        doc, problems = parse_template(case["text"])
        assert not problems and doc.order == case["state"].get("o")
        assert [[m.member, m.route, m.name or ""] for m in doc.members] == case["state"]["m"]
    for case in [case for case in old if case["state"]["p"] == 1]:
        head, _, keys = case["text"].partition("\n\n" if not case["state"]["d"] else "\n\nvless")
        fields = {line.partition(":")[0] for line in head.split("\n") if line and line[0] not in " #"}
        assert fields <= OLD_FIELDS
        for line in ("vless" + keys if case["state"]["d"] else keys).split("\n"):
            member, route = line.split("|")[:2]
            assert member in OLD_MEMBERS and (route in OLD_ROUTES or route.startswith("relay:"))


def test_the_page_loads_nothing_foreign() -> None:
    page = (MINIAPP / "index.html").read_text(encoding="utf-8")
    assert page.count("https://") == 2 and page.count("https://telegram.org/js/telegram-web-app.js") == 2, "in the policy and in the tag"
    assert "default-src 'none'" in page and "unsafe" not in page and " style=" not in page and "onclick=" not in page
    for name in ("app.js", "core.js", "dom.js", "inflate.js", "keytype.js", "strings.js", "style.css", "typeform.js"):
        text = (MINIAPP / name).read_text(encoding="utf-8")
        for bad in ("fetch(", "XMLHttpRequest", "sendBeacon", "WebSocket", "innerHTML", "eval(", "localStorage", "@import", "url("):
            assert bad not in text, f"{name}: {bad}"
