"""Key types of the admin's own (docs/key-types.md): the settings, the link, the slot of a subscription.

* a setting is checked against what Xray reads and what the server's inbound takes;
* the settings come in when a link is built — for the card, the QR and the subscription alike — and are
  never written into a key: the next fetch serves a changed one;
* two types on one base are two keys of one server, and the server's policy asks about the base;
* a type that is gone or damaged serves its keys as the base; a create that fails is rolled back;
* a type is deleted only while nothing names it, whoever comes first.

That nothing changes for those who have no such type: tests/test_issued_unchanged.py.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import replace
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import pytest
from test_key_bundle_reconcile import ADMIN, OWNER, _Users
from test_key_templates import _names, _TplEstate
from test_relay_subscriptions import _callbacks
from test_template_editing import _State
from test_template_servers import _labels, _pressed, screens  # noqa: F401 (the fixture)

from adapters.clock import ClockProvider
from bot.availability import FULL_AVAILABILITY
from bot.bundle_choice import automatic_description, choice_text, relay_ways
from bot.bundles import bundle_key_label, bundle_member_label
from bot.handlers import admin_key_templates as panel
from bot.keyboards.admin_key_templates import member_keys_keyboard, member_servers_keyboard
from bot.keyboards.keys import VALID_FINGERPRINTS
from db.database import Database
from i18n import t
from models.dto import SUBS_OFF, KeyBundle, TelegramUserProfile, VpnKey
from models.enums import KeyBundleKind, UserRole, VpnKeyStatus
from repositories.key_types import KeyTypeRepository
from repositories.users import UserRepository
from repositories.vpn_keys import VpnKeyRepository
from services.errors import AccessDenied, InvalidOperation, NotFound
from services.key_bundles import ReconcileOutcome, ServerMembersAction, child_audit_name, template_composition
from services.key_naming import key_member_name, key_slot_name
from services.key_templates import (
    MEMBERS,
    BundleTemplate,
    NameContext,
    Placeholder,
    TemplateError,
    TemplateMember,
    dump_members,
    parse_members,
    render_name,
)
from services.key_templates_admin import NeedsConfirmation, SingleType, StaleVersion
from services.key_titles import key_type_title, member_title, name_types_by
from services.key_types import (
    MODES,
    SETTINGS,
    TYPES_MAX,
    KeyTypeCatalog,
    KeyTypes,
    OwnType,
    OwnTypeGone,
    ServerLimits,
    canonical,
    check_settings,
    code_for,
    dump_settings,
    limits_of,
    link_extra,
    parse_settings,
    settings_of,
    type_version,
    warnings_of,
)
from services.key_types_admin import CONFIG_MAX_BYTES, KeyTypeService, TypeInUse, read_limits
from services.template_document import apply_document, parse_template, template_changes, write_template
from services.xray import _XHTTP_PROFILE_EXTRA, _XHTTP_PROFILE_MODE, profile_settings
from subscription_server.render import render_links
from subscription_server.store import ReadOnlyBundleStore
from utils.fingerprints import FINGERPRINTS

PERSON = TelegramUserProfile(OWNER, f"user{OWNER}", "User")
XHTTP = "xray_http_base"


class _TypeEstate(_TplEstate):
    """The estate with the admin's own types wired the way bot/app.py wires them."""

    def __init__(self, tmp_path: Path, db: Any) -> None:
        super().__init__(tmp_path, db)
        self.type_repo = KeyTypeRepository(db)
        self.own = KeyTypeService(
            repo=self.type_repo, templates=self.svc, users=_Users(), audit=self.audit,  # type: ignore[arg-type]
            clock=ClockProvider(), settings=self.settings)
        self.xray.single_names = self.hysteria.single_names = self.svc.single_names

    async def type(self, name: str, base: str = "xray_tcp", **kwargs: Any) -> OwnType:
        return await self.own.create(ADMIN, name=name, base=base, **kwargs)

    async def change(self, own: OwnType, **changes: Any) -> OwnType:
        return await self.own.save(ADMIN, replace(own, **changes), expected=type_version(own))

    async def subscription(self, *members: str | TemplateMember, **changes: Any) -> tuple[BundleTemplate, KeyBundle]:
        """A template of these keys on main and a subscription of it."""
        asked = [m if isinstance(m, TemplateMember) else TemplateMember(m) for m in members]
        template = await self.make("basic", members=asked, **changes)
        return template, await self.create_from(template)

    async def single(self, own: OwnType | None = None, *, actor: int = ADMIN, base: str = "xray_tcp", **kwargs: Any) -> VpnKey:
        code = own.code if own is not None else None
        if base == "hysteria2":
            return (await self.hysteria.issue(actor, PERSON, None, own_type=code, **kwargs)).key
        profile = {"transport": "http", "xhttp_profile": base.removeprefix("xray_http_")} if base != "xray_tcp" else {}
        return (await self.xray.create_xray_key(actor, PERSON, None, own_type=code, **profile, **kwargs)).key

    async def keys(self, bundle: KeyBundle) -> dict[str, VpnKey]:
        return {child_audit_name(key): key for key in await self.children(bundle.id) if key.status is VpnKeyStatus.ACTIVE}


@pytest.fixture
async def estate(tmp_path: Path) -> Any:
    db = Database(tmp_path / "vpn.db")
    await db.connect()
    await db.bootstrap()
    users = UserRepository(db)
    for uid in (ADMIN, OWNER):
        await users.upsert_profile(TelegramUserProfile(uid, f"user{uid}", "User"), UserRole.APPROVED_USER, "now")
    made = _TypeEstate(tmp_path, db)
    name_types_by(made.types)
    try:
        yield made
    finally:
        name_types_by(KeyTypeCatalog())
        await db.close()


@pytest.fixture
def types(estate: _TypeEstate) -> _TypeEstate:
    """The same, under the name that reads well here; *screens* asks for ``estate``."""
    return estate


def _asked(link: str) -> dict[str, str]:
    """The parameters of a link."""
    return {name: values[0] for name, values in parse_qs(urlsplit(link).query).items()}


def _without_name(link: str) -> str:
    return link.partition("#")[0]


