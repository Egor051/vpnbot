"""deploy.sh Phase 1: CI's verdict in place of the whole suite, and the smoke that goes with it.

``run_checkout_tests`` asks in this order: the Phase 1 stamp, CI's verdict, the suite. Every row of
the table in docs/deployment.md «CI's verdict instead of the suite» is run here through the
DEPLOY_SELFTEST=1 seam: under it ``ci_query`` never asks GitHub, and a test puts its own answer in
its place. What GitHub's answer means is tests/test_ci_verdict.py; the whole chain, from the real
deploy.sh to a server that answers as GitHub, is in tests/e2e/run_rollback_drill_e2e.sh.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from bot.deploy_views import deploy_failure_text, deploy_warnings_text
from bot.drift_views import stopped_text
from bot.wizard_views import final_keyboard, final_text
from i18n import t, use_locale
from services.deploy_result import deploy_failure_from, deploy_warnings_from
from services.deploy_stops import CI_CODES, VERSION_CODES, stops_from
from services.wizard import parse_status

ROOT = Path(__file__).resolve().parents[1]
DEPLOY_SH = ROOT / "scripts" / "deploy.sh"
AGENT = ROOT / "scripts" / "vpn-relay-agent"

pytestmark = pytest.mark.timeout(120)

RUN = "52334345681"
ORIGIN = "https://github.com/Egor051/vpnbot.git"
URL = f"https://github.com/Egor051/vpnbot/actions/runs/{RUN}"


def _load(path: Path, name: str) -> ModuleType:
    loader = SourceFileLoader(name, str(path))
    spec = spec_from_loader(name, loader)
    assert spec is not None
    module = module_from_spec(spec)
    loader.exec_module(module)
    return module


def _git(cwd: Path, *args: str) -> str:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.net",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.net"}
    return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout.strip()


# The suite and its venv, played: what runs says so. The smoke's Python is the tests' own.
PLAYED = r"""
ci_query() { printf 'ASKED %s %s\n' "$1" "$2" >> "$SD/asked"; cat "$SD/answer"; return "$(cat "$SD/rc" 2>/dev/null || echo 0)"; }
test_venv_ensure() { echo "VENV $1"; }
phase1_collect_total() { PHASE1_TOTAL=3; }
phase1_pytest() { echo "PYTEST $1"; }
phase1_mem_probe() { PHASE1_MEM_MODE=plain; }
ensure_python_venv() { echo "ENSUREPIP"; }
"""
GATE = 'step tests\nrun_checkout_tests\nstep checks\nphase1_smoke\necho "TESTS_RAN=$TESTS_RAN LINE=$PHASE1_TESTS_LINE"\n'


class Host:
    def __init__(self, tmp_path: Path) -> None:
        self.tmp, self.repo, self.sd = tmp_path, tmp_path / "repo", tmp_path / "sd"
        for d in (self.repo / "deploy", self.repo / "scripts", self.sd, tmp_path / "state", tmp_path / "venv" / "bin"):
            d.mkdir(parents=True)
        _git(self.repo, "init", "-q", "-b", "main")
        _git(self.repo, "remote", "add", "origin", ORIGIN)
        for name in ("constraints-hashed.txt", "constraints-dev-hashed.txt"):
            (self.repo / name).write_text("a==1\n", encoding="utf-8")
        (self.repo / "deploy" / "ci-verdict.py").write_text("raise SystemExit('never run here')\n", encoding="utf-8")
        self.smoke("print('379 modules load in 6.1 s, peak 198 MB')\n")
        # ruff and compileall of the whole suite: the venv's python agrees to everything but the smoke.
        python = tmp_path / "venv" / "bin" / "python"
        python.write_text(f'#!/bin/bash\n[[ "$1" != "-m" ]] || {{ echo "RUN $2" >> "{self.sd}/ran"; exit 0; }}\nexec {sys.executable} "$@"\n',
                          encoding="utf-8")
        python.chmod(0o755)

    def smoke(self, source: str) -> None:
        (self.repo / "deploy" / "phase1-smoke.py").write_text(source, encoding="utf-8")
        self.commit()

    def commit(self) -> None:
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-qm", "c", "--allow-empty")

    @property
    def sha(self) -> str:
        return _git(self.repo, "rev-parse", "HEAD")

    def says(self, *lines: str, rc: int = 0) -> None:
        (self.sd / "answer").write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
        (self.sd / "rc").write_text(str(rc), encoding="utf-8")

    def asked(self) -> list[str]:
        path = self.sd / "asked"
        return path.read_text(encoding="utf-8").splitlines() if path.exists() else []

    def run(self, body: str = GATE, *, played: str = PLAYED, role: str = "main", path: Path | None = None,
            **env: str) -> subprocess.CompletedProcess[str]:
        driver = self.tmp / "driver.sh"
        env = {"SD": str(self.sd), "PHASE1_STAMP": str(self.tmp / "state" / "phase1-ok"),
               "TEST_VENV": str(self.tmp / "venv"), "TMPDIR": str(self.tmp / "state"), **env}
        driver.write_text(
            "set -euo pipefail\nexport DEPLOY_SELFTEST=1\n" + (f'export PATH="{path}:$PATH"\n' if path else "")
            + "".join(f"export {k}='{v}'\n" for k, v in env.items())
            + f'source "{DEPLOY_SH}"\nVENV=/nonexistent; VENV_PREV=/nonexistent; NODE_ROLE={role}\n'
            + 'DEPLOY_TARGET=HEAD; DEPLOY_TARGET_LABEL="origin/main"; TAG=abc\n' + played + body, encoding="utf-8")
        return subprocess.run(["bash", str(driver)], cwd=self.repo, capture_output=True, text=True, check=False, timeout=100)


@pytest.fixture
def host(tmp_path: Path) -> Host:
    made = Host(tmp_path)
    made.says("verdict=green", f"run={RUN}")
    return made


def _stops(out: str) -> list[dict[str, Any]]:
    return [{"code": code, **json.loads(data)} for code, data in re.findall(r"^\[deploy:stop (\w+)\] (.+)$", out, re.MULTILINE)]


def _full_suite_ran(proc: subprocess.CompletedProcess[str]) -> bool:
    return "VENV full" in proc.stdout and "PYTEST 3" in proc.stdout and "[deploy:tests total=3]" in proc.stdout


# ── green ────────────────────────────────────────────────────────────────────
def test_green_skips_the_suite_and_runs_the_smoke(host: Host) -> None:
    proc = host.run()
    assert proc.returncode == 0, proc.stderr
    assert f"[deploy:skip tests] CI green: run {RUN}, commit {host.sha[:12]}\n" in proc.stdout
    assert host.asked() == [f"ASKED Egor051/vpnbot {host.sha}"], "asked once, about the whole sha of the checkout"
    assert "VENV runtime" in proc.stdout and "VENV full" not in proc.stdout and "PYTEST" not in proc.stdout
    assert not (host.sd / "ran").exists(), "neither ruff nor the full compileall"
    assert "379 modules load in 6.1 s" in proc.stdout
    assert f"TESTS_RAN=1 LINE=CI green (run {RUN}), the smoke passed here" in proc.stdout
    assert "[deploy:warn" not in proc.stdout and "[deploy:stop" not in proc.stdout


def test_the_verdict_is_asked_before_any_venv_is_built(host: Host) -> None:
    host.says("verdict=none", "why=GitHub answered HTTP 500")
    proc = host.run(played=PLAYED.replace('echo "VENV $1"', 'echo "VENV $1, asked $(wc -l < "$SD/asked")"'))
    assert "VENV full, asked 1" in proc.stdout


def test_a_smoke_that_fails_stops_the_deploy(host: Host) -> None:
    host.smoke("print('1 of 379 modules fail: services.keys (ModuleNotFoundError: No module named x)')\nraise SystemExit(1)\n")
    proc = host.run()
    assert proc.returncode != 0 and "TESTS_RAN" not in proc.stdout
    assert "[deploy:result failed step=checks reason=checks]" in proc.stdout + proc.stderr
    (stop,) = _stops(proc.stdout)
    assert stop["code"] == "smoke" and "services.keys (ModuleNotFoundError" in stop["text"]
    assert "CI is green, but the new version does not load on this host — nothing was changed: 1 of 379" in proc.stderr


def test_a_smoke_that_says_nothing_is_a_failure_too(host: Host) -> None:
    host.smoke("import os\nos._exit(3)\n")
    proc = host.run()
    assert proc.returncode != 0 and "it ended without an answer (exit 3)" in proc.stderr


def test_an_inspection_reports_a_failed_smoke_and_writes_no_stamp(host: Host) -> None:
    host.smoke("print('nope')\nraise SystemExit(1)\n")
    proc = host.run(GATE + "phase1_stamp_write\n", PHASE1_ONLY="1")
    assert proc.returncode == 0, proc.stderr
    assert "TESTS_RAN=0 LINE=CI green" in proc.stdout and "the smoke has not passed" in proc.stdout
    assert [s["code"] for s in _stops(proc.stdout)] == ["smoke"]
    assert not (host.tmp / "state" / "phase1-ok").exists()


def test_the_smoke_sees_neither_a_knob_nor_a_secret(host: Host) -> None:
    host.smoke("import os, sys\nprint(sorted(set(os.environ) - {'PWD', 'SHLVL', '_'}), os.getcwd() == sys.argv[2], sys.flags.isolated, sys.argv[1])\n")
    proc = host.run(BOT_TOKEN="1:secret", DB_PATH="/x/vpn.db")
    assert "['LC_ALL', 'PATH'] True 1 imports" in proc.stdout, proc.stdout + proc.stderr


# ── the audit ────────────────────────────────────────────────────────────────
def test_only_the_audit_red_goes_on_with_a_warning(host: Host) -> None:
    host.says("verdict=audit", f"run={RUN}")
    proc = host.run()
    assert proc.returncode == 0, proc.stderr
    assert f"[deploy:skip tests] CI green: run {RUN}, commit {host.sha[:12]}\n" in proc.stdout
    assert f"[deploy:warn ci_audit] Dependency Audit is red for this commit: {URL}\n" in proc.stdout
    assert "TESTS_RAN=1" in proc.stdout and "Dependency Audit is red" in proc.stderr
    (warning,) = deploy_warnings_from([{"code": "ci_audit", "text": "Dependency Audit is red"}])
    assert t("deploy_warn_ci_audit") in deploy_warnings_text([warning])


# ── still running, red ───────────────────────────────────────────────────────
def test_a_run_in_progress_stops_and_changes_nothing(host: Host) -> None:
    host.says("verdict=pending", f"run={RUN}")
    proc = host.run()
    assert proc.returncode != 0
    assert "[deploy:result failed step=tests reason=ci_pending]" in proc.stdout + proc.stderr
    (stop,) = _stops(proc.stdout)
    assert (stop["code"], stop["file"], stop["repo"]) == ("ci_pending", URL, [])
    assert "VENV" not in proc.stdout and "PYTEST" not in proc.stdout


def test_red_tests_stop_with_the_jobs_and_the_link(host: Host) -> None:
    host.says("verdict=failed", f"run={RUN}", "job=Tests Python 3.12", 'job=Setup "end" \\ to-end', "job=Third", "more=2")
    proc = host.run()
    assert proc.returncode != 0
    assert "[deploy:result failed step=tests reason=ci_failed]" in proc.stdout + proc.stderr
    (stop,) = _stops(proc.stdout)
    assert stop["code"] == "ci_failed" and stop["file"] == URL
    assert stop["repo"] == ["Tests Python 3.12", 'Setup "end" \\ to-end', "Third (+2)"]
    assert "Failed jobs: Tests Python 3.12, Setup \"end\" \\ to-end, Third and 2 more" in proc.stderr
    assert "VENV" not in proc.stdout and "PYTEST" not in proc.stdout


def test_red_without_names_says_so(host: Host) -> None:
    host.says("verdict=failed", f"run={RUN}")
    proc = host.run()
    assert "Failed jobs: GitHub did not name them" in proc.stderr and _stops(proc.stdout)[0]["repo"] == []


@pytest.mark.parametrize(("said", "code"), [("pending", "ci_pending"), ("failed", "ci_failed")])
def test_an_inspection_reports_the_stop_and_reaches_the_other_gates(host: Host, said: str, code: str) -> None:
    host.says(f"verdict={said}", f"run={RUN}")
    proc = host.run(GATE + 'phase1_stamp_write\necho "REASON=[$DEPLOY_FAIL_REASON]"\n', PHASE1_ONLY="1")
    assert proc.returncode == 0, proc.stderr
    assert [s["code"] for s in _stops(proc.stdout)] == [code]
    assert f"[deploy:skip tests] CI {said}: run {RUN}, commit {host.sha[:12]} — not run here" in proc.stdout
    assert f"TESTS_RAN=0 LINE=not passed — CI {said} (run {RUN})" in proc.stdout
    assert "REASON=[]" in proc.stdout, "a later gate keeps a reason of its own"
    assert "379 modules" not in proc.stdout, "the smoke stands in for green tests only"
    assert not (host.tmp / "state" / "phase1-ok").exists()


# ── no verdict: the whole suite, as before ───────────────────────────────────
@pytest.mark.parametrize(("lines", "rc", "why"), [
    pytest.param(["verdict=none", "why=GitHub has no CI run for this commit on main"], 0, "GitHub has no CI run for this commit on main", id="no_run"),
    pytest.param(["verdict=none", f"run={RUN}", "why=run 1 ended with «cancelled»"], 0, "run 1 ended with «cancelled»", id="cancelled"),
    pytest.param(["verdict=none", "why=GitHub did not answer: TimeoutError"], 0, "GitHub did not answer: TimeoutError", id="no_network"),
    pytest.param([], 0, "GitHub's answer has no verdict", id="nothing"),
    pytest.param(["verdict=green"], 0, "GitHub's answer has no verdict", id="green_without_a_run"),
    pytest.param(["verdict=green", "run=12; rm -rf /"], 0, "GitHub's answer has no verdict", id="a_run_that_is_no_number"),
    pytest.param(["verdict=GREEN", f"run={RUN}"], 0, "GitHub's answer has no verdict", id="an_unknown_word"),
    pytest.param(["verdict=green", f"run={RUN}"], 124, "the question to GitHub did not finish (exit 124)", id="the_tool_was_stopped"),
    pytest.param(["verdict=pending", f"run={RUN}"], 1, "the question to GitHub did not finish (exit 1)", id="the_tool_failed"),
])
def test_without_a_verdict_the_whole_suite_runs(host: Host, lines: list[str], rc: int, why: str) -> None:
    host.says(*lines, rc=rc)
    proc = host.run()
    assert proc.returncode == 0, proc.stderr
    assert _full_suite_ran(proc) and f"tests: the whole suite runs on this host — {why}\n" in proc.stdout
    assert (host.sd / "ran").read_text(encoding="utf-8").split("\n")[:2] == ["RUN ruff", "RUN compileall"]
    assert f"TESTS_RAN=1 LINE=the whole suite passed here ({why})" in proc.stdout
    assert "379 modules" not in proc.stdout and "[deploy:skip" not in proc.stdout


@pytest.mark.parametrize("env", [{}, {"PHASE1_ONLY": "1", "PHASE1_REUSE_STAMP": "1"}], ids=["deploy", "inspection"])
def test_force_tests_does_not_even_ask(host: Host, env: dict[str, str]) -> None:
    proc = host.run(FORCE_TESTS="1", **env)
    assert _full_suite_ran(proc) and host.asked() == [] and "— FORCE_TESTS=1\n" in proc.stdout


@pytest.mark.parametrize(("origin", "repo"), [
    pytest.param("https://github.com/Egor051/vpnbot", "Egor051/vpnbot", id="https"),
    pytest.param("https://github.com/Egor051/vpnbot.git/", "Egor051/vpnbot", id="https_git_slash"),
    pytest.param("https://x-access-token:s3cret@github.com/Egor051/vpnbot.git", "Egor051/vpnbot", id="https_with_a_token"),
    pytest.param("git@github.com:Egor051/vpnbot.git", "Egor051/vpnbot", id="ssh_short"),
    pytest.param("ssh://git@github.com/Egor051/vpnbot.git", "Egor051/vpnbot", id="ssh_url"),
    pytest.param("/var/tmp/rollback-drill-origin.git", "", id="a_directory"),
    pytest.param("http://github.com/Egor051/vpnbot.git", "", id="plain_http"),
    pytest.param("https://github.com.example.net/Egor051/vpnbot.git", "", id="another_host"),
    pytest.param("https://example.net/github.com/Egor051/vpnbot", "", id="github_in_the_path"),
    pytest.param("https://evil.example/@github.com/Egor051/vpnbot", "", id="github_after_an_at"),
    pytest.param("https://github.com/Egor051", "", id="no_repository"),
    pytest.param("https://github.com/Egor051/vpnbot/tree/main", "", id="a_page"),
    pytest.param("https://github.com/Egor051/..", "", id="dots"),
    pytest.param("https://github.com/Egor051/vpnbot?x=1", "", id="a_query"),
])
def test_the_repository_is_origins_own_and_only_on_github(host: Host, origin: str, repo: str) -> None:
    _git(host.repo, "remote", "set-url", "origin", origin)
    proc = host.run()
    assert proc.returncode == 0, proc.stderr
    assert host.asked() == ([f"ASKED {repo} {host.sha}"] if repo else [])
    if not repo:
        assert _full_suite_ran(proc) and "origin is not a repository on github.com: CI has no verdict" in proc.stdout
    assert "s3cret" not in proc.stdout + proc.stderr


def test_a_checkout_of_an_older_release_runs_its_suite(host: Host) -> None:
    (host.repo / "deploy" / "ci-verdict.py").unlink()
    host.commit()
    proc = host.run()
    assert _full_suite_ran(proc) and host.asked() == [] and "(an older release)" in proc.stdout


def test_the_selftest_never_asks_github(host: Host) -> None:
    """Without an answer of its own a suite gets none — and there is no knob for another address."""
    proc = host.run(played=PLAYED.replace("ci_query()", "unused()"))
    assert _full_suite_ran(proc) and "DEPLOY_SELFTEST: GitHub is not asked" in proc.stdout
    text = DEPLOY_SH.read_text(encoding="utf-8")
    body = text[text.index("\nci_query() {"):]
    body = body[: body.index("\n}\n")]
    assert 'python3 -I "$WT/deploy/ci-verdict.py" "$1" "$2"' in body and "timeout -k 5" in body
    assert "api.github.com" not in text


# ── the stamp ────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("said", ["green", "audit"])
def test_the_stamp_of_a_green_inspection_saves_the_second_question(host: Host, said: str) -> None:
    host.says(f"verdict={said}", f"run={RUN}")
    assert host.run(GATE + "phase1_stamp_write\n", PHASE1_ONLY="1").returncode == 0
    stamp = (host.tmp / "state" / "phase1-ok").read_text(encoding="utf-8")
    assert ("\naudit=red\n" in stamp) == (said == "audit")
    host.says("verdict=none", "why=GitHub went away")   # between the inspection and the deploy
    proc = host.run()
    assert proc.returncode == 0, proc.stderr
    assert "[deploy:skip tests] Phase 1 stamp: commit " in proc.stdout and len(host.asked()) == 1
    assert "PYTEST" not in proc.stdout and "VENV" not in proc.stdout and "379 modules" not in proc.stdout
    assert ("[deploy:warn ci_audit] Dependency Audit is red for this commit\n" in proc.stdout) == (said == "audit")


def test_a_stamp_with_a_line_of_its_own_is_not_taken(host: Host) -> None:
    assert host.run(GATE + "phase1_stamp_write\n", PHASE1_ONLY="1").returncode == 0
    stamp = host.tmp / "state" / "phase1-ok"
    stamp.write_text(stamp.read_text(encoding="utf-8").replace("at=", "audit=green\nat="), encoding="utf-8")
    assert "is for another commit" in host.run().stdout and len(host.asked()) == 2


# ── one venv, two compositions ───────────────────────────────────────────────
VENV_TOOLS = r"""#!/bin/bash
case "$1 $2" in
  "-m venv") mkdir -p "$3/bin"; echo "venv" >> "$SD/pip"
     printf '#!/bin/bash\necho "pip ${*: -1}" | sed "s#/.*/##" >> "$SD/pip"\n' > "$3/bin/pip"
     printf '#!/bin/bash\nexit 0\n' > "$3/bin/python"; chmod +x "$3/bin/pip" "$3/bin/python"; exit 0 ;;
  "-m ensurepip") exit 0 ;;
