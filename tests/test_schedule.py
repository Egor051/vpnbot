"""«🗓 Расписание» and the maintenance window (services/schedule.py, bot/schedule_views.py,
bot/handlers/admin_schedule.py, docs/timezone.md).

* A window that meets the scheduled reboot of ANY server is refused by the service, whatever
  button asked; the nearest free one is offered; a stored one that meets it is shown and fixed.
* The window is a list; the buttons of old messages open it instead of moving the window.
* The timers of the repository are the ones the screen tells of.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_admin_wizard_handlers import FakeTotp, fsm
from test_packages_service import ADMIN, Users, World, managed
from test_relay_reboot import _facts

from bot import nav
from bot.fsm.states import DisplayZoneStates, TotpStates
from bot.handlers import admin_schedule as screen
from bot.schedule_views import backup_line
from i18n import t, use_locale
from services.display_zone import DisplayZoneService
from services.errors import InvalidOperation, ServiceError
from services.packages import META_SETTINGS, PackagesSettings
from services.schedule import (
    DAILY_TIMERS,
    RebootSlot,
    daily_timers,
    nearest_free,
    reboot_schedule,
    window_conflicts,
)
from utils import display_time as dt

pytestmark = pytest.mark.timeout(30)
REPO = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 23, 12, tzinfo=UTC)
MAIN = RebootSlot("main", minutes=(60,))
CLASH = '{"mode": "auto_security", "window_start": 0, "window_hours": 2}'


@pytest.fixture(autouse=True)
def _default_zone(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    async def private(*_: object, **__: object) -> bool:
        return True

    monkeypatch.setattr(screen, "ensure_private_callback", private)
    monkeypatch.setattr(screen, "ensure_private_message", private)
    before = dt.zone()
    yield
    dt.use_zone(before)


class Screen:
    def __init__(self) -> None:
        self.message_id = 9
        self.chat = SimpleNamespace(id=ADMIN)
        self.edits: list[tuple[str, Any]] = []
        self.sent: list[str] = []

    async def edit_text(self, text: str, reply_markup: Any = None, **_: Any) -> None:
        self.edits.append((text, reply_markup))

    async def answer(self, text: str, **_: Any) -> Any:
        self.sent.append(text)
        return SimpleNamespace(message_id=10)


class Callback:
    def __init__(self, data: str, user_id: int = ADMIN) -> None:
        self.data = data
        self.from_user = SimpleNamespace(id=user_id)
        self.message = Screen()
        self.answers: list[str] = []

    async def answer(self, text: str | None = None, show_alert: bool | None = None, **_: Any) -> None:
        self.answers.append(text or "")


def rebooting(relay_id: int, name: str, facts: dict[str, Any] | None) -> Any:
    relay = managed(relay_id, name, None)
    agent = replace(relay.agent, last_status={"reboot": facts} if facts is not None else {})
    return replace(relay, agent=agent)


# ── the rule ─────────────────────────────────────────────────────────────────
@pytest.mark.parametrize(("start", "hours", "meets"), [
    (1, 1, True), (0, 2, True), (0, 1, False), (23, 3, True), (22, 3, False), (2, 6, False), (20, 6, True)],
    ids=["at_its_start", "inside", "ends_at_it", "over_midnight", "over_midnight_free", "after", "long"])
def test_a_window_against_mains_reboot(start: int, hours: int, meets: bool) -> None:
    assert bool(window_conflicts(start, hours, [MAIN])) is meets


def test_a_server_that_is_still_booting_meets_the_window() -> None:
    late = RebootSlot("ru1", 1, (2 * 60 + 50,))
    assert window_conflicts(3, 2, [late]) == (late,), "02:50 and a quarter of an hour"
    assert not window_conflicts(3, 2, [replace(late, minutes=(2 * 60 + 45,))])
    assert window_conflicts(0, 1, [replace(late, minutes=(23 * 60 + 50,))]), "over midnight"


def test_the_nearest_free_window() -> None:
    assert nearest_free(0, 2, [MAIN]) == 23, "two hours away on the other side"
    assert nearest_free(3, 2, [MAIN]) == 3, "free itself"
    six_hours = [RebootSlot(f"r{i}", i, (60 + 30 * i,)) for i in range(13)]  # 01:00 … 07:00, every slot of the bot
    assert nearest_free(3, 6, six_hours) == 8 and not window_conflicts(8, 6, six_hours)
    everywhere = [RebootSlot("x", 1, tuple(range(0, 1440, 60)))]
    assert nearest_free(3, 1, everywhere) is None


def test_the_slots_of_the_servers() -> None:
    relays = [rebooting(1, "he2", _facts(120)), rebooting(2, "ru1", _facts(30, calendar="02:00")),
              rebooting(3, "old", None), rebooting(4, "bad", {"offset_min": "x"})]
    main, ru1, he2, *rest = reboot_schedule(relays, NOW, {1})
    assert main.name == "main" and main.minutes == (60,)
    assert main.next_run == int(datetime(2026, 12, 25, 1, tzinfo=UTC).timestamp())
    assert ru1.minutes == (120, 90), "systemd's time now, and .env's after the next deploy"
    assert he2.minutes == (180,) and he2.carries and not ru1.carries
    assert {(s.name, s.known, s.minutes) for s in rest} == {("old", False, ()), ("bad", True, ())}


def test_the_daily_timers_are_the_repositorys() -> None:
    files = {"host_check": "deploy/host/systemd/vpn-bot-host-check.timer", "pkg_check": "deploy/host/systemd/vpn-pkg-check.timer",
             "ip2asn": "deploy/vpn-bot-ip2asn.timer"}
    for key, spread in DAILY_TIMERS:
        text = (REPO / files[key]).read_text(encoding="utf-8")
        assert re.search(r"^OnCalendar=daily$", text, re.M), key
        found = re.search(r"^RandomizedDelaySec=(\d+)(h|min)$", text, re.M)
        assert found is not None and int(found[1]) * (60 if found[2] == "h" else 1) == spread, key
    assert daily_timers(None)[0].minute == 0 and daily_timers(timedelta(hours=3))[0].minute == 21 * 60


# ── the service ──────────────────────────────────────────────────────────────
@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


async def test_the_service_refuses_a_window_that_meets_any_reboot(world: World) -> None:
    world.relays.relays = [rebooting(1, "ru1", _facts(30)), rebooting(2, "he2", _facts(150))]  # 01:30, 03:30 UTC
    for start, hours, name in ((1, 1, "main, ru1"), (3, 2, "he2"), (23, 6, "main, ru1, he2")):
        with pytest.raises(InvalidOperation) as refused:
            await world.svc.set_window(ADMIN, start, hours)
        assert refused.value.key == "packages_window_busy" and refused.value.params == {"names": name}
    assert world.audit.rows == [] and (await world.svc.settings()).window_start == 3, "nothing was saved"
    assert (await world.svc.set_window(ADMIN, 4, 2)).window_start == 4


async def test_a_stored_window_that_meets_a_reboot_is_fixed(world: World) -> None:
    world.meta.values[META_SETTINGS] = CLASH
    with pytest.raises(ServiceError):
        await world.svc.fix_window(2)
    assert await world.svc.fix_window(ADMIN) == PackagesSettings("auto_security", 23, 2)
    rows = len(world.audit.rows)
    assert await world.svc.fix_window(ADMIN) == PackagesSettings("auto_security", 23, 2)
    assert rows == 1 and len(world.audit.rows) == 1, "a free one stays"


# ── the screens ──────────────────────────────────────────────────────────────
def _services(world: World, *, code: bool = False) -> Any:
    zones = DisplayZoneService(store=world.meta, users=Users(), audit=world.audit)  # type: ignore[arg-type]
    return SimpleNamespace(users=Users(), packages=world.svc, display_zone=zones, full_backup=None,
                           totp=FakeTotp(enabled=code))


def _shown(callback: Callback) -> tuple[str, dict[str, str]]:
    text, markup = callback.message.edits[-1]
    return text, {nav.split(b.callback_data)[0]: b.text for row in markup.inline_keyboard for b in row}


@pytest.mark.parametrize("lang", ["ru", "en"])
async def test_the_schedule_tells_of_everything(world: World, lang: str) -> None:
    world.relays.relays = [rebooting(1, "he2", _facts(120)), rebooting(3, "old", None)]
    world.relays.carrying = {1}
    with use_locale(lang):
        callback = Callback("sched:menu")
        await screen.schedule_menu(callback, fsm(), _services(world))  # type: ignore[arg-type]
        text, buttons = _shown(callback)
        assert t("sched_conflict", names="he2") in text and "sched:fix" in buttons, "03:00 UTC is in 03:00-05:00"
        assert t("sched_reboot_unknown", name="old") in text and t("sched_backup_off") in text
    assert "06:00–08:00" in text and "(03:00–05:00 UTC)" in text and "(01:00 UTC)" in text and "(03:00 UTC)" in text
    assert "sched_" not in text and {"pkg:win", "tz:menu"} <= set(buttons)


async def test_a_window_is_chosen_from_the_list(world: World) -> None:
    services = _services(world)
    for data in ("pkg:win", "pkg:winh"):  # both buttons of an old message
        callback = Callback(data)
        await screen.window_menu(callback, fsm(), services)  # type: ignore[arg-type]
        assert (await world.svc.settings()) == PackagesSettings("manual", 3, 2), "it moves nothing"
    _, buttons = _shown(callback)
    assert buttons["pkg:ws:3:2"] == "✅ 06:00" and buttons["pkg:ws:0:2"] == "⛔ 03:00"
    starts = [data for data in buttons if data.startswith("pkg:ws:")]
    assert len(starts) == 24 and starts[0] == "pkg:ws:21:2", "by the local clock: 21:00 UTC is midnight"
    callback = Callback("pkg:wl:4")
    await screen.window_menu(callback, fsm(), services)  # type: ignore[arg-type]
    assert "pkg:ws:3:4" in _shown(callback)[1] and (await world.svc.settings()).window_hours == 2
    taken = Callback("pkg:ws:5:4")
    await screen.window_set(taken, fsm(), services)  # type: ignore[arg-type]
    assert (await world.svc.settings()) == PackagesSettings("manual", 5, 4)
    assert "08:00–12:00 МСК (05:00–09:00 UTC)" in _shown(taken)[0]


async def test_a_window_with_a_reboot_in_it_is_refused_with_an_offer(world: World) -> None:
    callback = Callback("pkg:ws:0:2")
    await screen.window_set(callback, fsm(), _services(world, code=True))  # type: ignore[arg-type]
    assert (await world.svc.settings()).window_start == 3 and not callback.message.edits
    said = " ".join(callback.answers)
    assert "main" in said and "02:00–04:00 МСК (23:00–01:00 UTC)" in said


async def test_the_code_is_asked_before_a_window_changes(world: World) -> None:
    world.meta.values[META_SETTINGS] = CLASH
    services = _services(world, code=True)
    for handler, data in ((screen.window_set, "pkg:ws:5:4"), (screen.schedule_fix, "sched:fix")):
        state = fsm()
        await handler(Callback(data), state, services)  # type: ignore[arg-type]
        assert await state.get_state() == TotpStates.gate_code.state
    assert world.meta.values[META_SETTINGS] == CLASH
    services.totp = FakeTotp(enabled=False)
    callback = Callback("sched:fix")
    await screen.schedule_fix(callback, fsm(), services)  # type: ignore[arg-type]
    assert (await world.svc.settings()).window_start == 23 and "sched:fix" not in _shown(callback)[1]


async def test_a_stranger_changes_nothing(world: World) -> None:
    services = _services(world)
    for handler, data in ((screen.schedule_menu, "sched:menu"), (screen.schedule_fix, "sched:fix"), (screen.window_menu, "pkg:win"),
                          (screen.window_set, "pkg:ws:5:4"), (screen.zone_menu, "tz:menu"), (screen.zone_set, "tz:set:300"),
                          (screen.zone_other, "tz:other")):
        callback = Callback(data, user_id=5)
        await handler(callback, fsm(), services)  # type: ignore[arg-type]
        assert not callback.message.edits, data
    assert dt.zone().key == "UTC+3" and world.audit.rows == []


async def test_the_zone_is_chosen_or_typed(world: World) -> None:
    services = _services(world)
    menu = Callback("tz:menu")
    await screen.zone_menu(menu, fsm(), services)  # type: ignore[arg-type]
    assert _shown(menu)[1]["tz:set:180"].startswith("✅ UTC+3")
    chosen = Callback("tz:set:300")
    await screen.zone_set(chosen, fsm(), services)  # type: ignore[arg-type]
    assert dt.zone().key == "UTC+5" and _shown(chosen)[1]["tz:set:300"].startswith("✅ UTC+5")
    broken = Callback("tz:set:999")
    await screen.zone_set(broken, fsm(), services)  # type: ignore[arg-type]
    assert dt.zone().key == "UTC+5" and not broken.message.edits
    state = fsm()
    await screen.zone_other(Callback("tz:other"), state, services)  # type: ignore[arg-type]
    assert await state.get_state() == DisplayZoneStates.zone.state
    answers: list[str] = []

    async def answer(text: str, **_: Any) -> None:
        answers.append(text)

    for typed in ("<nowhere>", "Europe/Berlin"):
        message = SimpleNamespace(text=typed, from_user=SimpleNamespace(id=chosen.from_user.id), answer=answer)
        await screen.zone_input(message, state, services)  # type: ignore[arg-type]
    assert "&lt;nowhere&gt;" in answers[0] and "Europe/Berlin" in answers[1]
    assert dt.zone().key == "Europe/Berlin" and await state.get_state() is None


def test_the_backup_line() -> None:
    assert backup_line(0, "2026-12-23T01:00:00+00:00", None) == t("sched_backup_off")
    line = backup_line(24, "2026-12-23T01:00:00+00:00", datetime(2026, 12, 24, 1, tzinfo=UTC))
    assert "23.12.2026 04:00 МСК" in line and "24.12.2026 04:00 МСК (01:00 UTC)" in line
