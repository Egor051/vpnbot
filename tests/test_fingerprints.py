"""The TLS fingerprints of the VLESS links (utils/fingerprints.py): no way out of the bot leads to one Xray refuses.

What a server of Xray v26.12.22 answers to each name was tried with the real core, server and client
(docs/configuration.md#xray-vless-reality), and tests/e2e/check_fingerprints.py asks the core the bot installs again
about every name that is offered. Here every name that was ever offered goes every way a fingerprint gets to a person:

* the link: chosen by the type of the key, by the person and by XRAY_FINGERPRINT, in every combination;
* what was issued and set up before: a single key, a subscription as its endpoint serves it, in every format, a type
  of the admin's own, .env. Nothing of that is rewritten, and no start and no screen fails on it;
* what is offered: the buttons, the checks behind them, the parameter, the root helper and the page have one list.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import replace
from itertools import product
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
from access_world import NOW
from test_key_bundle_reconcile import ADMIN, OWNER
from test_key_type_screens import Desk, _choice, _index, _own, _wizard, desk  # noqa: F401 (the fixture)
from test_key_types import _asked, _TypeEstate, estate, types  # noqa: F401 (the fixtures)
from test_relay_subscriptions import _callbacks
from test_settings_catalog import _load, clean_env, lib  # noqa: F401 (the fixtures)
from test_settings_params import World, _run, world  # noqa: F401 (the fixture)
from test_subscription_reason import fetch

from bot.availability import FULL_AVAILABILITY
from bot.fsm.states import CreateKeyStates, EditFpStates
from bot.handlers import admin
from bot.keyboards.keys import VALID_FINGERPRINTS, fp_choice_keyboard
from bot.protocol_texts import faq_answer
from config.settings import SettingsError
from config.settings_catalog import PARAMETERS
from i18n import t, use_locale
from services.errors import InvalidOperation
from services.key_bundles import _bundle_fingerprint
from services.key_type_document import write_type
from services.key_types import FINGERPRINT, SETTINGS, KeyTypes, OwnType, parse_settings
from services.settings_param import SettingsChange, SettingsChanges
from services.wizard import StatusSnapshot
from utils.fingerprints import DEFAULT, FINGERPRINTS, GONE

pytestmark = pytest.mark.timeout(60)
ROOT = Path(__file__).resolve().parents[1]

# What the server takes from a client of its own version, over TCP and XHTTP.
TAKEN = ("firefox", "chrome", "safari")
# What it refuses in every app; what is thrown anew at every start of an app and passes some of the time; a name no
# core has.
REFUSED = ("ios", "edge", "qq", "android", "360", "random", "randomized", "randomizednoalpn", "randomizedalpn")
EVER = (*TAKEN, *REFUSED)
NAME = "XRAY_FINGERPRINT"


def _first(*chosen: str | None) -> str:
    return next((name for name in chosen if name in TAKEN), "chrome")


async def _stored(estate: _TypeEstate, name: str) -> None:  # noqa: F811
    """A database from before: every VLESS key and every type of the admin's own has *name*."""
    await estate.db.conn.execute(
        "UPDATE vpn_keys SET payload_json = json_set(payload_json, '$.fingerprint', ?) WHERE key_type = 'xray'", (name,))
    await estate.db.conn.execute("UPDATE key_types SET settings = ?", (json.dumps({"fingerprint": name, "spiderX": "/own"}),))
    await estate.db.commit()
    await estate.own.refresh()


async def _rows(estate: _TypeEstate) -> list[tuple[Any, ...]]:  # noqa: F811
    said = "SELECT id, payload_json, public_payload_json FROM vpn_keys UNION ALL SELECT code, settings, '' FROM key_types"
    return [tuple(row) for row in await estate.db.conn.execute_fetchall(said)]


# ── the link ─────────────────────────────────────────────────────────────────


def test_every_name_that_was_ever_offered_is_judged() -> None:
    assert FINGERPRINTS == TAKEN and sorted(GONE) == sorted(REFUSED) and len(set(EVER)) == 12
    assert DEFAULT == "chrome", "the one that connects from older versions of the apps too"