esac
exec %s "$@"
"""
PINS, DEV = "pip constraints-hashed.txt", "pip constraints-dev-hashed.txt"


@pytest.mark.parametrize(("have", "need", "steps", "after"), [
    pytest.param(None, "runtime", ["venv", "pip pip", PINS], "runtime", id="nothing_for_the_smoke"),
    pytest.param(None, "full", ["venv", "pip pip", PINS, DEV], "full", id="nothing_for_the_suite"),
    pytest.param("{hash} runtime", "runtime", [], "runtime", id="runtime_serves_the_smoke"),
    pytest.param("{hash} full", "runtime", [], "full", id="full_serves_the_smoke"),
    pytest.param("{hash} full", "full", [], "full", id="full_serves_the_suite"),
    pytest.param("{hash} runtime", "full", [DEV], "full", id="runtime_is_completed_for_the_suite"),
    pytest.param("{hash}", "full", [], "", id="a_stamp_of_an_older_deploy_is_full"),
    pytest.param("{hash}", "runtime", [], "", id="and_serves_the_smoke"),
    pytest.param("0000 full", "runtime", ["venv", "pip pip", PINS], "runtime", id="other_pins_are_built_anew"),
    pytest.param("{hash} other", "full", ["venv", "pip pip", PINS, DEV], "full", id="an_unknown_word_is_built_anew"),
])
def test_the_test_venv_names_its_composition(host: Host, have: str | None, need: str, steps: list[str], after: str) -> None:
    tools = host.tmp / "tools"
    tools.mkdir()
    (tools / "python3").write_text(VENV_TOOLS % sys.executable, encoding="utf-8")
    (tools / "python3").chmod(0o755)
    venv = host.tmp / "test-venv"
    digest = host.run('WT="$PWD"; constraints_stamp "$WT"; WT=""\n', played="").stdout.strip().splitlines()[-1]
    if have is not None:
        (venv / "bin").mkdir(parents=True)
        for name in ("python", "pip"):
            (venv / "bin" / name).write_text('#!/bin/bash\necho "pip ${*: -1}" | sed "s#/.*/##" >> "$SD/pip"\n', encoding="utf-8")
            (venv / "bin" / name).chmod(0o755)
        (venv / ".constraints-stamp").write_text(have.format(hash=digest), encoding="utf-8")
    proc = host.run(f'WT="$PWD"; test_venv_ensure {need}; WT=""; echo "REASON=[$DEPLOY_FAIL_REASON]"\n', played="", path=tools, TEST_VENV=str(venv))
    assert proc.returncode == 0, proc.stderr
    done = host.sd / "pip"
    assert (done.read_text(encoding="utf-8").splitlines() if done.exists() else []) == steps
    assert (venv / ".constraints-stamp").read_text(encoding="utf-8") == f"{digest} {after}".strip()
    assert "REASON=[]" in proc.stdout


def test_a_venv_that_could_not_be_completed_is_not_taken_for_either(host: Host) -> None:
    """The dev set fails half-way: the next run builds, whatever it needs."""
    venv = host.tmp / "test-venv"
    (venv / "bin").mkdir(parents=True)
    digest = host.run('WT="$PWD"; constraints_stamp "$WT"; WT=""\n', played="").stdout.strip().splitlines()[-1]
    for name in ("python", "pip"):
        (venv / "bin" / name).write_text("#!/bin/bash\nexit 1\n", encoding="utf-8")
        (venv / "bin" / name).chmod(0o755)
    (venv / ".constraints-stamp").write_text(f"{digest} runtime", encoding="utf-8")
    proc = host.run('step tests; WT="$PWD"; trap - EXIT; test_venv_ensure full\n', played="", TEST_VENV=str(venv))
    assert proc.returncode != 0 and "reason=no_venv]" in proc.stdout + proc.stderr
    assert not (venv / ".constraints-stamp").exists()


# ── a relay ──────────────────────────────────────────────────────────────────
@pytest.fixture
def relay(host: Host) -> Host:
    """The helpers of the relay role as they are in the repository, and the real smoke."""
    text = DEPLOY_SH.read_text(encoding="utf-8")
    helpers = re.findall(r'^  "(scripts/[^|]+)\|[^|]+\|[^|]+\|relay[|"]', text, re.MULTILINE)
    assert "scripts/vpn-relay-apply" in helpers and "scripts/vpn-relay-agent" in helpers
    for name in helpers:
        (host.repo / name).write_bytes((ROOT / name).read_bytes())
    host.smoke((ROOT / "deploy" / "phase1-smoke.py").read_text(encoding="utf-8"))
    return host


def test_a_green_relay_builds_no_venv_and_asks_no_pypi(relay: Host) -> None:
    tools = relay.tmp / "tools"
    tools.mkdir()
    for name in ("pip", "pip3"):
        (tools / name).write_text('#!/bin/bash\necho "pip $*" >> "$SD/pip"\nexit 1\n', encoding="utf-8")
        (tools / name).chmod(0o755)
    (tools / "python3").write_text(VENV_TOOLS % "/usr/bin/python3", encoding="utf-8")
    (tools / "python3").chmod(0o755)
    played = PLAYED.replace('test_venv_ensure() { echo "VENV $1"; }\n', "")   # the real one, if anything calls it
    proc = relay.run(role="relay", played=played, path=tools, TEST_VENV=str(relay.tmp / "no-venv"))
    assert proc.returncode == 0, proc.stderr
    assert re.search(r"smoke: OK in \d+ s — \d+ helpers load in ", proc.stdout), proc.stdout
    assert "TESTS_RAN=1" in proc.stdout
    assert not (relay.sd / "pip").exists() and not (relay.tmp / "no-venv").exists()


@pytest.mark.parametrize(("name", "source", "shown"), [
    pytest.param("vpn-relay-apply", "#!/usr/bin/env bash\nif true; then\n", "bash does not parse scripts/vpn-relay-apply", id="bash"),
    pytest.param("vpn-relay-agent", "#!/usr/bin/python3 -I\ndef f(:\n", "1 of", id="python"),
])
def test_a_relay_helper_that_does_not_parse_stops_the_deploy(relay: Host, name: str, source: str, shown: str) -> None:
    (relay.repo / "scripts" / name).write_text(source, encoding="utf-8")
    relay.commit()
    proc = relay.run(role="relay")
    assert proc.returncode != 0 and "[deploy:result failed step=checks reason=checks]" in proc.stdout + proc.stderr
    (stop,) = _stops(proc.stdout)
    assert stop["code"] == "smoke" and shown in stop["text"] and name in stop["text"]


# ── what the owner reads ─────────────────────────────────────────────────────
def _failure(host: Host, *lines: str) -> dict[str, Any]:
    """The real output of deploy.sh, read by the classifier that a relay and the wizard carry."""
    host.says(*lines)
    proc = host.run()
    agent = _load(AGENT, "vpn_relay_agent_ci")
    verdict: dict[str, Any] = agent.deploy_verdict(proc.stdout + proc.stderr, proc.returncode)
    return verdict


def test_the_bot_says_that_ci_still_runs(host: Host) -> None:
    raw = _failure(host, "verdict=pending", f"run={RUN}")
    assert (raw["reason"], raw["step"]) == ("ci_pending", "tests")
    text = deploy_failure_text(deploy_failure_from(raw))
    assert t("stop_ci_pending") in text and t("stop_ci_pending_note") in text and f'<a href="{URL}">' in text
    assert "ничего не изменено" in text.lower()


def test_the_bot_names_the_failed_jobs(host: Host) -> None:
    raw = _failure(host, "verdict=failed", f"run={RUN}", "job=Tests <3.12>", "job=Setup end-to-end")
    text = deploy_failure_text(deploy_failure_from(raw))
    assert "Tests &lt;3.12&gt;, Setup end-to-end" in text and f'<a href="{URL}">' in text and t("stop_ci_failed") in text


def _old_agent(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """The agent of a relay not updated since before this block: it does not know the new codes."""
    agent = _load(AGENT, "vpn_relay_agent_before_ci")
    old = tuple(r for r in agent.DEPLOY_REASONS if r not in {"ci_pending", "ci_failed", "db_migration"})
    assert len(agent.DEPLOY_REASONS) - len(old) == 3
    monkeypatch.setattr(agent, "DEPLOY_REASONS", old)
    return agent


@pytest.mark.parametrize("stops", [True, False], ids=["agent_21_and_newer", "older_without_stops"])
@pytest.mark.parametrize(("lines", "reason", "key"), [
    pytest.param(["verdict=pending"], "ci_pending", "deploy_reason_ci_pending", id="pending"),
    pytest.param(["verdict=failed", "job=Tests Python 3.12"], "ci_failed", "deploy_reason_ci_failed", id="failed"),
])
def test_an_agent_older_than_the_codes_still_reads_well(host: Host, monkeypatch: pytest.MonkeyPatch, lines: list[str],
                                                       reason: str, key: str, stops: bool) -> None:
    host.says(*lines, f"run={RUN}")
    proc = host.run()
    raw = _old_agent(monkeypatch).deploy_verdict(proc.stdout + proc.stderr, proc.returncode)
    assert raw["reason"] == "failed", "the old classifier does not know the code"
    if not stops:
        raw["stops"] = []
    failure = deploy_failure_from(raw)
    assert (failure.reason, failure.step) == (reason, "tests")
    for language in ("ru", "en"):
        with use_locale(language):
            text = deploy_failure_text(failure)
            assert t(f"stop_{reason}" if stops else key) in text
            assert t("deploy_reason_failed") not in text and t("deploy_fail_step_unknown") not in text


def test_an_old_bots_view_of_a_new_code_is_still_its_text() -> None:
    """The other way round: a code this bot does not know is «other» with deploy.sh's own words."""
    (stop,) = stops_from([{"code": "ci_from_the_future", "text": "CI wants something else"}])
    assert stop.code == "other" and stop.text == "CI wants something else"


