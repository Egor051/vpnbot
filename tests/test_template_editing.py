"""Templates without locks (docs/key-templates.md).

* the upgrade to v51 changes nothing that is served; every template can then be changed,
  put back to its factory look and deleted — with a move of its subscriptions;
* a new template starts empty or from a factory composition that lives in the code;
* the description on the choice screen: the admin's in the reader's language, for any
  template; its marks, its placeholder, its limits; what the screen says about relays;
* a bulk run goes on after a restart of the bot, in the same message.

The estate (a real database, the real services and renderer) is tests/test_key_templates.py's.
"""

from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

import aiosqlite
import pytest
from conftest import make_relay, relay_snapshot
from test_key_bundle_reconcile import ADMIN, OWNER, _Users
from test_key_templates import _names, _TplEstate, estate  # noqa: F401 (the fixture)
from test_relay_subscriptions import _Callback, _callbacks

from bot.availability import FULL_AVAILABILITY
from bot.bundle_choice import RelayWays, choice_length, choice_text, message_length, offered_now, relay_ways
from bot.handlers import admin_bundles
from bot.handlers import admin_key_templates as panel
from bot.keyboards.admin_key_templates import template_card_keyboard
from db.database import BUILTIN_TEMPLATE_MEMBERS, Database
from i18n import t, use_locale
from models.dto import ServerPolicy
from models.enums import KeyBundleKind
from repositories.key_templates import KeyTemplateRepository
from services.errors import AccessDenied, InvalidOperation
from services.key_bundles import ReconcileOutcome
from services.key_templates import FACTORY_MEMBERS, ROUTE_DIRECT, ROUTE_RELAYS, BundleTemplate, TemplateError, TemplateMember
from services.key_templates_admin import SCREEN_MAX, NeedsConfirmation
from services.relay import EMPTY_RELAYS, RelaySnapshot
from services.template_text import clean_description, from_message, plain, template_title, to_html
from services.tracked_ops import TrackedOps
from subscription_server.render import render_links

TCP, HY2 = TemplateMember("xray_tcp", ROUTE_DIRECT), TemplateMember("hysteria2", ROUTE_DIRECT)


def _seeded(kind: str, **changes: Any) -> BundleTemplate:
    template = BundleTemplate(id=1 if kind == "basic" else 2, name=kind, slug=kind, kind=kind, members=FACTORY_MEMBERS[kind])
    return replace(template, **changes)


# ── the upgrade ──────────────────────────────────────────────────────────────


async def test_v51_unlocks_the_templates_and_keeps_them_as_they_are(tmp_path: Path) -> None:
    from test_schema_upgrade_path import _materialise

    path = tmp_path / "vpn.db"
    await _materialise(path, 50)
    async with aiosqlite.connect(path) as conn:
        await conn.execute("DELETE FROM bundle_templates")
        for slug, name, text, builtin, kind in (("basic", "basic", "Для дома", 1, "basic"),
                                                ("extended", "extended", "", 1, "extended"),
                                                (None, "Семья", "Для семьи", 0, "basic")):
            await conn.execute(
                "INSERT INTO bundle_templates (slug, name, description, builtin, is_default, kind, members, created_at, "
                "updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'now', 'now')",
                (slug, name, text, builtin, int(slug == "extended"), kind, BUILTIN_TEMPLATE_MEMBERS[kind]))
        await conn.commit()
    db = Database(path)
    await db.connect()
    try:
        await db.bootstrap()
        basic, extended, own = await KeyTemplateRepository(db).list_all()
        assert (basic.factory, extended.factory, own.factory) == ("basic", "extended", None)
        assert extended.is_default and not basic.is_default
        # The admin's own text was shown to everybody: it is both now. The seeded one's was not.
        assert (own.description, own.description_en) == ("Для семьи", "Для семьи")
        assert (basic.description, basic.description_en) == ("Для дома", "")
        locked = await db.conn.execute_fetchone("SELECT COUNT(*) AS n FROM bundle_templates WHERE builtin != 0")
        assert locked is not None and locked["n"] == 0
    finally:
        await db.close()


@pytest.mark.parametrize("kind", [KeyBundleKind.BASIC, KeyBundleKind.EXTENDED])
async def test_an_untouched_template_serves_the_old_order_with_a_relay_taken_out(
    estate: _TplEstate, kind: KeyBundleKind  # noqa: F811
) -> None:
    """A relay with issued keys that left «в подписках»: the old rule keeps it in its place, a
    template's own list puts it last. An untouched seeded template follows the old rule."""
    for name in ("ru1", "ru2"):
        await estate.add_relay(name, in_subscriptions=True)
    bundle = await estate.create(kind)
    await estate.set_policy("ru1", subs="kept")
    assert await estate.served(bundle) == render_links(await estate.view(bundle.id), estate.settings)
    hosts = [urlsplit(link).hostname for link in await estate.served(bundle)]
    assert hosts.index("relay1.example.net") < hosts.index("relay2.example.net")


