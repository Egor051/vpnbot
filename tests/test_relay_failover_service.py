"""Relay roles and the internal relays' failover, the bot's half (docs/failover.md;
services/relay_failover.py) — on a real database, a fake Cloudflare and agents that answer
as scripts/vpn-relay-agent does (tests/relay_world.py).

* The migration gives the roles the data allows, and none where it does not say.
* «Включить»: external relays first, every relay forwards the same ports, the internal one
  is told its upstreams by priority. What failed is brought there later by the bot itself.
* SOCKS5 through an internal relay: the links change only after the relay reached the port
  and the public DNS shows the name. The subscription's second URL: a relay's name only.
* A dead internal relay's names move, and go home by the button.
* No internal relay: nothing at all is asked of anybody, the links are as they were.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from relay_world import AT, HE2, HE3, RU1, RU2, SOCKS_PORT, SUB_PORT, Roles, roles_world
from test_fallback_mode import MAIN, NOW, ORIGIN, SPARE, ZONE
from test_relay import ADMIN
from test_relay_admin import MODERATOR
from test_relay_failover import fo

from i18n.ru import STRINGS as RU
from services.dns_impact import DnsImpact
from services.errors import AccessDenied, InvalidOperation
from services.proxy_endpoint import ProxyEndpoint, ProxyEndpoints
from services.relay_failover import (
    MAX_UPSTREAMS,
    SUB_LEAVES_SECONDS,
    SYNC_BACKOFF_SECONDS,
    FailoverSettings,
    failover_report,
    failover_state,
    least_window,
    main_dead_for,
    main_seen,
)
from services.relay import relay_ipv4
from services.relays import RelayFailoverRefused

pytestmark = pytest.mark.timeout(60)
PX = f"px.{ZONE}"


@pytest.fixture
async def world(tmp_path: Path) -> Any:
    world = await roles_world(tmp_path)
    yield world
    await world.close()


async def _pair(world: Roles) -> tuple[int, int]:
    """ru1 inside, he2 outside."""
    ru1 = await world.add("ru1", RU1, "internal")
    he2 = await world.add("he2", HE2, "external")
    return ru1.id, he2.id


# ── the settings ──────────────────────────────────────────────────────────────


def test_damaged_settings_fall_back_field_by_field() -> None:
    assert FailoverSettings.parse(None) == FailoverSettings()
    assert FailoverSettings.parse("{") == FailoverSettings()
    assert FailoverSettings.parse("[1]") == FailoverSettings()
    kept = FailoverSettings.parse(json.dumps({"enabled": True, "fails": 7, "interval": "600", "order": [3, "x", True, 1]}))
    assert kept == FailoverSettings(enabled=True, order=(3, 1), back=0), "a return nobody can read about is by hand"
    assert FailoverSettings.parse(kept.dump()) == kept


def test_the_window_holds_the_failures() -> None:
    """The relay probes every 30 s: ten failures cannot fit in three minutes."""
    assert FailoverSettings.parse(json.dumps({"fails": 10, "window": 120})).window == least_window(10) == 600
    assert least_window(2) == 120 and least_window(3) == 180


# ── the roles ─────────────────────────────────────────────────────────────────


async def test_the_topology_and_the_countries(world: Roles) -> None:
    await world.add("ru1", RU1, None)
    await world.add("he2", HE2, None)
    overview = await world.failover.overview(ADMIN)
    assert not overview.internal and [(r.name, c) for r, c in overview.unknown] == [("ru1", "RU"), ("he2", "DE")]
    await world.failover.set_location(ADMIN, 1, "internal")
    await world.failover.set_location(ADMIN, 2, "external")
    overview = await world.failover.overview(ADMIN)
    assert overview.internal and not overview.unknown
    assert ([r.name for r in overview.internal], [r.name for r in overview.external]) == (["ru1"], ["he2"])
    assert world.audit.actions().count("relay_location_changed") == 2
    with pytest.raises(AccessDenied):
        await world.failover.set_location(MODERATOR, 1, "external")
    with pytest.raises(InvalidOperation, match="unknown role"):
        await world.failover.set_location(ADMIN, 1, "sideways")


async def test_the_relay_the_names_point_at_stays_an_external_one(world: Roles) -> None:
    he1 = await world.add("he1", SPARE, "external")
    await world.repo.begin_switch(he1.id, now=NOW)
    with pytest.raises(InvalidOperation) as refused:
        await world.failover.set_location(ADMIN, he1.id, "internal")
    assert refused.value.key == "rf_err_acting_external"
    await world.repo.begin_switch(None, now=NOW)
    assert (await world.failover.set_location(ADMIN, he1.id, "internal")).internal


# ── «▶️ Включить автопереключение» ────────────────────────────────────────────


async def test_enable_prepares_the_external_relays_first_then_tells_the_internal_one(world: Roles) -> None:
    ru1, _ = await _pair(world)
    plan = await world.failover.plan(ADMIN)
    assert plan.problem is None
    assert [(p.relay.name, p.add_tcp, p.upstreams) for p in (*plan.external, *plan.internal)] == [
        ("he2", (SUB_PORT, SOCKS_PORT), ()), ("ru1", (SUB_PORT,), ("main", "he2")),
    ]
    assert not world.sim.requests(HE2, "apply"), "the plan changes nothing"
    world.sim.calls.clear()
    outcomes = await world.failover.enable(ADMIN)
    assert [(o.relay, o.ok) for o in outcomes] == [("he2", True), ("ru1", True)]
    assert [(h, r) for h, r in world.sim.calls if r != "status"] == [
        (HE2, f"apply target={ZONE} tcp=443,2096,{SOCKS_PORT} udp=443 opt={SOCKS_PORT}"),
        (RU1, f"apply target={ZONE} tcp=443,2096 udp=443"),
        (RU1, f"failover-set sni={ZONE} fails=3 window=180 interval=600 back=21600 via=he2@he2.{ZONE}"),
    ]
    state = failover_state(failover_report(await world.get(ru1)))
    assert state is not None and state.on_main and state.status == "ok"
    # Nothing is asked twice: the relays are where the settings want them.
    world.sim.calls.clear()
    await world.status(ru1)
    assert world.sim.requests(RU1) == []


async def test_what_failed_is_brought_there_by_the_bot_itself_after_a_pause(world: Roles) -> None:
    ru1, _ = await _pair(world)
    world.sim.hosts[RU1].down = True
    outcomes = await world.failover.enable(ADMIN)
    assert [(o.relay, o.ok) for o in outcomes] == [("he2", True), ("ru1", False)]
    assert (await world.failover.overview(ADMIN)).settings.enabled, "the wish is kept: it is not the relay's to refuse"
    world.sim.hosts[RU1].down = False
    await world.status(ru1)
    assert world.sim.requests(RU1, "failover-set") == [], "not on every pass"
    world.mono[0] += SYNC_BACKOFF_SECONDS + 1
    await world.status(ru1)
    assert len(world.sim.requests(RU1, "failover-set")) == 1
    assert world.audit.actions().count("relay_failover_set") == 1


async def test_a_relay_that_keeps_reporting_something_else_is_not_told_on_every_pass(world: Roles) -> None:
    ru1, _ = await _pair(world)
    await world.failover.enable(ADMIN)
    sim = world.sim.hosts[RU1]
    keep = sim.facts
    sim.facts = lambda *, with_check: {**keep(with_check=with_check), "failover": {"enabled": False}}  # type: ignore[method-assign]
    answer = sim.answer
    sim.answer = lambda request: (  # type: ignore[method-assign]
        type(answer(request))(0, {"ok": True, "failover": {"enabled": False}}) if request.startswith("failover-set")
        else answer(request))
    before = len(world.sim.requests(RU1, "failover-set"))
    for _ in range(4):
        await world.status(ru1)
    assert len(world.sim.requests(RU1, "failover-set")) == before + 1


async def test_a_new_external_relay_becomes_an_upstream_and_a_removed_one_does_not_stay(world: Roles) -> None:
    ru1, he2 = await _pair(world)
    await world.failover.enable(ADMIN)
    he3 = await world.add("he3", HE3, None)
    await world.failover.set_location(ADMIN, he3.id, "external")
    await world.settle()
    assert (world.sim.hosts[HE3].tcp, world.sim.hosts[HE3].optional) == ([443, SUB_PORT, SOCKS_PORT], [SOCKS_PORT])
    assert world.sim.requests(RU1, "failover-set")[-1].endswith(f"via=he2@he2.{ZONE},he3@he3.{ZONE}")
    await world.failover.move_up(ADMIN, he3.id)
    await world.settle()
    assert world.sim.requests(RU1, "failover-set")[-1].endswith(f"via=he3@he3.{ZONE},he2@he2.{ZONE}")
    await world.relays_repo.update(he2, {"enabled": 0}, now=NOW, updated_by=ADMIN)
    await world.status(ru1)
    assert world.sim.requests(RU1, "failover-set")[-1].endswith(f"via=he3@he3.{ZONE}")
    with pytest.raises(InvalidOperation) as refused:
        await world.failover.move_up(ADMIN, ru1)
    assert refused.value.key == "rf_err_not_external"


async def test_a_relay_restored_with_fewer_ports_gets_them_back(world: Roles) -> None:
    """What the relay REPORTS is compared with what is wanted: the row keeps what the bot
    once asked for, and a relay restored from an old .env does not forward that any more."""
    ru1, he2 = await _pair(world)
    await world.failover.enable(ADMIN)
    assert world.sim.hosts[RU1].tcp == [443, SUB_PORT]
    applied = len(world.sim.requests(RU1, "apply"))
    await world.status(ru1)
    assert len(world.sim.requests(RU1, "apply")) == applied, "as asked: nothing to do"
    for ip in (RU1, HE2):
        world.sim.hosts[ip].tcp = [443]
    await world.status(ru1)
    await world.status(he2)
    assert world.sim.hosts[RU1].tcp == [443, SUB_PORT]
    assert world.sim.hosts[HE2].tcp == [443, SUB_PORT, SOCKS_PORT]
    assert len(world.sim.requests(RU1, "apply")) == applied + 1
    # A port somebody added on the relay is not the bot's to take away.
    world.sim.hosts[HE2].tcp = [443, SUB_PORT, 8080, SOCKS_PORT]
    await world.status(he2)
    assert world.sim.hosts[HE2].tcp == [443, SUB_PORT, 8080, SOCKS_PORT]


async def test_an_external_relay_named_main_is_not_the_main_server(world: Roles) -> None:
    """«main» is the main server in an internal relay's list, and the helper refuses another one."""
    ru1 = await world.add("ru1", RU1, "internal")
    await world.add("main", HE2, "external")
    await world.add("relay-main", HE3, "external")
    plan = await world.failover.plan(ADMIN)
    assert plan.internal[0].upstreams == ("main", "relay-main1", "relay-main")
    await world.failover.enable(ADMIN)
    relay = await world.get(ru1.id)
    config = await world.failover.config_for(relay)
    assert config.upstreams == (("relay-main1", f"main.{ZONE}"), ("relay-main", f"relay-main.{ZONE}"))
    assert fo.make_config(sni=config.sni, fails=config.fails, window=config.window, interval=config.interval,
                          return_after=config.back, backups=config.upstreams).backups == config.upstreams
    assert config.matches(failover_report(relay)) and not await world.failover.differs(relay)


