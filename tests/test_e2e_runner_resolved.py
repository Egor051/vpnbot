"""tests/e2e/runner_resolved.sh — the CI runner's own resolved drop-in, put aside for the drill.

Some GitHub-hosted runners carry /etc/systemd/resolved.conf.d/90-egress-proxy.conf (``DNS=``,
``Domains=~.``) from their egress-proxy setup. It sorts after the repo's 10-vpn-bot.conf, and
the rollback drill's Phase 1 stopped on «BEATEN resolved Resolve.DNS — in effect ""» on those
runners only (2026-12-09, run 48310800965). Pinned here:

1. The check keeps no runner exception: on a server that very file is BEATEN, and so is any
   other drop-in after ours that resets ``DNS=`` — also once the runner's is put aside (the
   real vpn-bot-host-check on tests/test_host_check.py's fake host).
2. runner_resolved_aside / runner_resolved_back with systemctl and getent stubbed (they
   refuse anything else): exactly that one file is put aside — a foreign drop-in stays —,
   resolved is restarted, pip's and deploy.sh's names are probed; one that does not resolve,
   or a restart that fails, puts it back; a runner without it is left alone.
3. The wiring: the drill puts it aside before apt and pip, back at its exit; the CI job gives
   a runner without it the same file at the same path before the drill; no production file
   knows the name.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.test_host_check import RESOLVED, HostLab

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "tests" / "e2e" / "runner_resolved.sh"
DRILL = ROOT / "tests" / "e2e" / "run_rollback_drill_e2e.sh"
CI = ROOT / ".github" / "workflows" / "ci.yml"

RUNNER_DROPIN = "/etc/systemd/resolved.conf.d/90-egress-proxy.conf"
RUNNER_CONTENT = "[Resolve]\nDNS=\nDomains=~.\n"
REPO_DROPIN = "/etc/systemd/resolved.conf.d/10-vpn-bot.conf"
DNS_NAMES = ["pypi.org", "files.pythonhosted.org", "github.com"]

pytestmark = pytest.mark.timeout(60)


# --------------------------------------------------------------------------- #
# 1. The check: no runner exception
# --------------------------------------------------------------------------- #
def _resolved_lab(tmp_path: Path) -> HostLab:
    lab = HostLab(tmp_path)
    lab.add("resolved", REPO_DROPIN, RESOLVED, src="deploy/host/resolved/10-vpn-bot.conf")
    return lab


def test_the_runners_dropin_is_beaten_as_on_any_server(tmp_path: Path) -> None:
    """The CI log's finding, word for word: the check does not know the runner's file."""
    lab = _resolved_lab(tmp_path)
    lab.host(RUNNER_DROPIN.lstrip("/"), RUNNER_CONTENT)
    for extra in ((), ("--pre-install",)):
        res = lab.run(*extra)
        assert res.rc == 1, res.out
        beaten = res.find("BEATEN", "resolved", "Resolve.DNS", RUNNER_DROPIN)
        assert beaten, res.out
        assert beaten[0][4].startswith(
            f'in effect "", the repo value of {REPO_DROPIN} is 1.1.1.1 8.8.8.8: {RUNNER_DROPIN} changes it'
        ), beaten
    # Put aside, as the drill does: the repo value is in effect.
    (lab.root / RUNNER_DROPIN.lstrip("/")).unlink()
    res = lab.run("--pre-install")
    assert res.rc == 0 and res.find("OK", "resolved", "Resolve.DNS"), res.out


def test_a_foreign_dropin_is_still_beaten_once_the_runners_is_put_aside(tmp_path: Path) -> None:
    """The drill still fails on a genuine BEATEN: only the runner's one file is put aside."""
    lab = _resolved_lab(tmp_path)
    lab.host(RUNNER_DROPIN.lstrip("/"), RUNNER_CONTENT)
    lab.host("etc/systemd/resolved.conf.d/95-provider.conf", "[Resolve]\nDNS=\nDNS=192.0.2.53\n")
    helper = Helper(tmp_path / "helper", dropin=lab.root / RUNNER_DROPIN.lstrip("/"))
    assert helper.run('runner_resolved_aside "$STASH"').rc == 0
    assert not helper.dropin.exists()
    assert (lab.root / "etc/systemd/resolved.conf.d/95-provider.conf").exists()
    res = lab.run("--pre-install")
    assert res.rc == 1, res.out
    beaten = res.find("BEATEN", "resolved", "Resolve.DNS", "/etc/systemd/resolved.conf.d/95-provider.conf")
    assert beaten, res.out
    assert beaten[0][4].startswith(
        f"in effect 192.0.2.53, the repo value of {REPO_DROPIN} is 1.1.1.1 8.8.8.8: "
        "/etc/systemd/resolved.conf.d/95-provider.conf changes it"
    ), beaten
    assert not res.find("BEATEN", "resolved", "Resolve.DNS", RUNNER_DROPIN)


