"""«🔎 Проверить доступ»: which own server reaches an SSH address, and what it means
(services/relay_access.py, adapters/tcp_probe.py, the agent's ``tcp-probe``, docs/relay.md).

* What ssh said is told by its own words, taken from OpenSSH 9.6 of Ubuntu 24.04.
* The verdict is a pure function of who reached the address.
* A new relay only a server abroad reaches is connected through it: its jump line opens the
  address for each step and is closed after it, whatever the outcome.
"""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Iterator
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from test_relay_jump import HUB_IP, RELAY_KEY, RU2_IP, RU_IP, World, _jump_requests, _open_of, world
from test_relay_unified import ADMIN, FakeTotp, Callback, Msg, _buttons, _patch, _Users, fsm
from test_vpn_relay_agent import Host, agent, host

from adapters import tcp_probe
from adapters.tcp_probe import TcpAnswer
from bot.fsm.states import AdminRelayStates
from bot.handlers import admin_relays as ui
from bot.handlers.common import service_error_text
from bot.relay_access_views import access_text, pairing_access_keyboard
from i18n import t, use_locale
from services import relay_access as access
from services.errors import ServiceError
from services.relay_access import AccessReport, Look, RelayAccess, verdict
from services.relay_failover_monitor import Check, RuReport
from services.relay_health import AgentCheck, ProbeResult
from services.relay_ssh import SSH_REASON_KEYS, AgentReply, JumpHost, RelayHostKeyMismatch, _ssh_failure, ssh_reason
from services.service_text import DETAILS_OPEN

__all__ = ["_patch", "host", "world"]   # fixtures

NEW = "203.0.113.70"
AT = f"{NEW}:22"


# --------------------------------------------------------------------------- #
# What ssh said
# --------------------------------------------------------------------------- #
SAID = [
    pytest.param(255, f"ssh: connect to host {NEW} port 22: Connection timed out\n", False, "tcp_timeout", id="tcp_timeout"),
    pytest.param(255, "Connection timed out during banner exchange\nConnection to 203.0.113.70 port 22 timed out\n", False,
                 "banner_timeout", id="banner_timeout"),
    pytest.param(255, f"ssh: connect to host {NEW} port 22: Connection refused\n", False, "refused", id="refused"),
    pytest.param(255, f"ssh: connect to host {NEW} port 22: No route to host\n", False, "no_route", id="no_route"),
    pytest.param(255, f"ssh: connect to host {NEW} port 22: Network is unreachable\n", False, "no_route", id="unreachable"),
    pytest.param(255, f"root@{NEW}: Permission denied (publickey,password).\n", True, "bad_password", id="bad_password"),
    pytest.param(255, f"root@{NEW}: Permission denied (publickey).\n", True, "password_disabled", id="password_disabled"),
    pytest.param(255, f"root@{NEW}: Permission denied (publickey,password).\n", False, "key_refused", id="key_refused"),
    pytest.param(1, "Password change required but no TTY available.\n", True, "password_expired", id="password_expired"),
    pytest.param(255, "ssh: Could not resolve hostname new.example.net: Name or service not known\n", False, "dns", id="dns"),
    pytest.param(255, "Host key verification failed.\n", False, "host_key_changed", id="host_key_changed"),
    pytest.param(255, "kex_exchange_identification: Connection closed by remote host\n", False, "banner_cut", id="banner_cut"),
    pytest.param(255, "something nobody has seen\n", False, None, id="unknown"),
    pytest.param(1, "deploy: Connection refused\n", False, None, id="a-command-that-failed"),
]


@pytest.mark.parametrize(("code", "stderr", "password", "reason"), SAID)
def test_the_words_of_ssh_are_told_apart(code: int, stderr: str, password: bool, reason: str | None) -> None:
    assert ssh_reason(code, "", stderr, password=password) == reason


def test_an_image_that_wants_another_user_says_so_on_stdout() -> None:
    said = 'Please login as the user "ubuntu" rather than the user "root".\n'
    assert ssh_reason(142, said, "") == "root_disabled"


