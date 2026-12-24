"""The relay agent's failover requests, its units and the package the switch needs.

docs/failover.md. The agent (scripts/vpn-relay-agent, v15) hands the bot's settings to
vpn-relay-failover and its state back; here the helper is a stub that keeps its argv (the
helper itself: tests/test_relay_failover.py). Then: the timer pair the deploy installs, and
relay_ensure_conntrack of scripts/deploy.sh.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from test_relay_deploy import _source_and_run
from test_vpn_relay_agent import Host, agent

from services.relay_failover import failover_state

ROOT = Path(__file__).resolve().parents[1]
HELPER = "vpn-relay-failover"
STATE: dict[str, Any] = {
    "v": 1, "at": 1000, "current": "he2", "ip": "192.0.2.77", "status": "ok", "net": "ok", "fails": [], "error": "",
    "conntrack": True, "secret": "not for the bot",
    "upstreams": {
        "main": {"ip": "203.0.113.10", "ok": False, "at": 990, "ms": 5000, "stage": "cut", "error": "timed out", "ports": {}, "udp": None},
        "he2": {"ip": "192.0.2.77", "ok": True, "at": 1000, "ms": 80, "stage": "", "error": "", "ports": {"2096": True, "31337": False}, "udp": True},
    },
    "main_ok_since": 950,
    "last_switch": {"at": 900, "from": "main", "to": "he2", "reason": "dead", "auto": True, "stage": "cut", "error": "timed out"},
}
CONFIG = {"sni": "www.example.com", "fails": 3, "window": 180, "interval": 600, "return_after": 0,
          "upstreams": [{"id": "he2", "host": "he2.example.com"}]}

pytestmark = pytest.mark.timeout(60)


class FailoverHost(Host):
    """The agent's sandbox with a vpn-relay-failover that answers what a test sets."""

    def __init__(self, tmp: Path) -> None:
        self.answers: dict[str, tuple[int, dict[str, Any]]] = {
            "status": (0, {"ok": True, "enabled": True, "config": CONFIG, "state": STATE}),
        }
        super().__init__(tmp)

    def stubs(self) -> None:
        super().stubs()
        cases = ""
        for name, (rc, data) in self.answers.items():
            path = self.tmp / f"failover-{name}.json"
            path.write_text(json.dumps(data), encoding="utf-8")
            cases += f'  {name}) cat "{path}"; exit {rc} ;;\n'
        self.stub(HELPER, f'case "$1" in\n{cases}esac\necho "unexpected $1" >&2; exit 1\n')

    def helper_calls(self) -> list[str]:
        return [c for c in self.calls() if c.startswith(HELPER) and c != f"{HELPER} status"]


@pytest.fixture
def host(tmp_path: Path) -> FailoverHost:
    h = FailoverHost(tmp_path)
    h.pair(paired=True)
    return h


# --------------------------------------------------------------------------- #
# status
# --------------------------------------------------------------------------- #
def test_status_carries_the_choice_and_every_probe(host: FailoverHost) -> None:
    rc, payload = host.run("status")
    assert rc == 0
    got = payload["failover"]
    assert got["enabled"] is True and got["config"] == CONFIG
    state = got["state"]
    assert (state["current"], state["status"], state["net"], state["conntrack"]) == ("he2", "ok", "ok", True)
    assert state["upstreams"]["main"]["ok"] is False and state["upstreams"]["main"]["stage"] == "cut"
    assert state["upstreams"]["he2"]["ports"] == {"2096": True, "31337": False}
    assert state["last_switch"]["to"] == "he2" and state["last_switch"]["auto"] is True
    assert "secret" not in json.dumps(got), "only the known keys"


def test_the_bot_reads_everything_it_needs_from_the_agents_answer(host: FailoverHost) -> None:
    """The agent slims the helper's state down: what services/relay_failover.py reads of it has
    to be among what is left."""
    kept = json.loads(json.dumps(STATE, sort_keys=True))  # as the helper writes its file
    whole, slimmed = failover_state({"enabled": True, "state": kept}), failover_state(host.run("status")[1]["failover"])
    assert slimmed is not None and slimmed == whole
    assert slimmed.main_ok_since == 950 and slimmed.switched_at == 900 and slimmed.alive("main") is False


