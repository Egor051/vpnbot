"""What stops a deploy before any change — deploy.sh's stop lines (docs/deployment.md «Stops»).

scripts/deploy.sh prints ``[deploy:stop <code>] {"file", "hash", "text", "host", "repo"}`` per
finding; PHASE1_ONLY=1 prints ALL of them and goes on. The DEPLOY VERDICT block reads them,
services/deploy_result.py validates them, the bot has a text for every code. Pinned here:

1. every die before Phase 2 names a code (or its reason says it all), the codes are one list;
2. the hash: the same finding has the same one, a changed one another — a key the bot issued
   since does not change it; DRIFT_ACCEPTED lets through exactly what it names;
3. no secret in a stop line or a diff;
4. an inspection reports every stop, a real deploy dies on the first.

Driven through the DEPLOY_SELFTEST=1 seam; every path is under tmp_path.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from test_deploy_phase1_stamp import _run
from test_deploy_verdict import AGENT, _load

ROOT = Path(__file__).resolve().parents[1]
DEPLOY_SH = ROOT / "scripts" / "deploy.sh"
SYNC = ROOT / "deploy" / "backend-config-sync.py"
REPORT = ROOT / "deploy" / "drift-report.py"

pytestmark = pytest.mark.timeout(60)

agent = _load(AGENT, "vpn_relay_agent_stops")


def _codes() -> tuple[str, ...]:
    m = re.search(r"^DEPLOY_STOP_CODES=\(\n(.*?)^\)$", DEPLOY_SH.read_text(encoding="utf-8"), re.MULTILINE | re.DOTALL)
    assert m
    return tuple(m.group(1).split())


# --------------------------------------------------------------------------- #
# 1. Every stop has a code
# --------------------------------------------------------------------------- #
# Functions whose plain `die` needs no code: the reason tells it all (the fetch, the test venv,
# the tests, the lock), the code runs after the change began, or it is a test fence.
_REASON_TELLS = {"fetch_origin_main", "ensure_python_venv", "test_venv_ensure", "run_checkout_tests", "phase1_oom_die", "phase1_pytest",
                 "relay_fetch_target"}
_AFTER_THE_CHANGE = {"resolve_expected_schema", "verify_schema_migration"}
_PRINTED_BEFORE = {"phase1_stop_end", "refuse_dirty_tree"}   # their stop lines are out already
_FENCES = {"mh_selftest_fence", "host_invariants_run"}


def test_every_die_before_phase_2_names_its_code() -> None:
    plain: list[str] = []
    func = ""
    for number, line in enumerate(DEPLOY_SH.read_text(encoding="utf-8").splitlines(), 1):
        start = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\(\)\s*\{", line)
        if start:
            func = start.group(1)
        elif line.startswith("}"):
            func = ""
        if line.lstrip().startswith("#") or not re.search(r'(?:^|[^A-Za-z_])die "', line) or 'STOP="' in line:
            continue
        if func in _REASON_TELLS | _AFTER_THE_CHANGE | _PRINTED_BEFORE | _FENCES or "DEPLOY_FAIL_REASON=busy" in line:
            continue
        plain.append(f"deploy.sh:{number} ({func or 'top level'}): {line.strip()[:120]}")
    assert plain == [], 'a die before Phase 2 needs STOP="<code> [<file>]" (DEPLOY_STOP_CODES)'


def test_the_codes_are_one_closed_list() -> None:
    text = DEPLOY_SH.read_text(encoding="utf-8")
    body = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    used = set(re.findall(r'STOP="([a-z][a-z0-9_]*)', body))
    used |= set(re.findall(r"\b(?:deploy_stop|phase1_stop) ([a-z][a-z0-9_]*)", body))
    used |= set(re.findall(r"\bcode=([a-z][a-z0-9_]*)\b", body))     # ufw_phase1, host_invariant_stop
    used |= set(re.findall(r'note_stop\("([a-z_]+)"', SYNC.read_text(encoding="utf-8")))
    assert used | {"other"} == set(_codes())
    assert len(set(_codes())) == len(_codes())


# --------------------------------------------------------------------------- #
# 2. The line, the hash, DRIFT_ACCEPTED
# --------------------------------------------------------------------------- #
def _stops(out: str) -> list[dict[str, Any]]:
    stops: list[dict[str, Any]] = agent.deploy_verdict(out, 0)["stops"]
    return stops


def test_a_stop_line_survives_any_text(tmp_path: Path) -> None:
    proc = _run(tmp_path, "deploy_stop repo_file '/etc/a b' $'say \"hi\" \\\\ \\t tab\\nnext: день'\n")
    assert proc.returncode == 0, proc.stderr
    [stop] = _stops(proc.stdout)
    assert (stop["code"], stop["file"]) == ("repo_file", "/etc/a b")
    assert stop["text"] == 'say "hi" \\   tab next: день'
    assert re.fullmatch(r"[0-9a-f]{16}", stop["hash"])


def test_a_long_text_stays_valid_json(tmp_path: Path) -> None:
    proc = _run(tmp_path, "deploy_stop other '' \"$(printf 'день\\\\\"%.0s' {1..200})\"\n")
    assert proc.returncode == 0, proc.stderr
    assert len(_stops(proc.stdout)) == 1, proc.stdout


def test_a_stop_without_a_code_says_other_and_a_reason_that_tells_has_none(tmp_path: Path) -> None:
    coded = _run(tmp_path, 'step preflight\nSTOP="node_role /opt/x/.env" die "no such role; nothing was changed"\n')
    [stop] = _stops(coded.stderr)
    assert (stop["code"], stop["file"], stop["text"]) == ("node_role", "/opt/x/.env", "no such role; nothing was changed")
    assert "[deploy:result failed step=preflight reason=preflight]" in coded.stderr
    assert [s["code"] for s in _stops(_run(tmp_path, 'step checks\ndie "boom"\n').stderr)] == ["other"]
    assert _stops(_run(tmp_path, 'step tests\ndie "Phase 1 gate: pytest failed"\n').stderr) == []
    assert _stops(_run(tmp_path, 'step preflight\nDEPLOY_FAIL_REASON=busy; die "another deploy"\n').stderr) == []


GATE = """
step checks
phase1_stop env_ports /opt/x/.env "ports clash; nothing was changed"
phase1_stop sudoers /etc/sudoers.d/x "a broken file"
echo WENT-ON
"""


def test_an_inspection_names_every_stop_and_a_deploy_dies_on_the_first(tmp_path: Path) -> None:
    look = _run(tmp_path, GATE, PHASE1_ONLY="1")
    assert look.returncode == 0 and "WENT-ON" in look.stdout
    assert [s["code"] for s in _stops(look.stdout)] == ["env_ports", "sudoers"]
    real = _run(tmp_path, GATE)
    assert real.returncode == 1 and "WENT-ON" not in real.stdout
    assert [s["code"] for s in _stops(real.stdout + real.stderr)] == ["env_ports"], "one line per finding, die adds none"
    assert "[deploy][FAIL] ports clash; nothing was changed" in real.stderr


HASH = "0123456789abcdef"


@pytest.mark.parametrize(
    ("accepted", "knob", "passes"),
    [
        pytest.param("", "1", True, id="the_knob_alone_covers_all"),
        pytest.param("", "0", False, id="no_knob"),
        pytest.param(f"unit_drift:{HASH}", "1", True, id="named"),
        pytest.param(f"config_awg:{HASH[::-1]},unit_drift:{HASH}", "1", True, id="second_in_the_list"),
        pytest.param(f"unit_drift:{HASH[::-1]}", "1", False, id="changed_since"),
        pytest.param(f"config_awg:{HASH}", "1", False, id="another_finding"),
        pytest.param(f"unit_drift:{HASH}", "0", False, id="a_list_without_the_knob"),
    ],
)
def test_drift_accepted_lets_through_exactly_what_it_names(tmp_path: Path, accepted: str, knob: str, passes: bool) -> None:
    proc = _run(tmp_path, f'if drift_allowed unit_drift {HASH} {knob}; then echo PASSES; else echo STOPS; fi\n',
                DRIFT_ACCEPTED=accepted)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == ("PASSES" if passes else "STOPS")


@pytest.mark.parametrize("raw", ["unit_drift", "unit_drift:123", f"UNIT:{HASH}", f"unit_drift:{HASH},", f"a b:{HASH}"])
def test_a_list_that_does_not_parse_stops_the_deploy(tmp_path: Path, raw: str) -> None:
    proc = _run(tmp_path, "echo SOURCED\n", DRIFT_ACCEPTED=raw)
    assert proc.returncode == 1 and "SOURCED" not in proc.stdout
    assert "DRIFT_ACCEPTED is not a list" in proc.stderr


def _sides(tmp_path: Path, host: str, repo: str) -> tuple[str, dict[str, Any], str]:
    (tmp_path / "host.unit").write_text(host, encoding="utf-8")
    (tmp_path / "repo.unit").write_text(repo, encoding="utf-8")
    proc = _run(tmp_path, f'WT=""; APP_DIR="{ROOT}"\n'
                f'drift_sides unit_drift /etc/x "{tmp_path}/host.unit" "{tmp_path}/repo.unit"\n'
                'deploy_stop unit_drift /etc/x differs "$DRIFT_HASH" "$DRIFT_HOST" "$DRIFT_REPO"\n'
                'deploy_stop_diff unit_drift "$DRIFT_HASH" /etc/x "$DRIFT_DIFF"\n')
    assert proc.returncode == 0, proc.stderr
    [stop] = _stops(proc.stdout)
    return stop["hash"], stop, proc.stdout


def test_the_hash_follows_both_files(tmp_path: Path) -> None:
    host, repo = "[Service]\nExecStart=/a\n", "[Service]\nExecStart=/b\n"
    first, stop, out = _sides(tmp_path, host, repo)
    assert (stop["host"], stop["repo"]) == (["ExecStart=/a"], ["ExecStart=/b"])
    assert f"[deploy:diff unit_drift {first}] /etc/x" in out and "| -ExecStart=/a" in out and "[deploy:diff end]" in out
    assert _sides(tmp_path, host, repo)[0] == first
    assert _sides(tmp_path, host + "# a note\n", repo)[0] != first, "the host's file changed since it was shown"
    assert _sides(tmp_path, host, repo + "# a note\n")[0] != first, "the new version brings another file"


# --------------------------------------------------------------------------- #
# 3. No secret
# --------------------------------------------------------------------------- #
SECRETS = ("Pa55w0rd-of-somebody", "c0ffee" * 8, "123456789:" + "A" * 35)


def test_no_secret_reaches_a_stop_line_or_a_diff(tmp_path: Path) -> None:
    host = f"[Service]\nEnvironment=DB_PASSWORD={SECRETS[0]}\nEnvironment=KEY={SECRETS[1]}\nEnvironment=T={SECRETS[2]}\n"
    _, stop, out = _sides(tmp_path, host, "[Service]\n")
    assert "DB_PASSWORD=***" in stop["host"][0]
    assert not [secret for secret in SECRETS if secret in out]


def test_a_secret_in_a_message_is_masked(tmp_path: Path) -> None:
    proc = _run(tmp_path, f"deploy_stop env_ports /x 'privateKey: {SECRETS[0]} and {SECRETS[1]}'\n")
    assert not [secret for secret in SECRETS if secret in proc.stdout], proc.stdout


# --------------------------------------------------------------------------- #
# The backends' configurations (backend-config-sync.py check --stops)
# --------------------------------------------------------------------------- #
def _xray(tmp_path: Path, **change: Any) -> tuple[Path, Path]:
    skeleton: dict[str, Any] = json.loads((ROOT / "deploy/xray/config.skeleton.json").read_text(encoding="utf-8"))
    live = json.loads(json.dumps(skeleton))
    for inbound in live["inbounds"]:
        reality = (inbound.get("streamSettings") or {}).get("realitySettings")
        if reality:
            reality["privateKey"] = SECRETS[0]
        if "clients" in (inbound.get("settings") or {}):
            inbound["settings"]["clients"] = change.get("clients", [])
    live["log"] = {**(live.get("log") or {}), "loglevel": change.get("loglevel", "debug")}
    path = tmp_path / "config.json"
    path.write_text(json.dumps(live), encoding="utf-8")
    return path, tmp_path / "stops"


def _check(tmp_path: Path, **change: Any) -> tuple[str, list[str], str]:
    config, stops = _xray(tmp_path, **change)
    proc = subprocess.run(
        [sys.executable, "-I", str(SYNC), "check", "--repo-root", str(ROOT), "--xray-config", str(config),
         "--awg-config", "/nonexistent/awg0.conf", "--hysteria-config", "/nonexistent/config.yaml", "--stops", str(stops)],
        capture_output=True, text=True, check=False,
    )
    assert proc.returncode == 3, proc.stdout + proc.stderr
    [line] = stops.read_text(encoding="utf-8").splitlines()
    return line.split("|")[1], line.split("|"), proc.stdout + line


def test_a_key_issued_since_does_not_change_the_hash_of_xrays_drift(tmp_path: Path) -> None:
    first, fields, _ = _check(tmp_path)
    assert fields[0] == "config_xray" and len(fields) == 5
    assert any("log.loglevel: 'debug'" in line for line in json.loads(fields[3])), fields
    assert _check(tmp_path, clients=[{"id": "u-1", "email": "a|b"}])[0] == first
    assert _check(tmp_path, loglevel="error")[0] != first


def test_the_reality_key_is_not_in_the_report(tmp_path: Path) -> None:
    skeleton: dict[str, Any] = json.loads((ROOT / "deploy/xray/config.skeleton.json").read_text(encoding="utf-8"))
    assert "privateKey" in json.dumps(skeleton)
    sync = _load(SYNC, "backend_config_sync_stops")
    findings: list[str] = []
    sync.compare({"a": {"privateKey": "old", "port": 1}, "passwords": ["x"]},
                 {"a": {"privateKey": SECRETS[0], "port": 2}, "passwords": ["x"]}, "r", findings)
    assert findings == ["DIFFERS           r.a.privateKey: skeleton '***' vs host '***'",
                        "DIFFERS           r.a.port: skeleton 1 vs host 2"]
    assert SECRETS[0] not in _check(tmp_path)[2]


def test_the_diff_report_is_bounded(tmp_path: Path) -> None:
    (tmp_path / "a").write_text("".join(f"line {i}\n" for i in range(2000)), encoding="utf-8")
    (tmp_path / "b").write_text("-- dashes\n", encoding="utf-8")
    proc = subprocess.run([sys.executable, "-I", str(REPORT), "files", str(tmp_path / "a"), str(tmp_path / "b")],
                          capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    host, repo, *diff = proc.stdout.splitlines()
    assert json.loads(host) == ["line 0", "line 1", "line 2"] and json.loads(repo) == ["-- dashes"]
    assert len(diff) < 410 and "more line(s)" in diff[-1]
