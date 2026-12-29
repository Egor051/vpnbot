"""«🧩 Мини-апп» (bot/handlers/admin_miniapp.py): the editor's page over the real template service,
and the screens of its address over the real service of tests/test_miniapp_service.py.

* what the page sends is read, checked and shown exactly like the same text typed by the admin;
* forged, foreign, stale or not the superadmin's: nothing is saved;
* the keyboard with the editor's button is gone after the answer, the cancel, the close button and
  any other way out;
* the wizard's screens: the code before DNS is written, one message of the wait, a way out of every step.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import ReplyKeyboardMarkup, ReplyKeyboardRemove
from test_key_bundle_reconcile import ADMIN, OWNER
from test_key_templates import _TplEstate, estate  # noqa: F401 (the fixture)
from test_miniapp_service import FAR, NAME, _World, world  # noqa: F401 (the fixture)
from test_miniapp_state import _unpacked
from test_relay_subscriptions import _callbacks
from test_template_editing import _Sent, _State
from test_template_editing import services as template_services  # noqa: F401 (the fixture)
from test_template_text_editor import _Bot, _Callback, _typed

from bot.fsm.states import KeyTemplateStates, MiniAppStates
from bot.handlers import admin_key_templates as cards
from bot.handlers import admin_miniapp as panel
from bot.handlers import admin_template_text as editor
from bot.miniapp import EDITOR_OPEN, MiniAppNotifier
from i18n import t, use_locale
from services.key_templates import FACTORY_MEMBERS
from services.miniapp import FREE_ADDRESS, PAGES_SETTINGS
from services.miniapp_state import SEND_MAX_BYTES
from services.template_document import template_version, write_template


class _Telegram:
    """What the background sends and edits."""

    def __init__(self) -> None:
        self.sent: list[tuple[int, str, Any]] = []
        self.edited: list[tuple[int, int, str, Any]] = []

    async def send_message(self, chat_id: int, text: str, reply_markup: Any = None) -> Any:
        self.sent.append((chat_id, text, reply_markup))
        return SimpleNamespace(message_id=900 + len(self.sent))

    async def edit_message_text(self, text: str, *, chat_id: int, message_id: int, reply_markup: Any = None) -> None:
        self.edited.append((chat_id, message_id, text, reply_markup))


@pytest.fixture
def services(template_services: Any, world: _World, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: F811
    template_services.miniapp = world.svc
    template_services.key_templates.editor_ready = world.svc.ready
    template_services.asked = asked = []

    async def require_totp(callback: Any, *_args: object, action: str, **_kwargs: object) -> bool:
        asked.append(f"{action} {callback.data}")
        return template_services.code

    template_services.code = True
    monkeypatch.setattr(panel, "require_totp", require_totp)

    async def answer(self: Any, text: str, reply_markup: Any = None) -> Any:
        self.sent.append((text, reply_markup))
        return SimpleNamespace(chat=SimpleNamespace(id=ADMIN), message_id=100 + len(self.sent))

    monkeypatch.setattr("test_template_text_editor._Message.answer", answer)
    return template_services


async def _press(handler: Any, data: str, services: Any, state: Any = None, user_id: int = ADMIN) -> _Callback:  # noqa: F811
    callback = _Callback(data, user_id)
    await handler(callback, state=state or _State(), services=services)
    return callback


def _from_page(text: str, user_id: int = ADMIN) -> _Sent:
    message = _typed("")
    message.text, message.from_user, message.web_app_data = None, SimpleNamespace(id=user_id), SimpleNamespace(data=text)
    return message


async def _answer(text: str, services: Any, state: Any, user_id: int = ADMIN) -> list[tuple[str, Any]]:  # noqa: F811
    message = _from_page(text, user_id)
    await panel.editor_data(message, state, services)  # type: ignore[arg-type]
    return message.sent


def _page_text(template: Any, **changes: str) -> str:
    """The document as the page writes it (miniapp/core.js documentOf)."""
    fields = {"name": template.name, "version": template_version(template), "style": template.kind,
              "order": f"by {template.order}", "access": "everybody" if template.visibility == "approved" else "admins"} | changes
    names = {"xray_tcp": "vless-tcp", "xray_http_base": "vless-xhttp-base", "xray_http_multi": "vless-xhttp-multi",
             "xray_http_antisib": "vless-xhttp-antisib", "hysteria2": "hysteria2"}
    lines = [f"{names[m.member]}|{'all servers' if m.route == 'all' else m.route}" + (f"|{m.name}" if m.name else "") for m in template.members]
    return "\n".join([f"# id: {template.id}", *(f"{k}: {v}" for k, v in fields.items() if k != "extra"), "description ru:", "description en:", "",
                      *lines, *([changes["extra"]] if "extra" in changes else [])])


# ── the editor ───────────────────────────────────────────────────────────────


async def test_the_buttons_are_there_only_while_the_page_opens(estate: _TplEstate, services: Any, world: _World) -> None:  # noqa: F811
    template = await estate.make("basic", name="Семья")

    async def card() -> list[str]:
        return _callbacks((await _press(cards.tpl_card, f"tpl:t:{template.id}", services)).message.edits[-1][1])

    async def new() -> list[str]:
        callback = _Callback("tpl:new")
        await cards.tpl_new(callback, services)  # type: ignore[arg-type]
        return _callbacks(callback.message.edits[-1][1])

    assert f"tpl:app:{template.id}" not in await card() and "tpl:app:0" not in await new()
    await world.svc.tick()
    assert f"tpl:app:{template.id}" in await card() and "tpl:app:0" in await new() and f"tpl:tx:{template.id}" in await card()
    menu = await _press(cards.tpl_menu, "tpl:menu", services)
    assert "mapp:menu" in _callbacks(menu.message.edits[-1][1])


async def test_the_page_and_the_text_make_the_same_difference_and_save(estate: _TplEstate, services: Any, world: _World) -> None:  # noqa: F811
    await estate.add_relay("ru1", in_subscriptions=True)
    template = await estate.make("basic", name="Семья")
    await world.svc.tick()
    state = _State()
    opened = await _press(panel.editor_open, f"tpl:app:{template.id}", services, state)
    (said, keyboard), = opened.message.sent
    assert said == t("mapp_keyboard") and isinstance(keyboard, ReplyKeyboardMarkup)
    ((button,), (close,)) = keyboard.keyboard
    assert button.web_app is not None and close.web_app is None and close.text == t("btn_mapp_close")
    page = _unpacked(button.web_app.url)
    assert button.web_app.url.startswith(FREE_ADDRESS + "#t=")
    assert (page["i"], page["n"], page["v"]) == (template.id, "Семья", template_version(template))
    assert _callbacks(opened.message.edits[-1][1]) == [f"tpl:appx:{template.id}"]
    assert state.state == KeyTemplateStates.document.state and state.data[EDITOR_OPEN]

    text = _page_text(template, name="Дом", extra="xhttp-multi|relay:ru1|{flag} Мульти")
    received, shown = await _answer(text, services, state)
    assert received[0] == t("mapp_received") and isinstance(received[1], ReplyKeyboardRemove) and not state.data[EDITOR_OPEN]
    assert (await estate.svc.template(ADMIN, template.id)).template == template, "nothing is saved yet"

    typed_state = _State()
    asked = await _press(editor.template_text_ask, f"tpl:tx:{template.id}", services, typed_state)
    typed = asked.message.files[0][1].replace("шаблон: Семья", "шаблон: Дом") + "xhttp-multi | relay:ru1 | {flag} Мульти\n"
    message = _typed(typed)
    await editor.document_input(message, typed_state, services, _Bot())  # type: ignore[arg-type]
    assert message.sent[-1][0] == shown[0]
    assert _callbacks(shown[1]) == ["tpl:txok", "tpl:appre", f"tpl:t:{template.id}"]
    assert _callbacks(message.sent[-1][1]) == ["tpl:txok", f"tpl:t:{template.id}"]

    # «Продолжить в редакторе»: with what is on the screen, over the same version.
    again = await _press(panel.editor_again, "tpl:appre", services, state)
    page = _unpacked(again.message.sent[-1][1].keyboard[0][0].web_app.url)
    assert (page["n"], page["v"], len(page["m"])) == ("Дом", template_version(template), len(template.members) + 1)
    await _answer(text, services, state)
    await editor.document_save(*(_Callback("tpl:txok"), state, services))  # type: ignore[arg-type]
    saved = (await estate.svc.template(ADMIN, template.id)).template
    assert (saved.name, len(saved.members)) == ("Дом", len(template.members) + 1)


async def test_a_new_template_from_the_page(estate: _TplEstate, services: Any, world: _World) -> None:  # noqa: F811
    await world.svc.tick()
    state = _State()
    opened = await _press(panel.editor_open, "tpl:app:0", services, state)
    page = _unpacked(opened.message.sent[-1][1].keyboard[0][0].web_app.url)
    assert page["i"] == 0 and len(page["m"]) == len(FACTORY_MEMBERS["basic"])
    before = len(await estate.svc.templates(ADMIN))
    sent = await _answer("# id: 0\nname: Новый\nstyle: basic\naccess: admins\ndescription ru:\ndescription en:\n\nvless|direct\n", services, state)
    assert _callbacks(sent[-1][1]) == ["tpl:txok", "tpl:appre", "tpl:new"]
    await editor.document_save(_Callback("tpl:txok"), state, services)  # type: ignore[arg-type]
    assert len(await estate.svc.templates(ADMIN)) == before + 1


async def test_an_answer_after_a_restart_is_still_read(estate: _TplEstate, services: Any) -> None:  # noqa: F811
    """No state is left: the text says which template it is; what else was being typed gives way."""
    template = await estate.make("basic", name="Семья")
    state = _State()
    state.state = MiniAppStates.name.state
    sent = await _answer(_page_text(template, name="Дом"), services, state)
    assert "Дом" in sent[-1][0] and _callbacks(sent[-1][1])[0] == "tpl:txok" and state.state == KeyTemplateStates.document.state


@pytest.mark.parametrize("text", [
    "", "name: Чужой\nvless|direct", '{"members": []}', "# id: 1\n" + "я" * SEND_MAX_BYTES, "# id: 9999999999\nname: x",
], ids=["empty", "no-id", "json", "too-long", "id-too-long"])
async def test_forged_data_is_refused(estate: _TplEstate, services: Any, text: str) -> None:  # noqa: F811
    state = _State()
    sent = await _answer(text, services, state)
    assert sent[-1][0] == t("mapp_err_data") and not state.data.get(editor.PENDING)


async def test_what_the_page_would_not_send_gets_the_same_errors_as_the_text(estate: _TplEstate, services: Any) -> None:  # noqa: F811
    template = await estate.make("basic", name="Семья")
    state = _State()
    bad = _page_text(template, extra="vless|relay:nowhere|{nope}\nssh|direct")
    sent = await _answer(bad, services, state)
    doc = {"what": editor.TEMPLATE, "id": template.id, "version": template_version(template), "back": f"tpl:t:{template.id}"}
    typed = _typed(bad)
    typed_state = _State()
    typed_state.data = {editor.DOC: doc}
    await editor.document_input(typed, typed_state, services, _Bot())  # type: ignore[arg-type]
    assert sent[-1][0] == typed.sent[-1][0] and "ssh" in sent[-1][0] and not state.data[editor.PENDING]
    unknown = await _answer(bad.replace(f"# id: {template.id}", "# id: 4040"), services, state)
    assert not state.data[editor.PENDING] and len(unknown) == 2


async def test_only_the_superadmin_is_listened_to(estate: _TplEstate, services: Any, world: _World) -> None:  # noqa: F811
    template = await estate.make("basic", name="Семья")
    await world.svc.tick()
    state = _State()
    sent = await _answer(_page_text(template, name="Дом"), services, state, user_id=OWNER)
    assert len(sent) == 1 and not state.data and state.state is None
    for handler, data in ((panel.editor_open, f"tpl:app:{template.id}"), (panel.address_menu, "mapp:check"), (panel.domain_ask, "mapp:own"),
                          (panel.domain_record, "mapp:dns"), (panel.domain_leave, "mapp:leaveok")):
        refused = await _press(handler, data, services, state, user_id=OWNER)
        assert refused.answers[-1][1] and not refused.message.edits and not refused.message.sent
    assert not services.asked


@pytest.mark.parametrize("version", ["another", None], ids=["changed-meanwhile", "says-none"])
async def test_a_stale_version_is_said_before_the_save(estate: _TplEstate, services: Any, version: str | None) -> None:  # noqa: F811
    template = await estate.make("basic", name="Семья")
    text = _page_text(template, name="Дом", version="deadbeef")
    text = text if version else text.replace("version: deadbeef\n", "")
    sent = await _answer(text, services, _State())
    assert t("tpl_doc_stale") in sent[-1][0]
    fresh = await _answer(_page_text(template, name="Дом"), services, _State())
    assert t("tpl_doc_stale") not in fresh[-1][0]


async def test_what_cannot_be_opened_offers_the_text(estate: _TplEstate, services: Any, world: _World,  # noqa: F811
                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    template = await estate.make("basic", name="Семья")
    offer = [f"tpl:tx:{template.id}", "mapp:menu", f"tpl:t:{template.id}"]
    await world.svc.tick()
    monkeypatch.setattr("services.miniapp.URL_MAX", 100)
    state = _State()
    refused = await _press(panel.editor_open, f"tpl:app:{template.id}", services, state)
    assert refused.message.edits[-1][0] == "❌ " + t("mapp_err_long") and _callbacks(refused.message.edits[-1][1]) == offer
    monkeypatch.setattr("services.miniapp.URL_MAX", 4096)

    async def refuses(*_args: object, **_kwargs: object) -> None:
        raise TelegramBadRequest(method=None, message="BUTTON_URL_INVALID")  # type: ignore[arg-type]

    monkeypatch.setattr("test_template_text_editor._Message.answer", refuses)
    refused = await _press(panel.editor_open, f"tpl:app:{template.id}", services, state)
    assert refused.message.edits[-1][0] == "❌ " + t("mapp_err_refused")
    # An old button after the page has gone.
    world.pages.on, world.now = False, world.now + 7000
    refused = await _press(panel.editor_open, f"tpl:app:{template.id}", services, state)
    assert refused.message.edits[-1][0] == "❌ " + t("mapp_off_off", seen="") and _callbacks(refused.message.edits[-1][1]) == offer
    assert state.state is None


@pytest.mark.parametrize("way", ["close", "close in English", "cancel", "text", "card", "menu"])
async def test_the_keyboard_goes_whichever_way_the_editor_is_left(estate: _TplEstate, services: Any, world: _World, way: str) -> None:  # noqa: F811
    template = await estate.make("basic", name="Семья")
    await world.svc.tick()
    state = _State()
    await _press(panel.editor_open, f"tpl:app:{template.id}", services, state)
    if way.startswith("close"):
        with use_locale("en" if way.endswith("English") else "ru"):
            message = _typed(t("btn_mapp_close"))
        await panel.editor_close(message, state, services)  # type: ignore[arg-type]
        sent = message.sent
    elif way == "text":
        message = _typed(write_template(template, []))
        await editor.document_input(message, state, services, _Bot())  # type: ignore[arg-type]
        sent = message.sent
    else:
        handler, data = {"cancel": (panel.editor_cancel, f"tpl:appx:{template.id}"), "card": (cards.tpl_card, f"tpl:t:{template.id}"),
                         "menu": (cards.tpl_menu, "tpl:menu")}[way]
        sent = (await _press(handler, data, services, state)).message.sent
    assert [isinstance(markup, ReplyKeyboardRemove) for _, markup in sent].count(True) == 1 and not state.data[EDITOR_OPEN]
    if way != "text":
        assert state.state is None


# ── the address ──────────────────────────────────────────────────────────────


def _links(markup: Any) -> list[str]:
    return [b.url for row in markup.inline_keyboard for b in row if b.url]


async def test_pages_not_switched_on_yet_says_what_to_press(services: Any, world: _World) -> None:  # noqa: F811
    world.pages.on = False
    text, markup = (await _press(panel.address_menu, "mapp:menu", services)).message.edits[-1]
    assert t("mapp_never") in text and FREE_ADDRESS in text
    text, markup = (await _press(panel.address_menu, "mapp:check", services)).message.edits[-1]
    assert "GitHub Actions" in text and _links(markup) == [PAGES_SETTINGS]
    world.pages.on = True
    text, markup = (await _press(panel.address_menu, "mapp:check", services)).message.edits[-1]
    assert t("mapp_ok") in text and _links(markup) == [] and "mapp:own" in _callbacks(markup)


async def _name(services: Any, state: Any, name: str) -> list[tuple[str, Any]]:  # noqa: F811
    message = _typed(name)
    await panel.domain_name(message, state, services)  # type: ignore[arg-type]
    return message.sent


async def test_the_wizard_from_the_name_to_done(services: Any, world: _World) -> None:  # noqa: F811
    telegram = _Telegram()
    notifier = MiniAppNotifier(telegram, services)  # type: ignore[arg-type]
    world.svc.show, world.svc.tell = notifier.show, notifier.tell
    state = _State()
    await _press(panel.domain_ask, "mapp:own", services, state)
    assert state.state == MiniAppStates.name.state
    refused = await _name(services, state, "x.github.io")
    assert refused[-1][0] == t("mapp_err_name_github") and state.state == MiniAppStates.name.state
    (text, markup), = await _name(services, state, NAME)
    assert f"<code>{NAME}</code>" in text and "⚠️" in text and _links(markup) == [PAGES_SETTINGS] and state.state is None

    early = (await _press(panel.domain_github, "mapp:gh", services)).message.edits[-1]
    assert t("mapp_err_github", name=NAME) in early[0] and "mapp:ghs" in _callbacks(early[1])
    world.pages.custom = NAME
    plan = (await _press(panel.domain_github, "mapp:gh", services)).message.edits[-1]
    assert "CNAME" in plan[0] and _callbacks(plan[1]) == ["mapp:dns", "mapp:stop"] and not world.records()
    services.code = False
    await _press(panel.domain_record, "mapp:dns", services)
    assert services.asked == ["dns_record mapp:dns"] and not world.records(), "no code, no record"
    services.code = True
    world.fb.cf.fail_writes.add(NAME)
    failed = await _press(panel.domain_record, "mapp:dns", services)
    assert failed.message.edits[-1][0].startswith("❌") and _callbacks(failed.message.edits[-1][1]) == ["mapp:gh", "mapp:stop"]
    world.fb.cf.fail_writes.clear()
    written = await _press(panel.domain_record, "mapp:dns", services)
    assert len(world.records()) == 1 and t("mapp_wait_first") in written.message.sent[-1][0]

    await world.svc.tick()
    (chat, message_id, waiting, buttons), = telegram.edited
    assert (chat, message_id) == (ADMIN, 101) and t("mapp_wait_tls") in waiting and "mapp:look" in _callbacks(buttons)
    world.pages.certified.add(NAME)
    await _press(panel.domain_look, "mapp:look", services)
    assert t("mapp_wait_ended", name=NAME) == telegram.edited[-1][2]
    (chat, done, buttons), = telegram.sent
    assert NAME in done and _links(buttons) == [PAGES_SETTINGS]
    text, markup = (await _press(panel.address_menu, "mapp:menu", services)).message.edits[-1]
    assert f"https://{NAME}/" in text and "mapp:leave" in _callbacks(markup)

    leave = (await _press(panel.domain_leave_plan, "mapp:leave", services)).message.sent[-1]
    assert "CNAME" in leave[0] and _callbacks(leave[1])[0] == "mapp:leaveok" and len(world.records()) == 1
    world.fb.cf.network_down = True
    failed = await _press(panel.domain_leave, "mapp:leaveok", services)
    assert failed.message.edits[-1][0].startswith("❌") and "mapp:leaveok" in _callbacks(failed.message.edits[-1][1])
    failed = await _press(panel.domain_leave_plan, "mapp:leave", services)
    assert failed.message.sent[-1][0].startswith("❌") and len(world.records()) == 1
    world.fb.cf.network_down = False
    gone = await _press(panel.domain_leave, "mapp:leaveok", services)
    assert not world.records() and "Remove" in gone.message.edits[-1][0]
    world.pages.custom = ""
    await world.svc.tick()
    assert telegram.sent[-1][1] == t("mapp_back")


async def test_the_owner_writes_the_record_and_the_day_is_up(services: Any, world: _World) -> None:  # noqa: F811
    telegram = _Telegram()
    notifier = MiniAppNotifier(telegram, services)  # type: ignore[arg-type]
    world.svc.show, world.svc.tell = notifier.show, notifier.tell
    await _name(services, _State(), FAR)
    pressed = await _press(panel.domain_github, "mapp:ghs", services)
    assert "CNAME" in pressed.message.edits[-1][0] and pressed.message.edits[-1][1] is None
    assert t("mapp_wait_first") in pressed.message.sent[-1][0]
    world.now += 86400
    await world.svc.tick()
    (_, text, markup), = telegram.sent
    assert t("mapp_wait_dns") in text and _callbacks(markup) == ["mapp:again", None, "mapp:stop"]
    where = (await _press(panel.domain_github, "mapp:where", services)).message.sent[-1]
    assert where[0] == text
    await _press(panel.domain_look, "mapp:again", services)
    assert "mapp:look" in _callbacks(telegram.edited[-1][3])


@pytest.mark.parametrize("step", ["name", "github", "dns", "wait", "leave"])
async def test_there_is_a_way_out_of_every_step(services: Any, world: _World, step: str) -> None:  # noqa: F811
    state = _State()
    await _press(panel.domain_ask, "mapp:own", services, state)
    if step == "name":
        await _press(panel.address_menu, "mapp:menu", services, state)
        assert state.state is None and (await world.svc.state()).wizard is None
        return
    await _name(services, state, NAME)
    world.pages.custom = NAME if step != "github" else ""
    if step != "github":
        await _press(panel.domain_github, "mapp:gh", services)
    if step in ("wait", "leave"):
        await _press(panel.domain_record, "mapp:dns", services)
    stopped = await _press(panel.domain_leave_plan, "mapp:stop", services)
    if step in ("github", "dns"):
        assert stopped.message.edits[-1][0] == t("mapp_cancelled") and (await world.svc.state()).wizard is None
        return
    assert not stopped.message.edits and _callbacks(stopped.message.sent[-1][1]) == ["mapp:leaveok", "mapp:menu"]
    assert (await world.svc.state()).wizard is not None and len(world.records()) == 1
    await _press(panel.domain_leave, "mapp:leaveok", services)
    assert not world.records()
    if step == "leave":
        stopped = await _press(panel.domain_leave_plan, "mapp:stop", services)
        assert stopped.message.edits[-1][0] == t("mapp_stopped") and (await world.svc.state()).wizard is None


async def test_old_buttons_do_nothing(services: Any, world: _World) -> None:  # noqa: F811
    for handler, data in ((panel.domain_github, "mapp:gh"), (panel.domain_record, "mapp:dns"), (panel.domain_look, "mapp:look"),
                          (panel.domain_look, "mapp:again"), (panel.domain_leave_plan, "mapp:stop"), (panel.domain_leave, "mapp:leaveok")):
        pressed = await _press(handler, data, services)
        assert pressed.answers[-1] == (t("mapp_err_step"), True) and not pressed.message.edits, data
    assert (await world.svc.state()).wizard is None and not world.records()


def test_the_workflow_publishes_only_the_page() -> None:
    root = Path(__file__).resolve().parent.parent
    text = (root / ".github" / "workflows" / "pages.yml").read_text(encoding="utf-8")
    published = set(re.findall(r"miniapp/([a-z-]+\.(?:html|json|js|css))\b", text))
    assert published == {p.name for p in (root / "miniapp").iterdir() if p.is_file()}
    assert json.loads((root / "miniapp" / "miniapp.json").read_text(encoding="utf-8"))
