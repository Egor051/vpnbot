"""What the superadmins hear about the internal relays (services/relay_failover_monitor.py,
docs/failover.md): one message per event and one when it is over, across restarts of the
bot; a dead internal relay's names move; Russia's own view of the subscription is taken
from an internal relay, never from main, and is not judged while that relay's network is
broken.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from conftest import make_relay
from relay_world import AT, HE2, RU1, RU2, SOCKS_PORT, SUB_PORT, Roles, roles_world
from test_fallback_mode import MAIN, NOW, SPARE, ZONE
from test_relay import ADMIN

from i18n import t, use_locale
from models.dto import Relay, ServerPolicy
from repositories.key_templates import KeyTemplateRepository
from services import relay_failover_monitor
from services.relay import RelaySnapshot
from services.relay_failover_monitor import (
    BACK_PASSES,
    CHECK_SECONDS,
    CONFIRM_SECONDS,
    DEAD_PASSES,
    FAILS_TO_ALERT,
    OKS_TO_RECOVER,
    RETRY_MAX_SECONDS,
    RETRY_SECONDS,
    WATCH_SECONDS,
    RelayFailoverMonitor,
    RuChecks,
    answered,
    dead_text,
    first_hops,
    report_text,
    serving,
    stage_text,
)
from services.relay_failover import FailoverState, failover_report
from services.relay_health import AdminsUnreachable, AgentCheck, ProbeResult

pytestmark = pytest.mark.timeout(60)
PX = f"px.{ZONE}"
RU3 = "203.0.113.13"
SUB_HOST = f"sub.{ZONE}"


class Told:
    """The messages, and the monitors as a (re)started bot builds them."""

    def __init__(self, world: Roles) -> None:
        self.world = world
        self.sent: list[tuple[str, list[str]]] = []
        self.now = [float(AT + 120)]
        self.offline = False
        # The addresses whose traffic port answers main (the monitor's own probe).
        self.answers: set[str] = set()
        self.probed: list[str] = []
        self.monitors: list[RelayFailoverMonitor] = []
        self.sleepers: list[asyncio.Future[None]] = []

    async def probe(self, host: str, port: int, sni: str) -> bool:
        assert (port, sni) == (443, ZONE)
        self.probed.append(host)
        return host in self.answers

    async def send(self, text: str, markup: Any) -> None:
        if self.offline:
            raise AdminsUnreachable("none of 1 admin(s) received the notice")
        self.sent.append((text, [b.callback_data for row in markup.inline_keyboard for b in row]))

    def monitor(self) -> RelayFailoverMonitor:
        self.monitors.append(RelayFailoverMonitor(
            failover=self.world.failover, relays=self.world.relay_service, store=self.world.db,
            admin_ids={ADMIN}, settings=self.world.settings, send=self.send, clock=lambda: self.now[0],
            probe=self.probe, monotonic=lambda: self.now[0], sleep=self.sleep,
        ))
        return self.monitors[-1]

    async def sleep(self, seconds: float) -> None:
        assert seconds == WATCH_SECONDS
        self.sleepers.append(asyncio.get_running_loop().create_future())
        await self.sleepers[-1]

    @property
    def watches(self) -> int:
        return sum(len(m._watches) for m in self.monitors)

    async def minute(self) -> None:
        """A minute goes by: every relay in trouble is looked at once."""
        self.now[0] += WATCH_SECONDS
        await self.settle()
        woken, self.sleepers = self.sleepers, []
        for sleeper in woken:
            sleeper.done() or sleeper.set_result(None)
        await self.settle()

    async def settle(self) -> None:
        """Until every watch sleeps again or is over."""
        async with asyncio.timeout(20):
            while sum(not s.done() for s in self.sleepers) != self.watches:
                await asyncio.sleep(0.001)

    async def restart(self) -> RelayFailoverMonitor:
        """The bot stops, another process begins."""
        await self.close()
        return self.monitor()

    async def close(self) -> None:
        for monitor in self.monitors:
            await monitor.shutdown()
        self.sleepers.clear()

    def checks(self) -> RuChecks:
        return RuChecks(
            failover=self.world.failover, relays=self.world.relay_service, templates=KeyTemplateRepository(self.world.db),
            store=self.world.db, admin_ids={ADMIN}, settings=self.world.settings,
            subscription_host=SUB_HOST, send=self.send, clock=lambda: self.now[0],
        )

    def take(self) -> list[tuple[str, list[str]]]:
        found, self.sent = self.sent, []
        return found


@pytest.fixture
async def world(tmp_path: Path) -> Any:
    world = await roles_world(tmp_path)
    yield world
    await world.close()


@pytest.fixture
async def told(world: Roles) -> Any:
    told = Told(world)
    yield told
    await told.close()


async def _ready(world: Roles) -> Relay:
    ru1 = await world.add("ru1", RU1, "internal")
    await world.add("he2", HE2, "external")
    await world.failover.enable(ADMIN)
    return await world.get(ru1.id)


def _probe(up: bool, *, agent: bool | None = None) -> ProbeResult:
    check = AgentCheck(ok=up if agent is None else agent, error_key=None if (up if agent is None else agent) else "relay_ssh_timeout")
    return ProbeResult(ok=up, checked_at=NOW, host="x", tcp=up, agent=check)


async def _passes(monitor: RelayFailoverMonitor, relays: Sequence[Relay], up: dict[int, bool], count: int = 1) -> None:
    for _ in range(count):
        await monitor.observe(relays, {r.id: _probe(up.get(r.id, True)) for r in relays})


# ── what the relay reports ────────────────────────────────────────────────────


async def test_a_switch_is_told_once_with_the_reason_and_the_way_back(world: Roles, told: Told) -> None:
    ru1 = await _ready(world)
    sim = world.sim.hosts[RU1]
    monitor = told.monitor()
    await monitor.relay_status(ru1, sim.facts(with_check=False))
    assert told.take() == [], "on main, nothing happened"
    sim.switch("he2", stage="cut")
    await monitor.relay_status(ru1, sim.facts(with_check=False))
    await monitor.relay_status(ru1, sim.facts(with_check=False))
    await told.monitor().relay_status(ru1, sim.facts(with_check=False))
    [(text, buttons)] = told.take()
    assert "RU1" in text and "he2" in text and stage_text("cut") in text
    assert t("rf_no_conntrack") not in text
    assert buttons == [f"admin:ft:ret:{ru1.id}", "admin:ft"]
    # The admin's own button is no news; a return of the relay's own is.
    sim.switch("main", auto=False, reason="return", at=AT + 300)
    await monitor.relay_status(ru1, sim.facts(with_check=False))
    assert told.take() == []
    sim.switch("he2", at=AT + 1200)
    sim.failover["state"]["conntrack"] = False
    await monitor.relay_status(ru1, sim.facts(with_check=False))
    sim.switch("main", reason="back", at=AT + 9000)
    await monitor.relay_status(ru1, sim.facts(with_check=False))
    [(away, _), (back, buttons)] = told.take()
    assert t("rf_no_conntrack") in away and back.startswith("✅") and buttons == ["admin:ft"]


async def test_an_old_switch_seen_for_the_first_time_is_history(world: Roles, told: Told) -> None:
    ru1 = await _ready(world)
    sim = world.sim.hosts[RU1]
    sim.switch("he2")
    told.now[0] += 3 * 86400
    await told.monitor().relay_status(ru1, sim.facts(with_check=False))
    assert told.take() == []


async def test_a_switch_telegram_did_not_take_is_told_when_it_does(world: Roles, told: Told) -> None:
    ru1 = await _ready(world)
    sim = world.sim.hosts[RU1]
    sim.switch("he2", stage="cut")

    class Bot:
        def __init__(self) -> None:
            self.down, self.got = True, list[str]()

        async def send_message(self, chat_id: int, text: str, **_: Any) -> None:
            if self.down:
                raise OSError("telegram is unreachable")
            self.got.append(text)

    bot = Bot()

    def monitor() -> RelayFailoverMonitor:
        return RelayFailoverMonitor(failover=world.failover, relays=world.relay_service, store=world.db, admin_ids={ADMIN},
                                    settings=world.settings, bot=bot, clock=lambda: told.now[0])  # type: ignore[arg-type]

    await monitor().relay_status(ru1, sim.facts(with_check=False))
    assert bot.got == []
    bot.down = False
    for _ in range(2):
        await monitor().relay_status(ru1, sim.facts(with_check=False))
    [text] = bot.got
    assert "he2" in text


class Way:
    """What ru1 says about its way, pass by pass: a report is of a new pass unless said otherwise.
    ``heard`` counts the whole statuses the bot kept — the other listeners' food."""

    def __init__(self, world: Roles, told: Told, relay: Relay) -> None:
        self.world, self.told, self.relay = world, told, relay
        self.state: dict[str, Any] = world.sim.hosts[RU1].failover["state"]
        self.heard = 0
        world.relay_service.status_listeners.append(self._listener)
        self.monitor = told.monitor()

    async def _listener(self, relay: Relay, payload: Mapping[str, Any]) -> None:
        self.heard += 1
        await self.monitor.relay_status(relay, payload)

    def says(self, status: str, stage: str = "", *, same_pass: bool = False) -> None:
        self.state["status"] = status
        if not same_pass:
            self.state["at"] = int(self.told.now[0])
        for row in self.state["upstreams"].values():
            row["ok"], row["stage"] = not stage, stage

    async def health_pass(self) -> None:
        assert await self.world.relay_service.poll_agent(await self.world.get(self.relay.id)) is not None
        await self.world.settle()

    async def stored(self) -> dict[str, Any]:
        entry = (await self.monitor._entries()).get(str(self.relay.id)) or {}
        return {k: v for k, v in entry.items() if k != "switch"}

    async def restart(self) -> None:
        self.monitor = await self.told.restart()


