"""The form of a key type in the mini app (miniapp/keytype.js, services/miniapp_state.type_state).

miniapp/tests/samples.json `forms`, `form_problems` and `imports` are read by the page's tests too
(miniapp/tests/types.test.mjs, run by CI and, where node is installed, from here): the settings, what
is wrong with them, the names, what is read from a link and the text that comes back are the same on
both sides.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import replace
from typing import Any

import pytest
from test_key_bundle_reconcile import ADMIN
from test_key_type_import import EXTRA, SECRETS, _link, _outbound, _stream, _xhttp, _xhttp_link
from test_key_types import _TypeEstate, estate, types  # noqa: F401 (the fixtures)
from test_miniapp_state import FLAG, HOLDERS, MINIAPP, RELAYS, _node, _samples, _unpacked, names_of

from i18n import t, use_locale
from services.document_text import DocumentError
from services.key_templates import MEMBERS, BundleTemplate, TemplateMember
from services.key_titles import member_title
from services.key_type_document import apply_type, parse_type, type_changes, write_type
from services.key_type_import import _SERVER_FIELDS, DEPTH_MAX, IMPORT_MAX_BYTES, read_import
from services.key_types import (
    CONCURRENCY,
    NEW_CODE,
    POST_BYTES,
    POST_INTERVAL,
    SETTINGS,
    SPIDER_X_MAX,
    TYPE_NAME_MAX,
    KeyTypes,
    OwnType,
    ServerLimits,
    code_for,
    settings_of,
    type_version,
)
from services.key_types_admin import usual_settings
from services.miniapp_state import SEND_MAX_BYTES, URL_MAX, page_url, template_of, type_of, type_state

LIMITS = ServerLimits(known=True)
# A server that was set up to take less.
STRICT = ServerLimits(mode="stream-up", post_bytes=500_000, padding=(200, 300), known=True)
USUAL = {base: usual_settings(base) for base in MEMBERS}
OTHERS = (OwnType("taken", "Занято", "xray_tcp"),)
XMUX_ALL: dict[str, Any] = {"xmux.cMaxReuseTimes": "64-128", "xmux.hMaxRequestTimes": "600-900", "xmux.hMaxReusableSecs": "1800-3000",
                            "xmux.hKeepAlivePeriod": 0}

FORMS: dict[str, tuple[OwnType, ServerLimits]] = {
    "on VLESS TCP": (OwnType("vless-edge", "VLESS Edge", "xray_tcp", {"fingerprint": "safari", "spiderX": "/a b?q=1"}, "{flag} {type} {rand:3}{city}"), LIMITS),
    "every setting": (OwnType("vse", "Все сразу | да", "xray_http_base", {
        "fingerprint": "chrome", "spiderX": "/новости", "mode": "packet-up", "xPaddingBytes": "100-1000", "noGRPCHeader": True,
        "scMaxEachPostBytes": "500000-1000000", "scMinPostsIntervalMs": 30, CONCURRENCY: "16-32", **XMUX_ALL}, "{relay}{type}: {proto} {profile}", "approved"), LIMITS),
    "a copy of a profile": (OwnType("multi", "Мульти", "xray_http_multi", usual_settings("xray_http_multi")), LIMITS),
    "a POST outside packet-up": (OwnType("post", "Без пакетов", "xray_http_base", {
        "scMaxEachPostBytes": 500_000, "scMinPostsIntervalMs": "10-30", "xmux.maxConnections": 2}), LIMITS),
    "a strict server": (OwnType("strict", "Строгий", "xray_http_antisib", {"mode": "stream-one", "xPaddingBytes": "200-250"}), STRICT),
    "on Hysteria2": (OwnType("hy", "Второй", "hysteria2", {}, "{city}{mark} {type}"), LIMITS),
    "a new one": (OwnType("", "Мой тип", "xray_tcp"), LIMITS),
    "a new one on a profile": (OwnType("", "Мой мульти", "xray_http_multi", usual_settings("xray_http_multi")), LIMITS),
}
# In the form a POST has a size in packet-up only: outside it the values are not sent.
UNSENT = {"a POST outside packet-up": (POST_BYTES, POST_INTERVAL)}

_TCP = OwnType("one", "Один", "xray_tcp")
_HTTP = OwnType("one", "Один", "xray_http_base")


def _with(own: OwnType, **settings: Any) -> OwnType:
    return replace(own, settings={name.replace("__", "."): value for name, value in settings.items()})


# What is wrong: [where, code]. The bot refuses the same (test_the_form_finds_what_the_bot_refuses).
WRONG: dict[str, tuple[OwnType, ServerLimits, list[list[str]]]] = {
    "no name": (replace(_TCP, name="  "), LIMITS, [["name", "type_name"]]),
    "a long name": (replace(_TCP, name="я" * (TYPE_NAME_MAX + 1)), LIMITS, [["name", "type_name"]]),
    "the name of another type": (replace(_TCP, name="ЗАНЯТО"), LIMITS, [["name", "type_taken"]]),
    "the name of a factory type": (replace(_TCP, name="vless xhttp · базовый"), LIMITS, [["name", "type_taken"]]),
    "the word of a factory type": (replace(_TCP, name="vless-tcp"), LIMITS, [["name", "type_taken"]]),
    "a word": (_with(_HTTP, fingerprint="opera", mode="fast"), LIMITS, [["fingerprint", "word"], ["mode", "word"]]),
    "a fingerprint that is gone": (_with(_TCP, fingerprint="edge"), LIMITS, [["fingerprint", "word"]]),
    "a path": (_with(_TCP, spiderX="news"), LIMITS, [["spiderX", "path"]]),
    "a long path": (_with(_TCP, spiderX="/" + "я" * SPIDER_X_MAX), LIMITS, [["spiderX", "path"]]),
    "numbers": (_with(_HTTP, xPaddingBytes="много", xmux__maxConnections="17", xmux__cMaxReuseTimes="30-10", xmux__hMaxRequestTimes="0",
                      xmux__hMaxReusableSecs="1-2-3", xmux__hKeepAlivePeriod="10-20"), LIMITS,
                [["xPaddingBytes", "range"], ["xmux.maxConnections", "range"], ["xmux.cMaxReuseTimes", "range"], ["xmux.hMaxRequestTimes", "range"],
                 ["xmux.hMaxReusableSecs", "range"], ["xmux.hKeepAlivePeriod", "number"]]),
    "a small POST": (_with(_HTTP, mode="packet-up", scMaxEachPostBytes="9999-20000", scMinPostsIntervalMs="1001"), LIMITS,
                     [["scMaxEachPostBytes", "range"], ["scMinPostsIntervalMs", "range"]]),
    "past the server": (_with(_HTTP, mode="packet-up", scMaxEachPostBytes="500000-1000001", xPaddingBytes="99-1000"), LIMITS,
                        [["scMaxEachPostBytes", "post_server"], ["xPaddingBytes", "padding_server"]]),
    "past a strict server": (_with(_HTTP, mode="packet-up", scMaxEachPostBytes=500_001, xPaddingBytes="200-301"), STRICT,
                             [["mode", "mode_server"], ["scMaxEachPostBytes", "post_server"], ["xPaddingBytes", "padding_server"]]),
    "a number in the name": (replace(_TCP, name_template="{type} {n}"), LIMITS, [["text", "unknown"]]),
    "an unknown placeholder": (replace(_TCP, name_template="{nope}"), LIMITS, [["text", "unknown"]]),
    "braces in the name": (replace(_TCP, name_template="{type"), LIMITS, [["text", "braces"]]),
    "a long name in the client": (replace(_TCP, name_template="{type}" + "x" * 61), LIMITS, [["text", "renders_long"]]),
    "an empty name on main": (replace(_TCP, name_template="{relay}"), LIMITS, [["text", "renders_empty"]]),
}

# title → (what is pasted, what the server takes).
IMPORTS: dict[str, tuple[str, ServerLimits]] = {
    "a link": (_xhttp_link(flow="xtls-rprx-vision", alpn="h2", weird="1"), LIMITS),
    "a link of a strict server": (_xhttp_link(), STRICT),
    "a tcp link": (_link(type="tcp", flow="xtls-rprx-vision"), LIMITS),
    "a link without a type": (_link(headerType="none") + " с пробелом", LIMITS),
    "a link with pluses and broken percents": (_link(fp="chrome").replace("spx=%2Fa", "spx=/a+b%zz%D0%BA%ff&fp="), LIMITS),
    "a link with a fingerprint that is gone": (_link(fp="edge"), LIMITS),
    "a link of splithttp without extra": (_link(type="splithttp", mode="AUTO"), LIMITS),
    "an outbound": (json.dumps(_outbound(), ensure_ascii=False), LIMITS),
    "streamSettings": (json.dumps(_stream()), LIMITS),
    "streamSettings of raw": (json.dumps({"network": "raw", "security": "reality", "realitySettings": {"fingerprint": "firefox"}, "rawSettings": {"header": 1}}), LIMITS),
    "xhttpSettings under its name": (json.dumps({"xhttpSettings": _xhttp()}), LIMITS),
    "xhttpSettings": ("\n " + json.dumps(_xhttp(), indent=2) + "\n", LIMITS),
    "xhttpSettings without extra": (json.dumps({"path": "/p", "xPaddingBytes": "200-300"}), LIMITS),
    "extra beside its fields": (json.dumps({"path": "/p", "xPaddingBytes": "200-300", "xmux": {}, "own": 1, "extra": {"noGRPCHeader": True}}), LIMITS),
    "extra under its name": (json.dumps({"extra": EXTRA}), LIMITS),
    "extra": (json.dumps(EXTRA), LIMITS),
    "xmux alone": (json.dumps({"xmux": {"maxConnections": "2-4", "maxConcurrency": 8, "hMaxRequestTimes": "0-0"}}), LIMITS),
    "values that do not fit": (json.dumps({"mode": "fast", "extra": {
        "xPaddingBytes": "1-5000", "scMaxEachPostBytes": 3_000_000, "noGRPCHeader": "yes", "xmux": {"maxConnections": -1, "cMaxReuseTimes": {"from": 1}}}}), LIMITS),
    "every field of a server": (json.dumps({"realitySettings": {name: 1 for name in sorted(_SERVER_FIELDS)}, "network": "tcp"}), LIMITS),
    "strange names": (json.dumps({"extra": {"x" * 60: 1, "а\u0007б\u2028в г": 1, "__proto__x": 2}}, ensure_ascii=False), LIMITS),
    "nulls": (json.dumps({"extra": None, "mode": None, "host": ""}), LIMITS),
    "another xmux": (json.dumps({"xmux": 1}), LIMITS),
    "nothing": ("  ", LIMITS),
    "another protocol": ("ss://a@b:443", LIMITS),
    "a link of nobody": ("vless://host:443?type=tcp", LIMITS),
    "a broken address": ("vless://a@[host:443?type=tcp", LIMITS),
    "two links": (f"{_link()}\n{_link()}", LIMITS),
    "a space in a link": ("vless://a@b:443?type=tcp &fp=edge", LIMITS),
    "another transport": (_link(type="grpc"), LIMITS),
    "another network": (json.dumps({"network": "ws"}), LIMITS),
    "a broken extra": (_link(type="xhttp", extra='{"a"'), LIMITS),
    "a deep extra": (_link(type="xhttp", extra='{"a":' * (DEPTH_MAX + 1) + "1" + "}" * (DEPTH_MAX + 1)), LIMITS),
    "as deep as there may be": ('{"extra":' + "[" * (DEPTH_MAX - 1) + "]" * (DEPTH_MAX - 1) + "}", LIMITS),
    "brackets in a string": (json.dumps({"extra": {"headers": "{[" * 40 + '\\"'}}), LIMITS),
    "broken JSON": ('{"extra": {"id": 1}', LIMITS),
    "a list": ("[1]", LIMITS),
    "another JSON": ('{"id": 1}', LIMITS),
    "too many parameters": ("vless://a@b:1?" + "&".join(f"p{i}=1" for i in range(65)), LIMITS),
    "as many as there may be": ("vless://a@b:1?" + "&".join(f"p{i}=1" for i in range(64)), LIMITS),
}


def _state(own: OwnType, limits: ServerLimits, language: str = "ru") -> dict[str, Any]:
    return type_state(own, RELAYS, HOLDERS, flag=FLAG, language=language, types=KeyTypes((*OTHERS, own) if own.code else OTHERS), limits=limits,
                      usual_mode="auto", usual=USUAL)


def _names(own: OwnType) -> list[str]:
    """The names of its keys on main and every relay in subscriptions, by the bot's own rules."""
    if own.name_template is None:
        return []
    known = replace(own, code=own.code or "new-one")
    return names_of(BundleTemplate(id=0, name="", kind="extended", members=(TemplateMember(known.member, "all"),)), KeyTypes((known,)))