def test_each_reason_is_a_text_with_a_button_and_the_words_of_ssh_folded_away() -> None:
    for key in sorted(SSH_REASON_KEYS | {"relay_ssh_hub_down"}):
        for lang in ("ru", "en"):
            with use_locale(lang):
                text = t(key, target=AT, hub="he1", source="")
            assert "{" not in text and len(text) <= 200, f"{key} {lang}: an alert holds 200 characters"
    error = _ssh_failure(f"ssh: connect to host {NEW} port 22: Connection refused\n", via=None, target=AT)
    text = service_error_text(error)
    assert error.key == "relay_ssh_refused" and AT in text.split(DETAILS_OPEN)[0]
    assert "Connection refused" in text.split(DETAILS_OPEN)[1] and "Connection refused" not in text.split(DETAILS_OPEN)[0]
    assert isinstance(_ssh_failure("Host key verification failed.\n", via=None, target=AT), RelayHostKeyMismatch)


def test_a_hub_that_is_down_is_not_taken_for_the_relay_behind_it() -> None:
    via = JumpHost(host=HUB_IP, port=22, alias="a", host_key=RELAY_KEY, opens=frozenset({(NEW, 22)}))
    error = _ssh_failure(f"ssh: connect to host {HUB_IP} port 22: Connection timed out\nConnection closed by UNKNOWN port 65535\n",
                         via=via, target=AT)
    assert error.key == "relay_ssh_hub_down" and error.params["hub"] == HUB_IP


@pytest.mark.parametrize("said", [
    f"Connection to {HUB_IP} closed by remote host.", f"Connection reset by {HUB_IP} port 22",
    f"Timeout, server {HUB_IP} not responding.",
])
def test_a_hub_lost_in_the_middle_does_not_ask_for_another_one(said: str) -> None:
    """The relay may be at work by then: through the next hub the command would run twice."""
    via = JumpHost(host=HUB_IP, port=22, alias="a", host_key=RELAY_KEY, opens=frozenset({(NEW, 22)}))
    assert _ssh_failure(f"{said}\n", via=via, target=AT).key == "relay_ssh_dropped"
    # The relay said nothing at all: nothing has begun there.
    before = _ssh_failure(f"{said}\nkex_exchange_identification: Connection closed by remote host\n", via=via, target=AT)
    assert before.key == ("relay_ssh_dropped" if said.startswith("Timeout") else "relay_ssh_hub_down")


# --------------------------------------------------------------------------- #
# One look: from here and from the agent
# --------------------------------------------------------------------------- #
class Server:
    """A loopback server: says *first* to whoever connects, and closes or stays."""

    def __init__(self, first: bytes, *, stays: bool = False) -> None:
        self.first, self.stays = first, stays
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.port = int(self.sock.getsockname()[1])
        self.kept: list[socket.socket] = []
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self) -> None:
        while True:
            try:
                peer, _ = self.sock.accept()
            except OSError:
                return
            peer.sendall(self.first)
            if self.stays:
                self.kept.append(peer)
            else:
                peer.close()

    def close(self) -> None:
        self.sock.shutdown(socket.SHUT_RDWR)
        self.sock.close()
        self.thread.join(5)
        for peer in self.kept:
            peer.close()


@pytest.fixture
def servers() -> Iterator[dict[str, int]]:
    ssh, lines, mute, cut = (Server(b"SSH-2.0-OpenSSH_9.6\r\n"), Server(b"hello\r\nSSH-2.0-x\r\n"), Server(b"", stays=True), Server(b"220 smtp\r\n"))
    with socket.create_server(("127.0.0.1", 0)) as gone:
        closed = int(gone.getsockname()[1])
    yield {"ssh": ssh.port, "lines": lines.port, "mute": mute.port, "cut": cut.port, "closed": closed}
    for server in (ssh, lines, mute, cut):
        server.close()


WANTED = {"ssh": (True, True, ""), "lines": (True, True, ""), "mute": (True, False, "timeout"), "cut": (True, False, "reset"),
          "closed": (False, False, "refused")}


async def test_the_main_servers_look(servers: dict[str, int]) -> None:
    for name, port in servers.items():
        found = await tcp_probe.tcp_probe("127.0.0.1", port, banner=0.1 if name == "mute" else 5.0)
        assert (found.open, found.banner, found.error) == WANTED[name], name


