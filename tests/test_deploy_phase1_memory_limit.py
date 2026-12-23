"""deploy.sh Phase 1: pytest in a cgroup of its own, with a memory limit (phase1_limited).

2026-12-04: one test's 80 MB node id grew pytest to 2160 MB on the 961 MiB host; the
kernel's GLOBAL OOM killer had to pick a victim (it could have been the bot or xray),
systemd's OOMPolicy=stop then stopped all of vpn-bot-deploy.service, deploy.sh never
printed its result line, and the bot showed «Шаг деплоя: неизвестен». Now:

* every pytest of Phase 1 (the collection that counts the tests, the full run, the one
  re-run) runs in a transient scope with MemoryMax / MemorySwapMax and OOMPolicy=continue,
  bound to the deploy's own unit, at oom_score_adj 1000;
* a run whose scope saw an OOM kill (memory.events oom_kill > 0 — never exit 137 alone)
  stops with reason=tests_oom: no re-run, the test that was running (N of M, its node
  id), the limit and the peak; the bot reads all of it;
* no systemd-run / cgroup v2 / memory controller / swap accounting, or a scope that does
  not start: the tests run as before, without the limit, and ``[deploy:warn
  tests_unlimited]`` says why — never a failed deploy over it.

Driven through the DEPLOY_SELFTEST=1 seam on a tiny REAL pytest project, with
``systemd-run`` and ``systemctl`` stubbed: the stub plays systemd — it makes the scope's
cgroup directory under a fake cgroup v2 root (memory.max, memory.swap.max,
memory.events, memory.peak), points the fake /proc/self/cgroup at it and execs the
command. A «hog» test plays the kernel: it bumps oom_kill in its own scope and SIGKILLs
pytest. The real kernel and systemd run in CI: tests/e2e/run_phase1_oom_e2e.sh.
"""

from __future__ import annotations

import os
import subprocess
import sys
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from types import ModuleType

import pytest

from bot.deploy_views import deploy_failure_text, deploy_warnings_text
from i18n import t
from services.deploy_result import DeployFailure, deploy_failure_from, deploy_warnings_from
from utils.formatting import code

ROOT = Path(__file__).resolve().parents[1]
DEPLOY_SH = ROOT / "scripts" / "deploy.sh"
AGENT = ROOT / "scripts" / "vpn-relay-agent"

pytestmark = pytest.mark.timeout(120)

OWN_UNIT_CGROUP = "0::/system.slice/vpn-bot-deploy.service\n"
PROPS = "-p MemoryMax=640M -p MemorySwapMax=512M -p OOMPolicy=continue"
PROBE_OUT = "memory.max=671088640 memory.swap.max=536870912"

# systemd-run, played: the scope's cgroup directory with its memory files, /proc/self/cgroup
# pointed at it, then the command. Flags in $SD: systemd-run-fails (every scope), run-fails
# (every scope but the probe), no-swap-max (swap accounting off), no-peak (an old kernel).
SYSTEMD_RUN = r"""#!/bin/bash
line="systemd-run $*"
printf '%s\n' "${line//$'\n'/ }" >> "$SELFTEST_CALLS"
unit=""
while (($#)); do
  case "$1" in
    --) shift; break ;;
    --unit=*) unit="${1#--unit=}" ;;
  esac
  shift
done
if [[ -e "$SD/systemd-run-fails" ]] || { [[ -e "$SD/run-fails" ]] && [[ "$unit" != *-probe-* ]]; }; then
  echo "Failed to start transient scope unit: Unit ${unit}.scope was already loaded or has a fragment file." >&2
  exit 1
fi
cg="/system.slice/${unit}.scope"
d="${SELFTEST_CG_ROOT}${cg}"
mkdir -p "$d"
echo 671088640 > "$d/memory.max"
[[ -e "$SD/no-swap-max" ]] || echo 536870912 > "$d/memory.swap.max"
printf 'low 0\nhigh 0\nmax 0\noom 0\noom_kill 0\noom_group_kill 0\n' > "$d/memory.events"
[[ -e "$SD/no-peak" ]] || echo 1207959552 > "$d/memory.peak"
printf '0::%s\n' "$cg" > "$SELFTEST_PROC"
exec "$@"
"""
SYSTEMCTL = """#!/bin/bash
printf '%s\\n' "systemctl $*" >> "$SELFTEST_CALLS"
exit 0
"""