def _read(text: str, limits: ServerLimits) -> dict[str, Any]:
    """What the bot takes from a link or a JSON, as the page tells it."""
    try:
        found = read_import(text, limits)
    except DocumentError as exc:
        return {"error": exc.key.removeprefix("kt_imp_err_")}
    return {"base": found.base, "settings": dict(found.settings), "states": [name for name in settings_of(found.base) if name in found.states],
            "skipped": list(found.skipped), "unsupported": list(found.unsupported),
            "refused": [[refused.name, _code(refused.error.key)] for refused in found.refused]}


def _code(key: str) -> str:
    """The page's name of what the bot refuses with *key*."""
    named = {"kt_err_name": "type_name", "kt_err_name_taken": "type_taken", "tpl_err_rand_len": "rand", "tpl_err_name_long": "name_long"}
    return named.get(key) or key.removeprefix("kt_err_").removeprefix("tpl_err_name_").removeprefix("tpl_err_")


def _limits(limits: ServerLimits) -> list[Any]:
    return [list(limits.modes), limits.post_bytes, *limits.padding]


def _run_node(script: str) -> Any:
    done = subprocess.run([_node(), "--input-type=module", "-e", script], capture_output=True, text=True, timeout=60, check=True)
    return json.loads(done.stdout)


# ── there ────────────────────────────────────────────────────────────────────