# ── the settings ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("name", "value", "stored"), [
    ("fingerprint", "Safari", "safari"), ("spiderX", " /a b ", "/a b"), ("mode", "packet-up", "packet-up"), ("noGRPCHeader", True, True),
    ("noGRPCHeader", False, None), ("xPaddingBytes", "100-1000", "100-1000"), ("xPaddingBytes", "100 – 1000", "100-1000"),
    ("scMaxEachPostBytes", "500000", 500000), ("scMaxEachPostBytes", 500000, 500000), ("xmux.maxConnections", "4-4", 4),
    ("xmux.hKeepAlivePeriod", 0, 0), ("fingerprint", "", None), ("mode", None, None),
])
def test_a_value_has_one_form(name: str, value: object, stored: object) -> None:
    assert canonical(name, value) == stored
    assert stored is None or canonical(name, stored) == stored


@pytest.mark.parametrize(("name", "value"), [
    ("fingerprint", "opera"), ("fingerprint", 1), ("spiderX", "api"), ("spiderX", "/" + "x" * 128), ("spiderX", "/a\nb"),
    ("mode", "stream"), ("noGRPCHeader", "yes"), ("noGRPCHeader", 1), ("xPaddingBytes", "1000-100"), ("xPaddingBytes", "0"),
    ("scMaxEachPostBytes", 9_999), ("scMinPostsIntervalMs", 0), ("scMinPostsIntervalMs", 1001), ("xmux.maxConnections", 17),
    ("xmux.maxConnections", 0), ("xmux.maxConcurrency", 129), ("xmux.cMaxReuseTimes", 10_001), ("xmux.hMaxRequestTimes", 100_001),
    ("xmux.hMaxReusableSecs", 9), ("xmux.hMaxReusableSecs", 86_401), ("xmux.hKeepAlivePeriod", 3601), ("xmux.hKeepAlivePeriod", "10-20"),
    ("xmux.maxConnections", True), ("xmux.maxConnections", [1, 2]), ("xmux.maxConnections", {"from": 1}), ("xmux.maxConnections", 1.5),
    ("xmux.maxConnections", "-1"), ("xmux.maxConnections", "٣"), ("xmux.maxConnections", "1" * 5000),
], ids=lambda value: str(value)[:20])
def test_what_is_not_a_value_is_refused(name: str, value: object) -> None:
    with pytest.raises(TemplateError) as refused:
        canonical(name, value)
    assert refused.value.key == f"kt_err_{SETTINGS[name].kind}" and (refused.value.params or {})["field"] == name


def test_which_settings_a_base_has() -> None:
    assert settings_of("xray_tcp") == ("fingerprint", "spiderX") and settings_of("hysteria2") == ()
    assert settings_of("xray_http_base") == settings_of("xray_http_multi") == settings_of("xray_http_antisib") == tuple(SETTINGS)
    assert check_settings("hysteria2", {"fingerprint": "safari"}, ServerLimits())[0][1].key == "kt_err_field"
    assert check_settings("xray_tcp", {"mode": "auto"}, ServerLimits())[0][1].key == "kt_err_field"
    assert VALID_FINGERPRINTS == list(FINGERPRINTS)


@pytest.mark.parametrize(("server", "taken"), [
    ("auto", set(MODES)), ("packet-up", {"packet-up"}), ("stream-up", {"auto", "stream-one", "stream-up"}), ("stream-one", {"auto", "stream-one"}),
])
def test_a_mode_the_server_would_refuse_is_not_saved(server: str, taken: set[str]) -> None:
    """transport/internet/splithttp/hub.go: a server of one mode takes the clients of that mode; «auto» of a
    client is stream-one through REALITY."""
    limits = ServerLimits(mode=server)
    assert {mode for mode in MODES if not check_settings(XHTTP, {"mode": mode}, limits)} == taken


@pytest.mark.parametrize(("settings", "wrong"), [
    ({"scMaxEachPostBytes": "10000-1000000", "xPaddingBytes": "100-1000"}, {}),
    ({"scMaxEachPostBytes": "10000-1000001"}, {"scMaxEachPostBytes": "kt_err_post_server"}),
    ({"xPaddingBytes": "99-1000"}, {"xPaddingBytes": "kt_err_padding_server"}),
    ({"xPaddingBytes": "100-1001"}, {"xPaddingBytes": "kt_err_padding_server"}),
    ({"xmux.maxConnections": 1, "xmux.maxConcurrency": "16-32"}, {"xmux.maxConcurrency": "kt_err_xmux_both"}),
    ({"nope": 1, "mode": "x"}, {"nope": "kt_err_field", "mode": "kt_err_word"}),
])
def test_the_limits_of_the_server_and_what_cannot_stand_together(settings: dict[str, Any], wrong: dict[str, str]) -> None:
    assert {name: error.key for name, error in check_settings(XHTTP, settings, ServerLimits())} == wrong


def test_the_warnings_never_keep_from_saving() -> None:
    posts = {"scMaxEachPostBytes": 500000}
    assert warnings_of(XHTTP, posts, "auto") == ["kt_warn_packet_up"] == warnings_of(XHTTP, {**posts, "mode": "stream-up"}, "packet-up")
    assert warnings_of(XHTTP, posts, "packet-up") == [] == warnings_of(XHTTP, {**posts, "mode": "packet-up"}, "auto")
    assert warnings_of(XHTTP, {"xmux.maxConnections": 2}, "auto") == ["kt_warn_xmux"]
    assert warnings_of("xray_tcp", {"fingerprint": "safari"}, "auto") == []


def _config(**xhttp: Any) -> dict[str, Any]:
    return {"inbounds": [{"tag": "other", "streamSettings": {"xhttpSettings": {"mode": "stream-up"}}},
                         {"tag": "vless-xhttp-reality", "streamSettings": {"xhttpSettings": xhttp}}]}


