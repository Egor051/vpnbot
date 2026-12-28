#!/usr/bin/env python3
"""What GitHub's CI says about one commit of main — for deploy.sh's Phase 1 (``ci_verdict``).

``python3 -I deploy/ci-verdict.py <owner>/<repo> <full sha>`` prints ``key=value`` lines and
exits 0 whatever the answer is:

* ``verdict=green`` — CI passed; ``verdict=audit`` — only the Dependency Audit is red;
* ``verdict=pending`` — it still runs; ``verdict=failed`` — something else is red;
* ``verdict=none`` — no verdict, and ``why=`` says why. deploy.sh then runs the whole suite itself,
  so every doubt of this file ends here: a wrong «none» costs an hour, a wrong «green» a server.

``run=`` is the run's id; for ``failed`` there are up to MAX_JOBS ``job=`` lines and ``more=<n>``.

The answer is data from the network: no token goes out, no redirect is followed, a read is bounded
and every field is checked before it is used. The address of the API is a constant: a server has no
knob for it (the tests call :func:`verdict_of` with their own).
"""

from __future__ import annotations

import http.client
import json
import re
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import IO, Any

API = "https://api.github.com"
WORKFLOW = "ci.yml"
EVENT = "push"
BRANCH = "main"
TIMEOUT = 15.0
TRIES = 2
PAUSE = 2.0
MAX_BYTES = 1_000_000
RUNS_PER_PAGE = 5
JOBS_PER_PAGE = 100
MAX_JOBS = 3
MAX_NAME = 120
MAX_WHY = 200
# The jobs of .github/workflows/ci.yml this file knows by name (tests/test_ci_verdict.py compares).
AUDIT_JOB = "Dependency Audit"
PLAN_JOB = "Is this tree already tested?"  # continue-on-error: the run's result never depends on it
TESTS_JOB = "Tests Python "  # the start of it: the version of the matrix follows

UNFINISHED = frozenset({"queued", "in_progress", "requested", "waiting", "pending"})
PASSED = frozenset({"success", "skipped", "neutral"})
_WORD = re.compile(r"[a-z_]{1,32}")
_REPO = re.compile(r"[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}")
_SHA = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")


class NoAnswerError(Exception):
    """GitHub gave nothing this file may rely on; the text says what was wrong."""


@dataclass(frozen=True, slots=True)
class Verdict:
    verdict: str
    run: int = 0
    jobs: tuple[str, ...] = ()
    why: str = ""

    def lines(self) -> list[str]:
        out = [f"verdict={self.verdict}"]
        if self.run:
            out.append(f"run={self.run}")
        out += [f"job={name}" for name in self.jobs[:MAX_JOBS]]
        if len(self.jobs) > MAX_JOBS:
            out.append(f"more={len(self.jobs) - MAX_JOBS}")
        if self.why:
            out.append(f"why={one_line(self.why, MAX_WHY)}")
        return out


def one_line(text: str, limit: int) -> str:
    """*text* without control characters and line breaks, at most *limit* characters."""
    return "".join(ch if ch.isprintable() else " " for ch in text).strip()[:limit]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """The answer comes from the address that was asked, or not at all."""

    def redirect_request(
        self, req: urllib.request.Request, fp: IO[bytes], code: int, msg: str, headers: http.client.HTTPMessage,
        newurl: str,
    ) -> None:
        return None


def _http_why(exc: urllib.error.HTTPError) -> str:
    if exc.code in (403, 429) and (exc.code == 429 or exc.headers.get("X-RateLimit-Remaining") == "0"):
        return f"GitHub's limit of requests is used up (HTTP {exc.code})"
    return f"GitHub answered HTTP {exc.code}"


def fetch(url: str, *, timeout: float = TIMEOUT, pause: Callable[[float], None] = time.sleep) -> Any:
    """The JSON at *url*; :class:`NoAnswerError` after TRIES tries (a refusal, 4xx, is final)."""
    opener = urllib.request.build_opener(_NoRedirect)
    request = urllib.request.Request(  # noqa: S310 — https to the constant API; the tests: loopback
        url, headers={"Accept": "application/vnd.github+json", "User-Agent": "vpnbot-deploy"}
    )
    why = ""
    for attempt in range(TRIES):
        if attempt:
            pause(PAUSE)
        try:
            with opener.open(request, timeout=timeout) as answer:
                body = answer.read(MAX_BYTES + 1)
        except urllib.error.HTTPError as exc:
            why = _http_why(exc)
            exc.close()
            if exc.code < 500:
                break
        except (OSError, http.client.HTTPException, ValueError) as exc:
            why = f"GitHub did not answer: {type(exc).__name__}: {exc}"
        else:
            if len(body) > MAX_BYTES:
                why = f"GitHub's answer is longer than {MAX_BYTES} bytes"
                break
            try:
                return json.loads(body)
            except (ValueError, RecursionError):
                why = "GitHub's answer is not valid JSON"
    raise NoAnswerError(why)