def _stopped_run(*stops: dict[str, Any]) -> tuple[Any, Any]:
    from test_settings_params import _run

    lines = [{"event": "launched", "phase": "plan"},
             {"event": "plan", "text": "CHECK stopped", "reason": "ci_pending", "fail_step": "tests", "stops": list(stops)},
             {"event": "finished", "outcome": "failed", "phase": "plan"}]
    run = _run(id=7, mode="update", params={"accept": "", "force": "0"}, state="failed", active=False, finished_at="2026-12-20T10:00:00+00:00")
    return run, parse_status("\n".join(json.dumps(line) for line in lines))


@pytest.mark.parametrize("code", sorted(VERSION_CODES))
def test_the_wizards_screen_offers_to_look_again(code: str) -> None:
    run, snap = _stopped_run({"code": code, "file": URL if code in CI_CODES else "", "hash": "a" * 16, "text": "x", "repo": ["Tests"] if code == "ci_failed" else []})
    text = final_text(run, snap)
    assert t(f"stop_{code}") in text and t(f"stop_{code}_note") in text
    assert t("drift_hint_none") not in text and "Что разошлось:" not in text, "nothing on the server differs"
    assert (f'<a href="{URL}">' in text) == (code in CI_CODES)
    data = [button.callback_data for row in final_keyboard(run, snap=snap).inline_keyboard for button in row]
    assert data[0] == "wiz:start:update" and "drf:keep:7" not in data