@pytest.fixture
async def way(world: Roles, told: Told) -> Way:
    return Way(world, told, await _ready(world))


async def test_what_the_relay_saw_while_main_rebooted_is_no_news(
        way: Way, told: Told, caplog: pytest.LogCaptureFixture) -> None:
    """The bot starts with main and reads the relay's report of a minute ago."""
    way.says("dead", f"port:{SUB_PORT}")
    await way.health_pass()
    assert told.take() == [] and told.watches == 1
    way.says("ok")
    with caplog.at_level(logging.INFO, logger="services.relay_failover_monitor"):
        await told.minute()
    [line] = [r for r in caplog.records if "not told" in r.getMessage()]
    assert line.levelno == logging.INFO and "ru1" in line.getMessage()
    for _ in range(5):
        await told.minute()
        await way.health_pass()
    assert told.take() == [] and told.watches == 0 and await way.stored() == {}


async def test_no_live_upstream_that_lasts_is_told_once_and_so_is_its_end(way: Way, told: Told) -> None:
    way.says("dead", "tcp")
    await way.health_pass()
    waited = 0.0
    while not told.sent:
        way.says("dead", "tcp")
        await told.minute()
        waited += WATCH_SECONDS
        assert waited < 600
    assert waited == CONFIRM_SECONDS
    [(text, buttons)] = told.take()
    assert text.startswith("❌ Relay <b>RU1</b> (ru1)") and buttons == ["admin:ft"]
    for _ in range(10):
        way.says("dead", "tcp")
        await told.minute()
    assert told.take() == [] and told.watches == 1, "the end of a told trouble is waited for"
    way.says("ok")
    await told.minute()
    assert told.take() == [], "one good pass may be a flicker"
    way.says("ok")
    await told.minute()
    assert [text for text, _ in told.take()] == [t("rf_alert_trouble_over", label="RU1", name="ru1", current="main")]
    assert told.watches == 0 and await way.stored() == {}
    assert way.heard == 1, "the looks in between are no statuses for the listeners that count them"


async def test_a_report_of_the_same_pass_counts_once(way: Way, told: Told) -> None:
    """The relay's timer stands still: what it wrote last is read again and again."""
    way.says("dead", "tcp")
    await way.health_pass()
    for _ in range(10):
        await told.minute()
    assert told.take() == []
    way.says("dead", "tcp")
    await told.minute()
    assert len(told.take()) == 1
    way.says("ok")
    for _ in range(5):
        await told.minute()
        await way.health_pass()
    assert told.take() == [] and (await way.stored())["trouble"] == "dead"
    way.says("ok")
    await told.minute()
    assert len(told.take()) == 1


