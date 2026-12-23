"""Subscription and key templates (docs/key-templates.md).

* the two built-ins ARE today's basic / extended: the same composition, and the
  subscription they serve is byte for byte what it was (also through the endpoint's
  own store), with «👁 в базовых» still hiding a server from basic ones;
* {rand} is drawn once per key and stored: two fetches serve the same names;
* a name template is checked on save (unknown placeholder, {n} in a single key,
  length, percent-encoding), never at render;
* «применить к существующим» runs each subscription atomically: a failed create is
  rolled back and the others go on; a move re-points them; a template in use cannot
  be deleted; a rename of a template in use asks first;
* who sees a template / a single key type, by role.

Real SQLite, the real bundle / Xray / Hysteria2 services and the real renderer
(the estate of tests/test_relay_subscriptions.py).
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import unquote, urlsplit

import aiosqlite
import pytest
from test_key_bundle_reconcile import ADMIN, OWNER, _Users
from test_relay_subscriptions import _Callback, _Estate

from adapters.clock import ClockProvider
from bot.availability import FULL_AVAILABILITY
from bot.handlers import admin_bundles
from bot.handlers import admin_key_templates as panel
from bot.handlers.keys import _bundle_offer
from db.database import BUILTIN_TEMPLATE_MEMBERS, Database
from i18n import t
from models.dto import KeyBundle, TelegramUserProfile
from models.enums import KeyBundleKind, UserRole, VpnKeyType
from repositories.key_templates import KeyTemplateRepository
from repositories.relays import RelayRepository
from repositories.users import UserRepository
from services.errors import AccessDenied, InvalidOperation
from services.key_bundles import ReconcileOutcome, bundle_composition, template_composition
from services.key_naming import SingleNames, bundle_name_style, key_display_name
from services.key_templates import (
    MEMBERS_MAX,
    ROUTE_DIRECT,
    ROUTE_EXTERNAL,
    ROUTE_INTERNAL,
    ROUTE_RELAYS,
    BundleTemplate,
    Placeholder,
    TemplateError,
    TemplateMember,
    check_name_template,
    expand,
    name_problem,
    parse_members,
)
from services.key_templates_admin import KeyTemplateService, NeedsConfirmation, SingleType
from services.protocol_availability import Protocol
from services.relay import RelaySnapshot
from subscription_server.render import render_links
from subscription_server.store import ReadOnlyBundleStore

FINGERPRINT = "firefox"


class _TplEstate(_Estate):
    def __init__(self, tmp_path: Path, db: Database) -> None:
        super().__init__(tmp_path, db)
        self.templates = KeyTemplateRepository(db)
        self.service.templates = self.templates
        self.svc = KeyTemplateService(
            repo=self.templates, bundles=self.service, users=_Users(), audit=self.audit,  # type: ignore[arg-type]
            clock=ClockProvider(), relays=self.catalog, single_names=SingleNames(),
            flag=self.settings.server_flag_emoji,
        )

    async def builtin(self, slug: str) -> BundleTemplate:
        template = await self.templates.get_by_slug(slug)
        assert template is not None
        return template

    async def make(self, source: str = "basic", **changes: Any) -> BundleTemplate:
        """A copy of the built-in *source*, then *changes* saved on it."""
        made = await self.svc.copy(ADMIN, (await self.builtin(source)).id)
        if changes:
            made = await self.svc.update(ADMIN, made.id, **changes)
        return made

    async def create_from(self, template: BundleTemplate) -> KeyBundle:
        result = await self.service.create_bundle(
            ADMIN, TelegramUserProfile(OWNER, f"user{OWNER}", "User"), "семья",
            expires_at=None, fingerprint=FINGERPRINT, template_id=template.id,
        )
        return result.bundle

    async def served(self, bundle: KeyBundle) -> list[str]:
        """The links the endpoint serves, read through its own read-only store."""
        store = ReadOnlyBundleStore(self.tmp_path / "vpn.db")
        await store.connect()
        try:
            view = await store.load_active_bundle(bundle.token)
        finally:
            await store.close()
        assert view is not None
        return render_links(view, self.settings)


@pytest.fixture
async def estate(tmp_path: Path) -> Any:
    db = Database(tmp_path / "vpn.db")
    await db.connect()
    await db.bootstrap()
    users = UserRepository(db)
    for uid in (ADMIN, OWNER):
        await users.upsert_profile(TelegramUserProfile(uid, f"user{uid}", "User"), UserRole.APPROVED_USER, "now")
    try:
        yield _TplEstate(tmp_path, db)
    finally:
        await db.close()


def _names(links: list[str]) -> list[str]:
    return [unquote(urlsplit(link).fragment) for link in links]


# ── the built-ins are today's basic and extended ─────────────────────────────


@pytest.mark.parametrize("kind", ["basic", "extended"])
@pytest.mark.parametrize("relays", [(), ("ru1",), ("ru1", "ru2")], ids=["no_relay", "one_relay", "two_relays"])
def test_a_builtin_expands_to_exactly_the_kinds_composition(kind: str, relays: tuple[str, ...]) -> None:
    template = BundleTemplate(id=1, name=kind, kind=kind, members=parse_members(BUILTIN_TEMPLATE_MEMBERS[kind]),
                              slug=kind, builtin=True)
    assert template_composition(template, relays) == bundle_composition(KeyBundleKind(kind), relays=relays)


@pytest.mark.parametrize("kind", [KeyBundleKind.BASIC, KeyBundleKind.EXTENDED])
async def test_a_builtin_subscription_is_served_byte_for_byte_as_today(estate: _TplEstate, kind: KeyBundleKind) -> None:
    await estate.add_relay("ru1", in_subscriptions=True)
    bundle = await estate.create(kind)  # the wizard's path: no template given

    stored = await estate.bundle(bundle.id)
    assert stored.template_id == (await estate.builtin(kind.value)).id
    # Today's output: the renderer on a view with no template (what it did before
    # templates existed) — and every name is the kind's rule, key by key.
    today = render_links(await estate.view(bundle.id), estate.settings)
    assert await estate.served(bundle) == today
    keys = {key.email_label: key for key in await estate.children(bundle.id)}
    relays = RelaySnapshot.of(await estate.relay_repo.list_all())
    expected = [key_display_name(key, bundle_name_style(kind), estate.settings, relays) for key in keys.values()]
    assert sorted(_names(today)) == sorted(expected)
    assert len(today) == (4 if kind is KeyBundleKind.BASIC else 10)


def test_a_route_by_role_takes_the_relays_of_that_role_only() -> None:
    """docs/key-templates.md: «внутренние» / «внешние» / «все» relay. A relay without a role is
    in neither group — «все» still has it."""
    relays = ("ru1", "he2", "old", "ru2")
    locations = {"ru1": "internal", "ru2": "internal", "he2": "external", "old": None}

    def routes(route: str, **kw: Any) -> list[str | None]:
        return [slot.relay for slot in expand((TemplateMember("xray_tcp", route),), relays, **kw)]

    assert routes(ROUTE_INTERNAL, locations=locations) == ["ru1", "ru2"]
    assert routes(ROUTE_EXTERNAL, locations=locations) == ["he2"]
    assert routes("relays", locations=locations) == list(relays)
    assert routes(ROUTE_INTERNAL) == [], "no roles known: nobody is internal"
    both = (TemplateMember("xray_tcp", ROUTE_INTERNAL), TemplateMember("xray_tcp", "direct"),
            TemplateMember("hysteria2", ROUTE_INTERNAL), TemplateMember("xray_tcp", "relays"))
    assert [(s.member, s.relay) for s in expand(both, ("ru1", "he2"), locations)] == [
        ("xray_tcp", "ru1"), ("hysteria2", "ru1"), ("xray_tcp", None), ("xray_tcp", "he2"),
    ], "in the members' order, a slot named twice once"


@pytest.mark.parametrize("source", ["basic", "extended"])
async def test_a_copy_of_a_builtin_serves_what_the_builtin_serves(estate: _TplEstate, source: str) -> None:
    await estate.add_relay("ru1", in_subscriptions=True)
    copy = await estate.make(source)
    assert not copy.builtin and all(member.name is None for member in copy.members)
    builtin_bundle = await estate.create(KeyBundleKind(source))
    copy_bundle = await estate.create_from(copy)

    def shape(links: list[str]) -> list[tuple[str, str]]:
        # Same order, same names; the keys themselves differ (labels, secrets).
        return [(urlsplit(link).hostname or "", _names([link])[0].split("_", 2)[0]) for link in links]

    assert shape(await estate.served(copy_bundle)) == shape(await estate.served(builtin_bundle))
    # The rule itself, key by key, for the copy too.
    relays = RelaySnapshot.of(await estate.relay_repo.list_all())
    expected = [key_display_name(key, bundle_name_style(KeyBundleKind(source)), estate.settings, relays)
                for key in await estate.children(copy_bundle.id)]
    assert sorted(_names(await estate.served(copy_bundle))) == sorted(expected)


async def test_hiding_a_server_from_basic_still_works_for_a_basic_template(estate: _TplEstate) -> None:
    await estate.add_relay("ru1", in_subscriptions=True)
    bundle = await estate.create_from(await estate.make("basic"))
    await estate.relays.set_main_basic_visible(ADMIN, False)
    hosts = [urlsplit(link).hostname for link in await estate.served(bundle)]
    assert hosts == ["relay1.example.net"] * 2


# ── names: {rand} stored, checked on save ────────────────────────────────────


async def test_rand_is_drawn_once_per_key_and_the_names_stay_between_fetches(estate: _TplEstate) -> None:
    base = await estate.make("basic")
    members = [TemplateMember(m.member, m.route, "{proto}-{rand}{n}") for m in base.members]
    template = await estate.svc.update(ADMIN, base.id, members=members)
    bundle = await estate.create_from(template)

    first, second = _names(await estate.served(bundle)), _names(await estate.served(bundle))
    assert first == second
    keys = await estate.children(bundle.id)
    rands = {key.key_type: key.name_rand for key in keys}
    assert all(len(rand) == 12 and int(rand, 16) >= 0 for rand in rands.values())
    assert first == [f"VLESS-{rands[VpnKeyType.XRAY][:5]}1", f"HY2-{rands[VpnKeyType.HYSTERIA2][:5]}2"]
    # The internal labels are untouched: they are what the stats and the anomaly detector read.
    assert all(key.email_label and key.email_label.startswith(("xray_tcp_", "hy2_")) for key in keys)


async def test_removing_a_member_asks_when_its_issued_key_changes_name_or_place(estate: _TplEstate) -> None:
    """The key of a removed member is served until «применить»: last and under the kind's name.
    That is a change its users see at their next fetch, so the save asks for it."""
    tcp, hy2 = TemplateMember("xray_tcp", ROUTE_DIRECT, "Fast"), TemplateMember("hysteria2", ROUTE_DIRECT)
    template = await estate.make("basic", members=[tcp, hy2])
    bundle = await estate.create_from(template)
    assert _names(await estate.served(bundle))[0] == "Fast"

    with pytest.raises(NeedsConfirmation):
        await estate.svc.update(ADMIN, template.id, members=[hy2])
    await estate.svc.update(ADMIN, template.id, members=[hy2], confirmed=True)
    served = _names(await estate.served(bundle))
    assert len(served) == 2 and served[-1] != "Fast", "what the question was about"
    # Its key is still issued: naming the member again renames it again.
    with pytest.raises(NeedsConfirmation):
        await estate.svc.update(ADMIN, template.id, members=[hy2, tcp])


async def test_a_member_nobody_has_a_key_of_changes_nothing_they_see(estate: _TplEstate) -> None:
    template = await estate.make("basic")
    await estate.create_from(template)
    more = [TemplateMember("xray_http_base", ROUTE_DIRECT, "Новый"), *template.members]
    await estate.svc.update(ADMIN, template.id, members=more)  # not asked: only «применить» gives them the key
    # The last member under the kind's own name: without it the same key stays last, named the same.
    other = await estate.make("basic")
    await estate.create_from(other)
    await estate.svc.update(ADMIN, other.id, members=other.members[:-1])


async def test_a_name_change_reaches_the_next_fetch_and_nothing_else(estate: _TplEstate) -> None:
    template = await estate.make("basic")
    bundle = await estate.create_from(template)
    before = await estate.children(bundle.id)
    members = [TemplateMember(m.member, m.route, "📍{proto}") for m in template.members]
    with pytest.raises(NeedsConfirmation) as asked:
        await estate.svc.update(ADMIN, template.id, members=members)
    assert asked.value.count == 1
    assert _names(await estate.served(bundle))[0] != "📍VLESS"  # not saved without the yes

    await estate.svc.update(ADMIN, template.id, members=members, confirmed=True)
    assert _names(await estate.served(bundle)) == ["📍VLESS", "📍HY2"]
    assert await estate.children(bundle.id) == before  # no key changed


@pytest.mark.parametrize(
    ("text", "key"),
    [
        pytest.param("{nope}", "tpl_err_unknown", id="unknown"),
        pytest.param("{rand:13}", "tpl_err_rand_len", id="rand_too_long"),
        pytest.param("{proto", "tpl_err_braces", id="braces"),
        pytest.param("a\nb", "tpl_err_name_control", id="control"),
        pytest.param("", "tpl_err_name_empty", id="empty"),
        pytest.param("x" * 121, "tpl_err_name_long", id="template_too_long"),
    ],
)
def test_a_bad_name_template_is_refused_with_its_reason(text: str, key: str) -> None:
    with pytest.raises(TemplateError) as exc:
        check_name_template(text, ["city"])
    assert exc.value.key == key


def test_a_known_name_template_passes_and_n_is_only_for_subscriptions() -> None:
    check_name_template("{city}·{proto}{rand:8}#{n}", ["city"])
    with pytest.raises(TemplateError) as exc:
        check_name_template("{proto}{n}", [], in_subscription=False)
    assert exc.value.key == "tpl_err_unknown"


def test_a_name_too_long_for_a_fragment_is_named() -> None:
    assert name_problem("") == ("tpl_err_name_renders_empty", {})
    assert name_problem("x" * 65) == ("tpl_err_name_renders_long", {"max": 64, "got": 65})
    # 60 characters, but 60 flags percent-encode to 1440 bytes.
    assert name_problem("🇫🇮" * 30) == ("tpl_err_name_renders_bytes", {"max": 256})
    assert name_problem("VLESS-k3x9p") is None


async def test_names_are_checked_at_save_not_at_issue(estate: _TplEstate) -> None:
    template = await estate.make("basic")
    first = template.members[0]
    with pytest.raises(TemplateError) as exc:
        await estate.svc.update(ADMIN, template.id, members=[TemplateMember(first.member, first.route, "{nope}")])
    assert exc.value.key == "tpl_err_unknown"
    with pytest.raises(TemplateError) as exc:
        await estate.svc.update(ADMIN, template.id, members=[TemplateMember(first.member, first.route, "🇫🇮" * 30)])
    assert exc.value.key == "tpl_err_name_renders_bytes"
    assert (await estate.templates.get(template.id)) == template  # nothing saved


async def test_a_placeholder_per_server_is_checked_and_rendered(estate: _TplEstate) -> None:
    await estate.add_relay("ru1", in_subscriptions=True)
    await estate.svc.save_placeholder(ADMIN, Placeholder("city", "Helsinki", {"ru1": "Moscow"}))
    template = await estate.make("basic")
    members = [TemplateMember(m.member, m.route, "{city} {proto}") for m in template.members]
    bundle = await estate.create_from(await estate.svc.update(ADMIN, template.id, members=members))

    assert _names(await estate.served(bundle)) == ["Helsinki VLESS", "Helsinki HY2", "Moscow VLESS", "Moscow HY2"]
    # A relay's value that would make a name too long for a fragment is refused…
    with pytest.raises(TemplateError) as exc:
        await estate.svc.save_placeholder(ADMIN, Placeholder("city", "Helsinki", {"ru1": "🇷🇺" * 16}))
    assert exc.value.key == "tpl_err_name_renders_bytes"
    # …and a placeholder in use cannot go.
    with pytest.raises(InvalidOperation) as gone:
        await estate.svc.delete_placeholder(ADMIN, "city")
    assert gone.value.key == "tpl_err_ph_in_use"


async def test_a_single_keys_name_comes_from_its_template(estate: _TplEstate) -> None:
    await estate.svc.save_single(ADMIN, SingleType("hysteria2", "approved", "solo {proto} {rand:4}"))
    assert estate.svc.single_names.names["hysteria2"] == "solo {proto} {rand:4}"
    with pytest.raises(TemplateError):
        await estate.svc.save_single(ADMIN, SingleType("hysteria2", "approved", "#{n}"))


# ── apply to existing, move, delete ──────────────────────────────────────────


async def test_apply_runs_each_subscription_atomically_and_reports_the_failure(estate: _TplEstate) -> None:
    template = await estate.make("basic")
    first = await estate.create_from(template)
    await estate.create_from(template)
    before = await estate.rows(first.id)
    grown = [*template.members, TemplateMember("xray_http_base", "direct", None),
             TemplateMember("xray_http_multi", "direct", None)]
    await estate.svc.update(ADMIN, template.id, members=grown)
    assert await estate.members(first.id) == ["hysteria2", "xray_tcp"]  # a saved change reaches nobody

    plan = await estate.svc.plan_apply(ADMIN, template.id)
    assert [sorted(r.to_create) for r in plan.results] == [["xray_http_base", "xray_http_multi"]] * 2
    assert estate.http.clients == []  # the plan wrote nothing

    estate.http.fail_add_on = 2  # the first subscription's second new key
    report = await estate.svc.apply(ADMIN, template.id)

    failed, applied = report.results
    assert failed.bundle_id == first.id and failed.outcome is ReconcileOutcome.FAILED
    assert failed.rollback_failed_key_ids == ()
    assert await estate.rows(first.id) == before  # exactly as it was
    assert applied.outcome is ReconcileOutcome.APPLIED and len(applied.created_key_ids) == 2
    assert len(estate.http.clients) == 2  # only the second subscription's keys are live
    logged = [item for item in estate.audit.items if item["action"] == "key_template_applied"]
    assert logged and logged[-1]["details"]["failed"] == [first.id]  # type: ignore[index]
    # A re-run finishes the first one only.
    retry = await estate.svc.apply(ADMIN, template.id)
    assert [r.outcome for r in retry.results] == [ReconcileOutcome.APPLIED, ReconcileOutcome.NOOP]


async def test_a_kind_change_applied_keeps_the_subscription_on_its_template(estate: _TplEstate) -> None:
    """The template's kind changed and was applied: the subscription changes its kind and
    stays on the SAME template — the next change of it still reaches it."""
    template = await estate.make("basic", name="Свой")
    bundle = await estate.create_from(template)
    await estate.svc.update(ADMIN, template.id, kind="extended", confirmed=True)

    report = await estate.svc.apply(ADMIN, template.id)
    assert [r.outcome for r in report.results] == [ReconcileOutcome.APPLIED]
    stored = await estate.bundle(bundle.id)
    assert stored.kind is KeyBundleKind.EXTENDED
    assert stored.template_id == template.id
    again = await estate.svc.apply(ADMIN, template.id)
    assert [r.outcome for r in again.results] == [ReconcileOutcome.NOOP]


async def test_an_explicit_kind_takes_the_subscription_off_the_admins_template(estate: _TplEstate) -> None:
    """The bulk move to the basic kind, on a subscription whose own template is a basic one of other
    members: it becomes the built-in, so the next top-up keeps what this run created."""
    template = await estate.make("basic", name="Только HY2", members=[TemplateMember("hysteria2", ROUTE_DIRECT)])
    bundle = await estate.create_from(template)

    summary = await estate.service.reconcile_all(actor_user_id=ADMIN, target_kind=KeyBundleKind.BASIC)
    assert [r.outcome for r in summary.results] == [ReconcileOutcome.APPLIED]
    assert (await estate.bundle(bundle.id)).template_id == (await estate.builtin("basic")).id
    held = {key.key_type for key in await estate.children(bundle.id)}
    assert held == {VpnKeyType.XRAY, VpnKeyType.HYSTERIA2}
    topped = await estate.service.reconcile_all(actor_user_id=ADMIN)
    assert [r.outcome for r in topped.results] == [ReconcileOutcome.NOOP]
    assert {key.key_type for key in await estate.children(bundle.id)} == held


async def test_more_members_than_the_reader_takes_are_refused_at_save(estate: _TplEstate) -> None:
    """A saved list the parser refuses would break every screen that lists templates."""
    template = await estate.make("basic")
    names = [SimpleNamespace(name=f"r{i}", label=f"r{i}") for i in range(1, 11)]
    estate.svc.relays = SimpleNamespace(snapshot=SimpleNamespace(relays=names))  # type: ignore[assignment]
    many = [TemplateMember(member, f"relay:r{i}", None)
            for i in range(1, 11) for member in ("xray_tcp", "xray_http_base", "xray_http_multi", "hysteria2")]
    assert len(many) == MEMBERS_MAX
    await estate.svc.update(ADMIN, template.id, members=many)
    with pytest.raises(TemplateError) as refused:
        await estate.svc.update(ADMIN, template.id, members=[*many, TemplateMember("xray_tcp", "direct", None)])
    assert refused.value.key == "tpl_err_many_members" and refused.value.params == {"max": MEMBERS_MAX}
    assert t("tpl_err_many_members", max=MEMBERS_MAX)
    saved = next(tpl for tpl in await estate.templates.list_all() if tpl.id == template.id)
    assert len(saved.members) == MEMBERS_MAX


async def test_a_template_in_use_moves_before_it_can_be_deleted(estate: _TplEstate) -> None:
    template = await estate.make("extended")
    bundle = await estate.create_from(template)
    assert len(await estate.members(bundle.id)) == 5
    with pytest.raises(InvalidOperation) as refused:
        await estate.svc.delete(ADMIN, template.id)
    assert refused.value.key == "tpl_err_in_use" and refused.value.params == {"count": 1}

    basic = await estate.builtin("basic")
    report = await estate.svc.apply(ADMIN, template.id, target_id=basic.id)
    assert [r.outcome for r in report.results] == [ReconcileOutcome.APPLIED]
    moved = await estate.bundle(bundle.id)
    assert (moved.template_id, moved.kind) == (basic.id, KeyBundleKind.BASIC)
    assert await estate.members(bundle.id) == ["hysteria2", "xray_tcp"]

    await estate.svc.delete(ADMIN, template.id)
    assert await estate.templates.get(template.id) is None


async def test_a_revoked_subscription_does_not_pin_its_template(estate: _TplEstate) -> None:
    template = await estate.make("basic")
    bundle = await estate.create_from(template)
    await estate.db.conn.execute("UPDATE key_bundles SET status = 'revoked' WHERE id = ?", (bundle.id,))
    await estate.db.commit()
    await estate.svc.delete(ADMIN, template.id)
    assert (await estate.bundle(bundle.id)).template_id == (await estate.builtin("basic")).id


async def test_a_builtin_keeps_its_members_and_cannot_be_deleted(estate: _TplEstate) -> None:
    basic = await estate.builtin("basic")
    saved = await estate.svc.update(ADMIN, basic.id, description="как раньше", members=[
        TemplateMember("hysteria2", "direct", "{proto}")])
    assert saved.members == basic.members and saved.description == "как раньше"
    with pytest.raises(InvalidOperation) as exc:
        await estate.svc.delete(ADMIN, basic.id)
    assert exc.value.key == "tpl_err_builtin"


async def test_only_a_superadmin_edits_templates(estate: _TplEstate) -> None:
    with pytest.raises(AccessDenied):
        await estate.svc.templates(OWNER)
    with pytest.raises(AccessDenied):
        await estate.svc.copy(OWNER, (await estate.builtin("basic")).id)


async def test_the_relay_card_adds_what_the_template_routes_through_the_relay(estate: _TplEstate) -> None:
    await estate.add_relay("ru1")  # out of subscriptions
    pinned = await estate.make("basic", members=[
        TemplateMember("xray_tcp", "direct", None), TemplateMember("hysteria2", "relay:ru1", None)])
    direct_only = await estate.make("basic", name="direct only", members=[TemplateMember("xray_tcp", "direct", None)])
    with_pin, without = await estate.create_from(pinned), await estate.create_from(direct_only)
    assert await estate.members(with_pin.id) == ["xray_tcp"]  # the pinned relay is out: no member yet

    summary = await estate.add("ru1")

    by_id = {result.bundle_id: result for result in summary.results}
    assert by_id[with_pin.id].outcome is ReconcileOutcome.APPLIED
    assert await estate.members(with_pin.id) == ["hysteria2_relay_ru1", "xray_tcp"]  # not the basic kind's pair
    assert by_id[without.id].outcome is ReconcileOutcome.NOOP
    assert await estate.members(without.id) == ["xray_tcp"]
    # The card then marks the relay «в подписках»; the template's own apply agrees.
    await estate.relays.update(ADMIN, (await estate.relay("ru1")).id, in_subscriptions=True)
    plan = (await estate.svc.plan_apply(ADMIN, pinned.id)).results
    assert [(r.outcome, r.to_create, r.to_delete) for r in plan] == [(ReconcileOutcome.NOOP, (), ())]


# ── who sees what ────────────────────────────────────────────────────────────


async def test_templates_and_single_types_are_offered_by_role(estate: _TplEstate) -> None:
    hidden = await estate.make("basic", visibility="admins", name="Только для своих")
    shown = await estate.make("extended", name="Для всех")
    await estate.svc.save_single(ADMIN, SingleType("xray_http_multi", "admins"))

    for_user = [tpl.id for tpl in await estate.svc.offered(OWNER)]
    for_admin = [tpl.id for tpl in await estate.svc.offered(ADMIN)]
    assert shown.id in for_user and hidden.id not in for_user
    assert {shown.id, hidden.id} <= set(for_admin)
    assert for_user[0] == (await estate.builtin("extended")).id  # the default comes first
    assert "xray_http_multi" not in await estate.svc.single_offered(OWNER)
    assert "xray_http_multi" in await estate.svc.single_offered(ADMIN)

    # «Создать ключ»: the same filter, and a built-in kept to admins is not offered.
    await estate.svc.update(ADMIN, (await estate.builtin("basic")).id, visibility="admins")
    services = SimpleNamespace(key_templates=estate.svc)
    offer = await _bundle_offer(services, OWNER, FULL_AVAILABILITY)  # type: ignore[arg-type]
    assert offer is not None
    assert [tpl.name for tpl in offer] == ["extended", "Для всех"]


async def test_a_template_is_offered_only_while_it_would_hold_a_key(estate: _TplEstate) -> None:
    """Members through relays alone, with no relay «в подписках» (or not the pinned one): a
    subscription made from it would hold nothing, so it is not on the screen."""
    await estate.add_relay("ru1")  # enabled, out of subscriptions
    every = await estate.make("basic", name="Через все", members=[TemplateMember("xray_tcp", ROUTE_RELAYS)])
    pinned = await estate.make("basic", name="Через ru1", members=[TemplateMember("hysteria2", "relay:ru1")])
    services = SimpleNamespace(key_templates=estate.svc, relays=estate.catalog)

    async def offered() -> set[int]:
        offer = await _bundle_offer(services, OWNER, FULL_AVAILABILITY)  # type: ignore[arg-type]
        assert offer is not None
        return {tpl.id for tpl in offer if not tpl.builtin}

    assert await offered() == set()
    await estate.relays.update(ADMIN, (await estate.relay("ru1")).id, in_subscriptions=True)
    assert await offered() == {every.id, pinned.id}
    await estate.relays.update(ADMIN, (await estate.relay("ru1")).id, enabled=False)
    assert await offered() == set()


async def test_a_hidden_template_cannot_be_picked_by_a_replayed_button(
    estate: _TplEstate, monkeypatch: pytest.MonkeyPatch
) -> None:
    from bot.handlers import keys as handlers

    hidden = await estate.make("basic", visibility="admins")
    services = SimpleNamespace(
        key_templates=estate.svc, settings=estate.settings, users=_Users(),
        modules=SimpleNamespace(), relays=SimpleNamespace(snapshot=RelaySnapshot.of(())),
    )
    callback = _Callback(f"keys:create:bundle:tpl:{hidden.id}", user_id=OWNER)
    calls: list[str] = []

    async def allow(*_args: object, **_kwargs: object) -> bool:
        return True

    async def full(_services: object) -> object:
        return FULL_AVAILABILITY

    async def note(*args: object, **_kwargs: object) -> None:
        calls.append("note")

    async def errors(cb: Any, exc: Exception) -> None:
        calls.append(getattr(exc, "key", ""))

    monkeypatch.setattr(handlers, "ensure_private_callback", allow)
    monkeypatch.setattr(handlers, "_ensure_can_enter_create", allow)
    monkeypatch.setattr(handlers, "current_availability", full)
    monkeypatch.setattr(handlers, "_to_bundle_note", note)
    monkeypatch.setattr(handlers, "answer_callback_error", errors)
    await handlers.create_key_bundle_template(callback, None, services)  # type: ignore[arg-type]
    assert calls == ["tpl_not_offered"]
    # The same button of a template the user may pick goes on to the note.
    calls.clear()
    shown = await estate.make("basic", name="Для всех")
    await handlers.create_key_bundle_template(_Callback(f"keys:create:bundle:tpl:{shown.id}", user_id=OWNER),
                                              None, services)  # type: ignore[arg-type]
    assert calls == ["note"]


@pytest.mark.parametrize("source", ["custom", "builtin"])
async def test_a_template_hidden_while_the_wizard_is_open_is_not_issued(
    estate: _TplEstate, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    """The choice is checked again at «Создать»: the wizard may have stood open while the
    admin kept the template (the admin's own, or a built-in: stored by its kind) to admins."""
    from bot.handlers import keys as handlers

    template = await estate.make("basic", name="Для всех") if source == "custom" else await estate.builtin("basic")
    data = {"key_type": handlers.BUNDLE_KEY_TYPE, "bundle_kind": "basic",
            "bundle_template": template.id if source == "custom" else None}
    services = SimpleNamespace(
        key_templates=estate.svc, settings=estate.settings, users=_Users(),
        modules=SimpleNamespace(), relays=SimpleNamespace(snapshot=RelaySnapshot.of(())),
    )
    calls: list[str] = []

    class _State:
        async def get_data(self) -> dict[str, Any]:
            return dict(data)

        async def clear(self) -> None:
            calls.append("clear")

    async def allow(*_args: object, **_kwargs: object) -> bool:
        return True

    async def full(_services: object) -> object:
        return FULL_AVAILABILITY

    async def create(*_args: object, **_kwargs: object) -> object:
        calls.append("create")
        raise RuntimeError("far enough")

    async def errors(_cb: Any, exc: Exception) -> None:
        calls.append(getattr(exc, "key", None) or str(exc))

    monkeypatch.setattr(handlers, "ensure_private_callback", allow)
    monkeypatch.setattr(handlers, "_ensure_can_enter_create", allow)
    monkeypatch.setattr(handlers, "require_subscription_ui", lambda _services: None)
    monkeypatch.setattr(handlers, "profile_from_tg", lambda user: user)
    monkeypatch.setattr(handlers, "current_availability", full)
    monkeypatch.setattr(handlers, "_create_bundle", create)
    monkeypatch.setattr(handlers, "answer_callback_error", errors)
    limiter = SimpleNamespace(check=lambda *_args: None)

    async def confirm(user_id: int) -> list[str]:
        calls.clear()
        await handlers.create_key_confirm(
            _Callback("create:confirm", user_id=user_id), _State(), services, limiter)  # type: ignore[arg-type]
        return list(calls)

    assert await confirm(OWNER) == ["clear", "create", "far enough"]
    await estate.svc.update(ADMIN, template.id, visibility="admins")
    assert await confirm(OWNER) == ["tpl_not_offered"]  # refused before the wizard is cleared
    assert await confirm(ADMIN) == ["clear", "create", "far enough"]


@pytest.mark.parametrize(("key_type", "transport", "profile", "member"), [
    ("xray", "tcp", "base", "xray_tcp"),
    ("xray", "http", "multi", "xray_http_multi"),
    ("hysteria2", "tcp", "base", "hysteria2"),
])
async def test_a_single_type_hidden_while_the_wizard_is_open_is_not_issued(
    estate: _TplEstate, monkeypatch: pytest.MonkeyPatch, key_type: str, transport: str, profile: str, member: str
) -> None:
    from bot.handlers import keys as handlers

    issued: list[str] = []

    async def issue(*_args: object, **_kwargs: object) -> object:
        issued.append(member)
        raise RuntimeError("far enough")

    services = SimpleNamespace(
        key_templates=estate.svc, settings=estate.settings, users=_Users(),
        relays=SimpleNamespace(snapshot=RelaySnapshot.of(())),
        xray=SimpleNamespace(create_xray_key=issue), hysteria=SimpleNamespace(issue=issue),
    )
    errors: list[str] = []

    class _State:
        async def get_data(self) -> dict[str, Any]:
            return {"key_type": key_type, "transport": transport, "xhttp_profile": profile}

        async def clear(self) -> None:
            return None

    async def allow(*_args: object, **_kwargs: object) -> bool:
        return True

    async def error(_cb: Any, exc: Exception) -> None:
        errors.append(getattr(exc, "key", None) or str(exc))

    monkeypatch.setattr(handlers, "ensure_private_callback", allow)
    monkeypatch.setattr(handlers, "_ensure_can_enter_create", allow)
    monkeypatch.setattr(handlers, "profile_from_tg", lambda user: user)
    monkeypatch.setattr(handlers, "answer_callback_error", error)
    limiter = SimpleNamespace(check=lambda *_args: None)
    await handlers.create_key_confirm(
        _Callback("create:confirm", user_id=OWNER), _State(), services, limiter)  # type: ignore[arg-type]
    assert (issued, errors) == ([member], ["far enough"])
    await estate.svc.save_single(ADMIN, SingleType(member, "admins"))
    await handlers.create_key_confirm(
        _Callback("create:confirm", user_id=OWNER), _State(), services, limiter)  # type: ignore[arg-type]
    assert (issued, errors[-1]) == ([member], "tpl_single_not_offered")


async def test_vless_is_not_offered_by_an_http_profile_while_xhttp_is_off(
    estate: _TplEstate, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TCP kept to admins, XHTTP switched off: the HTTP profiles cannot be issued, so
    «VLESS» would only lead to a refusal."""
    from bot.handlers import keys as handlers

    await estate.svc.save_single(ADMIN, SingleType("xray_tcp", "admins"))
    services = SimpleNamespace(key_templates=estate.svc, settings=estate.settings, users=_Users())
    shown: dict[str, Any] = {}
    available = {"now": FULL_AVAILABILITY}

    async def availability(_services: object) -> object:
        return available["now"]

    monkeypatch.setattr(handlers, "current_availability", availability)
    monkeypatch.setattr(handlers, "create_key_keyboard", lambda **kwargs: shown.update(kwargs))
    await handlers.create_key_menu_view(services, user_id=OWNER)  # type: ignore[arg-type]
    assert shown["xray_enabled"] and shown["xhttp_enabled"]
    available["now"] = replace(FULL_AVAILABILITY, protocols=FULL_AVAILABILITY.protocols - {Protocol.XHTTP})
    await handlers.create_key_menu_view(services, user_id=OWNER)  # type: ignore[arg-type]
    assert not shown["xhttp_enabled"] and not shown["xray_enabled"]
    await handlers.create_key_menu_view(services, user_id=ADMIN)  # type: ignore[arg-type]
    assert shown["xray_enabled"]


# ── the admin's screens ──────────────────────────────────────────────────────


async def test_the_editor_makes_a_template_and_applies_it(estate: _TplEstate, monkeypatch: pytest.MonkeyPatch) -> None:
    async def allow(*_args: object, **_kwargs: object) -> bool:
        return True

    monkeypatch.setattr(panel, "ensure_private_callback", allow)
    services = SimpleNamespace(users=_Users(), key_templates=estate.svc, settings=estate.settings,
                               relays=estate.relays)

    menu = _Callback("tpl:menu")
    await panel.tpl_menu(menu, services)  # type: ignore[arg-type]
    assert t("tpl_menu_title") in menu.message.edits[-1][0]

    new = _Callback("tpl:new")
    await panel.tpl_new(new, services)  # type: ignore[arg-type]
    made = [row.template for row in await estate.svc.templates(ADMIN) if not row.template.builtin]
    assert len(made) == 1 and made[0].kind == "extended"  # a copy of the default
    card_text = new.message.edits[-1][0]
    assert t("tpl_card_preview") in card_text and "xray_tcp@main" in card_text

    # Grow a basic copy in use by one member, then apply it from the card.
    template = await estate.make("basic")
    bundle = await estate.create_from(template)
    add = _Callback(f"tpl:mr:{template.id}:2:d")  # MEMBERS[2] = xray_http_base, direct
    await panel.tpl_member_add_done(add, services)  # type: ignore[arg-type]
    assert add.answers[-1] == (t("tpl_saved"), None)
    assert await estate.members(bundle.id) == ["hysteria2", "xray_tcp"]  # saved, not applied

    title = t("tpl_apply_title", name=template.name)
    plan = _Callback(f"tpl:ap:{template.id}")
    await panel.tpl_apply_plan(plan, services)  # type: ignore[arg-type]
    assert t("tpl_plan_header", title=title, total=1, planned=1, create=1, delete=0, noop=0, skipped=0) \
        in plan.message.edits[-1][0]
    assert "+xray_http_base" in plan.message.edits[-1][0]

    run = _Callback(f"tpl:apr:{template.id}")
    await panel.tpl_apply_run(run, services, None)  # type: ignore[arg-type]
    assert run.answers[-1] == (t("aio_started"), None)
    task = admin_bundles.runner.task
    assert task is not None
    await task
    assert t("aio_report_header", title=title, total=1, applied=1, created=1, deleted=0, noop=0, skipped=0,
             failed=0) in run.message.edits[-1][0]
    assert await estate.members(bundle.id) == ["hysteria2", "xray_http_base", "xray_tcp"]

    # The relays of one role: saved, whatever relays there are now.
    for button, route in (("i", ROUTE_INTERNAL), ("e", ROUTE_EXTERNAL)):
        group = _Callback(f"tpl:mr:{template.id}:0:{button}")
        await panel.tpl_member_add_done(group, services)  # type: ignore[arg-type]
        assert group.answers[-1] == (t("tpl_saved"), None)
        assert (await estate.svc.template(ADMIN, template.id)).template.members[-1].route == route

    # A duplicate member is refused at save.
    again = _Callback(f"tpl:mr:{template.id}:2:d")
    await panel.tpl_member_add_done(again, services)  # type: ignore[arg-type]
    assert again.answers[-1] == (t("tpl_err_duplicate", member="xray_http_base", route="direct"), True)


# ── the migration ────────────────────────────────────────────────────────────


async def test_v49_gives_every_subscription_its_builtin_and_every_key_a_rand(tmp_path: Path) -> None:
    from test_schema_upgrade_path import _materialise

    db_path = tmp_path / "vpn.db"
    await _materialise(db_path, 48)
    now = "2026-12-01T00:00:00+00:00"
    async with aiosqlite.connect(db_path) as conn:
        await conn.execute("INSERT INTO users (telegram_user_id, role, created_at, updated_at) "
                           "VALUES (1, 'SUPERADMIN', ?, ?)", (now, now))
        for bundle_id, kind in ((1, "basic"), (2, "extended")):
            await conn.execute(
                "INSERT INTO key_bundles (id, user_id, label, status, token, created_at, updated_at, display_no, kind) "
                "VALUES (?, 1, ?, 'active', ?, ?, ?, ?, ?)",
                (bundle_id, f"aio_{bundle_id}", f"token{bundle_id}" * 4, now, now, bundle_id, kind),
            )
        await conn.execute(
            "INSERT INTO vpn_keys (id, owner_user_id, key_type, status, email_label, payload_json, public_payload_json, "
            "created_at, updated_at, created_by, bundle_id) VALUES (3, 1, 'hysteria2', 'active', 'hy2_abcdef', ?, '{}', "
            "?, ?, 1, 1)",
            (json.dumps({"secret": "s"}), now, now),
        )
        await conn.commit()
    db = Database(db_path)
    await db.connect()
    try:
        await db.bootstrap()
        repo = KeyTemplateRepository(db)
        basic, extended = await repo.get_by_slug("basic"), await repo.get_by_slug("extended")
        assert basic is not None and extended is not None and extended.is_default and not basic.is_default
        rows = await (await db.conn.execute("SELECT id, template_id FROM key_bundles ORDER BY id")).fetchall()
        assert [(row["id"], row["template_id"]) for row in rows] == [(1, basic.id), (2, extended.id)]
        rand = await (await db.conn.execute("SELECT name_rand FROM vpn_keys WHERE id = 3")).fetchone()
        assert rand is not None and len(rand["name_rand"]) == 12
        assert await RelayRepository(db).main_basic_visible()
    finally:
        await db.close()
