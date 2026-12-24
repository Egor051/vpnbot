"""Who forwards where (services/relay_topology.py, docs/relay-roles.md «Who forwards where»):
an external relay straight to main by the origin, a relay in Russia to main or through one
external relay — checked before every change of an upstream, whoever asks for it.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from relay_world import HE2, HE3, RU1, RU2, Roles, roles_world
from test_fallback_mode import MAIN, ORIGIN, ZONE
from test_relay import ADMIN

from models.dto import Relay
from models.failover_settings import FailoverView
from services.errors import ServiceError
from services.relay_topology import carriers, path_of, refusal
from services.service_text import error_said, say

pytestmark = pytest.mark.timeout(60)


@pytest.fixture
async def world(tmp_path: Path) -> Any:
    found = await roles_world(tmp_path)
    await found.service.prepare_origin(ADMIN, ORIGIN)
    found.cf.add(ZONE, MAIN)
    await found.service.add_name(ADMIN, ZONE)
    for name, ip, location in (("ru1", RU1, "internal"), ("ru2", RU2, "internal"), ("he2", HE2, "external"), ("he3", HE3, "external")):
        await found.add(name, ip, location, agent="17")
    yield found
    await found.close()


async def _relays(world: Roles) -> dict[str, Relay]:
    return {r.name: r for r in await world.relays_repo.list_all()}


@pytest.mark.parametrize(("who", "target", "key"), [
    ("he2", ORIGIN, None), ("ru1", ORIGIN, None), ("he2", MAIN, None),
    ("he2", f"HE2.{ZONE}.", "topo_self"), ("ru1", RU1, "topo_self"),
    ("he2", ZONE, "topo_moved_name"), ("ru1", ZONE, None),
    ("he2", f"he3.{ZONE}", "topo_external_to_relay"), ("he2", HE3, "topo_external_to_relay"), ("he2", RU1, "topo_external_to_relay"),
    ("ru1", f"ru2.{ZONE}", "topo_not_external"), ("ru1", RU2, "topo_not_external"), ("ru1", f"he2.{ZONE}", None),
], ids=lambda value: str(value))
async def test_what_a_relay_may_forward_to(world: Roles, who: str, target: str, key: str | None) -> None:
    relays = await _relays(world)
    found = refusal(relays[who], target, relays=list(relays.values()), moved={ZONE})
    assert (found.key if found is not None else None) == key


async def test_a_change_by_hand_is_checked_before_the_relay_hears_of_it(world: Roles) -> None:
    relays = await _relays(world)
    await world.relay_service.change_forward(ADMIN, relays["he2"].id, target_host=ORIGIN, tcp="443", udp="443")
    assert world.sim.hosts[HE2].target == ORIGIN
    world.sim.calls.clear()
    for who, target, key in (("he2", ZONE, "topo_moved_name"), ("he3", f"he2.{ZONE}", "topo_external_to_relay"),
                             ("ru1", f"ru2.{ZONE}", "topo_not_external")):
        with pytest.raises(ServiceError) as refused:
            await world.relay_service.change_forward(ADMIN, relays[who].id, target_host=target, tcp="443", udp="443")
        assert refused.value.key == key
        text = say(error_said(refused.value))
        assert target in text and "topo_" not in text
    assert world.sim.calls == [], "refused before a word to the agent"


async def test_a_name_nobody_knows_is_judged_by_its_address(world: Roles) -> None:
    relays = await _relays(world)
    world.sim.calls.clear()
    for who, address, key in (("he2", HE3, "topo_external_to_relay"), ("he2", HE2, "topo_self"), ("ru1", RU2, "topo_not_external")):
        rid = world.cf.add("other.example.net", address)
        with pytest.raises(ServiceError) as refused:
            await world.relay_service.change_forward(ADMIN, relays[who].id, target_host="other.example.net", tcp="443", udp="443")
        assert refused.value.key == key
        world.cf.records.pop(rid)
    assert world.sim.calls == []
    # No resolver answers: the relay's own check decides, as before.
    await world.relay_service.change_forward(ADMIN, relays["ru1"].id, target_host="other.example.net", tcp="443", udp="443")


async def test_an_external_relay_the_bot_moved_to_the_origin_ends_on_main_or_goes_back(world: Roles) -> None:
    """The relay's own resolver may know another address: what it says after the change decides."""
    sim, resolve = world.sim.hosts[HE2], world.sim.hosts[HE2].resolve
    sim.resolve = lambda name: HE3 if name == ORIGIN else resolve(name)
    outcomes = {o.relay: o for o in await world.failover.enable(ADMIN)}
    assert outcomes["he2"].error is not None and outcomes["he2"].error.key == "rf_err_relay_not_on_main" and outcomes["he3"].ok
    assert (sim.target, sim.live) == (ZONE, MAIN), "back to the upstream that ends on main"
    assert world.sim.hosts[HE3].target == ORIGIN


async def test_the_way_is_told_by_the_address_and_not_by_the_name(world: Roles) -> None:
    relays = list((await _relays(world)).values())
    ru1 = next(r for r in relays if r.name == "ru1")
    assert path_of(ru1, relays=relays, main_ipv4=MAIN).to_main
    # The name ru1 forwards to was pointed at he2: «main» by the name, he2 by the address.
    world.cf.a(ZONE)[0]["content"] = HE2
    await world.status(ru1.id)
    relays = list((await _relays(world)).values())
    ru1 = next(r for r in relays if r.name == "ru1")
    path = path_of(ru1, relays=relays, main_ipv4=MAIN)
    assert not path.to_main and path.known and path.via is not None and path.via.name == "he2"
    he2 = next(r for r in relays if r.name == "he2")
    assert carriers(relays, FailoverView()) == {he2.id} == await world.relay_service.carrying_relays()
    assert carriers(relays, FailoverView(mode_on=True, acting=99)) == {he2.id, 99}


async def test_an_address_nobody_knows_and_a_relay_that_said_nothing(world: Roles) -> None:
    relays = list((await _relays(world)).values())
    ru1 = next(r for r in relays if r.name == "ru1")
    assert ru1.agent is not None
    odd = replace(ru1, agent=replace(ru1.agent, last_status={"live_target": "192.0.2.200"}))
    assert not path_of(odd, relays=relays, main_ipv4=MAIN).known
    for status in (None, {}, {"live_target": 5}, {"live_target": ""}):
        path = path_of(replace(ru1, agent=replace(ru1.agent, last_status=status)), relays=relays, main_ipv4=MAIN)
        assert path.address is None and not path.known
