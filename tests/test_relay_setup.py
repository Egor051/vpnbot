"""services/relay_setup.py: the bot installs a relay itself (docs/relay.md «The bot installs a relay»).

The real RelayService on a real database (tests/test_relay_jump.py's world: he1 abroad, ru1, ru2) and
a simulated new server behind the ssh client: what its authorized_keys gives the bot's key, its root
password, its installation. The password is looked for in everything that is written down.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from test_relay import ADMIN
from test_relay_admin import MODERATOR
from test_relay_agents import HOST_KEY
from test_relay_jump import HUB_IP, World, _jump_requests, world

from services import relay_setup as rs
from services.errors import AccessDenied, InvalidOperation, ServiceError
from services.relay_access import DIRECT, GONE, THROUGH, AccessReport, Look
from services.relay_operator_keys import parse_operator_key
from services.relay_setup import RelaySetup, Setup, SetupError
from services.relay_setup_ssh import HostKey, SetupReply
from services.relay_ssh import AgentReply, JumpHost, RelaySshError
from services.relays import RelayAgentError
from services.tracked_ops import TrackedOps

__all__ = ["world"]   # a fixture

NEW = "203.0.113.70"
HOST = "new.example.net"
TARGET = "vpn.example.com"
PASSWORD = "Hoster-s3cret-Pa55"
OWNER = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8g me@laptop"
AT = (ADMIN, 50)
SHELL, SETUP, AGENT = "shell", "setup", "agent"


def _error(key: str) -> RelaySshError:
    return RelaySshError(key, key=key, params={"target": f"{NEW}:22", "source": ""})


class Server:
    """The new server: who gets in, and what its installation says."""

    def __init__(self) -> None:
        self.password: str | None = PASSWORD
        self.expired = False
        self.line: str | None = None   # what the bot's key opens
        self.problems: list[dict[str, Any]] = []
        self.now: int | None = None
        # What the installation answers after its start, one by one.
        self.runs: list[dict[str, Any] | ServiceError] = [{"state": "running", "step": "packages"}, {"state": "ok"}]
        self.state: dict[str, Any] = {"state": "none"}
        self.calls: list[tuple[str, str | None]] = []   # (what, through which relay)
        self.codes: list[str] = []
        self.requests: list[Mapping[str, Any]] = []
        self.dies_at: str | None = None
        self.loses: str | None = None   # of `prepare`, with the connection: the "request" or the "answer"
        self.renews: str | None = "Fresh-passw0rd-of-the-bot"
        self.ufw_returns = True
        self.ufw_goes = True

    def _call(self, what: str, via: JumpHost | None, host_key: str | None = HOST_KEY) -> None:
        self.calls.append((what, via.host if via is not None else None))
        assert host_key == HOST_KEY
        if self.dies_at == what:
            self.dies_at = None
            raise asyncio.CancelledError

    async def host_key(self, host: str, port: int, *, alias: str, via: JumpHost | None = None) -> HostKey:
        self._call("host_key", via)
        return HostKey(HOST_KEY, frozenset({"publickey", *(["password"] if self.password else [])}))

    async def login(self, host: str, port: int, action: str, data: Mapping[str, Any], *, alias: str, host_key: str, password: str | None,
                    via: JumpHost | None = None, timeout: float = 120.0) -> SetupReply:
        self._call(action, via, host_key)
        if password is None:
            if self.line is None:
                raise _error("relay_ssh_key_refused")
            if self.line == AGENT:
                return SetupReply(False, {"ok": False, "agent": "24", "error": "refused"})
            if self.line == SETUP:
                return SetupReply(False, {"ok": False, "code": "refused", "error": "this key only installs a relay"})
            if self.expired:
                raise _error("relay_ssh_password_expired")
        elif self.password is None:
            raise _error("relay_ssh_password_disabled")
        elif password != self.password:
            raise _error("relay_ssh_bad_password")
        elif self.expired:
            raise _error("relay_ssh_password_expired")
        self.requests.append(data)
        if action == "prepare":
            if self.loses != "request":
                self.line = SETUP
            if not self.ufw_goes:
                return SetupReply(False, {"ok": False, "code": "ufw_back", "error": "ufw --force enable: exit 1"})
            if self.loses:
                self.loses = None
                raise _error("relay_ssh_dropped")
            return SetupReply(True, {"ok": True})
        return SetupReply(True, {"ok": True, "problems": self.problems, "facts": {"now": self.now}})

    async def request(self, host: str, port: int, request: str, *, alias: str, host_key: str, via: JumpHost | None = None,
                      stdin: str | None = None, sensitive: Any = ()) -> SetupReply:
        self._call(request, via, host_key)
        if self.line not in (SETUP, AGENT):
            raise _error("relay_ssh_key_refused" if self.line is None else "rsetup_err_answer")
        if request == "setup-start":
            assert stdin is not None and stdin.strip() in sensitive
            self.codes.append(stdin.strip())
            self.state = {"state": "running", "step": "apt"}
            return SetupReply(True, {"ok": True, **self.state})
        if request == "setup-status":
            if self.state["state"] == "running" and self.runs:
                turn = self.runs.pop(0)
                if isinstance(turn, ServiceError):
                    raise turn
                self.state = turn
            if self.state["state"] == "ok":
                self.line = AGENT
            return SetupReply(True, {"ok": True, **self.state, **({"agent": "24"} if self.line == AGENT else {})})
        if request == "setup-clean" and not self.ufw_returns:
            return SetupReply(False, {"ok": False, "code": "ufw_back", "error": "ufw --force enable: exit 1"})
        if request.startswith("setup-clean"):
            self.line = None
            return SetupReply(True, {"ok": True, **({} if self.ufw_returns else {"ufw": "off"})})
        return SetupReply(True, {"ok": True, "log": "the end of the log"})

    async def opens_shell(self, host: str, port: int, *, alias: str, host_key: str, via: JumpHost | None = None) -> bool:
        self._call("shell", via, host_key)
        return self.line == SHELL

    async def renew_password(self, host: str, port: int, *, alias: str, host_key: str, password: str | None,
                             via: JumpHost | None = None) -> str | None:
        self._call("renew", via, host_key)
        if self.renews is not None:
            self.password, self.expired = self.renews, False
        return self.renews

    def did(self, what: str) -> int:
        return sum(1 for name, _ in self.calls if name == what)


class Quick:
    """A clock that jumps over every wait."""

    def __init__(self) -> None:
        self.t = 1000.0

    def now(self) -> float:
        return self.t

    async def wait(self, event: asyncio.Event, timeout: float) -> bool:
        self.t += timeout
        await asyncio.sleep(0)
        return event.is_set()


class Dns:
    def __init__(self) -> None:
        self.wrote: list[tuple[str, str, set[str] | None]] = []

    async def zone(self, name: str) -> object:
        return object()

    async def upsert_a(self, actor: int | None, name: str, ipv4: str, *, purpose: str, allowed: set[str] | None = None) -> object:
        self.wrote.append((name, ipv4, allowed))
        return object()


class Bench:
    def __init__(self, world: World) -> None:
        self.world, self.server, self.timer, self.dns = world, Server(), Quick(), Dns()
        self.way: int | None = 0
        self.shown: list[Setup] = []
        self.handed: list[str] = []
        self.hardened: list[int] = []
        self.harden_fails: ServiceError | None = None
        world.client.answer("hello", AgentReply(0, {"ok": True, "cmd": "hello", "protocol": 1, "agent": "24", "target_host": TARGET, "tcp": [443],
                                                    "udp": [443], "egress": {"src": NEW, "dev": "eth0"}, "live_target": "192.0.2.10"}))
        world.client.answer("status", AgentReply(0, {"ok": True, "cmd": "status", "agent": "24", "check": {"rc": 0, "lines": []}}))
        self.checks: list[bool | None] = [True, True]

        async def tcp(host: str, port: int, sni: str) -> bool:
            return bool(self.checks[0])

        async def udp(host: str, port: int) -> bool | None:
            return self.checks[1]

        async def harden(actor: int, relay: int, progress: Callable[[str, str], Awaitable[None]]) -> None:
            await progress("filter_on", "run")
            if self.harden_fails is not None:
                raise self.harden_fails
            self.hardened.append(relay)

        world.service._tcp_probe, world.service._udp_probe, world.service.harden = tcp, udp, harden  # type: ignore[method-assign, assignment]
        self.boot()

    def boot(self) -> RelaySetup:
        """A bot that has just started: only the database is left of the one before."""
        async def russian(_: int) -> str:
            return "ru"

        async def locate(actor: int, relay: int, location: str) -> None:
            await self.world.repo.set_location(relay, location, now="now", updated_by=actor)

        async def show(setup: Setup, now: bool) -> int | None:
            self.shown.append(replace(setup, done=list(setup.done)))
            return None

        async def hand_over(setup: Setup, password: str) -> None:
            self.handed.append(password)

        self.tracked = TrackedOps(self.world.db)
        self.setup = RelaySetup(store=self.world.db, users=self.world.service.users, relays=self.world.service, access=self,  # type: ignore[arg-type]
                                ssh=self.server, tracked=self.tracked, audit=self.world.audit, timer=self.timer,  # type: ignore[arg-type]
                                locate=locate, dns=self.dns, language=russian)
        self.setup.screen, self.setup.hand_over = show, hand_over
        return self.setup

    async def who_reaches(self, actor: int, host: str, port: int, **_: object) -> AccessReport:
        if self.way is None:
            return AccessReport(host, port, GONE)
        hop = Look(self.world.hub.id, "he1", "ok", 10, hop=True) if self.way else None
        return AccessReport(host, port, THROUGH if self.way else DIRECT, ip=NEW, hop=hop)

    async def ready(self, way: str = rs.PASSWORD, *, password: str = PASSWORD) -> Setup:
        """Up to the plan."""
        setup = await self.setup.begin(ADMIN, name="new1", host=HOST, target=TARGET, location="external", way=way)
        await self.setup.address(ADMIN, setup.id, NEW)
        if setup.stage == rs.OPERATOR:
            await self.setup.operator_key(ADMIN, setup.id, parse_operator_key(OWNER))
        await self.setup.look(ADMIN, setup.id)
        await self.setup.trust(ADMIN, setup.id, setup.tag)
        if setup.stage == rs.SECRET:
            await self.setup.password(ADMIN, setup.id, password, AT, go=True)
        return setup

    async def over(self) -> Setup:
        """The run ends: a report, a stop, or a killed bot."""
        async with asyncio.timeout(30):
            while self.tracked._tasks:
                await asyncio.gather(*self.tracked._tasks, return_exceptions=True)
        setup = await self.setup.setup()
        assert setup is not None
        return setup

    async def plan_tag(self, setup: Setup) -> str:
        return setup.plan_tag([k.line for k in await self.setup.plan_keys(ADMIN)])

    async def go(self, setup: Setup) -> None:
        """«✅ Установить» of the plan as it is now."""
        await self.setup.start(ADMIN, setup.id, AT, await self.plan_tag(setup))

    async def installed(self, way: str = rs.PASSWORD) -> Setup:
        setup = await self.ready(way)
        await self.go(setup)
        return await self.over()

    async def on(self, **kw: Any) -> Setup:
        setup = await self.setup.setup()
        assert setup is not None
        await self.setup.go_on(ADMIN, setup.id, AT, **kw)
        return await self.over()


@pytest.fixture
def bench(world: World) -> Bench:
    return Bench(world)


# ── the whole way ────────────────────────────────────────────────────────────
@pytest.mark.parametrize("way", rs.WAYS)
async def test_a_server_becomes_a_relay(bench: Bench, way: str) -> None:
    if way == rs.KEY:
        bench.server.password, bench.server.line = None, SHELL   # the hoster put the bot's key there
    setup = await bench.installed(way)
    assert (setup.stage, setup.failed, setup.done) == (rs.DONE, {}, list(rs.STEPS)), setup
    relay = await bench.world.repo.get_by_id(setup.relay_id or 0)
    assert relay is not None and relay.agent is not None
    assert (relay.name, relay.host, relay.location, relay.agent.ssh_host, relay.agent.host_key) == ("new1", HOST, "external", NEW, HOST_KEY)
    assert not relay.via_hub and bench.hardened == [relay.id]
    # The key's full shell is gone, on the way by key too, and the login by password with it.
    assert setup.shell is False and bench.server.line == AGENT
    assert ("sshd-keyonly" in [c["request"] for c in bench.world.client.calls])
    # The code went on stdin, the token too: in no request.
    code, = bench.server.codes
    hello = next(c for c in bench.world.client.calls if c["request"].startswith("hello"))
    assert hello["request"] == "hello" and hello["stdin"]
    # It is not in the subscriptions: a button of the report.
    assert not getattr(relay, "in_subscriptions", False)
    assert code not in json.dumps([dict(row, entity_type=None) for row in bench.world.audit.rows], default=str)


async def test_the_owners_key_is_asked_for_once_and_goes_to_the_new_relay(bench: Bench) -> None:
    setup = await bench.installed()
    assert setup.stage == rs.DONE
    added = [c for c in bench.world.client.calls if c["request"] == "authorized-key-add"]
    assert added and added[0]["host"] == NEW and OWNER in added[0]["stdin"]
    # Kept: the next relay does not ask.
    again = await bench.setup.begin(ADMIN, name="new2", host=HOST, target=TARGET, location="internal", way=rs.KEY)
    await bench.setup.address(ADMIN, again.id, "203.0.113.71")
    assert again.stage == rs.HOST_KEY


async def test_the_bots_own_key_is_no_personal_key(bench: Bench) -> None:
    setup = await bench.setup.begin(ADMIN, name="new1", host=HOST, target=TARGET, location="external", way=rs.KEY)
    await bench.setup.address(ADMIN, setup.id, NEW)
    with pytest.raises(SetupError) as refused:
        await bench.setup.operator_key(ADMIN, setup.id, parse_operator_key(bench.setup.public_key()))
    assert refused.value.key == "rsetup_err_bot_key" and setup.stage == rs.OPERATOR


# ── the password ─────────────────────────────────────────────────────────────
def _everything(bench: Bench, tmp: Path, log: str) -> str:
    kept = json.dumps([dict(row, entity_type=None) for row in bench.world.audit.rows], default=str)
    calls = repr(bench.world.client.calls) + repr(bench.server.requests) + repr(bench.shown)
    return kept + calls + log + "".join(p.read_bytes().decode("latin-1") for p in tmp.rglob("*") if p.is_file())


@pytest.mark.parametrize("spoil", ["nothing", "wrong", "expired", "installer", "problems"])
async def test_the_password_is_written_nowhere(bench: Bench, tmp_path: Path, caplog: pytest.LogCaptureFixture, spoil: str) -> None:
    caplog.set_level(logging.DEBUG)
    server = bench.server
    if spoil == "wrong":
        server.password = "another"
    elif spoil == "expired":
        server.expired = True
    elif spoil == "installer":
        server.runs = [{"state": "failed", "code": "step_start", "text": "x", "rolled_back": "yes"}]
    elif spoil == "problems":
        server.problems = [{"code": "space", "args": {"free": "10"}}]
    setup = await bench.installed()
    assert setup.stage == (rs.DONE if spoil in ("nothing", "expired") else rs.STOPPED)
    left = _everything(bench, tmp_path, caplog.text)
    assert PASSWORD not in left and (server.renews or "") not in left
    # Kept only as long as it is of use: until the bot's own key works there.
    assert (bench.setup._password is None) is (spoil != "problems")


async def test_it_is_forgotten_after_a_quarter_of_an_hour(bench: Bench) -> None:
    setup = await bench.ready()
    assert bench.setup._secret(setup) == PASSWORD
    bench.timer.t += rs.PASSWORD_SECONDS
    await bench.go(setup)
    assert setup.stage == rs.SECRET and bench.setup._password is None and bench.server.did("preflight") == 0
    # Asked for again; the plan is not: it goes on by itself.
    await bench.setup.password(ADMIN, setup.id, PASSWORD, AT, go=True)
    assert (await bench.over()).stage == rs.DONE


async def test_a_timer_of_the_loop_wipes_it_even_when_nobody_asks(bench: Bench) -> None:
    await bench.ready()
    wipe = bench.setup._wipe
    assert wipe is not None and rs.PASSWORD_SECONDS - 5 < wipe.when() - asyncio.get_running_loop().time() <= rs.PASSWORD_SECONDS
    wipe._run()   # what the loop does then
    assert bench.setup._password is None


async def test_a_wrong_password_is_tried_once(bench: Bench) -> None:
    bench.server.password = "another one"
    setup = await bench.installed()
    assert (setup.stage, setup.why, setup.left) == (rs.STOPPED, "relay_ssh_bad_password", rs.UNTOUCHED)
    assert bench.server.did("preflight") == 1 and bench.setup._password is None
    # «Повторить» cannot try the same one: it asks. «Ввести другой» goes on from the same step.
    assert (await bench.on()).stage == rs.SECRET
    await bench.setup.password(ADMIN, setup.id, "another one", AT, go=True)
    assert (await bench.over()).stage == rs.DONE and bench.server.did("preflight") == 2


async def test_an_expired_password_is_replaced_and_shown_once(bench: Bench) -> None:
    bench.server.expired = True
    setup = await bench.installed()
    assert setup.stage == rs.DONE and setup.renewed == "shown" and bench.handed == [bench.server.renews]


async def test_an_expired_password_stands_in_the_way_of_the_bots_key_too(bench: Bench) -> None:
    """sshd wants a new one before any command: the login by key gives nothing to exchange it with."""
    bench.server.password, bench.server.line, bench.server.expired = None, SHELL, True
    setup = await bench.installed(rs.KEY)
    assert setup.stage == rs.DONE and bench.handed == [bench.server.renews] and bench.setup._password is None


async def test_an_expired_password_that_stays_is_told(bench: Bench) -> None:
    bench.server.expired, bench.server.renews = True, None
    setup = await bench.installed()
    assert (setup.why, setup.left, bench.handed) == ("relay_ssh_password_expired", rs.UNTOUCHED, [])


async def test_a_server_that_takes_no_passwords_is_not_asked_for_one(bench: Bench) -> None:
    bench.server.password = None
    setup = await bench.ready()
    assert (setup.stage, setup.why) == (rs.STOPPED, "relay_ssh_password_disabled") and bench.server.did("preflight") == 0
    await bench.setup.restart(ADMIN, setup.id, rs.KEY)
    assert (setup.stage, setup.way, setup.host_key) == (rs.ADDRESS, rs.KEY, "")


# ── the host key ─────────────────────────────────────────────────────────────
async def test_a_name_with_two_addresses_is_installed_at_the_one_that_answered(bench: Bench) -> None:
    setup = await bench.setup.begin(ADMIN, name="new1", host=HOST, target=TARGET, location="external", way=rs.KEY)
    report = AccessReport("new.example.net", 22, DIRECT, ip=NEW, several=True)

    async def who(actor: int, host: str, port: int, **_: object) -> AccessReport:
        return report

    bench.who_reaches = who  # type: ignore[method-assign]
    await bench.setup.address(ADMIN, setup.id, "new.example.net")
    assert (setup.ssh_host, setup.ssh_port, setup.ip) == (NEW, 22, NEW)


async def test_only_the_key_that_was_shown_can_be_confirmed(bench: Bench) -> None:
    setup = await bench.setup.begin(ADMIN, name="new1", host=HOST, target=TARGET, location="external", way=rs.PASSWORD)
    await bench.setup.address(ADMIN, setup.id, NEW)
    await bench.setup.operator_key(ADMIN, setup.id, parse_operator_key(OWNER))
    with pytest.raises(SetupError):
        await bench.setup.trust(ADMIN, setup.id, setup.tag)   # nothing was seen yet
    await bench.setup.look(ADMIN, setup.id)
    with pytest.raises(SetupError):
        await bench.setup.trust(ADMIN, setup.id, "0" * 16)
    assert setup.stage == rs.HOST_KEY and bench.server.did("preflight") == 0


async def test_another_host_key_later_stops_the_run(bench: Bench) -> None:
    setup = await bench.ready()

    async def changed(*args: object, **kw: object) -> SetupReply:
        raise _error("relay_ssh_host_key_changed")

    bench.server.login = changed  # type: ignore[method-assign]
    await bench.go(setup)
    assert ((await bench.over()).why, setup.left) == ("relay_ssh_host_key_changed", rs.UNTOUCHED)


# ── a restart of the bot at every step ───────────────────────────────────────
@pytest.mark.parametrize(("at", "asks", "again"), [
    ("preflight", True, {"preflight": 2, "prepare": 1}),
    ("prepare", True, {"preflight": 1, "prepare": 2}),
    ("setup-status", True, {"preflight": 1, "prepare": 1}),
    ("setup-start", False, {"prepare": 1, "setup-start": 2}),
    ("shell", False, {"prepare": 1, "setup-start": 1}),
], ids=lambda value: value if isinstance(value, str) else "")
async def test_a_killed_bot_goes_on_from_the_same_step(bench: Bench, at: str, asks: bool, again: dict[str, int]) -> None:
    setup = await bench.ready()
    bench.server.dies_at = at
    await bench.go(setup)
    assert (await bench.over()).stage == rs.RUN
    service = bench.boot()
    await service.resume()
    setup = await bench.over()
    if asks:   # the password died with the process
        assert (setup.stage, setup.why, setup.left) == (rs.STOPPED, "password", rs.UNTOUCHED if at == "preflight" else rs.UNKNOWN)
        assert (await bench.on()).stage == rs.SECRET
        await service.password(ADMIN, setup.id, PASSWORD, AT, go=True)
        setup = await bench.over()
    assert setup.stage == rs.DONE and len(await bench.world.repo.list_all()) == 4
    assert {what: bench.server.did(what) for what in again} == again


@pytest.mark.parametrize(("lost", "asked"), [("answer", 1), ("request", 2)])
@pytest.mark.parametrize("way", rs.WAYS)
async def test_a_lost_answer_of_the_preparation_is_found_again(bench: Bench, way: str, lost: str, asked: int) -> None:
    """The key it prepared opens nothing but the installation: a second `prepare` with it is refused."""
    bench.server.line, bench.server.loses = SHELL if way == rs.KEY else None, lost
    setup = await bench.installed(way)
    assert (setup.stage, setup.why, setup.left) == (rs.STOPPED, "relay_ssh_dropped", rs.UNKNOWN)
    assert (await bench.on()).stage == rs.DONE and bench.server.did("prepare") == asked


@pytest.mark.parametrize("lost", ["answer", "request"])
async def test_giving_up_after_a_lost_answer_leaves_nothing_there(bench: Bench, lost: str) -> None:
    bench.server.loses = lost
    setup = await bench.installed()
    setup = await bench.setup.end(ADMIN, setup.id)
    assert (setup.left, bench.server.line, bench.server.did("setup-clean")) == (rs.UNTOUCHED, None, 1)


async def test_a_preparation_that_was_not_let_in_changed_nothing(bench: Bench) -> None:
    setup = await bench.ready()
    real = bench.server.login

    async def login(host: str, port: int, action: str, data: Mapping[str, Any], **kw: Any) -> SetupReply:
        if action == "prepare":
            raise _error("relay_ssh_refused")
        return await real(host, port, action, data, **kw)

    bench.server.login = login  # type: ignore[method-assign]
    await bench.go(setup)
    setup = await bench.over()
    assert (setup.why, setup.left, setup.asked) == ("relay_ssh_refused", rs.UNTOUCHED, False)


async def test_a_finished_or_absent_one_does_nothing_at_the_start(bench: Bench) -> None:
    await bench.setup.resume()
    await bench.installed()
    calls = list(bench.server.calls)
    await bench.boot().resume()
    assert (await bench.over()).stage == rs.DONE and bench.server.calls == calls


async def test_a_damaged_record_is_no_installation(bench: Bench) -> None:
    for raw in ("{", "[]", '{"id": 1}', '{"id": 1, "unknown": 2}'):
        await bench.world.db.set_meta(rs.META_SETUP, raw)
        service = bench.boot()
        await service.resume()
        assert await service.current() is None


# ── through another relay ────────────────────────────────────────────────────
def _open_now(bench: Bench) -> bool:
    last = _jump_requests(bench.world)[-1]
    return NEW in last


async def test_everything_goes_through_the_relay_that_reaches_it_and_the_address_closes(bench: Bench) -> None:
    bench.way = bench.world.hub.id
    setup = await bench.installed()
    assert setup.stage == rs.DONE
    assert {via for _, via in bench.server.calls} == {HUB_IP}
    relay = await bench.world.repo.get_by_id(setup.relay_id or 0)
    assert relay is not None and relay.via_hub   # it stays behind it: its own address is open for that


async def test_a_bot_that_stops_before_the_way_is_kept_keeps_it_after_all(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    """The relay's row is there, «через hub» is not yet: straight, the new relay would never answer."""
    repo, keep = bench.world.service.relays, bench.world.service.relays.set_via_hub

    async def killed(*_: Any, **__: Any) -> bool:
        monkeypatch.setattr(repo, "set_via_hub", keep)
        raise asyncio.CancelledError

    monkeypatch.setattr(repo, "set_via_hub", killed)
    bench.way = bench.world.hub.id
    setup = await bench.installed()
    assert (setup.stage, setup.step, setup.relay_id) == (rs.RUN, "pair", None) and setup.pairing is not None
    there = await bench.world.service.setup_relay(setup.pairing)
    assert there is not None and not there.via_hub
    calls = len(bench.world.client.calls)
    await bench.boot().resume()
    setup = await bench.over()
    relay = await bench.world.repo.get_by_id(setup.relay_id or 0)
    assert setup.stage == rs.DONE and setup.failed == {} and relay is not None and relay.via_hub
    later = [c for c in bench.world.client.calls[calls:] if c["host"] == NEW]
    assert later and _pushed(bench) == [OWNER] and all(c["via"] is not None and c["via"].host == HUB_IP for c in later)