@pytest.mark.parametrize(("config", "expected"), [
    (_config(path="/x"), ServerLimits(known=True)),
    (_config(mode="packet-up", scMaxEachPostBytes="500000-800000", xPaddingBytes="200-400"), ServerLimits("packet-up", 800_000, (200, 400), True)),
    (_config(mode="stream-one", scMaxEachPostBytes=1, extra={"scMaxEachPostBytes": 2_000_000}), ServerLimits("stream-one", 2_000_000, known=True)),
    (_config(mode="nope", scMaxEachPostBytes=0, xPaddingBytes=[1]), ServerLimits(known=True)),
    ({"inbounds": []}, None), ({}, None), ({"inbounds": [7, {"tag": "vless-xhttp-reality", "streamSettings": None}]}, ServerLimits(known=True)),
], ids=["plain", "its own", "extra", "nonsense", "no inbound", "empty", "damaged"])
def test_the_limits_are_read_from_the_inbound(config: dict[str, Any], expected: ServerLimits | None) -> None:
    assert limits_of(config, "vless-xhttp-reality") == expected


def test_an_unreadable_config_gives_the_usual_limits_and_no_word_of_it(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    path = tmp_path / "xray.json"
    assert read_limits(path, "x") == ServerLimits()
    path.write_text('{"privateKey": "SECRET", ', encoding="utf-8")
    assert read_limits(path, "x") == ServerLimits()
    path.write_text("[" * 200_000, encoding="utf-8")
    assert read_limits(path, "x") == ServerLimits()
    with path.open("wb") as file:
        file.truncate(CONFIG_MAX_BYTES + 1)
    assert read_limits(path, "x") == ServerLimits()
    path.write_text(json.dumps(_config(mode="packet-up")), encoding="utf-8")
    assert read_limits(path, "vless-xhttp-reality").mode == "packet-up"
    assert len(caplog.records) == 4 and "SECRET" not in caplog.text


def test_a_type_of_a_profile_starts_with_what_the_profile_says() -> None:
    assert profile_settings("base") == {}
    for profile in ("multi", "antisib"):
        settings = profile_settings(profile)
        assert settings["mode"] == _XHTTP_PROFILE_MODE[profile]
        assert json.loads(json.dumps(link_extra(settings))).keys() == dict(_XHTTP_PROFILE_EXTRA[profile] or {}).keys()
        assert parse_settings(dump_settings(settings)) == settings


@pytest.mark.parametrize("raw", ["", "[]", "{", '{"nope": 1}', '{"mode": "x"}', '{"mode": 1}', '{"mode":"auto","x":"' + "y" * 5000 + '"}'],
                         ids=["empty", "list", "cut", "unknown", "value", "kind", "long"])
def test_stored_settings_that_are_not_ours_are_refused(raw: str) -> None:
    with pytest.raises(ValueError):
        parse_settings(raw)


@pytest.mark.parametrize(("name", "taken", "code"), [
    ("VLESS Edge", (), "vless-edge"), ("Тихий ёж №1", (), "tihiy-ezh-1"), ("🙂", (), "type"), ("🙂", ("type",), "type-2"),
    ("VLESS Edge", ("vless-edge", "vless-edge-2"), "vless-edge-3"), ("щ" * 30, (), "schschschschschschsc"),
    ("a" * 32, ("a" * 20,), "a" * 18 + "-2"), ("--a--", (), "a"),
])
def test_a_code_is_made_of_the_name(name: str, taken: tuple[str, ...], code: str) -> None:
    from services.key_templates import OWN_CODE_RE

    assert code_for(name, taken) == code and OWN_CODE_RE.match(code)


# ── the link ─────────────────────────────────────────────────────────────────


async def test_two_types_stand_next_to_their_base_on_one_server(types: _TypeEstate) -> None:
    edge = await types.type("VLESS Edge", settings={"fingerprint": "chrome"})
    quiet = await types.type("Тихий", settings={"fingerprint": "safari", "spiderX": "/tyho"}, name_template="{flag} {type} {rand:3}")
    _template, bundle = await types.subscription("xray_tcp", edge.member, quiet.member, "hysteria2")

    keys = await types.keys(bundle)
    assert set(keys) == {"xray_tcp", "own:vless-edge", "own:tihiy", "hysteria2"}
    assert {key_member_name(key) for name, key in keys.items() if name != "hysteria2"} == {"xray_tcp"}, "the base is one"
    assert all(key.email_label and key.email_label.startswith("xray_tcp_") for name, key in keys.items() if name != "hysteria2")
    links = await types.served(bundle)
    vless = [_asked(link) for link in links[:3]]
    assert [asked["fp"] for asked in vless] == ["firefox", "chrome", "safari"]
    assert [asked.get("spx") for asked in vless] == [None, None, "/tyho"], "no pool in these settings"
    assert len({urlsplit(link).username for link in links[:3]}) == 3, "each has its own client on the server"
    names = _names(links)
    label = keys["own:vless-edge"].email_label
    assert names[1] == f"{label}_{types.settings.server_flag_emoji}", "no name template: the style's name, of the base"
    assert names[2] == f"{types.settings.server_flag_emoji} Тихий {keys['own:tihiy'].name_rand[:3]}"
    # Nothing of a type is in the key: only its code. The fingerprint there is what the person chose.
    for name in ("own:vless-edge", "own:tihiy"):
        assert keys[name].payload["fingerprint"] == "firefox" and keys[name].own_type == name.removeprefix("own:")
        assert "chrome" not in json.dumps([keys[name].payload, keys[name].public_payload]) and "link" not in keys[name].public_payload


async def test_a_changed_setting_is_served_at_the_next_fetch_and_no_key_is_written(types: _TypeEstate) -> None:
    own = await types.type("VLESS Edge")
    _template, bundle = await types.subscription("xray_tcp", own.member)
    rows = [tuple(row) for row in await types.db.conn.execute_fetchall("SELECT * FROM vpn_keys")]
    before = await types.served(bundle)
    assert _without_name(before[1]).replace(urlsplit(before[1]).username or "", "") == _without_name(before[0]).replace(
        urlsplit(before[0]).username or "", ""), "a type that says nothing gives the link of its base"

    own = await types.change(own, settings={"fingerprint": "safari", "spiderX": "/x y"}, name_template="{type}!")
    after = await types.served(bundle)
    assert after[0] == before[0]
    assert (_asked(after[1])["fp"], _asked(after[1])["spx"], unquote(urlsplit(after[1]).fragment)) == ("safari", "/x y", "VLESS Edge!")
    await types.change(own, settings={}, name_template=None)
    assert await types.served(bundle) == before
    assert [tuple(row) for row in await types.db.conn.execute_fetchall("SELECT * FROM vpn_keys")] == rows


async def test_the_bot_and_the_subscription_give_one_link(types: _TypeEstate) -> None:
    """The drift guard of tests/test_subscription_server.py, for the admin's own types: every parameter,
    with the pool and the rotation of spiderX on."""
    settings = replace(types.settings, xray_spider_x_pool=("/", "/api", "/blog/"), xray_spider_x_rotation_hours=24)
    types.settings = types.xray.settings = settings
    made = [await types.type(f"Тип {base}", base) for base in MEMBERS]
    full = await types.type("Всё", XHTTP, settings={
        "fingerprint": "safari", "spiderX": "/s", "mode": "packet-up", "xPaddingBytes": "200-300", "noGRPCHeader": True,
        "scMaxEachPostBytes": "10000-500000", "scMinPostsIntervalMs": 30, "xmux.maxConnections": 2, "xmux.hKeepAlivePeriod": 45})
    _template, bundle = await types.subscription(*MEMBERS, *(own.member for own in made), full.member)
    store = ReadOnlyBundleStore(types.tmp_path / "vpn.db")
    await store.connect()
    view = await store.load_active_bundle(bundle.token)
    await store.close()
    assert view is not None and len(view.keys) == 11
    for at in (1_800_000_000, 1_800_090_000):
        served = {_without_name(link) for link in render_links(view, settings, clock=lambda at=at: at)}  # type: ignore[misc]
        for key in view.keys:
            service = types.hysteria if key_member_name(key) == "hysteria2" else types.xray
            kwargs = {} if service is types.hysteria else {"bundle_member": True, "now_unix": at}
            assert _without_name(service.connection_link(key, **kwargs)) in served, key_slot_name(key)  # type: ignore[arg-type]
    asked = _asked(next(link for link in served if "fp=safari" in link))
    assert (asked["mode"], asked["spx"]) == ("packet-up", "/s"), "the type's path is not rotated"
    assert asked["extra"] == ('{"xPaddingBytes":"200-300","noGRPCHeader":true,"scMaxEachPostBytes":"10000-500000","scMinPostsIntervalMs":30,'
                              '"xmux":{"maxConnections":2,"hKeepAlivePeriod":45}}')


@pytest.mark.parametrize("base", ["xray_http_base", "xray_http_multi", "xray_http_antisib"])
async def test_a_new_type_gives_the_link_of_its_factory_profile(types: _TypeEstate, base: str) -> None:
    """It starts as a copy of what the profile says — value for value, whatever the server's mode — and
    lives on by itself; a type that says nothing of the transport leaves «extra» out."""
    own = await types.type("Свой", base)
    _template, bundle = await types.subscription(base, own.member)
    factory, mine = (_asked(link) for link in await types.served(bundle))
    if "extra" in factory:
        assert _numbers(json.loads(mine.pop("extra"))) == _numbers(json.loads(factory.pop("extra")))
    assert mine == factory and ("extra" in mine) is False
    await types.change(own, settings={})
    asked = _asked((await types.served(bundle))[1])
    assert "extra" not in asked and asked["mode"] == types.settings.xray_xhttp_mode


def _numbers(extra: Any) -> Any:
    """«4», 4 and «4-4» are one value to Xray."""
    if isinstance(extra, dict):
        return {name: _numbers(value) for name, value in extra.items()}
    return str(extra)


async def test_a_persons_fingerprint_gives_way_and_is_kept(types: _TypeEstate) -> None:
    own = await types.type("VLESS Edge", settings={"fingerprint": "safari"})
    _template, bundle = await types.subscription("xray_tcp", own.member)
    await types.service.change_fingerprint(ADMIN, bundle.id, "chrome")
    links = await types.served(bundle)
    assert [_asked(link)["fp"] for link in links] == ["chrome", "safari"]
    # A key added later gets the person's choice, not the type's.
    template = await types.templates.get((await types.bundle(bundle.id)).template_id or 0)
    assert template is not None
    await types.svc.update(ADMIN, template.id, members=[*template.members, TemplateMember(XHTTP)])
    await types.svc.apply(ADMIN, template.id)
    assert {key.payload["fingerprint"] for key in (await types.keys(bundle)).values()} == {"chrome"}
    assert [_asked(link)["fp"] for link in await types.served(bundle)] == ["chrome", "safari", "chrome"]


# ── gone, damaged ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("damage", [
    "UPDATE key_types SET deleted_at = 'now'", "DELETE FROM key_types", "UPDATE key_types SET settings = '{'",
    "UPDATE key_types SET settings = '{\"mode\": \"packet-up\", \"new\": 1}'", "UPDATE key_types SET base = 'xray_tcp'",
], ids=["deleted", "no row", "damaged", "of a later version", "another base"])
async def test_a_type_that_is_gone_or_damaged_never_breaks_a_subscription(
    types: _TypeEstate, damage: str, caplog: pytest.LogCaptureFixture,
) -> None:
    own = await types.type("Свой", "xray_http_multi", settings={"fingerprint": "safari", "xPaddingBytes": "100-200"})
    _template, bundle = await types.subscription("xray_tcp", own.member, "xray_http_multi")
    await types.db.conn.execute(damage)
    await types.db.commit()
    await types.own.refresh()

    links = await types.served(bundle)
    assert len(links) == 3 and all(link.startswith("vless://") for link in links)
    mine, factory = (next(link for link in links if urlsplit(link).username == key.payload["uuid"])
                     for key in (await types.keys(bundle)).values() if key_member_name(key) == "xray_http_multi")
    assert {**_asked(mine), "spx": ""} == {**_asked(factory), "spx": ""}, "the settings of the base, its profile's extra included"
    assert any(record.levelno == logging.WARNING and "'svoy'" in record.getMessage() for record in caplog.records)
    # The card and the QR say the same, and the key can be revoked.
    key = next(key for key in (await types.keys(bundle)).values() if key.own_type)
    assert _asked(types.xray.connection_link(key)) == _asked(mine)
    assert key_type_title(key) in ("Свой", member_title("xray_http_multi"))
    await types.xray.revoke_xray_key(ADMIN, key.id)
    assert len(await types.served(bundle)) == 2