def test_the_agents_look_is_the_same(host: Host, servers: dict[str, int], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agent, "SELFTEST", True)
    monkeypatch.setattr(agent, "require_paired", lambda: None)
    monkeypatch.setattr(agent, "TCP_BANNER_TIMEOUT", 0.2)
    four = ("ssh", "mute", "cut", "closed")
    _, args = agent.parse_request("tcp-probe targets=" + ",".join(f"127.0.0.1:{servers[n]}" for n in four))
    found = agent.cmd_tcp_probe(args)["tcp_probe"]
    assert {n: tuple(found[f"127.0.0.1:{servers[n]}"][k] for k in ("tcp", "banner", "error")) for n in four} == {n: WANTED[n] for n in four}


@pytest.mark.parametrize("target", ["127.0.0.1:22", "10.0.0.5:22", "192.168.1.1:22", "169.254.169.254:80", "100.64.0.1:22", "0.0.0.0:22",
                                    "224.0.0.1:22", "256.1.1.1:22", f"{NEW}:0", f"{NEW}:70000"])
def test_the_agent_looks_at_public_addresses_only(target: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agent, "SELFTEST", False)
    with pytest.raises(agent.Refused):
        agent.parse_tcp_targets(target)


def test_the_agent_needs_a_pairing_to_look(host: Host) -> None:
    host.pair(paired=False)
    assert host.run(f"tcp-probe targets={AT}")[0] == 3


# --------------------------------------------------------------------------- #
# The verdict
# --------------------------------------------------------------------------- #
def _main(answer: str, **more: Any) -> Look:
    return Look(access.MAIN_ID, "main", answer, **more)


def _abroad(answer: str, n: int = 1, *, hop: bool = True, **more: Any) -> Look:
    return Look(n, f"he{n}", answer, hop=hop, **more)


def _inside(answer: str, n: int = 11, **more: Any) -> Look:
    return Look(n, f"ru{n - 10}", answer, abroad=False, **more)


VERDICTS = [
    pytest.param([_main("ok"), _abroad("timeout")], "direct", 0, id="main"),
    pytest.param([_main("timeout"), _abroad("timeout"), _abroad("ok", 2)], "through", 2, id="a-relay-abroad"),
    pytest.param([_main("refused"), _abroad("ok", 2), _abroad("ok")], "through", 2, id="the-first-in-the-bots-order"),
    pytest.param([_main("timeout"), _abroad("timeout"), _inside("ok")], "ru_only", None, id="russia-only"),
    pytest.param([_main("timeout"), _abroad("ok", hop=False)], "ru_only", None, id="abroad-but-no-way-through-it"),
    pytest.param([_main("mute"), _abroad("timeout")], "mute", None, id="no-banner"),
    pytest.param([_main("cut")], "mute", None, id="cut"),
    pytest.param([_main("refused"), _abroad("timeout")], "refused", None, id="refused"),
    pytest.param([_main("not_ssh")], "refused", None, id="another-program"),
    pytest.param([_main("timeout"), _abroad("timeout")], "gone", None, id="the-own-servers-see-each-other"),
    pytest.param([_main("timeout"), _abroad("timeout"), _inside("timeout")], "gone", None, id="nor-from-russia"),
    pytest.param([_main("timeout"), _abroad("timeout"), _inside("silent")], "alone", None, id="russia-is-cut-off"),
    pytest.param([_main("timeout", from_ru=True), _abroad("timeout"), _inside("old")], "gone", None, id="russia-reaches-main-by-the-last-check"),
    pytest.param([_main("timeout", from_ru=False), _abroad("timeout", from_ru=False), _inside("busy")], "alone", None, id="blocked-by-the-last-check"),
    pytest.param([_main("timeout")], "alone", None, id="the-first-relay"),
    pytest.param([_main("no_route"), _abroad("silent"), _abroad("old", 2)], "alone", None, id="no-relay-answers"),
]