@pytest.mark.parametrize("fail", ["password", "installer", "crash"])
async def test_a_failed_run_leaves_no_address_open(bench: Bench, fail: str) -> None:
    bench.way = bench.world.hub.id
    if fail == "password":
        bench.server.password = "another"
    elif fail == "installer":
        bench.server.runs = [{"state": "failed", "code": "step_start", "text": "x", "rolled_back": "yes"}]
    else:
        async def broken(*args: object, **kw: object) -> SetupReply:
            raise ValueError("a bug")

        bench.server.login = broken  # type: ignore[method-assign]
    setup = await bench.installed()
    assert setup.stage == rs.STOPPED and any(NEW in request for request in _jump_requests(bench.world)) and not _open_now(bench)


async def test_what_a_killed_bot_left_open_is_closed_at_the_start(bench: Bench) -> None:
    bench.way = bench.world.hub.id
    setup = await bench.ready()
    setup.stage = rs.RUN
    await bench.setup._save()
    # The process died in the middle: the line is open, and the new one knows nothing of it.
    bench.world.service._jump_written.clear()
    bench.world.client.calls.clear()
    await bench.boot().resume()
    await bench.over()
    assert _jump_requests(bench.world) and not _open_now(bench)


# ── stops ────────────────────────────────────────────────────────────────────
async def test_everything_in_the_way_is_shown_at_once(bench: Bench) -> None:
    bench.server.problems = [{"code": "ufw", "args": {"rules": "ufw allow 22/tcp"}}, {"code": "space", "args": {"free": "300"}}]
    bench.server.now = int(bench.setup.clock()) + 3600
    setup = await bench.installed()
    assert [one["code"] for one in setup.problems] == ["ufw", "space", "clock"] and setup.left == rs.UNTOUCHED
    assert bench.server.did("prepare") == 0
    # «Выключить и продолжить» is about ufw only, and reaches the server with the admin's word.
    bench.server.problems, bench.server.now = [bench.server.problems[0]], None
    setup = await bench.on(ufw_off=True)
    assert setup.stage == rs.DONE and bench.server.requests[-1]["ufw_off"] is True