async def test_no_more_upstreams_than_the_relay_takes(world: Roles) -> None:
    await world.add("ru1", RU1, "internal")
    for n in range(MAX_UPSTREAMS + 2):
        await world.add(f"he{n + 2}", f"203.0.113.{40 + n}", "external")
    [internal] = (await world.failover.plan(ADMIN)).internal
    assert internal.upstreams == ("main", "he2", "he3", "he4", "he5")
    assert len((await world.failover.config_for(internal.relay)).upstreams) == MAX_UPSTREAMS


async def test_the_thresholds_reach_the_relay_and_the_window_follows_the_failures(world: Roles) -> None:
    await _pair(world)
    await world.failover.enable(ADMIN)
    config = await world.failover.set_number(ADMIN, "fails", 10)
    await world.settle()
    assert (config.fails, config.window) == (10, 600)
    assert "fails=10 window=600 interval=600 back=21600" in world.sim.requests(RU1, "failover-set")[-1]
    with pytest.raises(InvalidOperation) as small:
        await world.failover.set_number(ADMIN, "window", 120)
    assert small.value.key == "rf_err_window"
    for key, value in (("fails", 4), ("nope", 3)):
        with pytest.raises(InvalidOperation) as bad:
            await world.failover.set_number(ADMIN, key, value)
        assert bad.value.key == "rf_err_number"


