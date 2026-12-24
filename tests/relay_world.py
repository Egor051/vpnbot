"""A world with roles for the tests of docs/failover.md: the fallback mode's world
(tests/test_fallback_mode.py) with an agent per relay that ANSWERS AS THE REAL ONE does —
it keeps what `apply` / `failover-set` told it, `apply` returns no check, a dead main is
refused (scripts/vpn-relay-agent, scripts/vpn-relay-failover)."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from test_fallback_mode import MAIN, ZONE, Fallback
from test_relay import ADMIN
from test_relay_admin import _Users

from adapters.clock import ClockProvider
from models.dto import Relay, RelayAgent
from services.fallback import FallbackService
from services.proxy_endpoint import ProxyEndpoints
from services.relay_drill import RelayDrillService
from services.relay_failover import RelayFailoverService
from services.relay_ssh import AgentReply, JumpHost, RelaySshError
from utils.dns_names import covers
from config import validators

SOCKS_PORT = 31337
SUB_PORT = 2096
RU1, RU2, HE2, HE3 = "203.0.113.11", "203.0.113.12", "203.0.113.22", "203.0.113.23"
NOW = "2026-12-22T10:00:00+00:00"
AT = 1797760000


class SimRelay:
    """One relay: its .env, its failover, what its probes find."""

    def __init__(self, target: str, *, agent: str = "15") -> None:
        self.agent = agent
        self.target = target
        # What a name points at in the world's DNS; None: at main.
        self.resolve: Callable[[str], str | None] = lambda name: None
        self.tcp: list[int] = [443]
        self.udp: list[int] = [443]
        self.optional: list[int] = []
        self.failover: dict[str, Any] = {"enabled": False}
        self.net = "ok"
        self.down = False
        # apply answers an error (the new forward did not work, rolled back).
        self.apply_error = ""
        # TCP ports of the upstream that do not answer the relay's own check, and its exit code.
        self.closed: set[int] = set()
        self.rc = 0
        # The upstream it uses is this relay: a port that one does not forward is closed.
        self.closed_through: SimRelay | None = None
        # target → the stage that fails; a target that is not here answers.
        self.bad: dict[str, str] = {}
        self.ips: dict[str, str] = {}
        self.main_dead = ""
        # Since when its own probes find main good (agent 17 reports it).
        self.main_ok_since: int | None = None
        # A drill: the spare stops answering at this moment; its traffic does not get to main;
        # the relay's own timer does not bring it back.
        self.spare_dies: float | None = None
        self.cut_through: set[str] = set()
        self.stuck = False

    def address(self, name: str) -> str:
        return self.resolve(name) or MAIN

    @property
    def live(self) -> str:
        """Where its traffic goes: the upstream it uses, by the address."""
        state = self.failover.get("state")
        if state is None or state["current"] == "main":
            return self.address(self.target)
        return self.address(next(r["host"] for r in self.failover["config"]["upstreams"] if r["id"] == state["current"]))

    def facts(self, *, with_check: bool) -> dict[str, Any]:
        found: dict[str, Any] = {
            "ok": True, "agent": self.agent, "live_target": self.live, "resolved": [self.live], "target_host": self.target,
            "tcp": list(self.tcp), "udp": list(self.udp), "net": {"result": self.net},
        }
        if int(self.agent) >= 15:
            found |= {"optional_tcp": list(self.optional), "failover": self.failover}
        if int(self.agent) >= 17 and "state" in self.failover:
            self.failover["state"]["main_ok_since"] = self.main_ok_since
        if with_check:
            closed = self.closed | (set(self.tcp) - set(self.closed_through.tcp) if self.closed_through else set())
            lines = [
                f"vpn-relay-apply: {'WARN' if p in self.optional else 'FAIL'}: TCP connect {self.live}:{p}" if p in closed
                else f"vpn-relay-apply: ok: TCP connect {self.live}:{p}" for p in self.tcp
            ]
            found["check"] = {"rc": self.rc, "lines": [*lines, "vpn-relay-apply: check OK"]}
        return found

    def answer(self, request: str) -> AgentReply:
        cmd, *raw = request.split()
        args = dict(part.partition("=")[::2] for part in raw)
        if cmd == "status":
            return AgentReply(0, self.facts(with_check=True))
        if cmd == "apply":
            if self.apply_error:
                return AgentReply(4, {"ok": False, "error": self.apply_error})
            optional = _ports(args.get("opt", "none"))
            if dead := sorted(self.closed & set(_ports(args["tcp"])) - set(optional)):
                return AgentReply(4, {"ok": False, "error": f"the new forward did not work (TCP connect {dead}), rolled back"})
            self.target = args["target"]
            self.tcp, self.udp = _ports(args["tcp"]), _ports(args["udp"])
            self.optional = _ports(args["opt"]) if args.get("opt", "none") != "none" else (
                [p for p in self.optional if p in self.tcp] if "opt" not in args else [])
            return AgentReply(0, self.facts(with_check=False))
        if int(self.agent) < 15:
            return AgentReply(3, {"ok": False, "error": f"unknown command {cmd!r}"})
        if cmd == "failover-set":
            rows = [dict(zip(("id", "host"), item.split("@"), strict=True)) for item in args.get("via", "").split(",") if item]
            if len({"main", *(r["id"] for r in rows)}) != len(rows) + 1:
                return AgentReply(3, {"ok": False, "error": "an upstream's id is not a relay name of its own"})
            kept = self.failover.get("state")
            self.failover = {
                "enabled": True,
                "config": {"sni": args["sni"], "port": int(args.get("port", 443)), "fails": int(args["fails"]), "window": int(args["window"]),
                           "interval": int(args["interval"]), "return_after": int(args["back"]), "upstreams": rows},
                "state": {"current": "main", "ip": MAIN, "status": "ok", "at": AT, "net": "ok", "conntrack": True,
                          "upstreams": {name: {"ip": MAIN, "ok": True, "at": AT, "stage": ""}
                                        for name in ("main", *(r["id"] for r in rows))}, "last_switch": None},
            }
            if kept is not None and kept["current"] in self.failover["state"]["upstreams"]:
                self.failover["state"] |= {key: kept[key] for key in ("current", "status", "at", "last_switch")}
            return AgentReply(0, {"ok": True, "failover": self.failover})
        if cmd == "failover-off":
            self.failover = {"enabled": False}
            return AgentReply(0, {"ok": True, "failover": self.failover})
        if cmd in ("jump", "jump-off"):
            return AgentReply(0, {"ok": True})
        if cmd == "failover-pin" and int(self.agent) >= 17:
            state = self.failover["state"]
            if state["current"] != "main" or self.live != self.address(next(
                    r["host"] for r in self.failover["config"]["upstreams"] if r["id"] == args["to"])):
                return AgentReply(4, {"ok": False, "reason": "elsewhere", "error": "the relay forwards elsewhere"})
            state["current"] = args["to"]
            return AgentReply(0, {"ok": True, "failover": self.failover})
        if cmd == "failover-drill" and int(self.agent) >= 18:
            state, to = self.failover["state"], args["to"]
            for dead, reason in ((self.main_dead, "main_dead"), (self.bad.get(to, ""), "backup_dead")):
                if dead:
                    return AgentReply(4, {"ok": False, "error": "timed out", "refused": reason, "stage": dead, "failover": self.failover})
            self.switch(to, auto=False, reason="drill", at=self.now)
            state["drill"] = {"to": to, "at": self.now, "until": self.now + int(args["seconds"]), "ended": None, "why": "",
                              "passes": 0, "ms": 90, "udp": True, "stage": "", "error": ""}
            return AgentReply(0, {"ok": True, "failover": self.failover})
        if cmd == "failover-return":
            if self.main_dead:
                return AgentReply(3, {"ok": False, "error": "main is dead", "refused": "main_dead", "stage": self.main_dead,
                                      "failover": self.failover})
            self.switch("main", auto=False, reason="return", at=AT + 900)
            if (drill := self.failover["state"].get("drill")) and drill["ended"] is None:
                drill |= {"ended": self.now, "why": "stopped"}
            return AgentReply(0, {"ok": True, "failover": self.failover})
        if cmd == "probe":
            if args.get("deep") == "1" and int(self.agent) < 17:
                return AgentReply(3, {"ok": False, "error": "unknown argument"})
            rows = {}
            for target in args["targets"].split(","):
                assert re.fullmatch(r"[A-Za-z0-9.-]+:\d+/[a-z0-9.-]+", target), target
                host = target.split(":")[0]
                rows[target] = {"ok": target not in self.bad, "stage": self.bad.get(target, ""), "error": "",
                                "ip": self.ips.get(host) or self.resolve(host) or host}
            return AgentReply(0, {"ok": True, "probe": {"net": self.net, "targets": rows}})
        return AgentReply(4, {"ok": False, "error": f"unexpected {cmd}"})

    # The relay's clock, moved by the tests (DrillTimer).
    now = AT

    def tick(self, now: int) -> None:
        """One pass of the relay's own timer over a running drill (scripts/vpn-relay-failover)."""
        self.now = now
        drill = (self.failover.get("state") or {}).get("drill")
        if not drill or drill["ended"] is not None or self.stuck:
            return
        dead = self.spare_dies is not None and now >= self.spare_dies
        if dead:
            drill["stage"] = "cut"
        if not dead and now < drill["until"]:
            return
        if not self.main_dead:
            self.switch("main", auto=False, reason="drill", at=now)
            drill |= {"ended": now, "why": "backup" if dead else "time"}
        elif now >= drill["until"] + 300:
            drill |= {"ended": now, "why": "main_dead"}

    def switch(self, to: str, *, auto: bool = True, reason: str = "dead", stage: str = "cut", at: int = AT + 60) -> None:
        """The relay switched — its report from then on."""
        state = self.failover["state"]
        before, state["current"], state["status"] = state["current"], to, "ok"
        if auto and to != "main":
            state["upstreams"]["main"] = {"ip": MAIN, "ok": False, "at": at, "stage": stage}
        state["last_switch"] = {"at": at, "from": before, "to": to, "reason": reason, "auto": auto,
                                "stage": stage if to != "main" else "", "error": ""}


