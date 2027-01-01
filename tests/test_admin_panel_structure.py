"""Structural guarantees of the admin panel.

These pin properties of the panel as a whole rather than of one screen:

* every button of every admin keyboard reaches a real handler (not the
  stale-callback catch-all) in the FSM state the keyboard is shown in — resolved
  through the routers' own aiogram filters, in the include order of ``bot/app.py``;
* every admin handler checks the actor's role itself;
* «Назад»/«Отмена» of each screen leads to its parent;
* no handler reacts to the label of a reply keyboard the bot never sends;
* the admin screens rendered in English contain no Cyrillic.

The audit that introduced them found a «Назад» that led nowhere (the XHTTP
profile step of «Выдать ключ»), lists whose only exit refused a moderator, and
screens hard-coded in Russian — each of which one of these tests now catches.
"""
from __future__ import annotations

import ast
import dataclasses
import asyncio
import re
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from ipaddress import IPv4Network
from pathlib import Path

import pytest
from aiogram.types import CallbackQuery, InlineKeyboardMarkup
from aiogram.types import User as TgUser

from bot.fsm.states import (
    MiniAppStates,
    ParamStates,
    SiteStates,
    AdminAnnouncementStates,
    AdminCreateKeyStates,
    AdminRelayStates,
    AdminUserSearchStates,
    MaintenanceStates,
    WarpConfigStates,
    WarpSplitStates,
    GeoStates,
    KeyTemplateStates,
    SubscriptionInfoStates,
    RoutingStates,
    UserTextStates,
)
from bot.handlers import (
    admin_fallback,
    admin,
    admin_access,
    admin_backup,
    admin_bundles,
    admin_dashboard,
    admin_geo,
    admin_miniapp,
    admin_routing,
    admin_key_templates,
    admin_key_type_sources,
    admin_key_types,
    admin_subscription_info,
    admin_user_texts,
    admin_template_text,
    admin_maintenance,
    admin_modules,
    admin_relay_setup,
    admin_relays,
    admin_resilience,
    admin_warp,
    admin_warp_split,
    admin_warp_split_sources,
    admin_warp_split_ui,
    admin_wizard,
    admin_cert,
    admin_dns,
    admin_fleet,
    admin_domain,
    admin_ipchange,
    admin_packages,
    admin_params,
    admin_drift,
    admin_repair,
    admin_rescue,
    admin_schedule,
    admin_servers,
    admin_rotation,
    admin_site,
    backend_buttons,
    callbacks,
    common,
    devices,
    first_setup,
    key_bundles,
    keys,
    proxy,
    relay_hardening,
    relay_sshd,
    relay_watch,
    routing_rules,
    security,
    ssh_port,
    start,
    ufw,
)
from bot.handlers import settings as settings_handler
from bot.keyboards import admin as kb
from bot.keyboards import admin_bundles as kb_aio
from bot.keyboards import admin_key_templates as kb_tpl
from bot.keyboards import servers as kb_srv
from bot.keyboards import admin_modules as kb_mod
from bot.keyboards import admin_relays as kb_rel
from bot.keyboards import admin_resilience as kb_res
from bot.keyboards import admin_user_texts as kb_utx
from bot.keyboards import common as kb_common
from bot.keyboards import keys as kb_keys
from bot.keyboards import geo as kb_geo
from bot.keyboards import subscription_info as kb_say
from bot.keyboards import miniapp as kb_mapp
from bot.keyboards import routing as kb_rt
from bot.keyboards import warp_keyboard as kb_warp
from bot.keyboards import warp_split_keyboard as kb_split
from bot.keyboards import warp_split_sources_keyboard as kb_src
from bot import backend_health_views as bhv
from bot import cert_views as cv
from bot import site_views as sv
from bot import packages_notice_views as nv
from bot import packages_views as pv
from bot import param_views as prv
from bot import nav, totp_gate, wizard_views as wv
from services.backend_health import DegradedMark, UnknownEntry
from services.cert import CertStatus
from services.key_templates import MEMBERS, BundleTemplate, Placeholder, TemplateMember
from services.key_templates_admin import SingleType, TemplateRow
from services.geo_admin import GeoOverview, GeoState
from services.geo_serving import OwnCategory, ServedFile, Serving
from services.miniapp import MiniAppState, PageCheck, Wizard
from services.notices import OK_CALLBACKS
from services.routing_admin import RoutingOverview, RoutingRow
from services.routing_profiles import STARTER, RoutingProfile, RoutingSettings
from services.packages import HostPackages, PackagesSettings
from services.packages_notices import PackagesDigest, PackagesEvent, PackagesNotice
from config.settings_catalog import CATALOG, GROUPS
from services.settings_param import SettingsChange
from services.settings_params import HistoryEntry, ParamState, ParamsView, spell
from services.site import SiteStatus
from services.subscription_info import SubscriptionInfo
from services.user_texts import GROUPS as USER_TEXT_GROUPS
from services.user_texts import SLOTS
from services.user_texts_admin import SlotState
from models.dto import WizardRun
from i18n import use_locale
from models.dto import AccessRequest, Relay, RelayAgent, RelayName, RelayPairing, ServerPolicy, User, VpnKey
from models.enums import AccessRequestStatus, UserRole, VpnKeyStatus, VpnKeyType
from repositories.announcements import AnnouncementBatch
from repositories.protocol_modules import ProtocolModule
from repositories.user_texts import StoredText
from bot.resilience import Screen
from models.failover_settings import FailoverSettings, FailoverView
from services.failover_outlook import Facts
from services.fallback import FailoverName, FallbackOverview
from services.relay_drill import DrillOption
from services.relay_failover import Overview
from services.relays import RelayOverview
from repositories.relays import ServerUsage
from services.servers import Server, ServerView
from warp.feed_state import SplitSource
from warp.split_manager import SplitStatus
from warp.state import WarpState

REPO = Path(__file__).resolve().parent.parent

# Same order as bot/app.py (pinned by test_router_order_matches_app below).
ROUTERS = [
    start, security, admin_miniapp, common, settings_handler, admin, admin_access, devices, admin_dashboard, admin_warp, admin_warp_split, admin_warp_split_ui,
    admin_warp_split_sources, admin_modules, admin_fallback, admin_resilience, admin_servers, admin_relays, admin_relay_setup,
    admin_maintenance,
    ssh_port, relay_hardening, relay_sshd, relay_watch, backend_buttons, ufw,
    admin_wizard, admin_fleet, admin_cert, admin_dns, admin_site, admin_backup, admin_ipchange, admin_domain, admin_rotation,
    admin_packages, admin_schedule, admin_params, admin_drift, admin_repair, admin_rescue, first_setup,
    admin_bundles, admin_subscription_info, admin_routing, admin_geo, admin_key_templates, admin_template_text, admin_key_types,
    admin_key_type_sources, admin_user_texts, routing_rules, keys,
    key_bundles, proxy, callbacks,
]


def _resolve(data: str, state: str | None) -> str:
    """The first handler aiogram would run for *data* in FSM *state* — after the
    origin suffix is stripped, as bot/nav.py's middleware does before any filter."""
    if data in OK_CALLBACKS:
        return "notice_ok.NoticeOkMiddleware"  # it ends there (tests/test_notice_ok.py)
    data = str(nav.split(data)[0])
    cb = CallbackQuery(id="1", from_user=TgUser(id=1, is_bot=False, first_name="a"), chat_instance="x", data=data)

    async def run() -> str:
        for module in ROUTERS:
            for handler in module.router.callback_query.handlers:
                ok, _ = await handler.check(cb, raw_state=state, event_from_user=cb.from_user)
                if ok:
                    return f"{module.__name__.rsplit('.', 1)[-1]}.{handler.callback.__name__}"
        return "<none>"

    return asyncio.run(run())


# ── fixtures for rendering ─────────────────────────────────────────────────────

NOW = "2026-11-06T00:00:00+00:00"


def _user(role: UserRole, uid: int = 123, blocked: bool = False) -> User:
    return User(uid, "u", "U", UserRole.BLOCKED_USER if blocked else role, NOW, NOW, NOW if blocked else None)