@pytest.mark.parametrize(("looks", "kind", "way"), VERDICTS)
def test_the_verdict(looks: list[Look], kind: str, way: int | None) -> None:
    found, hop = verdict(looks)
    report = AccessReport(NEW, 22, found, NEW, tuple(looks), hop)
    assert (found, report.way) == (kind, way)
    for lang in ("ru", "en"):
        with use_locale(lang):
            text = access_text(report)
        assert "{" not in text and all(look.name in text for look in looks)
        assert "заблокирован." not in text or kind == "alone", "a time-out is no proof of a block"


def test_every_answer_and_verdict_has_a_text() -> None:
    for lang in ("ru", "en"):
        with use_locale(lang):
            for answer in access.ANSWERS:
                assert t(f"relay_access_said_{answer}", ms=1) != f"relay_access_said_{answer}"
            for kind in access.VERDICTS:
                assert "{" not in access_text(AccessReport("new.example.net", 22, kind, hop=_abroad("ok") if kind == "through" else None))


def test_the_guess_about_the_border_is_made_for_a_server_in_russia_only() -> None:
    looks = (_main("mute"),)
    assert "похоже на фильтрацию" in access_text(AccessReport(NEW, 22, "mute", NEW, looks, russian=True))
    assert "фильтрацию" not in access_text(AccessReport(NEW, 22, "mute", NEW, looks, russian=None))


def test_the_own_servers_are_listed_with_what_is_known_of_them() -> None:
    text = access_text(AccessReport(NEW, 22, "alone", NEW, (
        _main("timeout", from_ru=False), _abroad("silent", state="cut_off"), _inside("silent", state="down"))))
    assert "main: из РФ не отвечает, похоже на блокировку" in text
    assert "he1: не видит основной сервер, из РФ не проверялся" in text and "ru1 (РФ): есть сбой" in text


# --------------------------------------------------------------------------- #
# The service
# --------------------------------------------------------------------------- #
class Net:
    """Who sees what: {(server, "ip:port"): the agent's row, or an error}."""

    def __init__(self, world: World) -> None:
        self.world = world
        self.main: dict[str, TcpAnswer] = {}
        self.asked: list[str] = []
        self.report: RuReport | None = None
        self.names = {"new.example.net": [NEW]}
        self.probes: dict[int, ProbeResult] = {}
        self.service = RelayAccess(
            relays=world.service, users=_Users(), health=SimpleNamespace(last_probe=self.probes.get), ssh_port=54321,  # type: ignore[arg-type]
            ru_report=lambda: self.report, probe=self.look, resolve=self.resolve, country=lambda ip: "RU" if ip == NEW else None)

    async def look(self, ip: str, port: int) -> TcpAnswer:
        self.asked.append(f"{ip}:{port}")
        return self.main.get(f"{ip}:{port}", TcpAnswer(False, error="timeout"))

    async def resolve(self, name: str) -> list[str]:
        return self.names.get(name, [name] if name[0].isdigit() else [])

    def agents(self, *rows: dict[str, Any]) -> None:
        """What the agents answer, in the order they are asked; the last one from then on."""
        self.world.client.answer("tcp-probe", *(AgentReply(0, {"ok": True, "tcp_probe": row}) for row in rows))


@pytest.fixture
async def net(world: World) -> Net:
    for relay in (world.hub, world.ru1, world.ru2):
        assert await world.repo.record_agent_status(relay.id, {}, now="2026-11-18T00:00:00+00:00", agent_version="23")
    for relay in (world.ru1, world.ru2):
        await world.repo.set_location(relay.id, "internal", now="2026-11-18T00:00:00+00:00", updated_by=None)
    return Net(world)


SSH = {"tcp": True, "banner": True, "error": "", "ms": 40}
NOTHING = {"tcp": False, "banner": False, "error": "timeout", "ms": 6000}


async def test_the_main_server_sees_it_and_nobody_else_is_asked(world: World, net: Net) -> None:
    net.main[AT] = TcpAnswer(True, True, ms=12)
    report = await net.service.who_reaches(ADMIN, NEW, 22)
    assert (report.kind, report.way, len(report.looks)) == ("direct", 0, 1) and world.client.calls == []
    net.agents({AT: SSH})
    everybody = await net.service.who_reaches(ADMIN, NEW, 22, everybody=True)
    assert everybody.kind == "direct" and [look.name for look in everybody.looks] == ["main", "he1", "ru1", "ru2"]