async def test_what_cannot_be_switched_on_says_why(world: Roles) -> None:
    async def refused() -> str:
        with pytest.raises(InvalidOperation) as error:
            await world.failover.enable(ADMIN)
        return str(error.value.key)

    assert await refused() == "rf_err_no_external"
    he2 = await world.add("he2", HE2, "external")
    assert await refused() == "rf_err_no_internal", "and the bot cannot move the names: no origin"
    await world.service.prepare_origin(ADMIN, ORIGIN)
    assert (await world.failover.plan(ADMIN)).problem is None, "the names alone are worth switching on"
    await world.repo.set_setting("failover_origin", "")
    ru1 = await world.add("ru1", RU1, "internal", agent="14")
    assert await refused() == "rf_err_all_blocked"
    assert he2.external
    [plan] = (await world.failover.plan(ADMIN)).internal
    assert plan.block is not None and plan.block.key == "rf_block_old_agent"
    assert not (await world.failover.overview(ADMIN)).settings.enabled
    # The agent was updated: now it is.
    world.sim.hosts[RU1].agent = "15"
    await world.status(ru1.id)
    assert (await world.failover.plan(ADMIN)).problem is None


async def test_a_port_the_relays_ssh_listens_on_blocks_it(world: Roles) -> None:
    await world.add("ru1", RU1, "internal", ssh_port=SUB_PORT)
    await world.add("he2", HE2, "external")
    [plan] = (await world.failover.plan(ADMIN)).internal
    assert plan.block is not None and (plan.block.key, plan.block.params["port"]) == ("rf_block_ssh_port", SUB_PORT)