@pytest.mark.parametrize("base", ["xray_tcp", "xray_http_base"])
async def test_a_link_asks_for_the_first_name_the_server_takes(types: _TypeEstate, base: str) -> None:  # noqa: F811
    """The type's, the person's, the bot's, else chrome: every combination of all the names, and of none."""
    typed = {name: OwnType(f"t-{name}", str(name), base, {FINGERPRINT: name} if name else {}) for name in (None, *EVER)}
    key = await types.single(base=base)
    types.types.replace(KeyTypes(tuple(typed.values())))
    for of_type, of_key in product((None, *EVER), repeat=2):
        asked = replace(key, own_type=typed[of_type].code, payload={**key.payload, "fingerprint": of_key})
        for of_bot in EVER:
            types.xray.settings = replace(types.settings, xray_fingerprint=of_bot)
            fp = _asked(types.xray.connection_link(asked))["fp"]
            assert fp == _first(of_type, of_key, of_bot), (of_type, of_key, of_bot)


# ── what was issued before ───────────────────────────────────────────────────


async def test_what_was_issued_before_connects_without_a_new_key(types: _TypeEstate) -> None:  # noqa: F811
    own = await types.type("Свой")
    _template, bundle = await types.subscription("xray_tcp", "xray_http_base", "xray_http_multi", own.member, "hysteria2")
    single, typed = await types.single(), await types.single(own)
    for name in EVER:
        await _stored(types, name)
        before = await _rows(types)
        served = [link for link in await types.served(bundle) if link.startswith("vless")]
        copied = [types.xray.connection_link(key) for key in await types.vpn_keys.list_by_owner(OWNER) if key.id in {single.id, typed.id}]
        assert [_asked(link)["fp"] for link in served + copied] == [_first(name)] * 6, name
        assert sum(_asked(link).get("spx") == "/own" for link in served + copied) == 2, "the type keeps its other settings"
        assert await _rows(types) == before, "nothing stored is rewritten"


async def test_the_apps_that_read_a_config_are_told_the_same(types: _TypeEstate) -> None:  # noqa: F811
    """Mihomo, sing-box and Xray get a document in place of the links (docs/subscription.md, «The formats»)."""
    own = await types.type("Свой")
    _template, bundle = await types.subscription("xray_tcp", "xray_http_base", "xray_http_multi", own.member, "hysteria2")
    for name in EVER:
        await _stored(types, name)
        place: Any = SimpleNamespace(db=types.db, clock=SimpleNamespace(value=NOW), settings=replace(
            types.settings, xray_fingerprint=name, subscription_rate_limit_seconds=0))
        mihomo, box, xray = [(await fetch(place, bundle, path=path)).body for path in ("/mihomo", "/singbox", "/xray")]
        assert re.findall(r'client-fingerprint: "(.*)"', mihomo) == [_first(name)] * 4, name
        assert re.findall(r'"fingerprint": "(.*)"', box) == [_first(name)] * 2, (name, "it has no XHTTP")
        assert set(re.findall(r'"fingerprint":"(.*?)"', xray)) == {_first(name)}, name


async def test_a_new_key_of_an_old_subscription_is_not_given_a_refused_one(types: _TypeEstate) -> None:  # noqa: F811
    _template, bundle = await types.subscription("xray_tcp", "xray_http_base")
    for name in EVER:
        await _stored(types, name)
        assert _bundle_fingerprint(await types.children(bundle.id), types.relays.snapshot) == (name if name in TAKEN else None)
    # One of its keys has a name that is taken: that one is what the subscription speaks with.
    tcp, http = sorted(await types.children(bundle.id), key=lambda key: key.id)
    changed = await types.xray.change_fingerprint(ADMIN, http.id, "safari")
    assert _bundle_fingerprint([tcp, changed], types.relays.snapshot) == "safari"


@pytest.mark.parametrize("name", REFUSED)
def test_a_type_of_before_has_no_fingerprint_and_is_not_damaged(name: str) -> None:
    assert parse_settings(json.dumps({"fingerprint": name, "spiderX": "/a"})) == {"spiderX": "/a"}
    assert parse_settings(json.dumps({"fingerprint": name})) == {}