async def test_the_relays_are_asked_when_main_does_not_get_there(world: World, net: Net) -> None:
    net.agents({AT: SSH})
    stages: list[str] = []
    report = await net.service.who_reaches(ADMIN, "new.example.net", 22, on_stage=stages.append)
    assert (report.kind, report.way, report.ip) == ("through", world.hub.id, NEW) and stages == ["main", "relays"]
    assert {request for _, request, _ in world.client.requests()} == {f"tcp-probe targets={AT}"}


async def test_an_old_agent_a_silent_and_a_busy_relay_say_nothing(world: World, net: Net) -> None:
    await world.repo.record_agent_status(world.hub.id, {}, now="2026-11-18T00:00:00+00:00", agent_version="22")
    world.service._busy.add(world.ru2.id)
    world.client.errors = [_ssh_failure("ssh: connect to host x port 22: Connection timed out", via=None, target="x")]
    net.probes[world.ru1.id] = ProbeResult(ok=False, checked_at="", host="", tcp=False, level="down",
                                           agent=AgentCheck(ok=False, error_key="relay_ssh_tcp_timeout"))
    net.report = RuReport("ru1", (Check("direct", "vpn.example.com", False, "tcp"),), (), at=time.time())
    report = await net.service.who_reaches(ADMIN, NEW, 22)
    assert {look.name: look.answer for look in report.looks} == {"main": "timeout", "he1": "old", "ru1": "silent", "ru2": "busy"}
    assert report.kind == "alone" and report.looks[0].from_ru is False
    assert next(look for look in report.looks if look.name == "ru1").state == "cut_off"


async def test_an_old_check_from_russia_is_no_evidence(world: World, net: Net) -> None:
    """It said yes an hour ago; since then nobody in Russia could look, and all are silent now."""
    world.client.errors = [_ssh_failure("ssh: connect to host x port 22: Connection timed out", via=None, target="x")] * 9
    for age, kind, seen in ((60, "gone", True), (3600, "alone", None)):
        net.report = RuReport("ru1", (Check("direct", "vpn.example.com", True, ""),), (), at=time.time() - age)
        report = await net.service.who_reaches(ADMIN, NEW, 22)
        assert (report.kind, report.looks[0].from_ru) == (kind, seen)


async def test_every_address_of_a_name_is_looked_at(world: World, net: Net) -> None:
    dead = "192.0.2.99"
    net.names["new.example.net"] = [dead, NEW]
    net.main[AT] = TcpAnswer(True, True, ms=12)
    report = await net.service.who_reaches(ADMIN, "new.example.net", 22)
    assert (report.kind, report.ip) == ("direct", NEW) and world.client.calls == []
    # Only a relay gets to the second one.
    net.main.clear()
    net.agents({f"{dead}:22": NOTHING, AT: SSH})
    report = await net.service.who_reaches(ADMIN, "new.example.net", 22)
    assert (report.kind, report.way, report.ip) == ("through", world.hub.id, NEW)
    assert {request for _, request, _ in world.client.requests()} == {f"tcp-probe targets={dead}:22,{AT}"}
    # A relay in Russia gets to the other one: the address is the one the relay to go through sees.
    net.agents({f"{dead}:22": NOTHING, AT: SSH}, {f"{dead}:22": SSH, AT: NOTHING})
    report = await net.service.who_reaches(ADMIN, "new.example.net", 22)
    assert (report.way, report.ip) == (world.hub.id, NEW)
    # The other port is looked for at the address that refuses.
    net.main |= {AT: TcpAnswer(False, error="refused"), f"{NEW}:54321": TcpAnswer(True, True)}
    net.agents({f"{dead}:22": NOTHING, AT: NOTHING})
    report = await net.service.who_reaches(ADMIN, "new.example.net", 22)
    assert (report.kind, report.ip, report.other_port) == ("refused", NEW, 54321)