def _ports(raw: str) -> list[int]:
    return [] if raw == "none" else [int(p) for p in raw.split(",")]


class SimClient:
    """THE ssh client: an agent per address."""

    def __init__(self) -> None:
        self.hosts: dict[str, SimRelay] = {}
        self.calls: list[tuple[str, str]] = []
        # Addresses main itself cannot reach; through an external relay they answer.
        self.cut: set[str] = set()

    async def call(self, host: str, port: int, request: str, *, alias: str, host_key: str | None,
                   timeout: float = 60.0, sensitive: Any = (), stdin: str | None = None, via: Any = None, **_: Any) -> AgentReply:
        self.calls.append((host, request))
        sim = self.hosts[host]
        if via is not None and self.hosts[via.host].down:
            raise RelaySshError(f"{via.host}: timed out", key="relay_ssh_failed")
        if sim.down or (host in self.cut and via is None):
            raise RelaySshError(f"{host}: timed out", key="relay_ssh_timeout")
        return sim.answer(request)

    def requests(self, host: str, word: str = "") -> list[str]:
        return [r for h, r in self.calls if h == host and r.startswith(word) and not (word == "" and r == "status")]


class CertNames:
    """services/cert_coverage.CertCoverage over names a test sets: ``san`` is what the certificate
    holds, None — it cannot be read (``names``: the last ones known, as the real one keeps them)."""

    def __init__(self, san: list[str] | None) -> None:
        self.san = san
        self.names: tuple[str, ...] | None = None

    def covers(self, host: str) -> bool | None:
        return None if self.names is None else covers(self.names, host)

    async def refresh(self) -> bool:
        before = self.names
        if self.san is not None:
            self.names = tuple(self.san)
        return self.names != before


