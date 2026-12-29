"""«🧭 Маршрутизация»: the service (services/routing_admin.py), its screens (bot/handlers/admin_routing.py)
and what a person is offered (bot/handlers/routing_rules.py), over a real database.

* nothing a button, a text or an import changes reaches a subscription before «💾 Сохранить»; a state
  changed meanwhile is never overwritten unseen; the save and every switch ask for the TOTP code;
* an import shows the rules in words and keeps every field;
* a person switches only their own subscription; the service checks the role, not the button.
"""

from __future__ import annotations

import json
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest
from test_key_bundle_reconcile import ADMIN, OWNER, _Users
from test_key_templates import _TplEstate, estate  # noqa: F401 (the fixture)
from test_relay_subscriptions import _callbacks
from test_template_editing import _State
from test_template_text_editor import _Bot, _Callback, _file, _typed

from adapters.clock import ClockProvider
from bot.availability import FULL_AVAILABILITY
from bot.bundles import bundle_config_text, bundle_detail_text
from bot.fsm.states import RoutingStates
from bot.handlers import admin_routing as panel
from bot.handlers import key_bundles, routing_rules
from bot.keyboards import routing as kb
from bot.keyboards.key_bundles import bundle_actions_keyboard
from bot.keyboards.keys import key_actions_keyboard
from bot.person_routing import key_rules_offered, person_routing
from i18n import t
from models.enums import KeyBundleKind, KeyBundleStatus, VpnKeyType
from repositories.routing_profiles import RoutingRepository
from services import routing_profiles as rp
from services.errors import AccessDenied, InvalidOperation, ServiceError
from services.key_bundle_views import KeyBundleViewService
from services.routing_admin import PersonRouting, RoutingService, StaleRouting
from services.vpn_keys import VpnKeyQueryService

STRANGER = OWNER + 1


async def _allow(*_args: object, **_kwargs: object) -> bool:
    return True


class _Limiter:
    def check(self, *_args: object) -> None:
        return None


class _Env:
    def __init__(self, estate: _TplEstate) -> None:  # noqa: F811
        self.estate = estate
        users: Any = _Users()
        self.repo = RoutingRepository(estate.db)
        self.views = KeyBundleViewService(bundles=estate.service.bundles, users=users, settings=estate.settings, audit=estate.audit)
        self.keys = VpnKeyQueryService(vpn_keys=estate.vpn_keys, users=users)
        self.svc = RoutingService(
            repo=self.repo, templates=estate.templates, bundles=estate.service.bundles, users=users, audit=estate.audit,
            clock=ClockProvider(), bundle_for=self.views.get_for_actor, key_for=self.keys.get_for_actor,
            in_bundle=estate.vpn_keys.is_bundle_member)
        self.services = SimpleNamespace(users=users, routing=self.svc, key_templates=estate.svc, settings=estate.settings,
                                        relays=estate.relays, key_bundle_views=self.views, vpn_keys=self.keys)

    async def saved(self, profile_id: int = 1) -> dict[str, Any]:
        profile = await self.repo.get(profile_id)
        assert profile is not None
        return dict(profile.data)


@pytest.fixture
def env(estate: _TplEstate, monkeypatch: pytest.MonkeyPatch) -> _Env:  # noqa: F811
    for module in (panel, routing_rules, key_bundles):
        monkeypatch.setattr(module, "ensure_private_callback", _allow)
    monkeypatch.setattr(panel, "ensure_private_message", _allow)
    return _Env(estate)


async def _press(env: _Env, handler: Any, data: str, state: Any = None, user_id: int = ADMIN) -> _Callback:
    callback = _Callback(data, user_id)
    if state is None and handler in (panel.routing_profile_plan, panel.template_routing):
        await handler(callback, env.services)
    else:
        await handler(callback, state=state or _State(), services=env.services)
    return callback


