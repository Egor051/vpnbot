"""«⚙️ Параметры» in the bot: services/settings_params.py, bot/param_views.py and the screens of
bot/handlers/admin_params.py — on a real .env file, a store in memory and a wizard that records
what it is asked to run (the run itself: tests/test_wizard_settings_mode.py)."""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from test_admin_fallback_ui import FakeCallback, FakeMessage, _callbacks

from bot import nav
from bot import param_views as pv
from bot.fsm.states import ParamStates
from bot.handlers import admin_params
from bot.param_input import parse_value
from bot.wizard_views import final_keyboard, final_text, progress_text
from config.settings_catalog import CATALOG, PARAMETERS
from i18n import t
from models.dto import WizardRun
from services.settings_param import SettingsChange, SettingsChanges, decode
from services.settings_params import META_DRAFT, SettingsParamsError, SettingsParamsService, canonical, spell
from services.wizard import StatusSnapshot, parse_status

ADMIN = 1
ENV = (
    "BOT_TOKEN=1:secret\nANOMALY_CHECK_INTERVAL=300\nANOMALY_CHECK_INTERVAL='900'\n"
    "ANOMALY_AUTO_REVOKE=yes\nIP_DRIFT_CHECK_INTERVAL=5\nKEY_EXPIRY_NOTIFY_DAYS=1, 7\nXRAY_FINGERPRINT=Firefox\nWARP_SPLIT_CONFIRM_STREAK=99\n"
)


class Store:
    def __init__(self) -> None:
        self.meta: dict[str, str] = {}

    async def get_meta(self, key: str) -> str | None:
        return self.meta.get(key)

    async def set_meta(self, key: str, value: str) -> None:
        self.meta[key] = value


class Users:
    async def require_superadmin(self, user_id: int) -> object:
        assert user_id == ADMIN
        return object()


class Audit:
    def __init__(self) -> None:
        self.written: list[dict[str, Any]] = []

    async def write_best_effort(self, **kw: Any) -> None:
        self.written.append(kw)


def _run(**extra: Any) -> WizardRun:
    base: dict[str, Any] = {
        "id": 7, "mode": "settings", "params": {}, "state": "planned", "phase": "plan", "plan_ready": False, "active": True,
        "started_by": ADMIN, "origin": "manual", "chat_id": 1, "message_id": 1, "current_step": None, "summary": "", "log_path": "",
        "created_at": "2026-12-20T10:00:00+00:00", "updated_at": "2026-12-20T10:00:00+00:00", "finished_at": None, "reported_at": None,
    }
    return WizardRun(**{k: v for k, v in {**base, **extra}.items() if k in WizardRun.__dataclass_fields__})


class Wizard:
    def __init__(self) -> None:
        self.started: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
        self.snap = StatusSnapshot()
        self.lock = asyncio.Lock()
        self.running: WizardRun | None = None
        self.hook: Any = None

    def register_after_success(self, mode: str, hook: Any) -> None:
        assert mode == "settings"
        self.hook = hook

    def exclusive(self) -> asyncio.Lock:
        return self.lock

    async def active(self) -> WizardRun | None:
        return self.running

    async def snapshot(self, run_id: int) -> StatusSnapshot:
        return self.snap

    async def start(self, actor: int, mode: str, params: dict[str, Any], **kw: Any) -> WizardRun:
        self.started.append((mode, params, kw))
        return _run(params=params)


class Totp:
    elevated = True

    async def is_enabled(self, user_id: int) -> bool:
        return True

    def is_elevated(self, user_id: int) -> bool:
        return self.elevated