# The tiny project's helpers: log each test, read the own oom_score_adj, play the kernel.
HELPERS = '''
import os, signal

def ran(name):
    with open(os.environ["PHASE1_SELFTEST_LOG"], "a", encoding="utf-8") as fh:
        fh.write(name + "\\n")

def note_oom_score_adj():
    with open("/proc/self/oom_score_adj", encoding="utf-8") as src:
        value = src.read().strip()
    with open(os.environ["PHASE1_SELFTEST_ADJ"], "a", encoding="utf-8") as fh:
        fh.write(value + "\\n")

def oom(kill=True):
    """The kernel's memcg OOM killer, played: oom_kill in this scope, then SIGKILL."""
    with open(os.environ["SELFTEST_PROC"], encoding="utf-8") as fh:
        cg = fh.read().split("::", 1)[1].strip()
    with open(os.environ["SELFTEST_CG_ROOT"] + cg + "/memory.events", "w", encoding="utf-8") as fh:
        fh.write("oom 1\\noom_kill 1\\noom_group_kill 0\\n")
    if kill:
        os.kill(os.getpid(), signal.SIGKILL)
'''
GREEN = HELPERS + '''
def test_a():
    ran("test_a")
    note_oom_score_adj()

def test_b():
    ran("test_b")
'''
HOG = HELPERS + '''
def test_a():
    ran("test_a")

def test_hog():
    ran("test_hog")
    oom()

def test_c():
    ran("test_c")
'''
# The OOM killer took a subprocess of the test, not pytest: pytest's exit 1, one failure.
HOG_CHILD = HELPERS + '''
def test_a():
    ran("test_a")

def test_hog_child():
    ran("test_hog_child")
    oom(kill=False)
    assert False, "its subprocess was OOM-killed"
'''
KILLED_NO_OOM = HELPERS + '''
import os, signal

def test_a():
    ran("test_a")

def test_killed():
    ran("test_killed")
    os.kill(os.getpid(), signal.SIGKILL)
'''
BROKEN = HELPERS + '''
def test_a():
    ran("test_a")

def test_broken():
    ran("test_broken")
    assert False
'''
LONG_ID = "x" * 300
HOG_LONG = HELPERS + f'''
import pytest

@pytest.mark.parametrize("case", [pytest.param(1, id="{LONG_ID}")])
def test_hog(case):
    ran("test_hog")
    oom()
'''
HOG_AT_COLLECTION = HELPERS + '''
oom()

def test_never():
    ran("test_never")
'''


