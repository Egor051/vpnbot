"""The formats of a subscription (docs/subscription.md, «The formats»): which app gets which, and what stands in it.

tests/fixtures/subscription_formats holds whole documents: one subscription with every kind of key there is and
types of the admin's own, in every format, and the entry that says why there are no servers. The job setup-e2e hands
the same files to the real `mihomo -t` and `sing-box check` (tests/e2e/check_apps.py), so what is changed here is
judged by the apps themselves. ``WRITE_FORMATS=1`` writes the files anew: read the difference before you keep it.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import unquote

import pytest
from access_world import ADMIN, ANN, NOW, World
from test_key_types import _TypeEstate
from test_key_types import estate as estate
from test_subscription_reason import Answer, fetch

from models.enums import KeyBundleKind
from services.client_nodes import ClientNode, Hysteria2Node
from services.key_templates import TemplateMember
from subscription_server.formats import PATHS, Format, format_for, write, write_reason

FILES = Path(__file__).resolve().parent / "fixtures" / "subscription_formats"
# Bytes 0 to 31: a public key to the apps, and nobody's.
PUBLIC_KEY = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8"
STOPPED = "⏸ Подписка приостановлена"
CLASH, BOX = {"User-Agent": "clash-verge/v2.4.2"}, {"User-Agent": "SFA/1.14.12 (656; sing-box 1.14.12)"}
MIHOMO_APPS = ("flclash", "mihomo", "koala-clash", "prizrak-box", "flowvy", "clash-verge", "clash-nyanpasu", "clashx meta",
               "clash-meta", "clash.meta", "clashmeta")


@pytest.fixture
async def world(tmp_path: Path) -> AsyncIterator[World]:
    world = await World.open(tmp_path, subscription_rate_limit_seconds=0)
    yield world
    await world.db.close()


def keys_in(answer: Answer) -> list[str]:
    """What the keys of a document are called; of base64 — in the links."""
    kind = answer.headers["Content-Type"].partition(";")[0]
    if kind == "application/json":
        document = json.loads(answer.body)
        if isinstance(document, list):  # whole configs of Xray
            return [config["remarks"] for config in document]
        return [out["tag"] for out in document["outbounds"] if "server" in out]
    if kind == "application/yaml":
        proxies = answer.body.partition("\nproxy-groups:\n")[0]
        return [json.loads(name) for name in re.findall(r"^  - name: (.+)$", proxies, re.M)]
    return [unquote(line.partition("#")[2]) for line in answer.lines]


# ── the documents ─────────────────────────────────────────────────────────────


def on_file(name: str, text: str) -> None:
    if os.environ.get("WRITE_FORMATS"):
        FILES.mkdir(exist_ok=True)
        (FILES / name).write_text(text, encoding="utf-8")
    assert text == (FILES / name).read_text(encoding="utf-8"), name


async def test_every_kind_of_key_in_every_format(estate: _TypeEstate, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("services.hysteria.secrets.token_hex", lambda size: "5e" * size)
    everything = await estate.type("Всё сразу", "xray_http_base", settings={
        "fingerprint": "firefox", "spiderX": "/own", "mode": "packet-up", "xPaddingBytes": "200-400", "noGRPCHeader": True,
        "scMaxEachPostBytes": "300000-500000", "scMinPostsIntervalMs": 20, "xmux.maxConnections": "2-3", "xmux.cMaxReuseTimes": 64,
        "xmux.hMaxRequestTimes": "200-300", "xmux.hMaxReusableSecs": "600-900", "xmux.hKeepAlivePeriod": 30})
    streams = await estate.type("Потоки", "xray_http_antisib", settings={"mode": "stream-up", "xmux.maxConcurrency": "4-8"})
    named = await estate.type("Свой TCP", settings={"fingerprint": "safari", "spiderX": "/a b"}, name_template='{flag} "{type}": \\ # {proto}')
    quic = await estate.type("Свой HY2", "hysteria2")
    _template, bundle = await estate.subscription(
        "xray_tcp", TemplateMember("xray_http_base", name="Амстердам"), "xray_http_multi", TemplateMember("xray_http_antisib", name="Авто"),
        TemplateMember("hysteria2", name="Амстердам"), TemplateMember(everything.member, name="{type}"), streams.member, named.member, quic.member)
    place: Any = SimpleNamespace(db=estate.db, clock=SimpleNamespace(value=NOW), settings=replace(
        estate.settings, xray_reality_public_key=PUBLIC_KEY, subscription_rate_limit_seconds=0))

    answers = {file: await fetch(place, bundle, {"User-Agent": app}, path) for file, app, path in (
        ("links.txt", "Happ/3.0", ""), ("mihomo.yaml", "mihomo/1.19.36", ""), ("stash.yaml", "Stash/3.4.0", ""), ("singbox.json", "SFA/1.14.12", ""),
        ("singbox-apple.json", "SFI/1.14.12", ""), ("xray.json", "Happ/3.0", "/xray"))}
    for file, answer in answers.items():
        assert answer.status == 200
        on_file(file, "\n".join(answer.lines) + "\n" if file == "links.txt" else answer.body)
    links, mihomo, stash, box, apple, (auto, *xray) = (keys_in(answer) for answer in answers.values())
    assert len(links) == 9 and len(mihomo) == 9 == len(set(mihomo)), "every key, under a name of its own"
    assert len(stash) == len(box) == len(apple) == 4, "neither has XHTTP"
    assert auto == "⚡️ Авто" and xray == links, "a config for each key, and what chooses by itself before them"


def test_the_reason_in_every_format() -> None:
    for made, file in {Format.MIHOMO: "mihomo-reason.yaml", Format.SINGBOX: "singbox-reason.json", Format.XRAY: "xray-reason.json"}.items():
        on_file(file, write_reason(made, STOPPED))
    assert write_reason(Format.STASH, STOPPED) == write_reason(Format.MIHOMO, STOPPED)
    apple = json.loads(write_reason(Format.SINGBOX_APPLE, STOPPED))
    assert apple["outbounds"] == json.loads(write_reason(Format.SINGBOX, STOPPED))["outbounds"]


def _scalars(lines: list[str]) -> list[object]:
    """Every value of our YAML: JSON, so nothing in a name is read as markup."""
    values = [line.partition(": ")[2] if re.match(r" *(- )?[a-z0-9-]+: ", line) else line.lstrip(" -") for line in lines if not line.endswith(":")]
    return [json.loads(value) for value in values]


def _nodes(*names: str) -> list[ClientNode]:
    return [Hysteria2Node(name=name, host="vpn.example.com", port=443, secret="x", sni="example.com") for name in names]


@pytest.mark.parametrize("name", [
    '"quoted" \\ back', "- list: {a: [1]} # no", "👨‍👩‍👧 семья", "line\u2028separator\u2029", "next\u0085line", "\x7f\x9f", "\ufeffbom", "\ufffe\uffff", "%YAML", "123", "null", "&a *a !!str",
], ids=["quotes", "markup", "emoji", "separators", "next_line", "delete", "bom", "not_characters", "directive", "number", "null", "anchors"])
def test_any_name_is_one_string_of_the_document(name: str) -> None:
    text, count = write(Format.MIHOMO, _nodes(name), auto="Авто")
    assert count == 1 and not re.search(r"[\x00-\x09\x0b-\x1f\x7f-\x9f\u2028\u2029\ufeff\ufffe\uffff]", text), "what YAML does not take"
    assert _scalars(text.splitlines()).count(name) == 2, "the key and its place in the group"
    assert json.loads(write(Format.SINGBOX, _nodes(name), auto="Авто")[0])["outbounds"][1]["tag"] == name


def test_no_two_keys_have_one_name_and_none_that_of_the_app() -> None:
    names = ["Дом", "Дом", "Дом 2", "VPN", "Авто", "DIRECT", "REJECT", "GLOBAL", "direct"]
    text, count = write(Format.MIHOMO, _nodes(*names), auto="Авто")
    groups = text.partition("\nproxy-groups:\n")[2].split("  - name: ")
    shown = [str(value) for value in _scalars([line for line in groups[2].splitlines() if line.startswith("      - ")])]
    assert count == len(names) and shown == ["Дом", "Дом 2", "Дом 2 2", "VPN 2", "Авто 2", "DIRECT 2", "REJECT 2", "GLOBAL 2", "direct 2"]
    profile = json.loads(write(Format.SINGBOX, _nodes(*names), auto="Авто")[0])
    selector, fastest, *rest = profile["outbounds"]
    assert selector["outbounds"] == ["Авто", *shown] and fastest["outbounds"] == shown == [out["tag"] for out in rest[:-1]]


def test_one_key_needs_nothing_to_choose_from() -> None:
    text, _ = write(Format.MIHOMO, _nodes("Дом"), auto="Авто")
    assert "url-test" not in text and "Авто" not in text and 'name: "VPN"' in text
    assert [out["type"] for out in json.loads(write(Format.SINGBOX, _nodes("Дом"), auto="Авто")[0])["outbounds"]] == ["selector", "hysteria2", "direct"]


# ── which app gets which ──────────────────────────────────────────────────────


@pytest.mark.parametrize(("apps", "made"), [
    pytest.param(MIHOMO_APPS, Format.MIHOMO, id="mihomo"),
    pytest.param(("stash",), Format.STASH, id="stash"),
    pytest.param(("sfa", "sfw", "sfl", "sing-box", "singbox"), Format.SINGBOX, id="singbox"),
    pytest.param(("sfi", "sfm", "sft"), Format.SINGBOX_APPLE, id="singbox_apple"),
    pytest.param(("happ", "incy", "v2raytun", "v2rayng", "streisand", "karing", "hiddifynext", "clashx", "clashforwindows", "clash",
                  "shadowrocket", "curl", "my mihomo", "mozilla/5.0 (linux) sfa"), Format.BASE64, id="the_rest"),
])
def test_an_app_gets_its_format(apps: tuple[str, ...], made: Format) -> None:
    for app in apps:
        for said in (app, app.upper(), f" {app.title()}/1.2.3 (Windows NT 10.0)"):
            assert format_for(said) is made, said


def test_the_path_names_the_format_and_the_app_its_variant() -> None:
    assert PATHS == ("base64", "mihomo", "singbox", "xray") and format_for(None) is format_for("") is Format.BASE64
    for app in (None, "Happ/3.0", "clash-verge/v2", "SFA/1"):
        assert [format_for(app, path) for path in PATHS] == [Format.BASE64, Format.MIHOMO, Format.SINGBOX, Format.XRAY]
    assert [format_for("Stash/3", path) for path in PATHS] == [Format.BASE64, Format.STASH, Format.SINGBOX, Format.XRAY]
    assert [format_for("SFI/1", path) for path in PATHS] == [Format.BASE64, Format.MIHOMO, Format.SINGBOX_APPLE, Format.XRAY]


async def test_by_the_app_and_by_the_path_it_is_one_document(world: World) -> None:
    bundle = await world.bundle(kind=KeyBundleKind.EXTENDED)
    for app, path, kind in ((CLASH, "/mihomo", "application/yaml"), (BOX, "/singbox", "application/json"), ({}, "/base64", "text/plain")):
        answer = await fetch(world, bundle, app)
        assert answer == await fetch(world, bundle, {"User-Agent": "curl/8"}, path)
        assert answer.headers["Content-Type"] == f"{kind}; charset=utf-8" and answer.headers["Cache-Control"] == "no-store"
        assert len(keys_in(answer)) == (2 if kind == "application/json" else 5)
        # Only Clash apps name a profile by its file.
        named = {"Content-Disposition": f"attachment; filename*=UTF-8''{bundle.label}"} if path == "/mihomo" else {}
        assert {name: value for name, value in answer.headers.items() if name == "Content-Disposition"} == named
    assert (await fetch(world, bundle, CLASH, "/base64")).reason == "", "the path is stronger than the app"


async def test_an_unknown_format_says_no_more_than_an_unknown_subscription(world: World) -> None:
    bundle = await world.bundle()
    nothing = await fetch(world, "x" * 43, CLASH)
    assert (nothing.status, nothing.body) == (404, "")
    for path in ("/clash", "/v2ray", "/Xray", "/Mihomo", "/stash", "/singbox-apple", "/", "/mihomo/", "/mihomo/x", "/%6dihomo%00"):
        assert await fetch(world, bundle, CLASH, path) == nothing, path
    for path in ("", "/mihomo", "/singbox", "/base64", "/xray"):
        assert await fetch(world, "x" * 43, BOX, path) == nothing, path
    await world.bundles.revoke_bundle(ADMIN, bundle.id)
    for path in ("/singbox", "/xray"):
        assert await fetch(world, bundle, BOX, path) == nothing


# ── no servers, and why ───────────────────────────────────────────────────────


def _reason(answer: Answer) -> str:
    """What an app shows instead of servers, the same in the document and in the header; "": there are servers."""
    if "announce" not in answer.headers:
        return ""
    said = base64.b64decode(answer.headers["announce"].removeprefix("base64:")).decode()
    assert answer.status == 200 and keys_in(answer) == [said] and answer.headers["Profile-Update-Interval"] == "1"
    return said


async def test_a_stopped_subscription_says_so_in_every_format(world: World) -> None:
    bundle = await world.bundle(kind=KeyBundleKind.EXTENDED)
    apps = (CLASH, {"User-Agent": "Stash/3.4.0"}, BOX, {"User-Agent": "SFI/1.14.12"})
    before = [await fetch(world, bundle, app) for app in apps]
    assert [_reason(answer) for answer in before] == [""] * 4

    await world.access.pause_bundle(ADMIN, bundle.id)
    assert [_reason(await fetch(world, bundle, app)) for app in apps] == [STOPPED] * 4
    await world.access.resume_bundle(ADMIN, bundle.id)
    assert [await fetch(world, bundle, app) for app in apps] == before, "byte for byte"


async def test_no_path_goes_round_the_device_limit(world: World) -> None:
    bundle = await world.bundle()
    await world.devices.set_limit(ADMIN, ANN, 1)
    phone, tablet = ({**CLASH, "X-HWID": hwid} for hwid in ("phone-0001", "tablet-0002"))
    paths = ("/mihomo", "/singbox", "/base64", "")
    assert [_reason(await fetch(world, bundle, phone, path)) for path in paths] == [""] * 4
    refused = [await fetch(world, bundle, tablet, path) for path in paths]
    assert {_reason(answer) for answer in refused} == {"Лимит устройств: 1 из 1, отвяжите старое в боте"}
    assert {answer.headers["x-hwid-active"] for answer in refused} == {"true"}


async def test_an_app_that_can_use_none_of_the_keys_is_told_so(world: World, caplog: pytest.LogCaptureFixture) -> None:
    """sing-box and Stash have no XHTTP: an empty config would look as if the subscription were broken."""
    bundle = await world.bundle(kind=KeyBundleKind.EXTENDED)
    for key in await world.bundles_repo.list_keys_of_bundle(bundle.id):
        if key.transport != "http":
            await world.access.pause_key(ADMIN, key.id)
    with caplog.at_level(logging.INFO, logger="subscription_server.server"):
        for app in ({"User-Agent": "Stash/3.4.0"}, BOX):
            answer = await fetch(world, bundle, app)
            assert _reason(answer) == "Это приложение не поддерживает ключи этой подписки, возьмите Happ, INCY или v2RayTun"
            assert "x-hwid-active" not in answer.headers
        assert len(keys_in(await fetch(world, bundle, CLASH))) == 3 and (await fetch(world, bundle)).reason == ""
    said = [record.getMessage().partition("): ")[2] or record.getMessage().partition("served ")[2]
            for record in caplog.records if record.name == "subscription_server.server"]
    assert said[:2] == [f"none of its keys exists in the format {made} — served the reason instead" for made in ("stash", "singbox")]
    assert said[2].endswith("as mihomo with 3 links")

    await world.users_repo.set_language(ANN, "en", NOW)
    assert _reason(await fetch(world, bundle, BOX)).startswith("This app does not support the keys of this subscription")
    assert '- name: "Auto"' in (await fetch(world, bundle, CLASH)).body
