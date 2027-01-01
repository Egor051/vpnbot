"""A key type as text (services/key_type_document.py) and «📝 Редактировать текстом» (docs/key-types.md).

* what is written is read back as the same type, in both languages whoever reads it;
* every error is told at once with its line, and nothing waits to be saved then;
* a line that is not there leaves its field, an empty one puts the setting back to «as usual»;
* a text of another state is shown against the present one; the base never changes.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from test_key_bundle_reconcile import ADMIN
from test_key_type_screens import Desk, _audited, _own, desk  # noqa: F401 (the fixture)
from test_key_types import estate, types  # noqa: F401 (the fixtures)

from bot.fsm.states import KeyTypeStates
from i18n import t, use_locale
from services.key_templates import MEMBERS
from services.key_type_document import apply_type, parse_type, type_changes, write_type
from services.key_types import OwnType, settings_of, type_version
from services.key_types_admin import usual_settings
from services.template_document import member_word

pytestmark = pytest.mark.timeout(60)
FULL = {"fingerprint": "safari", "spiderX": "/a b?c=1", "mode": "packet-up", "xPaddingBytes": "100-1000", "noGRPCHeader": True,
        "scMaxEachPostBytes": 500_000, "scMinPostsIntervalMs": "10-50", "xmux.maxConnections": 4, "xmux.cMaxReuseTimes": "64-128",
        "xmux.hMaxRequestTimes": 600, "xmux.hMaxReusableSecs": "1800-3000", "xmux.hKeepAlivePeriod": 0}


def _type(base: str = "xray_http_multi", **changes: object) -> OwnType:
    own = OwnType(code="svoy", name="Свой: тип #1", base=base, name_template="{flag} {type}", visibility="approved",
                  settings={name: value for name, value in FULL.items() if name in settings_of(base)})
    return replace(own, **changes)  # type: ignore[arg-type]


@pytest.mark.parametrize("reads", ["ru", "en"])
@pytest.mark.parametrize("writes", ["ru", "en"])
@pytest.mark.parametrize("base", MEMBERS)
def test_what_is_written_is_read_back(base: str, writes: str, reads: str) -> None:
    for own in (_type(base), _type(base, settings={}, name_template=None, visibility="admins")):
        with use_locale(writes):
            text = write_type(own)
        with use_locale(reads):
            doc, problems = parse_type(text)
        assert not problems and (doc.base, doc.version) == (base, type_version(own))
        assert apply_type(doc, own) == own and type_changes(own, apply_type(doc, own)) == []
        # The document says everything there is: over another type of the base it gives the same.
        other = OwnType(code="svoy", name="x", base=base, settings=usual_settings(base), name_template="y")
        assert apply_type(doc, other) == own
    assert len(text.splitlines()) < 40


def test_what_is_not_there_stays_and_what_is_empty_goes() -> None:
    own = _type()
    doc, problems = parse_type("Тип: Свой: тип #1\n# mode: auto\n\nFINGERPRINT:\nmaxconnections:\nnogrpcheader: нет\nспайдер: /x")
    assert [problem.error.key for problem in problems] == ["tpl_doc_err_field"]
    new = apply_type(doc, own)
    assert set(own.settings) - set(new.settings) == {"fingerprint", "xmux.maxConnections", "noGRPCHeader"}
    assert (new.name, new.visibility, new.name_template) == (own.name, own.visibility, own.name_template)
    assert [(change.name, change.new) for change in type_changes(own, new)] == [
        ("fingerprint", ""), ("noGRPCHeader", ""), ("xmux.maxConnections", "")]


def test_every_error_has_its_line() -> None:
    text = "основа: туннель\nдоступ: всем подряд\nмаршрут: все\nfingerprint: opera\nmode: быстро\nmode: auto\nnoGRPCHeader: может\nxmux.maxConnections: 1-99"
    _doc, problems = parse_type(text)
    assert [(problem.line, problem.error.key) for problem in problems] == [
        (1, "tpl_doc_err_value"), (2, "tpl_doc_err_value"), (3, "tpl_doc_err_field"), (4, "kt_err_word"), (5, "kt_err_word"),
        (6, "tpl_doc_err_twice"), (7, "kt_err_flag"), (8, "kt_err_range"), (None, "tpl_doc_err_whole")]


# ── the screens ──────────────────────────────────────────────────────────────


async def _open(desk: Desk, code: str) -> str:  # noqa: F811
    await desk.tap(f"kt:tx:{code}")
    assert await desk.state.get_state() == KeyTypeStates.document.state
    return desk.chat.files[-1][1]


async def test_the_text_goes_out_twice_and_untouched_changes_nothing(desk: Desk) -> None:  # noqa: F811
    own = await desk.estate.type("Свой <1>", "xray_http_multi")
    text = await _open(desk, own.code)
    assert desk.chat.files == [(f"key-type-{own.code}.txt", text)] and text == write_type(own)
    assert any(shown == "<pre>" + text.replace("<", "&lt;").replace(">", "&gt;") + "</pre>" for shown in desk.texts)
    await desk.type(text)
    assert desk.shown == t("tpl_doc_same")
    await desk.send_file(text.encode("utf-16"))
    assert desk.shown == t("tpl_doc_same") and await _own(desk, own.code) == own


async def test_a_text_is_shown_then_saved_with_one_button(desk: Desk) -> None:  # noqa: F811
    own = await desk.estate.type("Свой")
    _template, bundle = await desk.estate.subscription("xray_tcp", own.member)
    before = await desk.estate.served(bundle)
    text = await _open(desk, "svoy")
    await desk.type(text.replace("Свой", "Другой").replace("fingerprint:\n", "fingerprint: Safari\n").replace("доступ: админам", "доступ: всем"))
    for change in (("Другой",), ("safari",), (t("kt_reach_subscriptions", count=1),)):
        assert all(said in desk.shown for said in change)
    assert await _own(desk, "svoy") == own and await desk.estate.served(bundle) == before
    # The input is open: another text gives another difference, and the first button is over.
    first = desk.button("kt:ok:")
    await desk.type(text.replace("fingerprint:\n", "fingerprint: chrome\n"))
    assert "chrome" in desk.shown and "Другой" not in desk.shown
    second = desk.button("kt:ok:")
    await desk.tap(first)
    assert desk.chat.popups == [(t("tpl_nothing_pending"), True)]
    await desk.tap(second)
    saved = await _own(desk, "svoy")
    assert (saved.name, saved.settings, saved.visibility) == ("Свой", {"fingerprint": "chrome"}, "admins")
    assert await desk.state.get_state() is None and len(_audited(desk, "key_type_updated")) == 1


async def test_a_wrong_text_is_answered_whole_and_nothing_waits(desk: Desk) -> None:  # noqa: F811
    own = await desk.estate.type("Свой", "xray_http_base")
    text = await _open(desk, "svoy")
    await desk.type(text.replace("fingerprint:\n", "fingerprint: chrome\n"))
    save = desk.button("kt:ok:")
    lines = len(text.rstrip("\n").splitlines())
    bad = (text.replace("тип: Свой", "тип: Hysteria2").replace("основа: vless-xhttp-base", "основа: vless-tcp")
           .replace("xPaddingBytes:\n", "xPaddingBytes: 1-5\n").replace("mode:\n", "mode: packet-up\n")
           .replace("xmux.maxConnections:\n", "xmux.maxConnections: 2\n").replace("xmux.maxConcurrency:\n", "xmux.maxConcurrency: 2\n")
           .replace("имя в клиенте:\n", "имя в клиенте: {n}\n") + "лишнее: 1\n")
    await desk.type(bad)
    assert t("tpl_doc_problems", count=6) in desk.shown
    where = {name: next(i for i, line in enumerate(bad.splitlines(), 1) if line.startswith(name)) for name in ("тип:", "основа:", "имя", "xPadding")}
    for line, said in ((where["тип:"], t("kt_err_name_taken", name="Hysteria2")), (where["основа:"], t("kt_err_base_stays", base="vless-xhttp-base")),
                       (where["имя"], t("tpl_err_unknown", name="n")), (where["xPadding"], ""), (lines + 1, "")):
        assert t("tpl_doc_problem", line=line, text=said).rstrip(" .;") in desk.shown, line
    await desk.tap(save)
    assert desk.chat.popups == [(t("tpl_nothing_pending"), True)] and await _own(desk, "svoy") == own


async def test_a_text_of_an_older_state_is_shown_against_the_present(desk: Desk) -> None:  # noqa: F811
    own = await desk.estate.type("Свой")
    text = await _open(desk, "svoy")
    now = await desk.estate.change(own, settings={"spiderX": "/theirs"})
    await desk.type(text.replace("fingerprint:\n", "fingerprint: safari\n"))
    assert desk.shown.startswith(t("tpl_doc_stale")) and "<code>/theirs</code>" in desk.shown
    # Without its version line the text is held against the state it was sent with.
    await desk.type("\n".join(line for line in text.splitlines() if not line.startswith("версия")).replace("fingerprint:", "fingerprint: safari"))
    assert desk.shown.startswith(t("tpl_doc_stale")) and await _own(desk, "svoy") == now
    await desk.estate.own.delete(ADMIN, "svoy")
    await desk.type(text)
    assert t("kt_err_missing") in desk.shown


async def test_a_new_type_from_a_text(desk: Desk) -> None:  # noqa: F811
    await desk.tap("kt:new")
    await desk.tap("kt:nt")
    (_name, sample), = desk.chat.files
    assert "версия" not in sample
    await desk.type("доступ: всем")
    assert t("kt_err_no_base", known=", ".join(member_word(m) for m in MEMBERS)) in desk.shown
    assert not (await desk.estate.own.types(ADMIN)).items
    await desk.type("тип: Быстрый\nоснова: hysteria2\nfingerprint: safari")
    assert t("tpl_doc_problems", count=1) in desk.shown, "a setting that Hysteria2 does not have"
    # A line that is not there: what the profile of the base says.
    await desk.type("тип: Мой\nоснова: vless-xhttp-multi\nдоступ: всем\nmode:\nfingerprint: chrome")
    assert t("kt_new_title", name="Мой") in desk.shown
    assert not (await desk.estate.own.types(ADMIN)).items, "the button makes it"
    await desk.tap(desk.button("kt:ok:"))
    own = await _own(desk, "moy")
    usual = {name: value for name, value in usual_settings("xray_http_multi").items() if name != "mode"}
    assert (own.settings, own.visibility) == ({"fingerprint": "chrome", **usual}, "approved")
    assert len(_audited(desk, "key_type_created")) == 1


async def test_a_type_whose_settings_are_damaged_is_set_anew(desk: Desk) -> None:  # noqa: F811
    """A type the bot cannot read says so on its card and is served as its base until it is saved."""
    await desk.estate.type("Свой", settings={"fingerprint": "safari"})
    await desk.estate.db.conn.execute("UPDATE key_types SET settings = '{'")
    await desk.estate.db.commit()
    await desk.tap("kt:c:svoy")
    assert t("kt_card_damaged") in desk.shown
    text = await _open(desk, "svoy")
    await desk.type(text.replace("fingerprint:\n", "fingerprint: chrome\n"))
    await desk.tap(desk.button("kt:ok:"))
    own = await _own(desk, "svoy")
    assert (own.damaged, own.settings) == (False, {"fingerprint": "chrome"}) and t("kt_card_damaged") not in desk.shown
