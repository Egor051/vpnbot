"""«🛡 Отказоустойчивость» (bot/handlers/admin_resilience.py, docs/failover.md) — driven
against the real services of tests/relay_world.py: what the one screen says and what each button
does, that nothing is changed before the confirmation and the TOTP gate, that the buttons of the
two screens it replaced lead to it and change nothing. The drill's run: tests/test_relay_drill.py,
«если упадёт …»: tests/test_failover_outlook.py.
"""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from relay_world import HE2, RU1, RU2, SOCKS_PORT, Roles, drills, roles_world
from test_admin_fallback_ui import FakeCallback, _callbacks, _fsm
from test_fallback_mode import MAIN, ORIGIN, ZONE
from test_relay import ADMIN, _settings
from test_relay_admin import MODERATOR

from bot.availability import FULL_AVAILABILITY
from bot.bundles import bundle_config_text
from bot.handlers import admin_fallback, admin_resilience as ui
from bot.relays import relay_card_text
from bot.resilience import relays_list_line
from i18n import t
from i18n.en import STRINGS as EN
from i18n.ru import STRINGS as RU
from models.enums import KeyBundleKind
from services.failover_start import FailoverStart
from services.relay_failover_monitor import RuReport

pytestmark = pytest.mark.timeout(60)
PX = f"px.{ZONE}"


@pytest.fixture
async def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    async def yes(*_: Any) -> bool:
        return True

    monkeypatch.setattr(ui, "ensure_private_callback", yes)
    world = await roles_world(tmp_path)
    yield world
    await world.close()


def _services(world: Roles, **more: Any) -> Any:
    more.setdefault("failover_start", FailoverStart(world.failover))
    return SimpleNamespace(relay_failover=world.failover, fallback=world.service, users=world.failover.users, totp=None,
                           settings=world.settings, relay_drill=drills(world), **more)


async def _press(world: Roles, handler: Any, data: str, *, user: int = ADMIN, **more: Any) -> FakeCallback:
    callback = FakeCallback(data)
    callback.from_user.id = user
    args = [callback, _services(world, **more)]
    if "state" in handler.__annotations__:
        args.insert(1, _fsm())
    await handler(*args)
    return callback


def _last(callback: FakeCallback) -> tuple[str, list[str]]:
    text, markup = callback.message.edits[-1]
    return text, _callbacks(markup) if markup is not None else []


async def _origin(world: Roles, *names: str) -> None:
    """The DNS half set up: the origin and the names the bot switches."""
    await world.service.prepare_origin(ADMIN, ORIGIN)
    for name in names:
        world.cf.add(name, MAIN)
        await world.service.add_name(ADMIN, name)
    await world.failover.refresh()


async def test_without_a_relay_there_is_nothing_to_switch(world: Roles) -> None:
    text, buttons = _last(await _press(world, ui.resilience_panel, "admin:ft"))
    assert t("ft_nobody") in text and buttons == ["admin:relays"]


async def test_only_relays_abroad(world: Roles) -> None:
    await world.add("he2", HE2, "external")
    text, buttons = _last(await _press(world, ui.resilience_panel, "admin:ft"))
    assert t("ft_state_waiting") in text and t("ft_if_main") in text and t("ft_if_relay", name="he2") in text
    # Nothing to press: what the bot waits for, and the setting it is in. The check from Russia and
    # the drill need a relay there.
    assert f"{t('ft_when')}\n• {t('ft_need_internal')}" in text
    assert buttons == ["admin:ft:setup", "admin:ft:off", "admin:ft:more", "admin:ft", "admin:relays"]


