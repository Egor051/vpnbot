"""tests/e2e/runner_proxy.sh — the CI runner's own outbound proxy, off port 443 for the e2e.

Some GitHub-hosted runners run egress-outbound-proxy.service on 127.0.0.2:443; xray's
0.0.0.0:443 cannot be bound beside it, so the setup and the restore e2e failed at xray_start on
those runners only (2026-12-22, run 51145339273). Pinned here:

1. runner_proxy_aside with systemctl, ss, curl and getent stubbed (they refuse anything else):
   the names go to the direct resolver first, then exactly that one unit is stopped, 443 must be
   free and a request must leave the runner; a step that fails puts both back; a runner without
   the unit is left alone.
2. The wiring: the setup and the restore do it before root's network is closed, the relay's
   installation before the bot looks at the server; the CI jobs give a runner
   without the unit a stand-in at the same address; no production file knows the name.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "tests" / "e2e" / "runner_proxy.sh"
SETUP = ROOT / "tests" / "e2e" / "run_setup_e2e.sh"
RESTORE = ROOT / "tests" / "e2e" / "run_restore_e2e.sh"
RELAY_SETUP = ROOT / "tests" / "e2e" / "run_relay_setup_e2e.sh"
CI = ROOT / ".github" / "workflows" / "ci.yml"
UNIT = "egress-outbound-proxy.service"
DROPIN_TEXT = "[Resolve]\nDNS=\nDomains=~.\n"
STOP = f"systemctl --job-mode=ignore-dependencies stop {UNIT}"

pytestmark = pytest.mark.timeout(60)

# The unit's state is the file $SD/active; the port is taken while it is there (or $SD/squatter).
SYSTEMCTL = r"""#!/usr/bin/env bash
echo "systemctl $*" >> "$LOGS/calls.log"
case "$*" in
  "is-active --quiet egress-outbound-proxy.service") [[ -e "$SD/active" ]] ;;
  "--job-mode=ignore-dependencies stop egress-outbound-proxy.service")
    [[ -e "$SD/stop_fails" ]] && exit 1
    rm -f "$SD/active" ;;
  "start egress-outbound-proxy.service") : > "$SD/active" ;;
  "reset-failed egress-outbound-proxy.service" | "try-restart systemd-resolved.service") : ;;
  *) echo "REFUSED: systemctl $*" >&2; exit 99 ;;