def test_the_samples_are_what_the_bot_sends_and_reads() -> None:
    """Changed on purpose: write miniapp/tests/samples.json anew and look at the page's tests."""
    samples = _samples()
    assert {case["title"] for case in samples["forms"]} == set(FORMS)
    for case in samples["forms"]:
        own, limits = FORMS[case["title"]]
        assert case["state"] == _state(own, limits) and case["names"] == _names(own), case["title"]
    assert {case["title"] for case in samples["form_problems"]} == set(WRONG)
    for case in samples["form_problems"]:
        own, limits, problems = WRONG[case["title"]]
        assert (case["state"], case["problems"]) == (_state(own, limits, "en"), problems), case["title"]
    assert {case["title"] for case in samples["imports"]} == set(IMPORTS)
    for case in samples["imports"]:
        text, limits = IMPORTS[case["title"]]
        assert (case["text"], case["limits"], case["found"]) == (text, _limits(limits), _read(text, limits)), case["title"]


def test_the_type_is_behind_the_hash_without_what_the_server_decides() -> None:
    own, limits = FORMS["every setting"]
    state = _state(own, limits)
    url = page_url("https://app.example.net/x/", state)
    assert url.startswith("https://app.example.net/x/#t=") and url.count("#") == 1 and _unpacked(url) == state
    assert len(url) < 1200 < URL_MAX
    # The settings of the type, what the server takes of them, and nothing of the server itself.
    assert set(state) == set("plrfhwcvnbaxszygt") and state["w"] == "type"
    assert state["z"] == [["auto", "stream-one", "stream-up", "packet-up"], 1_000_000, 100, 1000]
    assert state["g"] == {} and set(_state(*FORMS["a new one"])["g"]) == {"xray_http_multi", "xray_http_antisib"}


