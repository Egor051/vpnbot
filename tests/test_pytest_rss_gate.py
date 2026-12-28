"""scripts/pytest_rss_gate.py — the peak-RSS gate of deploy.sh Phase 1's pytest (CLAUDE.md).

Phase 1 runs the whole suite in ONE process, as root, on the 1 vCPU / ~1 GB production
host. A test that builds 20 MiB into a parametrize argument took that process to 2160 MB
and the kernel's global OOM killer to the host. CI's phase1-rss job therefore runs the
suite under this gate (`make test-rss`) before every release and whenever what the peak
depends on changes (scripts/ci_plan.py); it fails when the peak RSS is over
PYTEST_RSS_BUDGET_MB — kept in ONE place, the Makefile.

Pinned here:

1. The gate measures: a child that touches 16 MiB more peaks >= 10 MiB higher, and a
   budget between the two peaks lets one through and stops the other.
2. Exit codes: the command's own within budget; over it, the command's own unless that
   is 0, then 1; a child killed by a signal is 128 + N, as a shell says.
3. One place: CI runs `make test-rss`, whose recipe is deploy.sh Phase 1's command.

The children here are tiny interpreters; nothing large is ever held by this process.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
GATE = ROOT / "scripts" / "pytest_rss_gate.py"
MAKEFILE = ROOT / "Makefile"
CI = ROOT / ".github" / "workflows" / "ci.yml"
PEAK_RE = re.compile(r"Maximum resident set size \(kbytes\): (\d+)")

pytestmark = pytest.mark.timeout(60)


def _gate(budget_mb: int, code: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(GATE), "--budget-mb", str(budget_mb), "--", sys.executable, "-c", code],
        capture_output=True, text=True, check=False, timeout=50,
    )


def _peak_kib(proc: subprocess.CompletedProcess[str]) -> int:
    found = PEAK_RE.search(proc.stdout + proc.stderr)
    assert found, proc.stdout + proc.stderr
    return int(found.group(1))


def test_the_gate_sees_what_the_child_touched_and_the_budget_decides() -> None:
    idle = _gate(10_000, "pass")
    grown = _gate(10_000, "data = b'x' * (16 << 20)")
    assert idle.returncode == 0 and grown.returncode == 0, idle.stderr + grown.stderr
    idle_kib, grown_kib = _peak_kib(idle), _peak_kib(grown)
    # The interpreter frees part of its start-up peak before the bytes are built: ~13 MiB
    # of the 16 show up on top of it, never less than 10.
    assert grown_kib - idle_kib >= 10 * 1024, (idle_kib, grown_kib)
    assert "— OK" in idle.stdout and "— OK" in grown.stdout

    budget = (idle_kib + grown_kib) // 2 // 1024  # MiB between the two peaks
    under = _gate(budget, "pass")
    over = _gate(budget, "data = b'x' * (16 << 20)")
    assert under.returncode == 0, under.stderr
    assert over.returncode == 1
    assert f"budget {budget} MB (PYTEST_RSS_BUDGET_MB in the Makefile) — FAIL" in over.stderr
    assert "MB over" in over.stderr


@pytest.mark.parametrize(
    ("budget_mb", "code", "rc"),
    [
        pytest.param(10_000, "raise SystemExit(3)", 3, id="within-budget-keeps-its-own-code"),
        pytest.param(1, "pass", 1, id="over-budget-green-run-is-red"),
        pytest.param(1, "raise SystemExit(2)", 2, id="over-budget-keeps-its-own-failure"),
        pytest.param(10_000, "import os, signal; os.kill(os.getpid(), signal.SIGKILL)", 137, id="killed-is-128-plus-n"),
    ],
)
def test_exit_codes(budget_mb: int, code: str, rc: int) -> None:
    assert _gate(budget_mb, code).returncode == rc


def test_a_command_is_required() -> None:
    proc = subprocess.run(
        [sys.executable, str(GATE), "--budget-mb", "10"], capture_output=True, text=True, check=False, timeout=30
    )
    assert proc.returncode == 2 and "no command" in proc.stderr


def test_the_budget_lives_in_the_makefile_and_ci_runs_it() -> None:
    make = MAKEFILE.read_text(encoding="utf-8")
    budgets = re.findall(r"^PYTEST_RSS_BUDGET_MB = (\d+)$", make, re.MULTILINE)
    assert len(budgets) == 1, "exactly one PYTEST_RSS_BUDGET_MB"
    recipe = make[make.index("\ntest-rss:\n") + len("\ntest-rss:\n"):].split("\n", 1)[0]
    assert recipe == (
        "\tpython scripts/pytest_rss_gate.py --budget-mb $(PYTEST_RSS_BUDGET_MB) -- "
        "python -m pytest -q -p no:cacheprovider"
    ), "deploy.sh Phase 1's command, verbatim: no xdist, no path, no -k"
    ci = CI.read_text(encoding="utf-8")
    assert "make test-rss" in ci
    assert "550" not in ci and "budget-mb" not in ci, "CI reads the budget from the Makefile, never its own copy"