class World:
    def __init__(self, tmp_path: Path) -> None:
        self.env = tmp_path / ".env"
        self.env.write_text(ENV, encoding="utf-8")
        self.store, self.wizard, self.audit, self.totp = Store(), Wizard(), Audit(), Totp()
        self.switched: list[tuple[str, int | None]] = []

        async def protocol_on(name: str, actor: int | None) -> str | None:
            self.switched.append((name, actor))
            return "UFW: ok"

        self.service = SettingsParamsService(
            env_path=self.env, store=self.store, users=Users(), wizard=self.wizard,  # type: ignore[arg-type]
            audit=self.audit, clock=SimpleNamespace(now=lambda: "2026-12-20T10:00:00+00:00"), protocol_on=protocol_on)  # type: ignore[arg-type]
        self.host = "installed"
        self.services = SimpleNamespace(
            settings_params=self.service, wizard=self.wizard, users=Users(), totp=self.totp, settings=None,
            protocol_install=SimpleNamespace(host_state=lambda name: self.host, installable=lambda name: self.host != "installed"))

    async def press(self, data: str, state: FSMContext | None = None) -> FakeCallback:
        """The first handler of the router that takes *data*."""
        callback = FakeCallback(data)
        for handler in admin_params.router.callback_query.handlers:
            if (await handler.check(callback))[0]:
                kwargs: dict[str, Any] = {"services": self.services}
                if "state" in handler.callback.__code__.co_varnames[:handler.callback.__code__.co_argcount]:
                    kwargs["state"] = state or _fsm()
                await handler.callback(callback, **kwargs)
                return callback
        raise AssertionError(f"no handler for {data}")


def _fsm() -> FSMContext:
    return FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=ADMIN, user_id=ADMIN))


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    async def yes(*_: Any) -> bool:
        return True

    monkeypatch.setattr(admin_params, "ensure_private_callback", yes)
    monkeypatch.setattr(admin_params, "ensure_private_message", yes)
    monkeypatch.setattr(admin_params, "require_superadmin", yes)
    return World(tmp_path)


# ── reading .env ──────────────────────────────────────────────────────────────


async def test_the_values_are_the_ones_the_bot_runs_with(world: World) -> None:
    states = (await world.service.view(ADMIN)).states
    assert states["ANOMALY_CHECK_INTERVAL"].value == "900", "a repeated key: the last one, without its quotes"
    assert states["ANOMALY_AUTO_REVOKE"].value == "true"
    assert states["IP_DRIFT_CHECK_INTERVAL"].value == "60", "raised to the floor, as load_settings does"
    assert states["KEY_EXPIRY_NOTIFY_DAYS"].value == "7,1"
    assert states["XRAY_FINGERPRINT"].value == "firefox"
    assert states["WARP_SPLIT_CONFIRM_STREAK"].value is None, "the bot would refuse it"
    assert states["XRAY_STATS_INTERVAL"].value == "60" and not states["XRAY_STATS_INTERVAL"].changed
    assert "secret" not in repr(await world.service.view(ADMIN))


async def test_an_older_name_stays_the_factory_value(world: World) -> None:
    world.env.write_text("ANOMALY_MIN_UNIQUE_IPS=8\n", encoding="utf-8")
    state = (await world.service.view(ADMIN)).states["ANOMALY_UNIQUE_NETS"]
    assert (state.value, state.factory, state.changed) == ("8", "8", False)


async def test_an_unreadable_env_is_said(world: World) -> None:
    world.env.unlink()
    with pytest.raises(SettingsParamsError) as err:
        await world.service.view(ADMIN)
    assert err.value.key == "param_env_unreadable"


# ── the draft ─────────────────────────────────────────────────────────────────


async def test_the_draft_gathers_and_starts_one_run(world: World) -> None:
    await world.service.pick(ADMIN, "ANOMALY_CHECK_INTERVAL", "60")
    view = await world.service.pick(ADMIN, "SUBSCRIPTION_RATE_LIMIT_SECONDS", "30")
    assert world.wizard.started == [] and world.env.read_text(encoding="utf-8") == ENV
    await world.service.apply(ADMIN, view.tag, chat_id=1, message_id=2)
    (mode, params, kw), = world.wizard.started
    assert mode == "settings" and kw["confirmed"] is True
    assert decode(params["changes"]) == {"ANOMALY_CHECK_INTERVAL": "60", "SUBSCRIPTION_RATE_LIMIT_SECONDS": "30"}
    assert params["base"] == hashlib.sha256(ENV.encode()).hexdigest()[:16]