async def test_disable_returns_every_relay_to_main(world: Roles) -> None:
    ru1, _ = await _pair(world)
    await world.failover.enable(ADMIN)
    world.sim.hosts[RU1].switch("he2")
    await world.status(ru1)
    outcomes = await world.failover.disable(ADMIN)
    assert all(o.ok for o in outcomes) and world.sim.requests(RU1, "failover-off") == ["failover-off"]
    assert failover_state(failover_report(await world.get(ru1))) is None


async def test_the_return_button_is_refused_while_main_is_dead(world: Roles) -> None:
    ru1, _ = await _pair(world)
    await world.failover.enable(ADMIN)
    sim = world.sim.hosts[RU1]
    sim.switch("he2")
    sim.main_dead = "cut"
    await world.status(ru1)
    assert main_dead_for(await world.get(ru1)), "main is cut from Russia for the automatic fallback switch too"
    assert main_seen((await world.get(ru1)).agent.last_status["failover"]) == (MAIN, False)  # type: ignore[union-attr, index]
    with pytest.raises(RelayFailoverRefused) as refused:
        await world.failover.return_main(ADMIN, ru1)
    assert (refused.value.key, refused.value.stage) == ("relay_failover_main_dead", "cut")
    sim.main_dead = ""
    relay = await world.failover.return_main(ADMIN, ru1)
    state = failover_state(failover_report(relay))
    assert state is not None and state.on_main and state.switched_at == AT + 900 and not state.switched_auto
    assert main_seen(failover_report(relay)) is None and not main_dead_for(relay)


# ── SOCKS5 through an internal relay ──────────────────────────────────────────


