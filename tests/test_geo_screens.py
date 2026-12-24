"""«📦 Geo-файлы» (bot/handlers/admin_geo.py) over the real service and a GitHub on the loopback.

* the switch, the release before and every change of an own category ask for the TOTP code;
* an update refused or failed says so in the same message; one the bot's stop cut off is done anew;
* the schedule is chosen in the admin's own time and stored in UTC.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Iterator
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest
from geo_fakes import NEW, OLD, originals
from test_geo_service import WEDNESDAY, _World, world  # noqa: F401 (the fixture)
from test_key_bundle_reconcile import ADMIN, OWNER
from test_key_templates import estate  # noqa: F401 (the fixture)
from test_relay_subscriptions import _callbacks
from test_template_editing import _State
from test_template_text_editor import _Bot, _Callback, _file, _typed

from adapters.https_probe import Fetched
from bot.fsm.states import GeoStates
from bot.geo import check_text, days_of, geo_failed_text, menu_text, release_date
from bot.handlers import admin_geo as panel
from bot.handlers import admin_schedule
from i18n import t
from services import geo_admin as ga
from services.errors import ServiceError
from services.tracked_ops import TrackedOp, TrackedOps
from utils.display_time import parse_zone, use_zone, zone


async def _allow(*_args: object, **_kwargs: object) -> bool:
    return True


@pytest.fixture
def gate(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """What asked for the code."""
    asked: list[str] = []

    async def require_totp(callback: Any, *_args: object, action: str, **_kwargs: object) -> bool:
        asked.append(f"{action} {callback.data}")
        return True

    monkeypatch.setattr(panel, "ensure_private_callback", _allow)
    monkeypatch.setattr(panel, "ensure_private_message", _allow)
    monkeypatch.setattr(panel, "require_totp", require_totp)
    return asked


@pytest.fixture
def services(world: _World, gate: list[str]) -> Any:  # noqa: F811
    return SimpleNamespace(users=world.geo.users, geo=world.geo, routing=world.routing, settings=world.settings,
                           tracked_ops=TrackedOps(world.estate.db))


@pytest.fixture
def other_zone() -> Iterator[Any]:
    before = zone()
    yield use_zone
    use_zone(before)


async def _press(services: Any, handler: Any, data: str, state: Any = None, user_id: int = ADMIN) -> _Callback:
    callback = _Callback(data, user_id)
    if handler in (panel.geo_plan, panel.geo_own_delete_plan):
        await handler(callback, services)
    else:
        await handler(callback, state=state or _State(), services=services)
    return callback


async def _type(services: Any, handler: Any, message: Any, state: _State, bot: Any = None) -> list[tuple[str, Any]]:
    message.from_user = SimpleNamespace(id=ADMIN)
    if handler is panel.geo_own_entries:
        await handler(message, state, services, bot or _Bot())
    else:
        await handler(message, state, services)
    return list(message.sent)


# ── the switch and the update ────────────────────────────────────────────────


async def test_it_is_off_until_the_plan_is_confirmed(world: _World, services: Any, gate: list[str]) -> None:  # noqa: F811
    text, markup = (await _press(services, panel.geo_menu, "geo:menu")).message.edits[-1]
    assert t("geo_off") in text and _callbacks(markup) == ["geo:on", "geo:up", "geo:when", "geo:own", "geo:look", "rt:menu"]
    plan = (await _press(services, panel.geo_plan, "geo:on")).message.edits[-1]
    assert _callbacks(plan[1]) == ["geo:okon", "geo:menu"] and not gate and not world.releases.asked

    done = await _press(services, panel.geo_on, "geo:okon")
    assert gate == ["routing geo:okon"]
    assert release_date(OLD) in done.message.edits[-1][0] and t("geo_done_on") in done.message.edits[-1][0]
    assert await services.tracked_ops.all() == [], "a finished one is not done again after a restart"
    text, markup = (await _press(services, panel.geo_menu, "geo:menu")).message.edits[-1]
    assert t("geo_on") in text and "category-ru — 3" in text and "geo:check" in _callbacks(markup)

    await _press(services, panel.geo_off, "geo:okoff")
    assert gate[-1] == "routing geo:okoff" and not (await world.geo.state()).on


async def test_a_new_release_and_the_way_back(world: _World, services: Any, gate: list[str]) -> None:  # noqa: F811
    await _press(services, panel.geo_on, "geo:okon")
    same = await _press(services, panel.geo_update, "geo:up")
    assert same.message.edits[-1][0] == t("geo_done_same", date=release_date(OLD))
    world.releases.files[NEW], world.releases.latest = originals(), NEW
    fresh = await _press(services, panel.geo_update, "geo:up")
    assert fresh.message.edits[-1][0] == t("geo_done_new", date=release_date(NEW))
    markup = (await _press(services, panel.geo_menu, "geo:menu")).message.edits[-1][1]
    assert f"geo:back:{OLD}" in _callbacks(markup)
    plan = (await _press(services, panel.geo_plan, f"geo:back:{OLD}")).message.edits[-1]
    assert release_date(OLD) in plan[0] and release_date(NEW) in plan[0] and _callbacks(plan[1])[0] == f"geo:okback:{OLD}"
    await _press(services, panel.geo_back, f"geo:okback:{OLD}")
    assert (await world.geo.state()).current == OLD and gate[-1] == f"routing geo:okback:{OLD}"
    # The same button once more: that release stands already.
    again = await _press(services, panel.geo_back, f"geo:okback:{OLD}")
    assert again.answers[-1][1] and (await world.geo.state()).current == OLD


async def test_a_refusal_takes_the_place_of_the_progress(world: _World, services: Any) -> None:  # noqa: F811
    world.releases.down = True
    failed = await _press(services, panel.geo_update, "geo:up")
    text, markup = failed.message.edits[-1]
    assert text == "❌ " + t("geo_err_source_answer") and _callbacks(markup) == ["geo:menu"]
    assert await services.tracked_ops.all() == []
    async with world.geo._work:
        busy = await _press(services, panel.geo_update, "geo:up")
        assert busy.message.edits[-1][0] == "❌ " + t("geo_err_busy")
        assert await services.tracked_ops.all() == [], "the one that runs keeps its own place"


async def test_a_restart_in_the_middle_does_the_update_anew(world: _World, services: Any) -> None:  # noqa: F811
    sent: list[str] = []

    class Telegram:
        async def edit_message_text(self, text: str, *, chat_id: int, message_id: int, reply_markup: Any = None) -> None:
            assert (chat_id, message_id) == (ADMIN, 77)
            sent.append(text)

    reached, never = asyncio.Event(), asyncio.Event()
    latest = world.geo.source.latest

    async def hangs() -> str:
        reached.set()
        await never.wait()
        return ""

    world.geo.source.latest = hangs  # type: ignore[method-assign]
    op = TrackedOp(kind=panel.OP_KIND, target=panel.OP_TARGET, started_at=int(time.time()), initiator=ADMIN, chat_id=ADMIN, message_id=77,
                   data={"on": True})
    screen = panel.StoredMessage(bot=Telegram(), chat_id=ADMIN, message_id=77)
    running = asyncio.create_task(panel.run_update(services, op, screen))
    await asyncio.wait_for(reached.wait(), 5)
    running.cancel()
    await asyncio.gather(running, return_exceptions=True)
    assert not (await world.geo.state()).on and not any("❌" in text for text in sent)

    world.geo.source.latest = latest  # type: ignore[method-assign]
    ops = services.tracked_ops = TrackedOps(world.estate.db)
    stored = await ops.all()
    assert [(item.kind, item.data) for item in stored] == [(panel.OP_KIND, {"on": True})]
    panel.install_geo_resumer(Telegram(), services)
    assert await ops.resume_on_startup() == 1
    await asyncio.wait_for(asyncio.gather(*ops._tasks), 10)
    assert (await world.geo.state()).on and t("geo_done_on") in sent[-1] and await ops.all() == []


# ── the schedule ─────────────────────────────────────────────────────────────


async def test_the_schedule_is_local_on_the_screen_and_utc_in_the_store(
    world: _World, services: Any, other_zone: Any,  # noqa: F811
) -> None:
    other_zone(parse_zone("UTC+3"))
    text, markup = (await _press(services, panel.geo_schedule, "geo:when")).message.edits[-1]
    labels = {button.callback_data: button.text for row in markup.inline_keyboard for button in row}
    assert t("geo_when_off") in text
    # 02:00 UTC, the default, is not on the list of every three hours and is shown all the same.
    assert labels["geo:w:week:2:2"] in ("✅ 05:00", f"✅ {t('geo_day_2')}")
    assert "geo:w:week:0:2" in labels and labels["geo:w:week:0:2"] == "03:00"
    await _press(services, panel.geo_schedule, "geo:w:week:21:2")
    state = await world.geo.state()
    assert (state.every, state.hour, state.weekday) == ("week", 21, 2)
    # 21:00 UTC on Wednesday is Thursday already, three hours to the east.
    assert dict(days_of(state, WEDNESDAY))[2] == t("geo_day_3")
    off = (await _press(services, panel.geo_schedule, "geo:w:off:21:2")).message.edits[-1]
    assert not [data for data in _callbacks(off[1]) if re.match(r"geo:w:off:(?!21)", data)], "no hours without a schedule"
    wrong = await _press(services, panel.geo_schedule, "geo:w:day:99:9")
    assert wrong.answers[-1][1] and (await world.geo.state()).every == "off"


async def test_the_common_schedule_names_the_update_only_while_it_is_on(world: _World, services: Any) -> None:  # noqa: F811
    assert await admin_schedule._geo(services) == ""
    await world.geo.update(ADMIN, switch_on=True)
    assert t("geo_every_week") in await admin_schedule._geo(services)
    assert await admin_schedule._geo(SimpleNamespace()) == ""


# ── the own categories ───────────────────────────────────────────────────────


async def test_an_own_category_from_its_name_to_its_end(world: _World, services: Any, gate: list[str]) -> None:  # noqa: F811
    state = _State()
    await _press(services, panel.geo_own_new, "geo:new", state)
    assert state.state == GeoStates.name.state
    assert (await _type(services, panel.geo_own_name, _typed("Мои сайты"), state))[-1][0] == t("geo_err_own_name")
    await _type(services, panel.geo_own_name, _typed("Direct"), state)
    assert state.state == GeoStates.entries.state
    # Every wrong line is told of at once, and nothing is offered to save.
    wrong, markup = (await _type(services, panel.geo_own_entries, _typed("a.example.net\ngeosite:ru\n300.1.1.1/8"), state))[-1]
    assert "2" in wrong and "3" in wrong and "geo:os" not in _callbacks(markup)
    message, bot = _file("a.example.net\n192.0.2.0/24 # the office\n".encode("utf-16"))
    text, markup = (await _type(services, panel.geo_own_entries, message, state, bot))[-1]
    assert "domain:a.example.net" in text and "192.0.2.0/24" in text and "geo:os" in _callbacks(markup)
    assert await world.geo.own() == {} and not gate
    await _press(services, panel.geo_own_save, "geo:os", state)
    assert gate == ["routing geo:os"] and state.state is None
    assert (await world.geo.own())["my-direct"].entries == ("domain:a.example.net", "192.0.2.0/24")
    # Pressed again: nothing is being typed any more.
    assert (await _press(services, panel.geo_own_save, "geo:os", state)).answers[-1][1]

    # Two admins with the same list open: the second save does not undo the first.
    first, second = _State(), _State()
    for one in (first, second):
        shown = await _press(services, panel.geo_own_edit, "geo:oe:my-direct", one)
        assert "domain:a.example.net" in shown.message.edits[-1][0]
    await _type(services, panel.geo_own_entries, _typed("b.example.net"), first)
    await _type(services, panel.geo_own_entries, _typed("c.example.net"), second)
    await _press(services, panel.geo_own_save, "geo:os", first)
    stale = await _press(services, panel.geo_own_save, "geo:os", second)
    assert stale.answers[-1][0] == t("geo_err_own_stale")
    assert (await world.geo.own())["my-direct"].entries == ("domain:b.example.net",)

    plan = (await _press(services, panel.geo_own_delete_plan, "geo:od:my-direct")).message.edits[-1]
    assert _callbacks(plan[1]) == ["geo:okod:my-direct", "geo:o:my-direct"]
    await _press(services, panel.geo_own_delete, "geo:okod:my-direct")
    assert await world.geo.own() == {} and gate[-1] == "routing geo:okod:my-direct"
    gone = await _press(services, panel.geo_own_card, "geo:o:my-direct")
    assert gone.answers[-1][0] == t("geo_err_own_gone")


# ── looking and checking ─────────────────────────────────────────────────────


async def test_where_a_site_goes(world: _World, services: Any) -> None:  # noqa: F811
    await world.geo.update(ADMIN)
    state = _State()
    await _press(services, panel.geo_look_ask, "geo:look", state)
    sent = await _type(services, panel.geo_look, _typed("https://shop.ru/a?b"), state)
    assert t("rt_way_direct") in sent[-1][0] and "geosite:category-ru" in sent[-1][0]
    # The next one at once.
    assert (await _type(services, panel.geo_look, _typed("не адрес"), state))[-1][0] == t("geo_err_target")
    assert state.state == GeoStates.look.state
    sent = await _type(services, panel.geo_look, _typed("198.51.100.7"), state)
    assert t("rt_way_proxy") in sent[-1][0] and "geoip:de" in sent[-1][0]


def test_the_check_names_every_way_and_what_is_wrong() -> None:
    good = {kind: Fetched("", 200, 2048, "ab", 0.41) for kind in ("geoip", "geosite")}
    text = check_text([
        ga.PathCheck(None, "sub.example.net", good, True),
        ga.PathCheck("r1", "r1.example.net", {**good, "geoip": Fetched("tls", 0, 0, "", 0.1)}, False),
        ga.PathCheck("r2", "r2.example.net", {**good, "geoip": Fetched("status", 404, 0, "", 0.1)}, False),
        ga.PathCheck("r3", "r3.example.net", good, False),
    ])
    lines = text.splitlines()[2:]
    assert [line[0] for line in lines] == ["✅", "❌", "❌", "❌"]
    assert t("geo_check_tls") in lines[1] and "404" in lines[2] and t("geo_check_other") in lines[3]
    assert t("geo_check_good") not in text


# ── who may ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("name", "data"), [
    ("geo_menu", "geo:menu"), ("geo_plan", "geo:on"), ("geo_on", "geo:okon"), ("geo_off", "geo:okoff"), ("geo_update", "geo:up"),
    ("geo_back", f"geo:okback:{OLD}"), ("geo_schedule", "geo:w:day:3:0"), ("geo_own", "geo:own"), ("geo_own_card", "geo:o:my-a"),
    ("geo_own_new", "geo:new"), ("geo_own_edit", "geo:oe:my-a"), ("geo_own_save", "geo:os"), ("geo_own_delete_plan", "geo:od:my-a"),
    ("geo_own_delete", "geo:okod:my-a"), ("geo_check", "geo:check"), ("geo_look_ask", "geo:look"),
])
async def test_only_a_superadmin_gets_in(world: _World, services: Any, gate: list[str], name: str, data: str) -> None:  # noqa: F811
    callback = await _press(services, getattr(panel, name), data, user_id=OWNER)
    assert callback.answers[-1][1] and not callback.message.edits and not gate
    assert not world.releases.asked and await world.geo.state() == ga.GeoState()


async def test_the_words_of_a_failed_update_and_of_a_problem(world: _World, services: Any) -> None:  # noqa: F811
    await world.geo.update(ADMIN, switch_on=True)
    overview = await world.geo.overview(ADMIN)
    error = ServiceError("x", key="geo_err_category", params={"name": "geosite:<gone>", "version": OLD})
    text = menu_text(replace(overview, state=replace(overview.state, error="geo_err_source_network"), problems=(("A<b", error),)))
    assert t("geo_err_source_network") in text and "A&lt;b" in text and "geosite:&lt;gone&gt;" in text
    assert t("geo_err_source_digest") in geo_failed_text(ServiceError("x", key="geo_err_source_digest"))
    assert release_date("nonsense") == "nonsense"