async def test_a_restart_before_the_alert_begins_anew_and_after_it_repeats_nothing(way: Way, told: Told) -> None:
    way.says("dead", "tcp")
    await way.health_pass()
    way.says("dead", "tcp")
    await told.minute()
    await way.restart()
    for _ in range(2):
        way.says("dead", "tcp")
        await (told.minute() if told.watches else way.health_pass())
    assert told.take() == [], "a minute of this process, not two of both"
    way.says("dead", "tcp")
    await told.minute()
    assert len(told.take()) == 1
    await way.restart()
    for _ in range(5):
        way.says("dead", "tcp")
        await (told.minute() if told.watches else way.health_pass())
    assert told.take() == [] and told.watches == 1
    way.says("ok")
    await told.minute()
    await way.restart()
    await way.health_pass()  # the same pass of the relay, read by the next process
    assert told.take() == [] and told.watches == 1
    way.says("ok")
    await told.minute()
    assert [text[:1] for text, _ in told.take()] == ["✅"]


async def test_trouble_and_its_end_wait_for_an_admin_too(way: Way, told: Told) -> None:
    await way.health_pass()
    for status, stage in (("dead", "tcp"), ("ok", "")):
        told.offline = True
        for _ in range(4):
            way.says(status, stage)
            await (told.minute() if told.watches else way.health_pass())
        assert told.take() == []
        told.offline = False
        for _ in range(3):  # the same pass is enough: it is counted already
            await (told.minute() if told.watches else way.health_pass())
        assert len(told.take()) == 1, status


async def test_a_switch_that_failed_is_told_at_once_and_its_end_once(way: Way, told: Told) -> None:
    way.says("switch_failed", "tcp")
    way.state["error"] = "nft <failed>"
    for _ in range(3):
        await way.health_pass()
    [(text, _)] = told.take()
    assert "RU1" in text and "<failed>" not in text, "the relay's words are escaped"
    # One good pass may be a flicker; a status that is neither starts the count again.
    for status, messages in (("ok", 0), ("failing", 0), ("ok", 0), ("ok", 1), ("ok", 0)):
        way.says(status)
        await told.minute()
        assert len(told.take()) == messages, status


async def _alert(way: Way, told: Told, stage: str) -> str:
    way.says("dead", stage)
    await way.health_pass()
    while not told.sent:
        way.says("dead", stage)
        await told.minute()
    [(text, _)] = told.take()
    return text


@pytest.mark.parametrize("locale", ["ru", "en"])
def test_the_texts_of_no_live_upstream(locale: str) -> None:
    relay = make_relay(name="ru1", label="RU1")

    def said(*upstreams: tuple[str, bool | None, str], port: int = SUB_PORT) -> str:
        return dead_text(relay, FailoverState(status="dead", upstreams=upstreams), port)

    with use_locale(locale):
        main_itself = t("rf_alert_dead_main")
        down = said(("main", False, "tcp"), ("he2", False, "tls"))
        assert down.startswith(t("rf_alert_dead", label="RU1", name="ru1", upstreams="")) and down.endswith(main_itself)
        port = f"port:{SUB_PORT}"
        sub = said(("main", False, port), ("he2", False, port))
        assert sub.startswith("❌") and "VPN" in sub and f"{SUB_PORT}/tcp" in sub and sub.endswith(main_itself)
        assert t("rf_alert_dead", label="RU1", name="ru1", upstreams="").strip() not in sub, "443 answers"
        # One of them fails earlier, or another port does: the VPN port is not known to answer.
        for other in ((("main", False, "tcp"), ("he2", False, port)), (("main", False, "port:8443"), ("he2", False, "port:8443"))):
            assert said(*other).startswith(t("rf_alert_dead", label="RU1", name="ru1", upstreams=""))
        # Nothing to compare main with; a spare nobody probed; no subscription.
        assert main_itself not in said(("main", False, "tcp")) and main_itself not in said(("main", False, "tcp"), ("he2", None, ""))
        assert said(("main", False, port), ("he2", False, port), port=0).startswith(t("rf_alert_dead", label="RU1", name="ru1", upstreams=""))


async def test_the_subscriptions_port_closed_for_long_is_told_as_that(way: Way, told: Told) -> None:
    text = await _alert(way, told, f"port:{SUB_PORT}")
    upstreams = " · ".join(f"{name} — {stage_text(f'port:{SUB_PORT}')}" for name in ("main", "he2"))
    assert text == (t("rf_alert_dead_subscription", label="RU1", name="ru1", port=SUB_PORT, upstreams=upstreams)
                    + "\n\n" + t("rf_alert_dead_main"))


async def test_one_watch_per_relay_beside_the_health_passes(way: Way, told: Told) -> None:
    """The watch asks without the monitor's lock and is no listener's business: a health pass goes
    on while it waits for the relay, and starts no second one."""
    way.says("dead", "tcp")
    for _ in range(4):
        await way.health_pass()
    assert told.watches == 1
    release, asked = asyncio.Event(), asyncio.Event()
    real = way.world.relay_service.failover_now

    async def slow(relay: Relay) -> Mapping[str, Any] | None:
        asked.set()
        await release.wait()
        return await real(relay)

    way.world.relay_service.failover_now = slow  # type: ignore[method-assign]
    [sleeper] = told.sleepers
    told.sleepers.clear()
    sleeper.set_result(None)
    async with asyncio.timeout(20):
        await asked.wait()
        await way.health_pass()
        await way.monitor.observe([await way.world.get(way.relay.id)], {way.relay.id: _probe(True)})
        assert told.watches == 1
        release.set()
        await told.settle()
    assert told.watches == 1
    await way.monitor.shutdown()
    assert told.watches == 0
    told.sleepers.clear()
    await way.health_pass()
    assert told.watches == 0, "a bot that stops begins nothing"