# ── changing the seeded two ──────────────────────────────────────────────────


async def test_a_seeded_template_is_edited_like_any_other(estate: _TplEstate) -> None:  # noqa: F811
    basic = await estate.builtin("basic")
    bundle = await estate.create(KeyBundleKind.BASIC)
    before = await estate.served(bundle)

    # The name, the description, who sees it: nothing issued changes.
    await estate.svc.update(ADMIN, basic.id, name="Домашняя", visibility="admins", description="Для дома")
    assert await estate.served(bundle) == before
    # The order and a name of its own: asked first, seen at the next fetch.
    members = [replace(HY2, name="Быстрый"), TCP, *basic.members[2:]]
    with pytest.raises(NeedsConfirmation):
        await estate.svc.update(ADMIN, basic.id, members=members)
    saved = await estate.svc.update(ADMIN, basic.id, members=members, confirmed=True)
    assert template_title(saved) == "Домашняя" and saved.factory is None
    names = _names(await estate.served(bundle))
    assert names[0] == "Быстрый" and names[1] == _names(before)[0]
    # A member removed goes only with «применить».
    await estate.svc.update(ADMIN, basic.id, members=[TCP], confirmed=True)
    assert len(await estate.served(bundle)) == 2
    report = await estate.svc.apply(ADMIN, basic.id)
    assert [r.outcome for r in report.results] == [ReconcileOutcome.APPLIED]
    assert await estate.members(bundle.id) == ["xray_tcp"]


async def test_the_factory_look_comes_back(estate: _TplEstate) -> None:  # noqa: F811
    basic = await estate.builtin("basic")
    bundle = await estate.create(KeyBundleKind.BASIC)
    before = await estate.served(bundle)
    await estate.svc.update(ADMIN, basic.id, name="Домашняя", kind="extended", description="Для дома", visibility="admins",
                            members=[replace(HY2, name="Быстрый"), TCP], confirmed=True)
    row = await estate.svc.template(ADMIN, basic.id)
    assert f"tpl:rst:{basic.id}" in _callbacks(template_card_keyboard(row))

    restored = await estate.svc.restore(ADMIN, basic.id)
    assert (restored.name, restored.kind, restored.members) == ("basic", "basic", FACTORY_MEMBERS["basic"])
    assert (restored.description, restored.visibility) == ("Для дома", "admins"), "not a part of the look"
    assert await estate.served(bundle) == before
    row = await estate.svc.template(ADMIN, basic.id)
    assert f"tpl:rst:{basic.id}" not in _callbacks(template_card_keyboard(row)), "nothing to restore"
    # Its name taken by another template in the meantime: everything else comes back.
    await estate.svc.update(ADMIN, basic.id, name="Домашняя")
    await estate.make("extended", name="Базовая")
    assert (await estate.svc.restore(ADMIN, basic.id)).name == "Домашняя"
    with pytest.raises(InvalidOperation) as other:
        await estate.svc.restore(ADMIN, (await estate.make("extended", name="Моя")).id)
    assert other.value.key == "tpl_err_not_factory"


async def test_a_name_shown_in_any_language_is_taken(estate: _TplEstate) -> None:  # noqa: F811
    own = await estate.make("basic", name="Своя")
    for name in ("Базовая", "basic", "BASIC", "расширенная", "Extended", "СВОЯ "):
        if name == "СВОЯ ":
            own = await estate.make("basic")
        with pytest.raises(TemplateError) as taken:
            await estate.svc.update(ADMIN, own.id, name=name)
        assert taken.value.key == "tpl_err_tname_taken"


# ── a new one ────────────────────────────────────────────────────────────────


async def test_a_new_template_starts_from_the_code_even_with_the_seeded_ones_gone(estate: _TplEstate) -> None:  # noqa: F811
    own = await estate.make("basic", name="Своя", members=[TCP])
    await estate.svc.set_default(ADMIN, own.id)
    for slug in ("basic", "extended"):
        await estate.svc.delete(ADMIN, (await estate.builtin(slug)).id)
    for base in ("basic", "extended"):
        made = await estate.svc.create_from(ADMIN, base)
        assert (made.kind, made.members, made.slug, made.visibility) == (base, FACTORY_MEMBERS[base], None, "admins")
    names = [row.template.name for row in await estate.svc.templates(ADMIN)]
    assert names == ["Своя", "Новый шаблон", "Новый шаблон 2"]
    with pytest.raises(InvalidOperation):
        await estate.svc.create_from(ADMIN, "other")


