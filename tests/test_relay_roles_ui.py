"""«🧭 Роли и failover» (bot/handlers/admin_relay_roles.py, docs/relay-roles.md) — driven
against the real service of tests/relay_world.py: what each button does, that nothing is
changed before the confirmation and the TOTP gate, and that a topology of external relays
only shows its mode and nothing else to press.
"""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from relay_world import HE2, RU1, RU2, SOCKS_PORT, Roles, roles_world
from test_admin_fallback_ui import FakeCallback, _callbacks, _fsm
from test_fallback_mode import MAIN, ZONE
from test_relay import ADMIN, _settings
from test_relay_admin import MODERATOR

from bot.availability import FULL_AVAILABILITY
from bot.bundles import bundle_config_text
from bot.handlers import admin_relay_roles as ui
from bot.relay_roles import mode_line
from bot.relays import relay_card_text
from i18n import t
from i18n.en import STRINGS as EN
from i18n.ru import STRINGS as RU
from models.enums import KeyBundleKind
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
    return SimpleNamespace(relay_failover=world.failover, users=world.failover.users, totp=None, settings=world.settings, **more)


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


async def test_only_external_relays_show_their_mode(world: Roles) -> None:
    await world.add("he2", HE2, "external")
    text, buttons = _last(await _press(world, ui.roles_panel, "admin:rf"))
    assert t("rf_mode_legacy") in text and t("rf_line_failover_off") in text
    # The names can go to a spare and come back without a relay in Russia; the proxies, the
    # second address and the check from Russia need one.
    assert buttons == ["admin:rf:on", "admin:rf:num", "admin:rf:roles", "admin:relays"]
    assert mode_line(await world.relays_repo.list_all()) == t("rf_mode_legacy")


async def test_a_relay_without_a_role_is_asked_about_first(world: Roles) -> None:
    ru1 = await world.add("ru1", RU1, None)
    text, buttons = _last(await _press(world, ui.roles_panel, "admin:rf"))
    assert t("rf_unknown_ask") in text and "RU" in text, "the country of its address is a hint, not an answer"
    assert buttons[:2] == [f"admin:rf:loc:{ru1.id}:i", f"admin:rf:loc:{ru1.id}:e"]
    text, buttons = _last(await _press(world, ui.role_set, f"admin:rf:loc:{ru1.id}:i"))
    assert (await world.get(ru1.id)).internal and "admin:rf:on" in buttons and t("rf_mode_internal") in text
    assert t("rf_role_internal") in relay_card_text(await world.get(ru1.id), active_keys=0, probe=None)


async def test_nothing_changes_before_the_confirmation(world: Roles) -> None:
    await world.add("ru1", RU1, "internal")
    text, buttons = _last(await _press(world, ui.failover_plan, "admin:rf:on"))
    assert t("rf_err_no_external") in text and buttons == ["admin:rf"], "nothing to confirm"
    await world.add("he2", HE2, "external")
    text, buttons = _last(await _press(world, ui.failover_plan, "admin:rf:on"))
    assert buttons == ["admin:rf:on:ok", "admin:rf"] and "2096/tcp" in text and f"ru1.{ZONE}" in text
    assert t("rf_backup_risk") in text, "the failover adds the backup address too"
    assert not world.sim.requests(RU1, "failover-set") and not world.failover.config.enabled
    done = await _press(world, ui.failover_switch, "admin:rf:on:ok")
    text, buttons = _last(done)
    assert t("rf_done") in text and t("rf_line_failover_on") in text and "admin:rf:off" in buttons
    assert len(done.message.edits) > 2, "a step per relay on the way"
    assert world.sim.requests(RU1, "failover-set")
    text, buttons = _last(await _press(world, ui.failover_off_confirm, "admin:rf:off"))
    assert buttons == ["admin:rf:off:ok", "admin:rf"] and world.failover.config.enabled
    await _press(world, ui.failover_switch, "admin:rf:off:ok")
    assert not world.failover.config.enabled and world.sim.requests(RU1, "failover-off")


async def test_the_return_button_is_there_only_on_a_backup_upstream(world: Roles) -> None:
    ru1 = await world.add("ru1", RU1, "internal")
    await world.add("he2", HE2, "external")
    await world.failover.enable(ADMIN)
    data = f"admin:rf:ret:{ru1.id}"
    assert data not in _last(await _press(world, ui.roles_panel, "admin:rf"))[1]
    world.sim.hosts[RU1].switch("he2")
    world.sim.hosts[RU1].main_dead = "cut"
    await world.status(ru1.id)
    assert _last(await _press(world, ui.roles_panel, "admin:rf"))[1][0] == data
    assert _last(await _press(world, ui.return_confirm, data))[1] == [f"{data}:ok", "admin:rf"]
    text, _ = _last(await _press(world, ui.return_main, f"{data}:ok"))
    assert text.startswith("❌") and world.sim.hosts[RU1].failover["state"]["current"] == "he2"
    world.sim.hosts[RU1].main_dead = ""
    text, buttons = _last(await _press(world, ui.return_main, f"{data}:ok"))
    assert text.startswith("✅") and data not in buttons


