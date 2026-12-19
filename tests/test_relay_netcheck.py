"""scripts/vpn-relay-netcheck — THE network check (docs/relay.md «When the relay's network is broken»).

Pinned by loading it as a module (the pure parts, with the probes injected) and by running
it under its test seam, where it resolves no name but ``localhost`` and connects to
loopback only — nothing here leaves the host:

* **three outcomes**: ok, dns (the name does not resolve), egress (more than half of the
  independent targets unreachable) — egress wins over dns;
* **the configuration**: the relay's .env, every bad value left out with a note, never a
  private target (it would answer whatever the hoster broke), at most 8 targets;
* **at once, bounded**: every probe in parallel; one that hangs counts as failed after
  the timeout — the check never waits for it;
* **the kept report**: ``since`` (when the current failure began) and ``fails`` carry
  over while it fails and reset when it passes; the exit code says the outcome.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "scripts" / "vpn-relay-netcheck"

pytestmark = pytest.mark.timeout(60)


def _load() -> ModuleType:
    loader = SourceFileLoader("vpn_relay_netcheck_under_test", str(HELPER))
    spec = spec_from_loader(loader.name, loader)
    assert spec is not None
    module = module_from_spec(spec)
    loader.exec_module(module)
    return module


nc = _load()
assert not nc.SELFTEST, "loaded without the seam: the pure parts judge real (public) targets"

PUBLIC = [("1.1.1.1", 443), ("8.8.8.8", 443), ("9.9.9.9", 443)]


def _resolver(ok: bool, error: str = "Temporary failure in name resolution") -> Any:
    def resolve(name: str, timeout: float) -> tuple[bool, str]:
        return (True, "") if ok else (False, error)

    return resolve


def _connector(up: set[str]) -> Any:
    def connect(target: tuple[str, int], timeout: float) -> tuple[bool, int, str]:
        return (True, 5, "") if target[0] in up else (False, 3000, "timed out")

    return connect


# --------------------------------------------------------------------------- #
# The outcome
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("dns_ok", "up", "result"),
    [
        pytest.param(True, {"1.1.1.1", "8.8.8.8", "9.9.9.9"}, "ok", id="all_up"),
        pytest.param(True, {"1.1.1.1", "8.8.8.8"}, "ok", id="one_down_is_not_egress"),
        pytest.param(False, {"1.1.1.1", "8.8.8.8", "9.9.9.9"}, "dns", id="dns"),
        pytest.param(True, {"9.9.9.9"}, "egress", id="egress"),
        pytest.param(False, set(), "egress", id="egress_wins_over_dns"),
    ],
)
def test_three_outcomes_and_egress_wins(dns_ok: bool, up: set[str], result: str) -> None:
    report = nc.probe("github.com", PUBLIC, 3.0, resolve_fn=_resolver(dns_ok), connect_fn=_connector(up))
    assert report["result"] == result
    assert report["unreachable"] == [f"{ip}:443" for ip, _ in PUBLIC if ip not in up]
    assert report["dns"]["ok"] is dns_ok and len(report["tcp"]) == 3


def test_half_of_the_targets_down_is_not_most_of_the_internet() -> None:
    four = [*PUBLIC, ("208.67.222.222", 443)]
    up = {"1.1.1.1", "8.8.8.8"}
    report = nc.probe("github.com", four, 3.0, resolve_fn=_resolver(True), connect_fn=_connector(up))
    assert report["result"] == "ok"
    up = {"1.1.1.1"}
    report = nc.probe("github.com", four, 3.0, resolve_fn=_resolver(True), connect_fn=_connector(up))
    assert report["result"] == "egress"


def test_every_probe_runs_at_once_and_a_hung_one_is_a_failure() -> None:
    """A resolver and a connect that hang do not hold the check past its timeout."""
    release = threading.Event()

    def hang_resolve(name: str, timeout: float) -> tuple[bool, str]:
        release.wait(5)
        return True, ""

    def connect(target: tuple[str, int], timeout: float) -> tuple[bool, int, str]:
        if target[0] == "9.9.9.9":
            release.wait(5)
        else:
            time.sleep(0.2)
        return True, 1, ""

    start = time.monotonic()
    try:
        report = nc.probe("github.com", PUBLIC, 1.0, resolve_fn=hang_resolve, connect_fn=connect)
    finally:
        release.set()
    elapsed = time.monotonic() - start
    assert elapsed < 2.5, elapsed  # one timeout (+ the grace), not one per probe
    assert report["dns"] == {"ok": False, "error": "timed out"}
    assert report["result"] == "dns" and report["unreachable"] == ["9.9.9.9:443"]


# --------------------------------------------------------------------------- #
# The configuration
# --------------------------------------------------------------------------- #
def test_the_defaults_are_three_independent_networks_and_github() -> None:
    name, targets, timeout, notes = nc.config("")
    assert name == "github.com" and timeout == pytest.approx(3.0) and notes == []
    assert targets == PUBLIC


def test_the_relay_env_sets_the_targets_the_name_and_the_timeout() -> None:
    env = ("RELAY_NETCHECK_NAME=example.org\nexport RELAY_NETCHECK_TARGETS=\"1.1.1.1:443, [2606:4700:4700::1111]:443 "
           "94.140.14.14:443\"\nRELAY_NETCHECK_TIMEOUT=2.5 # seconds\n")
    name, targets, timeout, notes = nc.config(env)
    assert (name, timeout, notes) == ("example.org", 2.5, [])
    assert targets == [("1.1.1.1", 443), ("2606:4700:4700::1111", 443), ("94.140.14.14", 443)]


@pytest.mark.parametrize(
    "raw",
    [
        pytest.param("10.0.0.1:443,1.1.1.1:443,8.8.8.8:443", id="private"),
        pytest.param("127.0.0.1:443,1.1.1.1:443,8.8.8.8:443", id="loopback"),
        pytest.param("1.1.1.1:0,1.1.1.1:443,8.8.8.8:443", id="port_zero"),
        pytest.param("1.1.1.1:070,1.1.1.1:443,8.8.8.8:443", id="leading_zero"),
        pytest.param("github.com:443,1.1.1.1:443,8.8.8.8:443", id="a_name"),
        pytest.param("2606:4700::1111:443,1.1.1.1:443,8.8.8.8:443", id="ipv6_without_brackets"),
        pytest.param("1.1.1.1:443;rm,1.1.1.1:443,8.8.8.8:443", id="junk"),
    ],
)
def test_a_bad_target_is_left_out_with_a_note(raw: str) -> None:
    targets, notes = nc.parse_targets(raw)
    assert targets == [("1.1.1.1", 443), ("8.8.8.8", 443)]
    assert len(notes) == 1 and "left out" in notes[0]


def test_fewer_than_two_usable_targets_fall_back_to_the_defaults() -> None:
    targets, notes = nc.parse_targets("10.0.0.1:443,1.1.1.1:443")
    assert targets == PUBLIC
    assert any("the defaults are probed" in n for n in notes)


def test_at_most_eight_targets_are_probed() -> None:
    raw = ",".join(f"1.1.1.{i}:443" for i in range(1, 12))
    targets, notes = nc.parse_targets(raw)
    assert len(targets) == 8 and any("first 8" in n for n in notes)


@pytest.mark.parametrize(
    ("env", "note"),
    [
        pytest.param("RELAY_NETCHECK_NAME=not a name\n", "RELAY_NETCHECK_NAME", id="name"),
        pytest.param("RELAY_NETCHECK_TIMEOUT=60\n", "RELAY_NETCHECK_TIMEOUT", id="timeout_too_long"),
        pytest.param("RELAY_NETCHECK_TIMEOUT=abc\n", "RELAY_NETCHECK_TIMEOUT", id="timeout_junk"),
    ],
)
def test_a_bad_name_or_timeout_keeps_the_default(env: str, note: str) -> None:
    name, _, timeout, notes = nc.config(env)
    assert (name, timeout) == ("github.com", 3.0)
    assert len(notes) == 1 and notes[0].startswith(note)


# --------------------------------------------------------------------------- #
# The kept report
# --------------------------------------------------------------------------- #
def test_since_and_fails_carry_over_while_it_fails_and_reset_when_it_passes() -> None:
    down = {"result": "egress"}
    first = nc.with_history(down, None, 1000)
    assert (first["since"], first["fails"], first["checked_at"]) == (1000, 1, 1000)
    second = nc.with_history({"result": "dns"}, first, 1300)
    assert (second["since"], second["fails"]) == (1000, 2), "dns after egress: still the same failure"
    back = nc.with_history({"result": "ok"}, second, 1600)
    assert (back["since"], back["fails"]) == (None, 0)
    again = nc.with_history(down, back, 1900)
    assert (again["since"], again["fails"]) == (1900, 1)


def test_a_damaged_kept_report_starts_over(tmp_path: Path) -> None:
    path = tmp_path / "netcheck.json"
    for raw in (b"{not json", b'{"result": "maybe"}', b"[]", b"x" * (nc.STATE_MAX + 1)):
        path.write_bytes(raw)
        assert nc.read_state(path) is None
    nc.write_state(path, {"result": "ok", "since": None})
    assert nc.read_state(path) == {"result": "ok", "since": None}
    assert path.stat().st_mode & 0o777 == 0o644


# --------------------------------------------------------------------------- #
# The command, under its seam (loopback only)
# --------------------------------------------------------------------------- #
@pytest.fixture
def listener() -> Iterator[int]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(8)
    try:
        yield int(sock.getsockname()[1])
    finally:
        sock.close()


def _closed_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _run(root: Path, *args: str) -> tuple[int, dict[str, Any]]:
    env = {"PATH": os.environ["PATH"], "VPN_RELAY_NETCHECK_SELFTEST": "1", "VPN_RELAY_NETCHECK_ROOT": str(root)}
    proc = subprocess.run([sys.executable, "-I", str(HELPER), *args], env=env, capture_output=True, text=True,
                          check=False, timeout=30)
    return proc.returncode, json.loads(proc.stdout)


def _env(root: Path, name: str, targets: list[int]) -> None:
    env = root / "opt/vpn-service/.env"
    env.parent.mkdir(parents=True, exist_ok=True)
    env.write_text(f"RELAY_NETCHECK_NAME={name}\nRELAY_NETCHECK_TARGETS={','.join(f'127.0.0.1:{p}' for p in targets)}\n"
                   "RELAY_NETCHECK_TIMEOUT=1\n", encoding="utf-8")


def test_the_command_says_each_outcome_by_its_exit_code_and_keeps_it(tmp_path: Path, listener: int) -> None:
    closed = _closed_port()
    _env(tmp_path, "localhost", [listener, listener + 0, closed])
    state = tmp_path / "var/lib/vpn-relay/netcheck.json"
    rc, report = _run(tmp_path, "check")
    assert (rc, report["result"]) == (0, "ok"), report
    assert report["unreachable"] == [f"127.0.0.1:{closed}"] and report["since"] is None
    assert json.loads(state.read_text(encoding="utf-8")) == report

    _env(tmp_path, "nowhere.example", [listener, closed])
    rc, report = _run(tmp_path, "check")
    assert (rc, report["result"]) == (3, "dns"), report
    assert report["fails"] == 1 and isinstance(report["since"], int)
    since = report["since"]

    _env(tmp_path, "localhost", [closed, _closed_port(), listener])
    rc, report = _run(tmp_path, "check")
    assert (rc, report["result"]) == (4, "egress"), report
    assert (report["since"], report["fails"]) == (since, 2)

    rc, kept = _run(tmp_path, "last")
    assert rc == 0 and kept == report


def test_no_state_leaves_the_kept_report_alone(tmp_path: Path, listener: int) -> None:
    _env(tmp_path, "localhost", [listener, listener])
    rc, report = _run(tmp_path, "check", "--no-state")
    assert rc == 0 and report["result"] == "ok"
    assert not (tmp_path / "var/lib/vpn-relay/netcheck.json").exists()
    rc, kept = _run(tmp_path, "last")
    assert rc == 1 and kept == {"v": 1, "result": "unknown"}


def test_the_seam_never_leaves_the_host(tmp_path: Path) -> None:
    """Under the seam a public target is never dialled and no name but localhost resolved."""
    env = tmp_path / "opt/vpn-service/.env"
    env.parent.mkdir(parents=True)
    env.write_text("RELAY_NETCHECK_TARGETS=1.1.1.1:443,8.8.8.8:443\n", encoding="utf-8")
    rc, report = _run(tmp_path, "check", "--no-state")
    assert rc == 3 and report["dns"]["error"] == "selftest: only localhost is resolved"
    assert report["tcp"] == [], "public targets are refused under the seam, not probed"