@pytest.mark.parametrize("junk", ["chromium", 7, ["edge"], {"edge": 1}], ids=str)
def test_what_was_never_a_fingerprint_is_still_damage(junk: object) -> None:
    with pytest.raises(ValueError):
        parse_settings(json.dumps({"fingerprint": junk}))


async def test_the_screens_open_on_what_is_stored_from_before(desk: Desk) -> None:  # noqa: F811
    estate = desk.estate  # noqa: F811
    own = await estate.type("Свой")
    _template, bundle = await estate.subscription("xray_tcp", own.member)
    single, typed = await estate.single(), await estate.single(own)
    for name in REFUSED:
        await _stored(estate, name)
        word = re.compile(rf"\b{name}\b")
        for screen in (f"key:open:{single.id}", f"key:open:{typed.id}", f"bundle:open:{bundle.id}", "kt:menu", "kt:c:svoy",
                       f"kt:s:svoy:{_index(FINGERPRINT)}"):
            await desk.tap(screen)
            assert not desk.chat.popups and not word.search(desk.shown), (screen, name, desk.shown)
            assert t("kt_card_damaged") not in desk.shown, (screen, name)
        assert [data.split(":")[4] for data in desk.buttons if data.startswith("kt:v:")] == ["0", "1", "2"], "the choices of now"
        stored = await _own(desk, "svoy")
        assert (stored.damaged, stored.settings) == (False, {"spiderX": "/own"}) and "fingerprint:\n" in write_type(stored)
    # The type is set anew from the screen like any other, and the person changes the key's own.
    await desk.tap(desk.button(f"kt:v:svoy:{_index(FINGERPRINT)}:{_choice(FINGERPRINT, 'safari')}:"))
    await desk.tap(desk.button("kt:ok:"))
    assert (await _own(desk, "svoy")).settings == {"fingerprint": "safari", "spiderX": "/own"}
    desk.as_user(OWNER)
    await desk.tap(f"key:fp:{single.id}")
    await desk.tap("fp:firefox")
    assert "Fingerprint: firefox" in desk.shown


# ── .env ─────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("name", EVER)
def test_the_bot_starts_with_every_name_of_before(
    clean_env: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture, name: str,  # noqa: F811
) -> None:
    with caplog.at_level(logging.WARNING, logger="config.settings"):
        settings: Any = _load(tmp_path, **{NAME: name.upper()})
    assert settings.xray_fingerprint == _first(name)
    said = [record.getMessage() for record in caplog.records if NAME in record.getMessage()]
    assert said == ([] if name in TAKEN else [f"{NAME}={name} is not offered any more: using chrome"])


@pytest.mark.parametrize("junk", ["chromium", "edge,chrome", "firefox2"])
def test_what_was_never_a_fingerprint_still_stops_the_start(clean_env: pytest.MonkeyPatch, tmp_path: Path, junk: str) -> None:  # noqa: F811
    with pytest.raises(SettingsError):
        _load(tmp_path, **{NAME: junk})


async def test_the_parameter_shows_what_the_bot_runs_with(world: World) -> None:  # noqa: F811
    for name in REFUSED:
        world.env.write_text(f"{NAME}={name}\n", encoding="utf-8")
        state = (await world.service.view(ADMIN)).states[NAME]
        assert (state.raw, state.value, state.changed) == (name, "chrome", False)
        card = await world.press(f"prm:p:{NAME}")
        text, markup = card.message.edits[-1]
        assert name not in text and t("param_now", value="chrome") in text
        assert [data for data in _callbacks(markup) if data.startswith("prm:v:")] == [f"prm:v:{NAME}:{one}" for one in TAKEN]
        assert f"prm:rst:{NAME}" in _callbacks(markup), "the line goes out of .env from here"
    # Changed since: what it was is told as it was, and «↩️ Вернуть» has nothing to bring back.
    world.wizard.snap = StatusSnapshot(settings=SettingsChanges((SettingsChange(NAME, "edge", "firefox", "firefox"),)))
    world.env.write_text(f"{NAME}=firefox\n", encoding="utf-8")
    await world.wizard.hook(_run(state="succeeded"))
    history = await world.press("prm:hist")
    assert "edge → <b>firefox</b>" in history.message.edits[-1][0]
    view, left = await world.service.undo(ADMIN, 7)
    assert left == (NAME,) and not view.drafted