def _positive(value: object) -> int:
    """*value* when it is a positive integer (a JSON true is not one), else 0."""
    return value if type(value) is int and 0 < value < 10**18 else 0


def _of_main(run: dict[str, Any], repo: str, sha: str) -> bool:
    """A push of exactly this commit to this repository's own main (as scripts/release.py ci_runs)."""
    head = run.get("head_repository")
    name = head.get("full_name") if isinstance(head, dict) else None
    return (
        run.get("head_sha") == sha and run.get("event") == EVENT and run.get("head_branch") == BRANCH
        and isinstance(name, str) and name.lower() == repo.lower()  # GitHub's names ignore the case
    )


def pick_run(data: object, repo: str, sha: str) -> dict[str, Any] | None:
    """The newest run of the commit; None when the answer has none."""
    runs = data.get("workflow_runs") if isinstance(data, dict) else None
    if not isinstance(runs, list):
        raise NoAnswerError("GitHub's answer has no list of runs")
    found: list[tuple[int, dict[str, Any]]] = []
    for run in runs:
        if not isinstance(run, dict):
            raise NoAnswerError("GitHub's list of runs is not readable")
        if not _of_main(run, repo, sha):
            continue
        number = _positive(run.get("run_number"))
        if not number or not _positive(run.get("id")):
            raise NoAnswerError("the run of this commit has no number")
        found.append((number, run))
    return max(found, key=lambda item: item[0])[1] if found else None


def read_jobs(data: object) -> list[tuple[str, str]] | None:
    """(name, conclusion) of every job; None when the list is not whole or not readable."""
    jobs = data.get("jobs") if isinstance(data, dict) else None
    if not isinstance(data, dict) or not isinstance(jobs, list) or data.get("total_count") != len(jobs):
        return None
    out: list[tuple[str, str]] = []
    for job in jobs:
        name = job.get("name") if isinstance(job, dict) else None
        conclusion = job.get("conclusion") if isinstance(job, dict) else None
        if not isinstance(name, str) or not name or not isinstance(conclusion, str):
            return None
        out.append((name, conclusion))
    return out


def tests_vouched(jobs: list[tuple[str, str]]) -> bool:
    """The suite passed in this run, or the plan job found the tree passed before.

    A red Dependency Audit may stand alone in a run whose tests never ran: until #462 every job
    waited for it and was skipped with it.
    """
    tests = {conclusion for name, conclusion in jobs if name.startswith(TESTS_JOB)}
    return tests == {"success"} or (tests == {"skipped"} and (PLAN_JOB, "success") in jobs)


def of_failed(run: int, jobs: list[tuple[str, str]] | None) -> Verdict:
    """What a run with the conclusion «failure» means. Unreadable jobs: the tests failed."""
    if jobs is None:
        return Verdict("failed", run)
    red = [name for name, conclusion in jobs if conclusion not in PASSED and name != PLAN_JOB]
    if red != [AUDIT_JOB]:
        return Verdict("failed", run, tuple(one_line(name, MAX_NAME) for name in red))
    if tests_vouched(jobs):
        return Verdict("audit", run)
    return Verdict("none", run, why=f"only {AUDIT_JOB} is red, but the tests did not run in run {run}")


def verdict_of(
    repo: str, sha: str, *, api: str = API, timeout: float = TIMEOUT, pause: Callable[[float], None] = time.sleep,
) -> Verdict:
    base = f"{api}/repos/{repo}/actions"
    try:
        run = pick_run(
            fetch(f"{base}/workflows/{WORKFLOW}/runs?event={EVENT}&branch={BRANCH}&head_sha={sha}"
                  f"&per_page={RUNS_PER_PAGE}", timeout=timeout, pause=pause),
            repo, sha,
        )
    except NoAnswerError as exc:
        return Verdict("none", why=str(exc))
    if run is None:
        return Verdict("none", why="GitHub has no CI run for this commit on main")
    number, status, conclusion = _positive(run.get("id")), run.get("status"), run.get("conclusion")
    if status in UNFINISHED:
        return Verdict("pending", number)
    if status != "completed" or not isinstance(conclusion, str) or not _WORD.fullmatch(conclusion):
        return Verdict("none", number, why=f"run {number} has a state this deploy does not know")
    if conclusion == "success":
        return Verdict("green", number)
    if conclusion != "failure":
        return Verdict("none", number, why=f"run {number} ended with «{conclusion}»")
    try:
        jobs = read_jobs(fetch(f"{base}/runs/{number}/jobs?per_page={JOBS_PER_PAGE}", timeout=timeout, pause=pause))
    except NoAnswerError:
        jobs = None
    return of_failed(number, jobs)


def main(argv: list[str]) -> int:
    if len(argv) != 2 or not _REPO.fullmatch(argv[0]) or not _SHA.fullmatch(argv[1]):
        print("usage: ci-verdict.py <owner>/<repo> <full sha>", file=sys.stderr)
        return 2
    print("\n".join(verdict_of(argv[0], argv[1]).lines()))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