def test_a_relay_that_does_not_choose_says_so(host: FailoverHost) -> None:
    host.answers["status"] = (0, {"ok": True, "enabled": False})
    assert host.run("status")[1]["failover"] == {"enabled": False}


def test_a_relay_mid_upgrade_without_the_helper(host: FailoverHost) -> None:
    host.answers = {}
    rc, payload = host.run("status")
    assert rc == 0 and payload["failover"] == {"enabled": False}


def test_a_damaged_state_never_breaks_the_status(host: FailoverHost) -> None:
    host.answers["status"] = (0, {"ok": True, "enabled": True, "config": [], "state": {
        "current": ["x"], "fails": "many", "upstreams": {"main": "?", "he2": {"ports": []}}, "last_switch": "never"}})
    rc, payload = host.run("status")
    assert rc == 0
    state = payload["failover"]["state"]
    assert state["current"] == "" and state["fails"] == 0 and state["last_switch"] is None
    assert list(state["upstreams"]) == ["he2"] and state["upstreams"]["he2"]["ok"] is None


# --------------------------------------------------------------------------- #
# failover-set / -off / -return
# --------------------------------------------------------------------------- #
def test_set_hands_the_values_over_and_answers_with_the_state(host: FailoverHost) -> None:
    host.answers["set"] = (0, {"ok": True})
    rc, payload = host.run("failover-set sni=www.example.com fails=3 window=180 interval=600 back=1800 via=he2@he2.example.com,nl1@192.0.2.8")
    assert rc == 0, payload
    assert host.helper_calls() == [
        f"{HELPER} set sni=www.example.com fails=3 window=180 interval=600 return=1800 via=he2@he2.example.com,nl1@192.0.2.8"]
    assert payload["failover"]["state"]["current"] == "he2"


def test_set_hands_over_a_vpn_port_that_is_not_443(host: FailoverHost) -> None:
    host.answers["set"] = (0, {"ok": True})
    rc, payload = host.run("failover-set sni=www.example.com port=8443 fails=3 window=180 interval=600 back=0")
    assert rc == 0, payload
    assert host.helper_calls() == [f"{HELPER} set sni=www.example.com fails=3 window=180 interval=600 return=0 port=8443"]


def test_values_the_helper_refuses_are_a_refusal(host: FailoverHost) -> None:
    host.answers["set"] = (2, {"ok": False, "reason": "refused", "error": "window is not 135..3600"})
    rc, payload = host.run("failover-set sni=www.example.com fails=3 window=10 interval=600 back=0")
    assert rc == 2 and "window is not 135..3600" in payload["error"]


@pytest.mark.parametrize(("request_", "verb"), [("failover-off", "off"), ("failover-return", "return")])
def test_off_and_return(host: FailoverHost, request_: str, verb: str) -> None:
    host.answers[verb] = (0, {"ok": True})
    rc, payload = host.run(request_)
    assert rc == 0 and host.helper_calls() == [f"{HELPER} {verb}"], payload


def test_a_return_to_a_dead_main_names_the_reason(host: FailoverHost) -> None:
    host.answers["return"] = (4, {"ok": False, "reason": "main_dead", "stage": "cut", "error": "timed out"})
    rc, payload = host.run("failover-return")
    assert rc == 4 and payload["refused"] == "main_dead" and payload["stage"] == "cut"
    assert payload["failover"]["state"]["current"] == "he2", "where the relay still is"


def test_pin_names_one_upstream(host: FailoverHost) -> None:
    host.answers["pin"] = (0, {"ok": True})
    rc, payload = host.run("failover-pin to=he2")
    assert rc == 0 and host.helper_calls() == [f"{HELPER} pin he2"], payload
    host.answers["pin"] = (4, {"ok": False, "reason": "elsewhere", "error": "the relay forwards to 192.0.2.9, not to he2"})
    rc, payload = host.run("failover-pin to=he2")
    assert rc == 4 and payload["refused"] == "elsewhere" and payload["failover"]["state"]["current"] == "he2"
    for wrong in ("failover-pin", "failover-pin to=", "failover-pin to=he2;id", "failover-pin to=he2 to=nl1", "failover-pin to=-he2"):
        assert host.run(wrong)[0] == 2, wrong


