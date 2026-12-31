"""scripts/vpn-relay-failover — an internal relay chooses its upstream itself.

docs/failover.md. Three layers, each without a network beyond loopback:

* ``decide`` — the state machine as a pure function: N failures in a row within T, the
  switch by priority, stickiness, the minimum interval, no switch while the relay's OWN
  network is broken or for failures of a main that was down for everybody, the automatic
  return (off by default);
* ``one_pass`` — a relay whose upstreams a test turns on and off, pass by pass, and the
  commands it runs (vpn-relay-apply failover-set / failover-clear);
* the probe against a real TLS server on loopback: a body cut half-way, a wrong
  certificate, a closed 2096.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import socket
import ssl
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from test_vpn_relay_apply import _make_ca_and_leaf

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "scripts" / "vpn-relay-failover"
SNI = "www.example.com"

pytestmark = pytest.mark.timeout(60)


def _load(name: str = "vpn_relay_failover_under_test") -> ModuleType:
    loader = SourceFileLoader(name, str(HELPER))
    spec = spec_from_loader(loader.name, loader)
    assert spec is not None
    module = module_from_spec(spec)
    sys.modules[name] = module  # dataclasses look the module up
    loader.exec_module(module)
    return module


fo = _load()
MAIN_IP, HE_IP, NL_IP = "203.0.113.43", "192.0.2.77", "192.0.2.88"


def _config(**changes: Any) -> Any:
    values: dict[str, Any] = {"sni": SNI, "fails": 3, "window": 180, "interval": 600, "return_after": 0,
                              "backups": (("he2", HE_IP), ("nl1", NL_IP))}
    return fo.Config(**{**values, **changes})


def _up(ident: str, ip: str, ok: bool) -> Any:
    return fo.Upstream(ident, ip, ok)


# --------------------------------------------------------------------------- #
# decide
# --------------------------------------------------------------------------- #
class Machine:
    """decide() over time: what is alive is a set of ids."""

    def __init__(self, cfg: Any) -> None:
        self.cfg = cfg
        self.now = 1_000_000
        self.current = "main"
        self.memory = fo.Memory()
        self.ips = {"main": MAIN_IP, "he2": HE_IP, "nl1": NL_IP}
        self.switches: list[tuple[int, str, str]] = []

    def step(self, alive: set[str], *, net: str = "ok", after: int = 30) -> Any:
        self.now += after
        ups = {i: _up(i, self.ips[i], i in alive) for i in self.ips}
        others = [u for i, u in ups.items() if i != self.current]
        decision = fo.decide(self.cfg, self.memory, self.now, current=ups[self.current], others=others, net=net)
        auto = self.memory.auto_at
        fails, cut_off = decision.fails, decision.cut_off
        if decision.to is not None:
            self.switches.append((self.now, decision.to.ident, decision.reason))
            self.current, auto, fails, cut_off = decision.to.ident, self.now, (), ()
        self.memory = fo.Memory(fails=fails, cut_off=cut_off, auto_at=auto, main_ok_since=decision.main_ok_since)
        return decision


ALL = {"main", "he2", "nl1"}


def test_n_failures_in_a_row_then_one_switch_by_priority() -> None:
    m = Machine(_config())
    assert [m.step(ALL - {"main"}).status for _ in range(3)] == ["failing", "failing", "switch"]
    assert [(i, r) for _, i, r in m.switches] == [("he2", "dead")]


def test_a_success_in_between_starts_the_count_again() -> None:
    m = Machine(_config())
    for alive in (set(), set(), ALL, set(), set()):
        m.step({"he2"} | alive)
    assert m.switches == [] and m.current == "main"
    m.step({"he2"})
    assert m.current == "he2"


def test_failures_outside_the_window_do_not_add_up() -> None:
    """A relay whose timer was stopped for an hour between two failures."""
    m = Machine(_config(window=180))
    m.step({"he2"})
    m.step({"he2"}, after=100)
    m.step({"he2"}, after=100)  # the first one is 200 s old
    assert m.current == "main"
    m.step({"he2"})
    assert m.current == "he2"


def test_the_choice_is_sticky_when_main_is_back() -> None:
    m = Machine(_config())
    for _ in range(3):
        m.step({"he2"})
    assert m.current == "he2"
    for _ in range(500):
        m.step(ALL)
    assert m.current == "he2" and len(m.switches) == 1


def test_main_is_the_first_choice_when_the_backup_dies() -> None:
    m = Machine(_config())
    for _ in range(3):
        m.step({"he2"})
    for _ in range(30):
        m.step(ALL)
    for _ in range(3):
        m.step({"main", "nl1"})
    assert [i for _, i, _ in m.switches] == ["he2", "main"]


def test_the_admins_order_decides_between_backups() -> None:
    m = Machine(_config(backups=(("nl1", NL_IP), ("he2", HE_IP))))
    m.ips = {"main": MAIN_IP, "nl1": NL_IP, "he2": HE_IP}
    for _ in range(3):
        m.step({"he2", "nl1"})
    assert m.current == "nl1"


def test_two_switches_are_at_least_the_interval_apart() -> None:
    m = Machine(_config(interval=600))
    for _ in range(3):
        m.step({"he2", "nl1"})
    first = m.switches[0][0]
    seen = set()
    while len(m.switches) < 2:
        seen.add(m.step({"nl1"}).status)
        assert m.now < first + 2000, "it never switched"
    assert m.switches[1][0] - first >= 600 and "waiting" in seen
    assert m.current == "nl1"


@pytest.mark.parametrize("net", ["dns", "egress"])
def test_the_relays_own_broken_network_never_switches(net: str) -> None:
    m = Machine(_config())
    m.step({"he2"})
    m.step({"he2"})
    for _ in range(50):
        decision = m.step({"he2"}, net=net)
        assert decision.status == "network" and decision.to is None and decision.fails == ()
    assert m.current == "main"
    # Its own network is back, main is still dead: a full count again.
    assert [m.step({"he2"}).status for _ in range(3)] == ["failing", "failing", "switch"]


def test_nothing_alive_changes_nothing_and_a_revival_needs_a_full_count() -> None:
    """What failed while EVERY upstream was dead (main down: the backups forward to it) is no
    evidence that main is cut off."""
    m = Machine(_config())
    assert [m.step(set()).status for _ in range(5)] == ["failing", "failing", "dead", "dead", "dead"]
    assert m.current == "main"
    assert [m.step({"nl1"}).status for _ in range(3)] == ["failing", "failing", "switch"]
    assert m.current == "nl1"


@pytest.mark.parametrize("down", [2, 3, 10])
def test_a_reboot_of_main_moves_nobody(down: int) -> None:
    """Main is down for everybody, then comes up between the probe of main and the probe of he2:
    two passes before it («failing») or many («dead»), it is no switch."""
    m = Machine(_config(return_after=21600))
    for _ in range(down):
        m.step(set())
    decision = m.step({"he2"})
    assert (decision.status, decision.to) == ("failing", None) and len(decision.cut_off) == 1
    assert m.step(ALL).status == "ok" and m.switches == [] and m.memory.cut_off == ()


def test_a_pass_with_everything_dead_starts_the_count_of_the_cut_again() -> None:
    m = Machine(_config())
    m.step({"he2"})
    m.step({"he2"})
    assert m.step(set()).status == "dead", "three failures in a row, and nobody lives"
    assert [m.step({"he2"}).status for _ in range(3)] == ["failing", "failing", "switch"]


def test_the_count_of_the_cut_goes_on_while_the_interval_holds_the_switch() -> None:
    m = Machine(_config(interval=600))
    for _ in range(3):
        m.step({"he2", "nl1"})
    while m.now - m.switches[0][0] < 570:
        m.step({"nl1"})
    assert m.memory.cut_off and m.step({"nl1"}).status == "switch", "at once when the interval is over"


def test_a_candidate_at_the_same_address_is_no_candidate() -> None:
    """Main's own name points at the spare: the bot moved it there."""
    m = Machine(_config())
    m.ips = {"main": HE_IP, "he2": HE_IP, "nl1": NL_IP}
    for _ in range(3):
        m.step({"he2", "nl1"})
    assert m.current == "nl1"