# ── the policy, the plans ────────────────────────────────────────────────────


async def test_the_policy_of_a_server_switches_a_type_off_with_its_protocol(types: _TypeEstate) -> None:
    await types.add_relay("ru1", in_subscriptions=True)
    own = await types.type("VLESS Edge", settings={"fingerprint": "safari"})
    _template, bundle = await types.subscription(
        TemplateMember("xray_tcp", "all"), TemplateMember(own.member, "all"), TemplateMember("hysteria2", "all"))
    assert len(await types.served(bundle)) == 6
    await types.set_policy("ru1", protocols_off=frozenset({"vless"}))
    links = await types.served(bundle)
    assert [(urlsplit(link).scheme, urlsplit(link).hostname) for link in links] == [
        ("vless", "vpn.example.com"), ("vless", "vpn.example.com"), ("hysteria2", "vpn.example.com"), ("hysteria2", "relay1.example.net")]
    # Nor is a key of it issued there.
    with pytest.raises(InvalidOperation):
        await types.single(own, relay="ru1")
    await types.set_policy(None, subs=SUBS_OFF)
    assert {urlsplit(link).hostname for link in await types.served(bundle)} == {"relay1.example.net"}


async def test_the_server_buttons_and_the_sync_know_the_types(types: _TypeEstate) -> None:
    own = await types.type("VLESS Edge")
    template, bundle = await types.subscription(TemplateMember("xray_tcp", "all"), TemplateMember(own.member, "all"))
    await types.add_relay("ru1", in_subscriptions=True)
    assert await types.members(bundle.id) == ["own:vless-edge", "xray_tcp"]
    added = await types.add("ru1")
    assert [sorted(result.to_create) for result in added.results] == [["own:vless-edge_relay_ru1", "xray_tcp_relay_ru1"]]
    assert await types.members(bundle.id) == ["own:vless-edge", "own:vless-edge_relay_ru1", "xray_tcp", "xray_tcp_relay_ru1"]
    summary = await types.service.reconcile_all(actor_user_id=ADMIN)
    assert [result.outcome for result in summary.results] == [ReconcileOutcome.NOOP]
    # Taken out of the template: exactly its keys go, the base's stay.
    await types.svc.update(ADMIN, template.id, members=[TemplateMember("xray_tcp", "all")], confirmed=True)
    report = await types.svc.apply(ADMIN, template.id)
    assert [sorted(result.to_delete) for result in report.results] == [["own:vless-edge", "own:vless-edge_relay_ru1"]]
    assert await types.members(bundle.id) == ["xray_tcp", "xray_tcp_relay_ru1"]
    removed = await types.service.reconcile_server_members("ru1", ServerMembersAction.REMOVE, actor_user_id=ADMIN)
    assert [result.to_delete for result in removed.results] == [("xray_tcp_relay_ru1",)]