async def test_ufw_is_not_switched_off_unasked(bench: Bench) -> None:
    bench.server.problems = [{"code": "space", "args": {}}]
    setup = await bench.installed()
    with pytest.raises(SetupError):
        await bench.setup.go_on(ADMIN, setup.id, AT, ufw_off=True)
    assert setup.ufw_off is False


@pytest.mark.parametrize(("said", "left"), [("nothing", rs.UNTOUCHED), ("yes", rs.ROLLED_BACK), ("no", rs.NOT_ROLLED_BACK), (None, rs.NOT_ROLLED_BACK)],
                         ids=["before-changes", "rolled-back", "not-rolled-back", "unsaid"])
async def test_a_failed_installer_names_the_state_and_goes_on_without_a_password(bench: Bench, said: str | None, left: str) -> None:
    bench.server.runs = [{"state": "failed", "code": "step_files", "args": {}, "text": "код 1", "rolled_back": said}]
    setup = await bench.installed()
    assert (setup.stage, setup.why, setup.left, setup.step) == (rs.STOPPED, "step_files", left, "install")
    assert await bench.setup.log(ADMIN, setup.id) == "the end of the log"
    bench.server.runs = [{"state": "ok"}]
    setup = await bench.on()
    assert setup.stage == rs.DONE and bench.server.did("preflight") == 1 and len(set(bench.server.codes)) >= 1