def _request() -> AccessRequest:
    return AccessRequest(11, 123, "u", AccessRequestStatus.PENDING, NOW, None, None, None)


def _relay(enabled: bool = True, *, agent: bool = False) -> Relay:
    managed = RelayAgent("203.0.113.5", 22, "ssh-ed25519 AAAA", "vpn.example.com", (443,), (443,), "1", NOW) if agent else None
    return Relay(
        7, "r1", "EU", "203.0.113.5", (IPv4Network("203.0.113.0/24"),), enabled, None, NOW, NOW, None, None, managed
    )


def _server_view(server_id: int = 0, policy: ServerPolicy | None = None, *, to_notify: int = 0) -> ServerView:
    """«🖥 Серверы»: the page of the main server, or of a relay."""
    server = Server(server_id, "r1" if server_id else None, "EU" if server_id else "main", policy or ServerPolicy())
    return ServerView(server, ServerUsage(4, 2, 3), ("Базовая",), paths=1, servers=2, to_notify=to_notify)


def _resilience(*, abroad: bool = False, relays: bool = True, backup: bool = False) -> Screen:
    """«🛡 Отказоустойчивость»: a relay in Russia on a spare, two abroad, one nobody placed yet, a
    name away from home, a switch that is not finished — or, *abroad*, relays abroad only."""
    state = {"current": "he2", "status": "ok", "upstreams": {}}
    internal = dataclasses.replace(_relay(agent=True), location="internal")
    assert internal.agent is not None
    internal = dataclasses.replace(internal, agent=dataclasses.replace(internal.agent, last_status={"failover": {"enabled": True, "state": state}}))
    external = tuple(dataclasses.replace(_relay(), id=n, name=f"he{n}", location="external") for n in (2, 3)) if relays else ()
    inside = () if abroad or not relays else (internal,)
    config = FailoverSettings(enabled=not abroad, dns=not abroad, backup=backup)
    overview = Overview(
        settings=config, internal=inside, external=external,
        unknown=((dataclasses.replace(_relay(), id=9, name="r9"), "RU"),) if relays else (),
        names=(RelayName(1, "px.example.net", "proxy", 7, 2, "203.0.113.5", NOW, None),) if inside else (),
        proxy_name=None, backup_host=None, uncovered=None if abroad else "r1.example.net", cert_known=True, dns_ready=True,
    )
    names = (FailoverName(1, "vpn.example.net", None, None, None, None, NOW, None),)
    dns = FallbackOverview(
        mode_on=not abroad, mode_at=NOW, spares=external, spare=external[0] if external else None, main_ipv4="198.51.100.1",
        spare_ipv4="203.0.113.5", origin="origin.example.net", names=names, token_set=True, token_fingerprint="ab", sub_fallback_url=False,
        direct_host=None, direct_keys=0, direct_people=0, proxy_notice=() if abroad else ("socks5",), switching=not abroad,
    )
    facts = Facts(relays=(*inside, *external), view=FailoverView(settings=config), main_ipv4="198.51.100.1", names=1, dns_ready=True, alive={})
    return Screen(overview, dns, facts)


def _pairing(kind: str = "new") -> RelayPairing:
    return RelayPairing(
        9, "r2", "t" * 43, "vpn.example.com", (443,), (443,), "pending", 2_000_000_000, 1, NOW,
        7 if kind == "attach" else None, None, kind, "relay2.example.net" if kind == "new" else None,
    )


def _backend_fault(unknown: UnknownEntry | None) -> InlineKeyboardMarkup:
    at = datetime(2026, 12, 25, tzinfo=UTC)
    return bhv.fault_message(VpnKeyType.XRAY, DegradedMark("x", 1, at, unknown), "xray", "running", at)[1]


def _batch(status: str, bid: int) -> AnnouncementBatch:
    return AnnouncementBatch(bid, 1, 1, 1, status, 10, 0, 0, 0, NOW, NOW, None)


def _key(owner: int = 123) -> VpnKey:
    fields = {name: None for name in VpnKey.__dataclass_fields__}
    fields.update(
        id=42, owner_user_id=owner, key_type=VpnKeyType.XRAY, status=VpnKeyStatus.ACTIVE, created_at=NOW, updated_at=NOW,
        payload={}, public_payload={},
    )
    return VpnKey(**fields)  # type: ignore[arg-type]


def _split(intended: str) -> SplitStatus:
    return SplitStatus(tunnel_up=True, intended_state=intended, n_list=2, n_table=2, in_sync=True)


def _source(enabled: bool) -> SplitSource:
    return SplitSource(1, "goog", "Google", "https://example.com/goog.json", "json", "add", None, enabled, True, 86400)


def _tpl_row(*, seeded: bool = False, count: int = 0) -> TemplateRow:
    members = (
        TemplateMember("xray_tcp", "direct", None),
        TemplateMember("hysteria2", "relays", "{proto}_{rand}"),
        TemplateMember("xray_http_multi", "relay:r1", None),
    )
    template = BundleTemplate(
        id=1 if seeded else 5, name="extended" if seeded else "Mine", kind="extended", members=members,
        slug="extended" if seeded else None, is_default=seeded, description="**Для дома**",
    )
    return TemplateRow(template, count)


def _rt_overview() -> RoutingOverview:
    rows = tuple(RoutingRow(RoutingProfile(n, STARTER), default=n == 1, templates=0) for n in (1, 2))
    return RoutingOverview(RoutingSettings(on=True, default=1), rows, served=3, without=0)


def _rt_card(saved: bool = True) -> InlineKeyboardMarkup:
    row = _rt_overview().rows[1] if saved else None
    return kb_rt.card_keyboard(2 if saved else 0, dict(STARTER), row, changed=True, ready=True)


_GEO_OWN = OwnCategory("my-direct", ("domain:a.example.net",), ("192.0.2.0/24",))


def _geo_overview(on: bool = True) -> GeoOverview:
    files = {kind: ServedFile(f"{kind}-0.dat", 9, "0" * 64, {"private": 1}) for kind in ("geoip", "geosite")}
    return GeoOverview(GeoState(on=on, current="202612232203", previous="202612162203"), Serving(on, "s" * 32, 1, "202612232203", 1, files),
                       {}, (), {}, (_GEO_OWN,), False, True)


_S = AdminCreateKeyStates
_A = AdminAnnouncementStates

