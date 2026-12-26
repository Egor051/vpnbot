"""«🛟 Следить за main» in the bot (services/main_watch.py, bot/handlers/relay_watch.py,
docs/rescue-bot.md): a real relay service over simulated agents, no SSH, no Telegram."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from relay_world import HE2, HE3, MAIN, RU1, Roles, SimClient, SimRelay
from test_admin_fallback_ui import FakeCallback
from test_relay import ADMIN
from test_relay_admin import MODERATOR

import i18n
from bot.handlers import relay_watch
from bot.keyboards.admin_relays import relay_card_keyboard
from models.dto import Relay
from services.errors import AccessDenied, InvalidOperation, ServiceError
from services.main_watch import META_RELAYS, RETRY_SECONDS, MainWatchService
from services.relay_ssh import AgentReply, RelaySshError
from services.relays import watches_main

TOKEN, OTHER = "123456789:" + "R" * 35, "123456789:" + "S" * 35
SECOND = 200


class Watched(SimRelay):
    """A relay whose agent has the watch (agent 22)."""

    config: dict[str, Any] | None = None
    failed = ""
    seen, error = "ok", ""

    def report(self) -> dict[str, Any]:
        if self.config is None:
            return {"enabled": False}
        return {"enabled": True, "mark": self.config["mark"], "bot": self.config["token"].partition(":")[0], "seen": self.seen, "told": "",
                "error": self.error, "at": 1000}

    def facts(self, *, with_check: bool) -> dict[str, Any]:
        return {**super().facts(with_check=with_check), **({"main_watch": self.report()} if int(self.agent) >= 22 else {})}

    def watch(self, request: str, stdin: str | None) -> AgentReply:
        if request == "main-watch-off":
            self.config = None
            return AgentReply(0, {"ok": True, "main_watch": self.report()})
        assert stdin is not None
        config = json.loads(stdin)
        if self.failed:
            return AgentReply(4, {"ok": False, "error": "not set up", "main_watch": {"enabled": False, "failed": self.failed}})
        self.config = config
        return AgentReply(0, {"ok": True, "main_watch": self.report()})


class WatchClient(SimClient):
    async def call(self, host: str, port: int, request: str, *, alias: str, host_key: str | None, timeout: float = 60.0,
                   sensitive: Any = (), stdin: str | None = None, via: Any = None, **kw: Any) -> AgentReply:
        if not request.startswith("main-watch"):
            return await super().call(host, port, request, alias=alias, host_key=host_key, timeout=timeout, via=via, **kw)
        self.calls.append((host, request))
        sim = self.hosts[host]
        if sim.down:
            raise RelaySshError(f"{host}: timed out", key="relay_ssh_timeout")
        assert isinstance(sim, Watched)
        return sim.watch(request, stdin)


class Rescue:
    """services/rescue.py as the watch uses it."""

    def __init__(self) -> None:
        self.token: str | None = TOKEN
        self.admin_ids = {ADMIN}

    async def share(self) -> tuple[str, str] | None:
        return None if self.token is None else (self.token, "")

    async def status(self) -> Any:
        return SimpleNamespace(configured=self.token is not None)

    async def language(self, user: int) -> str | None:
        return "en" if user == SECOND else None


class World(Roles):
    async def start(self, **settings: Any) -> World:
        await super().start(**settings)
        self.sim = WatchClient()
        self.relay_service.client = self.sim  # type: ignore[assignment]
        self.rescue, self.mono = Rescue(), [1000.0]
        self.main_ip: str | None = MAIN
        self.watch = MainWatchService(
            relays=self.relay_service, rescue=self.rescue, store=self.db, settings=self.settings,  # type: ignore[arg-type]
            main_ipv4=AsyncMock(side_effect=lambda: self.main_ip), failover_on=lambda: self.failover.config.enabled, monotonic=lambda: self.mono[0])
        self.relay_service.status_listeners.append(self.watch.relay_status)
        self.relay_service.leaving = self.watch.leaving
        return self

    async def relay(self, name: str, ip: str, location: str = "external", *, agent: str = "22") -> Relay:
        relay = await self.add(name, ip, location, agent=agent)
        old, new = self.sim.hosts[ip], Watched(self.sim.hosts[ip].target, agent=agent)
        new.resolve = old.resolve
        self.sim.hosts[ip] = new
        await self.poll(relay.id)
        return await self.get(relay.id)

    def host(self, ip: str) -> Watched:
        found = self.sim.hosts[ip]
        assert isinstance(found, Watched)
        return found

    async def poll(self, relay_id: int) -> None:
        """One status and what the watch does after it."""
        await self.status(relay_id)
        if self.watch._task is not None:
            await self.watch._task

    async def close(self) -> None:
        await self.watch.shutdown()
        await super().close()


@pytest.fixture
async def world(tmp_path: Path) -> Any:
    w = await World(tmp_path).start()
    yield w
    await w.close()


async def test_the_token_goes_through_stdin_and_stays_nowhere(world: World, caplog: pytest.LogCaptureFixture) -> None:
    he = await world.relay("he2", HE2)
    assert (await world.watch.view(ADMIN, he.id)).state == "off"
    view = await world.watch.enable(ADMIN, he.id)
    assert view.state == "ok" and view.on and watches_main(await world.get(he.id))
    got = world.host(HE2).config
    assert got is not None
    assert (got["token"], got["greet"], got["host"], got["port"], got["name"]) == (TOKEN, ADMIN, MAIN, 443, "he2")
    assert got["ssh"] == [world.settings.ssh_port, 22] and got["admins"] == [{"id": ADMIN, "lang": "ru"}] and got["failover"] is False
    assert got["api_base"] == "https://api.telegram.org"
    assert world.sim.requests(HE2, "main-watch") == ["main-watch-set"]
    dump = "\n".join([line async for line in world.db.conn.iterdump()])
    assert "he2" in dump and TOKEN not in dump and TOKEN not in repr(world.audit.rows) and TOKEN not in caplog.text
    assert "relay_main_watch_on" in world.audit.actions()


async def test_only_a_relay_abroad_with_a_new_agent_and_a_rescue_bot(world: World) -> None:
    ru, old, he = await world.relay("ru1", RU1, "internal"), await world.relay("he3", HE3, agent="21"), await world.relay("he2", HE2)
    for relay, key in ((ru, "main_watch_err_location"), (old, "relay_agent_outdated")):
        with pytest.raises(InvalidOperation) as caught:
            await world.watch.enable(ADMIN, relay.id)
        assert caught.value.key == key
    assert (await world.watch.view(ADMIN, old.id)).state == "old_agent"
    world.rescue.token = None
    with pytest.raises(InvalidOperation) as caught:
        await world.watch.enable(ADMIN, he.id)
    assert caught.value.key == "main_watch_err_no_rescue"
    assert (await world.watch.view(ADMIN, he.id)).state == "no_rescue"
    with pytest.raises(AccessDenied):
        await world.watch.enable(MODERATOR, he.id)
    assert not [r for _, r in world.sim.calls if r.startswith("main-watch")]


@pytest.mark.parametrize("failed", ["start", "token", "net"])
async def test_a_relay_that_cannot_write_is_not_on(world: World, failed: str) -> None:
    he = await world.relay("he2", HE2)
    world.host(HE2).failed = failed
    with pytest.raises(ServiceError) as caught:
        await world.watch.enable(ADMIN, he.id)
    assert caught.value.key == f"main_watch_err_{failed}" and await world.watch.chosen() == set()
    await world.poll(he.id)
    assert (await world.watch.view(ADMIN, he.id)).state == "off" and len(world.sim.requests(HE2, "main-watch")) == 1


async def test_off_deletes_the_token_even_from_a_relay_that_was_away(world: World) -> None:
    he = await world.relay("he2", HE2)
    await world.watch.enable(ADMIN, he.id)
    world.host(HE2).down = True
    with pytest.raises(ServiceError):
        await world.watch.disable(ADMIN, he.id)
    assert await world.watch.chosen() == set() and world.host(HE2).config is not None
    world.host(HE2).down = False
    await world.poll(he.id)
    assert world.host(HE2).config is None
    assert (await world.watch.view(ADMIN, he.id)).state == "off"


async def test_another_token_another_admin_another_address_reach_every_relay_that_watches(world: World) -> None:
    he2, he3 = await world.relay("he2", HE2), await world.relay("he3", HE3)
    await world.watch.enable(ADMIN, he2.id)
    await world.watch.enable(ADMIN, he3.id)
    assert {c["name"] for c in (world.host(HE2).config, world.host(HE3).config) if c} == {"he2", "he3"}, "each signs with its own name"
    calls = len(world.sim.calls)
    await world.watch.sync()
    assert len(world.sim.calls) == calls, "nothing to do: nobody is asked"
    world.rescue.token = OTHER
    await world.watch.sync()
    world.rescue.admin_ids.add(SECOND)
    world.main_ip = "203.0.113.200"
    await world.watch.sync()
    for ip in (HE2, HE3):
        config = world.host(ip).config
        assert config is not None and "greet" not in config, "no message for a change the bot makes by itself"
        assert (config["token"], config["host"]) == (OTHER, "203.0.113.200")
        assert config["admins"] == [{"id": ADMIN, "lang": "ru"}, {"id": SECOND, "lang": "en"}]


async def test_without_a_rescue_bot_no_relay_keeps_its_token(world: World) -> None:
    he = await world.relay("he2", HE2)
    await world.watch.enable(ADMIN, he.id)
    world.rescue.token = None
    await world.watch.sync()
    assert world.host(HE2).config is None and (await world.watch.view(ADMIN, he.id)).state == "no_rescue"
    # Connected again: the relay the owner chose watches again.
    world.rescue.token = OTHER
    await world.watch.sync()
    config = world.host(HE2).config
    assert config is not None and config["token"] == OTHER


async def test_a_relay_that_does_not_answer_is_left_alone_for_a_while(world: World) -> None:
    he = await world.relay("he2", HE2)
    await world.watch.enable(ADMIN, he.id)
    world.rescue.token = OTHER
    world.host(HE2).down = True
    await world.watch.sync()
    world.host(HE2).down = False
    calls = len(world.sim.calls)
    await world.watch.sync()
    assert len(world.sim.calls) == calls
    world.mono[0] += RETRY_SECONDS
    await world.watch.sync()
    config = world.host(HE2).config
    assert config is not None and config["token"] == OTHER


@pytest.mark.parametrize("away", ["disable", "sync"])
async def test_a_relay_that_was_away_is_asked_again_without_a_status(world: World, monkeypatch: pytest.MonkeyPatch, away: str) -> None:
    """RELAY_HEALTH_INTERVAL=0, or a relay switched off in the list: no status ever comes."""
    timers: list[tuple[float, Any]] = []
    monkeypatch.setattr(asyncio.get_running_loop(), "call_later", lambda delay, act: timers.append((delay, act)) or SimpleNamespace(cancel=lambda: None),
                        raising=False)
    he = await world.relay("he2", HE2)
    await world.watch.enable(ADMIN, he.id)
    timers.clear()
    world.host(HE2).down = True
    if away == "disable":
        with pytest.raises(ServiceError):
            await world.watch.disable(ADMIN, he.id)
    else:
        world.rescue.token = OTHER
        world.watch.poke()
        assert world.watch._task is not None
        await world.watch._task
    [(delay, again)] = [timer for timer in timers if timer[0] == RETRY_SECONDS]
    world.host(HE2).down = False
    world.mono[0] += delay
    again()
    assert world.watch._task is not None
    await world.watch._task
    config = world.host(HE2).config
    assert config is None if away == "disable" else config is not None and config["token"] == OTHER


async def test_what_tells_nobody_is_found_by_the_next_pass(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The failover, a language, a port: without a status the watch looks again by itself, while a relay watches."""
    timers: list[tuple[float, Any]] = []
    he = await world.relay("he2", HE2)
    monkeypatch.setattr(asyncio.get_running_loop(), "call_later", lambda delay, act: timers.append((delay, act)) or SimpleNamespace(cancel=lambda: None),
                        raising=False)

    def planned() -> list[Any]:
        found = [act for delay, act in timers if delay == RETRY_SECONDS]
        timers.clear()
        return found

    async def go(act: Any) -> None:
        act()
        assert world.watch._task is not None
        await world.watch._task

    await go(world.watch.poke)
    assert planned() == [], "no relay watches: nothing to look after"
    await world.watch.enable(ADMIN, he.id)
    [again] = planned()
    calls = len(world.sim.calls)
    await go(again)
    assert len(world.sim.calls) == calls, "no difference: the relay is not asked"
    [again] = planned()
    monkeypatch.setattr(world.watch, "_failover_on", lambda: True)
    await go(again)
    config = world.host(HE2).config
    assert config is not None and config["failover"] is True
    [again] = planned()
    await world.watch.disable(ADMIN, he.id)
    await go(again)
    assert planned() == []