# ── back ─────────────────────────────────────────────────────────────────────


def test_the_text_of_the_form_is_the_type_that_was_opened() -> None:
    for case in _samples()["forms"]:
        own, _taken = FORMS[case["title"]]
        doc, problems = parse_type(case["text"])
        assert not problems and type_of(case["text"]) == own.code and template_of(case["text"]) is None
        assert (doc.version or "") == (type_version(own) if own.code else "") and doc.base == own.base
        read = apply_type(doc, replace(own, settings=usual_settings(own.base)) if not own.code else own)
        unsent = UNSENT.get(case["title"], ())
        assert read == replace(own, settings={name: value for name, value in own.settings.items() if name not in unsent}), case["title"]
        assert [change.name for change in type_changes(own, read)] == [name for name in unsent if name in own.settings]
        assert len(case["text"].encode()) < SEND_MAX_BYTES
        with use_locale("en"):  # the words are the ones the bot writes itself
            told = [line for line in write_type(read, version=bool(own.code)).replace(type_version(read), type_version(own)).split("\n")
                    if not line.startswith("#")]
        assert [line.replace("access: everybody", "access: everyone") for line in case["text"].split("\n")[1:]] == told[:-1], case["title"]


@pytest.mark.parametrize(("text", "expected"), [
    ("# type: vless-edge\ntype: x", "vless-edge"), ("\n #type:new\ntype: x", ""), ("type: x\n# type: a", None), ("# type: A b\n", None),
    ("# type: " + "a" * 21 + "\n", None), ("# id: 5\n", None), ("", None), ("# type:\n", None),
    ("# type: new\ntype: x\nversion: 0a1b2c3d", "new"), ("# type: new\ntype: version: 1\nversion: ", ""),
])
def test_which_type_it_was(text: str, expected: str | None) -> None:
    assert type_of(text) == expected


def test_no_type_has_the_code_that_means_a_new_one() -> None:
    assert code_for("New", ()) == "new-2" and code_for("New", ("new-2",)) == "new-3" and code_for("Newer", ()) == "newer"