async def test_the_links_move_only_after_the_port_and_the_name_are_proven(world: Roles) -> None:
    await _pair(world)
    await world.failover.enable(ADMIN)
    steps: list[tuple[str, str]] = []

    async def on_progress(step: str, state: str) -> None:
        steps.append((step, state))
        if step == "links":
            [record] = world.cf.a(PX)
            assert (record["content"], record["proxied"], record["ttl"]) == (RU1, False, 60)
            assert world.sim.hosts[HE2].optional == world.sim.hosts[RU1].optional == [SOCKS_PORT]

    assert world.endpoints.socks5() == ProxyEndpoint(MAIN, SOCKS_PORT, via_spare=False)
    assert await world.failover.proxy_candidate(ADMIN) == PX
    assert await world.failover.proxy_on(ADMIN, on_progress=on_progress) == PX
    await world.settle()
    assert steps == [(s, r) for s in ("ports", "dns", "links") for r in ("run", "ok")]
    shown = world.endpoints.socks5()
    assert (shown.host, shown.port, shown.via_relay, shown.via_spare) == (PX, SOCKS_PORT, True, False)
    assert await world.service.proxy_notice() == ("socks5",), "the message is offered, never sent by itself"
    # The relay picks the upstream; a port of danted never fails its check: it is optional.
    assert f"opt={SOCKS_PORT}" in world.sim.requests(RU1, "apply")[-1]
    # A restart reads the same.
    world.endpoints.set_names({})
    await world.failover.refresh()
    assert world.endpoints.socks5().host == PX


async def test_a_new_port_of_the_proxies_takes_the_place_of_the_old_one(world: Roles, monkeypatch: pytest.MonkeyPatch) -> None:
    """SOCKS5_PORT changed and the bot restarted: danted listens on the old port no more, and as
    a required port it would fail the relay's check, which rolls the new one back."""
    ru1, he2 = await _pair(world)
    await world.failover.enable(ADMIN)
    await world.failover.proxy_on(ADMIN)
    await world.settle()
    new = SOCKS_PORT + 1
    monkeypatch.setattr(world.service, "endpoints", ProxyEndpoints(replace(world.settings, socks5_port=new)))
    for relay_id, ip in ((ru1, RU1), (he2, HE2)):
        world.sim.hosts[ip].closed = {SOCKS_PORT}
        assert await world.failover.differs(await world.get(relay_id)), ip
    for relay_id, ip in ((ru1, RU1), (he2, HE2)):
        await world.status(relay_id)
        sim = world.sim.hosts[ip]
        assert sim.tcp == [443, SUB_PORT, new] and sim.optional == [new], ip
        assert not await world.failover.differs(await world.get(relay_id)), ip


def _restarted(world: Roles, monkeypatch: pytest.MonkeyPatch, *, subscription: bool) -> None:
    """The bot is back with the .env the run left: nothing in memory, the subscription on or off."""
    settings = replace(world.settings, subscription_enabled=subscription)
    monkeypatch.setattr(world.service, "settings", settings)
    monkeypatch.setattr(world.failover, "settings", settings)
    monkeypatch.setattr(world.failover, "_sub_leaves", 0.0)


async def test_the_relays_do_without_the_subscription_before_it_is_off(world: Roles, monkeypatch: pytest.MonkeyPatch) -> None:
    """Its port closes before the bot is back: as a required one it would make main look dead."""
    ru1, he2 = await _pair(world)
    await world.failover.enable(ADMIN)
    await world.failover.subscription_leaves()
    for relay_id, ip in ((ru1, RU1), (he2, HE2)):
        sim = world.sim.hosts[ip]
        assert SUB_PORT in sim.tcp and SUB_PORT in sim.optional, "it works until it is off"
        assert not await world.failover.differs(await world.get(relay_id)), ip
        sim.closed = {SUB_PORT}
    _restarted(world, monkeypatch, subscription=False)
    for relay_id, ip in ((ru1, RU1), (he2, HE2)):
        await world.status(relay_id)
        assert SUB_PORT not in world.sim.hosts[ip].tcp and SUB_PORT not in world.sim.hosts[ip].optional, ip
        assert not await world.failover.differs(await world.get(relay_id)), ip
        world.sim.hosts[ip].closed = set()
    _restarted(world, monkeypatch, subscription=True)
    for relay_id, ip in ((ru1, RU1), (he2, HE2)):
        await world.status(relay_id)
        assert SUB_PORT in world.sim.hosts[ip].tcp and SUB_PORT not in world.sim.hosts[ip].optional, ip