def test_a_difference_beside_ci_keeps_its_own_hint() -> None:
    unreadable = {"code": "config_unreadable", "file": "/x.json", "hash": "f" * 16, "text": "bad JSON"}
    run, snap = _stopped_run({"code": "ci_pending", "file": URL, "hash": "a" * 16, "text": "x"}, unreadable)
    assert t("drift_hint_none") in stopped_text(run, snap)


def test_a_link_that_is_not_ci_s_run_is_not_shown() -> None:
    (stop,) = stops_from([{"code": "ci_failed", "file": "https://evil.example/actions/runs/1", "text": "x"}])
    assert stop.run_url == ""
    (other,) = stops_from([{"code": "unit_drift", "file": URL, "text": "x"}])
    assert other.run_url == ""


@pytest.mark.parametrize(("rollback", "verb"), [(False, "up"), (True, "rb")])
async def test_a_relays_pending_ci_has_a_button_to_repeat(monkeypatch: pytest.MonkeyPatch, rollback: bool, verb: str) -> None:
    from bot.handlers import admin_relays

    monkeypatch.setattr(admin_relays, "_close_failed", lambda *_: True)

    async def notice(code: str) -> tuple[str, list[str]]:
        failure = deploy_failure_from({"reason": code, "step": "tests", "log": "/root/deploy-1.log",
                                       "stops": [{"code": code, "file": URL, "hash": "a" * 16, "text": "x"}]})
        text, _, rows = await admin_relays._failed_notice(
            SimpleNamespace(), None, None, SimpleNamespace(id=3), SimpleNamespace(failure=failure), rollback=rollback)  # type: ignore[arg-type]
        return text, [str(button.callback_data) for row in rows for button in row]

    text, data = await notice("ci_pending")
    assert data[0] == f"admin:relay:3:ag:{verb}" and t("stops_relay_note") not in text
    text, data = await notice("ci_failed")
    assert len(data) == 1 and t("stops_relay_note") not in text, "nothing to repeat: only the log"