class Box:
    """A tiny pytest project, a fake cgroup v2 root and /proc/self/cgroup, stubs on PATH."""

    def __init__(self, tmp: Path, body: str) -> None:
        self.tmp = tmp
        self.wt = tmp / "wt"
        (self.wt / "tests").mkdir(parents=True)
        (self.wt / "tests" / "test_m.py").write_text(body, encoding="utf-8")
        (self.wt / "pytest.ini").write_text("[pytest]\ntestpaths = tests\n", encoding="utf-8")
        self.venv = tmp / "test-venv"
        (self.venv / "bin").mkdir(parents=True)
        python = self.venv / "bin" / "python"
        python.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n', encoding="utf-8")
        python.chmod(0o755)
        self.bin = tmp / "bin"
        self.bin.mkdir()
        for name, text in (("systemd-run", SYSTEMD_RUN), ("systemctl", SYSTEMCTL)):
            (self.bin / name).write_text(text, encoding="utf-8")
            (self.bin / name).chmod(0o755)
        self.sd = tmp / "sd"
        self.sd.mkdir()
        self.cg_root = tmp / "cgroup"
        self.cg_root.mkdir()
        (self.cg_root / "cgroup.controllers").write_text("cpuset cpu io memory hugetlb pids rdma misc\n",
                                                          encoding="utf-8")
        self.proc = tmp / "proc-self-cgroup"
        self.proc.write_text(OWN_UNIT_CGROUP, encoding="utf-8")
        self.calls = tmp / "calls.log"
        self.calls.write_text("", encoding="utf-8")
        self.path = f"{self.bin}:{os.environ['PATH']}"

    def flag(self, name: str) -> None:
        (self.sd / name).touch()

    def gate(self, **env: str) -> subprocess.CompletedProcess[str]:
        driver = self.tmp / "driver.sh"
        driver.write_text(
            "set -euo pipefail\nexport DEPLOY_SELFTEST=1\n"
            f'source "{DEPLOY_SH}"\nVENV=/nonexistent; VENV_PREV=/nonexistent; STAGE=""\n'
            f'WT="{self.wt}"; TEST_VENV="{self.venv}"; DEPLOY_TARGET_LABEL="tag v9.9.9"\n'
            "step tests\nDEPLOY_FAIL_REASON=tests\n"
            # run_checkout_tests' own lines, after the venv and the static checks
            'phase1_collect_total\ntotal="$PHASE1_TOTAL"\n'
            '[[ -z "$total" ]] || printf \'[deploy:tests total=%s]\\n\' "$total"\n'
            'phase1_pytest "$total"\n'
            'echo "REPORT: $(phase1_mem_report_line)"\nWT=""\ndeploy_result_ok\n',
            encoding="utf-8",
        )
        run_env = {
            **os.environ,
            "PATH": self.path,
            "PHASE1_SELFTEST_LOG": str(self.tmp / "runs.log"),
            "PHASE1_SELFTEST_ADJ": str(self.tmp / "adj.log"),
            "SELFTEST_CALLS": str(self.calls),
            "SELFTEST_CG_ROOT": str(self.cg_root),
            "SELFTEST_PROC": str(self.proc),
            "SD": str(self.sd),
            "PHASE1_CGROUP_ROOT": str(self.cg_root),
            "PHASE1_PROC_CGROUP": str(self.proc),
            **env,
        }
        return subprocess.run(["bash", str(driver)], cwd=str(self.tmp), env=run_env, capture_output=True, text=True,
                              check=False)

    def runs(self) -> list[str]:
        log = self.tmp / "runs.log"
        return log.read_text(encoding="utf-8").split() if log.exists() else []

    def adj(self) -> list[str]:
        log = self.tmp / "adj.log"
        return log.read_text(encoding="utf-8").split() if log.exists() else []

    def scopes(self) -> list[str]:
        return [c for c in self.calls.read_text(encoding="utf-8").splitlines() if c.startswith("systemd-run ")]

    def stops(self) -> list[str]:
        return [c for c in self.calls.read_text(encoding="utf-8").splitlines() if c.startswith("systemctl ")]


def _load_agent() -> ModuleType:
    loader = SourceFileLoader("vpn_relay_agent_memory_limit", str(AGENT))
    spec = spec_from_loader(loader.name, loader)
    assert spec is not None
    module = module_from_spec(spec)
    loader.exec_module(module)
    return module


agent = _load_agent()


def _failure(proc: subprocess.CompletedProcess[str]) -> DeployFailure:
    """What the bot gets of this run: the DEPLOY VERDICT of its output, as the agent and the
    setup wizard hand it over."""
    verdict = agent.deploy_verdict(proc.stdout + proc.stderr, proc.returncode)
    return deploy_failure_from(verdict)