def test_the_automatic_return_waits_for_a_stable_main() -> None:
    m = Machine(_config(return_after=1800))
    for _ in range(3):
        m.step({"he2"})
    back = m.now
    while m.now < back + 900:
        m.step(ALL)
    m.step({"he2"})  # main fails once: its stable run starts again
    again = m.now
    while m.current == "he2":
        m.step(ALL)
        assert m.now < again + 4000
    assert m.switches[-1][1:] == ("main", "return") and m.now - again >= 1800


def test_a_clock_that_went_back_does_not_hold_the_switch_for_ever() -> None:
    cfg = _config()
    memory = fo.Memory(fails=(500, 530), cut_off=(500, 530), auto_at=9_000_000)
    decision = fo.decide(cfg, memory, 560, current=_up("main", MAIN_IP, False), others=[_up("he2", HE_IP, True)])
    assert decision.status == "switch"


def test_an_upstream_taken_off_the_list_is_left_at_once() -> None:
    decision = fo.decide(_config(backups=()), fo.Memory(auto_at=999), 1000, current=_up("he2", HE_IP, True),
                         others=[_up("main", MAIN_IP, True)], known=False)
    assert decision.to.ident == "main" and decision.reason == "removed"
    stay = fo.decide(_config(backups=()), fo.Memory(), 1000, current=_up("he2", HE_IP, True),
                     others=[_up("main", MAIN_IP, False)], known=False)
    assert stay.to is None, "main is dead: the relay keeps what works"