# (case name, keyboard factory, FSM state while the keyboard is on screen)
CASES: list[tuple[str, Callable[[], InlineKeyboardMarkup], str | None]] = [
    ("admin_panel", lambda: kb.admin_panel_keyboard(pending_requests=2, pending_trials=1), None),
    *[
        (f"group:{group}", lambda group=group: kb.admin_group_keyboard(group), None)
        for group in kb.ADMIN_GROUPS
    ],
    ("moderator_panel", kb.moderator_panel_keyboard, None),
    ("main_menu_admin", lambda: kb_common.main_menu(True), None),
    ("main_menu_moderator", lambda: kb_common.main_menu(is_moderator=True), None),
    ("dashboard", kb.dashboard_keyboard, None),
    ("server_status", lambda: kb.server_status_keyboard(True), None),
    ("maintenance_on", lambda: kb.maintenance_panel_keyboard(True), None),
    ("maintenance_off", lambda: kb.maintenance_panel_keyboard(False), None),
    ("maintenance_disable_confirm", kb.maintenance_disable_confirm_keyboard, None),
    ("maintenance_enable_skip", kb.maintenance_enable_skip_keyboard, MaintenanceStates.waiting_message.state),
    ("requests", lambda: kb.pending_requests_keyboard([_request()], page=1, has_next=True, total_pages=3), None),
    ("request_detail", lambda: kb.access_request_detail_keyboard(_request()), None),
    ("request_done", lambda: kb.access_request_detail_keyboard(None), None),
    ("request_notification", lambda: kb.access_request_keyboard(11), None),
    ("request_confirm", lambda: kb.access_request_decision_confirm_keyboard(11, "approve"), None),
    ("users", lambda: kb.users_keyboard([_user(UserRole.APPROVED_USER)], page=1, has_next=True, total_pages=3), None),
    ("user_search", kb.user_search_keyboard, AdminUserSearchStates.waiting_query.state),
    *[
        (
            f"user_card:{actor.value}->{target.value}{'(blocked)' if blocked else ''}",
            lambda actor=actor, target=target, blocked=blocked: kb.user_actions_keyboard(
                _user(target, blocked=blocked), has_used_trial=True, actor_role=actor, actor_user_id=1
            ),
            None,
        )
        for actor in (UserRole.SUPERADMIN, UserRole.MODERATOR)
        for target in (UserRole.PENDING_USER, UserRole.APPROVED_USER, UserRole.MODERATOR, UserRole.SUPERADMIN)
        for blocked in (False, True)
    ],
    ("user_action_confirm", lambda: kb.user_action_confirm_keyboard("admin:setmoderator:123:ok", 123), None),
    ("block_confirm", lambda: kb.block_user_confirm_keyboard(_user(UserRole.APPROVED_USER)), None),
    ("unblock_confirm", lambda: kb.unblock_user_confirm_keyboard(_user(UserRole.APPROVED_USER)), None),
    ("unblock_confirm_rest", lambda: kb.unblock_user_confirm_keyboard(_user(UserRole.APPROVED_USER, blocked=True), finish_block=True), None),
    *[
        (f"backend_fault:{unknown is not None}", lambda unknown=unknown: _backend_fault(unknown), None)
        for unknown in (None, UnknownEntry("0123456789ab", "bob"))
    ],
    ("user_keys", lambda: kb_keys.keys_list_keyboard([_key()], page=1, has_next=True, owner_user_id=123, total_pages=3, back_data="admin:user:123"), None),
    ("user_key_card", lambda: kb_keys.key_actions_keyboard(_key(), owner_user_id=123, page=1), None),
    ("user_key_confirm", lambda: kb_keys.confirm_keyboard("revoke", 42, owner_user_id=123, page=1), None),
    ("issue_type", lambda: kb.admin_key_type_keyboard(123, xhttp_enabled=True, hysteria2_enabled=True), _S.choosing_type.state),
    ("issue_type_no_xhttp", lambda: kb.admin_key_type_keyboard(123), _S.choosing_type.state),
    ("issue_transport", lambda: kb.admin_vless_transport_keyboard(123, xhttp_enabled=True), _S.choosing_type.state),
    ("issue_xhttp_profile", lambda: kb.admin_xhttp_profile_keyboard(123), _S.waiting_xhttp_profile.state),
    ("issue_route", lambda: kb.admin_relay_route_keyboard(123, [_relay()]), _S.waiting_route.state),
    ("issue_fp", kb_keys.fp_choice_keyboard, _S.waiting_fp.state),
    ("issue_mtu", kb_keys.mtu_choice_keyboard, _S.waiting_mtu.state),
    ("issue_expiry", kb_keys.expiry_choice_keyboard, _S.waiting_expiry.state),
    ("trial_notification", lambda: kb.trial_request_keyboard(3), None),
    ("announce_roles", lambda: kb.announcement_roles_keyboard({"APPROVED_USER"}), _A.choosing_roles.state),
    ("announce_protocols", lambda: kb.announcement_protocols_keyboard({"xray"}, unavailable=frozenset({"awg"})), _A.choosing_protocols.state),
    ("announce_transports", lambda: kb.announcement_transports_keyboard({"tcp"}), _A.choosing_transports.state),
    ("announce_message", kb.announcement_cancel_keyboard, _A.waiting_message.state),
    ("announce_confirm", kb.announcement_confirm_keyboard, _A.confirming.state),
    ("announce_batches", lambda: kb.announcement_batches_keyboard([_batch("scheduled", 1), _batch("pending", 2), _batch("failed", 3)]), None),
    ("announce_batch_confirm", lambda: kb.announcement_batch_confirm_keyboard("resume", 1), None),
    ("warp_on", lambda: kb_warp.warp_main_keyboard(WarpState(enabled=True, routes_count=2), _split("on")), None),
    ("warp_off", lambda: kb_warp.warp_main_keyboard(WarpState(enabled=True, routes_count=2), _split("off")), None),
    ("warp_no_config", lambda: kb_warp.warp_main_keyboard(WarpState(routes_count=0), _split("on")), None),
    ("warp_settings", lambda: kb_warp.warp_settings_keyboard(WarpState(routes_count=2)), None),
    ("warp_upload", kb_warp.warp_upload_keyboard, WarpConfigStates.waiting_config.state),
    ("warp_replace", lambda: kb_warp.warp_upload_keyboard("admin:warp:settings"), WarpConfigStates.waiting_config.state),
    ("warp_delete_confirm", kb_warp.warp_delete_confirm_keyboard, None),
    *[
        (f"warp_confirm:{action}", lambda action=action: kb_warp.warp_action_confirm_keyboard(action), None)
        for action in ("disable", "restart", "killswitch:toggle")
    ],
    ("split_panel", lambda: kb_split.warp_split_panel_keyboard(["1.2.3.0/24", "5.6.7.0/24"], 0, {"5.6.7.0/24": ("goog",)}), None),
    ("split_add", kb_split.warp_split_add_keyboard, WarpSplitStates.waiting_cidrs.state),
    ("split_del_confirm", lambda: kb_split.warp_split_del_confirm_keyboard("1.2.3.0/24"), None),
    ("split_sources", lambda: kb_src.warp_split_sources_keyboard([_source(True), _source(False)], has_migratable=True), None),
    ("split_source_add", kb_src.warp_split_source_add_keyboard, WarpSplitStates.waiting_source.state),
    ("split_history", kb_src.warp_split_back_keyboard, None),
    ("split_confirm", lambda: kb_src.warp_split_confirm_keyboard("wsplit:srcapply"), None),
    ("split_pending", kb_src.warp_split_pending_keyboard, None),
    (
        "modules",
        lambda: kb_mod.modules_panel_keyboard(
            [ProtocolModule("xray", True), ProtocolModule("awg", False), ProtocolModule("hysteria2", True)],
            frozenset({"socks5"}),
            frozenset({"mtproto"}),
        ),
        None,
    ),
    ("module_disable_1", lambda: kb_mod.module_disable_confirm1_keyboard("xray"), None),
    ("module_disable_2", lambda: kb_mod.module_disable_confirm2_keyboard("xray"), None),
    ("module_enable", lambda: kb_mod.module_enable_confirm_keyboard("awg"), None),
    ("module_uninstall_plan", lambda: kb_mod.module_uninstall_plan_keyboard("xray", "0123456789ab"), None),
    ("relays", lambda: kb_rel.relays_list_keyboard(
        [RelayOverview(_relay(), 3), RelayOverview(_relay(agent=True), 0)], {}, [_pairing(), _pairing("attach")]
    ), None),
    ("resilience", lambda: kb_res.main_keyboard(_resilience()), None),
    ("resilience_abroad", lambda: kb_res.main_keyboard(_resilience(abroad=True)), None),
    ("resilience_nobody", lambda: kb_res.main_keyboard(_resilience(relays=False)), None),
    ("resilience_more", lambda: kb_res.more_keyboard(_resilience(backup=True)), None),
    ("resilience_more_abroad", lambda: kb_res.more_keyboard(_resilience(abroad=True)), None),
    ("resilience_places", lambda: kb_res.places_keyboard([_relay()]), None),
    *[
        (f"resilience_confirm:{data}", lambda data=data: kb_res.confirm_keyboard("ok", f"admin:ft:{data}:ok"), None)
        for data in ("on", "off", "ret:7", "drill:7:2")
    ],
    ("resilience_numbers", lambda: kb_res.numbers_keyboard(FailoverSettings()), None),
    ("resilience_order", lambda: kb_res.order_keyboard([_relay()]), None),
    *[
        (f"resilience_proxy:{on}", lambda on=on: kb_res.proxy_keyboard(on=on, notice=on), None)
        for on in (True, False)
    ],
    ("resilience_checks", lambda: kb_res.checks_keyboard(cert=True), None),
    ("resilience_drill", lambda: kb_res.drill_keyboard([DrillOption(_relay(), _relay())]), None),
    ("relays_servers", lambda: kb_rel.relays_list_keyboard([RelayOverview(_relay(), 3)], {}, (), servers=True), None),
    *[
        (f"server:{name}", lambda view=view, subs=subs: kb_srv.server_keyboard(view, subscriptions=subs), None)
        for name, view, subs in (
            ("main", _server_view(), True),
            ("relay_kept", _server_view(7, ServerPolicy(subs="kept", protocols_off=frozenset({"xhttp"}))), True),
            ("relay_off", _server_view(7, ServerPolicy(subs="off", singles="nobody")), True),
            ("no_subscriptions", _server_view(), False),
            ("closed", _server_view(7, ServerPolicy(closed="all"), to_notify=120), True),
            ("closed_subs", _server_view(0, ServerPolicy(closed="subs")), True),
        )
    ],
    ("servers", lambda: kb_srv.servers_keyboard([_server_view(), _server_view(7)], subscriptions=True), None),
    ("server_hide", lambda: kb_srv.hide_keyboard(7, [_tpl_row().template], {1}), None),
    ("server_close", lambda: kb_srv.close_scope_keyboard(7, "", subscriptions=True), None),
    ("server_close_confirm", lambda: kb_srv.close_confirm_keyboard(7, "singles"), None),
    ("server_close_report", lambda: kb_srv.close_report_keyboard(7, "all", retry=True, notice=3), None),
    ("server_add", lambda: kb_srv.add_confirm_keyboard(7), None),
    ("server_saved", lambda: kb_srv.server_saved_keyboard(7), None),
    ("server_notice", lambda: kb_srv.notice_confirm_keyboard(7, 3), None),
    ("server_notice_message", kb_srv.replacement_keyboard, None),
    ("server_back", lambda: kb_srv.server_back_keyboard(7), None),
    ("relay_card", lambda: kb_rel.relay_card_keyboard(_relay(), suggest_source_ip="203.0.113.5"), None),
    ("relay_card_agent", lambda: kb_rel.relay_card_keyboard(_relay(agent=True)), None),
    ("relay_card_attach_pending", lambda: kb_rel.relay_card_keyboard(_relay(), pending_attach=_pairing("attach")), None),
    ("relay_toggle_confirm", lambda: kb_rel.relay_toggle_confirm_keyboard(7, "enabled"), None),
    ("relay_delete_confirm", lambda: kb_rel.relay_delete_keyboard(_relay(), has_keys=False), None),
    ("relay_delete_impact", lambda: kb_rel.relay_delete_keyboard(_relay(agent=True), has_keys=True), None),
    ("relay_unreachable", lambda: kb_rel.relay_unreachable_keyboard(7, with_keys=True), None),
    ("relay_detach", lambda: kb_rel.relay_detach_keyboard(_relay(agent=True)), None),
    ("relay_pairing", lambda: kb_rel.pairing_keyboard(_pairing("attach")), None),
    ("relay_pairing_retry", lambda: kb_rel.pairing_retry_keyboard(9), AdminRelayStates.pair_address.state),
    ("relay_back", lambda: kb_rel.relay_back_keyboard(7), None),
    ("relay_edit", lambda: kb_rel.relay_cancel_keyboard("admin:relay:7"), AdminRelayStates.edit_host.state),
    ("relay_add_name", lambda: kb_rel.add_name_keyboard("relay2"), AdminRelayStates.add_name.state),
    ("relay_add_ipv4", lambda: kb_rel.add_ipv4_keyboard("203.0.113.9"), AdminRelayStates.add_host_ipv4.state),
    ("relay_add_target", lambda: kb_rel.target_keyboard("vpn.example.com", "admin:relay:add:tg", "admin:relays"),
     AdminRelayStates.add_target.state),
    # THE relay screen opened from the wizard: the same buttons, with its origin.
    ("relays_from_wizard", lambda: _from_wizard(lambda: kb_rel.relays_list_keyboard(
        [RelayOverview(_relay(), 3), RelayOverview(_relay(agent=True), 0)], {}, [_pairing(), _pairing("attach")],
        servers=True,
    )), None),
    ("relay_card_from_wizard", lambda: _from_wizard(lambda: kb_rel.relay_card_keyboard(_relay(agent=True))), None),
    ("relay_edit_from_wizard", lambda: _from_wizard(lambda: kb_rel.relay_cancel_keyboard("admin:relay:7")),
     AdminRelayStates.edit_host.state),
    ("aio_panel", kb_aio.admin_bundles_panel_keyboard, None),
    ("aio_confirm", lambda: kb_aio.admin_bundles_confirm_keyboard(), None),
    ("aio_back", kb_aio.admin_bundles_back_keyboard, None),
    ("rt_menu", lambda: kb_rt.menu_keyboard(_rt_overview()), None),
    *[(f"say_menu:{info.page}", lambda info=info: kb_say.info_keyboard(info), None)
      for info in (SubscriptionInfo(), SubscriptionInfo("https://t.me/x", "x", page=True))],
    ("say_cancel", kb_say.info_cancel_keyboard, SubscriptionInfoStates.support.state),
    *[(f"geo_menu:{on}", lambda on=on: kb_geo.menu_keyboard(_geo_overview(on)), None) for on in (True, False)],
    *[(f"geo_confirm:{verb}", lambda verb=verb: kb_geo.confirm_keyboard("x", f"geo:{verb}"), None)
      for verb in ("okon", "okoff", "okback:202612162203", "okod:my-direct")],
    ("geo_when", lambda: kb_geo.schedule_keyboard(GeoState(every="week"), [(n, str(n)) for n in range(7)]), None),
    ("geo_own", lambda: kb_geo.own_keyboard([_GEO_OWN]), GeoStates.name.state),
    ("geo_own_card", lambda: kb_geo.own_card_keyboard("my-direct"), None),
    *[(f"geo_own_draft:{saved}", lambda saved=saved: kb_geo.own_draft_keyboard("my-direct", saved=saved), GeoStates.entries.state)
      for saved in (True, False)],
    ("geo_back", kb_geo.back_keyboard, GeoStates.look.state),
    ("rt_card", _rt_card, RoutingStates.draft.state),
    ("rt_card_new", lambda: _rt_card(saved=False), RoutingStates.draft.state),
    ("rt_way", lambda: kb_rt.way_keyboard(2, "direct", [f"domain:a{n}.example.net" for n in range(60)], 1), RoutingStates.draft.state),
    *[(f"rt_field:{name}", lambda name=name: kb_rt.field_keyboard(2, name), RoutingStates.draft.state)
      for name in ("order", "strategy", "rest", "dns")],
    ("rt_new", kb_rt.new_keyboard, None),
    ("rt_export", lambda: kb_rt.export_keyboard(2, own=True), RoutingStates.export.state),
    ("rt_template", lambda: kb_rt.template_choice_keyboard(_tpl_row().template, [RoutingProfile(1, STARTER)]), None),
    ("rt_key", lambda: kb_rt.key_rules_keyboard(9), None),
    *[(f"rt_confirm:{verb}", lambda verb=verb: kb_rt.confirm_keyboard("x", f"rt:{verb}", "rt:menu"), RoutingStates.draft.state)
      for verb in ("okon", "okoff", "v2ok:1", "ok:2", "dfok:2", "delok:2")],
    ("tpl_menu", lambda: kb_tpl.templates_menu_keyboard([_tpl_row(seeded=True), _tpl_row()]), None),
    ("tpl_card_seeded", lambda: kb_tpl.template_card_keyboard(_tpl_row(seeded=True, count=3)), None),
    ("tpl_card", lambda: kb_tpl.template_card_keyboard(_tpl_row(count=2)), None),
    ("tpl_card_unused", lambda: kb_tpl.template_card_keyboard(_tpl_row()), None),
    ("tpl_delete", lambda: kb_tpl.template_delete_keyboard(5), None),
    ("tpl_back", lambda: kb_tpl.template_back_keyboard(5), None),
    ("tpl_confirm_names", lambda: kb_tpl.template_confirm_names_keyboard(5), None),
    ("tpl_members", lambda: kb_tpl.members_keyboard(_tpl_row().template), None),
    *[(f"tpl_member:{i}", lambda i=i: kb_tpl.member_keyboard(_tpl_row().template, i), None) for i in range(3)],
    ("tpl_member_add", lambda: kb_tpl.member_keys_keyboard("tpl:ma:5", "tpl:m:5"), None),
    ("tpl_member_route", lambda: kb_tpl.member_servers_keyboard("tpl:mr:5:1", "tpl:ma:5"), None),
    ("tpl_member_key", lambda: kb_tpl.member_keys_keyboard("tpl:mk:5:1:0123abcd", "tpl:mi:5:1"), None),
    ("tpl_member_servers", lambda: kb_tpl.member_servers_keyboard("tpl:ms:5:1:0123abcd", "tpl:mi:5:1", "relays"), None),
    ("tpl_servers_pick", lambda: kb_tpl.servers_pick_keyboard(
        "0123abcd", [("r1", True), ("fra-2", False)], [None, "r1"], "tpl:ms:5:1:0123abcd"), None),
    ("tpl_new", kb_tpl.new_template_keyboard, None),
    ("tpl_new_editor", lambda: kb_tpl.new_template_keyboard(editor=True), None),
    ("tpl_card_editor", lambda: kb_tpl.template_card_keyboard(_tpl_row(), editor=True), None),
    ("tpl_document_editor", lambda: kb_tpl.document_confirm_keyboard("tpl:t:5", editor=True), KeyTemplateStates.document.state),
    ("mapp_editor", lambda: kb_mapp.editor_cancel_keyboard("tpl:appx:5"), KeyTemplateStates.document.state),
    ("mapp_refused:0", lambda: kb_mapp.refused_keyboard("tpl:newt", "tpl:new", new=True), None),
    ("mapp_refused:5", lambda: kb_mapp.refused_keyboard("tpl:tx:5", "tpl:t:5", new=False), None),
    ("mapp_menu", lambda: kb_mapp.menu_keyboard(MiniAppState()), None),
    ("mapp_menu_own", lambda: kb_mapp.menu_keyboard(MiniAppState("a.example.net", PageCheck(1, ""))), None),
    *[(f"mapp_wizard:{step}:{over}", lambda step=step, over=over: kb_mapp.wait_keyboard(Wizard(step, "a.example.net", 1, 1, over=over)), None)
      for step in ("wait", "leave") for over in (True, False)],
    ("mapp_menu_wizard", lambda: kb_mapp.menu_keyboard(MiniAppState(wizard=Wizard("github", "a.example.net", 1, 1))), None),
    ("mapp_name", kb_mapp.name_keyboard, MiniAppStates.name.state),
    ("mapp_github", lambda: kb_mapp.github_keyboard(sure=True), None),
    *[(f"mapp_dns:{write}", lambda write=write: kb_mapp.dns_keyboard(write=write), None) for write in (True, False)],
    ("mapp_leave", lambda: kb_mapp.leave_keyboard(record=True), None),
    ("mapp_done", kb_mapp.done_keyboard, None),
    ("mapp_closed", lambda: kb_mapp.closed_keyboard("tpl:new"), None),
    ("tpl_document_confirm", lambda: kb_tpl.document_confirm_keyboard("tpl:t:5"), KeyTemplateStates.document.state),
    ("tpl_document_saved", lambda: kb_tpl.document_saved_keyboard(5, 3), None),
    ("tpl_restore", lambda: kb_tpl.template_restore_keyboard(1), None),
    ("tpl_description", lambda: kb_tpl.description_keyboard(_tpl_row().template), None),
    ("tpl_description_confirm", lambda: kb_tpl.description_confirm_keyboard(5), KeyTemplateStates.description.state),
    ("tpl_menu_back", kb_tpl.menu_back_keyboard, None),
    ("tpl_move", lambda: kb_tpl.targets_keyboard(5, [_tpl_row(seeded=True).template], "tpl:mvp"), None),
    ("tpl_delete_default", lambda: kb_tpl.targets_keyboard(5, [_tpl_row(seeded=True).template], "tpl:dd"), None),
    ("tpl_delete_move", lambda: kb_tpl.targets_keyboard(
        5, [_tpl_row(seeded=True).template], "tpl:dmp", label="btn_tpl_delete_move", count=2), None),
    ("tpl_delete_confirm", lambda: kb_tpl.apply_confirm_keyboard(5, 1, delete=True), None),
    ("tpl_input_description", lambda: kb_tpl.description_input_keyboard(_tpl_row().template, "ru"),
     KeyTemplateStates.description.state),
    ("tpl_apply_confirm", lambda: kb_tpl.apply_confirm_keyboard(5), None),
    ("tpl_move_confirm", lambda: kb_tpl.apply_confirm_keyboard(5, 1), None),
    ("tpl_placeholders", lambda: kb_tpl.placeholders_keyboard([Placeholder("city", "Paris")]), None),
    ("tpl_singles", lambda: kb_tpl.singles_keyboard({m: SingleType(m) for m in MEMBERS}), None),
    ("tpl_single", lambda: kb_tpl.single_keyboard(1, SingleType("hysteria2", "admins", "{proto}")), None),
    ("tpl_input_name", lambda: kb_tpl.input_cancel_keyboard("tpl:t:5"), KeyTemplateStates.name.state),
    ("tpl_input_member", lambda: kb_tpl.input_cancel_keyboard("tpl:mi:5:0"), KeyTemplateStates.member_name.state),
    ("tpl_input_ph", lambda: kb_tpl.input_cancel_keyboard("tpl:ph"), KeyTemplateStates.placeholder.state),
    ("tpl_input_single", lambda: kb_tpl.input_cancel_keyboard("tpl:sgm:1"), KeyTemplateStates.single_name.state),
    ("wizard_menu", lambda: wv.menu_keyboard(active=_wrun(), daily=True), None),
    ("wizard_menu_idle", lambda: wv.menu_keyboard(active=None, daily=False), None),
    ("packages_menu", lambda: pv.packages_keyboard(_pkg_host(), [(_relay(agent=True), None)], PackagesSettings()), None),
    ("packages_main", lambda: pv.host_keyboard(_pkg_host(reboot=True), "main"), None),
    ("packages_relay", lambda: pv.host_keyboard(_pkg_host(relay_id=3), "3"), None),
    *[
        (f"packages_notice:{kind}", lambda kind=kind: nv.notice_keyboard(
            PackagesNotice(kind, _pkg_host(reboot=True), PackagesSettings())), None)
        for kind in ("updates", "reboot", "reboot_blocked", "reboot_skipped", "security_due", "security_back")
    ],
    ("packages_notice_event", lambda: nv.notice_keyboard(PackagesEvent("security_moved", 5, "r3", 3, owner="bot")), None),
    ("packages_notice_digest", lambda: nv.notice_keyboard(PackagesDigest(PackagesSettings(), ())), None),
    ("packages_notices", lambda: nv.levels_keyboard(PackagesSettings()), None),
    ("cert_screen_candidate", lambda: cv.screen_keyboard(CertStatus({"adopted": False, "candidate": "example.net"})), None),
    ("cert_screen_adopted", lambda: cv.screen_keyboard(CertStatus({
        "adopted": True, "domain": "example.net",
        "consumers": [{"name": "hysteria", "installed": True, "in_sync": False}],
    })), None),
    ("cert_screen_unavailable", lambda: cv.screen_keyboard(None), None),
    ("cert_screen_ambiguous", lambda: cv.screen_keyboard(CertStatus({
        "adopted": False, "candidate": None, "candidates": ["a.example.net", "b.example.net"],
    })), None),
    ("cert_issue", lambda: cv.issue_keyboard(True), None),
    ("cert_token", lambda: cv.token_keyboard(True), None),
    ("site_screen", lambda: sv.screen_keyboard(SiteStatus({
        "ok": True, "revert_to": "20261126T000000Z-0123456789ab", "pages": ["/", "/a.html"],
    })), None),
    ("site_screen_refused", lambda: sv.screen_keyboard(SiteStatus({"ok": False, "problems": ["x"]})), None),
    ("site_screen_unavailable", lambda: sv.screen_keyboard(None), None),
    ("site_upload", sv.upload_keyboard, SiteStates.archive.state),
    ("site_pages", lambda: sv.pages_keyboard(SiteStatus({"pages": [f"/p{i}.html" for i in range(90)]}), 1), None),
    ("utx_menu", lambda: kb_utx.menu_keyboard(_texts()), None),
    *[(f"utx_group:{group}", lambda group=group: kb_utx.group_keyboard(kb_utx.listed(_texts(), group), group, 1), None)
      for group in (*USER_TEXT_GROUPS, kb_utx.PLACEHOLDERS)],
    *[(f"utx_card:{slot}", lambda slot=slot: kb_utx.card_keyboard(_texts(stored=True)[slot]), None) for slot in SLOTS],
    ("utx_ask", lambda: kb_utx.cancel_keyboard("faq:connect"), UserTextStates.text.state),
    ("utx_save", lambda: kb_utx.save_keyboard("trial_request_rejected_notify"), UserTextStates.text.state),
    ("utx_view", lambda: kb_utx.view_keyboard("faq:connect", "ru"), None),
    ("utx_reset", lambda: kb_utx.reset_keyboard(_texts(stored=True)["faq:server_restart"]), None),
    ("params_menu", lambda: prv.menu_keyboard(_params(drafted=True)), None),
    *[(f"params_group:{group}", lambda group=group: prv.group_keyboard(_params(drafted=True), group), None) for group in GROUPS],
    *[(f"params_card:{param.name}", lambda param=param: prv.card_keyboard(_params(drafted=True), _params(drafted=True).states[param.name]), None)
      for param in CATALOG],
    ("params_ask", lambda: prv.ask_keyboard(CATALOG[0]), ParamStates.value.state),
    ("params_draft", lambda: prv.draft_keyboard(_params(drafted=True)), None),
    ("params_history", lambda: prv.history_screen(_params())[1], None),
    ("modules_env_on", lambda: kb_mod.module_env_on_keyboard("socks5"), None),
    ("wizard_progress", lambda: wv.progress_keyboard(_wrun()), None),
    ("wizard_plan", lambda: wv.plan_keyboard(_wrun()), None),
    ("wizard_final", lambda: wv.final_keyboard(_wrun(), artifact=True), None),
    ("wizard_history", lambda: wv.history_keyboard([_wrun()], 1, True), None),
    ("totp_gate_cancel", totp_gate.gate_cancel_keyboard, None),
    ("totp_gate_resume", lambda: totp_gate.resume_keyboard("admin:module:uninst:xray:x:0123456789ab"), None),
    ("totp_claim_offer", security.claim_offer_keyboard, None),
    ("totp_codes", security.codes_keyboard, None),
]