async def test_the_screen_says_where_everything_goes_now_and_what_happens_next(world: Roles) -> None:
    he2 = await world.add("he2", HE2, "external")
    ru1 = await world.add("ru1", RU1, "internal")
    await _origin(world, ZONE)
    await world.failover.enable(ADMIN)
    text, buttons = _last(await _press(world, ui.resilience_panel, "admin:ft"))
    assert t("ft_state_on") in text and t("ft_now_names_main", count=1) in text
    assert t("ft_now_direct", icon="🏠", name="ru1", ip=f"<code>{MAIN}</code>") in text
    assert t("ft_if_main_relay_moves", name="ru1", spare="he2", minutes=2) in text
    assert buttons == ["admin:ft:off", "admin:ft:chk", "admin:ft:drill", "admin:ft:more", "admin:ft", "admin:relays"]
    # The relay went to the spare: the ADDRESS says so, and the button that returns it is there.
    world.sim.hosts[RU1].switch("he2")
    await world.status(ru1.id)
    text, buttons = _last(await _press(world, ui.resilience_panel, "admin:ft"))
    assert t("ft_now_via", icon="🏠", name="ru1", via="he2", ip=f"<code>{HE2}</code>") in text
    assert f"admin:ft:ret:{ru1.id}" in buttons and t("ft_if_user_main", name="ru1", spare="") not in text
    # So did the names.
    assert (await world.service.enable(ADMIN)).complete
    text, buttons = _last(await _press(world, ui.resilience_panel, "admin:ft"))
    assert "<b>he2</b>" in text and "admin:ft:back" in buttons and t("ft_if_acting_alone") in text
    overview, dns = await world.failover.overview(ADMIN), await world.service.overview(ADMIN)
    assert relays_list_line(overview, dns) == t("ft_line_away", spare=he2.name)
    assert len(text) < 4096


async def test_half_of_it_is_never_called_on(world: Roles) -> None:
    await world.add("he2", HE2, "external")
    await world.add("ru1", RU1, "internal")
    await world.failover.enable(ADMIN)
    text, buttons = _last(await _press(world, ui.resilience_panel, "admin:ft"))
    assert t("ft_state_no_dns") in text and buttons[:2] == ["admin:ft:setup", "admin:ft:off"]
    assert f"{t('ft_when')}\n• {t('ft_need_origin')}" in text
    overview, dns = await world.failover.overview(ADMIN), await world.service.overview(ADMIN)
    assert relays_list_line(overview, dns) == t("ft_line_half")


async def test_a_switch_that_is_not_finished_offers_to_finish_it(world: Roles) -> None:
    await world.add("he2", HE2, "external")
    await _origin(world, ZONE, f"www.{ZONE}")
    await world.failover.enable(ADMIN)
    world.cf.fail_writes.add(f"www.{ZONE}")
    await world.service.enable(ADMIN)
    text, buttons = _last(await _press(world, ui.resilience_panel, "admin:ft"))
    assert t("ft_now_names_partial", count=1) in text and "admin:ft:retry" in buttons and "admin:ft:back" in buttons


async def test_the_advanced_screen_has_every_setting(world: Roles) -> None:
    await world.add("he2", HE2, "external")
    await world.add("ru1", RU1, "internal")
    await _origin(world, ZONE)
    text, buttons = _last(await _press(world, ui.resilience_more, "admin:ft:more"))
    assert ORIGIN in text and t("rf_line_backup_off") in text and t("ft_more_title") in text
    assert set(buttons) == {
        "admin:ft:num", "admin:ft:loc", "admin:ft:names", "admin:ft:token", "admin:ft:addr:main", "admin:ft:addr:spare",
        "admin:ft:origin", "admin:ft:direct", "admin:ft:bk", "admin:ft:subfb", "admin:ft:px", "admin:ft:pf", "admin:ft:go",
        "admin:ft:setup", "admin:ft"}
    assert len(text) < 4096


async def test_a_relay_without_a_role_is_asked_about_first(world: Roles) -> None:
    ru1 = await world.add("ru1", RU1, None)
    text, buttons = _last(await _press(world, ui.resilience_panel, "admin:ft"))
    assert t("rf_unknown_ask") in text and "RU" in text, "the country of its address is a hint, not an answer"
    assert buttons[:2] == [f"admin:ft:loc:{ru1.id}:i", f"admin:ft:loc:{ru1.id}:e"]
    text, buttons = _last(await _press(world, ui.place_set, f"admin:ft:loc:{ru1.id}:i"))
    assert (await world.get(ru1.id)).internal and "🏠 ru1" in text and t("ft_need_external") in text
    assert buttons[:2] == ["admin:relay:add", "admin:ft:off"]
    assert t("rf_role_internal") in relay_card_text(await world.get(ru1.id), active_keys=0, probe=None)