# --------------------------------------------------------------------------- #
# A pass over a fake host
# --------------------------------------------------------------------------- #
class FakeRelay:
    """The files a pass reads (re-rooted), the upstreams that are alive, and
    vpn-relay-apply as far as the failover sees it."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(fo, "_ROOT", str(root))
        self.root = root
        self.alive = {MAIN_IP, HE_IP, NL_IP}
        self.names = {"main.example.com": [MAIN_IP], "he2.example.com": [HE_IP], "nl1.example.com": [NL_IP]}
        self.live = MAIN_IP
        self.net = "ok"
        self.now = 1_000_000.0
        self.apply_fails = ""
        self.probed: list[str] = []
        # Called with every probe, before its answer: the world changes between two probes.
        self.on_probe: Callable[[str], None] = lambda ip: None
        self.calls: list[list[str]] = []
        self.file("/opt/vpn-service/.env").write_text(
            "RELAY_UPSTREAM_HOST=main.example.com\nRELAY_FORWARD_TCP_PORTS=443,2096,31337\nRELAY_OPTIONAL_TCP_PORTS=31337\n", encoding="utf-8")
        self.host = fo.Host(probe=self._probe, resolve=lambda n: [n] if n[0].isdigit() else list(self.names.get(n, [])),
                            clock=lambda: self.now)
        monkeypatch.setattr(self.host, "run", self._run)

    def file(self, path: str) -> Path:
        out = Path(str(self.root) + path)
        out.parent.mkdir(parents=True, exist_ok=True)
        return out

    def _probe(self, ip: str, sni: str, what: Any) -> dict[str, Any]:
        assert sni == SNI and what.needed == (2096,) and what.optional == (31337,)
        self.on_probe(ip)
        self.probed.append(ip)
        ok = ip in self.alive
        return {"ok": ok, "stage": "" if ok else "tls", "error": "" if ok else "timed out", "ports": {}, "udp": ok, "ms": 5}

    def _run(self, argv: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
        def done(rc: int = 0, out: str = "", err: str = "") -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(list(argv), rc, out, err)

        name, args = Path(argv[0]).name, list(argv[1:])
        if name == "nft":
            return done(out=f"tcp dport 443 counter dnat to {self.live}:443\nudp dport 443 counter dnat to {self.live}:443\n")
        if name == "vpn-relay-netcheck":
            return done({"ok": 0, "dns": 3, "egress": 4}[self.net], json.dumps({"result": self.net}))
        assert name == "vpn-relay-apply"
        self.calls.append(args)
        if self.apply_fails:
            return done(6, err=f"[vpn-relay-apply] {self.apply_fails}\n")
        target = self.file("/etc/vpn-relay/failover.target")
        if args[0] == "failover-set":
            target.write_text(f"id={args[1]}\nipv4={args[2]}\nat=1\n", encoding="utf-8")
            self.live = args[2]
        elif args[0] == "failover-clear":
            target.unlink(missing_ok=True)
            self.live = self.names["main.example.com"][0]
        elif args[0] == "resolve" and self.live not in self.names["main.example.com"]:
            self.live = self.names["main.example.com"][0]
        return done()

    def call(self, *args: str) -> tuple[int, dict[str, Any]]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = fo.main(list(args), self.host)
        return rc, json.loads(out.getvalue())

    def enable(self, *extra: str) -> dict[str, Any]:
        rc, data = self.call("set", f"sni={SNI}", "via=he2@he2.example.com,nl1@nl1.example.com", *extra)
        assert rc == 0, data
        self.calls.clear()
        self.probed.clear()
        return data

    def tick(self, seconds: float = 30) -> dict[str, Any]:
        self.now += seconds
        rc, data = self.call("run")
        assert rc == 0 and data["ok"], data
        state: dict[str, Any] = data["state"]
        assert json.loads(self.file("/var/lib/vpn-relay/failover.json").read_text(encoding="utf-8")) == state
        return state


@pytest.fixture
def relay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeRelay:
    return FakeRelay(tmp_path, monkeypatch)


def test_without_a_config_a_pass_does_nothing(relay: FakeRelay) -> None:
    rc, data = relay.call("run")
    assert rc == 0 and data == {"ok": True, "enabled": False}
    assert not relay.probed and not relay.calls


def test_main_dies_and_every_port_moves_once(relay: FakeRelay) -> None:
    relay.enable()
    relay.alive -= {MAIN_IP}
    assert [relay.tick()["status"] for _ in range(2)] == ["failing", "failing"]
    assert relay.calls == []
    state = relay.tick()
    assert relay.calls == [["failover-set", "he2", HE_IP]]
    assert state["current"] == "he2" and state["status"] == "ok"
    assert state["last_switch"] == {"at": int(relay.now), "from": "main", "to": "he2", "reason": "dead", "auto": True,
                                    "stage": "tls", "error": "timed out"}
    relay.alive |= {MAIN_IP}
    for _ in range(100):
        state = relay.tick()
    assert len(relay.calls) == 1 and state["current"] == "he2"
    assert state["upstreams"]["main"]["ok"] is True, "the admin sees that main is back"


def test_a_reboot_of_main_leaves_the_relay_where_it_is(relay: FakeRelay) -> None:
    """The external relays forward to main: with it every upstream dies, and lives again. The pass
    that falls on the moment probes main (dead yet), then he2 (alive already)."""
    relay.enable("return=21600")
    relay.alive = set()
    assert [relay.tick()["status"] for _ in range(4)] == ["failing", "failing", "dead", "dead"]

    def boots(ip: str) -> None:
        if ip != MAIN_IP:
            relay.alive = {HE_IP, NL_IP}

    relay.on_probe = boots
    state = relay.tick()
    assert (state["status"], state["current"], len(state["cut_off"])) == ("failing", "main", 1)
    relay.on_probe = lambda ip: None
    relay.alive = {MAIN_IP, HE_IP, NL_IP}
    state = relay.tick()
    assert (state["status"], state["cut_off"], state["last_switch"]) == ("ok", [], None) and relay.calls == []


def test_main_that_answers_the_second_look_is_not_left(relay: FakeRelay) -> None:
    relay.enable()
    relay.alive -= {MAIN_IP}
    relay.tick()
    relay.tick()
    looks: list[str] = []

    def up(ip: str) -> None:
        if ip == MAIN_IP and looks.count(MAIN_IP) == 1:
            relay.alive |= {MAIN_IP}
        looks.append(ip)

    relay.on_probe = up
    state = relay.tick()
    assert looks[0] == looks[-1] == MAIN_IP and looks.count(MAIN_IP) == 2, "once more, after the others"
    assert relay.calls == [] and relay.live == MAIN_IP
    assert (state["status"], state["current"], state["last_switch"], state["auto_at"]) == ("ok", "main", None, None)
    assert state["fails"] == state["cut_off"] == [] and state["main_ok_since"] == int(relay.now)
    assert state["upstreams"]["main"]["ok"] is True, "the report says what the second look saw"


def test_a_state_of_an_older_release_is_an_empty_count(relay: FakeRelay) -> None:
    """Updated in the middle of an outage: the failures it wrote do not say who else lived then."""
    relay.enable()
    relay.alive -= {MAIN_IP}
    relay.tick()
    relay.tick()
    path = relay.file("/var/lib/vpn-relay/failover.json")
    state = json.loads(path.read_text(encoding="utf-8"))
    del state["cut_off"]
    path.write_text(json.dumps(state), encoding="utf-8")
    assert [relay.tick()["current"] for _ in range(3)] == ["main", "main", "he2"]
    for junk in ("x", 7, {"a": 1}, [None, "1"], None):
        path.write_text(json.dumps({**state, "current": "he2", "cut_off": junk}), encoding="utf-8")
        assert relay.tick()["status"] == "ok", junk


def test_the_upstreams_nobody_uses_are_probed_rarely(relay: FakeRelay) -> None:
    relay.enable()
    for _ in range(9):
        relay.tick()
    assert relay.probed == [MAIN_IP] * 9
    relay.tick(60)
    assert set(relay.probed[9:]) == {MAIN_IP, HE_IP, NL_IP}


def test_a_failure_asks_the_relays_own_network_first(relay: FakeRelay) -> None:
    relay.enable()
    relay.alive -= {MAIN_IP}
    relay.net = "egress"
    for _ in range(10):
        state = relay.tick()
    assert relay.calls == [] and state["status"] == "network" and state["net"] == "egress" and state["fails"] == []


def test_a_switch_nft_refuses_is_reported_and_tried_again(relay: FakeRelay) -> None:
    relay.enable()
    relay.alive -= {MAIN_IP}
    relay.apply_fails = "nft rejected the table"
    for _ in range(3):
        state = relay.tick()
    assert state["status"] == "switch_failed" and "nft rejected" in state["error"] and state["current"] == "main"
    assert state["last_switch"] is None and state["auto_at"] is None
    relay.apply_fails = ""
    assert relay.tick()["current"] == "he2"


def test_the_return_by_hand(relay: FakeRelay) -> None:
    relay.enable()
    relay.alive -= {MAIN_IP}
    for _ in range(3):
        relay.tick()
    relay.calls.clear()
    rc, data = relay.call("return")
    assert rc == 4 and data["reason"] == "main_dead" and relay.calls == [], "main is still dead"
    relay.alive |= {MAIN_IP}
    rc, data = relay.call("return")
    assert rc == 0 and relay.calls == [["failover-clear"]]
    assert data["state"]["current"] == "main" and data["state"]["last_switch"]["auto"] is False
    assert relay.tick()["current"] == "main"


def test_a_pin_changes_the_word_and_not_the_way(relay: FakeRelay) -> None:
    """The bot had pointed main's NAME at he2: the relay called it «main». Once it calls the
    upstream by its own name, main's name may become another one and nobody moves."""
    relay.names["main.example.com"] = [HE_IP]
    relay.live = HE_IP
    relay.enable("return=1800")
    assert relay.tick()["current"] == "main"
    rc, data = relay.call("pin", "nl1")
    assert (rc, data["reason"]) == (4, "elsewhere") and relay.calls == [], "it goes through he2, not nl1"
    for wrong in ((), ("main",), ("he9",), ("he2", "nl1")):
        assert relay.call("pin", *wrong)[0] == 2 and relay.calls == []
    rc, data = relay.call("pin", "he2")
    assert rc == 0 and (data["state"]["current"], data["state"]["ip"]) == ("he2", HE_IP)
    assert relay.calls == [["failover-set", "he2", HE_IP]] and relay.live == HE_IP
    assert relay.call("pin", "he2")[0] == 0 and len(relay.calls) == 1, "said twice, done once"
    # Main's name is main's again: back by the ordinary rule — after a full run of good probes.
    relay.names["main.example.com"] = [MAIN_IP]
    start = relay.now
    while relay.live == HE_IP:
        assert relay.tick(60)["status"] in ("ok", "switch") and relay.now < start + 4000
    assert relay.live == MAIN_IP and relay.now - start >= 1800