async def test_a_lost_connection_is_no_failure(bench: Bench) -> None:
    away = [_error("relay_ssh_dropped"), _error("relay_ssh_tcp_timeout"), _error("relay_ssh_refused")]
    bench.server.runs = [{"state": "running", "step": "files"}, *away, {"state": "running", "step": "start"}, {"state": "ok"}]
    setup = await bench.installed()
    assert setup.stage == rs.DONE and bench.server.did("setup-start") == 1
    assert "reconnect" in {one.doing for one in bench.shown}


async def test_a_server_that_never_comes_back_is_told_and_can_be_asked_again(bench: Bench) -> None:
    bench.server.runs = [_error("relay_ssh_tcp_timeout")] * 1000
    setup = await bench.installed()
    assert (setup.why, setup.left) == ("lost", rs.UNKNOWN)
    assert bench.server.did("setup-status") <= rs.LOST_SECONDS / rs.POLL_SECONDS + 5
    bench.server.runs = [{"state": "ok"}]
    assert (await bench.on()).stage == rs.DONE and bench.server.did("setup-start") == 1


async def test_a_rebooted_server_is_started_again_only_by_the_button(bench: Bench) -> None:
    bench.server.runs = [{"state": "gone"}]
    setup = await bench.installed()
    assert (setup.why, setup.left) == ("gone", rs.UNKNOWN)
    bench.server.runs = [{"state": "ok"}]
    assert (await bench.on()).stage == rs.DONE and bench.server.did("setup-start") == 2