esac
"""
SS = r"""#!/usr/bin/env bash
echo "ss $*" >> "$LOGS/calls.log"
[[ "$*" == "-Hltnp sport = :443" ]] || { echo "REFUSED: ss $*" >&2; exit 99; }
[[ -e "$SD/ss_fails" ]] && exit 1
[[ -e "$SD/active" ]] && echo 'LISTEN 0 4096 127.0.0.2:443 0.0.0.0:* users:(("outbound-proxy",pid=2098,fd=4))'
[[ -e "$SD/squatter" ]] && echo 'LISTEN 0 511 0.0.0.0:443 0.0.0.0:* users:(("other",pid=7,fd=4))'
exit 0
"""
CURL = r"""#!/usr/bin/env bash
echo "curl $*" >> "$LOGS/calls.log"
[[ "${@: -1}" == "https://github.com" ]] || { echo "REFUSED: curl $*" >&2; exit 99; }
[[ ! -e "$SD/no_way_out" ]]
"""
GETENT = r"""#!/usr/bin/env bash
echo "getent $*" >> "$LOGS/calls.log"
[[ -e "$SD/unresolvable" ]] && exit 2
echo "192.0.2.10      STREAM $2"
"""


@dataclass
class Run:
    rc: int
    out: str
    err: str


class Runner:
    """runner_proxy.sh sourced in bash, every command that reaches the host stubbed."""

    def __init__(self, tmp: Path, *, proxy: bool = True, dropin: bool = True) -> None:
        self.tmp = tmp
        self.stub, self.sd, self.logs = tmp / "stub", tmp / "sd", tmp / "logs"
        for d in (self.stub, self.sd, self.logs):
            d.mkdir(parents=True)
        for name, body in (("systemctl", SYSTEMCTL), ("ss", SS), ("curl", CURL), ("getent", GETENT)):
            (self.stub / name).write_text(body, encoding="utf-8")
            (self.stub / name).chmod(0o755)
        self.dropin = tmp / "etc/systemd/resolved.conf.d/90-egress-proxy.conf"
        self.dropin.parent.mkdir(parents=True)
        self.stash = tmp / "work/resolved.conf.d"
        if proxy:
            self.flag("active")
        if dropin:
            self.dropin.write_text(DROPIN_TEXT, encoding="utf-8")

    def flag(self, name: str) -> None:
        (self.sd / name).write_text("", encoding="utf-8")

    @property
    def active(self) -> bool:
        return (self.sd / "active").exists()

    def aside(self) -> Run:
        path = f"{self.stub}:/usr/bin:/bin"
        # deploy.sh runs this suite AS ROOT on the server: the real commands must never answer.
        for name in ("systemctl", "ss", "curl", "getent"):
            assert shutil.which(name, path=path) == str(self.stub / name)
        # Waits of 0 s: no sleep in the suite (Phase 1 runs it on one CPU, CLAUDE.md).
        prog = (f'set -Eeuo pipefail\n. "{HELPER}"\nRUNNER_RESOLVED_DROPIN="$DROPIN"\n'
                "RUNNER_DNS_WAIT=0\nRUNNER_PROXY_WAIT=0\n"
                'runner_proxy_aside "$STASH" || exit 7\n')
        env = {"PATH": path, "HOME": str(self.tmp), "LANG": "C.UTF-8", "LOGS": str(self.logs),
               "SD": str(self.sd), "DROPIN": str(self.dropin), "STASH": str(self.stash)}
        proc = subprocess.run(["bash", "-c", prog], cwd=str(self.tmp), env=env, capture_output=True,
                              text=True, check=False)
        return Run(proc.returncode, proc.stdout, proc.stderr)

    def calls(self) -> list[str]:
        p = self.logs / "calls.log"
        return p.read_text(encoding="utf-8").splitlines() if p.exists() else []


# --------------------------------------------------------------------------- #
# 1. The helper
# --------------------------------------------------------------------------- #
def test_the_names_go_direct_first_then_that_one_unit_is_stopped_and_the_way_out_checked(tmp_path: Path) -> None:
    r = Runner(tmp_path)
    res = r.aside()
    assert res.rc == 0, res.err
    assert not r.active
    assert not r.dropin.exists() and (r.stash / r.dropin.name).read_text(encoding="utf-8") == DROPIN_TEXT
    calls = r.calls()
    assert [c for c in calls if " stop " in c] == [STOP], "its exact name, nothing that depends on it"
    assert calls.index("systemctl try-restart systemd-resolved.service") < calls.index("getent ahosts github.com")
    assert calls.index("getent ahosts github.com") < calls.index(STOP)
    assert calls.index(STOP) < max(i for i, c in enumerate(calls) if c.startswith("ss "))
    assert calls[-1].startswith("curl ") and "--max-time" in calls[-1]
    assert not [c for c in calls if c.startswith("systemctl start")]
    # The CI log says who held the port.
    assert '  | LISTEN 0 4096 127.0.0.2:443 0.0.0.0:* users:(("outbound-proxy",pid=2098,fd=4))' in res.out
    assert "port 443 is free and https://github.com is reached directly" in res.out


def test_a_runner_without_it_is_left_alone(tmp_path: Path) -> None:
    r = Runner(tmp_path, proxy=False)
    res = r.aside()
    assert res.rc == 0, res.err
    assert f"no {UNIT} running on this runner" in res.out
    assert r.calls() == [f"systemctl is-active --quiet {UNIT}"]
    assert r.dropin.exists() and not r.stash.exists()


def test_the_stand_in_has_no_dropin_and_is_stopped_the_same_way(tmp_path: Path) -> None:
    r = Runner(tmp_path, dropin=False)
    res = r.aside()
    assert res.rc == 0, res.err
    assert not r.active and STOP in r.calls()


@pytest.mark.parametrize(("flag", "said"), [
    ("no_way_out", "https://github.com is not reached within 0s — put back"),
    ("squatter", "port 443 is still taken: LISTEN 0 511 0.0.0.0:443"),
    ("ss_fails", "port 443 is still taken: ss failed"),
    ("stop_fails", f"{UNIT} did not stop — put back"),
])
def test_a_step_that_fails_puts_the_proxy_and_the_names_back(tmp_path: Path, flag: str, said: str) -> None:
    r = Runner(tmp_path)
    r.flag(flag)
    res = r.aside()
    assert res.rc == 7, res.out
    assert said in res.err, res.err
    assert r.active, "the runner has its proxy again"
    assert r.dropin.read_text(encoding="utf-8") == DROPIN_TEXT
    calls = r.calls()
    assert calls.index(f"systemctl start {UNIT}") < len(calls) - 1 - calls[::-1].index(
        "systemctl try-restart systemd-resolved.service"), "the proxy first, then the names that lead to it"


def test_names_that_do_not_resolve_directly_leave_the_proxy_running(tmp_path: Path) -> None:
    r = Runner(tmp_path)
    r.flag("unresolvable")
    res = r.aside()
    assert res.rc == 7 and "did not resolve" in res.err
    assert r.active and STOP not in r.calls()
    assert r.dropin.read_text(encoding="utf-8") == DROPIN_TEXT


# --------------------------------------------------------------------------- #
# 2. The wiring
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("script", [SETUP, RESTORE], ids=["setup", "restore"])
def test_the_e2e_stops_it_before_the_network_is_closed_for_root(script: Path) -> None:
    text = script.read_text(encoding="utf-8")
    assert '. "${REPO_ROOT}/tests/e2e/runner_proxy.sh"' in text
    aside = text.index('runner_proxy_aside "${WORK}/resolved.conf.d" \\\n  || fail ')
    assert text.index('bash "$INSTALL_SH"') < aside < text.index("iptables -A OUTPUT -m owner --uid-owner 0")
    # Not started again: xray holds 0.0.0.0:443 by then (runner_proxy.sh).
    assert "runner_proxy_back" not in text


def test_the_relays_e2e_stops_it_before_the_bot_looks_at_the_server() -> None:
    text = RELAY_SETUP.read_text(encoding="utf-8")
    assert '. "${REPO_ROOT}/tests/e2e/runner_proxy.sh"' in text and "runner_proxy_back" not in text
    aside = text.index('runner_proxy_aside "${WORK}/resolved.conf.d" \\\n  || fail ')
    assert text.index("apt-get -o DPkg::Lock::Timeout=300 install") < aside < text.index("tests/e2e/drive_relay_setup.py\" \"$WORK\"")


@pytest.mark.parametrize(("job", "run_step"), [
    ("setup-e2e", "Run the first setup end to end"),
    ("restore-e2e", "Restore the backup on this clean host"),
    ("relay-setup-e2e", "Install a relay as the bot does"),
])
def test_the_ci_job_gives_every_runner_a_proxy_at_the_same_address(job: str, run_step: str) -> None:
    ci = CI.read_text(encoding="utf-8")
    text = ci[ci.index(f"  {job}:\n"):]
    nxt = re.search(r"\n  [A-Za-z0-9_-]+:\n", text)
    text = text[: nxt.start()] if nxt else text
    step = text.index("      - name: The outbound proxy some runners run, on every runner\n")
    body = text[step:text.index(f"      - name: {run_step}\n")]
    assert f"          unit={UNIT}\n" in body
    assert '          if systemctl is-active --quiet "$unit"; then\n' in body
    assert "-m http.server 443 --bind 127.0.0.2 " in body


def test_no_production_file_knows_the_runners_proxy() -> None:
    hits = [str(p.relative_to(ROOT)) for top in ("scripts", "deploy", "services", "bot", "config", "adapters")
            for p in (ROOT / top).rglob("*")
            if p.is_file() and "__pycache__" not in p.parts and b"outbound-proxy" in p.read_bytes()]
    assert hits == []