def test_a_drill_names_one_upstream_and_the_seconds(host: FailoverHost) -> None:
    host.answers["drill"] = (0, {"ok": True})
    rc, payload = host.run("failover-drill to=he2 seconds=120")
    assert rc == 0 and host.helper_calls() == [f"{HELPER} drill he2 120"], payload
    host.answers["drill"] = (4, {"ok": False, "reason": "backup_dead", "stage": "cut", "error": "timed out"})
    rc, payload = host.run("failover-drill to=he2 seconds=120")
    assert rc == 4 and (payload["refused"], payload["stage"]) == ("backup_dead", "cut")
    for wrong in ("failover-drill", "failover-drill to=he2", "failover-drill to=he2 seconds=1200", "failover-drill to=he2 seconds=-1",
                  "failover-drill seconds=120 to=he2", "failover-drill to=he2;id seconds=120"):
        assert host.run(wrong)[0] == 2, wrong


def test_a_helper_that_is_busy(host: FailoverHost) -> None:
    host.answers["off"] = (5, {"ok": False, "reason": "busy", "error": "another run is in progress"})
    assert host.run("failover-off")[0] == 5


@pytest.mark.parametrize("request_", ["failover-off", "failover-return", "failover-pin to=he2", "failover-drill to=he2 seconds=120", "probe targets=a.example.com:443/a.example.com",
                                      "failover-set sni=www.example.com fails=3 window=180 interval=600 back=0"])
def test_nothing_before_the_pairing(tmp_path: Path, request_: str) -> None:
    host = FailoverHost(tmp_path)
    host.pair()
    assert host.run(request_)[0] == 3 and host.helper_calls() == []


# --------------------------------------------------------------------------- #
# probe
# --------------------------------------------------------------------------- #
def test_probe_answers_for_every_target(host: FailoverHost) -> None:
    good, bad = "px.example.com:2096/px.example.com", "he2.example.com:443/www.example.com"
    host.answers["probe"] = (0, {"ok": True, "net": "ok", "targets": {
        good: {"ok": True, "http": 404, "ip": "192.0.2.5", "stage": "", "error": ""}}})
    rc, payload = host.run(f"probe targets={good},{bad}")
    assert rc == 0 and host.helper_calls() == [f"{HELPER} probe {good} {bad}"]
    targets = payload["probe"]["targets"]
    assert targets[good]["ok"] is True and targets[bad]["ok"] is False, "a missing answer is no success"
    assert host.run(f"probe deep=1 targets={good}")[0] == 0
    assert host.helper_calls()[-1] == f"{HELPER} probe deep {good}"
    assert host.run(f"probe deep=2 targets={good}")[0] == 2 and host.run(f"probe targets={good} deep=1")[0] == 2


# --------------------------------------------------------------------------- #
# apply … opt=
# --------------------------------------------------------------------------- #
def _optional(host: Host) -> str:
    text = host.env_path.read_text(encoding="utf-8")
    return str(agent.env_value(text, "RELAY_OPTIONAL_TCP_PORTS"))


def test_apply_sets_keeps_and_clears_the_optional_ports(host: FailoverHost) -> None:
    base = "apply target=vpn.example.com tcp=443,2096,31337 udp=443"
    rc, payload = host.run(f"{base} opt=31337")
    assert rc == 0 and _optional(host) == "31337" and payload["optional_tcp"] == [31337]
    assert host.run(base)[0] == 0 and _optional(host) == "31337", "an older bot does not name them: kept"
    assert host.run("apply target=vpn.example.com tcp=443,2096 udp=443")[0] == 0 and _optional(host) == ""
    assert host.run(f"{base} opt=31337")[0] == 0
    rc, payload = host.run(f"{base} opt=none")
    assert rc == 0 and _optional(host) == "" and payload["optional_tcp"] == []