async def test_a_value_that_changes_nothing_leaves_the_draft(world: World) -> None:
    await world.service.pick(ADMIN, "ANOMALY_CHECK_INTERVAL", "60")
    view = await world.service.pick(ADMIN, "ANOMALY_CHECK_INTERVAL", "900")
    assert view.drafted == [] and json.loads(world.store.meta[f"{META_DRAFT}{ADMIN}"]) == {}
    # The factory value of a parameter .env does not name: nothing to reset.
    assert (await world.service.pick(ADMIN, "XRAY_STATS_INTERVAL", None)).drafted == []


async def test_what_was_not_shown_is_not_applied(world: World) -> None:
    view = await world.service.pick(ADMIN, "ANOMALY_CHECK_INTERVAL", "60")
    await world.service.pick(ADMIN, "KEY_MAX_TRIAL_DAYS", "30")
    with pytest.raises(SettingsParamsError) as err:
        await world.service.apply(ADMIN, view.tag, chat_id=1, message_id=2)
    assert err.value.key == "param_err_draft_changed"
    view = await world.service.view(ADMIN)
    world.env.write_text(ENV + "XRAY_STATS_INTERVAL=30\n", encoding="utf-8")
    with pytest.raises(SettingsParamsError):
        await world.service.apply(ADMIN, view.tag, chat_id=1, message_id=2)
    assert world.wizard.started == []


async def test_a_wrong_value_never_gets_into_the_draft(world: World) -> None:
    for name, value in (("ANOMALY_CHECK_INTERVAL", "999999"), ("BOT_TOKEN", "x"), ("XRAY_FINGERPRINT", "netscape")):
        with pytest.raises(SettingsParamsError):
            await world.service.pick(ADMIN, name, value)
    # …nor out of a stored one.
    world.store.meta[f"{META_DRAFT}{ADMIN}"] = json.dumps({"BOT_TOKEN": "x", "ANOMALY_CHECK_INTERVAL": "999999", "KEY_MAX_TRIAL_DAYS": "30"})
    assert [s.param.name for s in (await world.service.view(ADMIN)).drafted] == ["KEY_MAX_TRIAL_DAYS"]


async def test_a_group_goes_back_to_the_factory_values(world: World) -> None:
    view = await world.service.reset_group(ADMIN, "anomaly")
    assert {s.param.name for s in view.drafted} == {"ANOMALY_CHECK_INTERVAL", "ANOMALY_AUTO_REVOKE"}, "only what .env names"
    assert all(s.resetting for s in view.drafted)


# ── after a run ───────────────────────────────────────────────────────────────


async def test_a_run_that_succeeded_is_remembered_once_and_can_be_undone(world: World) -> None:
    await world.service.pick(ADMIN, "ANOMALY_CHECK_INTERVAL", "60")
    await world.service.pick(ADMIN, "KEY_MAX_TRIAL_DAYS", "30")
    world.wizard.snap = StatusSnapshot(settings=SettingsChanges((SettingsChange("ANOMALY_CHECK_INTERVAL", "900", "60", "60"),)))
    world.env.write_text(ENV.replace("'900'", "60"), encoding="utf-8")
    for _ in range(2):  # reported again after a restart of the bot
        await world.wizard.hook(_run(state="succeeded"))
    view = await world.service.view(ADMIN)
    assert [e.run_id for e in view.history] == [7]
    assert [s.param.name for s in view.drafted] == ["KEY_MAX_TRIAL_DAYS"], "what was not applied stays in the draft"
    (written,) = world.audit.written
    assert written["action"] == "settings_changed" and written["details"] == {"changes": {"ANOMALY_CHECK_INTERVAL": "900 → 60"}}
    await world.service.drop(ADMIN)
    view, left = await world.service.undo(ADMIN, 7)
    assert left == () and [(s.param.name, s.draft) for s in view.drafted] == [("ANOMALY_CHECK_INTERVAL", "900")]
    with pytest.raises(SettingsParamsError):
        await world.service.undo(ADMIN, 8)


