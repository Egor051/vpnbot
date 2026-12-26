"""The bot moves the DNS names itself (services/fallback_auto.py, docs/failover.md «The DNS
names»): to a spare relay when main is cut off from Russia, to the next one when that spare
dies, back to main after it worked from Russia long enough — once per event, told once, over a
restart, with Cloudflare or Telegram down. The world: tests/failover_sky.py.

ru1 stands in Russia, he2 and he3 abroad; the traffic of a client in Russia is followed too:
at most one relay on the way after ru1, and never a loop.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from failover_sky import Sky
from relay_world import HE2, HE3, RU1, SOCKS_PORT, SUB_PORT, Roles, roles_world
from test_fallback_mode import MAIN, ORIGIN, RELAY_NAME, ZONE
from test_relay import ADMIN

from i18n import t
from repositories.failover import META_RELAY_FAILOVER
from services.fallback_auto import MIN_SECONDS, RETRY_SECONDS, FallbackAutoSwitch, relay_cut, span
from services.relay_failover import FailoverSettings, failover_report, failover_state
from services.relay_health import AgentCheck, ProbeResult, agent_check_from_status

pytestmark = pytest.mark.timeout(60)
BACK = 21600
# Passes of 120 s that hold MIN_SECONDS.
LONG_ENOUGH = int(MIN_SECONDS // 120) + 1


@pytest.fixture
async def sky(tmp_path: Path) -> Any:
    world = await roles_world(tmp_path)
    await world.service.prepare_origin(ADMIN, ORIGIN)
    for name in (ZONE, RELAY_NAME):
        world.cf.add(name, MAIN)
        await world.service.add_name(ADMIN, name)
    await world.add("ru1", RU1, "internal", agent="17")
    await world.add("he2", HE2, "external", agent="17")
    await world.add("he3", HE3, "external", agent="17")
    found = Sky(world)
    await world.failover.enable(ADMIN)
    assert (world.failover.config.enabled, world.failover.config.dns) == (True, True), "one switch, both halves"
    await found.step()
    assert found.take() == [] and found.names() == {MAIN}
    yield found
    await found.auto.shutdown()
    await world.close()


def _live(sky: Sky) -> dict[str, str]:
    return {name: sky.world.sim.hosts[ip].live for name, ip in (("ru1", RU1), ("he2", HE2), ("he3", HE3))}


async def _away(sky: Sky) -> None:
    """Main was cut off, the names are at he2, that was told."""
    sky.cut = True
    await sky.step(LONG_ENOUGH)
    assert sky.names() == {HE2}
    sky.take()


# ── ready beforehand ──────────────────────────────────────────────────────────


async def test_every_external_relay_is_ready_to_be_the_spare(sky: Sky) -> None:
    for ip in (HE2, HE3):
        sim = sky.world.sim.hosts[ip]
        assert (sim.target, sim.live, sim.udp) == (ORIGIN, MAIN, [443]), "straight to main, by the origin name"
        assert (sim.tcp, sim.optional) == ([443, SUB_PORT, SOCKS_PORT], [SOCKS_PORT])
    ru1 = sky.world.sim.hosts[RU1]
    assert (ru1.target, [r["id"] for r in ru1.failover["config"]["upstreams"]]) == (ORIGIN, ["he2", "he3"])
    assert [h for h, _ in await sky.world.relay_service.jump_opens()] == [RU1], "the way to ru1 is there before main is cut off"


# ── main ──────────────────────────────────────────────────────────────────────


async def test_main_cut_from_russia_the_names_go_to_the_first_spare_and_come_back_after_a_long_quiet(sky: Sky) -> None:
    sky.cut = True
    await sky.step(LONG_ENOUGH - 1)
    assert sky.names() == {MAIN} and sky.take() == [], "not long enough"
    assert _live(sky)["ru1"] == HE2, "ru1 did not wait for the bot"
    await sky.step()
    assert sky.names() == {HE2}
    [text] = sky.take()
    assert "he2" in text and "ru1" in text and t("fb_auto_back_after", time=span(BACK)) in text
    assert _live(sky) == {"ru1": HE2, "he2": MAIN, "he3": MAIN}, "one relay on the way, and it goes straight to main"
    await sky.step(10, 600)
    assert sky.names() == {HE2} and sky.take() == [], "main is still cut off"
    sky.cut = False
    await sky.step(BACK // 600, 600)
    assert sky.names() == {HE2}, "six hours are not over yet"
    await sky.step(1, 600)
    assert sky.names() == {MAIN} and _live(sky)["ru1"] == MAIN
    [text] = sky.take()
    assert text.startswith(t("fb_auto_returned", time=span(BACK))[:20])
    assert sky.world.audit.actions().count("failover_enabled") == 1 == sky.world.audit.actions().count("failover_disabled")


async def test_a_blinking_main_starts_the_wait_anew(sky: Sky) -> None:
    await _away(sky)
    sky.cut = False
    await sky.step(30, 600)
    sky.cut = True
    await sky.step(1, 600)
    sky.cut = False
    await sky.step(30, 600)
    assert sky.names() == {HE2}, "five hours, a blink, five hours: not six in a row"
    await sky.step(8, 600)
    assert sky.names() == {MAIN}


async def test_a_blink_between_two_passes_counts_too(sky: Sky) -> None:
    """The relay's own probes, every 30 s, saw it; the bot's deep ones did not."""
    await _away(sky)
    sky.cut = False
    await sky.step(30, 600)
    sky.world.sim.hosts[RU1].main_ok_since = int(sky.now)
    await sky.step(8, 600)
    assert sky.names() == {HE2}
    await sky.step(30, 600)
    assert sky.names() == {MAIN}


@pytest.mark.parametrize("why", ["network", "silent", "old", "other_address", "gap", "by_hand"])
async def test_no_data_or_a_doubt_is_no_reason_to_return(sky: Sky, why: str) -> None:
    await _away(sky)
    ru1 = sky.world.sim.hosts[RU1]
    sky.cut = False
    if why == "network":
        ru1.net = "egress"  # its own network is broken: its word is worth nothing
    elif why == "silent":
        sky.dead.add(RU1)
    elif why == "old":
        ru1.agent = "16"  # cannot send 32 KB
    elif why == "other_address":
        ru1.ips[ORIGIN] = HE2  # what answers by the origin name is not main
    elif why == "by_hand":
        await sky.world.failover.set_number(ADMIN, "back", 0)
    if why == "gap":  # nobody looked for longer than a pass
        await sky.step(10, 3600)
    else:
        await sky.step(BACK // 600 + 4, 600)
    assert sky.names() == {HE2} and sky.take() == []


async def test_main_off_altogether_moves_nothing(sky: Sky) -> None:
    sky.main_down = True
    await sky.step(12, 600)
    assert sky.names() == {MAIN} and sky.take() == [], "every way in ends at main"
    sky.main_down = False
    await sky.step(3)
    assert sky.names() == {MAIN} and _live(sky)["ru1"] == MAIN


async def test_a_flapping_border_moves_nothing(sky: Sky) -> None:
    for _ in range(12):
        sky.cut = True
        await sky.step(2, 290)
        sky.cut = False
        await sky.step(1, 60)
    assert sky.names() == {MAIN} and sky.take() == []


# ── the spares ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("dead", [{HE2}, {HE3}, {HE2, HE3}], ids=["he2", "he3", "both"])
async def test_a_dead_spare_while_main_works_moves_nothing(sky: Sky, dead: set[str]) -> None:
    sky.dead = dead
    await sky.step(8, 600)
    assert sky.names() == {MAIN} and sky.take() == [] and _live(sky)["ru1"] == MAIN


async def test_main_cut_and_the_first_spare_dead_the_names_go_to_the_second(sky: Sky) -> None:
    sky.dead = {HE2}
    sky.cut = True
    await sky.step(LONG_ENOUGH)
    assert sky.names() == {HE3} and _live(sky)["ru1"] == HE3
    [text] = sky.take()
    assert "he3" in text


async def test_the_spare_in_use_dies_and_the_next_one_takes_over_after_the_pause(sky: Sky) -> None:
    await _away(sky)
    sky.dead = {HE2}
    await sky.step(3)
    assert sky.names() == {HE2}, "the pause since the last switch is not over"
    await sky.step(3)
    assert sky.names() == {HE3} and _live(sky)["ru1"] == HE3
    [text] = sky.take()
    assert "he2" in text and "he3" in text
    # The first one is alive again: the one that works is not left for it.
    sky.dead = set()
    await sky.step(6, 600)
    assert sky.names() == {HE3} and sky.take() == []


async def test_a_spare_russia_does_not_reach_is_dead_though_main_sees_it(sky: Sky) -> None:
    await _away(sky)
    sky.unseen = {HE2}
    await sky.step(8)
    assert sky.names() == {HE3}
    # And it is not chosen the next time either.
    assert "he3" in sky.take()[0]


async def test_both_spares_dead_the_names_stay_and_main_takes_them_as_soon_as_it_answers(sky: Sky) -> None:
    await _away(sky)
    sky.dead = {HE2, HE3}
    await sky.step(10)
    assert sky.names() == {HE2}, "there is nowhere to go"
    [text] = sky.take()
    assert text == t("fb_auto_no_spare", spare="he2")
    sky.cut = False
    await sky.step(4)
    assert sky.names() == {MAIN}, "no spare lives: main is the only way in, the long wait would be an outage"
    [text] = sky.take()
    assert text.startswith(t("fb_auto_returned_alone", time="")[:30])


async def test_the_only_spare_comes_back(sky: Sky) -> None:
    await _away(sky)
    sky.dead = {HE2, HE3}
    await sky.step(6)
    sky.take()
    sky.dead = {HE3}
    await sky.step(2)
    assert sky.names() == {HE2} and sky.take() == [t("fb_auto_spare_back", spare="he2")]


# ── what else can be down ─────────────────────────────────────────────────────


async def test_cloudflare_down_nothing_is_written_down_and_it_is_told_once(sky: Sky) -> None:
    sky.world.cf.network_down = True
    sky.cut = True
    await sky.step(LONG_ENOUGH + 12)
    assert sky.names() == {MAIN} and not await sky.world.repo.mode_on()
    [text] = sky.take()
    assert text == t("fb_auto_blocked")
    assert _live(sky)["ru1"] == HE2, "the relays in Russia do not need Cloudflare"
    sky.world.cf.network_down = False
    await sky.step(int(RETRY_SECONDS // 120) + 1)
    assert sky.names() == {HE2} and len(sky.take()) == 1


async def test_cloudflare_dies_half_way_the_bot_finishes_the_switch(sky: Sky) -> None:
    sky.world.cf.fail_writes.add(RELAY_NAME)
    sky.cut = True
    await sky.step(LONG_ENOUGH)
    assert sky.names() == {HE2, MAIN} and await sky.world.repo.switching()
    [text] = sky.take()
    assert t("fb_auto_partial", names=RELAY_NAME) in text
    sky.world.cf.fail_writes.clear()
    await sky.step(int(RETRY_SECONDS // 120) + 1)
    assert sky.names() == {HE2} and not await sky.world.repo.switching()
    assert sky.take() == [t("fb_auto_resumed", where="he2")]


async def test_a_bot_restarted_half_way_finishes_the_same_switch(sky: Sky, monkeypatch: pytest.MonkeyPatch) -> None:
    write = sky.world.service._write_name

    async def killed(name: Any, target: str, address: str) -> Any:
        if name.name == RELAY_NAME:
            raise KeyboardInterrupt  # SIGTERM between two records
        return await write(name, target, address)

    monkeypatch.setattr(sky.world.service, "_write_name", killed)
    sky.cut = True
    with pytest.raises(KeyboardInterrupt):
        await sky.step(LONG_ENOUGH)
    assert sky.names() == {HE2, MAIN}
    monkeypatch.undo()
    sky.restart()
    writes = len([c for c in sky.world.cf.calls if c[0] in ("PATCH", "POST")])
    await sky.step()
    assert sky.names() == {HE2}
    assert len([c for c in sky.world.cf.calls if c[0] in ("PATCH", "POST")]) == writes + 1, "only the one that was left"
    assert (await sky.world.service.view()).acting == (await sky.world.service.acting()).id  # type: ignore[union-attr]


async def test_telegram_down_the_names_move_and_the_message_comes_later(sky: Sky) -> None:
    sky.offline = True
    sky.cut = True
    await sky.step(LONG_ENOUGH)
    assert sky.names() == {HE2} and sky.sent == []
    sky.restart()
    await sky.step()
    sky.offline = False
    await sky.step()
    [text] = sky.take()
    assert "he2" in text
    await sky.step(3)
    assert sky.take() == []


# ── the admin ─────────────────────────────────────────────────────────────────


async def test_a_half_the_bot_is_about_to_switch_on_is_no_question(sky: Sky) -> None:
    """Not on yet, or not completely, and not by the admin's word: services/failover_start.py
    switches it on, nobody is asked about the names."""
    for off in (None, False):
        await sky.world.repo.set_setting(META_RELAY_FAILOVER, FailoverSettings(enabled=True, off=off).dump())
        await sky.world.failover.refresh()
        sky.cut = True
        await sky.step(LONG_ENOUGH + 6)
        assert sky.names() == {MAIN} and sky.sent == []


async def test_switched_off_by_the_admin_the_bot_only_suggests_once(sky: Sky) -> None:
    await sky.world.repo.set_setting(META_RELAY_FAILOVER, FailoverSettings(off=True).dump())
    await sky.world.failover.refresh()
    sky.cut = True
    await sky.step(LONG_ENOUGH + 6)
    assert sky.names() == {MAIN}, "a suggestion switches nothing"
    [(text, markup)] = sky.sent
    assert "ru1" in text and "he2" in text
    assert [b.callback_data for row in markup.inline_keyboard for b in row] == ["admin:ft:go"]


async def test_no_switch_by_itself_within_an_hour_after_the_admins_own(sky: Sky) -> None:
    await sky.world.service.enable(ADMIN)
    await sky.step()
    await sky.world.service.disable(ADMIN)
    sky.cut = True
    await sky.step(28)
    assert sky.names() == {MAIN} and sky.take() == [], "56 minutes"
    await sky.step(4)
    assert sky.names() == {HE2} and len(sky.take()) == 1


async def test_an_admin_who_was_faster_wins(sky: Sky) -> None:
    view = await sky.world.service.view()
    await sky.world.service.enable(ADMIN)
    assert await sky.auto._switch("return", "normal", view) is None, "decided on what is no longer so"
    assert sky.names() == {HE2} and sky.take() == []


async def test_a_relay_without_the_feature_says_nothing(sky: Sky) -> None:
    """Switched off: the bot looks and does not act, the relay goes back to its own upstream."""
    await sky.world.failover.disable(ADMIN)
    assert failover_state(failover_report(await sky.world.get(1))) is None
    await sky.step(LONG_ENOUGH, 600)
    assert sky.names() == {MAIN} and sky.take() == []


# ── what counts as cut ────────────────────────────────────────────────────────


def _probe(*, tcp: bool = True, rc: int | None = None, error: str | None = None) -> ProbeResult:
    """A health pass's probe as the supervisor builds it: an agent that answered is
    judged by :func:`agent_check_from_status` (exit 13/14 read "ok" there), one that
    did not answer carries its error key."""
    agent = None
    if rc is not None:
        agent = agent_check_from_status({"check": {"rc": rc, "lines": []}})
    elif error is not None:
        agent = AgentCheck(ok=False, error_key=error)
    return ProbeResult(ok=tcp and (agent is None or agent.ok), checked_at="x", host="h", tcp=tcp, agent=agent)


def test_what_counts_as_cut() -> None:
    assert relay_cut(_probe(rc=13)) and relay_cut(_probe(rc=14))
    # The TSPU case: main still reaches the agent over SSH, the hairpin fails, the
    # relay's own check says the upstream does not answer (audit Z09-001).
    assert relay_cut(_probe(tcp=False, rc=13)) and relay_cut(_probe(tcp=False, rc=14))
    assert relay_cut(_probe(tcp=False, error="relay_ssh_failed"))
    assert not relay_cut(_probe(rc=11)), "a broken table is not the TSPU"
    assert not relay_cut(_probe(tcp=False)), "a relay without an agent proves nothing"
    assert not relay_cut(None) and not relay_cut(_probe())


async def test_without_anybody_to_tell_the_automatics_still_work(sky: Sky) -> None:
    sky.auto = FallbackAutoSwitch(sky.world.service, clock=lambda: sky.now, wall=lambda: sky.now)
    sky.cut = True
    await sky.step(LONG_ENOUGH)
    assert sky.names() == {HE2}