async def test_many_relays_in_trouble_are_asked_a_few_at_once(
    way: Way, told: Told, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One outage takes every relay at once: the asks and what is remembered stay bounded, and a
    relay without a place gets one when another's trouble is told."""
    monkeypatch.setattr(relay_failover_monitor, "MAX_TRACKED", 5)
    way.says("dead", "tcp")
    base = await way.world.get(way.relay.id)
    fleet = {base.id + n: replace(base, id=base.id + n, name=f"ru{n + 1}") for n in range(8)}
    asking, most = 0, 0

    async def ask(relay: Relay) -> Mapping[str, Any]:
        nonlocal asking, most
        asking += 1
        most = max(most, asking)
        await asyncio.sleep(0.002)
        asking -= 1
        return {"enabled": True, "state": dict(way.state)}

    async def known(relay_id: int) -> Relay:
        return fleet[relay_id]

    monkeypatch.setattr(way.world.relay_service, "failover_now", ask)
    monkeypatch.setattr(way.monitor.failover.relays_repo, "get_by_id", known)

    async def health_pass() -> None:
        for relay in fleet.values():
            await way.monitor.relay_status(relay, {"failover": {"enabled": True, "state": dict(way.state)}})

    await health_pass()
    assert told.watches == len(way.monitor._dead) == 5
    for _ in range(3):
        way.says("dead", "tcp")
        await told.minute()
    assert most == relay_failover_monitor.WATCH_AT_ONCE
    assert len(told.take()) == 5 and not way.monitor._dead
    for _ in range(3):
        way.says("dead", "tcp")
        told.now[0] += 300
        await health_pass()
    assert len(told.take()) == 3, "the others are told by the health pass"


async def test_a_relay_that_does_not_answer_is_asked_on(way: Way, told: Told) -> None:
    way.says("dead", "tcp")
    await way.health_pass()
    way.world.sim.hosts[RU1].down = True
    for _ in range(3):
        await told.minute()
    assert told.watches == 1 and told.take() == []
    way.world.sim.hosts[RU1].down = False
    way.says("ok")
    await told.minute()
    assert told.watches == 0 and told.take() == []


@pytest.mark.parametrize("gone", ["deleted", "off", "failover_off", "external"])
async def test_the_watch_ends_with_its_relay(way: Way, told: Told, gone: str) -> None:
    way.says("dead", "tcp")
    await way.health_pass()
    repo = way.world.relays_repo
    if gone == "deleted":
        await way.world.db.conn.execute("DELETE FROM relays WHERE id = ?", (way.relay.id,))
        await way.world.db.commit()
    elif gone == "off":
        await repo.update(way.relay.id, {"enabled": 0}, now=NOW, updated_by=ADMIN)
    elif gone == "external":
        await repo.set_location(way.relay.id, "external", now=NOW, updated_by=ADMIN)
    else:
        way.world.sim.hosts[RU1].failover = {"enabled": False}
    await told.minute()
    assert told.watches == 0 and told.take() == []


async def test_a_look_between_two_passes_is_kept_and_told_to_nobody(way: Way, told: Told) -> None:
    service = way.world.relay_service
    await way.health_pass()
    way.says("dead", "tcp")
    heard = way.heard
    relay = await way.world.get(way.relay.id)
    report = await service.failover_now(relay)
    assert report is not None and report["state"]["status"] == "dead" and way.heard == heard
    kept = await way.world.get(way.relay.id)
    assert failover_report(kept) == report, "the screens show what the alert speaks of"
    assert kept.agent is not None and relay.agent is not None and kept.agent.last_status_at == relay.agent.last_status_at
    # A command of the bot is running there: neither asked nor kept.
    service._busy.add(relay.id)
    asked = len(way.world.sim.calls)
    assert await service.failover_now(relay) is None and len(way.world.sim.calls) == asked
    service._busy.clear()
    # A bot update comes before the relay's: an agent that knows no failover ends the watch.
    way.world.sim.hosts[RU1].agent = "14"
    assert await service.failover_now(relay) == {}


async def test_a_broken_network_of_the_relay_itself_is_not_the_upstreams_fault(world: Roles, told: Told) -> None:
    """services/relay_net.py tells about that one; this monitor says nothing."""
    ru1 = await _ready(world)
    state = world.sim.hosts[RU1].failover["state"]
    state["status"], state["net"] = "network", "egress"
    for _ in range(5):
        await told.monitor().relay_status(ru1, world.sim.hosts[RU1].facts(with_check=False))
    assert told.take() == []


# ── an internal relay that died ───────────────────────────────────────────────


async def test_a_dead_internal_relays_names_move_to_a_live_one_once(world: Roles, told: Told) -> None:
    ru1 = await _ready(world)
    ru2 = await world.add("ru2", RU2, "internal")
    await world.failover.proxy_on(ADMIN)
    await world.settle()
    relays = await world.relays_repo.list_all()
    world.sim.hosts[RU2].bad = {f"{RU1}:443/{ZONE}": "tcp"}
    up = {ru1.id: False}
    await _passes(told.monitor(), relays, up, DEAD_PASSES - 1)
    assert told.take() == [] and world.cf.a(PX)[0]["content"] == RU1, "not after a few missed passes"
    await _passes(told.monitor(), relays, up, 4)
    [(text, _)] = told.take()
    assert "ru1" in text and PX in text and "ru2" in text
    assert world.cf.a(PX)[0]["content"] == RU2
    # It answers again: told once, the names stay until the admin's button.
    await _passes(told.monitor(), relays, {}, BACK_PASSES + 2)
    [(text, buttons)] = told.take()
    assert PX in text and buttons[0] == f"admin:ft:home:{ru1.id}" and world.cf.a(PX)[0]["content"] == RU2
    assert ru2.internal


async def test_the_answer_of_the_relay_that_took_the_name_is_not_the_dead_ones(world: Roles, told: Told) -> None:
    """The health pass connects to the relay's NAME, which points at the live relay by now:
    the dead one is back when its own address or its agent answers."""
    ru1 = await _ready(world)
    await world.add("ru2", RU2, "internal")
    world.cf.add(f"ru1.{ZONE}", RU1)
    relays = await world.relays_repo.list_all()
    world.sim.hosts[RU2].bad = {f"{RU1}:443/{ZONE}": "tcp"}
    await _passes(told.monitor(), relays, {ru1.id: False}, DEAD_PASSES)
    assert len(told.take()) == 1 and world.cf.a(f"ru1.{ZONE}")[0]["content"] == RU2
    assert told.probed == [], "the relay's name was its own until now"

    async def by_name(count: int) -> None:
        for _ in range(count):
            await told.monitor().observe(relays, {r.id: _probe(True, agent=r.id != ru1.id) for r in relays})

    await by_name(BACK_PASSES * 3)
    assert told.take() == [] and set(told.probed) == {RU1}
    told.answers = {RU1}
    await by_name(BACK_PASSES)
    [(text, _)] = told.take()
    assert text.startswith(t("rf_alert_relay_back", label="RU1", name="ru1"))


async def test_names_cloudflare_did_not_take_are_moved_by_a_later_try(world: Roles, told: Told) -> None:
    ru1 = await _ready(world)
    await world.add("ru2", RU2, "internal")
    await world.failover.proxy_on(ADMIN)
    await world.settle()
    world.cf.add(f"ru1.{ZONE}", RU1)
    relays = await world.relays_repo.list_all()
    world.sim.hosts[RU2].bad = {f"{RU1}:443/{ZONE}": "tcp"}
    up = {ru1.id: False}
    world.cf.network_down = True
    await _passes(told.monitor(), relays, up, DEAD_PASSES)
    [(text, _)] = told.take()
    assert PX in text and f"ru1.{ZONE}" in text and t("rf_names_retry") in text
    # Not on the very next pass, and a try that fails again says nothing.
    calls = len(world.cf.calls)
    await _passes(told.monitor(), relays, up, 2)
    assert len(world.cf.calls) == calls
    told.now[0] += RETRY_SECONDS
    await _passes(told.monitor(), relays, up, 2)
    assert told.take() == []
    # One of the two goes through, then the other: each is told once.
    world.cf.network_down = False
    world.cf.fail_writes = {PX}
    told.now[0] += RETRY_SECONDS * 2
    await _passes(told.monitor(), relays, up, 2)
    [(text, _)] = told.take()
    assert text.startswith(t("rf_alert_names_moved_retry", label="RU1", name="ru1"))
    assert [world.cf.a(name)[0]["content"] for name in (PX, f"ru1.{ZONE}")] == [RU1, RU2]
    world.cf.fail_writes = set()
    told.now[0] += RETRY_MAX_SECONDS
    await _passes(told.monitor(), relays, up, 2)
    [(text, _)] = told.take()
    assert PX in text and f"ru1.{ZONE}" not in text and t("rf_names_retry") not in text
    assert world.cf.a(PX)[0]["content"] == RU2
    writes = len(world.cf.calls)
    told.now[0] += RETRY_MAX_SECONDS * 5
    await _passes(told.monitor(), relays, up, 3)
    assert told.take() == [] and len(world.cf.calls) == writes, "done: nothing more to move"


async def test_one_relay_in_russia_that_reaches_it_is_enough(world: Roles, told: Told) -> None:
    """The first one asked does not reach it, the second one does: it is alive."""
    ru1 = await _ready(world)
    await world.add("ru2", RU2, "internal")
    await world.add("ru3", RU3, "internal")
    await world.failover.proxy_on(ADMIN)
    await world.settle()
    relays = await world.relays_repo.list_all()
    target = f"{RU1}:443/{ZONE}"
    world.sim.hosts[RU2].bad = {target: "tcp"}
    await _passes(told.monitor(), relays, {ru1.id: False}, DEAD_PASSES * 2)
    assert told.take() == [] and world.cf.a(PX)[0]["content"] == RU1
    assert world.sim.requests(RU3, f"probe targets={target}")
    # Nobody reaches it: dead, also when the last one asked could not say.
    world.sim.hosts[RU3].net = "egress"
    await _passes(told.monitor(), relays, {ru1.id: False}, DEAD_PASSES)
    [(text, _)] = told.take()
    assert "ru1" in text and world.cf.a(PX)[0]["content"] == RU2


async def test_main_cut_off_from_a_relay_that_lives_in_russia_moves_nothing(world: Roles, told: Told) -> None:
    ru1 = await _ready(world)
    await world.add("ru2", RU2, "internal")
    await world.failover.proxy_on(ADMIN)
    await world.settle()
    relays = await world.relays_repo.list_all()
    await _passes(told.monitor(), relays, {ru1.id: False}, DEAD_PASSES * 3)
    assert told.take() == [] and world.cf.a(PX)[0]["content"] == RU1
    assert f"probe targets={RU1}:443/{ZONE}" in world.sim.requests(RU2, "probe"), "the other relay in Russia was asked"
    # The one asked has a broken network of its own: its word is none.
    world.sim.hosts[RU2].bad = {f"{RU1}:443/{ZONE}": "tcp"}
    world.sim.hosts[RU2].net = "egress"
    await _passes(told.monitor(), relays, {ru1.id: False}, DEAD_PASSES)
    assert told.take() == []


async def test_a_single_internal_relay_is_an_alert_and_a_late_second_one_takes_over(world: Roles, told: Told) -> None:
    ru1 = await _ready(world)
    await world.failover.proxy_on(ADMIN)
    await world.settle()
    relays = await world.relays_repo.list_all()
    await _passes(told.monitor(), relays, {ru1.id: False}, DEAD_PASSES * 2)
    [(text, _)] = told.take()
    assert text == t("rf_alert_relay_dead_single", label="RU1", name="ru1")
    await world.add("ru2", RU2, "internal")
    relays = await world.relays_repo.list_all()
    await _passes(told.monitor(), relays, {ru1.id: False}, 3)
    [(text, _)] = told.take()
    assert "ru2" in text and world.cf.a(PX)[0]["content"] == RU2


async def test_with_every_switch_off_no_name_moves_and_nothing_is_said(world: Roles, told: Told) -> None:
    """The migration gives ru1 its role by itself: that alone must not let the bot write to DNS."""
    ru1 = await world.add("ru1", RU1, "internal")
    await world.add("ru2", RU2, "internal")
    world.cf.add(f"ru1.{ZONE}", RU1)
    relays = await world.relays_repo.list_all()
    world.sim.hosts[RU2].bad = {f"{RU1}:443/{ZONE}": "tcp"}
    assert not world.failover.config.any_on
    await _passes(told.monitor(), relays, {ru1.id: False}, DEAD_PASSES * 2)
    assert told.take() == [] and world.cf.a(f"ru1.{ZONE}")[0]["content"] == RU1
    # Switched on, it does; and off again, the relay's return is still told, with the way back.
    await world.add("he2", HE2, "external")
    await world.failover.enable(ADMIN)
    await _passes(told.monitor(), relays, {ru1.id: False}, DEAD_PASSES)
    assert len(told.take()) == 1 and world.cf.a(f"ru1.{ZONE}")[0]["content"] == RU2
    await world.failover.set_backup(ADMIN, False)
    await world.failover.disable(ADMIN)
    assert not world.failover.config.any_on
    told.answers = {RU1}
    await _passes(told.monitor(), relays, {}, BACK_PASSES + 1)
    [(_, buttons)] = told.take()
    assert buttons[0] == f"admin:ft:home:{ru1.id}"


async def test_names_move_without_telegram_and_every_step_is_told_later_in_order(world: Roles, told: Told) -> None:
    ru1 = await _ready(world)
    await world.add("ru2", RU2, "internal")
    world.cf.add(f"ru1.{ZONE}", RU1)
    relays = await world.relays_repo.list_all()
    world.sim.hosts[RU2].bad = {f"{RU1}:443/{ZONE}": "tcp"}
    told.offline = world.cf.network_down = True
    await _passes(told.monitor(), relays, {ru1.id: False}, DEAD_PASSES)
    world.cf.network_down = False
    told.now[0] += RETRY_SECONDS + 1
    await _passes(told.monitor(), relays, {ru1.id: False}, 2)
    assert world.cf.a(f"ru1.{ZONE}")[0]["content"] == RU2, "the name does not wait for Telegram"
    told.answers = {RU1}
    await _passes(told.monitor(), relays, {}, BACK_PASSES + 1)
    assert told.take() == []
    told.offline = False
    await _passes(told.monitor(), relays, {}, 3)
    dead, moved, back = (text for text, _ in told.take())
    assert t("rf_names_retry") in dead and t("rf_names_moved", target="ru2", names=f"ru1.{ZONE}") in moved
    assert back.startswith(t("rf_alert_relay_back", label="RU1", name="ru1"))


async def test_a_single_dead_relay_is_told_when_an_admin_can_be_reached(world: Roles, told: Told) -> None:
    ru1 = await _ready(world)
    relays = await world.relays_repo.list_all()
    told.offline = True
    await _passes(told.monitor(), relays, {ru1.id: False}, DEAD_PASSES + 2)
    told.offline = False
    await _passes(told.monitor(), relays, {ru1.id: False}, 3)
    assert [text for text, _ in told.take()] == [t("rf_alert_relay_dead_single", label="RU1", name="ru1")]


async def test_names_go_to_a_relay_that_forwards_not_to_one_that_only_answers(world: Roles, told: Told) -> None:
    ru1 = await _ready(world)
    ru2, ru3 = await world.add("ru2", RU2, "internal"), await world.add("ru3", RU3, "internal")
    world.cf.add(f"ru1.{ZONE}", RU1)
    relays = await world.relays_repo.list_all()
    for ip in (RU2, RU3):
        world.sim.hosts[ip].bad = {f"{RU1}:443/{ZONE}": "tcp"}
    # Its agent answers, its forward does not work: «vpn-relay-apply check» says 13.
    broken = ProbeResult(ok=False, checked_at=NOW, host="x", tcp=False, agent=AgentCheck(ok=False, rc=13))

    async def passes(ru3_probe: ProbeResult, count: int) -> None:
        for _ in range(count):
            await told.monitor().observe(relays, {ru1.id: _probe(False), ru2.id: broken, ru3.id: ru3_probe})

    await passes(broken, DEAD_PASSES + 1)
    assert [text for text, _ in told.take()] == [t("rf_alert_relay_dead_single", label="RU1", name="ru1")]
    assert world.cf.a(f"ru1.{ZONE}")[0]["content"] == RU1, "nowhere to move to yet"
    await passes(_probe(False, agent=True), 1)
    [(text, _)] = told.take()
    assert "ru3" in text and world.cf.a(f"ru1.{ZONE}")[0]["content"] == RU3, "main's own way to it may be cut"


async def test_names_go_first_to_a_relay_with_every_port_they_carry(world: Roles, told: Told) -> None:
    """An old agent is not brought to the ports the settings need (it is updated first): its relay
    serves the VPN, not the subscription's second URL and the proxies the names lead to."""
    ru1 = await _ready(world)
    ru2 = await world.add("ru2", RU2, "internal", agent="14")
    ru3 = await world.add("ru3", RU3, "internal")
    await world.failover.proxy_on(ADMIN)
    for relay in (ru1, ru2, ru3):
        await world.status(relay.id)
    assert world.sim.hosts[RU2].tcp == [443] and world.sim.hosts[RU3].tcp == [443, SUB_PORT, SOCKS_PORT]
    world.sim.hosts[RU3].bad = {f"{RU1}:443/{ZONE}": "tcp"}
    relays = await world.relays_repo.list_all()
    await _passes(told.monitor(), relays, {ru1.id: False}, DEAD_PASSES)
    [(text, _)] = told.take()
    assert "ru3" in text and world.cf.a(PX)[0]["content"] == RU3
    # The only one there is takes them all the same: the VPN works through it.
    assert serving(ru1, [ru2], {ru2.id: _probe(True)}) == [ru2]


def test_the_relay_whose_traffic_passes_is_the_first_choice() -> None:
    relays = [make_relay(n, f"ru{n}") for n in range(1, 6)]
    probes = {
        1: _probe(False), 2: _probe(False, agent=True), 3: None,
        4: ProbeResult(ok=False, checked_at=NOW, host="x", tcp=True, udp=False), 5: _probe(True, agent=False),
    }
    assert [r.name for r in serving(make_relay(9, "dead"), relays, probes)] == ["ru5", "ru2", "ru4"]


async def test_a_relay_not_known_to_answer_is_not_counted(world: Roles, told: Told) -> None:
    ru1 = await _ready(world)
    monitor = told.monitor()
    for _ in range(DEAD_PASSES * 2):
        await monitor.observe([ru1], {})
        await monitor.observe([ru1], {ru1.id: ProbeResult(ok=False, checked_at=NOW, host="x", tcp=False, agent=None)})
        await monitor.observe([ru1], {ru1.id: _probe(False, agent=True)})
    assert told.take() == []
    assert answered(ru1, None) is None and answered(ru1, _probe(False)) is False


async def test_external_relays_are_the_health_loops_business(world: Roles, told: Told) -> None:
    await world.add("he2", HE2, "external")
    relays = await world.relays_repo.list_all()
    await _passes(told.monitor(), relays, {relays[0].id: False}, DEAD_PASSES * 2)
    assert told.take() == []


# ── Russia's view of the subscription ─────────────────────────────────────────


async def _bundle(
    world: Roles, template_id: int, label: str = "b1", *, relays: Sequence[str | None] = (None, "ru1", "he2"), kind: str = "extended",
) -> None:
    """A subscription and the keys it HAS: two per server."""
    bundle = await world.db.conn.execute(
        "INSERT INTO key_bundles (user_id, label, status, token, created_at, updated_at, kind, template_id) "
        "VALUES (?, ?, 'active', ?, ?, ?, ?, ?)", (ADMIN, label, f"tok-{label}", NOW, NOW, kind, template_id))
    for relay in relays:
        for key_type in ("xray", "hysteria2"):
            await world.db.conn.execute(
                "INSERT INTO vpn_keys (owner_user_id, key_type, status, created_by, created_at, updated_at, payload_json, "
                "public_payload_json, relay, bundle_id) VALUES (?, ?, 'active', ?, ?, ?, '{}', '{}', ?, ?)",
                (ADMIN, key_type, ADMIN, NOW, NOW, relay, bundle.lastrowid))
    await world.db.commit()


async def _template(world: Roles, kind: str = "extended") -> int:
    return next(x.id for x in await KeyTemplateRepository(world.db).list_all() if x.slug == kind)


async def _targets(world: Roles) -> dict[str, str]:
    return {
        "url_main": f"{SUB_HOST}:{SUB_PORT}/{SUB_HOST}", "url_backup": f"ru1.{ZONE}:{SUB_PORT}/ru1.{ZONE}",
        "direct": f"{MAIN}:443/{ZONE}", "he2": f"he2.{ZONE}:443/{ZONE}", "ru1": f"ru1.{ZONE}:443/{ZONE}",
    }


async def test_both_urls_and_every_way_are_probed_from_russia(world: Roles, told: Told) -> None:
    await _ready(world)
    await world.add("ru2", RU2, "internal")
    await _bundle(world, await _template(world))
    world.sim.calls.clear()
    report = await told.checks().run()
    assert report is not None and report.by == "ru1" and not report.problems and not report.limited
    assert [c.key for c in report.checks] == ["url_main", "url_backup", "direct", "relay:ru1", "relay:he2", "relay:ru2"]
    targets = await _targets(world)
    asked = " ".join(world.sim.requests(RU1, "probe"))
    assert all(targets[k] in asked for k in ("url_main", "direct", "he2")) and targets["ru1"] not in asked
    assert targets["url_backup"] in " ".join(world.sim.requests(RU2, "probe")), "a relay's own port: from the other one"
    assert t("rf_ru_all_ok") in report_text(report)


async def test_one_internal_relay_judges_its_own_way_by_its_upstream_and_says_so(world: Roles, told: Told) -> None:
    await _ready(world)
    await _bundle(world, await _template(world))
    report = await told.checks().run()
    assert report is not None and report.limited and not report.problems
    assert {c.key: c.ok for c in report.checks}["relay:ru1"] is True
    assert f"probe targets={MAIN}:{SUB_PORT}/ru1.{ZONE}" in world.sim.requests(RU1, "probe")
    assert t("rf_ru_limited") in report_text(report)


async def test_a_name_moved_to_the_prober_is_its_own_port_and_a_name_moved_away_is_not(world: Roles, told: Told) -> None:
    """ru1 is dead, its host is ru2's address now: ru2 cannot connect to itself by that name
    either, and a failover that worked must not read as a broken backup URL."""
    ru1 = await _ready(world)
    ru2 = await world.add("ru2", RU2, "internal")
    await _bundle(world, await _template(world))
    world.cf.add(f"ru1.{ZONE}", RU1)
    await world.failover.move_names(ru1, ru2)
    targets = await _targets(world)
    dead, alive = world.sim.hosts[RU1], world.sim.hosts[RU2]
    dead.down, alive.bad = True, {targets["url_backup"]: "tcp", targets["ru1"]: "tcp"}
    report = await told.checks().run()
    assert report is not None and report.by == "ru2" and report.limited and not report.problems
    assert targets["url_backup"] not in " ".join(world.sim.requests(RU2, "probe"))
    assert f"{MAIN}:{SUB_PORT}/ru1.{ZONE}" in " ".join(world.sim.requests(RU2, "probe")), "judged by its upstream"
    # ru1 answers again, its name still at ru2: ru1 can and does probe it.
    dead.down = False
    world.sim.calls.clear()
    report = await told.checks().run()
    assert report is not None and report.by == "ru1" and not report.problems and not report.limited
    asked = " ".join(world.sim.requests(RU1, "probe"))
    assert targets["url_backup"] in asked and targets["ru1"] in asked


async def test_what_is_broken_is_named_told_once_and_over_once(world: Roles, told: Told) -> None:
    await _ready(world)
    await _bundle(world, await _template(world))
    targets = await _targets(world)
    sim = world.sim.hosts[RU1]
    sim.bad = {targets["url_main"]: "cut", f"{MAIN}:{SUB_PORT}/ru1.{ZONE}": "cert"}
    for _ in range(FAILS_TO_ALERT - 1):
        await told.checks().run()
    assert told.take() == []
    for _ in range(3):
        await told.checks().run()
    [(text, buttons)] = told.take()
    assert SUB_HOST in text and stage_text("cut") in text and stage_text("cert") in text
    assert buttons == ["cert:wild", "admin:ft:chk", "admin:ft"]
    # Another address breaks: that is news.
    sim.bad[targets["direct"]] = sim.bad[targets["he2"]] = "tcp"
    await told.checks().run()
    [(text, _)] = told.take()
    assert "he2" in text
    sim.bad = {}
    for _ in range(OKS_TO_RECOVER + 2):
        await told.checks().run()
    assert [text for text, _ in told.take()] == [t("rf_ru_recovered", by="ru1")]


async def test_the_checks_say_it_on_the_next_pass_after_telegram_is_back(world: Roles, told: Told) -> None:
    await _ready(world)
    await _bundle(world, await _template(world))
    sim, targets = world.sim.hosts[RU1], await _targets(world)
    relays = await world.relays_repo.list_all()

    async def one_pass() -> None:
        checks = told.checks()
        await checks.observe(relays, {})
        if checks._task is not None:
            await checks._task

    for bad, passes in (({targets["url_main"]: "cut"}, FAILS_TO_ALERT), ({}, OKS_TO_RECOVER)):
        sim.bad, told.offline = dict(bad), True
        told.now[0] += CHECK_SECONDS
        for _ in range(passes + 1):
            assert await told.checks().run() is not None, "the button's own round does not fail on it"
        assert told.take() == []
        told.offline = False
        for _ in range(2):
            await one_pass()
        assert len(told.take()) == 1, bad


async def test_a_template_with_one_way_is_an_alert_not_silence(world: Roles, told: Told) -> None:
    await _ready(world)
    row = await KeyTemplateRepository(world.db).get(await _template(world))
    assert row is not None
    only_direct = tuple(m for m in row.members if m.route == "direct")
    created = await KeyTemplateRepository(world.db).create(
        name="Только <напрямую>", description="", kind="extended", visibility="approved", members=only_direct, now=NOW, actor=ADMIN)
    report = await told.checks().run()
    assert report is not None and not report.problems, "a template nobody uses is nobody's problem"
    await _bundle(world, created.id, relays=(None,))
    report = await told.checks().run()
    assert report is not None
    [problem] = report.problems
    assert problem.key == f"paths:{created.id}" and "&lt;напрямую&gt;" in problem.text()


async def test_a_relay_added_to_a_template_is_a_way_only_for_the_subscriptions_that_got_its_keys(world: Roles, told: Told) -> None:
    await _ready(world)
    template = await _template(world)  # «Расширенная»: main and every relay «в подписках»
    await _bundle(world, template, "applied")
    await _bundle(world, template, "old1", relays=(None,))
    await _bundle(world, template, "old2", relays=(None,))
    report = await told.checks().run()
    assert report is not None
    [problem] = report.problems
    assert problem.text_key == "rf_ru_problem_one_path" and problem.params["count"] == 2, "not the one that has the keys"


async def test_a_key_a_relay_only_keeps_serving_is_still_a_way(world: Roles, told: Told) -> None:
    """What a subscription serves decides (services/key_bundles.served_children), also for a
    basic one with every one of its servers hidden."""
    await _ready(world)
    nl = await world.add("nl1", "192.0.2.90", "external", in_subscriptions=False)
    await world.relays_repo.set_policy(nl.id, ServerPolicy(subs="kept"))
    await world.relay_service.refresh_catalog()
    await _bundle(world, await _template(world), relays=(None, "nl1"))
    report = await told.checks().run()
    assert report is not None and not report.problems
    assert "relay:nl1" in [c.key for c in report.checks]
    await world.relays_repo.update(nl.id, {"enabled": False}, now=NOW, updated_by=ADMIN)
    await world.relay_service.refresh_catalog()
    report = await told.checks().run()
    assert report is not None and [p.text_key for p in report.problems] == ["rf_ru_problem_one_path"], "switched off: not served"


async def test_a_subscription_left_without_a_single_way_is_the_worst_not_unseen(world: Roles, told: Told) -> None:
    await _ready(world)
    nl = await world.add("nl1", "192.0.2.90", "external")
    template = await _template(world)
    await _bundle(world, template, "ok")
    await _bundle(world, template, "lost", relays=("nl1",))
    await world.relays_repo.update(nl.id, {"enabled": False}, now=NOW, updated_by=ADMIN)
    await world.relay_service.refresh_catalog()
    report = await told.checks().run()
    assert report is not None
    [problem] = report.problems
    assert (problem.key, problem.params["count"]) == (f"empty:{template}", 1)
    assert problem.text() in report_text(report)


def test_a_subscription_shows_what_is_left_after_the_hidden_servers() -> None:
    shown, hidden = make_relay(1, "ru1"), make_relay(2, "he2", hidden={1})
    snapshot = RelaySnapshot.of([shown, hidden], main=ServerPolicy(hidden=frozenset({1})))
    ways: set[str | None] = {None, "he2", "ru1", "gone"}
    assert first_hops(2, ways, snapshot) == ["direct", "relay:ru1", "relay:he2"]
    assert first_hops(1, ways, snapshot) == ["relay:ru1"]
    assert first_hops(1, {None, "he2"}, snapshot) == ["direct", "relay:he2"], "never empty"


async def test_a_relay_main_cannot_reach_is_asked_through_an_external_one(world: Roles, told: Told) -> None:
    await _ready(world)
    await world.add("he1", SPARE, "external")
    await _bundle(world, await _template(world))
    world.sim.cut = {RU1}
    world.sim.hosts[RU1].bad = {(await _targets(world))["url_main"]: "cut"}
    report = await told.checks().run()
    assert report is not None and report.by == "ru1", "the very cut these checks are for"
    assert [p.key for p in report.problems] == ["url_main"]


async def test_two_names_on_one_address_are_one_way(world: Roles, told: Told) -> None:
    await _ready(world)
    await _bundle(world, await _template(world))
    sim = world.sim.hosts[RU1]
    targets = await _targets(world)
    sim.ips = {f"he2.{ZONE}": MAIN}
    sim.bad = {}
    report = await told.checks().run()
    assert report is not None and not report.problems, "ru1's own address is the second way"
    sim.failover["state"]["upstreams"]["main"]["ok"] = False
    await world.status((await world.relays_repo.list_all())[0].id)
    report = await told.checks().run()
    assert report is not None and [p.text_key for p in report.problems] == ["rf_ru_problem_paths"]
    assert targets["he2"]


async def test_a_prober_without_a_network_judges_nothing(world: Roles, told: Told) -> None:
    await _ready(world)
    sim = world.sim.hosts[RU1]
    sim.net = "egress"
    sim.bad = dict.fromkeys((await _targets(world)).values(), "tcp")
    for _ in range(FAILS_TO_ALERT + 1):
        assert await told.checks().run() is None
    sim.net, sim.down = "ok", True
    assert await told.checks().run() is None
    assert told.take() == []


async def test_no_relay_that_could_serve_the_backup_is_a_problem_the_admins_choice_is_not(world: Roles, told: Told) -> None:
    ru1 = await _ready(world)
    await world.failover.set_backup(ADMIN, False)
    report = await told.checks().run()
    assert report is not None and not report.problems and t("rf_ru_backup_off") in report_text(report)
    await world.relays_repo.update(ru1.id, {"host": RU1}, now=NOW, updated_by=ADMIN)
    await world.relay_service.refresh_catalog()
    report = await told.checks().run()
    assert report is not None and [p.key for p in report.problems] == ["no_backup"]


async def test_the_checks_run_when_due_and_only_with_the_failover_on(world: Roles, told: Told) -> None:
    await world.add("ru1", RU1, "internal")
    await world.add("he2", HE2, "external")
    checks = told.checks()

    async def due() -> bool:
        await checks.observe((), {})
        task, checks._task = checks._task, None
        if task is not None:
            await task
        return task is not None

    assert not await due()
    await world.failover.enable(ADMIN)
    assert await due() and not await due()
    told.now[0] += CHECK_SECONDS + 1
    world.sim.hosts[RU1].bad = {(await _targets(world))["url_main"]: "tcp"}
    assert await due()
    assert await due(), "between «в порядке» and an alert: on every pass"
    await checks.shutdown()
    assert SOCKS_PORT