@pytest.mark.parametrize("opt", ["443", "8443"])
def test_apply_refuses_an_optional_port_that_makes_no_sense(host: FailoverHost, opt: str) -> None:
    before = host.env_path.read_text(encoding="utf-8")
    assert host.run(f"apply target=vpn.example.com tcp=443,2096 udp=443 opt={opt}")[0] == 2
    assert host.env_path.read_text(encoding="utf-8") == before


# --------------------------------------------------------------------------- #
# The units
# --------------------------------------------------------------------------- #
def test_the_units_run_a_pass_only_where_the_bot_switched_it_on() -> None:
    service = (ROOT / "deploy/relay/vpn-relay-failover.service").read_text(encoding="utf-8")
    timer = (ROOT / "deploy/relay/vpn-relay-failover.timer").read_text(encoding="utf-8")
    assert re.findall(r"^Exec\w+=.*$", service, re.M) == ["ExecStart=/usr/local/sbin/vpn-relay-failover run"]
    assert "ConditionPathExists=/etc/vpn-relay/failover.json\n" in service
    assert "Type=oneshot" in service and "TimeoutStartSec=" in service and "LogLevelMax=notice" in service
    assert "[Install]" not in service, "its timer runs it"
    assert "OnUnitActiveSec=30s" in timer and "Unit=vpn-relay-failover.service" in timer


# --------------------------------------------------------------------------- #
# relay_ensure_conntrack (scripts/deploy.sh)
# --------------------------------------------------------------------------- #
def _ensure(tmp_path: Path, *, present: bool, apt_rc: int = 0, installs: bool = True) -> tuple[str, list[str]]:
    """The function with a PATH of stubs only: no real apt-get, whatever the host has."""
    stubs = tmp_path / "only"
    stubs.mkdir()
    log = tmp_path / "apt.log"
    tool = stubs / "conntrack"
    if present:
        tool.write_text("#!/bin/bash\n", encoding="utf-8")
        tool.chmod(0o755)
    apt = tmp_path / "fake-apt"
    make = f'printf "#!/bin/bash\\n" > "{tool}"; /bin/chmod 755 "{tool}"' if installs else ":"
    apt.write_text(f'#!/bin/bash\necho "$*" >> "{log}"\necho "E: Unable to locate package conntrack" >&2\n'
                   f'if [[ "$*" == *install* && {apt_rc} == 0 ]]; then {make}; fi\nexit {apt_rc}\n', encoding="utf-8")
    apt.chmod(0o755)
    proc = _source_and_run(tmp_path, f'RELAY_APT_GET="{apt}"\nPATH="{stubs}"\nrelay_ensure_conntrack\n'
                                     'echo "NOTE=${RELAY_CONNTRACK_NOTE}"\n', env_text="NODE_ROLE=relay\n")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return proc.stdout + proc.stderr, log.read_text(encoding="utf-8").splitlines() if log.exists() else []


def test_a_relay_with_conntrack_installs_nothing(tmp_path: Path) -> None:
    out, apt = _ensure(tmp_path, present=True)
    assert apt == [] and "NOTE=\n" in out


def test_a_relay_without_conntrack_gets_it(tmp_path: Path) -> None:
    out, apt = _ensure(tmp_path, present=False)
    assert len(apt) == 1 and apt[0].endswith("--no-install-recommends conntrack") and "NOTE=\n" in out


def test_a_dead_mirror_fails_no_deploy(tmp_path: Path) -> None:
    out, apt = _ensure(tmp_path, present=False, apt_rc=100)
    assert [("update" in a, "install" in a) for a in apt] == [(False, True), (True, False)], "the index once, then it gives up"
    assert "NOTE=conntrack could not be installed (E: Unable to locate package conntrack)" in out


def test_the_deploy_says_so_in_its_result() -> None:
    text = (ROOT / "scripts" / "deploy.sh").read_text(encoding="utf-8")
    body = text[text.index("\nrelay_phase2() {"):]
    assert body.index("disarm\n") < body.index("relay_ensure_conntrack\n") < body.index("DEPLOY OK (relay)"), "after the point of rollback"
    assert "deploy_warn_marker conntrack_missing" in body
    assert 'RELAY_APT_GET="${RELAY_APT_GET:-/nonexistent/' in text, "a sourced self-test installs nothing"