def _from_wizard(factory: Callable[[], InlineKeyboardMarkup]) -> InlineKeyboardMarkup:
    with nav.origin_scope(nav.WIZARD):
        return factory()


def _pkg_host(*, reboot: bool = False, relay_id: int | None = None) -> HostPackages:
    return HostPackages(host="main" if relay_id is None else "ru1", relay_id=relay_id, checked_at=1766000000, ok=True,
                        security=2, kernel=1, other=3, kernel_security=1, digest="a" * 16, reboot_required=reboot,
                        reboot_reasons=("glibc",) if reboot else ())


def _texts(*, stored: bool = False) -> dict[str, SlotState]:
    """The owner's texts of a new bot; *stored*: every slot has one in both languages and one before it."""
    return {slot.id: SlotState(slot, {
        language: StoredText(slot.id, language, "x", "y", language, 1) for language in ("ru", "en")} if stored else {})
        for slot in SLOTS.values()}


def _params(*, drafted: bool = False) -> ParamsView:
    """Everything .env names and, with *drafted*, a change of everything."""
    states = {}
    for param in CATALOG:
        value = spell(param.default)
        states[param.name] = ParamState(param, raw=value, value=value, factory=value, drafted=drafted, draft=value)
    entry = HistoryEntry(7, NOW, 1, (SettingsChange("ANOMALY_CHECK_INTERVAL", None, "60", "60"),))
    return ParamsView(states, "0123456789abcdef", history=(entry,))