async def test_a_failed_create_is_rolled_back_with_its_types(types: _TypeEstate) -> None:
    one, two = await types.type("Первый"), await types.type("Второй")
    template, bundle = await types.subscription("xray_tcp")
    before = await types.rows(bundle.id)
    await types.svc.update(ADMIN, template.id, members=[*template.members, TemplateMember(one.member), TemplateMember(two.member)])
    types.tcp.fail_add_on = types.tcp.add_calls + 2
    (failed,) = (await types.svc.apply(ADMIN, template.id)).results
    assert failed.outcome is ReconcileOutcome.FAILED and failed.rollback_failed_key_ids == ()
    assert await types.rows(bundle.id) == before and len(types.tcp.clients) == 1
    (applied,) = (await types.svc.apply(ADMIN, template.id)).results
    assert applied.outcome is ReconcileOutcome.APPLIED
    assert await types.members(bundle.id) == ["own:pervyy", "own:vtoroy", "xray_tcp"]
    # The same for a new subscription: no key of it stays.
    types.tcp.fail_add_on = types.tcp.add_calls + 3
    with pytest.raises(Exception):  # noqa: B017 (the adapter's own error, wrapped by the service)
        await types.create_from((await types.svc.template(ADMIN, template.id)).template)
    assert len(types.tcp.clients) == 3


async def test_a_personal_template_and_the_text_keep_the_types(types: _TypeEstate) -> None:
    own = await types.type("VLESS Edge", name_template="{type}")
    _template, bundle = await types.subscription("xray_tcp", TemplateMember(own.member, "direct", "мой {n}"))
    before = await types.served(bundle)
    personal = await types.svc.personal(ADMIN, bundle.id)
    assert personal.members == (TemplateMember("xray_tcp"), TemplateMember("own:vless-edge", "direct", "мой {n}"))
    assert await types.served(bundle) == before
    text = write_template(personal, [], types=types.types.snapshot)
    assert "\nown:vless-edge | " in text and "own:vless-edge (VLESS Edge)" in text
    doc, problems = parse_template(text)
    assert not problems and template_changes(personal, apply_document(doc, personal)) == []


# ── names ────────────────────────────────────────────────────────────────────


def test_the_type_placeholder() -> None:
    ctx = NameContext("xray_tcp", "xray_tcp_abc", "abcdef", type="VLESS Edge")
    assert render_name("{type}·{proto}", ctx) == "VLESS Edge·VLESS"
    assert render_name("{type}{proto}", replace(ctx, type="")) == "VLESS", "nothing for a factory key"
    assert render_name("{type}", ctx, (Placeholder("type", "мой"),)) == "мой", "the admin had a placeholder of that name before"


