"""Main, the relays and the border between them, for the tests of the failover: what is cut or
dead decides what every probe of the simulated relays (tests/relay_world.py) finds, a relay in
Russia chooses its upstream as scripts/vpn-relay-failover does, and the bot's own automatics
(services/fallback_auto.py) run on that, pass by pass, on a clock of the test's."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from relay_world import AT, Roles, SimRelay
from test_fallback_mode import MAIN, RELAY_NAME, ZONE

from services.errors import ServiceError
from services.fallback_auto import FallbackAutoSwitch
from services.relay_health import AgentCheck, ProbeResult, agent_check_from_status


class Sky:
    def __init__(self, world: Roles) -> None:
        self.world = world
        self.now = float(AT + 1000)
        # Main's address is dropped at the Russian border; main itself is off.
        self.cut = False
        self.main_down = False
        # Relays that are off, and external ones that Russia cannot reach.
        self.dead: set[str] = set()
        self.unseen: set[str] = set()
        self.offline = False
        self.sent: list[tuple[str, Any]] = []
        world.service.clock = SimpleNamespace(now=self.iso)  # type: ignore[assignment]
        self.restart()

    def restart(self) -> None:
        """The bot starts again: nothing in memory, everything in the database."""
        self.auto = FallbackAutoSwitch(
            self.world.service, notify=self._send, clock=lambda: self.now, wall=lambda: self.now)

    def iso(self) -> str:
        return datetime.fromtimestamp(self.now, UTC).isoformat()

    async def _send(self, text: str, markup: Any) -> None:
        if self.offline:
            raise RuntimeError("Telegram: Bad Gateway")
        self.sent.append((text, markup))

    def take(self) -> list[str]:
        found, self.sent = [text for text, _ in self.sent], []
        return found

    def names(self) -> set[str]:
        """Where the names of the failover set point now."""
        return {str(r["content"]) for name in (ZONE, RELAY_NAME) for r in self.world.cf.a(name)}

    def reaches(self, ip: str, address: str, *, russia: bool) -> bool:
        """The relay *ip* gets data of main's by way of *address*."""
        if self.main_down or ip in self.dead:
            return False
        if address == MAIN:
            return not (russia and self.cut)
        return address not in self.dead and not (russia and address in self.unseen)

    def _choose(self, ip: str, sim: SimRelay) -> None:
        """One probe cycle of the relay's own failover."""
        state = sim.failover["state"]
        config = sim.failover["config"]
        found = {"main": self.reaches(ip, sim.address(sim.target), russia=True)}
        found |= {r["id"]: self.reaches(ip, sim.address(r["host"]), russia=True) for r in config["upstreams"]}
        sim.main_ok_since = (sim.main_ok_since or int(self.now)) if found["main"] else None
        current = state["current"]
        if current != "main" and found["main"] and config["return_after"] and (
                self.now - (sim.main_ok_since or self.now) >= config["return_after"]):
            sim.switch("main", reason="return", at=int(self.now))
        elif not found.get(current, False):
            alive = next((name for name, ok in found.items() if ok), None)
            if alive is not None:
                sim.switch(alive, at=int(self.now))
        state["at"] = int(self.now)
        for name, ok in found.items():
            state["upstreams"][name] = {"ip": MAIN, "ok": ok, "at": int(self.now), "stage": "" if ok else "cut"}

    async def step(self, count: int = 1, seconds: int = 120) -> None:
        """*count* passes of the health loop, *seconds* apart."""
        for _ in range(count):
            self.now += seconds
            await self._pass()

    async def _pass(self) -> None:
        world, last = self.world, {}
        relays = [r for r in await world.relays_repo.list_all() if r.enabled and r.agent is not None]
        inside = {r.agent.ssh_host for r in relays if r.agent is not None and r.internal}
        world.sim.cut = inside if self.cut else set()
        for ip, sim in world.sim.hosts.items():
            sim.down = ip in self.dead
            if ip in inside and "state" in sim.failover:
                self._choose(ip, sim)
            sim.rc = 0 if self.reaches(ip, sim.live, russia=ip in inside) else 13
            origin = await world.service.origin()
            sim.bad = {} if self.reaches(ip, MAIN, russia=ip in inside) else {f"{origin}:443/{ZONE}": "cut"}
        for relay in relays:
            assert relay.agent is not None
            ip = relay.agent.ssh_host
            try:
                agent = agent_check_from_status(dict((await world.relay_service.system_status(relay.id)).payload))
            except ServiceError as exc:
                agent = AgentCheck(ok=False, error_key=exc.key)
            sim = world.sim.hosts[ip]
            tcp = ip not in world.sim.cut and self.reaches(ip, sim.live, russia=ip in inside)
            last[relay.id] = ProbeResult(ok=tcp and agent.ok, checked_at=self.iso(), host=relay.host, tcp=tcp, agent=agent)
        await world.settle()
        await self.auto.observe(relays, last)
        if self.auto._task is not None:
            await self.auto._task