def test_the_stable_run_of_main_belongs_to_its_address(relay: FakeRelay) -> None:
    relay.enable("return=1800")
    relay.alive -= {MAIN_IP}
    for _ in range(3):
        relay.tick()
    relay.alive |= {MAIN_IP}
    for _ in range(20):
        relay.tick(60)
    before = relay.tick(60)["main_ok_since"]
    relay.names["main.example.com"] = [NL_IP]
    after = relay.tick(400)
    assert after["current"] == "he2" and after["main_ok_since"] > before, "another address proves itself from the start"


def test_a_pin_without_the_failover_is_refused(relay: FakeRelay) -> None:
    assert relay.call("pin", "he2")[0] == 2


def test_the_deep_probe_asks_for_the_data_of_an_upstreams(relay: FakeRelay, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[int] = []
    monkeypatch.setattr(fo, "https", lambda *a, transfer, **k: asked.append(transfer) or 200)
    target = f"main.example.com:443/{SNI}"
    assert relay.call("probe", target)[0] == relay.call("probe", "deep", target)[0] == 0
    assert asked == [0, fo.TRANSFER_BYTES] and fo.TRANSFER_BYTES == 32 * 1024
    assert relay.call("probe", "deep")[0] == 2 and relay.call("probe", "deeper", target)[0] == 2


# ── the drill: through a backup on purpose, back by itself ──


def test_a_drill_goes_there_and_the_timer_brings_it_back(relay: FakeRelay) -> None:
    relay.enable()
    rc, data = relay.call("drill", "he2", "120")
    began = int(relay.now)
    assert rc == 0 and relay.calls == [["failover-set", "he2", HE_IP]] and relay.live == HE_IP
    assert data["state"]["current"] == "he2" and data["state"]["last_switch"]["reason"] == "drill"
    assert data["state"]["last_switch"]["auto"] is False, "not a switch the relay had to make: no alert, no pause"
    for _ in range(3):
        state = relay.tick()
        assert state["current"] == "he2" and state["drill"]["ended"] is None
    state = relay.tick()
    assert (relay.live, state["current"]) == (MAIN_IP, "main")
    drill = state["drill"]
    assert (drill["at"], drill["ended"], drill["why"], drill["udp"], drill["ms"]) == (began, began + 120, "time", True, 5)
    # Main dies right after it: the relay leaves as fast as ever, no pause is counted from the drill.
    relay.alive -= {MAIN_IP}
    assert [relay.tick()["current"] for _ in range(3)] == ["main", "main", "he2"]


def test_a_drill_ends_at_the_first_failure_of_the_backup(relay: FakeRelay) -> None:
    relay.enable()
    relay.call("drill", "he2", "120")
    relay.alive -= {HE_IP}
    state = relay.tick()
    assert relay.live == MAIN_IP and state["current"] == "main"
    assert (state["drill"]["why"], state["drill"]["stage"]) == ("backup", "tls")


def test_main_dead_at_the_end_of_a_drill_makes_the_backup_the_real_way(relay: FakeRelay) -> None:
    relay.enable()
    relay.call("drill", "he2", "60")
    relay.alive -= {MAIN_IP}
    state = relay.tick(90)
    assert relay.live == HE_IP and state["drill"]["ended"] is None, "main is waited for"
    state = relay.tick(300)
    assert relay.live == HE_IP and state["drill"]["why"] == "main_dead" and state["current"] == "he2"
    assert (state["last_switch"]["auto"], state["last_switch"]["reason"]) == (True, "dead")


def test_a_drill_main_comes_back_for_in_time(relay: FakeRelay) -> None:
    relay.enable()
    relay.call("drill", "he2", "60")
    relay.alive -= {MAIN_IP}
    relay.tick(90)
    relay.alive |= {MAIN_IP}
    state = relay.tick()
    assert relay.live == MAIN_IP and state["drill"]["why"] == "time"


def test_the_return_by_hand_ends_a_drill(relay: FakeRelay) -> None:
    relay.enable()
    relay.call("drill", "he2", "300")
    rc, data = relay.call("return")
    assert rc == 0 and relay.live == MAIN_IP and data["state"]["drill"]["why"] == "stopped"
    assert relay.tick()["drill"]["why"] == "stopped"


@pytest.mark.parametrize(("dead", "reason"), [(MAIN_IP, "main_dead"), (HE_IP, "backup_dead")])
def test_a_drill_does_not_begin_with_a_dead_server(relay: FakeRelay, dead: str, reason: str) -> None:
    relay.enable()
    relay.alive -= {dead}
    rc, data = relay.call("drill", "he2", "120")
    assert rc == 4 and (data["reason"], data["stage"]) == (reason, "tls")
    assert relay.calls == [] and relay.live == MAIN_IP


def test_a_drill_that_could_not_switch_is_over_at_once(relay: FakeRelay) -> None:
    relay.enable()
    relay.apply_fails = "nft: Operation not permitted"
    rc, data = relay.call("drill", "he2", "120")
    assert rc == 4 and data["reason"] == "switch_failed"
    state = json.loads(relay.file("/var/lib/vpn-relay/failover.json").read_text(encoding="utf-8"))
    assert state["drill"]["why"] == "not_started" and state["current"] == "main"


def test_a_drill_only_from_main_and_only_with_the_failover(relay: FakeRelay) -> None:
    assert relay.call("drill", "he2", "120")[0] == 2
    relay.enable()
    for args in (("fr9", "120"), ("he2",), ("he2", "59"), ("he2", "301"), ("he2", "x")):
        assert relay.call("drill", *args)[0] == 2, args
    relay.alive -= {MAIN_IP}
    for _ in range(3):
        relay.tick()
    relay.calls.clear()
    rc, data = relay.call("drill", "nl1", "120")
    assert rc == 4 and data["reason"] == "elsewhere" and relay.calls == []


def test_a_clock_that_moved_back_ends_a_drill(relay: FakeRelay) -> None:
    relay.enable()
    relay.call("drill", "he2", "120")
    state = relay.tick(-5000)
    assert relay.live == MAIN_IP and state["drill"]["why"] == "time"


def test_off_goes_back_and_forgets(relay: FakeRelay) -> None:
    relay.enable()
    relay.alive -= {MAIN_IP}
    for _ in range(3):
        relay.tick()
    relay.apply_fails = "nft rejected the table"
    rc, data = relay.call("off")
    assert rc == 4 and relay.file("/etc/vpn-relay/failover.json").exists(), "a backup nobody watches would be worse"
    relay.apply_fails = ""
    rc, data = relay.call("off")
    assert rc == 0 and data == {"ok": True, "enabled": False} and relay.live == MAIN_IP
    assert not relay.file("/etc/vpn-relay/failover.json").exists()
    assert not relay.file("/var/lib/vpn-relay/failover.json").exists()


def test_a_new_config_without_the_current_upstream_leaves_it(relay: FakeRelay) -> None:
    relay.enable()
    relay.alive -= {MAIN_IP}
    for _ in range(3):
        relay.tick()
    auto = relay.now
    relay.calls.clear()
    rc, data = relay.call("set", f"sni={SNI}", "via=nl1@nl1.example.com")
    assert rc == 0 and relay.calls == [["failover-set", "nl1", NL_IP]], "main is dead, nl1 is alive"
    assert data["state"]["last_switch"]["reason"] == "removed" and data["state"]["auto_at"] == int(auto)


def test_mains_new_address_is_followed_before_main_is_called_dead(relay: FakeRelay) -> None:
    relay.enable()
    relay.names["main.example.com"] = ["203.0.113.99"]
    relay.alive = {"203.0.113.99", HE_IP}
    state = relay.tick()
    assert relay.calls == [["resolve"]] and relay.live == "203.0.113.99"
    assert state["status"] == "ok" and state["ip"] == "203.0.113.99"


def test_a_name_that_stops_resolving_keeps_its_last_address(relay: FakeRelay) -> None:
    relay.enable()
    relay.names = {}
    relay.alive -= {MAIN_IP}
    for _ in range(3):
        state = relay.tick()
    assert state["current"] == "he2" and relay.live == HE_IP


@pytest.mark.parametrize(
    "args",
    [(), ("bogus",), ("run", "x"), ("off", "x"), ("set",), ("set", "sni=1.2.3.4"), ("set", "sni=www.example.com", "fails=1"),
     ("set", "sni=www.example.com", "fails=5", "window=100"), ("set", "sni=www.example.com", "return=5"),
     ("set", "sni=www.example.com", "via=main@1.2.3.4"), ("set", "sni=www.example.com", "via=he2@127.0.0.1"),
     ("set", "sni=www.example.com", "via=a@192.0.2.1,a@192.0.2.2"),
     ("set", "sni=www.example.com", "via=" + ",".join(f"r{i}@192.0.2.{i}" for i in range(1, 7))),
     ("set", "sni=www.example.com", "sni=www.example.com"), ("probe",), ("probe", "192.0.2.1:0/www.example.com"),
     ("probe", "http://x/")],
)
def test_refused_arguments_change_nothing(relay: FakeRelay, args: tuple[str, ...]) -> None:
    rc, data = relay.call(*args)
    assert rc == 2 and data["ok"] is False
    assert not relay.file("/etc/vpn-relay/failover.json").exists() and not relay.calls


def test_a_second_pass_at_the_same_time_steps_aside(relay: FakeRelay) -> None:
    relay.enable()
    with fo.exclusive(0):
        rc, data = relay.call("run")
    assert rc == 0 and data["reason"] == "busy" and not relay.probed


# --------------------------------------------------------------------------- #
# The probe on loopback
# --------------------------------------------------------------------------- #
class Site:
    """A TLS server on 127.0.0.1; ``serve`` gets the accepted TLS socket."""

    def __init__(self, cert: tuple[Path, Path], serve: Callable[[ssl.SSLSocket], None]) -> None:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(*cert)
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.port = int(self.sock.getsockname()[1])
        self.requests = 0

        def loop() -> None:
            while True:
                try:
                    raw, _ = self.sock.accept()
                except OSError:
                    return
                try:
                    with ctx.wrap_socket(raw, server_side=True) as tls:
                        serve(tls)
                except OSError:
                    continue

        self.thread = threading.Thread(target=loop, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.sock.shutdown(socket.SHUT_RDWR)  # wakes accept(); close() alone does not
        self.sock.close()
        self.thread.join(5)


def _request(tls: ssl.SSLSocket) -> bool:
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = tls.recv(4096)
        if not chunk:
            return False
        data += chunk
    return True


@pytest.fixture(scope="module")
def certificate(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path, Path]:
    return _make_ca_and_leaf(tmp_path_factory.mktemp("failover-tls"), SNI)


@pytest.fixture
def site(certificate: tuple[Path, Path, Path], monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., Site]]:
    ca, cert, key = certificate
    monkeypatch.setattr(fo, "tls_context", lambda: ssl.create_default_context(cafile=str(ca)))
    monkeypatch.setattr(fo, "PROBE_TIMEOUT", 1.0)
    made: list[Site] = []

    def make(serve: Callable[[ssl.SSLSocket], None]) -> Site:
        made.append(Site((cert, key), serve))
        return made[-1]

    yield make
    for item in made:
        item.close()


def _https(port: int, sni: str = SNI, transfer: int = 32 << 10) -> int:
    result: int = fo.https("127.0.0.1", port, sni, transfer=transfer, deadline=time.monotonic() + 8)
    return result


def test_a_small_page_is_asked_until_enough_bytes_came(site: Callable[..., Site]) -> None:
    asked: list[int] = []

    def serve(tls: ssl.SSLSocket) -> None:
        while _request(tls):
            asked.append(1)
            tls.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 6000\r\n\r\n" + b"x" * 6000)

    assert _https(site(serve).port) == 200
    assert len(asked) == 6, "32 KB over ONE connection"


def test_a_connection_cut_after_its_first_kilobytes_is_a_failure(site: Callable[..., Site]) -> None:
    """What a censor does after letting the handshake through."""
    release = threading.Event()

    def serve(tls: ssl.SSLSocket) -> None:
        _request(tls)
        tls.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 60000\r\n\r\n" + b"x" * 16000)
        release.wait(10)

    try:
        with pytest.raises(fo.ProbeFailed) as failed:
            _https(site(serve).port)
    finally:
        release.set()
    assert failed.value.stage == "cut" and failed.value.error == "timed out"


def test_a_body_that_ends_early_is_a_failure(site: Callable[..., Site]) -> None:
    def serve(tls: ssl.SSLSocket) -> None:
        _request(tls)
        tls.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 60000\r\n\r\n" + b"x" * 5000)

    with pytest.raises(fo.ProbeFailed) as failed:
        _https(site(serve).port)
    assert failed.value.stage == "cut"


def test_a_server_that_closes_after_one_answer_has_answered(site: Callable[..., Site]) -> None:
    def serve(tls: ssl.SSLSocket) -> None:
        _request(tls)
        tls.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")

    assert _https(site(serve).port) == 404


def test_a_handshake_without_an_answer_is_a_failure(site: Callable[..., Site]) -> None:
    release = threading.Event()
    try:
        with pytest.raises(fo.ProbeFailed) as failed:
            _https(site(lambda tls: release.wait(10) and None).port)
    finally:
        release.set()
    assert failed.value.stage == "http"


def test_a_name_the_certificate_does_not_cover_is_named(site: Callable[..., Site]) -> None:
    with pytest.raises(fo.ProbeFailed) as failed:
        _https(site(lambda tls: None).port, sni="other.example.com")
    assert failed.value.stage == "cert"


def test_a_closed_port_is_tcp() -> None:
    with socket.create_server(("127.0.0.1", 0)) as busy:
        port = busy.getsockname()[1]
    with pytest.raises(fo.ProbeFailed) as failed:
        _https(port)
    assert failed.value.stage == "tcp"


def test_2096_decides_and_socks_is_only_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    closed = {"port": 0}
    monkeypatch.setattr(fo, "https", lambda *a, **k: 200)
    monkeypatch.setattr(fo, "quic_answers", lambda ip, port: False)
    monkeypatch.setattr(fo, "tcp_open", lambda ip, port, deadline: "refused" if port == closed["port"] else "")
    what = fo.load_ports("RELAY_FORWARD_TCP_PORTS=443,2096,31337\nRELAY_OPTIONAL_TCP_PORTS=31337\n")
    closed["port"] = 31337
    result = fo.probe_upstream(HE_IP, SNI, what)
    assert result["ok"] and result["ports"] == {"2096": True, "31337": False} and result["udp"] is False
    closed["port"] = 2096
    result = fo.probe_upstream(HE_IP, SNI, what)
    assert not result["ok"] and result["stage"] == "port:2096"


def test_the_vpn_port_is_asked_before_the_subscriptions(monkeypatch: pytest.MonkeyPatch) -> None:
    """«port:2096» therefore says that 443 answered: services/relay_failover_monitor.py dead_text."""
    def dead(*a: Any, **k: Any) -> int:
        raise fo.ProbeFailed("tcp", "refused")

    asked: list[int] = []
    monkeypatch.setattr(fo, "https", dead)
    monkeypatch.setattr(fo, "tcp_open", lambda ip, port, deadline: asked.append(port) or "refused")
    result = fo.probe_upstream(HE_IP, SNI, fo.load_ports("RELAY_FORWARD_TCP_PORTS=443,2096\n"))
    assert (result["ok"], result["stage"], asked) == (False, "tcp", [])


def test_the_probe_follows_the_vpn_port(monkeypatch: pytest.MonkeyPatch) -> None:
    """XRAY_PUBLIC_PORT / HYSTERIA2_PORT other than 443: nothing listens on 443 there."""
    asked: list[tuple[str, int]] = []
    monkeypatch.setattr(fo, "https", lambda ip, port, *a, **k: asked.append(("tls", port)) or 200)
    monkeypatch.setattr(fo, "quic_answers", lambda ip, port: bool(asked.append(("quic", port))) or True)
    monkeypatch.setattr(fo, "tcp_open", lambda ip, port, deadline: asked.append(("tcp", port)) or "")
    env = "RELAY_FORWARD_TCP_PORTS=2096,8443\nRELAY_FORWARD_UDP_PORTS=8444\n"
    result = fo.probe_upstream(HE_IP, SNI, fo.load_ports(env, 8443))
    assert result["ok"] and asked == [("tls", 8443), ("tcp", 2096), ("quic", 8444)]


def test_the_port_is_kept_with_the_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    relay = FakeRelay(tmp_path, monkeypatch)
    seen: list[int] = []
    probe = relay.host.probe
    relay.host.probe = lambda ip, sni, what: seen.append(what.tls) or probe(ip, sni, what)
    relay.file("/opt/vpn-service/.env").write_text(
        "RELAY_UPSTREAM_HOST=main.example.com\nRELAY_FORWARD_TCP_PORTS=2096,8443,31337\nRELAY_OPTIONAL_TCP_PORTS=31337\n",
        encoding="utf-8")
    relay.enable("port=8443")
    assert relay.call("status")[1]["config"]["port"] == 8443
    relay.tick()
    assert set(seen) == {8443}
    config = json.loads(relay.file("/etc/vpn-relay/failover.json").read_text(encoding="utf-8"))
    del config["port"]
    relay.file("/etc/vpn-relay/failover.json").write_text(json.dumps(config), encoding="utf-8")
    assert fo.load_config().port == 443
    for bad in ("0", "65536", "x"):
        assert relay.call("set", f"sni={SNI}", f"port={bad}")[0] == 2


def test_the_quic_probe_knows_its_own_answer() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as server:
        server.bind(("127.0.0.1", 0))
        server.settimeout(5)
        port = server.getsockname()[1]

        def answer() -> None:
            data, peer = server.recvfrom(2048)
            dcid, scid = data[6:14], data[15:23]
            server.sendto(b"\x80\x00\x00\x00\x00\x08" + scid + b"\x08" + dcid + b"\x00\x00\x00\x01", peer)

        thread = threading.Thread(target=answer, daemon=True)
        thread.start()
        assert fo.quic_answers("127.0.0.1", port) is True
        thread.join(5)


# --------------------------------------------------------------------------- #
# As the relay runs it
# --------------------------------------------------------------------------- #
def test_the_probe_command_from_the_shell(certificate: tuple[Path, Path, Path], tmp_path: Path, site: Callable[..., Site]) -> None:
    ca, _, _ = certificate

    def serve(tls: ssl.SSLSocket) -> None:
        _request(tls)
        tls.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n")

    port = site(serve).port
    good, bad = f"127.0.0.1:{port}/{SNI}", f"127.0.0.1:{port}/wrong.example.com"
    out = subprocess.run([sys.executable, "-I", str(HELPER), "probe", good, bad], capture_output=True, text=True, check=False,
                         env={"PATH": os.environ["PATH"], "VPN_RELAY_FAILOVER_SELFTEST": "1",
                              "VPN_RELAY_FAILOVER_ROOT": str(tmp_path), "VPN_RELAY_FAILOVER_CA": str(ca)})
    assert out.returncode == 0, out.stderr
    data = json.loads(out.stdout)
    assert data["targets"][good]["ok"] and data["targets"][good]["http"] == 404
    assert data["targets"][bad]["stage"] == "cert" and data["net"] == "ok"


def test_the_helper_is_executable_and_isolated() -> None:
    assert os.access(HELPER, os.X_OK)
    assert HELPER.read_text(encoding="utf-8").startswith("#!/usr/bin/python3 -I\n")
    assert not fo.SELFTEST