async def test_a_relay_that_is_gone_is_not_remembered(world: World) -> None:
    he = await world.relay("he2", HE2)
    await world.watch.enable(ADMIN, he.id)
    world.rescue.token, world.host(HE2).down = OTHER, True
    await world.watch.sync()
    assert set(world.watch._failed) == {he.id}
    await world.relay_service.detach_agent(ADMIN, he.id, uninstall=False)
    await world.watch.sync()
    assert world.watch._failed == {}


async def test_a_relay_that_moved_to_russia_stops(world: World) -> None:
    he = await world.relay("he2", HE2)
    await world.watch.enable(ADMIN, he.id)
    await world.failover.set_location(ADMIN, he.id, "internal")
    await world.watch.sync()
    assert world.host(HE2).config is None


@pytest.mark.parametrize("down", [False, True], ids=["answers", "silent"])
async def test_a_forgotten_relay_does_not_keep_the_token(world: World, down: bool) -> None:
    he = await world.relay("he2", HE2)
    await world.watch.enable(ADMIN, he.id)
    world.host(HE2).down = down
    report = await world.relay_service.detach_agent(ADMIN, he.id, uninstall=False)
    assert report.watch_left is down and (world.host(HE2).config is None) is not down


async def test_two_admins_at_once_do_not_undo_one_another(world: World) -> None:
    first, second = await world.relay("he2", HE2), await world.relay("he3", HE3)
    real = world.db.get_meta

    async def slow(key: str) -> str | None:
        found = await real(key)
        await asyncio.sleep(0)   # the other one gets its turn between the read and the write
        return found

    world.watch.store = SimpleNamespace(get_meta=slow, set_meta=world.db.set_meta)  # type: ignore[assignment]
    await asyncio.gather(world.watch.enable(ADMIN, first.id), world.watch.enable(ADMIN, second.id))
    assert await world.watch.chosen() == {first.id, second.id}
    await world.watch.sync()
    assert all(world.host(ip).config is not None for ip in (HE2, HE3))
    await asyncio.gather(world.watch.disable(ADMIN, first.id), world.watch.disable(ADMIN, second.id))
    assert await world.watch.chosen() == set() and all(world.host(ip).config is None for ip in (HE2, HE3))


