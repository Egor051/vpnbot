"""Schema v53 on a server where the DNS names are at a spare (docs/relay-roles.md «After the
update»): the update to it moves nobody. No record is written, a relay in Russia goes on along the
way it goes, and it comes back to main by the ordinary rules — after main worked long enough.

The state is that of a real server on v52: the mode on, he2 the hub, the automatic switch on
ru1's failover (3 failures in 180 s, a pause of an hour, back after 6), the proxies and the
second address of the subscription through ru1, he2 and he3 abroad — and ru1 forwarding to a
name that the bot itself had pointed at he2.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

import aiosqlite
import pytest
from failover_sky import Sky
from relay_world import AT, HE2, HE3, RU1, SOCKS_PORT, SUB_PORT, Roles, SimRelay, roles_world
from test_fallback_mode import MAIN, NOW, ORIGIN, RELAY_NAME, ZONE
from test_schema_upgrade_path import _materialise

from models.failover_settings import FailoverSettings
from services.relay_topology import carriers

pytestmark = pytest.mark.timeout(60)
PX = f"px.{ZONE}"
BACK = 21600
SETTINGS = {"enabled": True, "proxy": True, "backup": True, "fails": 3, "window": 180, "interval": 3600, "back": BACK,
            "order": []}


async def _v52(path: Path, *, he3_target: str = ORIGIN, mode: str = "on", auto: str = "1",
               settings: Mapping[str, Any] | None = SETTINGS, hub_enabled: int = 1) -> None:
    await _materialise(path, 52)
    async with aiosqlite.connect(path) as conn:
        for relay_id, name, ip, target, role, location in (
            (1, "ru1", RU1, ZONE, "edge", "internal"), (2, "he2", HE2, ORIGIN, "hub", "external"),
            (3, "he3", HE3, he3_target, "edge", "external"),
        ):
            await conn.execute(
                "INSERT INTO relays (id, name, label, host, source_ips, enabled, created_at, updated_at, ssh_host, ssh_port, "
                "host_key, target_host, tcp_ports, udp_ports, agent_version, agent_paired_at, role, location) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 22, 'ssh-ed25519 AAAA', ?, ?, '443', '16', ?, ?, ?)",
                (relay_id, name, name.upper(), f"{name}.{ZONE}", f"{ip}/32", hub_enabled if role == "hub" else 1, NOW, NOW,
                 ip, target, f"443,{SUB_PORT},{SOCKS_PORT}", NOW, role, location))
        at = "failover" if mode == "on" else "normal"
        for name in (ZONE, RELAY_NAME):
            await conn.execute("INSERT INTO failover_names (name, applied, applied_ipv4, applied_at, created_at) VALUES (?, ?, ?, ?, ?)",
                               (name, at, HE2 if mode == "on" else MAIN, NOW, NOW))
        await conn.execute("INSERT INTO relay_names (name, kind, home_relay_id, relay_id, ipv4, created_at) "
                           "VALUES (?, 'proxy', 1, 1, ?, ?)", (PX, RU1, NOW))
        meta = {"failover_mode": mode, "failover_mode_at": NOW, "fallback_auto_switch": auto, "sub_backup_host": f"ru1.{ZONE}"}
        if settings is not None:
            meta["relay_failover"] = json.dumps(settings)
        await conn.executemany("INSERT OR REPLACE INTO schema_meta (key, value) VALUES (?, ?)", list(meta.items()))
        await conn.commit()


async def _updated(tmp_path: Path, **state: Any) -> Roles:
    """The bot after the update: the database of v52, the records and the relays as they were."""
    await _v52(tmp_path / "vpn.db", **state)
    world = await roles_world(tmp_path)
    for name in (ZONE, RELAY_NAME):
        world.cf.add(name, HE2 if state.get("mode", "on") == "on" else MAIN)
    world.cf.add(ORIGIN, MAIN)
    world.cf.add(PX, RU1)
    for relay in await world.relays_repo.list_all():
        assert relay.agent is not None and relay.agent.target_host is not None
        sim = world.sim.hosts[relay.agent.ssh_host] = SimRelay(relay.agent.target_host, agent="16")
        sim.tcp, sim.optional = [443, SUB_PORT, SOCKS_PORT], [SOCKS_PORT]
        world.addresses[relay.host] = relay.agent.ssh_host
        sim.resolve = lambda name: next((str(r["content"]) for r in world.cf.a(name)), world.addresses.get(name))
    ru1 = world.sim.hosts[RU1]
    upstreams = [{"id": "he2", "host": f"he2.{ZONE}"}, {"id": "he3", "host": f"he3.{ZONE}"}]
    ru1.failover = {
        "enabled": True,
        "config": {"sni": ZONE, "port": 443, "fails": 3, "window": 180, "interval": 3600, "return_after": BACK, "upstreams": upstreams},
        "state": {"current": "main", "ip": HE2, "status": "ok", "at": AT, "net": "ok", "conntrack": True, "last_switch": None,
                  "upstreams": {i: {"ip": HE2, "ok": True, "at": AT, "stage": ""} for i in ("main", "he2", "he3")}},
    }
    world.cf.calls.clear()
    return world


def _writes(world: Roles) -> list[tuple[str, str]]:
    return [(method, path) for method, path, _ in world.cf.calls if method != "GET"]


def _watch(world: Roles) -> list[tuple[str, str]]:
    """(the request to ru1, where ru1's traffic goes after it) — every one from now on."""
    seen: list[tuple[str, str]] = []
    call: Callable[..., Awaitable[Any]] = world.sim.call

    async def watched(host: str, port: int, request: str, **kwargs: Any) -> Any:
        reply = await call(host, port, request, **kwargs)
        if host == RU1 and request != "status" and not request.startswith("probe"):
            seen.append((request, world.sim.hosts[RU1].live))
        return reply

    world.sim.call = watched  # type: ignore[method-assign]
    return seen


async def test_what_was_there_is_kept(tmp_path: Path) -> None:
    world = await _updated(tmp_path)
    try:
        relays = await world.relays_repo.list_all()
        assert {r.name: r.location for r in relays} == {"ru1": "internal", "he2": "external", "he3": "external"}
        view = await world.relays_repo.failover()
        assert (view.mode_on, view.acting) == (True, 2)
        assert view.settings == FailoverSettings(enabled=True, dns=True, proxy=True, backup=True, fails=3, window=180,
                                                 interval=3600, back=BACK)
        assert [r.name for r in view.settings.ranked([r for r in relays if r.external])] == ["he2", "he3"]
        assert await world.service.origin() == ORIGIN and await world.repo.sub_backup_host() == f"ru1.{ZONE}"
        assert [n.name for n in await world.relays_repo.list_names()] == [PX]
        assert await world.db.get_meta("fallback_auto_switch") is None
        assert await world.repo.switching() is False, "nothing is left to finish"
        assert world.cf.calls == []
    finally:
        await world.close()


async def test_the_former_hub_comes_first_whatever_the_order_was(tmp_path: Path) -> None:
    world = await _updated(tmp_path, settings={**SETTINGS, "order": [3]})
    try:
        assert (await world.relays_repo.failover()).settings.order == (2, 3)
        assert [r.name for r in (await world.service.overview(1)).spares] == ["he2", "he3"]
    finally:
        await world.close()


@pytest.mark.parametrize("he3_target", [ORIGIN, ZONE], ids=["he3_on_the_origin", "he3_through_he2"])
async def test_the_update_moves_nobody_and_ru1_comes_back_by_the_ordinary_rules(tmp_path: Path, he3_target: str) -> None:
    world = await _updated(tmp_path, he3_target=he3_target)
    sky = Sky(world)
    ru1, he3 = world.sim.hosts[RU1], world.sim.hosts[HE3]
    seen = _watch(world)
    try:
        # Main is still cut off; the relays' agents are not updated yet.
        sky.cut = True
        await sky.step(20)
        assert _writes(world) == [] and sky.names() == {HE2}
        assert (ru1.live, ru1.target, ru1.failover["state"]["current"]) == (HE2, ZONE, "main"), "not a word to ru1's upstream"
        assert not [r for r, _ in seen if r.startswith(("apply", "failover-return", "failover-off"))]
        assert (he3.target, he3.live) == (ORIGIN, MAIN), "a relay abroad goes straight to main"
        # The agents are updated: ru1 calls he2 by its own name, and only then gets the origin.
        for sim in world.sim.hosts.values():
            sim.agent = "17"
        seen.clear()
        await sky.step(20)
        words = [r.split()[0] for r, _ in seen]
        assert words.index("failover-pin") < words.index("apply") and ("failover-pin to=he2", HE2) in seen
        assert {live for _, live in seen} == {HE2}, "the same way after every request"
        assert (ru1.target, ru1.live, ru1.failover["state"]["current"]) == (ORIGIN, HE2, "he2")
        assert _writes(world) == [] and sky.names() == {HE2}
        relays = await world.relays_repo.list_all()
        assert carriers(relays, await world.relays_repo.failover()) == {2}, "the screen knows what goes where"
        # Main works again: everybody returns after six quiet hours, not at once.
        sky.cut = False
        await sky.step(BACK // 600 - 1, 600)
        assert (sky.names(), ru1.live) == ({HE2}, HE2) and _writes(world) == []
        await sky.step(3, 600)
        assert (sky.names(), ru1.live, ru1.failover["state"]["current"]) == ({MAIN}, MAIN, "main")
    finally:
        await sky.auto.shutdown()
        await world.close()


async def test_with_agents_nobody_updated_nothing_ever_returns_by_itself(tmp_path: Path) -> None:
    """An agent before 17 cannot be asked for 32 KB of main: no data is no reason to return."""
    world = await _updated(tmp_path)
    sky = Sky(world)
    try:
        await sky.step(3 * BACK // 600, 600)
        assert _writes(world) == [] and sky.names() == {HE2} and world.sim.hosts[RU1].live == HE2
        report = await world.service._switch("normal", None)
        assert report.complete and sky.names() == {MAIN}, "by hand it does"
    finally:
        await sky.auto.shutdown()
        await world.close()


@pytest.mark.parametrize(("state", "dns", "acting"), [
    pytest.param({"mode": "off", "auto": "1"}, True, None, id="names_at_main_auto_on"),
    pytest.param({"mode": "off", "auto": "0"}, False, None, id="names_at_main_auto_off"),
    pytest.param({"mode": "on", "auto": "0"}, True, 2, id="by_hand_at_the_hub_with_the_relays_failover"),
    pytest.param({"mode": "on", "auto": "0", "settings": None}, False, 2, id="by_hand_at_the_hub_alone"),
])
async def test_only_what_worked_by_itself_goes_on_by_itself(tmp_path: Path, state: dict[str, Any], dns: bool, acting: int | None) -> None:
    world = await _updated(tmp_path, **state)
    sky = Sky(world)
    try:
        view = await world.relays_repo.failover()
        assert (view.settings.dns, view.acting, view.mode_on) == (dns, acting, acting is not None)
        assert await world.service.origin() == ORIGIN, "the hub's upstream is every relay's from now on"
        before = sky.names()
        await sky.step(5)
        assert _writes(world) == [] and sky.names() == before
    finally:
        await sky.auto.shutdown()
        await world.close()