async def test_what_was_written_by_hand_is_brought_back_or_named_never_reset(world: World) -> None:
    """load_settings takes more spellings than the buttons have: one it reads as a value of the
    catalogue comes back as that value, another stays as it is now and is named."""
    long_list = ",".join(map(str, range(12, 0, -1)))
    world.wizard.snap = StatusSnapshot(settings=SettingsChanges((
        SettingsChange("ANOMALY_CHECK_INTERVAL", "+900", "60", "60"),
        SettingsChange("SERVER_FLAG_EMOJI", "FI <1>", "🇫🇮", "🇫🇮"),
        SettingsChange("KEY_EXPIRY_NOTIFY_DAYS", long_list, "3", "3"),
    )))
    world.env.write_text("ANOMALY_CHECK_INTERVAL=60\nSERVER_FLAG_EMOJI=🇫🇮\nKEY_EXPIRY_NOTIFY_DAYS=3\n", encoding="utf-8")
    await world.wizard.hook(_run(state="succeeded"))
    view, left = await world.service.undo(ADMIN, 7)
    assert [(s.param.name, s.draft, s.resetting) for s in view.drafted] == [("ANOMALY_CHECK_INTERVAL", "900", False)]
    assert left == ("SERVER_FLAG_EMOJI", "KEY_EXPIRY_NOTIFY_DAYS")
    history = await world.press("prm:hist")
    assert "FI &lt;1&gt;" in history.message.edits[-1][0] and long_list in history.message.edits[-1][0]
    undone = await world.press("prm:undo:7")
    assert t("param_undo_left", names=f"{t(PARAMETERS['SERVER_FLAG_EMOJI'].text_key)}, {t(PARAMETERS['KEY_EXPIRY_NOTIFY_DAYS'].text_key)}") in undone.message.edits[-1][0]


@pytest.mark.parametrize(("raw", "value"), [("+900", "900"), ("1_800", "1800"), (" 900 ", "900"), ("-5", None), ("9.5", None), ("", "300")])
def test_a_number_is_read_as_load_settings_reads_it(raw: str, value: str | None) -> None:
    assert canonical(PARAMETERS["ANOMALY_CHECK_INTERVAL"], raw, "300") == value


async def test_a_value_drafted_while_the_run_worked_stays_in_the_draft(world: World) -> None:
    await world.service.pick(ADMIN, "ANOMALY_CHECK_INTERVAL", "1800")  # the run applied 60
    world.wizard.snap = StatusSnapshot(settings=SettingsChanges((SettingsChange("ANOMALY_CHECK_INTERVAL", "900", "60", "60"),)))
    await world.wizard.hook(_run(state="succeeded"))
    assert [(s.param.name, s.draft) for s in (await world.service.view(ADMIN)).drafted] == [("ANOMALY_CHECK_INTERVAL", "1800")]


async def test_a_protocol_switched_on_gets_its_module_and_the_firewall(world: World) -> None:
    await world.service.switch_on(ADMIN, "socks5", chat_id=1, message_id=2)
    assert decode(world.wizard.started[-1][1]["changes"]) == {"SOCKS5_ENABLED": "true"}
    world.wizard.snap = StatusSnapshot(settings=SettingsChanges((SettingsChange("SOCKS5_ENABLED", "false", "true", "true"),)))
    assert await world.wizard.hook(_run(state="succeeded")) == "UFW: ok"
    assert world.switched == [("socks5", ADMIN)]
    with pytest.raises(SettingsParamsError):
        await world.service.switch_on(ADMIN, "xray", chat_id=1, message_id=2)


async def test_the_history_keeps_the_last_ten(world: World) -> None:
    world.wizard.snap = StatusSnapshot(settings=SettingsChanges((SettingsChange("KEY_MAX_TRIAL_DAYS", None, "30", "30"),)))
    for i in range(12):
        await world.wizard.hook(_run(id=i, state="succeeded"))
    assert [e.run_id for e in await world.service.history()] == list(range(11, 1, -1))


