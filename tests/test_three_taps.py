"""Every screen of the plan «no console» (docs/zero-cli.md) is at most three taps from the admin
panel, every button on the way is really on the screen before it, and every screen leads back.

What comes by itself — a notice with its own button — is one tap away and is not listed."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace

import pytest
from aiogram.types import InlineKeyboardMarkup
from test_admin_panel_structure import BACK_TEXT_KEYS, STALE_CATCH_ALLS, _buttons, _params, _relay, _resolve, _texts, _wrun
from test_drift_ui import UNIT, _status, _stopped

from bot import fleet_views, nav, param_views, rescue_views
from bot.handlers.relay_watch import watch_screen
from bot.keyboards import admin as kb
from bot.keyboards.admin_bundles import admin_bundles_panel_keyboard, subscription_off_confirm_keyboard, subscription_off_keyboard
from bot.keyboards.admin_modules import modules_panel_keyboard
from bot.keyboards.admin_user_texts import group_keyboard as texts_group_keyboard
from bot.keyboards.admin_user_texts import listed
from bot.keyboards.admin_user_texts import menu_keyboard as texts_menu_keyboard
from bot.keyboards.admin_relays import add_name_keyboard, relay_card_keyboard, relays_list_keyboard
from bot.relay_access_views import relay_access_keyboard
from bot.wizard_views import final_keyboard, menu_keyboard, plan_keyboard
from config.settings_catalog import CATALOG, GROUPS
from i18n import t
from repositories.protocol_modules import ProtocolModule
from services.fleet import Plan, Server
from services.main_watch import WatchView
from services.relay_access import AccessReport
from services.relays import RelayOverview
from services.rescue import RescueStatus
from services.user_texts import GROUPS as TEXT_GROUPS
from services.wizard import parse_status

Factory = Callable[[], InlineKeyboardMarkup]
Hop = tuple[Factory, str]
BACK = {*(t(key) for key in BACK_TEXT_KEYS), t("btn_cancel"), t("btn_cert_back"), t("btn_wizard_back"), t("btn_wizard_cancel")}


def panel() -> InlineKeyboardMarkup:
    return kb.admin_panel_keyboard()


def group(name: str) -> Factory:
    return lambda: kb.admin_group_keyboard(name)


def from_panel(factory: Factory) -> Factory:
    def made() -> InlineKeyboardMarkup:
        with nav.origin_scope(nav.PANEL):
            return factory()

    return made


def wizard() -> InlineKeyboardMarkup:
    return menu_keyboard(active=None, daily=False)


def stopped() -> InlineKeyboardMarkup:
    run, snap = _stopped(), parse_status(_status(UNIT))
    return final_keyboard(run, snap=snap)


def checked() -> InlineKeyboardMarkup:
    run = replace(_wrun(), mode="selfcheck", state="succeeded", phase="execute", active=False)
    snap = parse_status("\n".join(json.dumps(line) for line in (
        {"event": "launched", "phase": "execute"},
        {"event": "item", "level": "red", "key": "perms", "text": "wrong", "fix": ["perms"]},
        {"event": "finished", "outcome": "succeeded", "exit": 0})))
    snap.report = snap.items
    return final_keyboard(run, snap=snap)


SERVERS = (Server(3, "relay1", "3.7.0", "3.8.0"), Server(0, "main", "3.7.0", "3.8.0"))
RELAY = replace(_relay(agent=True), location="external")
relays = from_panel(lambda: relays_list_keyboard([RelayOverview(RELAY, 0)]))
card = from_panel(lambda: relay_card_keyboard(RELAY))


def modules() -> InlineKeyboardMarkup:
    return modules_panel_keyboard([ProtocolModule("awg", False)], frozenset({"awg"}), returnable=frozenset({"awg"}))


def params() -> InlineKeyboardMarkup:
    return param_views.menu_keyboard(_params(drafted=True))


def params_group() -> InlineKeyboardMarkup:
    return param_views.group_keyboard(_params(drafted=True), GROUPS[0])


CARD = next(param for param in CATALOG if param.group == GROUPS[0])


def params_card() -> InlineKeyboardMarkup:
    return param_views.card_keyboard(_params(), _params().states[CARD.name])


def fleet() -> InlineKeyboardMarkup:
    return fleet_views.menu_keyboard(notices=True, relays=True)


def run_plan() -> InlineKeyboardMarkup:
    return plan_keyboard(_wrun())


def texts() -> InlineKeyboardMarkup:
    return texts_menu_keyboard(_texts())


# (the screen, the taps — a screen and its button, the screen's own keyboard)
ROUTES: list[tuple[str, list[Hop], Factory]] = [
    ("parameters", [(panel, "prm:menu")], params),
    ("parameters_group", [(panel, "prm:menu"), (params, f"prm:g:{GROUPS[0]}")], params_group),
    ("parameter", [(panel, "prm:menu"), (params, f"prm:g:{GROUPS[0]}"), (params_group, f"prm:p:{CARD.name}")], params_card),
    ("parameters_draft", [(panel, "prm:menu"), (params, "prm:draft")], lambda: param_views.draft_keyboard(_params(drafted=True))),
    ("parameters_history", [(panel, "prm:menu"), (params, "prm:hist")], lambda: param_views.history_screen(_params())[1]),
    ("texts", [(panel, "admin:grp:comms"), (group("comms"), "utx:menu")], texts),
    *[(f"texts_{name}", [(panel, "admin:grp:comms"), (group("comms"), "utx:menu"), (texts, f"utx:g:{name}:0")],
       lambda name=name: texts_group_keyboard(listed(_texts(), name), name, 0)) for name in (*TEXT_GROUPS, "stub")],
    ("rescue_bot", [(panel, "admin:grp:ops"), (group("ops"), "rsc:menu")], lambda: rescue_views.rescue_keyboard(RescueStatus())),
    ("rescue_token", [(panel, "admin:grp:ops"), (group("ops"), "rsc:menu"),
                      (lambda: rescue_views.rescue_keyboard(RescueStatus()), "rsc:set")], rescue_views.prompt_keyboard),
    ("subscription", [(panel, "admin:grp:infra"), (group("infra"), "admin:aio")], subscription_off_keyboard),
    ("subscription_plan", [(panel, "admin:grp:infra"), (group("infra"), "admin:aio"), (subscription_off_keyboard, "admin:aio:on")], run_plan),
    ("subscription_off", [(panel, "admin:grp:infra"), (group("infra"), "admin:aio"), (admin_bundles_panel_keyboard, "admin:aio:off")],
     subscription_off_confirm_keyboard),
    ("protocol_back", [(panel, "admin:grp:infra"), (group("infra"), "admin:modules"), (modules, "admin:module:back:awg")], run_plan),
    ("fleet", [(panel, "wiz:menu"), (wizard, "flt:menu")], fleet),
    ("fleet_pick", [(panel, "wiz:menu"), (wizard, "flt:menu"), (fleet, "flt:pick")], lambda: fleet_views.pick_keyboard(SERVERS, {3})),
    ("fleet_plan", [(panel, "wiz:menu"), (wizard, "flt:menu"), (fleet, "flt:all")],
     lambda: fleet_views.plan_keyboard(Plan("v3.8.0", SERVERS, 0), {3, 0})),
    ("what_differs", [(panel, "wiz:menu"), (wizard, "wiz:start:update")], stopped),
    ("what_differs_fix", [(panel, "wiz:menu"), (wizard, "wiz:start:update"), (stopped, f"drf:fix:7:{UNIT['hash']}")], run_plan),
    ("selfcheck", [(panel, "wiz:menu"), (wizard, "wiz:start:selfcheck")], checked),
    ("repair", [(panel, "wiz:menu"), (wizard, "wiz:start:selfcheck"), (checked, "rpr:go:7:perms")], run_plan),
    ("relays", [(panel, "admin:relays")], relays),
    ("relay_add", [(panel, "admin:relays"), (relays, "admin:relay:add")], from_panel(lambda: add_name_keyboard("relay2"))),
    ("relay", [(panel, "admin:relays"), (relays, "admin:relay:7")], card),
    ("relay_access", [(panel, "admin:relays"), (relays, "admin:relay:7"), (card, "admin:relay:7:access")],
     from_panel(lambda: relay_access_keyboard(AccessReport("192.0.2.7", 22, "all"), RELAY))),
    ("relay_watch", [(panel, "admin:relays"), (relays, "admin:relay:7"), (card, "rwatch:7")],
     from_panel(lambda: watch_screen(WatchView(RELAY, "off"))[1])),
]


@pytest.mark.parametrize(("name", "hops", "screen"), ROUTES, ids=[name for name, _, _ in ROUTES])
def test_a_screen_is_three_taps_away_and_leads_back(name: str, hops: list[Hop], screen: Factory) -> None:
    assert hops[0][0] is panel and len(hops) <= 3, "farther than three taps from the admin panel"
    for keyboard, data in hops:
        assert data in [str(nav.split(found)[0]) for _, found in _buttons(keyboard())], f"{name}: no button {data}"
        assert _resolve(data, None) not in STALE_CATCH_ALLS, data
    assert BACK & {text for text, _ in _buttons(screen())}, f"{name}: no way back"


def test_what_was_opened_from_the_panel_leads_back_to_it() -> None:
    assert [*_buttons(relays())][-1] == (t("btn_back"), "admin:panel") and [*_buttons(params())][-1] == (t("btn_cert_back"), "admin:panel")
    with nav.origin_scope(nav.PANEL):
        assert nav.split(dict(_buttons(relay_card_keyboard(RELAY)))[t("btn_relays_back")]) == ("admin:relays", nav.PANEL)