async def test_an_empty_template_reaches_nobody_until_it_has_a_key(estate: _TplEstate) -> None:  # noqa: F811
    empty = await estate.svc.create_from(ADMIN, "empty")
    await estate.svc.update(ADMIN, empty.id, visibility="approved")
    assert empty.id not in [tpl.id for tpl in await estate.svc.offered(OWNER)]
    with pytest.raises(InvalidOperation) as refused:
        await estate.svc.set_default(ADMIN, empty.id)
    assert refused.value.key == "tpl_err_empty"
    basic = await estate.builtin("basic")
    with pytest.raises(InvalidOperation) as refused:
        await estate.svc.plan_apply(ADMIN, basic.id, target_id=empty.id)
    assert refused.value.key == "tpl_err_empty"

    await estate.svc.update(ADMIN, empty.id, members=[TCP])
    assert empty.id in [tpl.id for tpl in await estate.svc.offered(OWNER)]
    bundle = await estate.create_from(await estate.svc.repo.get(empty.id))  # type: ignore[arg-type]
    assert await estate.members(bundle.id) == ["xray_tcp"]
    for used in (empty, await estate.builtin("extended")):  # one with a subscription, the default
        with pytest.raises(TemplateError) as refused_empty:
            await estate.svc.update(ADMIN, used.id, members=[], confirmed=True)
        assert refused_empty.value.key == "tpl_err_no_members"


# ── delete ───────────────────────────────────────────────────────────────────


async def _allow(*_args: object, **_kwargs: object) -> bool:
    return True


class _Sent(SimpleNamespace):
    """A message the admin typed, and what the bot answered to it."""

    def __init__(self, text: str, entities: list[Any] | None = None) -> None:
        super().__init__(text=text, entities=entities, from_user=SimpleNamespace(id=ADMIN),
                         chat=SimpleNamespace(id=ADMIN, type="private"), sent=[])

    async def answer(self, text: str, reply_markup: Any = None, **_kwargs: object) -> None:
        self.sent.append((text, reply_markup))


class _State:
    def __init__(self) -> None:
        self.data: dict[str, Any] = {}
        self.state: Any = None

    async def get_data(self) -> dict[str, Any]:
        return dict(self.data)

    async def update_data(self, **values: Any) -> None:
        self.data.update(values)

    async def get_state(self) -> Any:
        return self.state

    async def set_state(self, state: Any) -> None:
        self.state = getattr(state, "state", state)