# --------------------------------------------------------------------------- #
# 1. The scope: every pytest of Phase 1, with the limit
# --------------------------------------------------------------------------- #
def test_every_pytest_runs_in_a_scope_with_the_limit(tmp_path: Path) -> None:
    box = Box(tmp_path, GREEN)
    proc = box.gate()
    assert proc.returncode == 0, proc.stdout + proc.stderr
    scopes = box.scopes()
    assert len(scopes) == 3, "the probe, the collection that counts the tests, the full run"
    probe, collect, run = scopes
    assert probe.startswith("systemd-run --scope --quiet --collect --unit=vpn-bot-deploy-tests-probe-")
    for call in (collect, run):
        assert call.startswith("systemd-run --scope --quiet --collect --unit=vpn-bot-deploy-tests-")
        assert "-probe-" not in call
    for call in scopes:
        assert f" {PROPS} -p BindsTo=vpn-bot-deploy.service -- bash -c " in call, call
    assert "--collect-only -q -p no:cacheprovider" in collect
    assert run.endswith("/bin/python -m pytest -q -p no:cacheprovider -p vpnbot_phase1_failed"), (
        "the full run: no arguments"
    )
    units = [c.split("--unit=", 1)[1].split(" ", 1)[0] for c in (collect, run)]
    assert box.stops() == [f"systemctl stop {u}.scope" for u in units], "what a killed test left goes with its scope"
    assert (
        "[deploy] tests: pytest runs in a scope of its own — MemoryMax=640M MemorySwapMax=512M OOMPolicy=continue "
        f"BindsTo=vpn-bot-deploy.service, oom_score_adj 1000 (probe: {PROBE_OUT})"
    ) in proc.stdout
    assert "[deploy:tests total=2]" in proc.stdout
    assert "REPORT: tests memory      : limited — MemoryMax=640M MemorySwapMax=512M, a scope of its own" in proc.stdout
    assert "tests_unlimited" not in proc.stdout + proc.stderr
    assert box.runs() == ["test_a", "test_b"]
    assert box.adj() == ["1000"], "pytest goes first to the OOM killer"
    assert proc.stdout.rstrip().endswith("[deploy:result ok]")


def test_outside_a_service_the_scope_is_bound_to_nothing(tmp_path: Path) -> None:
    """deploy.sh by hand from an ssh session: no unit of its own to bind the scope to."""
    box = Box(tmp_path, GREEN)
    box.proc.write_text("0::/user.slice/user-0.slice/session-7.scope\n", encoding="utf-8")
    proc = box.gate()
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert all(f" {PROPS} -- bash -c " in call for call in box.scopes())
    assert "BindsTo" not in proc.stdout


def test_the_knobs_set_the_limit(tmp_path: Path) -> None:
    box = Box(tmp_path, GREEN)
    proc = box.gate(PHASE1_TEST_MEMORY_MAX="700M", PHASE1_TEST_SWAP_MAX="0")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert all(" -p MemoryMax=700M -p MemorySwapMax=0 -p OOMPolicy=continue " in c for c in box.scopes())


@pytest.mark.parametrize(("knob", "value", "default"), [
    pytest.param("PHASE1_TEST_MEMORY_MAX", "lots", "640M", id="memory-not-a-size"),
    pytest.param("PHASE1_TEST_MEMORY_MAX", "0", "640M", id="memory-zero"),
    pytest.param("PHASE1_TEST_SWAP_MAX", "512 M", "512M", id="swap-with-a-space"),
])
def test_a_knob_that_is_no_size_falls_back_to_its_default(tmp_path: Path, knob: str, value: str, default: str) -> None:
    box = Box(tmp_path, GREEN)
    proc = box.gate(**{knob: value})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert f"{knob}='{value}' is not a size (bytes, or with K/M/G/T) — using the default {default}" in proc.stderr
    assert all(f" {PROPS} " in c for c in box.scopes())


# --------------------------------------------------------------------------- #
# 2. The fallback: no limit, said loudly, never a failed deploy
# --------------------------------------------------------------------------- #
def _no_systemd_run(box: Box) -> None:
    """A PATH with every program of this host but systemd-run."""
    farm = box.tmp / "path-without-systemd-run"
    farm.mkdir()
    for directory in ("/usr/local/sbin", "/usr/local/bin", "/usr/sbin", "/usr/bin", "/sbin", "/bin"):
        if not os.path.isdir(directory):
            continue
        for entry in os.scandir(directory):
            # The first directory wins, as in a PATH lookup. lexists, not exists: a
            # dangling link (a runner's /usr/bin has some) is still a name taken.
            if entry.name != "systemd-run" and not os.path.lexists(farm / entry.name):
                (farm / entry.name).symlink_to(entry.path)
    (box.bin / "systemd-run").unlink()
    box.path = f"{box.bin}:{farm}"