async def test_the_address_that_answered_is_the_one_to_connect_to(world: World, net: Net) -> None:
    net.main[AT] = TcpAnswer(True, True, ms=12)
    assert (await net.service.who_reaches(ADMIN, "new.example.net", 22)).target == "new.example.net"
    net.names["new.example.net"] = ["192.0.2.99", NEW]
    assert (await net.service.who_reaches(ADMIN, "new.example.net", 22)).target == NEW
    # Through a relay: its own look at the name could end elsewhere.
    net.main.clear()
    net.names["new.example.net"] = [NEW]
    net.agents({AT: SSH})
    report = await net.service.who_reaches(ADMIN, "new.example.net", 22)
    assert (report.kind, report.target) == ("through", NEW)
    # Nobody answered: the name as it was typed.
    net.agents({AT: NOTHING})
    assert (await net.service.who_reaches(ADMIN, "new.example.net", 22)).target == "new.example.net"


async def test_the_country_is_looked_up_beside_the_event_loop(world: World, net: Net) -> None:
    """The first look after an update of the base reads all of it."""
    threads: list[int] = []

    def country(_ip: str) -> str | None:
        threads.append(threading.get_ident())
        return None

    net.service._country = country
    net.main[AT] = TcpAnswer(True, True)
    await net.service.who_reaches(ADMIN, NEW, 22)
    assert threads and threading.get_ident() not in threads


async def test_an_agents_answer_is_not_trusted_to_have_a_shape(world: World, net: Net) -> None:
    net.agents({AT: ["x"]}, {}, {AT: {"tcp": "yes", "banner": 1, "error": {"a": 1}, "ms": "9"}})
    report = await net.service.who_reaches(ADMIN, NEW, 22)
    assert {look.answer for look in report.looks[1:]} == {"silent", "failed"}


async def test_a_port_that_refuses_is_looked_for_at_22_and_the_own_servers_port(world: World, net: Net) -> None:
    net.main |= {f"{NEW}:2222": TcpAnswer(False, error="refused"), f"{NEW}:54321": TcpAnswer(True, True)}
    net.agents({f"{NEW}:2222": NOTHING})
    report = await net.service.who_reaches(ADMIN, NEW, 2222)
    assert (report.kind, report.other_port) == ("refused", 54321) and net.asked == [f"{NEW}:2222", AT, f"{NEW}:54321"]
    assert "54321" in access_text(report) and "admin:rpair:7:port:54321" in _buttons(pairing_access_keyboard(report, 7))


async def test_a_refusal_only_a_relay_saw_is_looked_into_from_there(world: World, net: Net) -> None:
    refused, late = {"tcp": False, "error": "refused"}, {f"{NEW}:2222": NOTHING}
    net.agents({f"{NEW}:2222": refused}, late, late, {AT: SSH, f"{NEW}:54321": NOTHING})
    report = await net.service.who_reaches(ADMIN, NEW, 2222)
    assert (report.kind, report.other_port) == ("refused", 22)
    assert world.client.requests()[-1][:2] == (HUB_IP, f"tcp-probe targets={AT},{NEW}:54321")


async def test_a_name_that_leads_nowhere_and_a_relay_is_not_asked_about_itself(world: World, net: Net) -> None:
    assert (await net.service.who_reaches(ADMIN, "gone.example.net", 22)).kind == "dns"
    net.agents({f"{RU_IP}:22": NOTHING})
    report = await net.service.who_reaches(ADMIN, RU_IP, 22, relay_id=world.ru1.id, everybody=True)
    assert [look.name for look in report.looks] == ["main", "he1", "ru2"] and report.kind == "gone"


async def test_no_more_than_six_relays_are_asked_and_both_sides_are(world: World, net: Net) -> None:
    for i in range(5):
        relay = await world._relay(f"far{i}", f"198.51.100.{20 + i}")
        await world.repo.set_location(relay.id, "external", now="2026-11-18T00:00:00+00:00", updated_by=None)
        await world.repo.record_agent_status(relay.id, {}, now="2026-11-18T00:00:00+00:00", agent_version="23")
    net.agents({AT: NOTHING})
    report = await net.service.who_reaches(ADMIN, NEW, 22)
    assert len(report.looks) == 7 and {"ru1", "ru2"} <= {look.name for look in report.looks}


# --------------------------------------------------------------------------- #
# The new relay through the one abroad
# --------------------------------------------------------------------------- #
async def _issue(world: World) -> int:
    return int((await world.service.issue_new(ADMIN, name="ru3", host="ru3.example.net", target_host="vpn.example.com")).pairing.id)