@pytest.fixture
def services(estate: _TplEstate, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: F811
    monkeypatch.setattr(panel, "ensure_private_callback", _allow)
    monkeypatch.setattr(panel, "ensure_private_message", _allow)

    async def full(_services: object) -> object:
        return FULL_AVAILABILITY

    monkeypatch.setattr("bot.bundle_choice.current_availability", full)
    return SimpleNamespace(users=_Users(), key_templates=estate.svc, settings=estate.settings, relays=estate.relays,
                           key_bundles=estate.service, tracked_ops=TrackedOps(estate.db))


async def _press(handler: Any, data: str, services: Any, state: Any = None) -> _Callback:
    callback = _Callback(data)
    if state is None:
        await handler(callback, services)
    else:
        await handler(callback, services=services, state=state)
    return callback


async def test_deleting_a_template_in_use_moves_its_subscriptions_first(estate: _TplEstate, services: Any) -> None:  # noqa: F811
    template = await estate.make("extended", name="Старый")
    first, second = await estate.create_from(template), await estate.create_from(template)
    basic = await estate.builtin("basic")

    ask = await _press(panel.tpl_delete_ask, f"tpl:del:{template.id}", services)
    text, markup = ask.message.edits[-1]
    assert t("tpl_delete_move_ask", name="Старый", count=2) == text
    assert f"tpl:dmp:{template.id}:{basic.id}" in _callbacks(markup)
    # A replayed «Да, удалить» of an unused template comes back to the same step.
    replay = await _press(panel.tpl_delete, f"tpl:delok:{template.id}", services)
    assert replay.message.edits[-1][0] == text and await estate.templates.get(template.id) is not None

    plan = await _press(panel.tpl_move_plan, f"tpl:dmp:{template.id}:{basic.id}", services)
    text, markup = plan.message.edits[-1]
    assert t("tpl_delete_title", name="Старый", target="Базовая") in text and t("aio_lost_title") in text
    assert f"tpl:dmr:{template.id}:{basic.id}" in _callbacks(markup)

    # One subscription cannot move: the template stays, and the repeat finishes both.
    estate.http.fail_remove_on = estate.http.remove_calls + 1
    run = await _press(panel.tpl_apply_run, f"tpl:dmr:{template.id}:{basic.id}", services)
    assert admin_bundles.runner.task is not None
    await admin_bundles.runner.task
    assert t("tpl_not_deleted") in run.message.edits[-1][0]
    assert (await estate.bundle(second.id)).template_id == basic.id
    run = await _press(panel.tpl_apply_run, f"tpl:dmr:{template.id}:{basic.id}", services)
    await admin_bundles.runner.task
    text, markup = run.message.edits[-1]
    assert t("tpl_deleted_after_move") in text and _callbacks(markup) == ["tpl:menu"]
    assert await estate.templates.get(template.id) is None
    assert [(await estate.bundle(b.id)).template_id for b in (first, second)] == [basic.id] * 2
    assert [item["details"]["moved_to"] for item in estate.audit.items  # type: ignore[index]
            if item["action"] == "key_template_deleted"] == [basic.id]
    assert await services.tracked_ops.all() == []


async def test_the_default_gives_the_mark_away_and_the_last_one_stays(estate: _TplEstate, services: Any) -> None:  # noqa: F811
    basic, extended = await estate.builtin("basic"), await estate.builtin("extended")
    ask = await _press(panel.tpl_delete_ask, f"tpl:del:{extended.id}", services)
    text, markup = ask.message.edits[-1]
    assert text == t("tpl_delete_default_ask", name="Расширенная")
    assert f"tpl:dd:{extended.id}:{basic.id}" in _callbacks(markup)
    with pytest.raises(InvalidOperation) as refused:
        await estate.svc.delete(ADMIN, extended.id)
    assert refused.value.key == "tpl_err_default"

    picked = await _press(panel.tpl_delete_default, f"tpl:dd:{extended.id}:{basic.id}", services)
    assert (await estate.builtin("basic")).is_default
    assert picked.message.edits[-1][0] == t("tpl_delete_ask", name="Расширенная"), "no subscriptions: the confirmation"
    await _press(panel.tpl_delete, f"tpl:delok:{extended.id}", services)
    assert [row.template.id for row in await estate.svc.templates(ADMIN)] == [basic.id]
    # The last one: refused by the screen and by the service.
    last = await _press(panel.tpl_delete_ask, f"tpl:del:{basic.id}", services)
    assert last.answers[-1] == (t("tpl_err_last"), True)
    with pytest.raises(InvalidOperation) as refused:
        await estate.svc.delete(ADMIN, basic.id)
    assert refused.value.key == "tpl_err_last"


async def test_a_bulk_run_goes_on_after_a_restart_in_its_message(estate: _TplEstate, services: Any) -> None:  # noqa: F811
    template = await estate.make("extended", name="Старый")
    bundles = [await estate.create_from(template) for _ in range(3)]
    basic = await estate.builtin("basic")
    original = estate.service.reconcile_composition

    async def stopping(bundle_id: int, **kwargs: Any) -> Any:
        admin_bundles.runner._stop = True  # the bot is told to stop while the first one moves
        return await original(bundle_id, **kwargs)

    estate.service.reconcile_composition = stopping  # type: ignore[method-assign]
    run = await _press(panel.tpl_apply_run, f"tpl:dmr:{template.id}:{basic.id}", services)
    assert admin_bundles.runner.task is not None
    await admin_bundles.runner.task
    assert t("aio_report_paused", remaining=2) in run.message.edits[-1][0]
    [op] = await services.tracked_ops.all()
    assert (op.initiator, op.chat_id, op.message_id) == (ADMIN, ADMIN, 1)
    assert dict(op.data) == {"what": "apply", "template": template.id, "target": basic.id, "delete": True}

    # The next process: the stored run is handed to the resumer and finishes the rest.
    estate.service.reconcile_composition = original  # type: ignore[method-assign]
    edits: list[tuple[int, str]] = []

    class _Bot:
        async def edit_message_text(self, text: str, *, chat_id: int, message_id: int, reply_markup: Any = None) -> None:
            edits.append((message_id, text))

    services.tracked_ops = TrackedOps(estate.db)
    panel.install_bulk_resumer(_Bot(), services)
    assert await services.tracked_ops.resume_on_startup() == 1
    for task in list(services.tracked_ops._tasks):
        await task
    await admin_bundles.runner.task
    assert {message_id for message_id, _ in edits} == {1}
    assert t("aio_report_header", title=t("tpl_delete_title", name="Старый", target="Базовая"), total=2, applied=2,
             created=0, deleted=6, noop=0, skipped=0, failed=0) in edits[-1][1]
    assert t("tpl_deleted_after_move") in edits[-1][1]
    assert [(await estate.bundle(b.id)).template_id for b in bundles] == [basic.id] * 3
    assert await services.tracked_ops.all() == []


async def test_a_run_stored_by_someone_without_the_right_any_more_does_nothing(estate: _TplEstate, services: Any) -> None:  # noqa: F811
    from services.tracked_ops import TrackedOp

    bundle = await estate.create(KeyBundleKind.EXTENDED)
    basic, extended = await estate.builtin("basic"), await estate.builtin("extended")
    sent: list[str] = []

    class _Bot:
        async def send_message(self, chat_id: int, text: str, reply_markup: Any = None) -> Any:
            sent.append(text)
            return SimpleNamespace(message_id=9)

    op = TrackedOp(kind=admin_bundles.BULK_OP, target=admin_bundles.BULK_TARGET, started_at=int(time.time()),
                   initiator=OWNER, data={"what": "apply", "template": extended.id, "target": basic.id, "delete": False})
    await services.tracked_ops.put(op)
    await panel.resume_bulk_run(_Bot(), services, op)
    assert (await estate.bundle(bundle.id)).template_id == extended.id
    assert sent and await services.tracked_ops.all() == []


async def test_a_sync_goes_on_after_a_restart_too(estate: _TplEstate, services: Any) -> None:  # noqa: F811
    from services.tracked_ops import TrackedOp

    bundle = await estate.create(KeyBundleKind.EXTENDED)
    await estate.svc.update(ADMIN, (await estate.builtin("extended")).id, members=(TCP, HY2), confirmed=True)
    edits: list[str] = []

    class _Bot:
        async def edit_message_text(self, text: str, *, chat_id: int, message_id: int, reply_markup: Any = None) -> None:
            edits.append(text)

    op = TrackedOp(kind=admin_bundles.BULK_OP, target=admin_bundles.BULK_TARGET, started_at=int(time.time()),
                   initiator=ADMIN, chat_id=ADMIN, message_id=1, data={"what": "sync"})
    await services.tracked_ops.put(op)
    await panel.resume_bulk_run(_Bot(), services, op)
    assert admin_bundles.runner.task is not None
    await admin_bundles.runner.task
    assert t("aio_mode_top") in edits[-1]
    assert len(await estate.children(bundle.id)) == 2
    assert await services.tracked_ops.all() == []


def test_the_app_checks_the_screen_and_continues_the_runs() -> None:
    """The hooks are set in bot/app.py only: without them the limit is not checked, a run is lost."""
    import ast

    tree = ast.parse((Path(__file__).resolve().parents[1] / "bot" / "app.py").read_text(encoding="utf-8"))
    assert any(isinstance(node, ast.Assign) and ast.unparse(node) ==
               "key_template_service.choice_length = partial(longest_screen, services)" for node in ast.walk(tree))
    assert any(isinstance(node, ast.Call) and ast.unparse(node) ==
               "admin_key_templates.install_bulk_resumer(bot, services)" for node in ast.walk(tree))


# ── the description: marks, placeholder, limits ──────────────────────────────


def _entity(kind: str, text: str, part: str, url: str | None = None) -> Any:
    offset = len(text[: text.index(part)].encode("utf-16-le")) // 2
    return SimpleNamespace(type=kind, offset=offset, length=len(part.encode("utf-16-le")) // 2, url=url)


def test_telegram_formatting_is_kept_and_html_is_only_text() -> None:
    text = "🇫🇮 Быстрый\nсайт: тут & <b>там</b> мимо"
    stored = from_message(text, [
        _entity("bold", text, "Быстрый"), _entity("text_link", text, "тут", "https://example.com/a?x=1&y=(2)"),
        _entity("italic", text, "тут"), _entity("spoiler", text, "мимо"),
    ])
    assert stored == "🇫🇮 **Быстрый**\nсайт: [__тут__](https://example.com/a?x=1&y=%282%29) & <b>там</b> мимо"
    html = to_html(clean_description(stored))
    assert html == ('🇫🇮 <b>Быстрый</b>\nсайт: <a href="https://example.com/a?x=1&amp;y=%282%29"><i>тут</i></a> &amp; '
                    "&lt;b&gt;там&lt;/b&gt; мимо")
    # Sent back as it was given out, with no entity at all: the same description.
    assert from_message(stored, None) == stored
    # A mark without its pair, an escaped one and a link to something else are characters.
    assert to_html("2 ** 3 \\**x** [a](javascript:alert) [b](file:///x)") == \
        "2 <b> 3 **x</b> [a](javascript:alert) [b](file:///x)"
    assert to_html("a ** b") == "a ** b" and to_html("**a __b** c__") == "<b>a </b><b><i>b</i></b><i> c</i>"


@pytest.mark.parametrize(("text", "key"), [
    pytest.param("Есть {protocols} и {server}", "tpl_err_desc_placeholder", id="placeholder"),
    pytest.param("я" * 501, "tpl_err_desc", id="too_long"),
    pytest.param("a\x07b", "tpl_err_desc_control", id="control"),
])
def test_a_bad_description_is_refused_with_its_reason(text: str, key: str) -> None:
    with pytest.raises(TemplateError) as exc:
        clean_description(text)
    assert exc.value.key == key and t(key, **exc.value.params) != key


def test_the_limit_counts_what_is_seen() -> None:
    text = "**" + "я" * 480 + "** [сайт](https://example.com/" + "a" * 100 + ")"
    assert clean_description(text) == text and len(plain(text)) == 485


# ── the choice screen ────────────────────────────────────────────────────────


def _relays(*names: str, **changes: Any) -> RelaySnapshot:
    return relay_snapshot(*(make_relay(i, name, label=name, **changes) for i, name in enumerate(names, 1)))


def test_the_admins_description_of_a_seeded_template_is_shown_in_the_readers_language() -> None:
    basic = _seeded("basic", description="**Для дома**: {protocols}")
    text = choice_text([basic, _seeded("extended")], FULL_AVAILABILITY)
    assert "<b>Базовая</b>\n<b>Для дома</b>: VLESS (TCP), Hysteria2" in text
    with use_locale("en"):
        text = choice_text([basic, _seeded("extended")], FULL_AVAILABILITY)
        assert "Для дома" not in text and "<b>Basic</b>\n" in text
        assert "the two main protocols" in text, "no English one: the automatic text in English"
        text = choice_text([replace(basic, description_en="For <home>")], FULL_AVAILABILITY)
        assert "For &lt;home&gt;" in text


def test_one_note_when_every_template_goes_through_the_same_relays() -> None:
    relays = _relays("ru1", "he2")
    text = choice_text([_seeded("basic"), _seeded("extended")], FULL_AVAILABILITY, relays)
    assert text.endswith(t("bundle_kind_relay_note", relays="ru1, he2"))
    assert "↳" not in text


def test_a_line_per_template_when_the_relays_differ() -> None:
    relays = _relays("ru1", "he2")
    own = replace(_seeded("basic"), id=3, slug=None, name="Через Россию", description="Моё описание",
                  members=(TCP, HY2, TemplateMember("xray_tcp", "relay:ru1")))
    direct = replace(own, id=4, name="Прямая", members=(TCP, HY2))
    text = choice_text([_seeded("extended"), own, direct], FULL_AVAILABILITY, relays)
    assert t("bundle_kind_relay_note", relays="ru1, he2") not in text
    blocks = text.split("\n\n")
    assert blocks[1].endswith(t("bundle_tpl_relays_every", relays="ru1, he2"))
    # Not every key has its copy there: the relay is named, «каждый» is not promised.
    assert blocks[2] == f"<b>Через Россию</b>\nМоё описание\n{t('bundle_tpl_relays_some', relays='ru1')}"
    assert blocks[3] == "<b>Прямая</b>\nМоё описание", "no relay: nothing about relays"


def test_a_part_of_the_keys_through_relays_is_said_so_once_when_it_is_everywhere() -> None:
    part = replace(_seeded("basic"), id=3, slug=None, name="A", members=(TCP, HY2, TemplateMember("hysteria2", ROUTE_RELAYS)))
    text = choice_text([part, replace(part, id=4, name="B")], FULL_AVAILABILITY, _relays("ru1"))
    assert text.endswith(t("bundle_kind_relay_note_some", relays="ru1")) and "↳" not in text


def test_a_relay_hidden_from_basic_is_not_promised_there() -> None:
    relays = relay_snapshot(
        make_relay(1, "ru1", label="ru1"), make_relay(2, "he2", label="he2", hidden={1}),
        make_relay(3, "he3", in_subscriptions=False),
    )
    basic, extended = _seeded("basic"), _seeded("extended")
    assert relay_ways(basic, FULL_AVAILABILITY, relays) == RelayWays(("ru1",), True)
    assert relay_ways(extended, FULL_AVAILABILITY, relays) == RelayWays(("ru1", "he2"), True)
    text = choice_text([basic, extended], FULL_AVAILABILITY, relays)
    assert t("bundle_tpl_relays_every", relays="ru1") in text and t("bundle_tpl_relays_every", relays="ru1, he2") in text
    # main hidden from basic: only copies are left, nothing is «ещё и» through a relay.
    main_hidden = relays.with_policy(None, ServerPolicy(hidden=frozenset({1})))
    assert relay_ways(basic, FULL_AVAILABILITY, main_hidden) == RelayWays(("ru1",), False)
    # Everything hidden: such a subscription is served whole, and so it is described.
    hidden = relay_snapshot(make_relay(1, "ru1", label="ru1", hidden={1}), main=ServerPolicy(hidden=frozenset({1})))
    assert relay_ways(basic, FULL_AVAILABILITY, hidden) == RelayWays(("ru1",), True)
    assert choice_text([basic, extended], FULL_AVAILABILITY, EMPTY_RELAYS).count("relay") == 0


def test_the_screen_always_fits_one_message() -> None:
    many = [replace(_seeded("basic"), id=i, slug=None, name=f"Шаблон {i}", description="я" * 500) for i in range(1, 12)]
    assert choice_length(many, FULL_AVAILABILITY) > SCREEN_MAX
    text = choice_text(many, FULL_AVAILABILITY)
    assert message_length(text) <= SCREEN_MAX and "<b>Шаблон 11</b>" in text and "яя" not in text


def test_the_buttons_order_is_the_default_first_except_for_the_untouched_two() -> None:
    basic, extended = _seeded("basic"), _seeded("extended", is_default=True)
    own = replace(basic, id=3, slug=None, name="Своя")
    assert [tpl.id for tpl in offered_now([basic, extended], FULL_AVAILABILITY)] == [1, 2]
    assert [tpl.id for tpl in offered_now([basic, extended, own], FULL_AVAILABILITY)] == [2, 1, 3]


# ── the description, screen by screen ────────────────────────────────────────


async def test_the_description_is_previewed_as_the_user_sees_it_then_saved(estate: _TplEstate, services: Any) -> None:  # noqa: F811
    basic = await estate.builtin("basic")
    state = _State()
    ask = await _press(panel.tpl_description, f"tpl:ed:{basic.id}:d", services, state)
    assert {f"tpl:dl:{basic.id}:ru", f"tpl:dl:{basic.id}:en"} <= set(_callbacks(ask.message.edits[-1][1]))
    await _press(panel.tpl_description_ask, f"tpl:dl:{basic.id}:ru", services, state)
    assert state.state == panel.KeyTemplateStates.description.state

    bad = _Sent("Протоколы: {all}")
    await panel.tpl_desc_input(bad, state, services)  # type: ignore[arg-type]
    assert "{all}" in bad.sent[0][0] and "{protocols}" in bad.sent[0][0]
    assert (await estate.builtin("basic")).description == ""

    text = "Для дома 🏠\n{protocols} <i>x</i>"
    good = _Sent(text, [_entity("bold", text, "дома")])
    await panel.tpl_desc_input(good, state, services)  # type: ignore[arg-type]
    (screen, _), (question, markup) = good.sent
    assert t("bundle_kind_prompt") in screen and "<b>Расширенная</b>" in screen
    assert "Для <b>дома</b> 🏠\nVLESS (TCP), Hysteria2 &lt;i&gt;x&lt;/i&gt;" in screen
    assert question == t("tpl_desc_confirm")
    assert (await estate.builtin("basic")).description == "", "nothing is saved before the yes"

    keys_before = await estate.create(KeyBundleKind.BASIC)
    served = await estate.served(keys_before)
    assert f"tpl:ds:{basic.id}" in _callbacks(markup)
    await _press(panel.tpl_description_save, f"tpl:ds:{basic.id}", services, state)
    saved = await estate.builtin("basic")
    assert (saved.description, saved.description_en) == ("Для **дома** 🏠\n{protocols} <i>x</i>", "")
    assert state.state is None and await estate.served(keys_before) == served
    logged = [item for item in estate.audit.items if item["action"] == "key_template_updated"]
    assert logged[-1]["details"]["changed"] == ["description"]  # type: ignore[index]
    # The same «Сохранить» again: nothing waits any more.
    again = await _press(panel.tpl_description_save, f"tpl:ds:{basic.id}", services, state)
    assert again.answers[-1] == (t("tpl_nothing_pending"), True)

    card = (await estate.svc.template(ADMIN, basic.id))
    assert "Для дома 🏠" in panel.card_text(card, [])
    await _press(panel.tpl_description_auto, f"tpl:da:{basic.id}:ru", services, state)
    assert (await estate.builtin("basic")).description == ""


async def test_a_screen_that_would_not_fit_is_refused_at_save(estate: _TplEstate, services: Any) -> None:  # noqa: F811
    from functools import partial

    from bot.bundle_choice import longest_screen

    estate.svc.choice_length = partial(longest_screen, services)
    made = [await estate.make("basic", name=f"Шаблон {i}", description="я" * 500) for i in range(7)]
    await estate.svc.update(ADMIN, made[0].id, description_en="z")
    with pytest.raises(TemplateError) as refused:
        await estate.make("basic", name="Лишний", description="я" * 500)
    assert refused.value.key == "tpl_err_screen" and refused.value.params["max"] == SCREEN_MAX
    # Too long already (a limit that came later): shorter is saved, longer is not.
    await estate.db.conn.execute("UPDATE bundle_templates SET description = ?", ("я" * 700,))
    await estate.db.commit()
    await estate.svc.update(ADMIN, made[0].id, description="короче")
    with pytest.raises(TemplateError):
        await estate.svc.update(ADMIN, made[0].id, description="я" * 499)


async def test_an_old_description_that_breaks_todays_rules_does_not_block_other_changes(estate: _TplEstate) -> None:  # noqa: F811
    own = await estate.make("basic", name="Своя")
    await estate.db.conn.execute("UPDATE bundle_templates SET description = 'для {всех}' WHERE id = ?", (own.id,))
    await estate.db.commit()
    assert (await estate.svc.update(ADMIN, own.id, visibility="admins")).description == "для {всех}"
    assert (await estate.svc.copy(ADMIN, own.id)).description == "для {всех}"
    assert "для {всех}" in choice_text([replace(own, description="для {всех}")], FULL_AVAILABILITY)


async def test_only_a_superadmin_reaches_the_new_actions(estate: _TplEstate, services: Any) -> None:  # noqa: F811
    basic = await estate.builtin("basic")
    svc = estate.svc
    for refused in (
        svc.create_from(OWNER, "basic"), svc.restore(OWNER, basic.id), svc.with_description(OWNER, basic.id, "ru", "x"),
        svc.set_description(OWNER, basic.id, "ru", "x"), svc.gone(OWNER, basic.id),
        svc.apply(OWNER, basic.id, target_id=(await estate.builtin("extended")).id, delete=True),
    ):
        with pytest.raises(AccessDenied):
            await refused
    for handler, data in ((panel.tpl_new_from, "tpl:newb:empty"), (panel.tpl_restore, f"tpl:rstok:{basic.id}"),
                          (panel.tpl_delete_default, f"tpl:dd:{basic.id}:2"), (panel.tpl_description, f"tpl:ed:{basic.id}:d")):
        callback = _Callback(data, user_id=OWNER)
        await handler(callback, services)
        assert callback.answers[-1][1] is True and callback.message.edits == []


# ── the user's old buttons ───────────────────────────────────────────────────


async def test_an_old_kind_button_follows_the_seeded_template_or_is_refused(
    estate: _TplEstate, services: Any, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    from bot.handlers import keys as handlers

    async def full(_services: object) -> object:
        return FULL_AVAILABILITY

    picked: list[Any] = []

    async def note(_callback: object, _state: object, kind: Any, template_id: int | None, name: str | None = None) -> None:
        picked.append((kind.value, template_id, name))

    async def errors(_callback: object, exc: Exception) -> None:
        picked.append(getattr(exc, "key", None) or repr(exc))

    monkeypatch.setattr(handlers, "ensure_private_callback", _allow)
    monkeypatch.setattr(handlers, "_ensure_can_enter_create", _allow)
    monkeypatch.setattr(handlers, "current_availability", full)
    monkeypatch.setattr(handlers, "_to_bundle_note", note)
    monkeypatch.setattr(handlers, "answer_callback_error", errors)
    basic = await estate.builtin("basic")
    await estate.svc.update(ADMIN, basic.id, name="Домашняя", kind="extended")

    await handlers.create_key_bundle_template(_Callback("keys:create:bundle:kind:basic", user_id=OWNER), None, services)  # type: ignore[arg-type]
    assert picked == [("extended", basic.id, "Домашняя")], "the template as it is now"
    await estate.svc.delete(ADMIN, basic.id)
    await handlers.create_key_bundle_template(_Callback("keys:create:bundle:kind:basic", user_id=OWNER), None, services)  # type: ignore[arg-type]
    assert picked[-1] == "tpl_not_offered"