async def test_a_retry_that_comes_while_the_stop_is_being_told_runs(bench: Bench) -> None:
    """Telegram showed the button, its answer to the bot is still on the way: the old worker is busy."""
    bench.server.runs = [{"state": "failed", "code": "download", "rolled_back": "nothing"}, {"state": "ok"}]
    setup, show, asked = await bench.ready(), bench.setup.screen, []

    async def slow(shown: Setup, now: bool) -> int | None:
        if shown.stage == rs.STOPPED and not asked:
            asked.append(shown.step)
            await bench.setup.go_on(ADMIN, shown.id, AT)
        return await show(shown, now)   # type: ignore[misc]

    bench.setup.screen = slow
    await bench.go(setup)
    assert (await bench.over()).stage == rs.DONE and asked == ["install"]


async def test_a_code_that_expired_is_issued_again(bench: Bench) -> None:
    bench.server.runs = [{"state": "failed", "code": "download", "rolled_back": "nothing"}]
    setup = await bench.installed()
    first = setup.pairing
    assert first is not None
    await bench.world.service.cancel(ADMIN, first)   # what the expiry does to it
    bench.server.runs = [{"state": "ok"}]
    setup = await bench.on()
    assert setup.stage == rs.DONE and setup.pairing != first


@pytest.mark.parametrize("checks", [(True, False), (False, True), (True, None)], ids=["no-udp", "no-tcp", "udp-unknown"])
async def test_half_of_the_protocols_is_a_relay_with_a_remark(bench: Bench, checks: tuple[bool, bool | None]) -> None:
    bench.checks = list(checks)
    setup = await bench.installed()
    assert setup.stage == rs.DONE and (setup.tcp, setup.udp) == checks and setup.relay_id is not None