def _hello(world: World) -> None:
    world.client.answer("hello", AgentReply(0, {
        "ok": True, "protocol": 1, "agent": "23", "target_host": "vpn.example.com", "tcp": [443], "udp": [443],
        "egress": {"src": NEW, "dev": "eth0"}}, learned_host_key=RELAY_KEY))
    world.client.answer("status", AgentReply(0, {"ok": True, "check": {"rc": 0, "lines": []}}))


async def test_a_relay_only_he1_reaches_is_paired_and_kept_through_it(world: World) -> None:
    _hello(world)
    pairing = await _issue(world)
    probe = await world.service.probe_host_key(ADMIN, pairing, NEW, through=world.hub.id)
    assert probe.via == world.hub.id and [_open_of(r) if r != "jump-off" else r for r in _jump_requests(world)] == [AT, "jump-off"]
    outcome = await world.service.complete(ADMIN, pairing, confirmed=probe.tag)
    assert {c["via"].host if c["via"] else None for c in world.client.calls if c["host"] == NEW} == {HUB_IP}
    assert outcome.relay.via_hub and _open_of(_jump_requests(world)[-1]) == AT, "from now on it is one of those behind he1"
    assert world.outside == []


async def test_the_way_to_a_deleted_relay_is_forgotten(world: World) -> None:
    world.service._hops |= {world.ru1.id: world.hub.id, 900: world.hub.id}
    await world.service.refresh_catalog()
    assert world.service._hops == {world.ru1.id: world.hub.id}


async def test_a_relay_main_reaches_goes_directly_even_with_the_names_at_a_spare(world: World) -> None:
    await world.mode(True)
    _hello(world)
    probe = await world.service.probe_host_key(ADMIN, await _issue(world), NEW, through=0)
    assert probe.via == 0 and [c["via"] for c in world.client.calls if c["host"] == NEW] == [None]


@pytest.mark.parametrize("step", ["host_key", "hello"])
async def test_the_address_is_closed_after_a_failure(world: World, step: str) -> None:
    _hello(world)
    pairing = await _issue(world)
    if step == "host_key":
        world.client.replies["status"] = [AgentReply(0, {})]
        real = world.client.call

        async def call(where: str, port: int, request: str, **kwargs: Any) -> AgentReply:
            reply = await real(where, port, request, **kwargs)
            if where == NEW:
                raise _ssh_failure(f"root@{NEW}: Permission denied (publickey).", via=None, target=AT)
            return reply

        world.client.call = call  # type: ignore[method-assign]
        with pytest.raises(ServiceError) as caught:
            await world.service.probe_host_key(ADMIN, pairing, NEW, through=world.hub.id)
        assert caught.value.key == "relay_ssh_key_refused"
    else:
        probe = await world.service.probe_host_key(ADMIN, pairing, NEW, through=world.hub.id)
        world.client.answer("hello", AgentReply(3, {"ok": False, "error": "token does not match"}))
        with pytest.raises(ServiceError):
            await world.service.complete(ADMIN, pairing, confirmed=probe.tag)
    assert _jump_requests(world)[-1] == "jump-off" and world.service._jump_pairing == set()


# --------------------------------------------------------------------------- #
# The screens
# --------------------------------------------------------------------------- #
def _services(world: World, net: Net) -> Any:
    return SimpleNamespace(users=_Users(), relays=world.service, relay_access=net.service, totp=FakeTotp())


async def test_the_address_is_checked_and_the_way_is_said(world: World, net: Net) -> None:
    services, state, pairing = _services(world, net), fsm(), await _issue(world)
    await ui.relay_connect(Callback(f"admin:rpair:{pairing}:go"), state, services)  # type: ignore[arg-type]
    net.agents({AT: SSH})
    _hello(world)
    typed = Msg(NEW)
    await ui.relay_connect_address(typed, state, services)  # type: ignore[arg-type]
    shown = typed.shown
    assert "Подключаюсь через relay <b>he1</b>" in shown and "Ключ хоста relay" in shown and await state.get_state() is None
    kept = world.service.host_key_probe(pairing)
    assert kept is not None and kept.via == world.hub.id