async def test_an_old_placeholder_called_type_stays_the_admins(types: _TypeEstate) -> None:
    """It was allowed before there were types: it is still edited and deleted, and no new one is made."""
    with pytest.raises(TemplateError):
        await types.svc.save_placeholder(ADMIN, Placeholder("type", "x"))
    await types.templates.save_placeholders((Placeholder("type", "старое"),))
    own = await types.type("VLESS Edge", name_template="{type} {proto}")
    _template, bundle = await types.subscription(own.member)
    assert _names(await types.served(bundle)) == ["старое VLESS"]
    await types.svc.save_placeholder(ADMIN, Placeholder("type", "новое"))
    assert _names(await types.served(bundle)) == ["новое VLESS"]


async def test_the_name_of_a_single_key(types: _TypeEstate) -> None:
    await types.svc.save_single(ADMIN, SingleType("xray_tcp", "approved", "обычный {rand:4}"))
    named, plain = await types.type("VLESS Edge", name_template="{type} {rand:4}"), await types.type("Тихий")
    keys = [await types.single(), await types.single(named), await types.single(plain)]
    names = _names([types.xray.connection_link(key) for key in keys])
    assert names[:2] == [f"обычный {keys[0].name_rand[:4]}", f"VLESS Edge {keys[1].name_rand[:4]}"]
    assert names[2] == f"{keys[2].email_label}_{types.settings.server_flag_emoji}", "the name of the base's single keys is not its own"
    hy = await types.type("Запасной", "hysteria2", name_template="{type}")
    assert _names([types.hysteria.connection_link(await types.single(hy, base="hysteria2"))]) == ["Запасной"]


async def test_a_name_that_would_not_fit_somewhere_is_refused(types: _TypeEstate) -> None:
    await types.add_relay("ru1", in_subscriptions=True)
    for text, key in (("{n}", "tpl_err_unknown"), ("{nope}", "tpl_err_unknown"), ("{relay}", "tpl_err_name_renders_empty"), ("x" * 65, None)):
        with pytest.raises(TemplateError) as refused:
            await types.type("Т", name_template=text)
        assert key is None or refused.value.key == key
    own = await types.type("Т")
    # A longer name of the type is checked where a template says {type}.
    await types.make("basic", members=[TemplateMember(own.member, "all", "{type}{type}{type}")])
    with pytest.raises(TemplateError) as refused:
        await types.change(own, name="🙂" * 20)
    assert refused.value.key and refused.value.key.startswith("tpl_err_name_renders")
    assert (await types.own.get(ADMIN, own.code)).name == "Т"


# ── the admin's side ─────────────────────────────────────────────────────────


async def test_what_a_type_is_when_it_is_made(types: _TypeEstate) -> None:
    own = await types.type("  VLESS   Edge ")
    assert own == OwnType("vless-edge", "VLESS Edge", "xray_tcp") and types.types.snapshot.get("vless-edge") == own
    assert own.visibility == "admins"
    row = await types.db.conn.execute_fetchone("SELECT created_by, created_at, updated_at FROM key_types")
    assert row is not None and row["created_by"] == ADMIN and row["created_at"] == row["updated_at"]
    copy = await types.own.copy(ADMIN, own.code)
    assert (copy.name, copy.code, copy.base) == ("VLESS Edge (copy)", "vless-edge-copy", "xray_tcp")
    assert (await types.own.copy(ADMIN, own.code)).name == "VLESS Edge (2)"
    created = [item for item in types.audit.items if item["action"] == "key_type_created"]
    assert len(created) == 3 and created[0]["actor_user_id"] == ADMIN


@pytest.mark.parametrize("name", ["", " ", "x" * 33, "VLESS TCP", "vless tcp", "Hysteria2", "VLESS XHTTP · Базовый", "vless-tcp", "Занят", "ЗАНЯТ"],
                         ids=["empty", "blank", "long", "factory", "factory case", "hysteria", "russian", "word", "taken", "taken case"])
async def test_a_name_that_cannot_be(types: _TypeEstate, name: str) -> None:
    await types.type("Занят")
    with pytest.raises(TemplateError) as refused:
        await types.type(name)
    assert refused.value.key in ("kt_err_name", "kt_err_name_taken")
    assert len(types.types.snapshot.items) == 1


async def test_only_the_superadmin_and_only_so_many(types: _TypeEstate) -> None:
    for call in (types.own.types(OWNER), types.own.create(OWNER, name="x", base="xray_tcp"), types.own.get(OWNER, "x"),
                 types.own.delete(OWNER, "x"), types.own.save(OWNER, OwnType("x", "x", "xray_tcp"), expected="")):
        with pytest.raises(AccessDenied):
            await call
    for number in range(TYPES_MAX):
        await types.type(f"Тип {number}")
    with pytest.raises(TemplateError) as refused:
        await types.type("Ещё один")
    assert refused.value.key == "kt_err_many"


async def test_a_save_over_somebody_elses_is_refused(types: _TypeEstate) -> None:
    own = await types.type("VLESS Edge")
    now = await types.change(own, settings={"fingerprint": "safari"})
    with pytest.raises(StaleVersion):
        await types.change(own, settings={"fingerprint": "chrome"})
    # The base is what it was made on, whatever a save says; the audit has what was and what is.
    saved = await types.own.save(ADMIN, replace(now, base="hysteria2", settings={"fingerprint": "chrome"}), expected=type_version(now))
    assert saved.base == "xray_tcp"
    (*_, last) = [item for item in types.audit.items if item["action"] == "key_type_updated"]
    assert last["details"] == {"code": "vless-edge", "name": "VLESS Edge", "old": {"fingerprint": "safari"}, "new": {"fingerprint": "chrome"}}
    with pytest.raises(NotFound):
        await types.own.save(ADMIN, OwnType("nope", "x", "xray_tcp"), expected="")


async def test_a_save_is_checked_against_the_live_server(types: _TypeEstate) -> None:
    own = await types.type("Свой", XHTTP)
    await types.change(own, settings={"mode": "packet-up", "scMaxEachPostBytes": 900_000})
    types.settings.xray_config_path.write_text(json.dumps(_config(mode="stream-up", scMaxEachPostBytes=500_000)), encoding="utf-8")
    assert await types.own.limits() == ServerLimits("stream-up", 500_000, known=True)
    now = await types.own.get(ADMIN, own.code)
    clean, problems = await types.own.problems(ADMIN, now)
    assert clean == now and {place: error.key for place, error in problems} == {
        "mode": "kt_err_mode_server", "scMaxEachPostBytes": "kt_err_post_server"}
    with pytest.raises(TemplateError):
        await types.change(now, name="Другой")
    # A type on «Мультиподключение» starts as its profile is, though the server takes less.
    assert (await types.type("Мульти", "xray_http_multi")).settings == profile_settings("multi")


