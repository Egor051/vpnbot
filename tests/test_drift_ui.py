"""«⚠️ Что разошлось» in the bot (docs/drift.md): services/deploy_stops.py, services/drift.py,
bot/drift_views.py and the buttons of bot/handlers/admin_drift.py — on a store in memory and a
wizard that records what it is asked to run (the fix itself: tests/test_wizard_drift_mode.py)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_admin_fallback_ui import FakeCallback, _callbacks
from test_settings_params import ADMIN, Store, Totp, Users, _fsm, _run

from bot.deploy_views import deploy_failure_text
from bot.drift_views import host_alert_keyboard, stops_text
from bot.handlers import admin_drift
from bot.wizard_views import final_keyboard, final_text, progress_keyboard, progress_text, run_view
from i18n import resolve_locale, t, use_locale
from i18n.en import STRINGS as EN
from i18n.ru import STRINGS as RU
from models.dto import WizardRun
from services.deploy_result import deploy_failure_from
from services.deploy_stops import (
    DEPLOY_STOP_CODES,
    KEEPABLE,
    KEPT_KEY,
    KEPT_MAX,
    DeployStop,
    kept_from,
    kept_with,
    stops_from,
)
from services.drift import DriftService
from services.host_check import HostCheckMonitor, parse_report
from services.wizard import StatusSnapshot, parse_status
from services.wizard_modes import DRIFT_CODES

NOW = "2026-12-20T10:00:00+00:00"
AWG = {"code": "config_awg", "file": "/etc/amnezia/amneziawg/awg0.conf", "hash": "a" * 16, "text": "MTU differs", "host": ["MTU = 1280"], "repo": ["MTU = 1420"]}
UNIT = {"code": "unit_drift", "file": "/etc/systemd/system/warp-routes.service", "hash": "b" * 16, "text": "unit drift", "host": ["ExecStart=/x"], "repo": []}
SSH = {"code": "ssh_config", "file": "/etc/ssh/sshd_config.d/00-root-key-only.conf", "hash": "c" * 16, "text": "ssh drift", "host": [], "repo": []}
BEATEN = {"code": "host_beaten", "file": "/etc/sysctl.d/99-zz.conf", "hash": "d" * 16, "text": "sysctl vm.swappiness: 60 wins", "host": [], "repo": []}


def _status(*stops: dict[str, Any], artifact: bool = False) -> str:
    lines: list[dict[str, Any]] = [{"event": "launched", "phase": "plan"}]
    if artifact:
        lines.append({"event": "artifact", "name": "differences.txt"})
    lines += [{"event": "plan", "text": "CHECK stopped", "reason": "checks", "fail_step": "checks", "stops": list(stops)},
              {"event": "finished", "outcome": "failed", "phase": "plan"}]
    return "\n".join(json.dumps(line) for line in lines)


def _stopped(run_id: int = 7, accept: str = "") -> WizardRun:
    return _run(id=run_id, mode="update", params={"accept": accept, "force": "0"}, state="failed", active=False, finished_at=NOW)


class Wizard:
    """The runs a test put there; `start` records and answers with a planned run."""

    def __init__(self, store: Store) -> None:
        self.store = store
        self.runs: dict[int, tuple[WizardRun, StatusSnapshot]] = {}
        self.started: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
        self.running: WizardRun | None = None
        self.lock = asyncio.Lock()
        self.hooks: dict[str, Any] = {}

    def register_after_success(self, mode: str, hook: Any) -> None:
        self.hooks[mode] = hook

    def exclusive(self) -> asyncio.Lock:
        return self.lock

    async def active(self) -> WizardRun | None:
        return self.running

    async def get(self, run_id: int) -> WizardRun:
        return self.runs[run_id][0]

    async def snapshot(self, run_id: int) -> StatusSnapshot:
        return self.runs[run_id][1] if run_id in self.runs else StatusSnapshot()

    async def start(self, actor: int, mode: str, params: dict[str, Any], **kw: Any) -> WizardRun:
        self.started.append((mode, params, kw))
        return _run(id=8, mode=mode, params={k: str(v) for k, v in params.items()})


class World:
    def __init__(self, tmp_path: Path) -> None:
        self.tmp, self.store, self.totp = tmp_path, Store(), Totp()
        self.wizard = Wizard(self.store)
        self.state = tmp_path / "last.json"
        self.drift = DriftService(
            store=self.store, users=Users(), wizard=self.wizard,  # type: ignore[arg-type]
            clock=SimpleNamespace(now=lambda: NOW), answer_dir=tmp_path / "answers", host_state=self.state)  # type: ignore[arg-type]
        self.services = SimpleNamespace(drift=self.drift, wizard=self.wizard, users=Users(), totp=self.totp, settings=None)

    def update(self, *stops: dict[str, Any], accept: str = "", artifact: bool = False) -> tuple[WizardRun, StatusSnapshot]:
        run, snap = _stopped(accept=accept), parse_status(_status(*stops, artifact=artifact))
        snap.kept = kept_from(self.store.meta.get(KEPT_KEY))
        self.wizard.runs[run.id] = (run, snap)
        return run, snap

    async def press(self, data: str) -> FakeCallback:
        callback = FakeCallback(data)
        for handler in admin_drift.router.callback_query.handlers:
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

    monkeypatch.setattr(admin_drift, "ensure_private_callback", yes)
    monkeypatch.setattr(admin_drift, "require_superadmin", yes)
    return World(tmp_path)


def _buttons(run: WizardRun, snap: StatusSnapshot) -> list[str]:
    return _callbacks(final_keyboard(run, artifact=snap.artifact is not None, snap=snap))


# ── the texts ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("strings", [pytest.param(RU, id="ru"), pytest.param(EN, id="en")])
def test_every_code_has_its_texts(strings: dict[str, str]) -> None:
    for code in DEPLOY_STOP_CODES:
        assert f"stop_{code}" in strings
        assert f"stop_{code}_note" in strings or code in DRIFT_CODES, f"{code}: neither a button nor what to do"
        assert (f"stop_{code}_fix" in strings) == (code in DRIFT_CODES)
        assert (f"stop_{code}_keep" in strings) == (code in KEEPABLE)


def test_the_codes_are_deploy_shs() -> None:
    from test_deploy_stops import _codes

    assert DEPLOY_STOP_CODES == _codes()


def test_what_can_stay_is_what_the_update_helper_has_a_knob_for() -> None:
    from test_deploy_verdict import WIZARD_UPDATE, _load

    assert set(_load(WIZARD_UPDATE, "wizard_update_knobs").KEEP_KNOBS) == set(KEEPABLE)


# ── reading ───────────────────────────────────────────────────────────────────


def test_junk_from_a_caller_is_dropped() -> None:
    assert stops_from("x") == () and stops_from([1, None]) == ()
    [stop] = stops_from([{"code": "rm -rf", "file": "/a\nb", "hash": "zz", "text": "x\ny", "host": "no", "repo": [1, "ok"]}])
    assert stop == DeployStop(code="other", text="x y", repo=("ok",))
    assert not stop.fixable and not stop.keepable
    assert len(stops_from([{"code": "other", "text": str(n)} for n in range(50)])) == 12


def test_a_secret_a_caller_missed_is_masked() -> None:
    [stop] = stops_from([{**UNIT, "text": "privateKey: Pa55w0rd-of-somebody", "host": ["DB_PASSWORD=Pa55w0rd-of-somebody"]}])
    assert "Pa55w0rd" not in repr(stop)


@pytest.mark.parametrize(
    ("stop", "fixable"),
    [
        (UNIT, True), (SSH, True), (BEATEN, True), (AWG, False),
        ({**UNIT, "file": "../x"}, False), ({**UNIT, "hash": ""}, False),
        ({**BEATEN, "file": "/etc/passwd"}, False),
        ({**BEATEN, "file": "/etc/systemd/system/danted.service.d/vpn-bot-warp.conf", "text": "unit danted.service: x"}, False),
        ({"code": "host_mismatch", "file": "/etc/sysctl.d/99-bbr.conf", "hash": "e" * 16, "text": "sysctl net.x: y"}, True),
        ({"code": "host_mismatch", "file": "/etc/ssh/sshd_config", "hash": "e" * 16, "text": "sshd port: y"}, False),
        ({"code": "ufw_plan", "file": "/x", "hash": "e" * 16}, False),
    ],
    ids=lambda value: value if isinstance(value, bool) else f"{value['code']}-{len(json.dumps(value))}",
)
def test_what_has_a_fix(stop: dict[str, Any], fixable: bool) -> None:
    assert stops_from([stop])[0].fixable is fixable


# ── the screen ────────────────────────────────────────────────────────────────


def test_the_screen_shows_both_sides_and_the_choices(world: World) -> None:
    run, snap = world.update(UNIT, AWG, artifact=True)
    text = final_text(run, snap)
    assert t("drift_title", id=7) in text and "Ничего не изменено" in text
    for part in ("/etc/systemd/system/warp-routes.service", "ExecStart=/x", "MTU = 1280", "MTU = 1420", t("stop_config_awg_note")):
        assert part in text, part
    assert t("drift_hint_keep") in text
    assert _buttons(run, snap)[:5] == [f"drf:fix:7:{'b' * 16}", "drf:keep:7", "wiz:art:7", "wiz:start:update", "wiz:log:7"]


def test_leaving_waits_until_nothing_else_stops(world: World) -> None:
    run, snap = world.update(UNIT, SSH)
    assert "drf:keep:7" not in _buttons(run, snap)
    assert t("drift_hint_keep_later") in final_text(run, snap)


def test_without_a_button_the_screen_says_so(world: World) -> None:
    run, snap = world.update({"code": "config_unreadable", "file": "/usr/local/etc/xray/config.json", "hash": "f" * 16, "text": "bad JSON"})
    text = final_text(run, snap)
    assert t("stop_config_unreadable_note") in text and t("drift_hint_none") in text
    assert _buttons(run, snap)[0] == "wiz:start:update"


@pytest.mark.parametrize("language", ["ru", "en"])
@pytest.mark.parametrize("width", [pytest.param(160, id="cut_lines"), pytest.param(68, id="the_list_as_full_as_it_gets")])
def test_a_long_list_fits_a_message(world: World, language: str, width: int) -> None:
    many = [{**UNIT, "file": f"/etc/systemd/system/{'u' * 78}-{n:02}.service", "hash": f"{n:016x}", "text": "unit drift: " + "z" * 160,
             "host": ["x" * width] * 3, "repo": ["y" * width] * 3} for n in range(12)]
    run, snap = world.update(*many)
    with use_locale(language):
        text = final_text(run, snap)
        assert t("drift_more", n="#").partition("#")[0] in text
    from services.service_text import shown_length
    assert shown_length(text) < 4096


def test_deploy_shs_english_words_are_details_in_russian_only() -> None:
    stops = stops_from([AWG])
    from services.service_text import shown_length
    assert resolve_locale() == "ru"
    assert "MTU differs" in stops_text(stops) and shown_length(stops_text(stops)) < len(stops_text(stops))
    with use_locale("en"):
        assert stops_text(stops).endswith("config_awg: MTU differs")


def test_a_relay_gets_the_texts_without_the_choices() -> None:
    text = deploy_failure_text(deploy_failure_from({"reason": "checks", "step": "checks", "stops": [UNIT, AWG], "log": "/root/deploy-1.log",
                                                    "excerpt": ["[deploy][FAIL] unit drift detected"]}))
    assert t("stop_unit_drift") in text and t("deploy_fail_log") in text
    assert "🔧" not in text and "➡️" not in text and "/root/deploy-1.log" not in text


async def test_a_relays_failed_update_names_its_stops_and_opens_the_log(monkeypatch: pytest.MonkeyPatch) -> None:
    from bot.handlers import admin_relays

    monkeypatch.setattr(admin_relays, "_close_failed", lambda *_: True)
    failure = deploy_failure_from({"reason": "checks", "step": "checks", "stops": [UNIT], "log": "/root/deploy-1.log"})
    text, _, rows = await admin_relays._failed_notice(
        SimpleNamespace(), None, None, SimpleNamespace(id=3), SimpleNamespace(failure=failure))  # type: ignore[arg-type]
    assert t("stop_unit_drift") in text and t("stops_relay_note") in text
    data = [button.callback_data for row in rows for button in row]
    assert len(data) == 1 and not any(str(item).startswith("drf:") for item in data), "the log, and no new bypass"


# ── the choices ───────────────────────────────────────────────────────────────


async def test_the_fix_starts_a_plan_of_that_finding(world: World) -> None:
    world.update(UNIT, SSH)
    await world.press(f"drf:fix:7:{'b' * 16}")
    assert [(mode, params) for mode, params, _ in world.wizard.started] == [
        ("drift", {"code": "unit_drift", "path": "/etc/systemd/system/warp-routes.service", "origin": 7})]
    assert "confirmed" not in world.wizard.started[0][2], "its plan is shown and waits for «✅ Применить»"


@pytest.mark.parametrize("data", [f"drf:fix:7:{'9' * 16}", f"drf:fix:7:{'a' * 16}"], ids=["another_hash", "no_fix_for_awg"])
async def test_what_is_not_on_the_screen_starts_nothing(world: World, data: str) -> None:
    world.update(AWG)
    callback = await world.press(data)
    assert world.wizard.started == [] and callback.alerts


async def test_leaving_shows_what_stays_then_updates_once(world: World) -> None:
    world.update(AWG, UNIT, accept=f"config_xray:{'1' * 16}")
    shown = await world.press("drf:keep:7")
    text, markup = shown.message.edits[-1]
    assert "awg0.conf" in text and "warp-routes.service" in text and "drf:kgo:7" in _callbacks(markup)
    assert world.wizard.started == []
    await world.press("drf:kgo:7")
    (mode, params, kw), = world.wizard.started
    assert mode == "update" and kw["confirmed"] is True
    # What the stopped run had left already counts too: it stopped on what is new.
    assert params == {"accept": f"config_xray:{'1' * 16},config_awg:{'a' * 16},unit_drift:{'b' * 16}"}


async def test_leaving_needs_the_code(world: World) -> None:
    world.update(AWG)
    world.totp.elevated = False
    callback = await world.press("drf:kgo:7")
    assert world.wizard.started == []
    assert "awg0.conf" in callback.message.edits[-1][0]


async def test_what_cannot_stay_is_refused(world: World) -> None:
    world.update(AWG, SSH)
    for data in ("drf:keep:7", "drf:kgo:7"):
        await world.press(data)
    assert world.wizard.started == []


async def test_a_running_wizard_starts_nothing(world: World) -> None:
    world.update(UNIT)
    world.wizard.running = _run(id=9, mode="selfcheck")
    callback = await world.press(f"drf:fix:7:{'b' * 16}")
    assert world.wizard.started == [] and callback.alerts


async def test_the_date_of_an_earlier_leave_is_shown(world: World) -> None:
    accept = f"config_awg:{'a' * 16}"
    await world.wizard.hooks["update"](_run(mode="update", params={"accept": accept}, state="succeeded"))
    assert kept_from(world.store.meta[KEPT_KEY]) == {accept: NOW}
    run, snap = world.update(AWG)
    assert "Уже оставляли" in final_text(run, snap)
    run, snap = world.update({**AWG, "hash": "2" * 16})
    assert "Уже оставляли" not in final_text(run, snap), "another difference of the same file"


def test_what_is_remembered_is_bounded() -> None:
    raw: str | None = None
    for n in range(KEPT_MAX + 20):
        raw = kept_with(raw, f"unit_drift:{n:016x}", f"2026-12-20T10:{n // 60:02}:{n % 60:02}+00:00")
    kept = kept_from(raw)
    assert len(kept) == KEPT_MAX and f"unit_drift:{KEPT_MAX + 19:016x}" in kept
    assert kept_from("[1]") == {} and kept_from("nonsense") == {}


# ── a run of the fix ──────────────────────────────────────────────────────────


def _ssh_run(waiting: bool = True) -> tuple[WizardRun, StatusSnapshot]:
    lines: list[dict[str, Any]] = [
        {"event": "launched", "phase": "execute"},
        {"event": "steps", "steps": {"drift_check": "ok", "drift_ssh": "run"}, "order": ["drift_check", "drift_ssh"]},
        {"event": "ask", "what": "ssh_ok", "nonce": "0" * 16, "minutes": 10},
    ]
    if not waiting:
        lines.append({"event": "answered", "what": "ssh_ok", "nonce": "0" * 16, "ok": False})
    run = _run(id=8, mode="drift", params={"code": "ssh_config", "path": SSH["file"], "origin": "7"}, state="running", phase="execute")
    return run, parse_status("\n".join(json.dumps(line) for line in lines))


async def test_ssh_waits_for_the_owners_word(world: World) -> None:
    run, snap = _ssh_run()
    world.wizard.runs[8] = (run, snap)
    assert "10" in progress_text(run, snap) and "НОВОЕ окно" in progress_text(run, snap)
    assert _callbacks(progress_keyboard(run, snap)) == ["drf:ssh:8:1", "drf:ssh:8:0", "wiz:log:8"]
    await world.press("drf:ssh:8:1")
    answer = json.loads((world.tmp / "answers" / f"8.{'0' * 16}.json").read_text(encoding="utf-8"))
    assert answer["ok"] is True and answer["run"] == 8


async def test_a_late_word_is_not_written(world: World) -> None:
    world.wizard.runs[8] = _ssh_run(waiting=False)
    callback = await world.press("drf:ssh:8:1")
    assert not (world.tmp / "answers").exists() and callback.alerts


def test_after_the_fix_the_update_goes_on() -> None:
    done = _run(id=8, mode="drift", params={"code": "unit_drift", "path": UNIT["file"], "origin": "7"}, state="succeeded", active=False)
    text, markup = run_view(done, parse_status(json.dumps({"event": "result", "text": "Done", "verdict": "ok"})))
    assert _callbacks(markup)[:2] == ["wiz:start:update", "wiz:run:7"]
    assert t("btn_drift_continue") in [b.text for row in markup.inline_keyboard for b in row]
    failed = _run(id=8, mode="drift", params={"origin": "0"}, state="rolled_back", active=False)
    text, markup = run_view(failed, StatusSnapshot())
    assert t("drift_rolled_back") in text and _callbacks(markup)[0] == "wiz:start:update" and "wiz:run:0" not in _callbacks(markup)


# ── the host check's alert ────────────────────────────────────────────────────


def _report(*rows: tuple[str, str, str, str]) -> str:
    return json.dumps({"generated_at": "2026-12-20T05:00:00Z", "role": "main", "rows": [
        {"verdict": v, "family": f, "key": k, "path": p, "text": f"{k} text"} for v, f, k, p in rows]})


ROWS = (("BEATEN", "sysctl", "vm.a", "/etc/sysctl.d/99-zz.conf"), ("BEATEN", "sysctl", "vm.b", "/etc/sysctl.d/99-zz.conf"),
        ("MISMATCH", "sshd", "port", "/etc/ssh/sshd_config"), ("LATENT", "sysctl", "vm.c", "/etc/sysctl.d/98-y.conf"))


async def test_the_alert_has_a_button_per_file(world: World) -> None:
    world.state.write_text(_report(*ROWS), encoding="utf-8")
    report = parse_report(_report(*ROWS))
    data = _callbacks(host_alert_keyboard(report))
    assert data == [f"drf:hc:{report.findings[0].digest}", "drf:hcl"]
    await world.press(data[0])
    assert world.wizard.started[0][:2] == ("drift", {"code": "host_beaten", "path": "/etc/sysctl.d/99-zz.conf"})
    world.state.write_text(_report(), encoding="utf-8")
    world.wizard.started.clear()
    callback = await world.press(data[0])
    assert world.wizard.started == [] and callback.alerts, "the last check no longer has it"


async def test_the_monitor_sends_the_buttons_to_every_admin(world: World) -> None:
    world.state.write_text(_report(*ROWS), encoding="utf-8")
    sent: list[tuple[int, str, Any]] = []

    class Bot:
        async def send_message(self, chat: int, text: str, reply_markup: Any = None) -> None:
            sent.append((chat, text, reply_markup))

    monitor = HostCheckMonitor(store=world.store, admin_ids=frozenset({1, 2}), path=world.state, bot=Bot(),  # type: ignore[arg-type]
                               keyboard=host_alert_keyboard)
    await monitor.check_once()
    assert {chat for chat, _, _ in sent} == {1, 2}
    assert _callbacks(sent[0][2])[1] == "drf:hcl" and "last.json" not in sent[0][1]


async def test_the_whole_list_is_a_file(world: World) -> None:
    world.state.write_text(_report(*ROWS), encoding="utf-8")
    callback = FakeCallback("drf:hcl")
    sent: list[bytes] = []

    async def answer_document(document: Any, **_: Any) -> None:
        sent.append(document.data)

    callback.message.answer_document = answer_document  # type: ignore[attr-defined]
    await admin_drift.drift_host_list(callback, world.services)  # type: ignore[arg-type]
    assert b"vm.c" in sent[0] and b"/etc/ssh/sshd_config" in sent[0]
