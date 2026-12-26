"""«🔗 All-in-One» on and off in the bot (docs/subscription.md): services/subscription_switch.py and its
buttons in bot/handlers/admin_bundles.py, on a wizard that records what it is asked to run (the
switch itself: tests/test_wizard_subscription_mode.py)."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest
from test_admin_fallback_ui import FakeCallback, _callbacks
from test_drift_ui import Wizard
from test_settings_params import Store, Totp, Users, _fsm, _run

from bot.handlers import admin_bundles
from bot.wizard_views import final_keyboard, final_text
from i18n import t
from i18n.en import STRINGS as EN
from i18n.ru import STRINGS as RU
from models.enums import KeyBundleStatus
from services.subscription_switch import SubscriptionSwitchService
from services.wizard import parse_status


class Bundles:
    async def list_ids_by_status(self, status: KeyBundleStatus) -> list[int]:
        return [1, 2, 3] if status is KeyBundleStatus.ACTIVE else []


class World:
    def __init__(self) -> None:
        self.wizard, self.totp, self.followed = Wizard(Store()), Totp(), 0
        # How many runs there were when the relays were told that the port goes.
        self.left: list[int] = []
        self.switch = SubscriptionSwitchService(users=Users(), wizard=self.wizard, bundles=Bundles(),  # type: ignore[arg-type]
                                                relays_follow=self.follow, relays_leave=self.leave)
        self.settings = SimpleNamespace(subscription_enabled=False, subscription_public_port=0, hysteria2_sni="vpn.example.net", hysteria2_host="")
        self.services = SimpleNamespace(subscription_switch=self.switch, wizard=self.wizard, users=Users(), totp=self.totp, settings=self.settings)

    def follow(self) -> None:
        self.followed += 1

    async def leave(self) -> None:
        self.left.append(len(self.wizard.started))

    def on(self, port: int = 2096) -> None:
        self.settings.subscription_enabled, self.settings.subscription_public_port = True, port

    async def press(self, data: str) -> FakeCallback:
        callback = FakeCallback(data)
        for handler in admin_bundles.router.callback_query.handlers:
            if (await handler.check(callback))[0]:
                code = handler.callback.__code__
                kwargs: dict[str, Any] = {"services": self.services}
                if "state" in code.co_varnames[:code.co_argcount]:
                    kwargs["state"] = _fsm()
                await handler.callback(callback, **kwargs)
                return callback
        raise AssertionError(f"no handler for {data}")


def _started(world: World) -> list[tuple[str, dict[str, Any], bool]]:
    return [(mode, params, kw["confirmed"]) for mode, params, kw in world.wizard.started]


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> World:
    async def yes(*_: Any) -> bool:
        return True

    monkeypatch.setattr(admin_bundles, "ensure_private_callback", yes)
    monkeypatch.setattr(admin_bundles, "require_superadmin", yes)
    return World()


async def test_off_the_section_explains_and_offers_to_switch_on(world: World) -> None:
    text, markup = (await world.press("admin:aio")).message.edits[-1]
    assert text == t("sub_off_title") and _callbacks(markup) == ["admin:aio:on", "admin:grp:infra"]


async def test_on_starts_a_plan_that_waits_for_its_confirmation(world: World) -> None:
    await world.press("admin:aio:on")
    assert _started(world) == [("subscription", {"action": "on"}, False)]
    assert world.left == []


async def test_a_code_is_asked_for_switching_off_and_not_for_a_plan(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """«✅ Применить» under the plan of switching on has its own (wiz:ok, `wizard_subscription`)."""
    asked: list[str] = []

    async def refuse(*_: Any, action: str) -> bool:
        asked.append(action)
        return False

    monkeypatch.setattr(admin_bundles, "require_totp", refuse)
    await world.press("admin:aio:on")
    assert asked == [] and len(world.wizard.started) == 1
    world.on()
    await world.press("admin:aio:off:yes")
    assert asked == ["wizard_subscription"] and len(world.wizard.started) == 1


async def test_the_section_switches_off_after_saying_what_stops(world: World) -> None:
    world.on()
    text, markup = (await world.press("admin:aio")).message.edits[-1]
    assert text == t("aio_panel_title")
    assert "admin:aio:off" in _callbacks(markup) and "admin:aio:on" not in _callbacks(markup)
    text, markup = (await world.press("admin:aio:off")).message.edits[-1]
    assert text == t("sub_off_confirm", count=3) and _callbacks(markup) == ["admin:aio:off:yes", "admin:aio"]
    assert world.wizard.started == []
    await world.press("admin:aio:off:yes")
    assert _started(world) == [("subscription", {"action": "off"}, True)]
    assert world.left == [0], "the relays do without the port before the run closes it"


async def test_on_without_an_address_from_outside_it_says_so_and_offers_one(world: World) -> None:
    world.on(port=0)
    text, markup = (await world.press("admin:aio")).message.edits[-1]
    assert text.startswith(t("sub_unpublished"))
    assert {"admin:aio:on", "admin:aio:off", "tpl:menu"} <= set(_callbacks(markup))


async def test_an_old_button_does_not_switch_off_what_is_off(world: World) -> None:
    for data in ("admin:aio:off", "admin:aio:off:yes"):
        callback = await world.press(data)
        assert callback.alerts == [(t("err_subscription_disabled"), True)] and callback.message.edits == []
    assert world.wizard.started == []


async def test_one_run_at_a_time_and_none_beside_the_bulk_one(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(admin_bundles, "runner", SimpleNamespace(running=True))
    callback = await world.press("admin:aio:on")
    assert callback.alerts == [(t("aio_already_running"), True)] and world.wizard.started == []


async def test_the_relays_take_the_port_after_either_switch(world: World) -> None:
    for action in ("on", "off"):
        assert await world.switch.after_success(_run(id=7, mode="subscription", params={"action": action})) is None
    assert world.followed == 2


@pytest.mark.parametrize(("state", "phase", "action", "key"), [
    pytest.param("failed", "plan", "on", "sub_end_missing", id="something_is_missing"),
    pytest.param("failed", "plan", "off", "sub_end_unchanged", id="off_was_refused"),
    pytest.param("rolled_back", "execute", "on", "sub_end_back", id="put_back"),
    pytest.param("failed", "execute", "on", "sub_end_failed", id="not_put_back"),
])
def test_an_unsuccessful_run_says_where_the_server_is(state: str, phase: str, action: str, key: str) -> None:
    said = "The subscription is not switched on. What is missing:\n• the bot manages no certificate here yet: issue or adopt one in «🔐 Certificate and DNS»"
    snap = parse_status("\n".join(json.dumps(line) for line in (
        {"event": "launched", "phase": phase}, {"event": "result", "text": said, "verdict": "refused"},
        {"event": "finished", "outcome": state, "phase": phase})))
    run = _run(id=7, mode="subscription", params={"action": action}, state=state, phase=phase, active=False)
    text, buttons = final_text(run, snap), _callbacks(final_keyboard(run, snap=snap))
    assert "нет сертификата, которым управляет бот" in text and t(key) in text
    assert "admin:aio" in buttons
    # What is missing is put right on these two screens.
    assert ({"cert:menu", "admin:modules"} <= set(buttons)) is (key == "sub_end_missing")


def test_the_steps_have_their_names_in_both_languages() -> None:
    for strings in (RU, EN):
        for step in ("files", "start", "env", "stop", "port", "ready", "check"):
            assert f"install_step_sub_{step}" in strings