async def test_neither_of_them_is_no_relay_yet(bench: Bench) -> None:
    bench.checks = [False, False]
    setup = await bench.installed()
    assert (setup.stage, setup.step, setup.left, setup.relay_id) == (rs.STOPPED, "pair", rs.INSTALLED, None)
    bench.checks = [True, True]
    assert (await bench.on()).stage == rs.DONE and bench.server.did("setup-start") == 1


async def test_a_failure_after_the_pairing_does_not_take_the_relay_back(bench: Bench) -> None:
    bench.harden_fails = RelayAgentError("фильтр не встал", key="relay_agent_refused", params={"error": "nft: x"})
    bench.world.client.answer("sshd-keyonly", AgentReply(4, {"ok": False, "error": "sshd -t refuses"}))
    setup = await bench.installed()
    assert setup.stage == rs.DONE and set(setup.failed) == {"keyonly", "harden"} and "nft: x" in setup.failed["harden"]
    assert len(await bench.world.repo.list_all()) == 4
    bench.world.client.answer("sshd-keyonly", AgentReply(0, {"ok": True}))
    setup = await bench.setup.close_password(ADMIN, setup.id)
    assert set(setup.failed) == {"harden"}


async def test_a_key_that_is_an_agents_already_is_told(bench: Bench) -> None:
    bench.server.password, bench.server.line = None, AGENT
    setup = await bench.installed(rs.KEY)
    assert (setup.why, setup.left) == ("agent_there", rs.UNTOUCHED)