def _wrun() -> WizardRun:
    return WizardRun(
        id=7, mode="update", state="planned", phase="plan", current_step="plan", params={"force": "0"},
        started_by=1, origin="manual", chat_id=1, message_id=2, log_path="", summary="", plan_ready=True,
        active=True, created_at=NOW, updated_at=NOW, finished_at=None, reported_at=None,
    )


# Handlers that only say «устарело»: a button of a CURRENT screen must never land there.
STALE_CATCH_ALLS = {"callbacks.unknown_callback", "admin_relays.stale_relay_callback", "admin_relays.legacy_wizard_relay"}


def _buttons(markup: InlineKeyboardMarkup) -> Iterator[tuple[str, str]]:
    for row in markup.inline_keyboard:
        for button in row:
            if button.url is not None:  # GitHub's own settings (docs/miniapp.md): no handler of ours
                assert button.url.startswith("https://github.com/")
                continue
            assert button.callback_data is not None
            yield button.text, button.callback_data


@pytest.mark.parametrize(("name", "factory", "state"), CASES, ids=[case[0] for case in CASES])
def test_every_admin_button_reaches_a_handler_in_its_state(
    name: str, factory: Callable[[], InlineKeyboardMarkup], state: str | None
) -> None:
    dead = [(text, data) for text, data in _buttons(factory()) if _resolve(data, state) in STALE_CATCH_ALLS]
    assert dead == [], f"{name}: buttons that only hit the stale-callback catch-all: {dead}"