async def test_a_name_with_two_addresses_is_paired_at_the_one_that_answers(world: World, net: Net) -> None:
    services, state, pairing = _services(world, net), fsm(), await _issue(world)
    await ui.relay_connect(Callback(f"admin:rpair:{pairing}:go"), state, services)  # type: ignore[arg-type]
    net.names["new.example.net"] = ["192.0.2.99", NEW]
    net.main[AT] = TcpAnswer(True, True, ms=12)
    _hello(world)
    await ui.relay_connect_address(Msg("new.example.net"), state, services)  # type: ignore[arg-type]
    kept = world.service.host_key_probe(pairing)
    assert kept is not None and (kept.ssh_host, kept.via) == (NEW, 0)


async def test_nobody_reaches_it_then_another_port_and_again(world: World, net: Net) -> None:
    services, state, pairing = _services(world, net), fsm(), await _issue(world)
    await ui.relay_connect(Callback(f"admin:rpair:{pairing}:go"), state, services)  # type: ignore[arg-type]
    net.agents({AT: NOTHING})
    typed = Msg(NEW)
    await ui.relay_connect_address(typed, state, services)  # type: ignore[arg-type]
    assert "Сервер не отвечает никому" in typed.shown and "На серверах ничего не изменено" in typed.shown
    assert _buttons(typed.answers[-1].markups[-1]) == [
        f"admin:rpair:{pairing}:again", f"admin:rpair:{pairing}:port", f"admin:rpair:{pairing}:go", "admin:relays"]
    await ui.relay_connect_port(Callback(f"admin:rpair:{pairing}:port"), state, services)  # type: ignore[arg-type]
    assert await state.get_state() == AdminRelayStates.pair_port.state
    wrong = Msg("70000")
    await ui.relay_connect_port_typed(wrong, state, services)  # type: ignore[arg-type]
    assert "Не подходит как SSH-порт" in wrong.shown and await state.get_state() == AdminRelayStates.pair_port.state
    net.agents({f"{NEW}:2222": NOTHING})
    await ui.relay_connect_port_typed(Msg("2222"), state, services)  # type: ignore[arg-type]
    assert net.asked[-1] == f"{NEW}:2222"
    # It came up meanwhile.
    net.main[f"{NEW}:2222"] = TcpAnswer(True, True)
    _hello(world)
    again = Callback(f"admin:rpair:{pairing}:again")
    await ui.relay_connect_again(again, state, services)  # type: ignore[arg-type]
    assert "Идём напрямую" in again.message.shown and f"{NEW}:2222" in again.message.shown


async def test_the_port_that_answers_is_one_press_away_and_a_lost_address_is_asked_anew(world: World, net: Net) -> None:
    services, state, pairing = _services(world, net), fsm(), await _issue(world)
    await state.update_data(relay_pairing=pairing, relay_address=f"{NEW}:2222")
    net.main[f"{NEW}:54321"] = TcpAnswer(True, True)
    _hello(world)
    press = Callback(f"admin:rpair:{pairing}:port:54321")
    await ui.relay_connect_again(press, state, services)  # type: ignore[arg-type]
    assert f"{NEW}:54321" in press.message.shown
    lost = Callback(f"admin:rpair:{pairing}:again")
    await ui.relay_connect_again(lost, state, services)  # type: ignore[arg-type]
    assert await state.get_state() == AdminRelayStates.pair_address.state and "Отправьте адрес relay" in lost.message.shown


async def test_the_card_shows_everybody_and_offers_the_way_through(world: World, net: Net) -> None:
    services = _services(world, net)
    net.agents({f"{RU_IP}:22": SSH})
    press = Callback(f"admin:relay:{world.ru1.id}:access")
    await ui.relay_access_check(press, services)  # type: ignore[arg-type]
    text = press.message.shown
    assert "❌ main" in text and "✅ he1 — SSH отвечает, 40 мс" in text and "✅ ru2 (РФ)" in text and "проходит через relay <b>he1</b>" in text
    assert _buttons(press.message.markups[-1])[0] == f"admin:relay:{world.ru1.id}:ag:hub"
    assert RU2_IP not in text and replace(world.ru1).via_hub is False