async def _one_more_waits(world: World, relay_id: int, done: Callable[[], bool] = lambda: False) -> None:
    """Until somebody waits for this relay's turn, or *done* without waiting."""
    async with asyncio.timeout(10):
        while not done() and not getattr(world.watch._turns.get(relay_id), "_waiters", None):
            await asyncio.sleep(0)


async def test_a_sync_in_the_middle_of_switching_on_leaves_it_on(world: World) -> None:
    he = await world.relay("he2", HE2)
    real = world.watch._choose

    async def choose(relay_id: int, on: bool) -> None:
        world.watch.poke()   # the kept status of the relay asked for it: it watches, and is not in the list yet
        await _one_more_waits(world, relay_id)
        await real(relay_id, on)

    world.watch._choose = choose  # type: ignore[method-assign]
    assert (await world.watch.enable(ADMIN, he.id)).on and world.host(HE2).config is not None
    assert world.watch._task is not None
    await world.watch._task
    assert world.sim.requests(HE2, "main-watch") == ["main-watch-set"]


async def test_a_sync_under_way_does_not_bring_the_token_back_after_off(world: World) -> None:
    he = await world.relay("he2", HE2)
    await world.watch.enable(ADMIN, he.id)
    asked, go = asyncio.Event(), asyncio.Event()

    async def address() -> str | None:
        asked.set()
        await go.wait()
        return MAIN

    world.watch._main_ipv4 = address
    world.rescue.token = OTHER
    world.watch.poke()
    await asked.wait()   # the pass has read the list and prepares the new token
    off = asyncio.create_task(world.watch.disable(ADMIN, he.id))
    await _one_more_waits(world, he.id, off.done)
    go.set()
    assert not (await off).on
    assert world.watch._task is not None
    await world.watch._task
    assert world.host(HE2).config is None and await world.watch.chosen() == set()
    assert world.sim.requests(HE2, "main-watch")[-1] == "main-watch-off"
    assert not world.watch._turns   # no lock is kept for a relay that nobody changes


