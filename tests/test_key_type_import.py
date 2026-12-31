"""«📥 Из ссылки или JSON» (services/key_type_import.py, docs/key-types.md).

* the settings of a ``vless://`` link and of every part of an Xray config are taken, checked like a
  save; what our server decides and what it would need is named, never its value;
* the link is somebody's access: its message is deleted before it is parsed, and its address, UUID,
  keys and path are nowhere afterwards — not in a log line, the audit, the FSM, an answer, the type;
* the input is bounded before it is parsed.
"""

from __future__ import annotations

import json
import logging
from typing import Any
from urllib.parse import quote

import pytest
from test_key_bundle_reconcile import ADMIN
from test_key_type_screens import Desk, _own, desk  # noqa: F401 (the fixture)
from test_key_types import estate, types  # noqa: F401 (the fixtures)

from bot.fsm.states import KeyTypeStates
from i18n import t
from services.document_text import DocumentError
from services.key_type_import import DEPTH_MAX, IMPORT_MAX_BYTES, Imported, read_import
from services.key_types import ServerLimits, link_extra
from services.key_types_admin import usual_settings
from services.xray import _XHTTP_PROFILE_EXTRA

pytestmark = pytest.mark.timeout(60)
LIMITS = ServerLimits()
UUID, HOST, PBK, SNI, SID, PATH = (
    "0f3c1a52-7b1e-4c55-9c0e-5a1d2b3c4d5e", "secret-host.example.net", "PUBLICkeyOfSomebody_0123456789", "sni.example.org", "a1b2c3d4", "/hidden-path")
SECRETS = (UUID, HOST, PBK, SNI, SID, PATH, "hidden-path", "Somebody")
EXTRA: dict[str, Any] = {
    "xPaddingBytes": "100-500", "noGRPCHeader": True, "scMaxEachPostBytes": 500000, "scMinPostsIntervalMs": {"from": 10, "to": 30},
    "headers": {"X-Token": "Somebody"}, "sessionIDTable": "Somebody", "downloadSettings": {"address": HOST, "port": 443},
    "xmux": {"maxConcurrency": "16-32", "maxConnections": 0, "cMaxReuseTimes": 0, "hMaxReusableSecs": "1800-3000", "hKeepAlivePeriod": 0,
             "newField": 1},
}
REALITY = {"serverName": SNI, "publicKey": PBK, "shortId": SID, "fingerprint": "Firefox", "spiderX": "/start", "password": PBK}


def _link(**params: str) -> str:
    said = {"encryption": "none", "security": "reality", "sni": SNI, "pbk": PBK, "sid": SID, "fp": "safari", "spx": "/a", **params}
    return f"vless://{UUID}@{HOST}:443?" + "&".join(f"{name}={quote(value, safe='')}" for name, value in said.items()) + "#Somebody"


def _xhttp_link(**params: str) -> str:
    return _link(type="xhttp", path=PATH, mode="packet-up", extra=json.dumps(EXTRA), **params)


def _outbound() -> dict[str, Any]:
    return {"tag": "Somebody", "protocol": "vless", "settings": {"vnext": [{"address": HOST, "port": 443, "users": [{"id": UUID, "flow": "x"}]}]},
            "streamSettings": _stream()}


def _stream() -> dict[str, Any]:
    return {"network": "xhttp", "security": "reality", "realitySettings": REALITY, "xhttpSettings": _xhttp(), "sockopt": {"mark": 1}}


def _xhttp() -> dict[str, Any]:
    return {"host": HOST, "path": PATH, "mode": "packet-up", "extra": EXTRA}


def _said(found: Imported) -> str:
    return repr(found) + "".join(f"{refused.name}{refused.error}{refused.error.params}" for refused in found.refused)


TAKEN = {"xPaddingBytes": "100-500", "noGRPCHeader": True, "scMaxEachPostBytes": 500000, "xmux.maxConcurrency": "16-32",
         "xmux.hMaxReusableSecs": "1800-3000", "xmux.hKeepAlivePeriod": 0}