def test_xhttp_profile_back_reaches_the_vless_step() -> None:
    """The dead end the audit found: «Назад» on the XHTTP profile step."""
    assert _resolve("admin:proto:vless:123", _S.waiting_xhttp_profile.state) == "admin.admin_issue_proto_vless"


def test_router_order_matches_app() -> None:
    tree = ast.parse((REPO / "bot" / "app.py").read_text(encoding="utf-8"))
    calls = sorted(
        (node.lineno, node.args[0].value.id)  # type: ignore[attr-defined]
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "include_router"
    )
    names = ["settings" if name == "settings_handler" else name for _, name in calls]
    assert names == [module.__name__.rsplit(".", 1)[-1] for module in ROUTERS]


# ── «Назад» leads to the parent ────────────────────────────────────────────────

BACK_TEXT_KEYS = {"btn_back", "btn_admin_panel", "btn_to_users", "btn_relays_back", "btn_back_to_settings",
                  "btn_to_requests", "btn_to_list", "btn_back_to_user", "btn_aio_back", "btn_ft_back", "btn_ft_more_back"}

# (case, factory, the callback its «Назад» must carry)
PARENTS: list[tuple[str, Callable[[], InlineKeyboardMarkup], str]] = [
    *[(f"group:{group}", lambda group=group: kb.admin_group_keyboard(group), "admin:panel") for group in kb.ADMIN_GROUPS],
    ("requests", lambda: kb.pending_requests_keyboard([_request()]), "admin:grp:people"),
    ("request_detail", lambda: kb.access_request_detail_keyboard(_request()), "admin:reqs"),
    ("request_done", lambda: kb.access_request_detail_keyboard(None), "admin:reqs"),
    ("users", lambda: kb.users_keyboard([_user(UserRole.APPROVED_USER)]), "admin:grp:people"),
    ("user_card", lambda: kb.user_actions_keyboard(_user(UserRole.APPROVED_USER), actor_role=UserRole.SUPERADMIN), "admin:users"),
    ("user_keys", lambda: kb_keys.keys_list_keyboard([_key()], owner_user_id=123, back_data="admin:user:123"), "admin:user:123"),
    ("dashboard", kb.dashboard_keyboard, "admin:grp:mon"),
    ("server_status", kb.server_status_keyboard, "admin:grp:mon"),
    ("announce_batches", lambda: kb.announcement_batches_keyboard([]), "admin:grp:comms"),
    ("utx_menu", lambda: kb_utx.menu_keyboard(_texts()), "admin:grp:comms"),
    ("utx_group", lambda: kb_utx.group_keyboard(kb_utx.listed(_texts(), "faq"), "faq", 1), "utx:menu"),
    ("utx_left", lambda: kb_utx.group_keyboard(kb_utx.listed(_texts(), "stub"), "stub", 0), "utx:menu"),
    ("utx_card", lambda: kb_utx.card_keyboard(_texts(stored=True)["faq:support"]), "utx:g:faq:2"),
    ("utx_card_left", lambda: kb_utx.card_keyboard(_texts()["usage_rules"], from_placeholders=True), "utx:g:stub:0"),
    ("utx_view", lambda: kb_utx.view_keyboard("faq:connect", "ru"), "utx:s:faq:connect"),
    ("maintenance", lambda: kb.maintenance_panel_keyboard(False), "admin:grp:ops"),
    ("modules", lambda: kb_mod.modules_panel_keyboard([]), "admin:grp:infra"),
    ("relays", lambda: kb_rel.relays_list_keyboard([]), "admin:grp:infra"),
    ("relay_card", lambda: kb_rel.relay_card_keyboard(_relay()), "admin:relays"),
    ("resilience", lambda: kb_res.main_keyboard(_resilience()), "admin:relays"),
    ("resilience_nobody", lambda: kb_res.main_keyboard(_resilience(relays=False)), "admin:relays"),
    ("resilience_more", lambda: kb_res.more_keyboard(_resilience()), "admin:ft"),
    ("resilience_places", lambda: kb_res.places_keyboard([_relay()]), "admin:ft:more"),
    ("resilience_numbers", lambda: kb_res.numbers_keyboard(FailoverSettings()), "admin:ft:more"),
    ("resilience_order", lambda: kb_res.order_keyboard([_relay()]), "admin:ft"),
    ("resilience_proxy", lambda: kb_res.proxy_keyboard(on=True, notice=True), "admin:ft:more"),
    ("resilience_checks", kb_res.checks_keyboard, "admin:ft"),
    ("resilience_drill", lambda: kb_res.drill_keyboard([]), "admin:ft"),
    ("resilience_back", kb_res.back_keyboard, "admin:ft"),
    ("servers", lambda: kb_srv.servers_keyboard([_server_view()], subscriptions=True), "admin:aio"),
    ("servers_no_subscriptions", lambda: kb_srv.servers_keyboard([_server_view()], subscriptions=False), "admin:relays"),
    ("server", lambda: kb_srv.server_keyboard(_server_view(), subscriptions=True), "srv:menu"),
    ("server_hide", lambda: kb_srv.hide_keyboard(7, [], ()), "srv:s:7"),
    ("server_close", lambda: kb_srv.close_scope_keyboard(7, "", subscriptions=True), "srv:s:7"),
    ("server_close_report", lambda: kb_srv.close_report_keyboard(7, "all", retry=False, notice=0), "srv:s:7"),
    # Opened from the wizard, the relay screen leads back to it (bot/nav.py).
    ("relays_from_wizard", lambda: _from_wizard(lambda: kb_rel.relays_list_keyboard([])), "wiz:menu"),
    ("relay_card_from_wizard", lambda: _from_wizard(lambda: kb_rel.relay_card_keyboard(_relay())), "admin:relays~w"),
    ("aio_panel", kb_aio.admin_bundles_panel_keyboard, "admin:grp:infra"),
    ("say_menu", lambda: kb_say.info_keyboard(SubscriptionInfo()), "admin:aio"),
    ("rt_menu", lambda: kb_rt.menu_keyboard(_rt_overview()), "admin:aio"),
    ("geo_menu", lambda: kb_geo.menu_keyboard(_geo_overview()), "rt:menu"),
    ("geo_when", lambda: kb_geo.schedule_keyboard(GeoState(), []), "geo:menu"),
    ("geo_own", lambda: kb_geo.own_keyboard([]), "geo:menu"),
    ("geo_own_card", lambda: kb_geo.own_card_keyboard("my-direct"), "geo:own"),
    ("rt_card", _rt_card, "rt:menu"),
    ("rt_way", lambda: kb_rt.way_keyboard(2, "proxy", [], 0), "rt:p:2"),
    ("rt_field", lambda: kb_rt.field_keyboard(2, "dns"), "rt:p:2"),
    ("rt_new", kb_rt.new_keyboard, "rt:menu"),
    ("rt_template", lambda: kb_rt.template_choice_keyboard(_tpl_row().template, []), "tpl:t:5"),
    ("rt_key", lambda: kb_rt.key_rules_keyboard(9), "key:open:9"),
    ("tpl_menu", lambda: kb_tpl.templates_menu_keyboard([_tpl_row()]), "admin:aio"),
    ("tpl_card", lambda: kb_tpl.template_card_keyboard(_tpl_row(count=2)), "tpl:menu"),
    ("tpl_menu_back", kb_tpl.menu_back_keyboard, "tpl:menu"),
    ("mapp_menu", lambda: kb_mapp.menu_keyboard(MiniAppState()), "tpl:menu"),
    ("mapp_done", kb_mapp.done_keyboard, "mapp:menu"),
    ("mapp_refused", lambda: kb_mapp.refused_keyboard("tpl:tx:5", "tpl:t:5", new=False), "tpl:t:5"),
    ("tpl_description", lambda: kb_tpl.description_keyboard(_tpl_row().template), "tpl:t:5"),
    ("tpl_members", lambda: kb_tpl.members_keyboard(_tpl_row().template), "tpl:t:5"),
    ("tpl_member", lambda: kb_tpl.member_keyboard(_tpl_row().template, 1), "tpl:m:5"),
    ("tpl_member_add", lambda: kb_tpl.member_keys_keyboard("tpl:ma:5", "tpl:m:5"), "tpl:m:5"),
    ("tpl_member_route", lambda: kb_tpl.member_servers_keyboard("tpl:mr:5:1", "tpl:ma:5"), "tpl:ma:5"),
    ("tpl_member_key", lambda: kb_tpl.member_keys_keyboard("tpl:mk:5:1:0123abcd", "tpl:mi:5:1"), "tpl:mi:5:1"),
    ("tpl_member_servers", lambda: kb_tpl.member_servers_keyboard("tpl:ms:5:1:0123abcd", "tpl:mi:5:1"), "tpl:mi:5:1"),
    ("tpl_servers_pick", lambda: kb_tpl.servers_pick_keyboard("0123abcd", [("r1", True)], [None], "tpl:ms:5:1:0123abcd"), "tpl:ms:5:1:0123abcd"),
    ("tpl_placeholders", lambda: kb_tpl.placeholders_keyboard([]), "tpl:menu"),
    ("tpl_singles", lambda: kb_tpl.singles_keyboard({m: SingleType(m) for m in MEMBERS}), "tpl:menu"),
    ("tpl_single", lambda: kb_tpl.single_keyboard(1, SingleType("hysteria2")), "tpl:sg"),
    ("warp", lambda: kb_warp.warp_main_keyboard(WarpState(routes_count=2), _split("on")), "admin:grp:infra"),
    ("warp_settings", lambda: kb_warp.warp_settings_keyboard(WarpState(routes_count=2)), "admin:warp"),
    ("warp_replace", lambda: kb_warp.warp_upload_keyboard("admin:warp:settings"), "admin:warp:settings"),
    ("split_panel", lambda: kb_split.warp_split_panel_keyboard([], 0), "admin:warp:settings"),
    ("split_sources", lambda: kb_src.warp_split_sources_keyboard([]), "wsplit:p:0"),
    ("issue_transport", lambda: kb.admin_vless_transport_keyboard(123), "admin:issue:123"),
    ("issue_xhttp_profile", lambda: kb.admin_xhttp_profile_keyboard(123), "admin:proto:vless:123"),
]