async def test_nothing_changes_before_the_confirmation(world: Roles) -> None:
    await world.add("ru1", RU1, "internal")
    text, buttons = _last(await _press(world, ui.failover_plan, "admin:ft:on"))
    assert t("rf_err_no_external") in text and buttons == ["admin:ft"], "nothing to confirm"
    await world.add("he2", HE2, "external")
    text, buttons = _last(await _press(world, ui.failover_plan, "admin:ft:on"))
    assert buttons == ["admin:ft:on:ok", "admin:ft"] and "2096/tcp" in text and f"ru1.{ZONE}" in text
    assert t("rf_backup_risk") in text, "the failover adds the backup address too"
    assert not world.sim.requests(RU1, "failover-set") and not world.failover.config.enabled
    done = await _press(world, ui.failover_switch, "admin:ft:on:ok")
    text, buttons = _last(done)
    assert t("rf_done") in text and t("ft_state_no_dns") in text and "admin:ft:off" in buttons
    assert len(done.message.edits) > 2, "a step per relay on the way"
    assert world.sim.requests(RU1, "failover-set")
    text, buttons = _last(await _press(world, ui.failover_off_confirm, "admin:ft:off"))
    assert buttons == ["admin:ft:off:ok", "admin:ft"] and world.failover.config.enabled
    await _press(world, ui.failover_switch, "admin:ft:off:ok")
    assert not world.failover.config.enabled and world.sim.requests(RU1, "failover-off")


async def test_the_button_is_there_only_after_the_admin_switched_it_off(world: Roles) -> None:
    """Off, waiting, half on, on: «▶️ Включить» is for the first one only."""
    async def seen() -> tuple[str, list[str], str]:
        text, buttons = _last(await _press(world, ui.resilience_panel, "admin:ft"))
        line = relays_list_line(await world.failover.overview(ADMIN), await world.service.overview(ADMIN))
        return text, buttons, line

    await world.add("he2", HE2, "external")
    await world.add("ru1", RU1, "internal")
    text, buttons, line = await seen()
    assert t("ft_state_waiting") in text and t("ft_soon") in text and "admin:ft:on" not in buttons and line == t("ft_line_waiting")
    await _press(world, ui.failover_switch, "admin:ft:off:ok")
    text, buttons, line = await seen()
    assert t("ft_state_off") in text and t("ft_when") not in text and t("ft_soon") not in text
    assert buttons[0] == "admin:ft:on" and "admin:ft:off" not in buttons and line == t("ft_line_off")
    await _press(world, ui.failover_switch, "admin:ft:on:ok")
    await _origin(world, ZONE)
    text, buttons, line = await seen()
    assert t("ft_state_half_relays") in text and t("ft_soon") in text and buttons[0] == "admin:ft:off" and line == t("ft_line_half")
    await world.failover.enable(None)
    text, buttons, line = await seen()
    assert t("ft_state_on") in text and t("ft_soon") not in text and buttons[0] == "admin:ft:off" and line == t("ft_line_on")


async def test_on_with_nothing_to_switch_on_yet_hands_it_back_to_the_bot(world: Roles) -> None:
    """After «⏹ Выключить» the button is never a dead end: the bot may do it by itself again."""
    await world.add("ru1", RU1, "internal")
    await _press(world, ui.failover_switch, "admin:ft:off:ok")
    text, buttons = _last(await _press(world, ui.failover_plan, "admin:ft:on"))
    assert t("rf_err_no_external") in text and t("rf_plan_later") in text and buttons == ["admin:ft:on:ok", "admin:ft"]
    text, buttons = _last(await _press(world, ui.failover_switch, "admin:ft:on:ok"))
    assert text.startswith(t("rf_auto_allowed")) and t("ft_need_external") in text and buttons[0] == "admin:relay:add"
    assert world.failover.config.off is False and not world.failover.config.enabled
    assert world.audit.actions()[-1] == "relay_failover_auto_allowed"