class Roles(Fallback):
    """:class:`Fallback` + the roles' service and the simulated agents."""

    async def start(self, **settings: Any) -> Roles:
        values: dict[str, Any] = dict(socks5_enabled=True, socks5_host=MAIN, socks5_port=SOCKS_PORT, xray_public_port=443,
                                      xray_sni=ZONE)
        values.update(settings)
        await super().start(**values)
        self.sim = SimClient()
        # The relays' own names, which nobody wrote to the fake Cloudflare.
        self.addresses: dict[str, str] = {}
        self.relay_service.client = self.sim  # type: ignore[assignment]

        async def jump(host: Relay, extra: tuple[str, int] | None = None, *, force: bool = False) -> JumpHost:
            assert host.agent is not None  # its jump line itself: tests/test_relay_jump.py
            return JumpHost(host=host.agent.ssh_host, port=22, alias=host.name, host_key="k", opens=frozenset({extra} if extra else ()))

        self.relay_service._jump_to = jump  # type: ignore[method-assign]
        self.endpoints = ProxyEndpoints(self.settings)
        old = self.service
        self.service = FallbackService(
            repo=self.repo, relays_repo=self.relays_repo, relays=self.relay_service, users=_Users(),  # type: ignore[arg-type]
            audit=self.audit, clock=ClockProvider(), settings=self.settings, token_file=self.token_file,  # type: ignore[arg-type]
            dns_service=self.dns_service, doh=old._doh, sleep=old._sleep, monotonic=old._monotonic,
            verify_timeout=20.0, verify_interval=5.0, endpoints=self.endpoints,
        )
        self.mono = [1000.0]
        self.coverage = CertNames([ZONE, f"*.{ZONE}"])
        self.failover = RelayFailoverService(
            relays_repo=self.relays_repo, relays=self.relay_service, fallback=self.service, dns=self.dns_service,
            users=_Users(), audit=self.audit, clock=ClockProvider(), settings=self.settings,  # type: ignore[arg-type]
            coverage=self.coverage,  # type: ignore[arg-type]
            country=lambda ip: {RU1: "RU", HE2: "DE"}.get(ip), monotonic=lambda: self.mono[0],
        )
        self.relay_service.status_listeners.append(self.failover.relay_status)
        self.relay_service.catalog_listeners.append(self.failover.refresh)
        await self.failover.refresh()
        return self

    async def add(self, name: str, ip: str, location: str | None, *, host: str | None = None, agent: str = "15",
                  ssh_port: int = 22, enabled: bool = True, in_subscriptions: bool = True) -> Relay:
        """A paired relay with its simulated agent, its first status kept."""
        relay = await self.relays_repo.create(
            name=name, label=name.upper(), host=host or f"{name}.{ZONE}",
            source_ips=validators.parse_ipv4_networks("s", f"{ip}/32"), now=NOW, enabled=enabled,
            in_subscriptions=in_subscriptions,
            agent=RelayAgent(ssh_host=ip, ssh_port=ssh_port, host_key="ssh-ed25519 AAAA", target_host=ZONE,
                             tcp_ports=(443,), udp_ports=(443,), agent_version=agent, paired_at=NOW),
        )
        if location is not None:
            await self.relays_repo.set_location(relay.id, location, now=NOW, updated_by=ADMIN)
        self.sim.hosts[ip] = SimRelay(ZONE, agent=agent)
        self.addresses[relay.host] = ip
        self.sim.hosts[ip].resolve = lambda name: next((str(r["content"]) for r in self.cf.a(name)), self.addresses.get(name))
        await self.relay_service.refresh_catalog()
        await self.status(relay.id)
        return await self.get(relay.id)

    async def status(self, relay_id: int) -> Mapping[str, Any]:
        """One poll of the health loop, and the background sync it may start."""
        payload = (await self.relay_service.system_status(relay_id)).payload
        await self.settle()
        return payload

    async def settle(self) -> None:
        task = self.failover._sync_task
        if task is not None:
            await task

    async def get(self, relay_id: int) -> Relay:
        relay = await self.relays_repo.get_by_id(relay_id)
        assert relay is not None
        return relay

    async def close(self) -> None:
        await self.failover.shutdown()
        await super().close()