# ── what is typed and what is shown ───────────────────────────────────────────


@pytest.mark.parametrize(("name", "typed", "value"), [
    pytest.param("ANOMALY_CHECK_INTERVAL", "5м", "300", id="minutes"),
    pytest.param("ANOMALY_CHECK_INTERVAL", "1 ч 30 мин", "5400", id="together"),
    pytest.param("ANOMALY_CHECK_INTERVAL", "2h", "7200", id="english"),
    pytest.param("OFFSITE_BACKUP_INTERVAL", "2 нед", "1209600", id="weeks"),
    pytest.param("ANOMALY_CHECK_INTERVAL", "0", "0", id="zero"),
    pytest.param("ANOMALY_CHECK_INTERVAL", "выключено", "0", id="off_in_words"),
    pytest.param("ANOMALY_CHECK_INTERVAL", "300", None, id="a_bare_number_of_seconds"),
    pytest.param("ANOMALY_CHECK_INTERVAL", "2д", None, id="over_the_range"),
    pytest.param("ANOMALY_CHECK_INTERVAL", "5 попугаев", None, id="not_a_unit"),
    pytest.param("ANOMALY_WINDOW_SECONDS", "0", None, id="zero_not_allowed"),
    pytest.param("AUDIT_RETENTION_DAYS", "выключено", None, id="zero_is_forever_not_off"),
    pytest.param("AUDIT_RETENTION_DAYS", "30", "30", id="days"),
    pytest.param("AUDIT_RETENTION_DAYS", "36ч", None, id="not_a_whole_day"),
    pytest.param("SUBSCRIPTION_UPDATE_INTERVAL_HOURS", "1д", "24", id="hours_from_a_day"),
    pytest.param("WARP_SPLIT_MAX_SHRINK_PCT", "20%", "20", id="percent"),
    pytest.param("WARP_SPLIT_FEED_MAX_BYTES", "2 МБ", "2000000", id="megabytes"),
    pytest.param("KEY_EXPIRY_NOTIFY_DAYS", "1, 7 3", "7,3,1", id="days_list"),
    pytest.param("KEY_EXPIRY_NOTIFY_DAYS", "0", "", id="no_reminders"),
    pytest.param("KEY_EXPIRY_NOTIFY_DAYS", "неделя", None, id="not_days"),
    pytest.param("SERVER_FLAG_EMOJI", " 🇩🇪 ", "🇩🇪", id="a_flag"),
    pytest.param("SERVER_FLAG_EMOJI", "a b", None, id="a_space"),
    pytest.param("ANOMALY_UNIQUE_NETS", "", None, id="nothing"),
])
def test_what_the_admin_types(name: str, typed: str, value: str | None) -> None:
    assert parse_value(PARAMETERS[name], typed) == value


def test_a_shown_value_can_be_typed_back() -> None:
    for param in CATALOG:
        for preset in param.presets:
            if param.kind == "int" and preset != 0:
                assert parse_value(param, pv.value_text(param, str(preset))) == str(preset), (param.name, preset)


def test_zero_is_said_in_words() -> None:
    assert pv.value_text(PARAMETERS["ANOMALY_CHECK_INTERVAL"], "0") == t("param_zero_off")
    assert pv.value_text(PARAMETERS["AUDIT_RETENTION_DAYS"], "0") == t("param_zero_forever")
    assert pv.value_text(PARAMETERS["ANOMALY_CHECK_INTERVAL"], "5400") == "1 ч 30 мин"


# ── the screens ───────────────────────────────────────────────────────────────