# ── the personal keys of the plan ────────────────────────────────────────────
OTHER = OWNER.rsplit(" ", 1)[0][:-4] + "AAAA stranger@example.net"


async def test_only_the_keys_the_plan_showed_can_be_confirmed(bench: Bench) -> None:
    setup = await bench.ready()
    shown = await bench.plan_tag(setup)
    await bench.world.service.keep_operator_key(ADMIN, parse_operator_key(OTHER))
    with pytest.raises(SetupError) as refused:
        await bench.setup.start(ADMIN, setup.id, AT, shown)
    assert refused.value.key == "rsetup_err_plan" and (setup.stage, setup.confirmed, setup.pairing) == (rs.PLAN, False, None)
    await bench.go(setup)
    assert (await bench.over()).stage == rs.DONE
    assert _pushed(bench) == [OWNER, OTHER]
    started = next(row for row in bench.world.audit.rows if row["action"] == "relay_setup_started")
    assert started["details"]["keys"] == [parse_operator_key(one).fingerprint for one in (OWNER, OTHER)]


@pytest.mark.parametrize("what", ["host_key", "ssh_host", "ssh_port"])
async def test_the_plan_of_another_server_confirms_nothing(bench: Bench, what: str) -> None:
    """The root password goes to that server: its button is good for no other one."""
    setup = await bench.ready()
    shown = await bench.plan_tag(setup)
    setattr(setup, what, {"host_key": HOST_KEY[:-4] + "AAAA", "ssh_host": "192.0.2.77", "ssh_port": 2222}[what])
    with pytest.raises(SetupError) as refused:
        await bench.setup.start(ADMIN, setup.id, AT, shown)
    assert refused.value.key == "rsetup_err_plan" and not setup.confirmed and bench.server.did("preflight") == 0


async def test_a_confirmed_run_never_goes_to_another_server_without_a_plan(bench: Bench) -> None:
    bench.server.password = "another"
    setup = await bench.installed()
    assert setup.stage == rs.STOPPED and setup.confirmed
    before = list(bench.server.calls)
    await bench.setup.restart(ADMIN, setup.id, rs.PASSWORD)
    await bench.setup.address(ADMIN, setup.id, f"{NEW}:2222")
    await bench.setup.look(ADMIN, setup.id)
    await bench.setup.trust(ADMIN, setup.id, setup.tag)
    bench.server.password = PASSWORD
    await bench.setup.password(ADMIN, setup.id, PASSWORD, AT, go=True)   # the code is still fresh
    assert setup.stage == rs.PLAN and bench.server.calls == [*before, ("host_key", None)], "nobody logged in there"
    await bench.go(setup)
    assert (await bench.over()).stage == rs.DONE


def _pushed(bench: Bench) -> list[str]:
    return [c["stdin"].strip() for c in bench.world.client.calls if c["request"] == "authorized-key-add"]