async def test_a_relay_to_update_is_one_tap_away(world: Roles) -> None:
    await world.add("he2", HE2, "external")
    ru1 = await world.add("ru1", RU1, "internal", agent="13")
    text, buttons = _last(await _press(world, ui.resilience_panel, "admin:ft"))
    assert "13" in text and buttons[:2] == [f"admin:relay:{ru1.id}", "admin:ft:off"]


async def test_the_return_button_is_there_only_on_a_backup_upstream(world: Roles) -> None:
    ru1 = await world.add("ru1", RU1, "internal")
    await world.add("he2", HE2, "external")
    await world.failover.enable(ADMIN)
    data = f"admin:ft:ret:{ru1.id}"
    assert data not in _last(await _press(world, ui.resilience_panel, "admin:ft"))[1]
    world.sim.hosts[RU1].switch("he2")
    world.sim.hosts[RU1].main_dead = "cut"
    await world.status(ru1.id)
    assert data in _last(await _press(world, ui.resilience_panel, "admin:ft"))[1]
    assert _last(await _press(world, ui.return_confirm, data))[1] == [f"{data}:ok", "admin:ft"]
    text, _ = _last(await _press(world, ui.return_main, f"{data}:ok"))
    assert text.startswith("❌") and world.sim.hosts[RU1].failover["state"]["current"] == "he2"
    world.sim.hosts[RU1].main_dead = ""
    text, buttons = _last(await _press(world, ui.return_main, f"{data}:ok"))
    assert text.startswith("✅") and data not in buttons


async def test_the_proxies_move_with_steps_and_the_message_to_the_users_is_offered(world: Roles) -> None:
    await world.add("ru1", RU1, "internal")
    text, buttons = _last(await _press(world, ui.proxy_panel, "admin:ft:px"))
    assert PX in text and buttons == ["admin:ft:px:on", "admin:ft:more"]
    assert "без шифрования" in text, "the relay sees the password: said before it is switched on"
    world.sim.hosts[RU1].closed = {SOCKS_PORT}
    text, buttons = _last(await _press(world, ui.proxy_switch, "admin:ft:px:on"))
    assert "❌" in text and buttons == ["admin:ft:more"] and world.endpoints.socks5().host == MAIN
    await world.settle()
    world.sim.hosts[RU1].closed = set()
    text, buttons = _last(await _press(world, ui.proxy_switch, "admin:ft:px:on"))
    assert PX in text and buttons == ["admin:ft:pxn", "admin:ft:px:off", "admin:ft:more"]
    assert t("rf_proxy_notice_hint") in text
    await world.settle()
    text, buttons = _last(await _press(world, ui.proxy_switch, "admin:ft:px:off"))
    assert t("rf_proxy_off_done") in text and "admin:ft:px:on" in buttons and world.endpoints.socks5().host == MAIN


async def test_the_thresholds_the_order_and_the_backup(world: Roles) -> None:
    await world.add("ru1", RU1, "internal")
    await world.add("he2", HE2, "external")
    he3 = await world.add("he3", RU2, "external")
    _, buttons = _last(await _press(world, ui.numbers, "admin:ft:num"))
    assert "admin:ft:num:fails:5" in buttons and buttons[-1] == "admin:ft:more"
    await _press(world, ui.number_set, "admin:ft:num:fails:5")
    assert world.failover.config.fails == 5
    bad = await _press(world, ui.number_set, "admin:ft:num:fails:4")
    assert bad.alerts[-1][1] is True and world.failover.config.fails == 5
    _, buttons = _last(await _press(world, ui.order_up, f"admin:ft:up:{he3.id}"))
    assert buttons[0] == f"admin:ft:up:{he3.id}"
    text, buttons = _last(await _press(world, ui.backup_toggle, "admin:ft:bk"))
    assert t("rf_backup_risk") in text and buttons == ["admin:ft:bk:ok", "admin:ft:more"]
    assert world.failover.backup_host is None, "what a relay can do with it is said before it is switched on"
    text, _ = _last(await _press(world, ui.backup_toggle, "admin:ft:bk:ok"))
    assert f"ru1.{ZONE}" in text and world.failover.backup_host == f"ru1.{ZONE}"
    await _press(world, ui.backup_toggle, "admin:ft:bk")
    assert world.failover.backup_host is None