# --------------------------------------------------------------------------- #
# 2. The helper, on a fake directory
# --------------------------------------------------------------------------- #
SYSTEMCTL = r"""#!/usr/bin/env bash
echo "systemctl $*" >> "$LOGS/calls.log"
[[ "$*" == "try-restart systemd-resolved.service" ]] || { echo "REFUSED: systemctl $*" >&2; exit 99; }
[[ -f "$SD/restart_fails" ]] && exit 1
# What resolved would read now: the runner's drop-in there or not.
if [[ -e "$DROPIN" ]]; then echo with >> "$LOGS/resolved.log"; else echo without >> "$LOGS/resolved.log"; fi
exit 0
"""

GETENT = r"""#!/usr/bin/env bash
echo "getent $*" >> "$LOGS/calls.log"
[[ "$1" == ahosts && $# -eq 2 ]] || { echo "REFUSED: getent $*" >&2; exit 99; }
grep -qxF "$2" "$SD/unresolvable" 2>/dev/null && exit 2
echo "192.0.2.10      STREAM $2"
"""


@dataclass
class Run:
    rc: int
    out: str
    err: str


class Helper:
    """runner_resolved.sh sourced in bash, its paths under tmp, systemctl and getent stubbed."""

    def __init__(self, tmp: Path, *, dropin: Path | None = None) -> None:
        self.tmp = tmp
        self.stub, self.sd, self.logs = tmp / "stub", tmp / "sd", tmp / "logs"
        for d in (self.stub, self.sd, self.logs):
            d.mkdir(parents=True, exist_ok=True)
        for name, body in (("systemctl", SYSTEMCTL), ("getent", GETENT)):
            (self.stub / name).write_text(body, encoding="utf-8")
            (self.stub / name).chmod(0o755)
        self.dropin = dropin or tmp / "etc/systemd/resolved.conf.d/90-egress-proxy.conf"
        self.dropin.parent.mkdir(parents=True, exist_ok=True)
        self.stash = tmp / "work/resolved.conf.d"

    def run(self, script: str, *, wait: int = 1) -> Run:
        path = f"{self.stub}:/usr/bin:/bin"
        # deploy.sh runs this suite AS ROOT on the server: the real systemctl must never answer.
        assert shutil.which("systemctl", path=path) == str(self.stub / "systemctl")
        assert shutil.which("getent", path=path) == str(self.stub / "getent")
        prog = (f'. "{HELPER}"\n'
                'RUNNER_RESOLVED_DROPIN="$DROPIN"\n'
                f"RUNNER_DNS_WAIT={wait}\n"
                + script)
        env = {"PATH": path, "HOME": str(self.tmp), "LANG": "C.UTF-8", "LOGS": str(self.logs),
               "SD": str(self.sd), "DROPIN": str(self.dropin), "STASH": str(self.stash)}
        proc = subprocess.run(["bash", "-c", prog], cwd=str(self.tmp), env=env, capture_output=True,
                              text=True, check=False)
        return Run(proc.returncode, proc.stdout, proc.stderr)

    def calls(self) -> list[str]:
        p = self.logs / "calls.log"
        return p.read_text(encoding="utf-8").splitlines() if p.exists() else []

    def resolved(self) -> list[str]:
        p = self.logs / "resolved.log"
        return p.read_text(encoding="utf-8").splitlines() if p.exists() else []