async def test_from_the_menu_to_the_run(world: World) -> None:
    menu = await world.press("prm:menu")
    buttons = _callbacks(menu.message.edits[-1][1])
    assert {"prm:g:anomaly", "ipc:menu~m", "dom:menu~m", "cert:menu~m", "admin:sshp~m", "admin:modules~m", "admin:grp:ops"} <= set(buttons)
    group = await world.press("prm:g:anomaly")
    assert "15 мин" in group.message.edits[-1][0] and "prm:rstg:anomaly" in _callbacks(group.message.edits[-1][1])
    card = await world.press("prm:p:ANOMALY_CHECK_INTERVAL")
    text, markup = card.message.edits[-1]
    assert t("param_factory", value="5 мин") in text and "ANOMALY_CHECK_INTERVAL" in text and t("param_restarts_bot") in text
    picked = await world.press("prm:v:ANOMALY_CHECK_INTERVAL:60")
    assert "prm:draft" in _callbacks(picked.message.edits[-1][1])
    await world.press("prm:v:SUBSCRIPTION_RATE_LIMIT_SECONDS:30")
    draft = await world.press("prm:draft")
    text, markup = draft.message.edits[-1]
    assert "15 мин → <b>1 мин</b>" in text and t("param_restarts_subscription") in text
    go = next(data for data in _callbacks(markup) if data.startswith("prm:go:"))
    world.totp.elevated = False
    await world.press(go)
    assert world.wizard.started == [], "the code first"
    world.totp.elevated = True
    await world.press(go)
    assert len(world.wizard.started) == 1


async def test_a_draft_changed_meanwhile_is_shown_again(world: World) -> None:
    await world.press("prm:v:ANOMALY_CHECK_INTERVAL:60")
    pressed = await world.press("prm:go:0123456789abcdef")
    text, markup = pressed.message.edits[-1]
    assert t("param_err_draft_changed") in text and world.wizard.started == []
    assert any(data.startswith("prm:go:") for data in _callbacks(markup))


async def test_a_typed_value_goes_into_the_draft_and_junk_asks_again(world: World) -> None:
    state = _fsm()
    asked = await world.press("prm:in:ANOMALY_CHECK_INTERVAL", state)
    assert t("param_ask_seconds") in asked.message.edits[-1][0]
    assert await state.get_state() == ParamStates.value.state
    junk = FakeMessage("скоро")
    await admin_params.params_typed(junk, state, world.services)  # type: ignore[arg-type]
    assert t("param_err_typed") in junk.answers[-1][0] and await state.get_state() == ParamStates.value.state
    typed = FakeMessage("10м")
    await admin_params.params_typed(typed, state, world.services)  # type: ignore[arg-type]
    assert await state.get_state() is None
    assert t("param_drafted", value="10 мин") in typed.answers[-1][0] and _callbacks(typed.answers[-1][1])


async def test_the_history_offers_the_way_back(world: World) -> None:
    world.wizard.snap = StatusSnapshot(settings=SettingsChanges((SettingsChange("ANOMALY_CHECK_INTERVAL", "300", "900", "900"),)))
    await world.wizard.hook(_run(state="succeeded"))
    history = await world.press("prm:hist")
    assert "5 мин → <b>15 мин</b>" in history.message.edits[-1][0] and "prm:undo:7" in _callbacks(history.message.edits[-1][1])
    undone = await world.press("prm:undo:7")
    assert "15 мин → <b>5 мин</b>" in undone.message.edits[-1][0]


async def test_a_long_history_is_read_page_by_page(world: World) -> None:
    """Every change that has «↩️ Вернуть» on a page is shown on it whole."""
    everything = tuple(SettingsChange(p.name, spell(p.default), spell(p.default), "") for p in CATALOG)
    world.wizard.snap = StatusSnapshot(settings=SettingsChanges(everything))
    for run in (1, 2, 3):
        await world.wizard.hook(_run(id=run, state="succeeded"))
    seen: list[str] = []
    for page in range(3):
        shown = await world.press(f"prm:hist:{page}" if page else "prm:hist")
        text, markup = shown.message.edits[-1]
        assert len(text) <= 4096 and t("message_truncated_suffix") not in text and f"{page + 1}/3" in text
        assert all(f"• {t(p.text_key)}:" in text for p in CATALOG)
        data = _callbacks(markup)
        seen += [d for d in data if d.startswith("prm:undo:")]
        assert (f"prm:hist:{page + 1}" in data) == (page < 2) and (f"prm:hist:{page - 1}" in data) == (page > 0)
    assert seen == ["prm:undo:3", "prm:undo:2", "prm:undo:1"]
    beyond = await world.press("prm:hist:9")  # a page of an older, longer list
    assert "3/3" in beyond.message.edits[-1][0]