# ── what is offered ──────────────────────────────────────────────────────────


def test_one_list_is_offered_everywhere(lib: ModuleType) -> None:  # noqa: F811
    offered = {
        "a key and a subscription": [data.removeprefix("fp:") for data in _callbacks(fp_choice_keyboard()) if data.startswith("fp:")],
        "the check behind the buttons": VALID_FINGERPRINTS,
        "a type of the admin's own": SETTINGS[FINGERPRINT].words,
        "the parameter": PARAMETERS[NAME].choices,
        "the root helper": lib.SETTINGS[NAME].choices,
        "the page": re.findall(r"'(\w+)'", re.search(r"fingerprint: \{ kind: 'word', words: \[(.*?)\]",
                                                     (ROOT / "miniapp" / "keytype.js").read_text(encoding="utf-8"))[1]),  # type: ignore[index]
    }
    assert {where: tuple(words) for where, words in offered.items()} == dict.fromkeys(offered, TAKEN)
    assert set(PARAMETERS[NAME].gone) == set(REFUSED), "each of them was a choice of the parameter"


@pytest.mark.parametrize("name", REFUSED)
async def test_a_button_of_an_old_message_gives_no_refused_name(desk: Desk, name: str) -> None:  # noqa: F811
    estate = desk.estate  # noqa: F811
    single = await estate.single(fingerprint="safari")
    _template, bundle = await estate.subscription("xray_tcp")
    before = await _rows(estate)
    desk.as_user(OWNER)
    # The wizard of a key: it goes on with a name that is there.
    await desk.tap("keys:create:xray")
    await desk.type("заметка")
    await desk.tap(f"fp:{name}")
    assert desk.chat.popups == [(t("fp_invalid"), True)] and await desk.state.get_state() == CreateKeyStates.waiting_fp.state
    await desk.tap("fp:chrome")
    assert "expiry:permanent" in desk.buttons
    # The change of a key's, and of a subscription's: the question is still open.
    for change in (f"key:fp:{single.id}", f"bundle:fp:{bundle.id}"):
        await desk.tap(change)
        await desk.tap(f"fp:{name}")
        assert desk.chat.popups == [(t("fp_invalid"), True)] and "fp:safari" in desk.buttons, change
        assert await desk.state.get_state() == EditFpStates.waiting_fp.state
    with pytest.raises(InvalidOperation):
        await estate.xray.change_fingerprint(ADMIN, single.id, name)
    assert await _rows(estate) == before


async def test_the_admins_wizard_takes_no_refused_name_either(desk: Desk) -> None:  # noqa: F811
    await desk.state.set_state(admin.AdminCreateKeyStates.waiting_fp)
    for name in REFUSED:
        await desk.tap(f"fp:{name}")
        assert desk.chat.popups == [(t("fp_invalid"), True)]
    assert await desk.state.get_state() == admin.AdminCreateKeyStates.waiting_fp.state and not await desk.state.get_data()


@pytest.mark.parametrize("name", TAKEN)
async def test_every_name_that_is_offered_gets_into_the_link(desk: Desk, name: str) -> None:  # noqa: F811
    desk.as_user(OWNER)
    assert f"Fingerprint: {name}" in await _wizard(desk, "keys:create:xray", fingerprint=name)
    await desk.tap("create:confirm")
    key, = await desk.estate.vpn_keys.list_by_owner(OWNER)
    assert _asked(desk.estate.xray.connection_link(key))["fp"] == name


@pytest.mark.parametrize("locale", ["ru", "en"])
def test_the_help_advises_no_refused_name(locale: str) -> None:
    with use_locale(locale):
        said = {topic: faq_answer(topic, FULL_AVAILABILITY) or "" for topic in ("fingerprint", "trouble")}
    for topic, answer in said.items():
        assert not re.search(r"\b(edge|qq|360|random\w*)\b", answer, re.I), (topic, answer)
        assert {name for name in TAKEN if name.capitalize() in answer} >= {"firefox", "chrome"}
    assert not re.search(r"\b(ios|android)\b", said["fingerprint"], re.I)