@pytest.mark.parametrize(("setup", "why"), [
    pytest.param(_no_systemd_run, "systemd-run is not installed", id="no-systemd-run"),
    pytest.param(lambda box: (box.cg_root / "cgroup.controllers").unlink(),
                 "no cgroup v2 at {root} (no cgroup.controllers)", id="no-cgroup-v2"),
    pytest.param(lambda box: (box.cg_root / "cgroup.controllers").write_text("cpu io pids\n", encoding="utf-8"),
                 "the cgroup v2 memory controller is not available (cgroup.controllers: cpu io pids)",
                 id="no-memory-controller"),
    pytest.param(lambda box: box.flag("no-swap-max"),
                 "the test scope has no memory limit: no memory.swap.max in {root}/system.slice/"
                 "vpn-bot-deploy-tests-probe-", id="no-swap-accounting"),
    pytest.param(lambda box: box.flag("systemd-run-fails"),
                 "a test scope does not start: Failed to start transient scope unit: Unit "
                 "vpn-bot-deploy-tests-probe-", id="scope-refused"),
])
def test_without_a_usable_cgroup_the_tests_run_unlimited_and_say_why(tmp_path: Path, setup: object, why: str) -> None:
    box = Box(tmp_path, GREEN)
    setup(box)  # type: ignore[operator]
    proc = box.gate()
    why = why.format(root=box.cg_root)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert f"[deploy][WARN] tests: running WITHOUT a memory limit — {why}" in proc.stderr
    assert "pytest still goes first to the OOM killer (oom_score_adj 1000)" in proc.stderr
    markers = [ln for ln in proc.stdout.splitlines() if ln.startswith("[deploy:warn tests_unlimited] ")]
    assert len(markers) == 1 and why in markers[0], "once per deploy, for the bot"
    assert f"REPORT: tests memory      : NOT limited — {why}" in proc.stdout
    assert len(box.scopes()) <= 1, "at most the probe: the tests themselves run as before"
    assert box.runs() == ["test_a", "test_b"]
    assert box.adj() == ["1000"], "first to the OOM killer, with the limit or without"
    assert proc.stdout.rstrip().endswith("[deploy:result ok]")
    warnings = deploy_warnings_from(agent.deploy_verdict(proc.stdout, 0)["warnings"])
    assert [w.code for w in warnings] == ["tests_unlimited"]
    assert deploy_warnings_text(warnings).startswith("⚠️ " + t("deploy_warn_tests_unlimited"))


# --------------------------------------------------------------------------- #
# 3. Over the limit: tests_oom, no re-run, the test that was running
# --------------------------------------------------------------------------- #
def test_a_test_over_the_limit_stops_phase1_with_tests_oom_and_no_rerun(tmp_path: Path) -> None:
    box = Box(tmp_path, HOG)
    proc = box.gate()
    assert proc.returncode == 1
    assert box.runs() == ["test_a", "test_hog"], "killed at the hog; no re-run of anything"
    assert "running ONLY them" not in proc.stderr and "flaky:" not in proc.stderr
    assert "[deploy:warn flaky_tests]" not in proc.stdout
    assert (
        "[deploy][FAIL] Phase 1 gate: the test that was running (test 2 of 3): tests/test_m.py::test_hog"
    ) in proc.stderr
    assert (
        "[deploy][FAIL] Phase 1 gate: pytest went over its memory limit on tag v9.9.9 at test 2 of 3 — "
        "MemoryMax=640M MemorySwapMax=512M, peak 1152 MiB; killed in its own cgroup (production untouched), "
        "no re-run: not a flaky test. Phase 1 stopped, nothing was changed"
    ) in proc.stderr
    assert proc.stderr.rstrip().endswith("[deploy:result failed step=tests reason=tests_oom]")
    assert len(box.scopes()) == 3 and len(box.stops()) == 2

    failure = _failure(proc)
    assert (failure.reason, failure.step) == ("tests_oom", "tests")
    stop = failure.memory_stop
    assert stop is not None
    assert (stop.test_no, stop.total, stop.nodeid) == (2, 3, "tests/test_m.py::test_hog")
    assert (stop.memory_max, stop.swap_max, stop.peak_mib, stop.collecting) == ("640M", "512M", 1152, False)
    text = deploy_failure_text(failure)
    assert t("deploy_reason_tests_oom") in text
    assert t("deploy_tests_oom_at", n=2, total="3", nodeid=code("tests/test_m.py::test_hog")) in text
    assert t("deploy_tests_oom_limit", memory_max=code("640M"), swap_max=code("512M"), peak=t("deploy_tests_oom_peak_mib", n=1152)) in text