async def test_the_check_button_shows_the_report_or_that_nobody_can_check(world: Roles) -> None:
    report: list[RuReport | None] = [None]

    async def run() -> RuReport | None:
        return report[0]

    checks = SimpleNamespace(run=run, last=None)
    text, _ = _last(await _press(world, ui.check_now, "admin:ft:chk", ru_checks=checks))
    assert text == t("rf_ru_nobody")
    report[0] = RuReport("ru1", (), ())
    text, buttons = _last(await _press(world, ui.check_now, "admin:ft:chk", ru_checks=checks))
    assert "ru1" in text and buttons == ["admin:ft:chk", "admin:ft"]


async def test_only_a_superadmin(world: Roles) -> None:
    ru1 = await world.add("ru1", RU1, None)
    denied = await _press(world, ui.place_set, f"admin:ft:loc:{ru1.id}:i", user=MODERATOR)
    assert denied.message.edits == [] and denied.alerts and (await world.get(ru1.id)).location is None


# Every button the two screens before this one had, changing ones first.
OLD_BUTTONS = [
    "admin:rf:on:ok", "admin:rf:off:ok", "admin:rf:loc:{ru1}:e", "admin:rf:ret:{ru1}:ok", "admin:rf:num:fails:5", "admin:rf:up:{he2}",
    "admin:rf:px:on", "admin:rf:bk:ok", "admin:rf:home:{ru1}", "admin:rf", "admin:rf:roles", "admin:rf:something",
    "admin:fb:on:ok", "admin:fb:off:ok", "admin:fb:retry", "admin:fb:on:names", "admin:fb:tok:del", "admin:fb:nrm:1", "admin:fb:origin:sug",
    "admin:fb:subfb", "admin:fb:pxn:ok", "admin:fb:auto", "admin:fb:hub:{he2}", "admin:fb:unhub:{he2}", "admin:fb", "admin:fb:set",
    "admin:ft:something:old", "admin:ft:num:fails",
]


async def test_the_buttons_of_the_two_old_screens_lead_here_and_change_nothing(world: Roles) -> None:
    he2, ru1 = await world.add("he2", HE2, "external"), await world.add("ru1", RU1, "internal")
    await _origin(world, ZONE)
    before = (world.failover.config, len(world.sim.calls), len(world.audit.rows), await world.service.view())
    handlers = [h for router in (admin_fallback.router, ui.router) for h in router.callback_query.handlers]
    for old in OLD_BUTTONS:
        data = old.format(he2=he2.id, ru1=ru1.id)
        event = FakeCallback(data)
        # The first handler whose filter takes it, as the dispatcher finds it.
        taken = next(h.callback for h in handlers if all(f.magic is not None and f.magic.resolve(event) for f in h.filters))  # type: ignore[union-attr]
        assert taken is ui.stale_resilience_callback, data
        callback = await _press(world, taken, data)
        assert t("ft_title") in _last(callback)[0], data
        assert callback.alerts[-1][0] == (t("action_stale") if data.startswith("admin:ft") else t("ft_old_button")), data
    assert (world.failover.config, len(world.sim.calls), len(world.audit.rows), await world.service.view()) == before


def test_the_sections_last_handler_comes_after_the_names_own() -> None:
    """It takes every callback of the section, so the names' router has to be asked first."""
    app = (Path(__file__).resolve().parents[1] / "bot/app.py").read_text(encoding="utf-8")
    assert app.index("include_router(admin_fallback.router)") < app.index("include_router(admin_resilience.router)")