def test_aside_moves_exactly_that_file_restarts_resolved_and_probes_dns(tmp_path: Path) -> None:
    h = Helper(tmp_path)
    h.dropin.write_text(RUNNER_CONTENT, encoding="utf-8")
    foreign = h.dropin.parent / "50-foreign.conf"
    foreign.write_text("[Resolve]\nDNS=\n", encoding="utf-8")
    res = h.run('runner_resolved_aside "$STASH"')
    assert res.rc == 0, res.err
    assert not h.dropin.exists()
    assert (h.stash / h.dropin.name).read_text(encoding="utf-8") == RUNNER_CONTENT
    assert foreign.exists(), "never a glob: another drop-in is not the runner's"
    assert sorted(p.name for p in h.stash.iterdir()) == [h.dropin.name]
    assert (h.stash.stat().st_mode & 0o777) == 0o700
    assert h.resolved() == ["without"]
    assert [c for c in h.calls() if c.startswith("getent")] == [f"getent ahosts {n}" for n in DNS_NAMES]
    # The CI log shows what the runner had set.
    assert "  | DNS=\n  | Domains=~.\n" in res.out
    assert "these resolve: pypi.org files.pythonhosted.org github.com" in res.out


def test_back_puts_it_back_and_restarts_resolved_with_it(tmp_path: Path) -> None:
    h = Helper(tmp_path)
    h.dropin.write_text(RUNNER_CONTENT, encoding="utf-8")
    res = h.run('runner_resolved_aside "$STASH" && runner_resolved_back "$STASH"')
    assert res.rc == 0, res.err
    assert h.dropin.read_text(encoding="utf-8") == RUNNER_CONTENT
    assert list(h.stash.iterdir()) == []
    assert h.resolved() == ["without", "with"]
    # Twice (the drill's cleanup after an early stop): nothing more happens.
    assert h.run('runner_resolved_back "$STASH"').rc == 0
    assert h.resolved() == ["without", "with"]


def test_under_the_drills_shell_options_it_is_back_at_exit(tmp_path: Path) -> None:
    """set -Eeuo pipefail and the EXIT trap, as in run_rollback_drill_e2e.sh: back on any exit."""
    h = Helper(tmp_path)
    h.dropin.write_text(RUNNER_CONTENT, encoding="utf-8")
    res = h.run("set -Eeuo pipefail\n"
                "trap 'runner_resolved_back \"$STASH\" || true' EXIT\n"
                'runner_resolved_aside "$STASH" || exit 7\n'
                '[[ ! -e "$DROPIN" ]]\n'
                "echo the-drill-runs\n"
                "false\n")
    assert res.rc == 1 and "the-drill-runs" in res.out, res.err
    assert h.dropin.read_text(encoding="utf-8") == RUNNER_CONTENT
    assert h.resolved() == ["without", "with"]


def test_a_runner_without_it_is_left_alone(tmp_path: Path) -> None:
    h = Helper(tmp_path)
    res = h.run('runner_resolved_aside "$STASH" && runner_resolved_back "$STASH"')
    assert res.rc == 0, res.err
    assert f"no {h.dropin} on this runner" in res.out
    assert h.calls() == [], "no restart, no probe"
    assert not h.stash.exists() and not h.dropin.exists()


def test_a_name_that_does_not_resolve_puts_it_back(tmp_path: Path) -> None:
    h = Helper(tmp_path)
    h.dropin.write_text(RUNNER_CONTENT, encoding="utf-8")
    (h.sd / "unresolvable").write_text("files.pythonhosted.org\n", encoding="utf-8")
    # A wait of 0 s: no sleep in the suite (Phase 1 runs it on one CPU, CLAUDE.md).
    res = h.run('runner_resolved_aside "$STASH"; echo "rc=$?"', wait=0)
    assert "rc=1" in res.out
    assert "files.pythonhosted.org did not resolve within 0s — put back" in res.err
    assert h.dropin.read_text(encoding="utf-8") == RUNNER_CONTENT
    assert h.resolved() == ["without", "with"]
    assert "getent ahosts github.com" not in h.calls(), "it stops at the first name that fails"