def test_the_russian_message_names_the_test_n_of_m(tmp_path: Path) -> None:
    from i18n import _CATALOGS

    ru = _CATALOGS["ru"]
    assert ru["deploy_tests_oom_at"].format(n=2, total=3, nodeid="tests/test_m.py::test_hog") == (
        "Тесты: превышен лимит памяти на тесте 2 из 3: tests/test_m.py::test_hog"
    )
    assert ru["deploy_reason_oom_killed"].startswith("деплой убит нехваткой памяти (OOM)")


def test_an_oom_kill_of_a_tests_subprocess_is_tests_oom_too(tmp_path: Path) -> None:
    """pytest itself survived (exit 1, one failure) but its scope saw the OOM killer: no
    re-run of a test that eats the host's memory."""
    box = Box(tmp_path, HOG_CHILD)
    proc = box.gate()
    assert proc.returncode == 1
    assert box.runs() == ["test_a", "test_hog_child"]
    assert "the test that was running (test 2 of 2): tests/test_m.py::test_hog_child" in proc.stderr
    assert "[deploy:result failed step=tests reason=tests_oom]" in proc.stderr


def test_a_node_id_is_cut_at_200_characters(tmp_path: Path) -> None:
    box = Box(tmp_path, HOG_LONG)
    proc = box.gate()
    assert proc.returncode == 1
    line = next(ln for ln in proc.stderr.splitlines() if "the test that was running" in ln)
    nodeid = line.split("): ", 1)[1]
    assert len(nodeid) == 200 and nodeid == f"tests/test_m.py::test_hog[{LONG_ID}"[:200]
    assert len(line) <= 300, "the whole line fits the 300 characters a line keeps in the bot's excerpt"
    stop = _failure(proc).memory_stop
    assert stop is not None and stop.nodeid == nodeid


def test_an_old_kernel_without_memory_peak_says_so(tmp_path: Path) -> None:
    box = Box(tmp_path, HOG)
    box.flag("no-peak")
    proc = box.gate()
    assert "MemorySwapMax=512M, peak unknown (no memory.peak); killed in its own cgroup" in proc.stderr
    stop = _failure(proc).memory_stop
    assert stop is not None and stop.peak_mib is None
    assert t("deploy_tests_oom_peak_unknown") in deploy_failure_text(_failure(proc))


def test_over_the_limit_while_collecting(tmp_path: Path) -> None:
    """The collection that counts the tests is limited too (the 80 MB node id was built
    there): it stops at once, before the full run."""
    box = Box(tmp_path, HOG_AT_COLLECTION)
    proc = box.gate()
    assert proc.returncode == 1
    assert (
        "Phase 1 gate: pytest went over its memory limit on tag v9.9.9 while collecting the tests — MemoryMax=640M"
    ) in proc.stderr
    assert "the test that was running" not in proc.stderr
    assert len(box.scopes()) == 2, "the probe and the collection: no full run"
    assert "[deploy:result failed step=tests reason=tests_oom]" in proc.stderr
    failure = _failure(proc)
    assert failure.memory_stop is not None and failure.memory_stop.collecting
    assert t("deploy_tests_oom_collecting") in deploy_failure_text(failure)