# ── what is read ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("text", "taken"), [
    pytest.param(_xhttp_link(), {"fingerprint": "safari", "spiderX": "/a", "mode": "packet-up"}, id="a link"),
    pytest.param(json.dumps(_outbound()), {"fingerprint": "firefox", "spiderX": "/start", "mode": "packet-up"}, id="an outbound"),
    pytest.param(json.dumps(_stream()), {"fingerprint": "firefox", "spiderX": "/start", "mode": "packet-up"}, id="streamSettings"),
    pytest.param(json.dumps({"xhttpSettings": _xhttp()}), {"mode": "packet-up"}, id="xhttpSettings under its name"),
    pytest.param(json.dumps(_xhttp(), indent=2), {"mode": "packet-up"}, id="xhttpSettings"),
    pytest.param(json.dumps({"extra": EXTRA}), {}, id="extra under its name"),
    pytest.param(json.dumps(EXTRA), {}, id="extra"),
    pytest.param("\ufeff  " + json.dumps(EXTRA) + "\n", {}, id="with marks around"),
])
def test_every_part_of_a_config_is_read(text: str, taken: dict[str, object]) -> None:
    found = read_import(text, LIMITS)
    assert found.base == "xray_http_base"
    assert found.settings == {**taken, **TAKEN}
    assert set(taken) <= found.states and ("mode" in found.states) == ("mode" in taken)
    assert {"downloadSettings", "headers", "sessionIDTable", "xmux.newField"} <= set(found.unsupported)
    assert [refused.name for refused in found.refused] == ["scMinPostsIntervalMs"], "the bot writes a range as a-b"
    assert not any(secret in _said(found) for secret in SECRETS)


def test_the_fields_of_the_server_are_named_without_their_values() -> None:
    found = read_import(_xhttp_link(flow="xtls-rprx-vision", alpn="h2", weird="1"), LIMITS)
    assert {"address", "port", "uuid", "sni", "pbk", "sid", "path", "flow", "security", "encryption"} <= set(found.skipped)
    assert "weird" in found.unsupported and not {"fp", "spx", "mode", "extra", "type"} & {*found.skipped, *found.unsupported} - {"type"}


@pytest.mark.parametrize("text", [
    _link(type="tcp", flow="xtls-rprx-vision"), _link(type="raw", headerType="none"), _link(),
    json.dumps({"network": "raw", "security": "reality", "realitySettings": {"fingerprint": "safari", "spiderX": "/a"}, "rawSettings": {}}),
    json.dumps({"realitySettings": {"fingerprint": "safari", "spiderX": "/a"}}),
], ids=["tcp", "raw", "no type", "streamSettings", "realitySettings alone"])
def test_a_plain_tcp_is_a_type_on_vless_tcp(text: str) -> None:
    found = read_import(text, LIMITS)
    assert (found.base, found.settings, found.refused) == ("xray_tcp", {"fingerprint": "safari", "spiderX": "/a"}, ())


def test_xray_reads_extra_instead_of_what_is_next_to_it() -> None:
    found = read_import(json.dumps({"path": PATH, "xPaddingBytes": "200-300", "extra": {"noGRPCHeader": True}}), LIMITS)
    assert found.settings == {"noGRPCHeader": True}
    found = read_import(json.dumps({"path": PATH, "xPaddingBytes": "200-300"}), LIMITS)
    assert found.settings == {"xPaddingBytes": "200-300"}


@pytest.mark.parametrize("profile", ["multi", "antisib"])
def test_the_link_of_a_factory_profile_gives_its_settings(profile: str) -> None:
    """What the bot itself puts into a link comes back whole, and a type of it links the same."""
    extra = json.dumps(_XHTTP_PROFILE_EXTRA[profile])
    found = read_import(_link(type="xhttp", path=PATH, mode="packet-up", extra=extra), LIMITS)
    assert not found.refused and not found.unsupported
    usual = usual_settings(f"xray_http_{profile}")
    assert {name: value for name, value in found.settings.items() if name not in ("fingerprint", "spiderX", "mode")} == {
        name: value for name, value in usual.items() if name != "mode"}
    assert link_extra(found.settings) == link_extra(usual)


def test_a_value_a_type_cannot_have_is_left_out_with_the_reason() -> None:
    found = read_import(json.dumps({"mode": "fast", "extra": {
        "xPaddingBytes": "1-5000", "scMaxEachPostBytes": 3_000_000, "xmux": {"maxConnections": 4, "maxConcurrency": 8, "hMaxRequestTimes": 600}}}), LIMITS)
    assert {refused.name for refused in found.refused} >= {"mode", "xPaddingBytes", "scMaxEachPostBytes"}
    assert found.settings["xmux.hMaxRequestTimes"] == 600
    assert len({"xmux.maxConnections", "xmux.maxConcurrency"} & set(found.settings)) == 1, "one of the two"
    strict = read_import(_xhttp_link(), ServerLimits(mode="stream-one"))
    assert "mode" not in strict.settings and "mode" in {refused.name for refused in strict.refused}