async def test_a_run_that_was_refused_leaves_the_port_a_required_one(world: Roles) -> None:
    ru1, _ = await _pair(world)
    await world.failover.enable(ADMIN)
    await world.failover.subscription_leaves()
    await world.status(ru1)
    assert world.sim.hosts[RU1].optional == [SUB_PORT], "the run may still go on"
    world.mono[0] += SUB_LEAVES_SECONDS
    await world.status(ru1)
    assert world.sim.hosts[RU1].tcp == [443, SUB_PORT] and world.sim.hosts[RU1].optional == []
    applied = len(world.sim.requests(RU1, "apply"))
    await world.status(ru1)
    assert len(world.sim.requests(RU1, "apply")) == applied


async def test_a_relay_that_was_not_told_loses_the_port_of_a_subscription_that_is_off(world: Roles, monkeypatch: pytest.MonkeyPatch) -> None:
    """Switched off by an older bot, by hand, or while the relay did not answer: the port is a
    required one there, and nothing listens on it."""
    ru1, he2 = await _pair(world)
    await world.failover.enable(ADMIN)
    world.sim.hosts[RU1].tcp = [443, SUB_PORT, 8080]
    _restarted(world, monkeypatch, subscription=False)
    for relay_id, ip, left in ((ru1, RU1, [443, 8080]), (he2, HE2, [443, SOCKS_PORT])):
        world.sim.hosts[ip].closed = {SUB_PORT}
        await world.status(relay_id)
        assert world.sim.hosts[ip].tcp == left, ip


@pytest.mark.parametrize("works", [True, False])
async def test_a_spare_has_the_port_before_a_relay_that_may_be_on_it_is_asked(world: Roles, works: bool) -> None:
    """The internal relay switched to the spare by itself: its check asks for SOCKS5 THROUGH
    the spare, so that one forwards the port already."""
    ru1 = await world.add("ru1", RU1, "internal")
    await world.add("he1", SPARE, "external")
    await world.service.prepare_origin(ADMIN, ORIGIN)
    await world.failover.enable(ADMIN)
    assert SOCKS_PORT in world.sim.hosts[SPARE].tcp and SOCKS_PORT not in world.sim.hosts[RU1].tcp
    world.sim.hosts[RU1].closed_through = world.sim.hosts[SPARE]
    if not works:
        world.stale[PX] = ("192.0.2.1",)  # a later step fails
        with pytest.raises(InvalidOperation) as refused:
            await world.failover.proxy_on(ADMIN)
        assert refused.value.key == "rf_err_name_not_resolving"
    else:
        assert await world.failover.proxy_on(ADMIN) == PX
    await world.settle()
    await world.status(ru1.id)
    assert (SOCKS_PORT in world.sim.hosts[RU1].tcp) is works, "a failed attempt leaves no port behind"
    assert SOCKS_PORT in world.sim.hosts[SPARE].optional and world.failover.config.proxy is works


@pytest.mark.parametrize("what", ["closed", "dns", "taken"])
async def test_a_failed_step_leaves_the_links_alone(world: Roles, what: str) -> None:
    await _pair(world)
    key = {"closed": "rf_err_socks_unreachable", "dns": "rf_err_name_not_resolving", "taken": "rf_err_proxy_names_taken"}[what]
    if what == "closed":
        world.sim.hosts[RU1].closed = {SOCKS_PORT}
    elif what == "dns":
        world.stale[PX] = ("192.0.2.1",)
    else:
        for label in ("px", "proxy", "relay-px"):
            world.cf.add(f"{label}.{ZONE}", "192.0.2.7")
    with pytest.raises(InvalidOperation) as refused:
        await world.failover.proxy_on(ADMIN)
    await world.settle()
    assert refused.value.key == key
    assert not world.failover.config.proxy and world.endpoints.socks5().host == MAIN
    assert await world.service.proxy_notice() == ()
    if what == "taken":
        assert {r["content"] for r in world.cf.records.values()} == {"192.0.2.7"}, "somebody else's records stay"