async def _type(env: _Env, handler: Any, text: str, state: _State) -> list[tuple[str, Any]]:
    message = _typed(text)
    message.from_user = SimpleNamespace(id=ADMIN)
    if handler in (panel.routing_text, panel.routing_import, panel.routing_v2_own):
        await handler(message, state, env.services, _Bot())
    else:
        await handler(message, state, env.services)
    return message.sent


# ── the switch ───────────────────────────────────────────────────────────────


async def test_the_rules_are_off_until_the_plan_is_confirmed(env: _Env) -> None:
    menu = await _press(env, panel.routing_menu, "rt:menu")
    text, markup = menu.message.edits[-1]
    assert t("rt_menu_off") in text and "RU без VPN" in text
    assert _callbacks(markup) == ["rt:on", "rt:p:1", "rt:new", "geo:menu", "rt:v2:1", "admin:aio"]
    plan = await _press(env, panel.routing_switch_plan, "rt:on")
    assert "настоящий IP" in plan.message.edits[-1][0] and "заменит тот" in plan.message.edits[-1][0]
    assert _callbacks(plan.message.edits[-1][1]) == ["rt:okon", "rt:menu"]
    assert not (await env.repo.settings()).on

    done = await _press(env, panel.routing_switch, "rt:okon")
    settings = await env.repo.settings()
    assert settings.on and settings.default == 1 and settings.started_at > 0
    assert _callbacks(done.message.edits[-1][1])[0] == "rt:off"
    await _press(env, panel.routing_switch, "rt:okon")
    assert await env.repo.settings() == settings, "pressed twice"
    plan = await _press(env, panel.routing_switch_plan, "rt:off")
    assert "сам" in plan.message.edits[-1][0]
    await _press(env, panel.routing_switch, "rt:okoff")
    off = await env.repo.settings()
    assert not off.on and off.stopped_at >= off.started_at and off.default == 1
    for verb, value in (("rt:v2ok:1", True), ("rt:v2ok:0", False)):
        await _press(env, panel.routing_switch, verb)
        assert (await env.repo.settings()).v2raytun is value


async def test_every_write_checks_the_role_itself(env: _Env) -> None:
    svc = env.svc
    for call in (svc.overview(OWNER), svc.profile(OWNER, 1), svc.draft(OWNER, 1, rp.STARTER), svc.draft_text(OWNER, 1, "", {}),
                 svc.save(OWNER, 1, rp.STARTER, expected=""), svc.delete(OWNER, 1), svc.set_default(OWNER, 1),
                 svc.save_export(OWNER, 1, None), svc.switch(OWNER, True), svc.switch_v2raytun(OWNER, True), svc.choose(OWNER, 1, None)):
        with pytest.raises(AccessDenied):
            await call
    assert not (await env.repo.settings()).on and await env.saved() == rp.STARTER