# --------------------------------------------------------------------------- #
# 4. Everything else is what it was
# --------------------------------------------------------------------------- #
def test_an_ordinary_failure_is_still_tests_and_rerun_in_a_scope(tmp_path: Path) -> None:
    box = Box(tmp_path, BROKEN)
    proc = box.gate()
    assert proc.returncode == 1
    assert box.runs() == ["test_a", "test_broken", "test_broken"], "the full run, then the one re-run"
    assert "failed again when re-run alone" in proc.stderr
    assert "[deploy:result failed step=tests reason=tests]" in proc.stderr
    scopes = box.scopes()
    assert len(scopes) == 4 and scopes[-1].endswith("-p vpnbot_phase1_failed -- tests/test_m.py::test_broken"), (
        "the re-run is limited too"
    )
    assert _failure(proc).memory_stop is None


@pytest.mark.parametrize("limited", [True, False], ids=["scope", "unlimited"])
def test_a_kill_that_is_no_oom_is_not_read_as_one(tmp_path: Path, limited: bool) -> None:
    """Exit 137 alone says nothing of memory (a SIGKILL from anyone): reason=tests, as before."""
    box = Box(tmp_path, KILLED_NO_OOM)
    if not limited:
        (box.cg_root / "cgroup.controllers").unlink()
    proc = box.gate()
    assert proc.returncode == 1
    assert "exit 137: not a test failure that can be re-run" in proc.stderr
    assert "went over its memory limit" not in proc.stderr and "the test that was running" not in proc.stderr
    assert "[deploy:result failed step=tests reason=tests]" in proc.stderr


def test_a_scope_that_does_not_start_for_the_run_stops_the_gate(tmp_path: Path) -> None:
    """The probe started, the run's scope did not: never a run without the limit
    unannounced, never a pass — systemd-run's own error is above."""
    box = Box(tmp_path, GREEN)
    box.flag("run-fails")
    proc = box.gate()
    assert proc.returncode == 1
    assert "Failed to start transient scope unit" in proc.stderr
    assert "Phase 1 gate: the test scope did not start on tag v9.9.9 (systemd-run exit 1, above)" in proc.stderr
    assert "[deploy:result failed step=tests reason=tests]" in proc.stderr
    assert box.runs() == []


# --------------------------------------------------------------------------- #
# 5. The bot, when systemd killed the deploy unit itself (no result line)
# --------------------------------------------------------------------------- #
def test_a_deploy_killed_for_memory_says_oom_instead_of_step_unknown() -> None:
    failure = deploy_failure_from({"reason": "oom_killed", "excerpt": [
        "vpn-bot-deploy.service: Failed with result 'oom-kill'."]})
    text = deploy_failure_text(failure)
    assert t("deploy_reason_oom_killed") in text
    assert t("deploy_fail_step_oom_killed") in text
    assert t("deploy_fail_step_unknown") not in text


def test_a_deploy_killed_for_memory_keeps_the_step_it_was_in() -> None:
    failure = deploy_failure_from({"reason": "oom_killed", "step": "tests"})
    text = deploy_failure_text(failure)
    assert t("deploy_fail_step", step=t("deploy_step_tests")) in text
    assert t("deploy_fail_step_oom_killed") not in text


def test_an_older_caller_s_text_reads_as_oom_killed() -> None:
    """A caller that forwards only systemd's words (no reason field)."""
    failure = deploy_failure_from(None, message="vpn-bot-deploy.service: Failed with result 'oom-kill'.")
    assert failure.reason == "oom_killed"


@pytest.mark.parametrize(("show", "journal", "expected"), [
    pytest.param("LoadState=loaded\nResult=oom-kill\n", "",
                 ["systemctl show vpn-bot-deploy.service: Result=oom-kill"], id="loaded"),
    pytest.param("LoadState=not-found\nResult=success\n",
                 "Started vpn-bot-deploy.service.\nvpn-bot-deploy.service: Failed with result 'oom-kill'.\n",
                 ["vpn-bot-deploy.service: Failed with result 'oom-kill'."], id="collected"),
    pytest.param("LoadState=loaded\nResult=exit-code\n", "vpn-bot-deploy.service: Failed with result 'exit-code'.\n",
                 [], id="no-oom"),
    pytest.param("", "", [], id="systemd-says-nothing"),
])
def test_dv_unit_oom_reads_systemd(show: str, journal: str, expected: list[str]) -> None:
    assert agent.dv_unit_oom(show, journal) == expected