async def test_the_form_finds_what_the_bot_refuses(types: _TypeEstate, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    await types.type("Занято")
    await types.add_relay("ru1", in_subscriptions=True)
    for title, (own, limits, problems) in WRONG.items():
        async def now(limits: ServerLimits = limits) -> ServerLimits:
            return limits

        monkeypatch.setattr(types.own, "limits", now)
        _clean, found = await types.own.problems(ADMIN, own)
        places = [["text" if place == "name_template" else place, _code(str(error.key))] for place, error in found]
        assert sorted(places) == sorted(problems), title


# ── the page itself ──────────────────────────────────────────────────────────


def test_the_pages_own_tests_of_the_form_pass() -> None:
    done = subprocess.run([_node(), "--test", str(MINIAPP / "tests" / "types.test.mjs")], capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-1000:]


def test_the_page_knows_the_settings_the_bot_does() -> None:
    known = _run_node(f"import * as t from '{(MINIAPP / 'keytype.js').as_uri()}';"
                      "console.log(JSON.stringify([Object.entries(t.SETTINGS), t.TYPE_NAME_MAX, t.SPIDER_X_MAX, t.IMPORT_MAX, t.DEPTH_MAX,"
                      "['xray_tcp','hysteria2','xray_http_multi'].map(t.settingsOf)]))")
    settings, *numbers, names = known
    assert numbers == [TYPE_NAME_MAX, SPIDER_X_MAX, IMPORT_MAX_BYTES, DEPTH_MAX]
    assert [tuple(one) for one in names] == [settings_of(base) for base in ("xray_tcp", "hysteria2", "xray_http_multi")]
    assert [name for name, _said in settings] == list(SETTINGS)
    for name, said in settings:
        mine = SETTINGS[name]
        assert (said["kind"], tuple(said.get("words", ())), said.get("low", 0), said.get("high", 0)) == (mine.kind, mine.words, mine.low, mine.high), name


def test_the_page_calls_the_settings_what_the_bot_does() -> None:
    strings = _run_node(f"import {{STRINGS}} from '{(MINIAPP / 'strings.js').as_uri()}'; console.log(JSON.stringify(STRINGS))")
    for language, words in strings.items():
        with use_locale(language):
            for name in SETTINGS:
                short = name.rpartition(".")[2]
                assert words[f"set_{short}"] == t(f"kt_set_{short.lower()}") and words[f"about_{short}"]
            for member in MEMBERS:
                assert words[member] == member_title(member)
            for part in ("address", "port", "sni", "pbk", "short_id", "flow", "path"):
                assert words[f"locked_{part}"] == t(f"kt_locked_{part}").replace("<code>", "").replace("</code>", "")
            assert f"🔒 {words['locked']}" in t("kt_locked_title")
            for code in ("size", "one", "unreadable", "deep", "transport", "unknown"):
                assert words[f"import_{code}"]


def test_nothing_of_a_link_but_the_settings_is_in_the_text() -> None:
    """The page puts the links of the samples into the form: their addresses, UUIDs and keys are neither
    in the text for the bot nor in what the page says about them."""
    said = _run_node(
        f"import * as t from '{(MINIAPP / 'keytype.js').as_uri()}'; import {{readFileSync}} from 'node:fs';"
        f"const all = JSON.parse(readFileSync('{MINIAPP / 'tests' / 'samples.json'}', 'utf8')); const out = [];"
        "for (const one of all.imports) { const state = t.typeStateOf(all.forms.at(-1).state); const [modes, post, low, high] = one.limits;"
        "try { const found = t.readImport(one.text, {modes, post, padding: [low, high]}); t.takeImport(state, found);"
        "out.push(t.typeDocumentOf(state) + JSON.stringify([found, t.typeProblemsOf(state)])); }"
        "catch (error) { out.push(String(error) + JSON.stringify(error)); } } console.log(JSON.stringify(out));")
    assert len(said) == len(IMPORTS)
    for title, text in zip(IMPORTS, said, strict=True):
        assert not any(secret in text for secret in SECRETS), title


def test_the_page_is_published_whole() -> None:
    """Every module the page loads is packed (.github/workflows/pages.yml) and loads nothing foreign."""
    packed = (MINIAPP.parent / ".github" / "workflows" / "pages.yml").read_text(encoding="utf-8")
    for script in MINIAPP.glob("*.js"):
        assert f"miniapp/{script.name}" in packed, script.name
        text = script.read_text(encoding="utf-8")
        for bad in ("fetch(", "XMLHttpRequest", "sendBeacon", "WebSocket", "innerHTML", "eval(", "localStorage", "@import", "url("):
            assert bad not in text, f"{script.name}: {bad}"
    assert "miniapp/tests/types.test.mjs" in packed