async def test_a_bot_that_stops_between_the_relays_row_and_its_keys_brings_them_after_all(
        bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    service, push = bench.world.service, bench.world.service._push_operator_keys

    async def killed(*_: Any, **__: Any) -> None:
        monkeypatch.setattr(service, "_push_operator_keys", push)
        raise asyncio.CancelledError

    monkeypatch.setattr(service, "_push_operator_keys", killed)
    bench.checks = [True, False]
    setup = await bench.installed()
    assert (setup.stage, setup.step, setup.relay_id) == (rs.RUN, "pair", None) and _pushed(bench) == []
    assert setup.pairing is not None and await service.setup_relay(setup.pairing) is not None, "the relay is there already"
    # A key kept meanwhile was in no plan: it does not go there.
    await service.keep_operator_key(ADMIN, parse_operator_key(OTHER))
    await bench.boot().resume()
    setup = await bench.over()
    assert setup.stage == rs.DONE and setup.failed == {} and _pushed(bench) == [OWNER]
    asked = [c["request"] for c in bench.world.client.calls]
    assert asked.index("authorized-key-add") < asked.index("sshd-keyonly") and asked.count("hello") == 1
    # The report says what it would have said: UDP does not pass, the name has no A record, the key opens no shell.
    assert ((setup.tcp, setup.udp), setup.names, setup.zone, setup.shell) == ((True, False), [], True, False)
    await bench.setup.fix_name(ADMIN, setup.id)
    assert bench.dns.wrote == [(HOST, NEW, {NEW})]


@pytest.mark.parametrize("when", ["installing", "stopped"])
async def test_a_key_added_after_the_plan_waits_for_a_new_one(bench: Bench, when: str) -> None:
    add = bench.world.service.keep_operator_key(ADMIN, parse_operator_key(OTHER))
    if when == "stopped":
        bench.server.runs = [{"state": "failed", "code": "step_files", "rolled_back": "yes"}, {"state": "ok"}]
        setup = await bench.installed()
        await add
    else:
        request = bench.server.request

        async def and_a_key(host: str, port: int, what: str, **kw: Any) -> SetupReply:
            nonlocal add
            if what == "setup-start":
                await add
            return await request(host, port, what, **kw)

        bench.server.request = and_a_key  # type: ignore[method-assign]
        setup = await bench.installed()
        assert (setup.stage, setup.why, setup.left) == (rs.STOPPED, "keys", rs.INSTALLED)
    assert _pushed(bench) == []
    setup = await bench.on()
    assert setup.stage == rs.PLAN and _pushed(bench) == []
    await bench.go(setup)
    assert (await bench.over()).stage == rs.DONE and _pushed(bench) == [OWNER, OTHER]


# ── the end ──────────────────────────────────────────────────────────────────
async def test_a_firewall_that_does_not_come_back_is_no_end(bench: Bench) -> None:
    bench.server.runs = [{"state": "failed", "code": "step_files", "rolled_back": "yes"}]
    bench.server.ufw_returns = False
    setup = await bench.installed()
    setup = await bench.setup.end(ADMIN, setup.id)
    assert (setup.stage, setup.why, setup.left, bench.server.line) == (rs.STOPPED, "ufw_back", rs.NO_UFW, SETUP), "still to be tried again"
    assert setup.pairing is not None and "exit 1" in setup.detail
    setup = await bench.setup.end(ADMIN, setup.id, anyway=True)
    assert (setup.stage, setup.left, bench.server.line) == (rs.ENDED, rs.NO_UFW, None)


async def test_a_firewall_lost_in_the_preparation_is_no_end_either(bench: Bench) -> None:
    """The bot's line is there: «Повторить» puts ufw back, also after the server was away for a while."""
    server = bench.server
    server.problems = [{"code": "ufw", "args": {"rules": "ufw allow 22/tcp"}}]
    await bench.installed()
    server.problems, server.ufw_goes, server.ufw_returns = [], False, False
    setup = await bench.on(ufw_off=True)
    assert (setup.stage, setup.step, setup.why, setup.left, server.line) == (rs.STOPPED, "prepare", "ufw_back", rs.NO_UFW, SETUP)
    for lost in (False, True, False):
        server.line = None if lost else SETUP
        setup = await bench.setup.end(ADMIN, setup.id)
        assert (setup.stage, setup.why, setup.left) == (rs.STOPPED, "ufw_back", rs.NO_UFW), "still to be tried again"
    server.ufw_returns = True
    setup = await bench.setup.end(ADMIN, setup.id)
    assert (setup.stage, setup.left, server.line) == (rs.ENDED, rs.UNTOUCHED, None)


async def test_giving_up_takes_the_bots_line_and_the_pairing_away(bench: Bench) -> None:
    bench.server.runs = [{"state": "failed", "code": "step_files", "rolled_back": "yes"}]
    setup = await bench.installed()
    setup = await bench.setup.end(ADMIN, setup.id)
    assert (setup.stage, setup.left, bench.server.line) == (rs.ENDED, rs.UNTOUCHED, None)
    assert await bench.world.repo.list_pending() == [] and await bench.setup.current() is None
    assert (await bench.setup.begin(ADMIN, name="new1", host=HOST, target=TARGET, location="external", way=rs.KEY)).id == setup.id + 1


async def test_the_others_know_that_it_runs(bench: Bench) -> None:
    assert not await bench.setup.running()
    setup = await bench.ready()
    assert not await bench.setup.running()
    await bench.go(setup)
    assert await bench.setup.running()
    await bench.over()
    assert not await bench.setup.running()


async def test_one_at_a_time_and_only_a_superadmin(bench: Bench) -> None:
    setup = await bench.ready()
    with pytest.raises(SetupError) as refused:
        await bench.setup.begin(ADMIN, name="new2", host=HOST, target=TARGET, location="external", way=rs.KEY)
    assert refused.value.key == "rsetup_err_other"
    service = bench.setup
    for attempt in (service.begin(MODERATOR, name="n", host=HOST, target=TARGET, location="external", way=rs.KEY),
                    service.start(MODERATOR, setup.id, AT, ""), service.go_on(MODERATOR, setup.id, AT), service.end(MODERATOR, setup.id),
                    service.password(MODERATOR, setup.id, "x", AT, go=True), service.log(MODERATOR, setup.id),
                    service.trust(MODERATOR, setup.id, setup.tag), service.restart(MODERATOR, setup.id, rs.KEY)):
        with pytest.raises(AccessDenied):
            await attempt
    # A button of another installation, or of another stage.
    for old in (service.start(ADMIN, setup.id + 1, AT, ""), service.go_on(ADMIN, setup.id, AT), service.fix_name(ADMIN, setup.id)):
        with pytest.raises(InvalidOperation):
            await old


async def test_a_relay_of_ours_is_not_installed_over(bench: Bench) -> None:
    setup = await bench.setup.begin(ADMIN, name="new1", host=HOST, target=TARGET, location="external", way=rs.PASSWORD)
    with pytest.raises(SetupError) as refused:
        await bench.setup.address(ADMIN, setup.id, HUB_IP)
    assert refused.value.key == "rsetup_err_known" and setup.stage == rs.ADDRESS
    bench.way = None   # nobody gets there: the same question
    report = await bench.setup.address(ADMIN, setup.id, NEW)
    assert report.way is None and setup.stage == rs.ADDRESS


async def test_the_name_in_the_links_is_put_right_by_a_button(bench: Bench) -> None:
    setup = await bench.installed()
    assert setup.names == [] and setup.zone and setup.ip == NEW   # no A record at all
    await bench.setup.fix_name(ADMIN, setup.id)
    assert bench.dns.wrote == [(HOST, NEW, {NEW})]
    with pytest.raises(SetupError):
        await bench.setup.fix_name(ADMIN, setup.id)


# ── the console's line keeps the place it was said to stand in ───────────────
async def test_the_place_said_before_the_code_reaches_the_relay_after_it(bench: Bench) -> None:
    service, relay = bench.setup, bench.world.ru1
    for pairing in range(1, rs.PLACES_MAX + 3):
        await service.stands(pairing, "internal")
    await service.stands(99, "somewhere")
    assert len(await service._places()) == rs.PLACES_MAX
    await service.place(ADMIN, 1, relay)      # forgotten: the oldest go
    assert (await bench.world.repo.get_by_id(relay.id)).location is None
    await service.place(ADMIN, rs.PLACES_MAX + 2, relay)
    assert (await bench.world.repo.get_by_id(relay.id)).location == "internal"