# ── who may issue one ────────────────────────────────────────────────────────


async def test_a_single_key_of_a_type_is_for_those_it_is_for(types: _TypeEstate) -> None:
    await types.svc.save_single(ADMIN, SingleType("xray_tcp", "approved", None))
    own = await types.type("VLESS Edge")
    with pytest.raises(OwnTypeGone):
        await types.single(own, actor=OWNER)
    await types.change(own, visibility="approved")
    key = await types.single(own, actor=OWNER)
    assert (key.own_type, key_type_title(key)) == ("vless-edge", "VLESS Edge")
    # A type is issued on its own base only, and only while it is there.
    with pytest.raises(OwnTypeGone):
        await types.single(own, base=XHTTP)
    with pytest.raises(OwnTypeGone):
        await types.single(OwnType("nope", "", "xray_tcp"))
    issued = [item for item in types.audit.items if item["action"] == "xray_key_created"]
    assert issued[-1]["details"]["own_type"] == "vless-edge"  # type: ignore[index]


# ── deleting ─────────────────────────────────────────────────────────────────


async def test_a_type_in_use_is_not_deleted_and_its_code_never_comes_back(types: _TypeEstate) -> None:
    own = await types.type("VLESS Edge")
    template, bundle = await types.subscription("xray_tcp", own.member)
    single = await types.single(own)
    usage = await types.own.usage(own.code)
    assert (usage.keys, usage.singles, usage.subscriptions, [tpl.id for tpl in usage.templates]) == (2, 1, 1, [template.id])
    with pytest.raises(TypeInUse) as refused:
        await types.own.delete(ADMIN, own.code)
    assert refused.value.usage == usage

    await types.svc.update(ADMIN, template.id, members=[TemplateMember("xray_tcp")], confirmed=True)
    with pytest.raises(TypeInUse):
        await types.own.delete(ADMIN, own.code)  # its keys are still active
    await types.svc.apply(ADMIN, template.id)
    await types.xray.revoke_xray_key(ADMIN, single.id)
    await types.own.delete(ADMIN, own.code)
    assert types.types.snapshot == KeyTypes()
    # The revoked keys still name it, so another type gets another code; its name is free again.
    assert (await types.type("VLESS Edge")).code == "vless-edge-2"
    revoked = await types.vpn_keys.get_by_id(single.id)
    assert revoked is not None and revoked.own_type == own.code and key_type_title(revoked) == "VLESS TCP"
    with pytest.raises(NotFound):
        await types.own.delete(ADMIN, own.code)
    assert len(await types.served(bundle)) == 1


async def test_a_template_cannot_name_a_type_that_is_gone(types: _TypeEstate) -> None:
    own = await types.type("VLESS Edge")
    template = await types.make("basic")
    await types.own.delete(ADMIN, own.code)
    for write in (types.svc.update(ADMIN, template.id, members=[TemplateMember(own.member)]),
                  types.templates.update(template.id, name="x", description="", description_en="", kind="basic", visibility="admins",
                                         members=(TemplateMember(own.member),), order="server", now="now")):
        with pytest.raises(TemplateError) as refused:
            await write
        assert refused.value.key == "tpl_err_own_type"
    # A row written by hand: the preview and the composition go on without it.
    await types.db.conn.execute("UPDATE bundle_templates SET members = ? WHERE id = ?",
                                (dump_members((TemplateMember(own.member), TemplateMember("hysteria2"))), template.id))
    await types.db.commit()
    bundle = await types.create_from((await types.svc.template(ADMIN, template.id)).template)
    assert await types.members(bundle.id) == ["hysteria2"]


@pytest.mark.parametrize("first", ["issue", "delete"])
async def test_a_delete_and_an_issue_at_one_moment(types: _TypeEstate, monkeypatch: pytest.MonkeyPatch, first: str) -> None:
    """Whoever writes first wins, and there is never a live key of a type that is not there."""
    own = await types.type("VLESS Edge")
    write = VpnKeyRepository.create_pending
    told: list[BaseException] = []

    async def create_pending(self: VpnKeyRepository, **kwargs: Any) -> VpnKey:
        if first == "delete":  # the checks of the service are behind; the type goes before the row is written
            await types.own.delete(ADMIN, own.code)
            return await write(self, **kwargs)
        key = await write(self, **kwargs)
        with pytest.raises(TypeInUse) as refused:  # the row is there, not active yet
            await types.own.delete(ADMIN, own.code)
        told.append(refused.value)
        return key

    monkeypatch.setattr(VpnKeyRepository, "create_pending", create_pending)
    if first == "delete":
        with pytest.raises(OwnTypeGone):
            await types.single(own)
        assert types.tcp.clients == []
    else:
        assert (await types.single(own)).own_type == own.code and told
        assert types.types.snapshot.get(own.code) is not None
    row = await types.db.conn.execute_fetchone(
        "SELECT COUNT(*) AS n FROM vpn_keys k WHERE own_type IS NOT NULL AND status IN ('pending_apply', 'active') "
        "AND NOT EXISTS (SELECT 1 FROM key_types WHERE code = k.own_type AND deleted_at IS NULL)")
    assert row is not None and row["n"] == 0


async def test_many_at_once_leave_the_types_whole(types: _TypeEstate) -> None:
    own = await types.type("VLESS Edge")
    done = await asyncio.gather(*(types.single(own) for _ in range(4)), types.own.delete(ADMIN, own.code), return_exceptions=True)
    assert all(isinstance(one, VpnKey | OwnType | OwnTypeGone | TypeInUse) for one in done), done
    live = [one for one in done if isinstance(one, VpnKey)]
    assert (types.types.snapshot.get(own.code) is None) == (not live)