async def test_what_reaches_the_apps_asks_for_the_code(env: _Env, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []

    async def refuse(_callback: Any, _state: Any, _services: Any, *, action: str, keep_dialog: bool = False) -> bool:
        assert keep_dialog, "the unsaved changes come back after the code"
        asked.append(action)
        return False

    monkeypatch.setattr(panel, "require_totp", refuse)
    state = _State()
    await _press(env, panel.routing_set, "rt:s:1:fakedns:1", state)
    for handler, data in ((panel.routing_save, "rt:ok:1"), (panel.routing_switch, "rt:okon"), (panel.routing_switch, "rt:v2ok:1"),
                          (panel.routing_profile_run, "rt:delok:1"), (panel.routing_profile_run, "rt:dfok:1"),
                          (panel.template_routing_set, "tpl:rts:1:none"), (panel.routing_v2_ask, "rt:ve:1")):
        await _press(env, handler, data, state)
    assert asked == ["routing"] * 7
    assert await env.saved() == rp.STARTER and not (await env.repo.settings()).on


# ── a profile ────────────────────────────────────────────────────────────────


async def test_buttons_change_an_unsaved_copy_and_one_button_saves_it(env: _Env) -> None:
    state = _State()
    card = await _press(env, panel.routing_profile, "rt:p:1", state)
    text, markup = card.message.edits[-1]
    assert t("rt_cat_sites_ru") in text and t("rt_entry_domain", value="<code>2gis.com</code>") in text and t("rt_rest_proxy") in text
    assert "rt:sv:1" not in _callbacks(markup) and "rt:nm:0" not in _callbacks(markup)

    await _press(env, panel.routing_set, "rt:s:1:order:2", state)
    asked = await _press(env, panel.routing_add_ask, "rt:a:1:block", state)
    assert state.state == RoutingStates.entries.state and "example.com" in asked.message.edits[-1][0]
    (bad, _), = await _type(env, panel.routing_add, "ads.example.net\nчто это", state)
    assert t("tpl_doc_problems", count=2) in bad and state.state == RoutingStates.entries.state, "nothing goes in while one is wrong"
    (added, markup), = await _type(env, panel.routing_add, "ads.example.net, 192.0.2.0/24\nads.example.net", state)
    assert t("rt_added", count=2, way=t("rt_way_block")) in added and t("rt_card_unsaved") in added
    assert _callbacks(markup)[:2] == ["rt:sv:1", "rt:dr:1"]
    # A button of an older list removes the entry it names, or nothing.
    way = await _press(env, panel.routing_way, "rt:w:1:direct:0", state)
    remove = [data for data in _callbacks(way.message.edits[-1][1]) if data.startswith("rt:x:1:direct:")]
    assert len(remove) == 6
    await _press(env, panel.routing_remove, remove[4], state)  # geoip:ru
    stale = await _press(env, panel.routing_remove, remove[4], state)
    assert stale.answers[-1] == (t("invalid_callback_btn"), True)
    assert await env.saved() == rp.STARTER, "nothing is saved yet"

    review = await _press(env, panel.routing_review, "rt:sv:1", state)
    text, markup = review.message.edits[-1]
    assert t("tpl_doc_diff_added", name="блокировать", new="<code>192.0.2.0/24</code>") in text and "geoip:ru" in text
    assert _callbacks(markup) == ["rt:ok:1", "rt:p:1"]
    await _press(env, panel.routing_save, "rt:ok:1", state)
    saved = await env.saved()
    assert int(saved.pop("LastUpdated")) > 1_700_000_000
    assert saved == {**rp.STARTER, "RouteOrder": "direct-block-proxy", "DirectIp": ["geoip:private"],
                     "BlockSites": ["domain:ads.example.net"], "BlockIp": ["192.0.2.0/24"]}
    assert state.state is None
    assert (await _press(env, panel.routing_save, "rt:ok:1", state)).answers[-1] == (t("tpl_nothing_pending"), True)


async def test_a_change_taken_back_leaves_nothing_to_save(env: _Env) -> None:
    state = _State()
    await _press(env, panel.routing_set, "rt:s:1:rest:1", state)
    back = await _press(env, panel.routing_set, "rt:s:1:rest:0", state)
    assert "rt:sv:1" not in _callbacks(back.message.edits[-1][1]) and state.state is None
    await _press(env, panel.routing_set, "rt:s:1:strategy:0", state)
    dropped = await _press(env, panel.routing_profile, "rt:dr:1", state)
    assert t("rt_card_unsaved") not in dropped.message.edits[-1][0]


async def test_a_dns_server_is_typed_in_one_line(env: _Env) -> None:
    state = _State()
    await _press(env, panel.routing_dns_ask, "rt:d:1:remote", state)
    for wrong in ("DoH", "DoH https://dns.example.net/q not-an-ip", "DoU DoH"):
        (answer, _), = await _type(env, panel.routing_dns, wrong, state)
        assert t("tpl_doc_problems", count=1) in answer
    (card, _), = await _type(env, panel.routing_dns, "doh https://dns.example.net/q 192.0.2.53", state)
    assert "DoH https://dns.example.net/q 192.0.2.53" in card
    await _press(env, panel.routing_dns_ask, "rt:d:1:remote", state)
    (card, _), = await _type(env, panel.routing_dns, "-", state)
    assert t("rt_dns_remote", value=t("rt_dns_own")) in card


async def test_a_state_changed_meanwhile_is_never_overwritten_unseen(env: _Env) -> None:
    state = _State()
    await _press(env, panel.routing_set, "rt:s:1:fakedns:1", state)
    await _press(env, panel.routing_review, "rt:sv:1", state)
    await env.svc.save(ADMIN, 1, {**rp.STARTER, "BlockSites": ["domain:x.example.net"]}, expected=rp.version(rp.STARTER))
    refused = await _press(env, panel.routing_save, "rt:ok:1", state)
    assert refused.answers[-1] == (t("tpl_doc_err_stale"), True)
    text = refused.message.edits[-1][0]
    assert text.startswith(t("tpl_doc_stale")) and "x.example.net" in text, "the difference with what there is now"
    assert (await env.saved())["FakeDNS"] == "true"
    await _press(env, panel.routing_save, "rt:ok:1", state)
    assert (await env.saved())["FakeDNS"] == "false" and (await env.saved())["BlockSites"] == []
    with pytest.raises(StaleRouting):
        await env.svc.save(ADMIN, 1, rp.STARTER, expected="other")


async def test_the_text_goes_out_and_comes_back(env: _Env) -> None:
    state = _State()
    asked = await _press(env, panel.routing_text_ask, "rt:tx:1", state)
    (name, text, _), = asked.message.files
    assert name == "routing-1.txt" and asked.message.sent[0][0].startswith("<pre>") and "версия: " in text
    (same, _), = await _type(env, panel.routing_text, text, state)
    assert t("tpl_doc_same") in same
    await _press(env, panel.routing_text_ask, "rt:tx:1", state)
    (answer, _), = await _type(env, panel.routing_text, text + "напрямую | ???\nмимо | example.com\n", state)
    assert t("tpl_doc_problems", count=2) in answer
    message, bot = _file(text.replace("fakedns: да", "fakedns: нет").encode("utf-16"))
    await panel.routing_text(message, state, env.services, bot)  # type: ignore[arg-type]
    assert t("rt_card_unsaved") in message.sent[-1][0]
    # Made from another state of the profile: said, and compared with the present one.
    await env.svc.save(ADMIN, 1, {**rp.STARTER, "BlockSites": ["domain:x.example.net"]}, expected=rp.version(rp.STARTER))
    await _press(env, panel.routing_text_ask, "rt:tx:1", _State())
    state.state = RoutingStates.document.state
    state.data["rt_input"] = {"id": 1, "back": "rt:p:1", "base": json.dumps(rp.STARTER)}
    (stale, _), = await _type(env, panel.routing_text, text.replace("fakedns: да", "fakedns: нет"), state)
    assert t("tpl_doc_stale") in stale


async def test_an_import_is_shown_in_words_and_keeps_every_field(env: _Env) -> None:
    data = {**rp.STARTER, "Name": "Чужой", "Extra": {"a": 1}, "BlockSites": ["geosite:category-ads-all"]}
    state = _State()
    await _press(env, panel.routing_import_ask, "rt:n:import", state)
    (answer, _), = await _type(env, panel.routing_import, "happ://routing/off", state)
    assert t("rt_err_link_off") in answer
    (card, markup), = await _type(env, panel.routing_import, rp.happ_value(data), state)
    for part in (t("rt_imported"), t("rt_card_new"), t("rt_cat_ads"), "Extra", "Чужой"):
        assert part in card
    assert "rt:nm:0" in _callbacks(markup) and len(await env.repo.list_all()) == 1
    await _press(env, panel.routing_review, "rt:sv:0", state)
    await _press(env, panel.routing_save, "rt:ok:0", state)
    saved = await env.saved(2)
    assert saved.pop("LastUpdated") and saved == data
    # The export is that very object, as a link and as a file.
    export = await _press(env, panel.routing_export, "rt:ex:2")
    assert json.loads(export.message.files[0][1]) == await env.saved(2)
    link = export.message.sent[0][0].rpartition("<code>")[2].removesuffix("</code>")
    assert rp.read_import(link) == await env.saved(2)
    # Into a profile that is there: everything but its name, which the apps know it by.
    await _press(env, panel.routing_import_ask, "rt:im:1", state)
    (card, _), = await _type(env, panel.routing_import, rp.happ_value(data), state)
    assert t("rt_imported_name", name="RU без VPN") in card
    await _press(env, panel.routing_save, "rt:ok:1", state)
    assert (await env.saved())["Name"] == "RU без VPN" and (await env.saved())["Extra"] == {"a": 1}


async def test_a_new_profile_has_a_name_of_its_own(env: _Env) -> None:
    state = _State()
    for source, name in (("rt:n:starter", "RU без VPN 2"), ("rt:cp:1", "RU без VPN 2"), ("rt:n:empty", t("rt_new_name"))):
        card = await _press(env, panel.routing_new_from, source, state)
        assert name in card.message.edits[-1][0]
    await _press(env, panel.routing_name_ask, "rt:nm:0", state)
    (card, markup), = await _type(env, panel.routing_name, "ru БЕЗ vpn", state)
    assert t("rt_err_name_taken", name="ru БЕЗ vpn") in card and "rt:sv:0" not in _callbacks(markup)
    await _press(env, panel.routing_name_ask, "rt:nm:0", state)
    await _type(env, panel.routing_name, "  Гости ", state)
    await _press(env, panel.routing_save, "rt:ok:0", state)
    assert [profile.name for profile in await env.repo.list_all()] == ["RU без VPN", "Гости"]
    await _press(env, panel.routing_new_from, "rt:n:starter", state)
    dropped = await _press(env, panel.routing_profile, "rt:dr:0", state)
    assert dropped.message.edits[-1][0].startswith(t("rt_menu_title"))
    gone = await _press(env, panel.routing_profile, "rt:p:0", state)
    assert gone.answers[-1] == (t("tpl_nothing_pending"), True)


async def test_the_default_profile_is_replaced_before_it_goes(env: _Env) -> None:
    second = await env.svc.save(ADMIN, 0, {"Name": "Второй", "DirectIp": ["geoip:private"]}, expected="")
    await env.svc.switch(ADMIN, True)
    template = await env.estate.builtin("basic")
    await env.svc.choose(ADMIN, template.id, second.id)
    with pytest.raises(InvalidOperation) as refused:
        await env.svc.delete(ADMIN, 1)
    assert refused.value.key == "rt_err_default"
    plan = await _press(env, panel.routing_profile_plan, f"rt:df:{second.id}")
    assert _callbacks(plan.message.edits[-1][1]) == [f"rt:dfok:{second.id}", f"rt:p:{second.id}"]
    await _press(env, panel.routing_profile_run, f"rt:dfok:{second.id}")
    assert (await env.repo.settings()).default == second.id
    await _press(env, panel.routing_profile_run, "rt:delok:1")
    assert [profile.id for profile in await env.repo.list_all()] == [second.id]
    await env.svc.switch(ADMIN, False)
    await env.svc.delete(ADMIN, second.id)
    assert (await env.estate.builtin("basic")).routing.profile == 0, "the template takes the default one"
    with pytest.raises(InvalidOperation) as refused:
        await env.svc.switch(ADMIN, True)
    assert refused.value.key == "rt_err_no_profiles"


async def test_v2raytun_takes_the_admins_own_export(env: _Env) -> None:
    export = rp.packed({"name": "mine", "rules": [{"outboundTag": "direct"}]})
    state = _State()
    await _press(env, panel.routing_v2_ask, "rt:ve:1", state)
    (answer, _), = await _type(env, panel.routing_v2_own, rp.happ_value(rp.STARTER).rpartition("/")[2], state)
    assert t("rt_err_not_v2raytun") in answer
    (card, _), = await _type(env, panel.routing_v2_own, export, state)
    assert t("rt_card_v2_own") in card
    assert (await env.svc.profile(ADMIN, 1)).profile.v2raytun == export
    await _press(env, panel.routing_profile_run, "rt:vd:1", state)
    assert (await env.svc.profile(ADMIN, 1)).profile.v2raytun == ""


# ── templates ────────────────────────────────────────────────────────────────


async def test_a_template_chooses_a_profile_or_none(env: _Env) -> None:
    await env.svc.switch(ADMIN, True)
    template = await env.estate.builtin("basic")
    screen = await _press(env, panel.template_routing, f"tpl:rt:{template.id}")
    assert _callbacks(screen.message.edits[-1][1]) == [f"tpl:rts:{template.id}:0", f"tpl:rts:{template.id}:1", f"tpl:rts:{template.id}:none",
                                                       f"tpl:t:{template.id}"]
    await _press(env, panel.template_routing_set, f"tpl:rts:{template.id}:none")
    routing = (await env.estate.builtin("basic")).routing
    assert routing.none and routing.stopped_at > 0
    await _press(env, panel.template_routing_set, f"tpl:rts:{template.id}:none")
    assert (await env.estate.builtin("basic")).routing == routing, "the moment it lost them stays"
    # A copy, and a subscription's own template, give what the original gave.
    assert (await env.estate.svc.copy(ADMIN, template.id)).routing == routing
    bundle = await env.estate.create(KeyBundleKind.BASIC)
    assert (await env.estate.svc.personal(ADMIN, bundle.id)).routing == routing
    overview = await env.svc.overview(ADMIN)
    assert (overview.served, overview.without) == (0, 1)
    await _press(env, panel.template_routing_set, f"tpl:rts:{template.id}:0")
    assert (await env.estate.builtin("basic")).routing == rp.DEFAULT_ROUTING
    gone = await _press(env, panel.template_routing_set, f"tpl:rts:{template.id}:99")
    assert gone.answers[-1] == (t("rt_err_missing"), True)


# ── a person ─────────────────────────────────────────────────────────────────


async def test_a_person_switches_the_rules_of_their_own_subscription(env: _Env) -> None:
    bundle = await env.estate.create(KeyBundleKind.BASIC)
    services: Any = env.services
    assert await person_routing(services, bundle) is None
    with pytest.raises(InvalidOperation) as refused:
        await env.svc.switch_person(OWNER, bundle.id, False)
    assert refused.value.key == "rt_err_not_offered"
    await env.svc.switch(ADMIN, True)
    routing = await person_routing(services, bundle)
    assert routing == PersonRouting(on=True, russia=True)
    markup = bundle_actions_keyboard(bundle, routing=routing)
    assert f"bundle:rt:{bundle.id}:0" in _callbacks(markup)
    text = bundle_detail_text(bundle, [], viewer_user_id=OWNER, available=FULL_AVAILABILITY, routing=routing)
    assert t("rt_person_russia_on") in text and "настоящий IP" in t("rt_person_russia_on")
    assert t("rt_person_notice_russia") in bundle_config_text(bundle, env.estate.settings, FULL_AVAILABILITY, routing=routing)

    with pytest.raises(AccessDenied):
        await env.svc.switch_person(STRANGER, bundle.id, False)
    off = await env.svc.switch_person(OWNER, bundle.id, False)
    assert off.routing_none and off.routing_stopped_at > 0
    again = await env.svc.switch_person(OWNER, bundle.id, False)
    assert again.routing_stopped_at == off.routing_stopped_at
    on = await env.svc.switch_person(OWNER, bundle.id, True)
    assert (on.routing_none, on.routing_stopped_at) == (False, 0)
    # A template without rules: there is nothing to switch, the old button says so.
    assert bundle.template_id is not None
    await env.svc.choose(ADMIN, bundle.template_id, None)
    assert await person_routing(services, bundle) is None
    with pytest.raises(InvalidOperation):
        await env.svc.switch_person(OWNER, bundle.id, False)


async def test_the_switch_on_the_card_answers_and_shows_the_card_again(env: _Env, monkeypatch: pytest.MonkeyPatch) -> None:
    bundle = await env.estate.create(KeyBundleKind.BASIC)
    await env.svc.switch(ADMIN, True)

    async def nothing(*_args: object, **_kwargs: object) -> Any:
        return None

    async def full(_services: object) -> object:
        return FULL_AVAILABILITY

    monkeypatch.setattr(key_bundles, "stats_views_for_screen", nothing)
    monkeypatch.setattr(key_bundles, "current_availability", full)
    callback = _Callback(f"bundle:rt:{bundle.id}:0", OWNER)
    await routing_rules.person_routing(callback, env.services, _Limiter())  # type: ignore[arg-type]
    assert callback.answers[-1] == (t("rt_person_now_off"), True)
    text, markup = callback.message.edits[-1]
    assert t("rt_person_russia_off") in text and f"bundle:rt:{bundle.id}:1" in _callbacks(markup)
    assert len(t("rt_person_now_off")) <= 200 and len(t("rt_person_now_on")) <= 200, "an alert holds 200 characters"
    revoked = replace(bundle, status=KeyBundleStatus.REVOKED)
    assert await env.svc.person(revoked) is None


async def test_the_rules_go_with_a_single_key_as_a_link(env: _Env, monkeypatch: pytest.MonkeyPatch) -> None:
    bundle = await env.estate.create(KeyBundleKind.BASIC)
    child, single = (await env.estate.children(bundle.id))[:2]
    services: Any = env.services
    await env.estate.db.conn.execute("UPDATE vpn_keys SET bundle_id = NULL WHERE id = ?", (single.id,))
    await env.estate.db.commit()
    assert not await key_rules_offered(services, single), "the rules are off"
    await env.svc.switch(ADMIN, True)
    assert await key_rules_offered(services, single)
    assert f"key:rules:{single.id}" in _callbacks(key_actions_keyboard(single, routing=True))
    assert not await key_rules_offered(services, child), "a subscription brings its own"
    assert await env.svc.for_key(SimpleNamespace(id=1, status=single.status, key_type=VpnKeyType.AWG)) is None  # type: ignore[arg-type]
    for client in ("happ", "incy"):
        assert await env.svc.key_link(OWNER, single.id, client) == f"{client}://routing/onadd/{rp.packed(rp.STARTER)}"
    with pytest.raises(AccessDenied):
        await env.svc.key_link(STRANGER, single.id, "happ")
    with pytest.raises(ServiceError):
        await env.svc.key_link(OWNER, single.id, "other")

    sent: list[str] = []

    async def qr(_message: Any, _state: Any, *, entity_id: int, qr_content: str, kind: str) -> None:
        assert (entity_id, kind) == (single.id, "routing")
        sent.append(qr_content)

    async def nothing(*_args: object) -> None:
        return None

    monkeypatch.setattr(routing_rules, "send_config_with_qr", qr)
    monkeypatch.setattr(routing_rules, "discard_config_document", nothing)
    for data in (f"key:rules:{single.id}", f"key:rules:{single.id}:happ"):
        callback = _Callback(data, OWNER)
        await routing_rules.key_rules(callback, _State(), services, _Limiter(), None)  # type: ignore[arg-type]
        assert "настоящий IP" in callback.message.edits[-1][0]
    assert _callbacks(kb.key_rules_keyboard(single.id)) == [f"key:rules:{single.id}:happ", f"key:rules:{single.id}:incy", f"key:open:{single.id}"]
    assert sent == [rp.happ_value(rp.STARTER)] and sent[0] in callback.message.edits[-1][0]
