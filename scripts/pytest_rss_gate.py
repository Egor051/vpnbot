#!/usr/bin/env python3
"""Run a command (deploy.sh Phase 1's pytest) and fail when its peak RSS is over budget.

    make test-rss        # CI's tests-host-like job and CLAUDE.md «Бюджет и проверка»

which runs, from the Makefile (PYTEST_RSS_BUDGET_MB there is the ONE place the budget
lives):

    python scripts/pytest_rss_gate.py --budget-mb 550 -- python -m pytest -q -p no:cacheprovider

The peak is ``ru_maxrss`` of ``getrusage(RUSAGE_CHILDREN)`` once the command has exited:
the largest resident set any process of the run reached — pytest itself or a subprocess a
test started and waited for. It is the number GNU time prints as «Maximum resident set
size»; that tool is not installed on a stock Ubuntu 24.04 (the deploy host, and the dev
container this was written in), so the gate reads the same kernel counter itself.

The command's output is not touched. One line is printed at the end: the peak and the
budget, OK or FAIL. Exit status: the command's own when the peak is within the budget;
over it, the command's own if that is not 0, else 1 — a run that failed for its own
reason stays failed with its own code, and the gate never turns a red run green.
"""

from __future__ import annotations

import argparse
import resource
import subprocess  # noqa: S404 — argv list from the caller, never a shell
import sys

PREFIX = "pytest-rss-gate"


def peak_children_kib() -> int:
    """ru_maxrss of the waited-for children, in KiB (Linux reports KiB, macOS bytes)."""
    peak = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    return peak // 1024 if sys.platform == "darwin" else peak


def exit_code(returncode: int) -> int:
    """subprocess's code as a shell reports it: killed by signal N -> 128 + N."""
    return 128 - returncode if returncode < 0 else returncode


def verdict(peak_kib: int, budget_mb: int) -> tuple[bool, str]:
    """(within the budget, the line to print). MB here is MiB: ru_maxrss is in KiB."""
    peak_mb = peak_kib / 1024
    head = (
        f"{PREFIX}: peak RSS {peak_mb:.1f} MB (Maximum resident set size (kbytes): {peak_kib}), "
        f"budget {budget_mb} MB (PYTEST_RSS_BUDGET_MB in the Makefile)"
    )
    if peak_kib <= budget_mb * 1024:
        return True, f"{head} — OK"
    return False, (
        f"{head} — FAIL: {peak_mb - budget_mb:.1f} MB over. The deploy host has ~1 GB RAM and runs "
        "this suite next to production (CLAUDE.md «Целевое железо»): find what grew — a payload "
        "built at import or in parametrize, a cache or list that keeps growing between tests — "
        "and fix it; raise the budget only for growth that is justified, and say why in the PR."
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    parser.add_argument("--budget-mb", type=int, required=True, help="peak RSS budget, MiB")
    parser.add_argument("command", nargs=argparse.REMAINDER, help="-- then the command to run")
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("no command: put it after --")
    if args.budget_mb <= 0:
        parser.error("--budget-mb must be a positive number of MiB")
    try:
        done = subprocess.run(command, check=False)  # noqa: S603 — the caller's own argv
    except OSError as exc:
        print(f"{PREFIX}: cannot run {command[0]!r}: {exc}", file=sys.stderr)
        return 127
    rc = exit_code(done.returncode)
    ok, line = verdict(peak_children_kib(), args.budget_mb)
    print(line, file=sys.stderr if not ok else sys.stdout, flush=True)
    if ok:
        return rc
    return rc or 1


if __name__ == "__main__":
    sys.exit(main())