async def test_the_port_a_failed_attempt_left_is_taken_away(world: Roles) -> None:
    ru1, _ = await _pair(world)
    world.sim.hosts[RU1].closed = {SOCKS_PORT}
    with pytest.raises(InvalidOperation):
        await world.failover.proxy_on(ADMIN)
    await world.settle()
    await world.status(ru1)
    assert SOCKS_PORT not in world.sim.hosts[RU1].tcp and world.sim.hosts[RU1].optional == []


async def test_proxies_off_points_the_name_at_main_so_links_handed_out_keep_working(world: Roles) -> None:
    ru1, _ = await _pair(world)
    await world.failover.proxy_on(ADMIN)
    await world.settle()
    await world.failover.proxy_off(ADMIN)
    await world.settle()
    assert world.endpoints.socks5().host == MAIN
    assert [r["content"] for r in world.cf.a(PX)] == [MAIN]
    await world.status(ru1)
    assert SOCKS_PORT not in world.sim.hosts[RU1].tcp


async def test_without_socks5_there_is_nothing_to_move(tmp_path: Path) -> None:
    world = await roles_world(tmp_path, socks5_enabled=False)
    try:
        await _pair(world)
        with pytest.raises(InvalidOperation) as refused:
            await world.failover.proxy_on(ADMIN)
        assert refused.value.key == "rf_err_no_socks"
    finally:
        await world.close()


# ── the subscription's second URL ─────────────────────────────────────────────


async def test_the_backup_url_needs_a_name_and_the_port(world: Roles) -> None:
    await world.add("ru0", RU2, "internal", host=RU2)
    with pytest.raises(InvalidOperation) as refused:
        await world.failover.set_backup(ADMIN, True)
    assert refused.value.key == "rf_err_no_named_internal", "the certificate does not cover an address"
    await world.add("ru1", RU1, "internal")
    await world.failover.set_backup(ADMIN, True)
    assert world.failover.backup_host == f"ru1.{ZONE}" and SUB_PORT in world.sim.hosts[RU1].tcp
    assert await world.repo.sub_backup_host() == f"ru1.{ZONE}", "the subscription endpoint reads it from the database"
    await world.failover.set_backup(ADMIN, False)
    assert world.failover.backup_host is None and await world.repo.sub_backup_host() == ""


async def test_the_backup_url_follows_a_change_of_its_relay(world: Roles) -> None:
    """Renamed or switched off on its own card: the bot and the endpoint stop handing out the
    old name at once, not at the next change of the failover's settings."""
    ru1 = await world.add("ru1", RU1, "internal")
    await world.add("ru2", RU2, "internal")
    await world.failover.set_backup(ADMIN, True)

    async def handed_out() -> tuple[str | None, str]:
        return world.failover.backup_host, await world.repo.sub_backup_host()

    await world.relay_service.update(ADMIN, ru1.id, host=f"new.{ZONE}")
    assert await handed_out() == (f"new.{ZONE}", f"new.{ZONE}")
    await world.relay_service.update(ADMIN, ru1.id, enabled=False)
    assert await handed_out() == (f"ru2.{ZONE}", f"ru2.{ZONE}")
    world.relay_service.catalog_listeners.insert(0, _broken)
    result = await world.relay_service.update(ADMIN, ru1.id, enabled=True)
    assert result.relay.enabled, "a listener that fails never undoes the change"
    assert await handed_out() == (f"new.{ZONE}", f"new.{ZONE}")


async def _broken() -> None:
    raise RuntimeError("no")


async def test_the_probe_is_told_the_vpn_port(tmp_path: Path) -> None:
    world = await roles_world(tmp_path, xray_public_port=8443)
    try:
        ru1, _ = await _pair(world)
        await world.failover.enable(ADMIN)
        [request] = world.sim.requests(RU1, "failover-set")
        assert request.startswith(f"failover-set sni={ZONE} port=8443 fails=3 ")
        await world.status(ru1)
        assert len(world.sim.requests(RU1, "failover-set")) == 1, "the relay reports the same port: nothing to tell it"
    finally:
        await world.close()


# ── a dead internal relay ─────────────────────────────────────────────────────