class DrillTimer:
    """Time for services/relay_drill.py: a wait costs nothing, and the relays' own timers come
    meanwhile. *at*: what happens on the way, by the second."""

    def __init__(self, world: Roles, at: Mapping[int, Callable[[], object]] | None = None) -> None:
        self.world, self.at, self.t = world, dict(at or {}), 0.0

    def now(self) -> float:
        return self.t

    def clock(self) -> float:
        return AT + self.t

    async def wait(self, event: asyncio.Event, timeout: float) -> bool:
        self.t += timeout
        for second in [s for s in self.at if s <= self.t]:
            self.at.pop(second)()
        for sim in self.world.sim.hosts.values():
            sim.tick(int(self.clock()))
        await asyncio.sleep(0)
        return event.is_set()


def drills(world: Roles, timer: DrillTimer | None = None) -> RelayDrillService:
    """The drill's service; its TLS check of a relay's traffic is answered by the simulated relays."""

    async def passes(address: str, port: int, sni: str) -> bool:
        sim = world.sim.hosts[address]
        state = sim.failover.get("state") or {"current": "main"}
        return not sim.down and address not in world.sim.cut and (
            not sim.main_dead if state["current"] == "main" else state["current"] not in sim.cut_through)

    return RelayDrillService(relays=world.relay_service, fallback=world.service, users=_Users(),  # type: ignore[arg-type]
                             store=world.db, settings=world.settings, clock=(timer or DrillTimer(world)).clock, probe=passes)


async def roles_world(tmp_path: Path, **settings: Any) -> Roles:
    return await Roles(tmp_path).start(**settings)