@pytest.mark.parametrize(("name", "factory", "parent"), PARENTS, ids=[case[0] for case in PARENTS])
def test_back_leads_to_the_parent(name: str, factory: Callable[[], InlineKeyboardMarkup], parent: str) -> None:
    from i18n import t

    labels = {t(key) for key in BACK_TEXT_KEYS}
    backs = [data for text, data in _buttons(factory()) if text in labels]
    assert backs, f"{name}: no back button"
    assert backs[-1] == parent, f"{name}: «Назад» leads to {backs[-1]}, not to {parent}"


# ── every admin handler checks the role ────────────────────────────────────────

ADMIN_MODULES = [admin, admin_access, admin_dashboard, admin_warp, admin_warp_split, admin_warp_split_ui,
                 admin_warp_split_sources, admin_modules, admin_relays, admin_relay_setup, admin_fallback, admin_maintenance, admin_bundles,
                 admin_subscription_info, admin_site, admin_backup, admin_ipchange, admin_domain, admin_rotation, admin_packages, admin_schedule, admin_params, admin_drift, admin_repair, admin_rescue,
                 admin_servers, admin_routing, admin_geo, admin_key_templates, admin_template_text, admin_key_types,
                 admin_key_type_sources, admin_user_texts, admin_miniapp, admin_resilience]
