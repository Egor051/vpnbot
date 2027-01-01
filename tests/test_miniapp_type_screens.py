"""The editor of a key type from the bot's side (bot/handlers/admin_miniapp.py, docs/miniapp.md), over
the real routers, services and database of tests/test_key_type_screens.py.

* what the page sends is read, checked, shown and saved exactly like the same text typed by the admin;
* until «Сохранить» nothing that was issued changes; a stale, forged or foreign text saves nothing;
* the bot may be restarted while the page is open: the text says which type it is;
* the keyboard with the editor's button goes whichever way the editor is left;
* nothing the server decides is on the page, neither a value nor somebody's link.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from test_key_bundle_reconcile import ADMIN, OWNER
from test_key_type_screens import Desk, _audited, _own, desk  # noqa: F401 (the fixture)
from test_key_types import _asked, estate, types  # noqa: F401 (the fixtures)
from test_miniapp_service import _World, world  # noqa: F401 (the fixture)
from test_miniapp_state import _unpacked

from bot.fsm.states import KeyTypeStates, MiniAppStates
from bot.miniapp import EDITOR_OPEN
from i18n import t, use_locale
from services import key_types
from services.key_type_document import write_type
from services.key_types import NEW_CODE, OwnType, type_version
from services.miniapp import FREE_ADDRESS
from services.miniapp_state import SEND_MAX_BYTES

pytestmark = pytest.mark.timeout(60)


@pytest.fixture
async def page(desk: Desk, world: _World) -> Desk:  # noqa: F811
    """The desk with the mini app, whose page is there."""
    desk.services.miniapp = world.svc
    desk.estate.svc.editor_ready = world.svc.ready
    await world.svc.tick()
    return desk


def _text(own: OwnType, **lines: str) -> str:
    """The document as the page writes it (tests/test_miniapp_types.py compares the two), with *lines* changed."""
    with use_locale("en"):
        said = [line for line in write_type(own, version=bool(own.code)).split("\n") if not line.startswith("#")]
    changed = {name.replace("_", " "): value for name, value in lines.items()}
    out = [f"{line.partition(':')[0]}: {changed.pop(line.partition(':')[0])}" if line.partition(":")[0] in changed else line for line in said]
    return "\n".join([f"# type: {own.code or NEW_CODE}", *out, *(f"{name}: {value}" for name, value in changed.items())])


def _opened(desk: Desk) -> dict[str, Any]:  # noqa: F811
    """What the page behind the button of the keyboard is told."""
    assert desk.chat.keyboard is not None
    ((button,), (close,)) = desk.chat.keyboard.keyboard
    assert button.web_app is not None and close.text == t("btn_mapp_close")
    assert button.web_app.url.startswith(FREE_ADDRESS + "#t=")
    return _unpacked(button.web_app.url)


async def test_the_buttons_are_there_only_while_the_page_opens(desk: Desk, world: _World) -> None:  # noqa: F811
    desk.services.miniapp, desk.estate.svc.editor_ready = world.svc, world.svc.ready
    await desk.estate.type("Свой")
    for there in (False, True):
        await desk.tap("kt:c:svoy")
        assert ("kt:app:svoy" in desk.buttons) is there and "kt:tx:svoy" in desk.buttons
        await desk.tap("kt:new")
        assert ("kt:appn" in desk.buttons) is there and "kt:nt" in desk.buttons
        await world.svc.tick()


async def test_a_type_in_use_goes_through_the_page_like_through_the_text(page: Desk) -> None:
    estate = page.estate  # noqa: F811
    own = await estate.type("Свой")
    _template, bundle = await estate.subscription("xray_tcp", own.member)
    before = await estate.served(bundle)
    await page.tap("kt:app:svoy")
    assert page.shown == t("mapp_keyboard") and _asks(page) and page.buttons == []
    said = _opened(page)
    assert (said["w"], said["c"], said["v"], said["n"], said["b"], said["s"]) == ("type", "svoy", type_version(own), "Свой", "xray_tcp", {})
    assert await page.state.get_state() == KeyTypeStates.document.state

    text = _text(own, fingerprint="safari", type="Свой 2")
    await page.send_from_page(text)
    assert page.chat.keyboard is None and t("mapp_received") in page.texts
    shown = page.shown
    assert t("tpl_doc_diff_title", name="Свой 2") in shown and t("kt_reach_subscriptions", count=1) in shown
    assert [data.partition(":ok:")[0] for data in page.buttons] == ["kt", "kt:appre", "kt:c:svoy"]
    assert await _own(page, "svoy") == own and await estate.served(bundle) == before, "nothing is saved yet"

    # The same text by hand gives the same difference, and the page can go on with it.
    await page.tap("kt:tx:svoy")
    await page.type(text)
    assert page.shown == shown and "kt:appre" not in page.buttons
    await page.send_from_page(text)
    await page.tap("kt:appre")
    said = _opened(page)
    assert (said["c"], said["v"], said["n"], said["s"]) == ("svoy", type_version(own), "Свой 2", {"fingerprint": "safari"})
    await page.send_from_page(text.replace("safari", "chrome"))
    assert t("tpl_doc_stale") not in page.shown
    await page.tap(page.button("kt:ok:"))
    saved = await _own(page, "svoy")
    assert (saved.name, saved.settings) == ("Свой 2", {"fingerprint": "chrome"}) and _audited(page, "key_type_updated")[-1]["code"] == "svoy"
    after = await estate.served(bundle)
    assert [_asked(link)["fp"] for link in after if link not in before] == ["chrome"] and len(set(after) & set(before)) == 1


def _asks(desk: Desk) -> bool:  # noqa: F811
    """The message over the keyboard says what to press, with a way out."""
    return any(t("mapp_ask", name="Свой") == text for text in desk.texts) and ["kt:appx:svoy"] in desk.chat.buttons.values()


async def test_a_new_type_from_the_page(page: Desk) -> None:
    await page.tap("kt:appn")
    said = _opened(page)
    assert (said["c"], said["v"], said["n"], said["a"]) == ("", "", t("kt_doc_new_name"), "admins") and set(said["g"]) == {"xray_http_multi", "xray_http_antisib"}
    made = OwnType("", "New", "xray_http_base", {"mode": "packet-up", "xmux.maxConcurrency": "16-32"}, "{type} {flag}", "approved")
    await page.send_from_page(_text(made))
    assert t("kt_new_title", name="New") in page.shown and page.buttons[1:] == ["kt:appre", "kt:new"]
    assert not (await page.estate.own.types(ADMIN)).items
    await page.tap("kt:appre")
    said = _opened(page)
    assert (said["c"], said["v"], said["n"], said["s"], said["x"]) == ("", "", "New", dict(made.settings), "{type} {flag}")
    await page.send_from_page(_text(made, type="New"))
    await page.tap(page.button("kt:ok:"))
    # The code «new» is what a type that is not there yet is called.
    (own,) = (await page.estate.own.types(ADMIN)).items
    assert (own.code, own.name, own.base, own.settings, own.visibility) == ("new-2", "New", made.base, made.settings, "approved")
    await page.send_from_page(_text(own, mode="auto"))
    assert t("tpl_doc_diff_title", name="New") in page.shown


async def test_a_type_made_before_its_code_was_reserved_is_changed_and_not_made_anew(page: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as before:
        before.setattr(key_types, "NEW_CODE", "")
        own = await page.estate.type("New")
    assert own.code == NEW_CODE
    await page.tap("kt:app:new")
    said = _opened(page)
    assert (said["c"], said["v"]) == ("new", type_version(own))
    await page.state.clear()
    await page.send_from_page(_text(own, type="Edge", fingerprint="safari"))
    assert t("tpl_doc_diff_title", name="Edge") in page.shown and t("tpl_doc_stale") not in page.shown
    await page.tap(page.button("kt:ok:"))
    ((code, name),) = [(kept.code, kept.name) for kept in (await page.estate.own.types(ADMIN)).items]
    assert (code, name) == ("new", "Edge")
    # Next to it a new type is still a new one.
    await page.send_from_page(_text(OwnType("", "Другой", "hysteria2")))
    assert t("kt_new_title", name="Другой") in page.shown


async def test_an_answer_after_a_restart_is_still_read(page: Desk) -> None:
    own = await page.estate.type("Свой")
    await page.tap("kt:app:svoy")
    text = _text(own, spiderX="/news")
    await page.state.clear()  # the states are in the memory of the process
    await page.send_from_page(text)
    assert t("tpl_doc_diff_title", name="Свой") in page.shown and page.chat.keyboard is None
    await page.state.clear()
    # What else was being typed gives way.
    await page.state.set_state(MiniAppStates.name)
    await page.send_from_page(text)
    await page.tap(page.button("kt:ok:"))
    assert (await _own(page, "svoy")).settings == {"spiderX": "/news"}
    # A new type as well.
    await page.state.clear()
    await page.send_from_page(_text(OwnType("", "Другой", "hysteria2")))
    await page.tap(page.button("kt:ok:"))
    assert (await _own(page, "drugoy")).base == "hysteria2"


async def test_a_type_changed_or_deleted_while_the_page_was_open(page: Desk) -> None:
    own = await page.estate.type("Свой")
    old = _text(own, fingerprint="safari")
    changed = await page.estate.change(own, settings={"spiderX": "/a"})
    await page.send_from_page(old)
    assert t("tpl_doc_stale") in page.shown and "spiderX" in page.shown
    await page.send_from_page(old.replace(f"version: {type_version(own)}\n", ""))
    assert t("tpl_doc_stale") in page.shown, "a text without a version is not taken for a fresh one"
    await page.send_from_page(_text(changed, fingerprint="safari"))
    assert t("tpl_doc_stale") not in page.shown
    await page.estate.own.delete(ADMIN, "svoy")
    await page.tap("kt:appre")
    assert page.told(t("kt_err_missing")) and page.chat.keyboard is None
    await page.send_from_page(old)
    assert t("kt_err_missing") in page.shown and not (await page.estate.own.types(ADMIN)).items


@pytest.mark.parametrize("text", ["# type: не код\ntype: x", "# type: \n", "type: x\nbase: vless-tcp", "# type: svoy\n" + "я" * SEND_MAX_BYTES],
                         ids=["not-a-code", "no-code", "no-first-line", "too-long"])
async def test_forged_data_is_refused(page: Desk, text: str) -> None:
    own = await page.estate.type("Свой")
    await page.send_from_page(text)
    assert t("mapp_err_data") in page.shown and await _own(page, "svoy") == own


async def test_what_the_page_would_not_send_gets_the_errors_of_the_text(page: Desk) -> None:
    own = await page.estate.type("Свой", "xray_http_base")
    bad = _text(own, mode="fast", scMaxEachPostBytes="1-2", uuid="0f3c1a52")
    await page.send_from_page(bad)
    from_page = page.shown
    await page.tap("kt:tx:svoy")
    await page.type(bad)
    assert page.shown == from_page and "scMaxEachPostBytes" in from_page and "uuid" in from_page
    await page.send_from_page(_text(own, base="vless-tcp"))
    assert "vless-xhttp-base" in page.shown and not [data for data in page.buttons if data.startswith("kt:ok")]
    assert await _own(page, "svoy") == own


async def test_only_the_superadmin_is_listened_to(page: Desk) -> None:
    own = await page.estate.type("Свой")
    page.as_user(OWNER)
    await page.send_from_page(_text(own, fingerprint="safari"))
    assert await page.state.get_state() is None and not await page.state.get_data()
    for data in ("kt:app:svoy", "kt:appn", "kt:appre", "kt:appx:svoy", "kt:appxn"):
        await page.tap(data)
        assert page.chat.popups[-1][1] and page.chat.keyboard is None, data
    assert await _own(page, "svoy") == own


@pytest.mark.parametrize("way", ["close", "cancel", "text", "card", "menu", "new", "templates"])
async def test_the_keyboard_goes_whichever_way_the_editor_is_left(page: Desk, way: str) -> None:
    own = await page.estate.type("Свой")
    await page.tap("kt:app:svoy")
    assert page.chat.keyboard is not None
    if way == "close":
        await page.type(t("btn_mapp_close"))
    elif way == "text":
        await page.type(_text(own, fingerprint="safari"))
        assert t("tpl_doc_diff_title", name="Свой") in page.shown
    else:
        await page.tap({"cancel": "kt:appx:svoy", "card": "kt:c:svoy", "menu": "kt:menu", "new": "kt:new", "templates": "tpl:menu"}[way])
    assert page.chat.keyboard is None and not (await page.state.get_data())[EDITOR_OPEN]
    if way not in ("text", "templates"):
        assert await page.state.get_state() is None
    if way == "cancel":
        assert any("kt:app:svoy" in buttons for buttons in page.chat.buttons.values()), "the card is back"
    # The cancel of a new one leads to what a new type is made from.
    await page.tap("kt:appn")
    await page.tap("kt:appxn")
    assert page.chat.keyboard is None and ["kt:new"] in page.chat.buttons.values()


async def test_what_cannot_be_opened_offers_the_text(page: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    await page.estate.type("Свой")
    monkeypatch.setattr("services.miniapp.URL_MAX", 100)
    for data, offer in (("kt:app:svoy", ["kt:tx:svoy", "mapp:menu", "kt:c:svoy"]), ("kt:appn", ["kt:nt", "mapp:menu", "kt:new"])):
        await page.tap(data)
        assert t("mapp_err_long") in page.shown and page.buttons == offer
        assert await page.state.get_state() is None and page.chat.keyboard is None
    monkeypatch.setattr("bot.handlers.admin_miniapp.TYPES_MAX", 1)
    await page.tap("kt:appn")
    assert page.told(t("kt_err_many", max=1))


async def test_nothing_the_server_decides_is_on_the_page(page: Desk) -> None:
    settings = page.estate.settings
    await page.estate.add_relay("ru1", in_subscriptions=True)
    own = await page.estate.type("Свой", "xray_http_multi")
    key = await page.estate.single(own, base="xray_http_multi")
    await page.tap("kt:app:svoy")
    said = json.dumps(_opened(page), ensure_ascii=False)
    relay = page.estate.relays.snapshot.relays[0]
    for value in (settings.xray_public_host, settings.xray_sni, settings.xray_reality_public_key, settings.xray_short_id, settings.xray_xhttp_path,
                  settings.hysteria2_host, relay.host, *relay.source_ips, str(key.payload.get("client_id") or key.payload.get("uuid"))):
        assert not value or str(value) not in said, value