async def test_a_change_waits_for_the_totp_code(world: Roles, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every handler that changes something asks require_totp first."""
    asked: list[str] = []

    async def no(*_: Any, action: str, **__: Any) -> bool:
        asked.append(action)
        return False

    monkeypatch.setattr(ui, "require_totp", no)
    ru1 = await world.add("ru1", RU1, None)
    changes = {
        ui.place_set: f"admin:ft:loc:{ru1.id}:i", ui.failover_switch: "admin:ft:on:ok", ui.return_main: f"admin:ft:ret:{ru1.id}:ok",
        ui.number_set: "admin:ft:num:fails:5", ui.order_up: f"admin:ft:up:{ru1.id}", ui.proxy_switch: "admin:ft:px:on",
        ui.backup_toggle: "admin:ft:bk:ok", ui.names_home: f"admin:ft:home:{ru1.id}", ui.drill_start: f"admin:ft:drill:{ru1.id}:9:ok",
    }
    before = world.failover.config
    for handler, data in changes.items():
        assert (await _press(world, handler, data)).message.edits == [], data
    assert asked == ["relay_failover"] * len(changes)
    assert world.failover.config == before and (await world.get(ru1.id)).location is None


def test_every_text_of_the_section_exists_and_is_used() -> None:
    """A key built at run time (``rf_stage_…``) is a KeyError in front of the admin when it
    is missing, and nothing else notices one nobody shows."""
    root = Path(__file__).resolve().parents[1]
    source = "\n".join(
        path.read_text(encoding="utf-8") for folder in ("bot", "services") for path in sorted((root / folder).rglob("*.py")))
    not_texts = {"fb_unchecked_on", "fb_unchecked_setup", "fb_err_not_configured", "drill_keyboard"}  # data keys, a code, a name
    used = set(re.findall(r"""["']((?:btn_)?(?:rf|ft|fb|drill)_[a-z0-9_]+)["']""", source))
    prefixes = set(re.findall(r"""f["']((?:btn_)?(?:rf|ft|fb|drill)_[a-z0-9_]+_)\{""", source))
    defined = {key for key in RU if re.match(r"(btn_)?(rf|ft|fb|drill)_", key)}
    assert defined == {key for key in EN if re.match(r"(btn_)?(rf|ft|fb|drill)_", key)}
    assert used - defined - not_texts == set()
    assert {key for key in defined - used if not key.startswith(tuple(prefixes))} == set()


def test_the_states_and_stages_a_relay_may_report_have_words() -> None:
    """scripts/vpn-relay-failover is the source of both."""
    helper = (Path(__file__).resolve().parents[1] / "scripts" / "vpn-relay-failover").read_text(encoding="utf-8")
    for status in ("failing", "network", "waiting", "dead", "switch_failed"):
        assert f'"{status}"' in helper and f"rf_status_{status}" in RU, status
    for stage in ("dns", "tcp", "tls", "cert", "http", "cut"):
        assert f'"{stage}"' in helper and f"rf_stage_{stage}" in RU, stage


def test_the_card_shows_the_second_url_only_when_there_is_one(tmp_path: Path) -> None:
    settings = _settings(tmp_path, hysteria2_sni="sub.example.net", subscription_public_port=2096)
    bundle = SimpleNamespace(token="tok", label="b", kind=KeyBundleKind.EXTENDED, display_no=1, note=None, id=1)
    second = "https://ru1.example.net:2096/sub/tok"
    assert second in bundle_config_text(bundle, settings, FULL_AVAILABILITY, backup_host="ru1.example.net")  # type: ignore[arg-type]
    plain = bundle_config_text(bundle, settings, FULL_AVAILABILITY)  # type: ignore[arg-type]
    assert t("bundle_config_backup") not in plain and "https://sub.example.net:2096/sub/tok" in plain
    same = bundle_config_text(bundle, settings, FULL_AVAILABILITY, backup_host="sub.example.net")  # type: ignore[arg-type]
    assert same == plain, "the same address twice is not a second one"