async def test_a_protocol_is_switched_on_or_sent_to_the_install(world: World) -> None:
    world.host = "uninstalled"
    refused = await world.press("prm:on:socks5")
    assert world.wizard.started == [] and refused.alerts[-1] == (t("param_not_installed_alert"), True)
    world.host = "installed"
    await world.press("prm:on:socks5")
    assert decode(world.wizard.started[-1][1]["changes"]) == {"SOCKS5_ENABLED": "true"}


async def test_nothing_starts_while_another_run_is_going(world: World) -> None:
    await world.press("prm:v:ANOMALY_CHECK_INTERVAL:60")
    world.wizard.running = _run(mode="update")
    view = await world.service.view(ADMIN)
    pressed = await world.press(f"prm:go:{view.tag}")
    assert world.wizard.started == [] and pressed.alerts[-1][1] is True


def _status(*events: dict[str, Any]) -> StatusSnapshot:
    return parse_status("\n".join(json.dumps(event) for event in events))


CHANGED = {"event": "settings", "restart": [], "changes": [
    {"key": "ANOMALY_CHECK_INTERVAL", "before": "300", "after": "900", "value": "900"}, {"key": "BOT_TOKEN", "before": "x", "after": "y"}]}


def test_a_run_names_what_it_changes() -> None:
    snap = _status(CHANGED, {"event": "launched", "phase": "execute"}, {"event": "steps", "steps": {"set_env": "run"}, "order": ["set_env"]})
    text = progress_text(_run(state="running", phase="execute"), snap)
    assert t("param_anomaly_check_interval") in text and "5 мин → <b>15 мин</b>" in text and "BOT_TOKEN" not in text


@pytest.mark.parametrize(("state", "phase", "extra", "end"), [
    pytest.param("failed", "plan", {}, "param_end_unchanged", id="refused"),
    pytest.param("rolled_back", "execute", {}, "param_end_rolled_back", id="rolled_back"),
    pytest.param("failed", "execute", {}, "param_end_failed", id="rollback_failed"),
])
def test_every_failure_says_what_the_server_is_like_and_where_to_go(state: str, phase: str, extra: dict[str, Any], end: str) -> None:
    snap = _status({"event": "launched", "phase": phase}, {**CHANGED, **extra},
                   {"event": "result", "verdict": "failed", "text": "the bot fell at its start", "msg": "settings_bot_fell_silent", "args": {}})
    run = _run(state=state, phase=phase, active=False)
    text = final_text(run, snap)
    assert t(end) in text and t("svc_settings_bot_fell_silent") in text
    assert "prm:menu" in _callbacks(final_keyboard(run, snap=snap))


def test_a_protocol_without_an_address_leads_to_the_protocols() -> None:
    snap = _status({"event": "launched", "phase": "plan"}, {**CHANGED, "protocol": "hysteria2"})
    run = _run(state="failed", active=False, params={"changes": "HYSTERIA2_ENABLED:true", "base": ""})
    assert t("param_end_not_installed", label="Hysteria2") in final_text(run, snap)
    assert "admin:modules" in _callbacks(final_keyboard(run, snap=snap))


@pytest.mark.parametrize(("data", "section"), [
    ("ipc:menu", nav.ADDRESS), ("dom:menu", nav.DOMAIN), ("cert:menu", nav.CERT), ("dns:zones", nav.CERT),
    ("admin:sshp", nav.SSH_PORT), ("admin:modules", nav.MODULES),
])
def test_the_linked_screens_lead_back_here(data: str, section: nav.Section) -> None:
    assert nav.section_of(data) is section
    _, origin = nav.split(nav.enter(nav.PARAMS, data))
    with nav.origin_scope(origin):
        assert nav.way_out(section) == "prm:menu"
    assert nav.way_out(section) != "prm:menu"