async def test_the_proxies_move_with_steps_and_the_message_to_the_users_is_offered(world: Roles) -> None:
    await world.add("ru1", RU1, "internal")
    text, buttons = _last(await _press(world, ui.proxy_panel, "admin:rf:px"))
    assert PX in text and buttons == ["admin:rf:px:on", "admin:rf"]
    assert "без шифрования" in text, "the relay sees the password: said before it is switched on"
    world.sim.hosts[RU1].closed = {SOCKS_PORT}
    text, buttons = _last(await _press(world, ui.proxy_switch, "admin:rf:px:on"))
    assert "❌" in text and buttons == ["admin:rf"] and world.endpoints.socks5().host == MAIN
    await world.settle()
    world.sim.hosts[RU1].closed = set()
    text, buttons = _last(await _press(world, ui.proxy_switch, "admin:rf:px:on"))
    assert PX in text and buttons == ["admin:fb:pxn", "admin:rf:px:off", "admin:rf"]
    assert t("rf_proxy_notice_hint") in text
    await world.settle()
    text, buttons = _last(await _press(world, ui.proxy_switch, "admin:rf:px:off"))
    assert t("rf_proxy_off_done") in text and "admin:rf:px:on" in buttons and world.endpoints.socks5().host == MAIN


async def test_the_thresholds_the_order_and_the_backup(world: Roles) -> None:
    await world.add("ru1", RU1, "internal")
    await world.add("he2", HE2, "external")
    he3 = await world.add("he3", RU2, "external")
    _, buttons = _last(await _press(world, ui.numbers, "admin:rf:num"))
    assert "admin:rf:num:fails:5" in buttons and buttons[-1] == "admin:rf"
    await _press(world, ui.number_set, "admin:rf:num:fails:5")
    assert world.failover.config.fails == 5
    bad = await _press(world, ui.number_set, "admin:rf:num:fails:4")
    assert bad.alerts[-1][1] is True and world.failover.config.fails == 5
    _, buttons = _last(await _press(world, ui.order_up, f"admin:rf:up:{he3.id}"))
    assert buttons[0] == f"admin:rf:up:{he3.id}"
    text, buttons = _last(await _press(world, ui.backup_toggle, "admin:rf:bk"))
    assert t("rf_backup_risk") in text and buttons == ["admin:rf:bk:ok", "admin:rf"]
    assert world.failover.backup_host is None, "what a relay can do with it is said before it is switched on"
    text, _ = _last(await _press(world, ui.backup_toggle, "admin:rf:bk:ok"))
    assert f"ru1.{ZONE}" in text and world.failover.backup_host == f"ru1.{ZONE}"
    await _press(world, ui.backup_toggle, "admin:rf:bk")
    assert world.failover.backup_host is None


async def test_the_check_button_shows_the_report_or_that_nobody_can_check(world: Roles) -> None:
    report: list[RuReport | None] = [None]

    async def run() -> RuReport | None:
        return report[0]

    checks = SimpleNamespace(run=run, last=None)
    text, _ = _last(await _press(world, ui.check_now, "admin:rf:chk", ru_checks=checks))
    assert text == t("rf_ru_nobody")
    report[0] = RuReport("ru1", (), ())
    text, buttons = _last(await _press(world, ui.check_now, "admin:rf:chk", ru_checks=checks))
    assert "ru1" in text and buttons == ["admin:rf:chk", "admin:rf"]


async def test_only_a_superadmin_and_an_old_button_leads_to_the_screen(world: Roles) -> None:
    ru1 = await world.add("ru1", RU1, None)
    denied = await _press(world, ui.role_set, f"admin:rf:loc:{ru1.id}:i", user=MODERATOR)
    assert denied.message.edits == [] and denied.alerts and (await world.get(ru1.id)).location is None
    text, _ = _last(await _press(world, ui.stale_roles_callback, "admin:rf:something:old"))
    assert t("rf_title") in text


async def test_a_change_waits_for_the_totp_code(world: Roles, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every handler that changes something asks require_totp first."""
    asked: list[str] = []

    async def no(*_: Any, action: str, **__: Any) -> bool:
        asked.append(action)
        return False

    monkeypatch.setattr(ui, "require_totp", no)
    ru1 = await world.add("ru1", RU1, None)
    changes = {
        ui.role_set: f"admin:rf:loc:{ru1.id}:i", ui.failover_switch: "admin:rf:on:ok", ui.return_main: f"admin:rf:ret:{ru1.id}:ok",
        ui.number_set: "admin:rf:num:fails:5", ui.order_up: f"admin:rf:up:{ru1.id}", ui.proxy_switch: "admin:rf:px:on",
        ui.backup_toggle: "admin:rf:bk:ok", ui.names_home: f"admin:rf:home:{ru1.id}",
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
    used = set(re.findall(r"""["']((?:btn_)?rf_[a-z0-9_]+)["']""", source))
    prefixes = set(re.findall(r"""f["']((?:btn_)?rf_[a-z0-9_]+_)\{""", source))
    defined = {key for key in RU if re.match(r"(btn_)?rf_", key)}
    assert defined == {key for key in EN if re.match(r"(btn_)?rf_", key)}
    assert used - defined == set()
    assert {key for key in defined - used if not key.startswith(tuple(prefixes))} == set()


def test_the_states_and_stages_a_relay_may_report_have_words() -> None:
    """scripts/vpn-relay-failover is the source of both."""
    helper = (Path(__file__).resolve().parents[1] / "scripts" / "vpn-relay-failover").read_text(encoding="utf-8")
    for status in ("ok", "failing", "network", "waiting", "dead", "switch_failed"):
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
