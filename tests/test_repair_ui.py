"""«🔧 Починить» in the bot (docs/repair.md): services/repair.py, bot/repair_views.py and the buttons
of bot/handlers/admin_repair.py, on a wizard that records what it is asked to run (the repairs
themselves: tests/test_wizard_repair_mode.py), and the report a repair shows again."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_admin_fallback_ui import FakeCallback, _callbacks
from test_drift_ui import Wizard, _status
from test_settings_params import ADMIN, Store, Totp, Users, _fsm, _run

from bot.handlers import admin_repair
from bot.repair_views import MAX_UNIT_ROWS, report_rows
from bot.wizard_notifier import TelegramWizardNotifier
from bot.wizard_views import final_keyboard, final_text
from config.settings import LEGACY_RELAY_ENV_VARS
from i18n import t
from i18n.en import STRINGS as EN
from i18n.ru import STRINGS as RU
from models.dto import WizardRun
from services.repair import SCREENS, RepairService, offers
from services.settings_param import decode
from services.wizard import MAX_REPAIR_CHAIN, MAX_REPORT_BYTES, FailedUnit, Item, StatusSnapshot, WizardService, parse_status, replaced
from services.wizard_modes import REPAIR_ACTIONS

XRAY = {"unit": "xray.service", "class": "managed", "why": ["exited with 1"]}
CUPS = {"unit": "cups.service", "class": "foreign", "why": ["no <printer>"]}
SSHD = {"unit": "ssh.service", "class": "protected", "why": []}
WARP = {"unit": "warp-routes.service", "class": "warp", "why": []}


def _item(level: str, key: str, *fix: str, units: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {"event": "item", "level": level, "key": key, "text": f"{key} says {level}", "fix": list(fix), **({"units": units} if units else {})}


def _text(*events: dict[str, Any], outcome: str = "succeeded") -> str:
    return "\n".join(json.dumps(line) for line in ({"event": "launched", "phase": "execute"}, *events,
                                                   {"event": "finished", "outcome": outcome, "phase": "execute"}))


def _report(*events: dict[str, Any]) -> StatusSnapshot:
    snap = parse_status(_text(*events))
    snap.report = snap.items
    return snap


def _done(mode: str = "selfcheck", **kw: Any) -> WizardRun:
    return _run(**{"id": 7, "mode": mode, "params": {}, "state": "succeeded", "active": False, **kw})


class Warp:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.state = "on"

    async def restart(self) -> None:
        self.calls.append("restart")

    async def restart_routes(self) -> None:
        self.calls.append("restart_routes")

    async def disable(self) -> None:
        self.calls.append("disable")

    async def status(self) -> Any:
        return SimpleNamespace(intended_state=self.state)


class Asking(Wizard):
    def add_tick_hook(self, hook: Any) -> None:
        self.hook = hook


class World:
    def __init__(self, tmp_path: Path) -> None:
        self.wizard, self.warp = Asking(Store()), Warp()
        self.repair = RepairService(users=Users(), wizard=self.wizard, warp=self.warp, split=self.warp,  # type: ignore[arg-type]
                                    answer_dir=tmp_path / "answers")
        self.services = SimpleNamespace(repair=self.repair, wizard=self.wizard, users=Users(), totp=Totp(), settings=None)

    def report(self, *events: dict[str, Any], mode: str = "selfcheck") -> tuple[WizardRun, StatusSnapshot]:
        self.wizard.runs[7] = (_done(mode), _report(*events))
        return self.wizard.runs[7]

    async def press(self, data: str) -> FakeCallback:
        callback = FakeCallback(data)
        for handler in admin_repair.router.callback_query.handlers:
            if (await handler.check(callback))[0]:
                code = handler.callback.__code__
                kwargs: dict[str, Any] = {"services": self.services}
                if "state" in code.co_varnames[:code.co_argcount]:
                    kwargs["state"] = _fsm()
                await handler.callback(callback, **kwargs)
                return callback
        raise AssertionError(f"no handler for {data}")


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    async def yes(*_: Any) -> bool:
        return True

    monkeypatch.setattr(admin_repair, "ensure_private_callback", yes)
    monkeypatch.setattr(admin_repair, "require_superadmin", yes)
    return World(tmp_path)


# ── the buttons under a report ────────────────────────────────────────────────


def test_every_action_has_its_button_in_both_languages() -> None:
    for strings in (RU, EN):
        for action in REPAIR_ACTIONS:
            assert f"btn_repair_{action}" in strings or action in ("unit_start", "unit_reset"), action
        for cls in ("managed", "warp", "protected", "foreign"):
            assert f"repair_unit_{cls}" in strings


def test_the_buttons_follow_the_items_the_red_ones_first(world: World) -> None:
    run, snap = world.report(
        _item("yellow", "disk", "disk"), _item("green", "perms", "perms"), _item("red", "listeners", "ufw"),
        _item("red", "failed_units", units=[XRAY, CUPS, SSHD]), _item("yellow", "cert:x", "cert"), _item("yellow", "reboot", "reboot"),
        _item("yellow", "core:xray", "core"), _item("yellow", "core:hysteria", "core"), _item("yellow", "legacy_env", "legacy_env"),
        _item("yellow", "netplan"))
    assert _callbacks(final_keyboard(run, snap=snap))[:10] == [
        "rpr:us:7:0", "rpr:unit:7:1", "rpr:unit:7:2", "rpr:go:7:ufw", "rpr:go:7:disk", "cert:menu", "wiz:start:reboot", "core:menu",
        "rpr:env:7", "wiz:log:7"]


async def test_the_address_netplan_would_bring_back_is_an_ip_change(world: World) -> None:
    stale = {**_item("red", "netplan", "netplan"), "msg": "netplan_stale",
             "args": {"iface": "eth0", "file": "50.yaml", "old": "192.0.2.10", "new": "198.51.100.20"}}
    run, snap = world.report(stale)
    assert _callbacks(final_keyboard(run, snap=snap))[0] == "rpr:net:7"
    await world.press("rpr:net:7")
    assert world.wizard.started[-1][:2] == ("ipchange", {"old": "192.0.2.10", "new": "198.51.100.20"})
    for bad in ({}, {"old": "192.0.2.10", "new": "192.0.2.10"}, {"old": "x", "new": "198.51.100.20"}):
        world.report({**stale, "args": bad})
        callback = await world.press("rpr:net:7")
        assert callback.alerts and len(world.wizard.started) == 1


def test_the_safe_repairs_share_a_button_and_warp_has_one() -> None:
    snap = _report(_item("red", "perms", "perms"), _item("yellow", "helpers", "helpers"), _item("red", "warp", "warp_routes"),
                   _item("red", "warp:rule", "warp_routes"), _item("red", "failed_units", units=[WARP]))
    assert [offer.what for offer in offers(snap.report)] == ["safe", "warp_routes"]
    alone = _report(_item("yellow", "helpers", "helpers"))
    assert [offer.what for offer in offers(alone.report)] == ["helpers"]


def test_a_report_of_an_older_helper_and_junk_give_no_buttons() -> None:
    raw = [{"event": "item", "level": "red", "key": "perms", "text": "x"},
           {"event": "item", "level": "red", "key": "x", "text": "x", "fix": ["rm -rf /", 5, "unit_start", "made_up"],
            "units": [{"unit": 5, "class": "managed"}, {"unit": "a.service", "class": "mine"}, "x"]},
           {"event": "item", "level": "red", "key": "y", "text": "x", "fix": "perms", "units": "x"}]
    assert offers(parse_status(_text(*raw)).items) == []


def test_only_a_finished_report_has_them_and_not_too_many_units(world: World) -> None:
    many = [{"unit": f"u{n}.service", "class": "managed", "why": []} for n in range(9)]
    run, snap = world.report(_item("red", "failed_units", units=many))
    assert len(report_rows(run, snap)) == MAX_UNIT_ROWS
    assert report_rows(_done(state="running", active=True), snap) == [] and report_rows(_done("dump"), snap) == []


async def test_the_daily_alert_has_the_buttons_and_ok(world: World) -> None:
    sent: list[Any] = []

    class Bot:
        async def send_message(self, chat: int, text: str, reply_markup: Any) -> Any:
            sent.append(reply_markup)
            return SimpleNamespace(message_id=1)

    run, snap = world.report(_item("red", "perms", "perms"))
    notifier = TelegramWizardNotifier(bot=Bot(), service=world.wizard, admin_ids={ADMIN})  # type: ignore[arg-type]
    assert await notifier.scheduled_alert(run, snap)
    data = _callbacks(sent[0])
    assert data[0] == "rpr:go:7:perms" and any(value.startswith("ok") or "ok" in value for value in data[-1:])


# ── a press ───────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("data", "params"), [
    ("rpr:go:7:perms", {"action": "perms", "unit": "", "origin": 7}),
    ("rpr:us:7:0", {"action": "unit_start", "unit": "xray.service", "origin": 7}),
    ("rpr:us:7:1", {"action": "unit_reset", "unit": "cups.service", "origin": 7}),
])
async def test_a_button_starts_the_plan_on_its_own_message(world: World, data: str, params: dict[str, Any]) -> None:
    world.report(_item("red", "perms", "perms"), _item("red", "failed_units", units=[XRAY, CUPS]))
    callback = await world.press(data)
    [(mode, sent, kw)] = world.wizard.started
    assert (mode, sent) == ("repair", params) and "confirmed" not in kw
    assert kw["message_id"] == callback.message.message_id


@pytest.mark.parametrize("data", ["rpr:go:7:disk", "rpr:go:7:unit_start", "rpr:go:7:cert", "rpr:us:7:2", "rpr:us:7:9", "rpr:go:9:perms"])
async def test_what_the_report_does_not_offer_is_not_started(world: World, data: str) -> None:
    world.report(_item("red", "perms", "perms"), _item("red", "failed_units", units=[XRAY, CUPS, SSHD]))
    world.wizard.runs[9] = (_done(id=9), StatusSnapshot())
    callback = await world.press(data)
    assert world.wizard.started == [] and callback.alerts, "a refusal is said"


async def test_a_running_wizard_refuses_a_second_run(world: World) -> None:
    world.report(_item("red", "perms", "perms"))
    world.wizard.running = _run(id=3, mode="update", params={})
    await world.press("rpr:go:7:perms")
    assert world.wizard.started == []


async def test_the_unit_screen_says_whose_it_is_and_why(world: World) -> None:
    world.report(_item("red", "failed_units", units=[XRAY, CUPS, SSHD]))
    for index, (cls, button) in enumerate((("managed", "rpr:us:7:0"), ("foreign", "rpr:us:7:1"), ("protected", "wiz:start:reboot"))):
        callback = await world.press(f"rpr:unit:7:{index}")
        text, markup = callback.message.edits[-1]
        assert t(f"repair_unit_{cls}") in text and _callbacks(markup) == [button, "wiz:run:7"]
        if cls == "foreign":
            assert "no &lt;printer&gt;" in text
        if cls == "protected":
            assert t("repair_unit_silent") in text
    assert world.wizard.started == []


@pytest.mark.parametrize(("data", "keys"), [("rpr:env:7", LEGACY_RELAY_ENV_VARS), ("rpr:opt", ("PYTHONOPTIMIZE",))])
async def test_old_lines_of_env_go_through_the_parameters_run(world: World, data: str, keys: tuple[str, ...]) -> None:
    world.report(_item("yellow", "legacy_env", "legacy_env"))
    await world.press(data)
    [(mode, sent, _)] = world.wizard.started
    assert mode == "settings" and decode(sent["changes"]) == dict.fromkeys(keys)
    done = _done("settings", params={"changes": sent["changes"]})
    assert "wiz:start:selfcheck" in _callbacks(final_keyboard(done, snap=StatusSnapshot()))


def test_an_update_stopped_by_that_line_offers_to_remove_it() -> None:
    snap = parse_status(_status({"code": "env_optimize", "file": "/opt/vpn-service/.env", "hash": "a" * 16, "text": "x"}))
    run = _done("update", params={"accept": "", "force": "0"}, state="failed")
    assert _callbacks(final_keyboard(run, snap=snap))[0] == "rpr:opt"


# ── the report again ──────────────────────────────────────────────────────────


def _it(level: str, key: str, text: str = "x") -> Item:
    return Item(level, key, text)


def test_fresh_items_stand_where_the_old_ones_of_their_check_stood() -> None:
    old = [_it("red", "warp"), _it("red", "disk"), _it("red", "warp:rule"), _it("green", "boot")]
    again = [_it("green", "warp", "new"), _it("green", "warp:rule", "new"), _it("green", "egress"), _it("red", "failed_units")]
    assert [(i.level, i.key) for i in replaced(old, again)] == [
        ("green", "warp"), ("green", "warp:rule"), ("red", "disk"), ("green", "boot"), ("red", "failed_units")]


async def test_a_repair_shows_the_report_it_was_started_from_with_its_item_replaced(tmp_path: Path) -> None:
    service = WizardService.__new__(WizardService)
    service.state_dir = tmp_path
    path = service.status_path

    def put(run_id: int, *events: dict[str, Any], outcome: str = "succeeded") -> None:
        path(run_id).parent.mkdir(parents=True, exist_ok=True)
        path(run_id).write_text(_text(*events, outcome=outcome), encoding="utf-8")

    put(7, _item("red", "perms", "perms"), _item("yellow", "disk", "disk"), _item("red", "listeners", "ufw"))
    put(8, {"event": "origin", "of": 7}, {"event": "steps", "steps": {"repair_do": "ok"}, "order": ["repair_do"]}, _item("green", "perms"))
    put(9, {"event": "origin", "of": 8}, {"event": "steps", "steps": {"repair_do": "ok"}, "order": ["repair_do"]}, _item("green", "listeners"))
    put(10, {"event": "origin", "of": 9}, {"event": "result", "text": "x", "verdict": "refused"}, outcome="failed")
    snap = await service.snapshot(9)
    assert [(i.key, i.level) for i in snap.report] == [("perms", "green"), ("disk", "yellow"), ("listeners", "green")]
    run = _done("repair", id=9, params={"action": "ufw", "unit": "", "origin": "8"})
    assert t("repair_report_left", red=0, yellow=1) in final_text(run, snap)
    assert _callbacks(final_keyboard(run, snap=snap))[0] == "rpr:go:9:disk"
    refused = _done("repair", id=10, params={"action": "disk", "unit": "", "origin": "9"}, state="failed", phase="plan")
    snap = await service.snapshot(10)
    assert [i.key for i in snap.report] == ["perms", "disk", "listeners"] and t("repair_end_unchanged") in final_text(refused, snap)
    assert snap.report_whole
    path(7).unlink()
    snap = await service.snapshot(9)
    assert [i.key for i in snap.report] == ["perms"] and not snap.report_whole, "the first report was pruned"
    text = final_text(run, snap)
    assert t("repair_report_part") in text and t("repair_report_clean") not in text, "what it had besides is not known"
    assert "wiz:start:selfcheck" in _callbacks(final_keyboard(run, snap=snap))


@pytest.mark.parametrize("case", [pytest.param("long", id="a_long_chain"), pytest.param("large", id="a_large_file")])
async def test_a_report_that_cannot_be_put_together_is_not_called_clean(tmp_path: Path, case: str) -> None:
    """31 repairs after the self-check, or a file no report has: it is never read whole."""
    service = WizardService.__new__(WizardService)
    service.state_dir = tmp_path
    steps = {"event": "steps", "steps": {"repair_do": "ok"}, "order": ["repair_do"]}
    service.status_path(1).write_text(_text(_item("red", "disk", "disk"), outcome="succeeded"), encoding="utf-8")
    last = 1 + (MAX_REPAIR_CHAIN + 1 if case == "long" else 1)
    for run_id in range(2, last + 1):
        service.status_path(run_id).write_text(
            _text({"event": "origin", "of": run_id - 1}, steps, _item("green", "perms"), outcome="succeeded"), encoding="utf-8")
    if case == "large":
        with service.status_path(1).open("ab") as fh:
            fh.truncate(MAX_REPORT_BYTES + 1)
    snap = await service.snapshot(last)
    assert [i.key for i in snap.report] == ["perms"] and not snap.report_whole
    assert (await service.snapshot(last - 1)).report_whole, "one repair less still reaches it"


def test_a_repair_that_had_nothing_to_take_back_is_not_called_rolled_back() -> None:
    snap = _report(_item("red", "failed_units", units=[XRAY]))
    unit = _done("repair", params={"action": "unit_start", "unit": "xray.service", "origin": "6"}, state="rolled_back", phase="execute")
    text = final_text(unit, snap)
    assert t("wizard_state_failed") in text and t("wizard_state_rolled_back") not in text and t("repair_end_failed") in text
    perms = _done("repair", params={"action": "perms", "unit": "", "origin": "6"}, state="rolled_back", phase="execute")
    assert t("wizard_state_rolled_back") in final_text(perms, snap) and t("repair_end_back") in final_text(perms, snap)


def test_a_clean_report_says_so() -> None:
    text = final_text(_done("repair", params={"action": "perms", "unit": "", "origin": "6"}), _report(_item("green", "perms")))
    assert t("repair_report_clean") in text


# ── what the helper asks the bot for ──────────────────────────────────────────


async def test_the_bots_own_managers_do_their_part(world: World) -> None:
    from services.wizard import Ask

    run = _run(id=8, mode="repair", params={})

    async def ask(what: str) -> dict[str, Any]:
        return await world.repair.asks.answer_now(run, Ask(what=what, nonce="0" * 16, step="apply", fields={}))

    assert await ask("warp_restart") == {"ok": True}
    assert await ask("warp_off") == {"ok": True}
    assert world.warp.calls.pop() == "disable"
    assert await ask("warp_split") == {"ok": True}
    world.warp.state = "off"
    assert await ask("warp_split") == {"ok": True}
    assert world.warp.calls == ["restart", "restart_routes", "disable"]
    assert (await ask("reboot"))["ok"] is False
    world.repair.warp = world.repair.split = None
    assert not (await ask("warp_off"))["ok"]
    assert not (await ask("warp_restart"))["ok"] and not (await ask("warp_split"))["ok"]


def test_the_screens_and_classes_are_the_helpers() -> None:
    source = (Path(__file__).resolve().parents[1] / "scripts/wizard/vpn-bot-wizard-selfcheck").read_text(encoding="utf-8")
    for screen in SCREENS:
        assert f'("{screen}",)' in source
    assert FailedUnit("a.service", "foreign").why == ()