async def test_a_pass_that_ends_after_a_failed_off_keeps_the_next_try(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    he = await world.relay("he2", HE2)
    await world.watch.enable(ADMIN, he.id)

    async def sync() -> None:   # this relay was looked at already, another one takes the time
        world.host(HE2).down = True
        with pytest.raises(RelaySshError):
            await world.watch.disable(ADMIN, he.id)

    monkeypatch.setattr(world.watch, "sync", sync)
    world.watch.poke()
    assert world.watch._task is not None
    await world.watch._task
    assert await world.watch.chosen() == set() and world.host(HE2).config is not None
    assert world.watch._retry is not None


async def test_a_relay_switched_on_while_it_is_being_forgotten_keeps_no_token(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    he = await world.relay("he2", HE2)

    async def security(relay: Relay) -> None:   # the relay is asked for something else first
        await world.watch.enable(ADMIN, relay.id)

    monkeypatch.setattr(world.relay_service, "_give_security_back", security)
    report = await world.relay_service.detach_agent(ADMIN, he.id, uninstall=False)
    assert not report.watch_left and world.host(HE2).config is None


async def test_a_pass_does_not_bring_the_token_back_while_the_relay_is_forgotten(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """Between the token's deletion on the relay and the record's here the relay is still the bot's."""
    he = await world.relay("he2", HE2)
    await world.watch.enable(ADMIN, he.id)
    off = world.relay_service.main_watch_off

    async def and_a_pass(actor: int | None, relay_id: int) -> dict[str, Any]:
        done = await off(actor, relay_id)
        world.watch.poke()
        await _one_more_waits(world, relay_id, lambda: world.watch._task is None or world.watch._task.done())
        return done

    monkeypatch.setattr(world.relay_service, "main_watch_off", and_a_pass)
    report = await world.relay_service.detach_agent(ADMIN, he.id, uninstall=False)
    assert world.watch._task is not None
    await world.watch._task
    assert not report.watch_left and world.host(HE2).config is None and await world.watch.chosen() == set()
    assert world.sim.requests(HE2, "main-watch")[-1] == "main-watch-off"


def test_the_bot_lets_the_watch_know_that_a_relay_leaves() -> None:
    app = (Path(__file__).resolve().parents[1] / "bot/app.py").read_text(encoding="utf-8")
    assert app.count("relay_service.leaving = main_watch_service.leaving") == 1


async def test_an_agent_that_is_not_forgotten_after_all_watches_as_before(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    he = await world.relay("he2", HE2)
    await world.watch.enable(ADMIN, he.id)
    monkeypatch.setattr(world.relay_service.relays, "clear_agent", AsyncMock(side_effect=OSError("disk full")))
    with pytest.raises(OSError):
        await world.relay_service.detach_agent(ADMIN, he.id, uninstall=False)
    assert await world.watch.chosen() == {he.id} and world.watch._task is not None
    await world.watch._task
    assert world.host(HE2).config is not None


async def test_a_damaged_list_is_an_empty_one(world: World) -> None:
    for text in ("{", '{"a": 1}', '["x", true]'):
        await world.db.set_meta(META_RELAYS, text)
        assert await world.watch.chosen() == set()


# --------------------------------------------------------------------------- #
# The page
# --------------------------------------------------------------------------- #
@pytest.fixture
def shown(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, list[str]]]:
    pages: list[tuple[str, list[str]]] = []

    async def edit(message: Any, text: str, reply_markup: Any = None, **_: Any) -> bool:
        pages.append((text, [b.callback_data for row in reply_markup.inline_keyboard for b in row]))
        return True

    monkeypatch.setattr(relay_watch, "safe_edit_message_text", edit)
    monkeypatch.setattr(relay_watch, "safe_callback_answer", AsyncMock())
    monkeypatch.setattr(relay_watch, "ensure_private_callback", AsyncMock(return_value=True))
    monkeypatch.setattr(relay_watch, "require_superadmin", AsyncMock())
    return pages


def _services(world: World) -> Any:
    return SimpleNamespace(main_watch=world.watch, totp=None, users=SimpleNamespace(require_superadmin=AsyncMock()))


async def _press(world: World, data: str) -> None:
    handler = relay_watch.relay_watch if data.count(":") == 1 else relay_watch.relay_watch_switch
    callback = FakeCallback(data)
    callback.from_user = SimpleNamespace(id=ADMIN)
    await handler(callback, *(() if handler is relay_watch.relay_watch else (AsyncMock(),)), _services(world))  # type: ignore[operator, arg-type]


async def test_on_and_off_from_the_page(world: World, shown: list[tuple[str, list[str]]], monkeypatch: pytest.MonkeyPatch) -> None:
    asked = AsyncMock(return_value=True)
    monkeypatch.setattr(relay_watch, "require_totp", asked)
    he = await world.relay("he2", HE2)
    await _press(world, f"rwatch:{he.id}")
    assert shown[-1][1] == [f"rwatch:on:{he.id}", f"admin:relay:{he.id}"] and not asked.await_count
    await _press(world, f"rwatch:on:{he.id}")
    assert i18n.t("main_watch_on_done") in shown[-1][0] and shown[-1][1] == [f"rwatch:off:{he.id}", f"admin:relay:{he.id}"]
    assert asked.await_args is not None and asked.await_args.kwargs["action"] == "relay_watch"
    world.host(HE2).down = True
    await _press(world, f"rwatch:off:{he.id}")
    assert "пока остаётся на нём" in shown[-1][0], "it says that the token is still there"
    world.host(HE2).down = False
    await _press(world, f"rwatch:off:{he.id}")
    assert i18n.t("main_watch_off_done") in shown[-1][0]
    world.host(HE2).failed = "start"
    await _press(world, f"rwatch:on:{he.id}")
    assert i18n.t("main_watch_err_start", name="he2") in shown[-1][0] and shown[-1][1][0] == f"rwatch:on:{he.id}"
    asked.return_value = False
    pages = len(shown)
    await _press(world, f"rwatch:on:{he.id}")
    assert len(shown) == pages, "the code was not given: nothing happens"


async def test_what_the_page_offers_when_it_cannot_be_on(world: World, shown: list[tuple[str, list[str]]]) -> None:
    old, he = await world.relay("he3", HE3, agent="21"), await world.relay("he2", HE2)
    await _press(world, f"rwatch:{old.id}")
    assert shown[-1][1] == [f"admin:relay:{old.id}:ag:up", f"admin:relay:{old.id}"]
    world.rescue.token = None
    await _press(world, f"rwatch:{he.id}")
    assert shown[-1][1] == ["rsc:menu", f"admin:relay:{he.id}"]


async def test_every_state_has_its_words(world: World) -> None:
    he = await world.relay("he2", HE2)
    await world.watch.enable(ADMIN, he.id)
    host = world.host(HE2)
    for seen, error, state in (("ok", "", "ok"), ("port", "", "port"), ("down", "", "down"), ("net", "", "net"), ("", "", "pending"),
                               ("down", "net", "unsent"), ("down", "token", "token")):
        host.seen, host.error = seen, error
        await world.poll(he.id)
        view = await world.watch.view(ADMIN, he.id)
        assert view.state == state and view.on
    for locale in ("ru", "en"):
        with i18n.use_locale(locale):
            for state in ("no_rescue", "old_agent", "off", "pending", "ok", "port", "down", "net", "token", "unsent"):
                assert i18n.t(f"main_watch_state_{state}", name="x") != f"main_watch_state_{state}"


async def test_the_button_is_on_the_card_of_a_relay_abroad_only(world: World) -> None:
    ru, he = await world.relay("ru1", RU1, "internal"), await world.relay("he2", HE2)

    def buttons(relay: Relay) -> list[str | None]:
        return [b.callback_data for row in relay_card_keyboard(relay).inline_keyboard for b in row]

    assert f"rwatch:{he.id}" in buttons(he) and f"rwatch:{ru.id}" not in buttons(ru)