def test_a_restart_that_fails_puts_it_back(tmp_path: Path) -> None:
    h = Helper(tmp_path)
    h.dropin.write_text(RUNNER_CONTENT, encoding="utf-8")
    (h.sd / "restart_fails").write_text("", encoding="utf-8")
    res = h.run('runner_resolved_aside "$STASH"; echo "rc=$?"')
    assert "rc=1" in res.out
    assert "systemd-resolved.service did not restart without it — put back" in res.err
    assert h.dropin.read_text(encoding="utf-8") == RUNNER_CONTENT
    assert not [c for c in h.calls() if c.startswith("getent")]


# --------------------------------------------------------------------------- #
# 3. The wiring
# --------------------------------------------------------------------------- #
def test_the_helper_names_one_exact_path() -> None:
    text = HELPER.read_text(encoding="utf-8")
    assert re.findall(r"^RUNNER_RESOLVED_DROPIN=(.*)$", text, re.M) == [RUNNER_DROPIN]
    assert re.findall(r"^RUNNER_DNS_NAMES=\((.*)\)$", text, re.M) == [" ".join(DNS_NAMES)]


def test_the_drill_puts_it_aside_before_apt_and_pip_and_back_at_exit() -> None:
    text = DRILL.read_text(encoding="utf-8")
    assert '. "${REPO_ROOT}/tests/e2e/runner_resolved.sh"' in text
    cleanup = text[text.index("cleanup() {"):]
    cleanup = cleanup[: cleanup.index("\n}\n")]
    assert 'runner_resolved_back "$RESOLVED_STASH" || true' in cleanup
    assert text.index("trap cleanup EXIT") < text.index('runner_resolved_aside "$RESOLVED_STASH"')
    aside = text.index('runner_resolved_aside "$RESOLVED_STASH" \\\n  || fail ')
    assert aside < text.index("apt-get -o DPkg::Lock::Timeout=300 install")
    assert aside < text.index('bash "$INSTALL_SH"')
    assert aside < text.index("redeploy check CHECK=1")


def test_the_ci_job_gives_every_runner_the_same_file_before_the_drill() -> None:
    ci = CI.read_text(encoding="utf-8")
    job = ci[ci.index("  rollback-drill-e2e:"):]
    nxt = re.search(r"\n  [A-Za-z0-9_-]+:\n", job)
    job = job[: nxt.start()] if nxt else job
    step = job.index("      - name: The resolved drop-in some runners carry, on every runner\n")
    assert step < job.index("      - name: Run the rollback drill\n")
    body = job[step:job.index("      - name: Run the rollback drill\n")]
    assert f"          f={RUNNER_DROPIN}\n" in body
    # Only on a runner without its own; resolved is not touched here.
    assert '          if [ -e "$f" ]; then\n' in body
    assert "          printf '[Resolve]\\nDNS=\\nDomains=~.\\n' | sudo tee \"$f\" >/dev/null\n" in body
    assert "systemctl" not in body.split("run: |", 1)[1]


def test_no_production_file_knows_the_runners_dropin() -> None:
    """The exception lives in tests/e2e only: deploy.sh and the check judge every file alike."""
    hits = [str(p.relative_to(ROOT)) for top in ("scripts", "deploy", "services", "bot", "config")
            for p in (ROOT / top).rglob("*")
            if p.is_file() and "__pycache__" not in p.parts and b"egress-proxy" in p.read_bytes()]
    assert hits == []
    for name in ("90-egress-proxy", "egress-proxy"):
        assert name not in (ROOT / "deploy/host/accepted-overrides.list").read_text(encoding="utf-8")