# ── what is not ──────────────────────────────────────────────────────────────


def _deep(levels: int) -> str:
    return '{"extra":' * levels + "1" + "}" * levels


@pytest.mark.parametrize(("text", "key"), [
    pytest.param("", "kt_imp_err_unknown", id="nothing"),
    pytest.param(f"ss://{UUID}@{HOST}:443", "kt_imp_err_unknown", id="another protocol"),
    pytest.param(f"vless://{HOST}", "kt_imp_err_unreadable", id="a link of nobody"),
    pytest.param(f"{_link()}\n{_link()}", "kt_imp_err_one", id="two links"),
    pytest.param(_link(type="grpc"), "kt_imp_err_transport", id="grpc"),
    pytest.param(json.dumps({"network": "ws"}), "kt_imp_err_transport", id="ws"),
    pytest.param(_xhttp_link().replace("extra=", f"extra=%7B%22{UUID}"), "kt_imp_err_unreadable", id="a broken extra"),
    pytest.param('{"extra": {"id": "' + UUID + '"', "kt_imp_err_unreadable", id="broken JSON"),
    pytest.param(f'["{UUID}"]', "kt_imp_err_unknown", id="a list"),
    pytest.param(json.dumps({"id": UUID}), "kt_imp_err_unknown", id="another JSON"),
    pytest.param(_deep(DEPTH_MAX + 1), "kt_imp_err_deep", id="too deep"),
    pytest.param(_deep(8000 // 9), "kt_imp_err_deep", id="deep enough to end the stack"),
    pytest.param("{" + " " * IMPORT_MAX_BYTES + "}", "kt_imp_err_size", id="too long"),
    pytest.param(f"vless://{UUID}@{HOST}:443?" + "&".join(f"p{i}=1" for i in range(200)), "kt_imp_err_unreadable", id="too many parameters"),
    pytest.param(f"vless://{UUID}@[{HOST}:443?type=tcp", "kt_imp_err_unreadable", id="a broken address"),
])
def test_what_cannot_be_read_is_told_without_its_text(text: str, key: str) -> None:
    with pytest.raises(DocumentError) as refused:
        read_import(text, LIMITS)
    assert refused.value.key == key
    chain: BaseException | None = refused.value
    while chain is not None:  # a JSON error has the whole document in it
        assert not any(secret in f"{chain!r}{vars(chain)}" for secret in SECRETS)
        chain = chain.__cause__ or (None if chain.__suppress_context__ else chain.__context__)


def test_strange_shapes_of_a_config_break_nothing() -> None:
    for text in ('{"xhttpSettings": 1}', '{"streamSettings": {"network": "xhttp"}}', '{"extra": null, "mode": null}', '{"extra": [], "path": 1}',
                 '{"xmux": 1}', '{"xmux": {"maxConnections": {}}}', '{"streamSettings": {"network": 5, "realitySettings": []}}',
                 '{"extra": {"xmux": null, "noGRPCHeader": "yes", "xPaddingBytes": NaN}}', '{"mode": ["auto"]}'):
        try:
            found = read_import(text, LIMITS)
        except DocumentError as exc:
            assert exc.key == "kt_imp_err_transport", text
        else:
            assert set(found.settings) <= set(), text


# ── the screens, and where the link must not be ──────────────────────────────


async def _nowhere(desk: Desk, caplog: pytest.LogCaptureFixture) -> None:  # noqa: F811
    """No secret of the link in the FSM, the audit, the database, a log line or an answer."""
    rows = await desk.estate.db.conn.execute_fetchall("SELECT * FROM key_types")
    places = {
        "the FSM": repr(await desk.state.get_data()), "the audit": repr(desk.estate.audit.items), "the types": repr([tuple(row) for row in rows]),
        "the log": "\n".join(f"{record.getMessage()}{record.exc_text or ''}{record.args}" for record in caplog.records),
        "the chat": "\n".join([*desk.texts, *(text for text, _alert in desk.chat.popups)]),
    }
    for place, text in places.items():
        assert not any(secret in text for secret in SECRETS), place


async def test_a_new_type_from_a_link_and_the_link_is_nowhere(desk: Desk, caplog: pytest.LogCaptureFixture) -> None:  # noqa: F811
    caplog.set_level(logging.DEBUG)
    await desk.tap("kt:ni")
    assert await desk.state.get_state() == KeyTypeStates.source.state
    await desk.type(_xhttp_link())
    for title in ("kt_imp_taken", "kt_imp_refused", "kt_imp_skipped", "kt_imp_unsupported"):
        assert t(title) in desk.shown
    assert await desk.state.get_state() is None
    await _nowhere(desk, caplog)
    assert not (await desk.estate.own.types(ADMIN)).items, "only a button makes it"
    await desk.tap(desk.button("kt:nc:"))
    await desk.type("Чужой")
    own = await _own(desk, "chuzhoy")
    assert own.base == "xray_http_base" and own.settings == {"fingerprint": "safari", "spiderX": "/a", "mode": "packet-up", **TAKEN}
    await _nowhere(desk, caplog)
    # The button of an import that is over.
    await desk.tap("kt:nc:" + "0" * 12)
    assert desk.chat.popups == [(t("tpl_nothing_pending"), True)]


async def test_an_import_over_a_type_is_a_difference(desk: Desk, caplog: pytest.LogCaptureFixture) -> None:  # noqa: F811
    own = await desk.estate.type("Свой", "xray_http_multi", settings={
        "fingerprint": "chrome", "mode": "packet-up", "xmux.maxConnections": 2, "noGRPCHeader": True})
    await desk.tap("kt:im:svoy")
    await desk.type(json.dumps({"extra": {"xPaddingBytes": "200-300"}}))
    assert t("tpl_doc_diff_title", name="Свой") in desk.shown and await _own(desk, "svoy") == own
    await desk.tap(desk.button("kt:ok:"))
    # ``extra`` has a say about all of itself, and none about the fingerprint and the mode.
    assert (await _own(desk, "svoy")).settings == {"fingerprint": "chrome", "mode": "packet-up", "xPaddingBytes": "200-300"}
    # The same again changes nothing; a link of another transport is not for this type.
    await desk.tap("kt:im:svoy")
    await desk.type(json.dumps({"extra": {"xPaddingBytes": "200-300"}}))
    assert t("tpl_doc_same") in desk.shown
    await desk.tap("kt:im:svoy")
    await desk.type(_link(type="tcp"))
    assert "VLESS TCP" in desk.shown and t("kt_imp_again") in desk.shown and await desk.state.get_state() == KeyTypeStates.source.state
    await _nowhere(desk, caplog)


@pytest.mark.parametrize("bad", ["{" + f'"id": "{UUID}"', f"text about {HOST}", _xhttp_link() + "\n" + _link()], ids=["broken", "a text", "two"])
async def test_a_message_that_cannot_be_read_goes_as_well(desk: Desk, bad: str, caplog: pytest.LogCaptureFixture) -> None:  # noqa: F811
    caplog.set_level(logging.DEBUG)
    await desk.tap("kt:ni")
    await desk.type(bad)
    assert t("kt_imp_again") in desk.shown and await desk.state.get_state() == KeyTypeStates.source.state
    await _nowhere(desk, caplog)
    # The next one is read: the step is still open.
    await desk.send_file(_link(type="tcp").encode())
    assert t("kt_imp_taken") in desk.shown
    await _nowhere(desk, caplog)


async def test_a_message_that_stays_is_asked_to_be_deleted_by_hand(desk: Desk, caplog: pytest.LogCaptureFixture) -> None:  # noqa: F811
    await desk.tap("kt:ni")
    desk.chat.undeletable.add(desk.chat.last_id + 1)
    await desk.type(_link(type="tcp"))
    assert t("kt_imp_delete_by_hand") in desk.texts and t("kt_imp_taken") in desk.shown
    del desk.chat.screen[next(i for i, text in desk.chat.screen.items() if text.startswith("vless://"))]
    await _nowhere(desk, caplog)
    # It stays under the next steps too: only the admin can end it.
    await desk.tap("kt:menu")
    assert t("kt_imp_delete_by_hand") in desk.texts


async def test_a_file_over_the_limit_is_not_even_downloaded(desk: Desk) -> None:  # noqa: F811
    await desk.tap("kt:ni")
    await desk.send_file(b"{" + b" " * IMPORT_MAX_BYTES + b"}")
    assert t("tpl_doc_err_file_size", max=16) in desk.shown and "file" not in desk.chat.screen.values()


async def test_a_message_of_somebody_who_may_not_is_deleted_and_not_read(desk: Desk, caplog: pytest.LogCaptureFixture) -> None:  # noqa: F811
    desk.as_user(ADMIN + 7)
    await desk.state.set_state(KeyTypeStates.source)
    await desk.type(_xhttp_link())
    assert t("err_insufficient_rights") in desk.shown
    await _nowhere(desk, caplog)