async def test_the_names_of_a_dead_relay_move_and_come_back(world: Roles) -> None:
    ru1, _ = await _pair(world)
    ru2 = await world.add("ru2", RU2, "internal")
    world.cf.add(f"ru1.{ZONE}", RU1)
    await world.failover.proxy_on(ADMIN)
    await world.settle()
    moved, failed = await world.failover.move_names(await world.get(ru1), await world.get(ru2.id))
    assert (sorted(moved), failed) == ([PX, f"ru1.{ZONE}"], [])
    assert [world.cf.a(name)[0]["content"] for name in (PX, f"ru1.{ZONE}")] == [RU2, RU2]
    assert world.endpoints.socks5().host == PX, "the links stay the same"
    assert sorted(n.name for n in (await world.failover.overview(ADMIN)).names if n.moved) == sorted(moved)
    back, failed = await world.failover.return_names(ADMIN, ru1)
    assert (sorted(back), failed) == (sorted(moved), [])
    assert [world.cf.a(name)[0]["content"] for name in (PX, f"ru1.{ZONE}")] == [RU1, RU1]
    assert not any(n.moved for n in (await world.failover.overview(ADMIN)).names)


async def test_the_dns_editor_knows_whose_the_names_are(world: Roles) -> None:
    """docs/dns.md: a record the bot rewrites is changed by hand only after «это сломает …»."""
    await _pair(world)
    await world.failover.proxy_on(ADMIN)
    await world.settle()
    index = await DnsImpact(settings=world.settings, records=world.records_repo, failover=world.repo,
                            relays=world.relays_repo).index()
    assert [(o.kind, o.name) for o in index.owners[PX]] == [("relay_name", PX)]
    assert "dns_owner_relay_name" in RU


async def test_a_record_that_points_elsewhere_is_not_touched(world: Roles) -> None:
    ru1, _ = await _pair(world)
    ru2 = await world.add("ru2", RU2, "internal")
    world.cf.add(f"ru1.{ZONE}", "192.0.2.77")
    moved, failed = await world.failover.move_names(await world.get(ru1), await world.get(ru2.id))
    assert moved == [] and [name for name, _ in failed] == [f"ru1.{ZONE}"]
    assert world.cf.a(f"ru1.{ZONE}")[0]["content"] == "192.0.2.77"


async def test_a_name_follows_its_relays_new_address(world: Roles) -> None:
    ru1, _ = await _pair(world)
    await world.failover.proxy_on(ADMIN)
    await world.settle()
    await world.db.conn.execute("UPDATE relays SET ssh_host = ?, source_ips = ? WHERE id = ?", (RU2, f"{RU2}/32", ru1))
    await world.db.commit()
    assert relay_ipv4(await world.get(ru1)) == RU2
    await world.failover.keep_names()
    assert [r["content"] for r in world.cf.a(PX)] == [RU2]
    writes = len([c for c in world.cf.calls if c[0] in ("PATCH", "POST")])
    await world.failover.keep_names()
    assert len([c for c in world.cf.calls if c[0] in ("PATCH", "POST")]) == writes, "nothing to do: nothing written"


# ── legacy: only external relays ──────────────────────────────────────────────


async def test_a_legacy_topology_is_left_exactly_as_it_was(world: Roles) -> None:
    """Every switch off, no internal relay: no request to a relay, no DNS write, the same links."""
    await world.add("he1", SPARE, None)
    await world.service.prepare_origin(ADMIN, ORIGIN)
    await world.add("he2", HE2, "external", agent="14")
    await world.add("old", HE3, None, agent="9")
    world.sim.calls.clear()
    writes = len(world.cf.calls)
    for relay in await world.relays_repo.list_all():
        await world.status(relay.id)
    await world.failover.apply_all(None)
    await world.failover.keep_names()
    assert {r for _, r in world.sim.calls} == {"status"}
    assert len(world.cf.calls) == writes
    assert world.endpoints.socks5() == ProxyEndpoint(MAIN, SOCKS_PORT, via_spare=False)
    overview = await world.failover.overview(ADMIN)
    assert not overview.internal and overview.backup_host is None and overview.names == ()