GUARDS = {"require_superadmin", "require_moderator_or_admin"}


def _calls_a_guard(fn: ast.AST, helpers: dict[str, ast.AST], depth: int = 0) -> bool:
    for node in ast.walk(fn):
        if not isinstance(node, ast.Call):
            continue
        name = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", None)
        if name in GUARDS:
            return True
        if depth < 3 and isinstance(node.func, ast.Name) and name in helpers and _calls_a_guard(helpers[name], helpers, depth + 1):
            return True
    return False


def _handlers(module: object) -> Iterator[ast.AsyncFunctionDef]:
    tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))  # type: ignore[attr-defined]
    for node in tree.body:
        if isinstance(node, ast.AsyncFunctionDef) and any(
            isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute) and getattr(dec.func.value, "id", "") == "router"
            for dec in node.decorator_list
        ):
            yield node


def _functions(module: object, *, deep: bool = True) -> dict[str, ast.AST]:
    """The functions of *module* by name, with those it imports from another handler module — and
    those the other one imports for them."""
    return _functions_of(Path(module.__file__), deep=deep)  # type: ignore[attr-defined]


def _functions_of(path: Path, *, deep: bool) -> dict[str, ast.AST]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: dict[str, ast.AST] = {}
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("bot.handlers."):
            names = {alias.name for alias in node.names}
            source = REPO / (node.module.replace(".", "/") + ".py")
            own = ast.parse(source.read_text(encoding="utf-8"))
            if deep:
                found = _functions_of(source, deep=False) | found
            found |= {n.name: n for n in own.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in names}
    return found | {n.name: n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}


def test_every_admin_handler_checks_the_role() -> None:
    missing = []
    for module in ADMIN_MODULES:
        helpers = _functions(module)
        for handler in _handlers(module):
            if not _calls_a_guard(handler, helpers):
                missing.append(f"{module.__name__}.{handler.name}")
    assert missing == []


def test_no_handler_reacts_to_a_reply_keyboard_label() -> None:
    """A text trigger on a button label is dead code that reacts to whoever types the label
    («Панель модератора:»). The bot sends ONE reply keyboard: the editor of the templates can only
    answer when it was opened from there (docs/miniapp.md)."""
    offenders = []
    for path in (REPO / "bot" / "handlers").glob("*.py"):
        text = path.read_text(encoding="utf-8")
        if "F.text.in_(" in text or "all_variants(" in text:
            offenders.append(path.name)
    assert offenders == []
    using = {p.name for p in (REPO / "bot").rglob("*.py") if re.search(r"ReplyKeyboard(Markup|Builder)", p.read_text(encoding="utf-8"))}
    assert using == {"miniapp.py"}


# ── the admin screens are localized ────────────────────────────────────────────

_CYRILLIC = re.compile(r"[А-Яа-яЁё]")


def _admin_screens() -> dict[str, str]:
    from bot.formatters import dashboard_text, proxy_admin_combined_text, system_diagnostics_text
    from models.dto import ProxyAdminStats, ProxyLifecycleStats, ProxyRuntimeStats
    from repositories.dashboard import KeysSummary, TopUserTraffic, TrafficTotals, TrafficWindows
    from services.dashboard import DashboardSnapshot
    from services.health import HealthCheckItem, build_result

    snapshot = DashboardSnapshot(
        refreshed_at="2026-11-05T09:34:56+00:00",
        users_by_role={"APPROVED_USER": 3, "PENDING_USER": 1, "MODERATOR": 1, "SUPERADMIN": 1},
        new_users_7d=1, new_users_30d=2, users_with_active_keys=2,
        pending_access_requests=1, pending_trial_requests=1,
        keys=KeysSummary(total=3, active=2, xray_active=1, awg_active=1, hysteria2_active=0,
                         expiring_7d=1, expiring_30d=1, stuck=1, avg_per_user=1.5),
        traffic=TrafficTotals(total_bytes=1024, xray_bytes=512, awg_bytes=512, hysteria2_bytes=0, avg_per_key_bytes=341),
        traffic_windows=TrafficWindows(current_hour_utc=500000, bytes_by_days={1: 1, 7: 2, 30: 3, 90: 4, 180: 5, 365: 6}, first_hour_utc=None),
        top_users=[TopUserTraffic(user_id=100, username="user", total_bytes=1024)],
        active_socks5=1, active_mtproto=1, stuck_proxies=1,
        backend_health=(), warp=WarpState(enabled=True, routes_count=2), active_modules=[], last_backup_at=None, db_size_bytes=0,
        audit_count_24h=1, audit_count_7d=2, recent_audit_entries=[{"action": "user_blocked"}], announcements_30d=1,
    )
    lifecycle = ProxyLifecycleStats(1, 1, 0, 1, 1, 0)
    stats = ProxyAdminStats(
        total_accesses=2, active_total=2, active_socks5=1, active_mtproto=1, apply_failed=0, revoked=0, deleted=0,
        pending=0, users_with_active_proxies=1, last_issued_at=None, last_failed_at=None, type_status_counts={},
        mtproto_mode_counts={}, users=(), total_users=0, runtime=ProxyRuntimeStats(socks5_enabled=True, mtproto_enabled=True),
    )
    health = build_result([HealthCheckItem(name="x", status="ok", severity="info", message="Non-root OK")])
    return {
        "dashboard": dashboard_text(snapshot),
        "proxy": proxy_admin_combined_text(lifecycle, stats, module_off=frozenset({"socks5"})),
        "diagnostics": system_diagnostics_text(
            health, disabled_modules=[ProtocolModule("awg", False, disabled_at=NOW)]
        ),
    }


def test_admin_screens_in_english_have_no_cyrillic() -> None:
    with use_locale("en"):
        screens = _admin_screens()
    leaks = {name: _CYRILLIC.findall(text) for name, text in screens.items() if _CYRILLIC.search(text)}
    assert leaks == {}


def test_admin_screens_in_russian_are_unchanged_where_they_were_russian() -> None:
    with use_locale("ru"):
        screens = _admin_screens()
    assert screens["dashboard"].startswith("<b>📊 Дашборд</b>  <i>обновлено 12:34:56 МСК</i>")
    assert "<b>👥 Пользователи</b>" in screens["dashboard"]
    assert screens["proxy"].startswith("<b>Прокси — статус и статистика</b>")
    assert "<b>Отключённые модули:</b>" in screens["diagnostics"]