# ── the first subscriptions ──────────────────────────────────────────────────


async def test_a_type_nobody_asked_for_changes_nothing(types: _TypeEstate) -> None:
    await types.add_relay("ru1", in_subscriptions=True)
    bundles = [await types.create(kind) for kind in KeyBundleKind]
    before = [await types.served(bundle) for bundle in bundles]
    await types.type("VLESS Edge", settings={"fingerprint": "safari"}, name_template="{type}")
    await types.type("Мульти", "xray_http_multi", settings={"xPaddingBytes": 100})
    assert [await types.served(bundle) for bundle in bundles] == before
    assert parse_members(dump_members((TemplateMember("own:vless-edge", "all", "x"),))) == (TemplateMember("own:vless-edge", "all", "x"),)


async def test_a_save_that_adds_a_type_asks_nobody_until_it_is_applied(types: _TypeEstate) -> None:
    own = await types.type("VLESS Edge")
    template, bundle = await types.subscription("xray_tcp")
    before = await types.served(bundle)
    await types.svc.update(ADMIN, template.id, members=[*template.members, TemplateMember(own.member)])
    assert await types.served(bundle) == before
    (planned,) = (await types.svc.plan_apply(ADMIN, template.id)).results
    assert list(planned.to_create) == ["own:vless-edge"] and planned.to_delete == ()
    await types.svc.apply(ADMIN, template.id)
    with pytest.raises(NeedsConfirmation):  # it is served now: moving it to the front is seen
        await types.svc.update(ADMIN, template.id, members=[TemplateMember(own.member), *template.members])


# ── the screens there are ────────────────────────────────────────────────────


async def _add(callback: Any, services: Any, state: Any) -> None:
    await panel.tpl_member_add(callback, services)


async def test_the_composition_offers_the_types_behind_the_factory_ones(types: _TypeEstate, screens: Any) -> None:  # noqa: F811
    edge, quiet = await types.type("VLESS Edge"), await types.type("<Тихий>", name_template="{type}!")
    template = await types.make("basic", members=[TemplateMember("xray_tcp", "all", "Дом {n}")])
    state = _State()
    add = await screens(_add, f"tpl:ma:{template.id}", state)
    markup = add.message.edits[-1][1]
    assert _labels(markup)[:-1] == [*(member_title(member) for member in MEMBERS), "VLESS Edge", "<Тихий>"]
    servers = await screens(panel.tpl_member_add_route, _pressed(markup, "<Тихий>"), state)
    assert "&lt;Тихий&gt;" in servers.message.edits[-1][0]
    done = await screens(panel.tpl_member_add_done, _pressed(servers.message.edits[-1][1], "Все серверы"), state)
    assert done.answers[-1] == (t("tpl_saved"), None)
    text = done.message.edits[-1][0]
    assert "&lt;Тихий&gt; · Все серверы — имя типа ключа (<code>{type}!</code>)" in text
    # «Сменить ключ» puts a type in the place of the factory key; the name and the servers stay.
    card = await screens(panel.tpl_member, f"tpl:mi:{template.id}:0", state)
    keys = await screens(panel.tpl_member_key, _pressed(card.message.edits[-1][1], "🔑 Сменить ключ"), state)
    await screens(panel.tpl_member_key, _pressed(keys.message.edits[-1][1], "VLESS Edge"), state)
    now = (await types.svc.template(ADMIN, template.id)).template.members
    assert now == (TemplateMember(edge.member, "all", "Дом {n}"), TemplateMember(quiet.member, "all"))
    card = await screens(panel.tpl_card, f"tpl:t:{template.id}", state)
    assert "VLESS Edge · main: <code>Дом 1</code>" in card.message.edits[-1][0]
    # An old button of a type that is gone adds nothing.
    third = await types.type("Третий")
    keys = await screens(_add, f"tpl:ma:{template.id}", state)
    await types.own.delete(ADMIN, third.code)
    for handler, data in ((panel.tpl_member_add_route, _pressed(keys.message.edits[-1][1], "Третий")),
                          (panel.tpl_member_add_done, f"tpl:mr:{template.id}:o.{third.code}:s"),
                          (panel.tpl_member_add_done, f"tpl:mr:{template.id}:99:s")):
        refused = await screens(handler, data, state)
        assert refused.answers[-1] == (t("invalid_callback_btn"), True), data
    assert (await types.svc.template(ADMIN, template.id)).template.members == now


async def test_every_button_of_a_type_fits_telegram(types: _TypeEstate) -> None:
    await types.type("a" * 32)
    mark = "f" * 8
    for markup in (member_keys_keyboard(f"tpl:mk:999999999:39:{mark}", "tpl:m:999999999"),
                   member_servers_keyboard(f"tpl:mr:999999999:o.{'a' * 20}", "tpl:ma:999999999")):
        assert all(len(data.encode()) <= 64 for data in _callbacks(markup))


async def test_a_type_is_called_by_its_name_where_a_person_reads_it(types: _TypeEstate) -> None:
    await types.add_relay("ru1", in_subscriptions=True)
    own = await types.type("VLESS Edge")
    template, bundle = await types.subscription(TemplateMember(own.member, "all"), TemplateMember("xray_tcp", "all"))
    relays = types.catalog.snapshot
    assert automatic_description(template, FULL_AVAILABILITY, relays) == "VLESS Edge, VLESS TCP"
    assert relay_ways(template, FULL_AVAILABILITY, relays).every and "VLESS Edge" in choice_text([template], FULL_AVAILABILITY, relays)
    labels = [bundle_member_label(member) for member in template_composition(template, ("ru1",), relays.locations, types.types.snapshot)]
    assert labels[:2] == ["VLESS Edge", "VLESS TCP"] and labels[2].startswith("VLESS Edge · ")
    assert {bundle_key_label(key) for key in await types.children(bundle.id)} == set(labels)
    # On one relay only its base: not every key goes through it.
    some = replace(template, members=(TemplateMember("xray_tcp", "all"), TemplateMember(own.member)))
    assert not relay_ways(some, FULL_AVAILABILITY, relays).every
