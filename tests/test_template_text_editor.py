"""«📝 Редактировать текстом» (bot/handlers/admin_template_text.py) over a real database.

* the text goes out as a message and a file, comes back as either, changes nothing before the
  yes, and untouched changes nothing at all;
* every error is shown at once with its line; a text made from another state, or a state that
  changed under the difference, is never saved unseen;
* after a save that changes the composition the apply is offered; a subscription's own template
  serves byte for byte what the subscription did.

The estate is tests/test_key_templates.py's, the fakes tests/test_template_editing.py's.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from conftest import make_relay, relay_snapshot
from test_key_bundle_reconcile import ADMIN, OWNER
from test_key_templates import _TplEstate, estate  # noqa: F401 (the fixture)
from test_relay_subscriptions import _callbacks
from test_relay_subscriptions import _Callback as _PlainCallback
from test_relay_subscriptions import _Message as _PlainMessage
from test_template_editing import _entity, _Sent, _State, services  # noqa: F401 (the fixture)

from bot.bundles import personal_template_offered
from bot.fsm.states import KeyTemplateStates
from bot.handlers import admin_template_text as editor
from bot.keyboards.admin_key_templates import template_card_keyboard
from bot.keyboards.key_bundles import bundle_actions_keyboard
from i18n import t
from models.enums import KeyBundleKind
from services.errors import AccessDenied, InvalidOperation
from services.key_templates import MEMBERS_MAX, Placeholder, TemplateMember
from services.key_templates_admin import SingleType, StaleVersion
from services.template_document import FILE_MAX_BYTES, template_version, write_template


class _Message(_PlainMessage):
    def __init__(self) -> None:
        super().__init__()
        self.sent: list[tuple[str, Any]] = []
        self.files: list[tuple[str, str, str]] = []

    async def answer(self, text: str, reply_markup: Any = None) -> None:
        self.sent.append((text, reply_markup))

    async def answer_document(self, document: Any, caption: str = "", reply_markup: Any = None) -> None:
        self.files.append((document.filename, document.data.decode(), caption))


class _Callback(_PlainCallback):
    def __init__(self, data: str, user_id: int = ADMIN) -> None:
        super().__init__(data, user_id)
        self.message = _Message()


class _Bot:
    def __init__(self, data: bytes = b"") -> None:
        self.data, self.downloads = data, 0

    async def download(self, _document: Any, destination: Any) -> None:
        self.downloads += 1
        destination.write(self.data)


def _file(data: bytes, size: int | None = None) -> tuple[_Sent, _Bot]:
    message = _Sent("")
    message.document = SimpleNamespace(file_size=len(data) if size is None else size)
    return message, _Bot(data)


def _typed(text: str, entities: list[Any] | None = None) -> _Sent:
    message = _Sent(text, entities)
    message.document = None
    return message


async def _press(handler: Any, data: str, services: Any, state: Any) -> _Callback:  # noqa: F811
    callback = _Callback(data)
    await handler(callback, state=state, services=services)
    return callback


async def _send(text: str, services: Any, state: Any, entities: list[Any] | None = None) -> list[tuple[str, Any]]:  # noqa: F811
    message = _typed(text, entities)
    await editor.document_input(message, state, services, _Bot())  # type: ignore[arg-type]
    return message.sent


async def _open(template_id: int, services: Any) -> tuple[_State, str]:  # noqa: F811
    """The editor of a template is open; the text it sent."""
    state = _State()
    asked = await _press(editor.template_text_ask, f"tpl:tx:{template_id}", services, state)
    assert state.state == KeyTemplateStates.document.state
    return state, asked.message.files[0][1]


async def test_the_text_goes_out_twice_and_untouched_changes_nothing(estate: _TplEstate, services: Any) -> None:  # noqa: F811
    await estate.add_relay("ru1", in_subscriptions=True)
    template = await estate.make("extended", name="Семья", description="Для <дома>\nи дачи")
    assert f"tpl:tx:{template.id}" in _callbacks(template_card_keyboard(await estate.svc.template(ADMIN, template.id)))
    state = _State()
    asked = await _press(editor.template_text_ask, f"tpl:tx:{template.id}", services, state)
    (name, text, caption), = asked.message.files
    assert (name, caption) == (f"template-{template.id}.txt", t("tpl_doc_file_caption"))
    assert asked.message.sent[0][0] == "<pre>" + text.replace("<", "&lt;").replace(">", "&gt;") + "</pre>"
    assert "relay:ru1" in text and f"версия: {template_version(template)}" in text
    assert (await _send(text.strip(), services, state))[-1][0] == t("tpl_doc_same")
    message, bot = _file(text.encode("utf-16"))
    await editor.document_input(message, state, services, bot)  # type: ignore[arg-type]
    assert message.sent[-1][0] == t("tpl_doc_same")
    assert (await _press(editor.document_save, "tpl:txok", services, state)).answers[-1] == (t("tpl_nothing_pending"), True)


async def test_a_change_is_shown_then_saved_with_one_button(estate: _TplEstate, services: Any) -> None:  # noqa: F811
    template = await estate.make("basic", name="Семья")
    bundle = await estate.create_from(template)
    before = await estate.served(bundle)
    state, text = await _open(template.id, services)
    new = text.replace("шаблон: Семья", "шаблон: Дом").replace("описание:", "описание: Быстрый и простой {protocols}")
    new = new.replace("hysteria2 | все серверы |", "hysteria2 | все серверы | {flag} Быстрый") + "xhttp-multi | напрямую | X\n"
    screen, (shown, markup) = await _send(new, services, state, [_entity("bold", new, "Быстрый и")])
    assert "<b>Быстрый и</b> простой VLESS TCP, Hysteria2" in screen[0], "the choice screen as a user will see it"
    assert t("tpl_doc_diff_added", name="vless-xhttp-multi | напрямую", new="<code>X</code>") in shown
    assert t("tpl_doc_diff_renamed", name="hysteria2 | все серверы", old=t("tpl_doc_by_style"),
             new="<code>{flag} Быстрый</code>") in shown
    assert t("tpl_doc_renames", count=1) in shown and t("tpl_doc_apply_later", count=1) in shown
    assert "3. <code>X</code>" in shown, "the names in the client"
    assert _callbacks(markup) == ["tpl:txok", f"tpl:t:{template.id}"]
    assert (await estate.templates.get(template.id)).name == "Семья", "nothing is saved yet"  # type: ignore[union-attr]
    assert await estate.served(bundle) == before

    saved = await _press(editor.document_save, "tpl:txok", services, state)
    row = await estate.svc.template(ADMIN, template.id)
    assert (row.template.name, row.template.description) == ("Дом", "**Быстрый и** простой {protocols}")
    assert row.template.members[-1] == TemplateMember("xray_http_multi", "direct", "X")
    assert saved.message.edits[-1][0] == t("tpl_doc_saved_apply", name="Дом", count=1)
    assert _callbacks(saved.message.edits[-1][1]) == [f"tpl:ap:{template.id}", f"tpl:t:{template.id}"]
    assert len(await estate.children(bundle.id)) == 2, "the issued keys wait for the apply"
    assert state.state is None
    again = await _press(editor.document_save, "tpl:txok", services, state)
    assert again.answers[-1] == (t("tpl_nothing_pending"), True)


async def test_every_error_is_answered_at_once_and_nothing_waits_to_be_saved(estate: _TplEstate, services: Any) -> None:  # noqa: F811
    template = await estate.make("basic", name="Семья")
    state, text = await _open(template.id, services)
    await _send(text.replace("Семья", "Дом"), services, state)
    first = len(text.rstrip("\n").split("\n"))
    # What the format does not know and what a save would refuse, in one list.
    bad = (text.replace("Семья", "Базовая").replace("описание:", "описание: {server}").replace("описание англ:", "описание англ: x\\y")
           + "vless | relay:nowhere | x\nvless | все серверы | {nope}\nhysteria2 | все серверы |\nтуннель | напрямую |\n"
           "xhttp-base | напрямую | {all\n")
    (answer, _), = await _send(bad, services, state)
    assert t("tpl_doc_problems", count=7) in answer
    for line, key, params in (
        (first + 1, "tpl_err_route", {"route": "relay:nowhere"}), (first + 5, "tpl_err_braces", {}),
        (first + 2, "tpl_err_duplicate", {"member": "VLESS TCP", "route": "все серверы"}),
        (first + 4, "tpl_doc_err_member", {"value": "туннель", "known": "vless-tcp, hysteria2, vless-xhttp-base, vless-xhttp-multi, vless-xhttp-antisib"}),
    ):
        assert t("tpl_doc_problem", line=line, text=t(key, **params)) in answer
    assert "{server}" in answer and "«Базовая» уже есть" in answer
    # The difference shown before the bad text cannot be saved any more.
    assert (await _press(editor.document_save, "tpl:txok", services, state)).answers[-1] == (t("tpl_nothing_pending"), True)
    assert (await estate.templates.get(template.id)) == template


async def test_a_text_of_an_older_state_is_shown_against_the_present_one(estate: _TplEstate, services: Any) -> None:  # noqa: F811
    template = await estate.make("basic", name="Семья")
    state, text = await _open(template.id, services)
    await estate.svc.update(ADMIN, template.id, visibility="admins")
    (shown, _), = await _send(text.replace("Семья", "Дом"), services, state)
    assert shown.startswith(t("tpl_doc_stale"))
    assert t("tpl_doc_diff_field", name="доступ", old="<code>админам</code>", new="<code>всем</code>") in shown
    # Without the line of the version: against the one that was sent out.
    lines = [line for line in text.replace("Семья", "Дом").split("\n") if not line.startswith("версия")]
    (shown, _), = await _send("\n".join(lines), services, state)
    assert shown.startswith(t("tpl_doc_stale"))

    # Changed again while the difference was on the screen: not saved, the new difference is shown.
    await estate.svc.update(ADMIN, template.id, members=[TemplateMember("xray_tcp", "direct")])
    refused = await _press(editor.document_save, "tpl:txok", services, state)
    assert refused.answers[-1] == (t("tpl_doc_err_stale"), True)
    assert (await estate.templates.get(template.id)).name == "Семья"  # type: ignore[union-attr]
    (shown, _), = refused.message.sent
    assert shown.startswith(t("tpl_doc_stale")) and "➕ hysteria2 | все серверы" in shown
    await _press(editor.document_save, "tpl:txok", services, state)
    saved = await estate.templates.get(template.id)
    assert saved is not None and (saved.name, saved.visibility, len(saved.members)) == ("Дом", "approved", 2)


async def test_a_new_template_from_text(estate: _TplEstate, services: Any) -> None:  # noqa: F811
    state = _State()
    asked = await _press(editor.template_text_new, "tpl:newt", services, state)
    sample = asked.message.files[0][1]
    assert "версия:" not in sample
    (shown, markup), = await _send(sample.replace(t("tpl_doc_new_name"), "Гости"), services, state)
    assert shown.startswith(t("tpl_doc_diff_new", name="Гости")) and _callbacks(markup)[-1] == "tpl:new"
    assert "Гости" not in {row.template.name for row in await estate.svc.templates(ADMIN)}
    await _press(editor.document_save, "tpl:txok", services, state)
    made = next(row.template for row in await estate.svc.templates(ADMIN) if row.template.name == "Гости")
    assert (made.kind, made.visibility, len(made.members)) == ("basic", "admins", 2)


async def test_a_large_template_goes_out_and_comes_back_as_a_file(estate: _TplEstate, services: Any) -> None:  # noqa: F811
    names = [f"r{i}" for i in range(MEMBERS_MAX // 5)]
    estate.catalog.replace(relay_snapshot(*(make_relay(i, name) for i, name in enumerate(names, start=1))))
    estate.svc.servers_changed = None  # these relays are not in the database
    members = [TemplateMember(member, f"relay:{name}", "{flag} " + "я" * 20 + " {rand}" + "{city}" * 10) for name in names
               for member in ("xray_tcp", "hysteria2", "xray_http_base", "xray_http_multi", "xray_http_antisib")]
    await estate.svc.save_placeholder(ADMIN, Placeholder("city"))
    template = await estate.make("basic", name="Большой", members=members)
    asked = await _press(editor.template_text_ask, f"tpl:tx:{template.id}", services, _State())
    (_, text, caption), = asked.message.files
    assert not asked.message.sent and caption == t("tpl_doc_file_only")
    # Pasted as messages it may have been cut in two: refused, both halves.
    state, _ = await _open(template.id, services)
    assert (await _send(text[:4096], services, state))[-1][0] == t("tpl_doc_err_cut")
    assert t("tpl_doc_err_whole", field="шаблон") in (await _send(text[-1000:].partition("\n")[2], services, state))[-1][0]
    message, bot = _file(text.replace("Большой", "Больше").encode())
    await editor.document_input(message, state, services, bot)  # type: ignore[arg-type]
    assert t("tpl_doc_diff_title", name="Больше") in message.sent[-1][0] and len(message.sent[-1][0]) <= 4096
    one_more = text + "vless | напрямую |\n"
    message, bot = _file(one_more.encode())
    await editor.document_input(message, state, services, bot)  # type: ignore[arg-type]
    assert t("tpl_err_many_members", max=MEMBERS_MAX) in message.sent[-1][0]


async def test_a_file_too_large_is_not_downloaded_and_a_picture_is_no_text(estate: _TplEstate, services: Any) -> None:  # noqa: F811
    state, _ = await _open((await estate.builtin("basic")).id, services)
    message, bot = _file(b"", FILE_MAX_BYTES + 1)
    await editor.document_input(message, state, services, bot)  # type: ignore[arg-type]
    assert not bot.downloads and message.sent[-1][0] == t("tpl_doc_err_file_size", max=FILE_MAX_BYTES // 1024)
    assert (await _send("", services, state))[-1][0] == t("tpl_doc_err_nothing")
    assert state.state == KeyTemplateStates.document.state, "another try is possible"


# ── the settings ─────────────────────────────────────────────────────────────


async def test_the_placeholders_as_text(estate: _TplEstate, services: Any) -> None:  # noqa: F811
    await estate.svc.save_placeholder(ADMIN, Placeholder("city", "Хельсинки"))
    await estate.svc.save_placeholder(ADMIN, Placeholder("spare", "1"))
    await estate.make("basic", name="Город", members=[TemplateMember("xray_tcp", "direct", "{city}")])
    state = _State()
    asked = await _press(editor.settings_text_ask, "tpl:txph", services, state)
    text = asked.message.files[0][1]
    # A used one is gone, a value that does not fit, a name that cannot be one: all at once.
    bad = text.replace("city = Хельсинки\n", "") + "Город = x\nlong = " + "я" * 40 + "\n"
    (answer, _), = await _send(bad, services, state)
    assert t("tpl_doc_problems", count=3) in answer
    assert t("tpl_err_ph_in_use", name="city", where="Город") in answer
    good = text.replace("spare = 1\n", "") + "city@main = Дом\n"
    (shown, _), = await _send(good, services, state)
    assert "➖ spare" in shown and "➕ city@main" in shown
    await estate.svc.save_placeholder(ADMIN, Placeholder("late", "x"))
    refused = await _press(editor.document_save, "tpl:txok", services, state)
    assert refused.answers[-1] == (t("tpl_doc_err_stale"), True) and "➖ late" in refused.message.sent[-1][0]
    await _press(editor.document_save, "tpl:txok", services, state)
    assert await estate.svc.placeholders() == (Placeholder("city", "Хельсинки", {"main": "Дом"}),)
    logged = [item for item in estate.audit.items if item["action"] == "key_placeholders_replaced"]
    assert logged[-1]["details"] == {"saved": ["city"], "deleted": ["late", "spare"]}


async def test_the_single_keys_as_text(estate: _TplEstate, services: Any) -> None:  # noqa: F811
    state = _State()
    asked = await _press(editor.settings_text_ask, "tpl:txsg", services, state)
    text = asked.message.files[0][1]
    (answer, _), = await _send(text.replace("vless-tcp           | всем |", "vless | всем | {n}"), services, state)
    assert t("tpl_err_unknown", name="n") in answer, "a single key has no number"
    lines = [line for line in text.split("\n") if not line.startswith("hysteria2")]
    changed = "\n".join(lines).replace("vless-tcp           | всем |", "vless | админам | {flag} {label}")
    (shown, _), = await _send(changed, services, state)
    assert t("tpl_doc_diff_field", name="vless-tcp", old="<code>всем</code>", new="<code>админам</code>") in shown
    assert "hysteria2" not in shown, "a line that is not there changes nothing"
    await _press(editor.document_save, "tpl:txok", services, state)
    singles = await estate.svc.single_types()
    assert singles["xray_tcp"] == SingleType("xray_tcp", "admins", "{flag} {label}")
    assert singles["hysteria2"] == SingleType("hysteria2")
    with pytest.raises(StaleVersion):
        await estate.svc.save_singles(ADMIN, {}, expected="00000000")


# ── a subscription's own template ────────────────────────────────────────────


@pytest.mark.parametrize("kind", [KeyBundleKind.BASIC, KeyBundleKind.EXTENDED])
@pytest.mark.parametrize("named", [False, True], ids=["seeded", "named"])
async def test_a_personal_template_serves_byte_for_byte_the_same(
    estate: _TplEstate, services: Any, kind: KeyBundleKind, named: bool,  # noqa: F811
) -> None:
    for name in ("ru1", "ru2"):
        await estate.add_relay(name, in_subscriptions=True)
    if named:
        source = await estate.make(kind.value, name="Общий", members=[
            TemplateMember("hysteria2", "relays", "{n} {relay} {rand}"), TemplateMember("xray_tcp", "direct")])
        bundle, other = await estate.create_from(source), await estate.create_from(source)
    else:
        bundle, other = await estate.create(kind), await estate.create(kind)
    before, keys = await estate.served(bundle), [key.id for key in await estate.children(bundle.id)]
    pressed = await _press_personal(bundle.id, services)
    made = (await estate.svc.template(ADMIN, _template_id(await estate.bundle(bundle.id)))).template
    assert await estate.served(bundle) == before and [key.id for key in await estate.children(bundle.id)] == keys
    assert (made.kind, made.visibility, made.slug) == (kind.value, "admins", None)
    assert {m.route for m in made.members} == {"direct", "relay:ru1", "relay:ru2"}
    assert (await estate.bundle(other.id)).template_id != made.id, "only this one moves"
    assert pressed.message.edits[-1][0].startswith(t("tpl_personal_done"))
    # A plan for it changes nothing, and the button pressed again opens the same template.
    plan = await estate.svc.plan_apply(ADMIN, made.id)
    assert (plan.keys_to_create, plan.keys_to_delete) == (0, 0)
    await _press_personal(bundle.id, services)
    assert (await estate.bundle(bundle.id)).template_id == made.id


def _template_id(bundle: Any) -> int:
    assert bundle.template_id is not None
    return int(bundle.template_id)


async def _press_personal(bundle_id: int, services: Any, user_id: int = ADMIN) -> _Callback:  # noqa: F811
    callback = _Callback(f"bundle:personal:{bundle_id}", user_id)
    await editor.personal_template(callback, services)  # type: ignore[arg-type]
    return callback


async def test_only_a_superadmin_reaches_the_editor(estate: _TplEstate, services: Any) -> None:  # noqa: F811
    bundle = await estate.create(KeyBundleKind.BASIC)
    basic = await estate.builtin("basic")
    svc, text = estate.svc, write_template(basic, [])
    for refused in (
        svc.draft(OWNER, basic.id, text), svc.save_draft(OWNER, basic, expected=template_version(basic)),
        svc.draft_placeholders(OWNER, ""), svc.save_placeholders(OWNER, [], expected=""), svc.draft_singles(OWNER, ""),
        svc.save_singles(OWNER, {}, expected=""), svc.personal(OWNER, bundle.id),
    ):
        with pytest.raises(AccessDenied):
            await refused
    for handler, data in ((editor.template_text_ask, f"tpl:tx:{basic.id}"), (editor.template_text_new, "tpl:newt"),
                          (editor.settings_text_ask, "tpl:txph"), (editor.document_save, "tpl:txok")):
        callback = _Callback(data, user_id=OWNER)
        await handler(callback, state=_State(), services=services)  # type: ignore[arg-type]
        assert callback.answers[-1][1] and not callback.message.files and not callback.message.edits
    await _press_personal(bundle.id, services, OWNER)
    assert (await estate.bundle(bundle.id)).template_id == basic.id
    assert await personal_template_offered(services, ADMIN) and not await personal_template_offered(services, OWNER)
    shown = _callbacks(bundle_actions_keyboard(bundle, personal=True))
    assert f"bundle:personal:{bundle.id}" in shown
    assert f"bundle:personal:{bundle.id}" not in _callbacks(bundle_actions_keyboard(bundle))


async def test_a_revoked_subscription_has_no_template_of_its_own(estate: _TplEstate) -> None:  # noqa: F811
    bundle = await estate.create(KeyBundleKind.BASIC)
    await estate.service.revoke_bundle(ADMIN, bundle.id)
    with pytest.raises(InvalidOperation) as refused:
        await estate.svc.personal(ADMIN, bundle.id)
    assert refused.value.key == "tpl_err_personal_empty"
    assert len(await estate.svc.templates(ADMIN)) == 2
