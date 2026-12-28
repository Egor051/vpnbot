"""deploy/ci-verdict.py: what GitHub's CI says about a commit, for deploy.sh's Phase 1.

A wrong «none» costs the server an hour of tests, a wrong «green» puts an untested version on it, so
every answer that does not check out is «none». GitHub is played by an HTTP server on loopback: the
address of the API is an argument of ``verdict_of`` only, never a setting of a server.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "deploy" / "ci-verdict.py"
CI_YML = ROOT / ".github" / "workflows" / "ci.yml"

pytestmark = pytest.mark.timeout(60)

REPO = "Egor051/vpnbot"
SHA = "98474fd" + "0" * 33
OTHER = "1" * 40


def _load() -> ModuleType:
    spec = spec_from_file_location("ci_verdict_tool", TOOL)
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    sys.modules[spec.name] = module  # its dataclass looks the module up there
    spec.loader.exec_module(module)
    return module


tool = _load()
GREEN_JOBS = [("Is this tree already tested?", "success"), ("Dependency Audit", "success"), ("Tests Python 3.12", "success")]
AUDIT_RED = [("Is this tree already tested?", "success"), ("Dependency Audit", "failure"), ("Tests Python 3.12", "success")]


def _run(**changes: Any) -> dict[str, Any]:
    return {"id": 52334345681, "run_number": 1700, "head_sha": SHA, "event": "push", "head_branch": "main",
            "status": "completed", "conclusion": "success", "head_repository": {"full_name": REPO}, **changes}


def _runs(*runs: dict[str, Any]) -> dict[str, Any]:
    return {"total_count": len(runs), "workflow_runs": list(runs)}


def _jobs(jobs: list[tuple[str, str]], **changes: Any) -> dict[str, Any]:
    return {"total_count": len(jobs), "jobs": [{"name": n, "conclusion": c} for n, c in jobs], **changes}


class GitHub:
    """The two addresses the tool asks. An answer: (status, body[, headers]); the last one stays."""

    def __init__(self) -> None:
        self.runs: list[Any] = [_runs(_run())]
        self.jobs: list[Any] = [_jobs(GREEN_JOBS)]
        self.asked: list[tuple[str, dict[str, str]]] = []
        self.silent = threading.Event()   # set: the server lets a request hang no longer
        self.hang = False
        self.url = ""

    def verdict(self, *, timeout: float = 5.0) -> dict[str, Any]:
        found = tool.verdict_of(REPO, SHA, api=self.url, timeout=timeout, pause=lambda _: None)
        lines = [line.partition("=") for line in found.lines()]
        out: dict[str, Any] = {key: value for key, _, value in lines if key != "job"}
        out["jobs"] = [value for key, _, value in lines if key == "job"]
        return out


@pytest.fixture
def github() -> Iterator[GitHub]:
    state = GitHub()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            state.asked.append((self.path, dict(self.headers)))
            if state.hang:
                state.silent.wait(20)
                return
            queue = state.jobs if "/jobs" in self.path else state.runs
            answer = queue.pop(0) if len(queue) > 1 else queue[0]
            status, body, headers = answer if isinstance(answer, tuple) else (200, answer, {})
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_: Any) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    state.url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        yield state
    finally:
        state.silent.set()
        server.shutdown()
        server.server_close()
        thread.join(5)


# ── the outcomes ─────────────────────────────────────────────────────────────
def test_a_green_run_is_green(github: GitHub) -> None:
    assert github.verdict() == {"verdict": "green", "run": "52334345681", "jobs": []}
    path, headers = github.asked[0]
    assert path == (f"/repos/{REPO}/actions/workflows/ci.yml/runs?event=push&branch=main&head_sha={SHA}&per_page=5")
    assert len(github.asked) == 1, "a green run needs no second question"
    assert "Authorization" not in headers and "Cookie" not in headers


@pytest.mark.parametrize("status", ["queued", "in_progress", "requested", "waiting", "pending"])
def test_an_unfinished_run_is_pending(github: GitHub, status: str) -> None:
    github.runs = [_runs(_run(status=status, conclusion=None))]
    assert github.verdict() == {"verdict": "pending", "run": "52334345681", "jobs": []}


def test_only_the_audit_red_is_audit(github: GitHub) -> None:
    github.runs, github.jobs = [_runs(_run(conclusion="failure"))], [_jobs(AUDIT_RED)]
    assert github.verdict() == {"verdict": "audit", "run": "52334345681", "jobs": []}
    assert github.asked[1][0] == f"/repos/{REPO}/actions/runs/52334345681/jobs?per_page=100"


def test_the_audit_red_on_a_tree_that_was_tested_before_is_audit(github: GitHub) -> None:
    """A push of the PR's own tree: the tests are skipped because the plan job found them passed."""
    github.runs = [_runs(_run(conclusion="failure"))]
    github.jobs = [_jobs([AUDIT_RED[0], AUDIT_RED[1], ("Tests Python 3.12", "skipped")])]
    assert github.verdict()["verdict"] == "audit"


@pytest.mark.parametrize("jobs", [
    pytest.param([("Is this tree already tested?", "failure"), AUDIT_RED[1], ("Tests Python 3.12", "skipped")], id="skipped_without_a_plan"),
    pytest.param([AUDIT_RED[1], ("Tests Python 3.12", "skipped")], id="a_run_of_before_the_plan_job"),
    pytest.param([AUDIT_RED[0], AUDIT_RED[1]], id="no_tests_job_at_all"),
])
def test_the_audit_red_with_tests_that_never_ran_is_no_verdict(github: GitHub, jobs: list[tuple[str, str]]) -> None:
    github.runs, github.jobs = [_runs(_run(conclusion="failure"))], [_jobs(jobs)]
    got = github.verdict()
    assert got["verdict"] == "none" and "the tests did not run" in got["why"]


def test_anything_else_red_is_failed_with_the_names(github: GitHub) -> None:
    red = [("Is this tree already tested?", "failure"), ("Dependency Audit", "failure"), ("Tests Python 3.12", "failure"),
           ("Setup\x1b[31m\nend-to-end", "timed_out"), ("Fourth", "cancelled"), ("Fifth", "failure"), ("Fine", "skipped")]
    github.runs, github.jobs = [_runs(_run(conclusion="failure"))], [_jobs(red)]
    got = github.verdict()
    assert got["verdict"] == "failed" and got["run"] == "52334345681"
    # The plan job is continue-on-error: it never makes a run red. No control character comes through.
    assert got["jobs"] == ["Dependency Audit", "Tests Python 3.12", "Setup [31m end-to-end"] and got["more"] == "2"


@pytest.mark.parametrize("jobs", [
    pytest.param((500, b"oops", {}), id="http_500"),
    pytest.param((404, b"{}", {}), id="http_404"),
    pytest.param(_jobs(AUDIT_RED, total_count=101), id="the_list_is_not_whole"),
    pytest.param({"total_count": 1, "jobs": [{"name": "Dependency Audit"}]}, id="a_job_without_a_conclusion"),
    pytest.param({"total_count": 1, "jobs": ["x"]}, id="a_job_that_is_no_object"),
    pytest.param([], id="no_object"),
])
def test_unreadable_jobs_count_as_failed_tests(github: GitHub, jobs: Any) -> None:
    github.runs, github.jobs = [_runs(_run(conclusion="failure"))], [jobs]
    assert github.verdict() == {"verdict": "failed", "run": "52334345681", "jobs": []}


@pytest.mark.parametrize("conclusion", ["cancelled", "timed_out", "neutral", "skipped", "stale", "startup_failure", "action_required"])
def test_a_run_that_ended_otherwise_is_no_verdict(github: GitHub, conclusion: str) -> None:
    github.runs = [_runs(_run(conclusion=conclusion))]
    got = github.verdict()
    assert got["verdict"] == "none" and got["why"] == f"run 52334345681 ended with «{conclusion}»"


@pytest.mark.parametrize("changes", [
    pytest.param({"status": "something_new", "conclusion": "success"}, id="an_unknown_status"),
    pytest.param({"status": None}, id="no_status"),
    pytest.param({"conclusion": None}, id="completed_without_a_conclusion"),
    pytest.param({"conclusion": ["success"]}, id="a_conclusion_that_is_a_list"),
    pytest.param({"conclusion": "Success\nverdict=green"}, id="a_conclusion_with_a_line_break"),
])
def test_a_state_nobody_knows_is_no_verdict(github: GitHub, changes: dict[str, Any]) -> None:
    github.runs = [_runs(_run(**changes))]
    got = github.verdict()
    assert got["verdict"] == "none" and got["why"] == "run 52334345681 has a state this deploy does not know"


# ── the run is the commit's own ──────────────────────────────────────────────
@pytest.mark.parametrize("changes", [
    pytest.param({"head_sha": OTHER}, id="another_commit"),
    pytest.param({"head_sha": SHA[:12]}, id="a_short_sha"),
    pytest.param({"head_branch": "release/v4"}, id="another_branch"),
    pytest.param({"event": "pull_request"}, id="a_pull_request"),
    pytest.param({"event": "workflow_dispatch"}, id="a_manual_run"),
    pytest.param({"head_repository": {"full_name": "someone/vpnbot"}}, id="a_fork"),
    pytest.param({"head_repository": None}, id="no_repository"),
    pytest.param({"head_repository": "Egor051/vpnbot"}, id="a_repository_that_is_a_string"),
])
def test_a_run_of_something_else_does_not_count(github: GitHub, changes: dict[str, Any]) -> None:
    github.runs = [_runs(_run(**changes))]
    assert github.verdict() == {"verdict": "none", "why": "GitHub has no CI run for this commit on main", "jobs": []}


def test_the_case_of_the_repositorys_name_does_not_matter(github: GitHub) -> None:
    """origin may be typed in another case; to GitHub it is the same repository."""
    github.runs = [_runs(_run(head_repository={"full_name": "egor051/VPNbot"}))]
    assert github.verdict()["verdict"] == "green"


def test_no_run_at_all_is_no_verdict(github: GitHub) -> None:
    github.runs = [_runs()]
    assert github.verdict()["why"] == "GitHub has no CI run for this commit on main"


@pytest.mark.parametrize("newest_first", [True, False], ids=["newest_first", "newest_last"])
def test_of_two_runs_the_greatest_number_counts(github: GitHub, newest_first: bool) -> None:
    old = _run(id=1, run_number=9, conclusion="success")
    new = _run(id=2, run_number=10, status="in_progress", conclusion=None)
    github.runs = [_runs(*((new, old) if newest_first else (old, new)))]
    assert github.verdict() == {"verdict": "pending", "run": "2", "jobs": []}


@pytest.mark.parametrize("changes", [
    pytest.param({"id": True}, id="an_id_that_is_true"),
    pytest.param({"id": "7"}, id="an_id_that_is_a_string"),
    pytest.param({"id": -7}, id="a_negative_id"),
    pytest.param({"run_number": None}, id="no_number"),
])
def test_a_run_without_numbers_is_no_verdict(github: GitHub, changes: dict[str, Any]) -> None:
    github.runs = [_runs(_run(**changes))]
    assert github.verdict()["why"] == "the run of this commit has no number"


# ── the answer itself ────────────────────────────────────────────────────────
@pytest.mark.parametrize(("body", "why"), [
    pytest.param(b'{"workflow_runs": [{"id": 1', "GitHub's answer is not valid JSON", id="cut_off"),
    pytest.param(b"<html>", "GitHub's answer is not valid JSON", id="html"),
    pytest.param(b"\xff\xfe\x00", "GitHub's answer is not valid JSON", id="not_text"),
    pytest.param(b"[]", "GitHub's answer has no list of runs", id="a_list"),
    pytest.param(b'{"workflow_runs": {}}', "GitHub's answer has no list of runs", id="runs_that_are_no_list"),
    pytest.param(b'{"workflow_runs": [1]}', "GitHub's list of runs is not readable", id="a_run_that_is_a_number"),
])
def test_a_broken_answer_is_no_verdict(github: GitHub, body: bytes, why: str) -> None:
    github.runs = [(200, body, {})]
    assert github.verdict() == {"verdict": "none", "why": why, "jobs": []}


def test_an_answer_over_the_limit_is_refused_and_not_asked_again(github: GitHub) -> None:
    whole = json.dumps(_runs(_run())).encode()
    github.runs = [(200, whole + b" " * (tool.MAX_BYTES + 1 - len(whole)), {})]
    assert github.verdict()["why"] == "GitHub's answer is longer than 1000000 bytes"
    assert len(github.asked) == 1
    github.runs = [(200, whole + b" " * (tool.MAX_BYTES - len(whole)), {})]
    assert github.verdict()["verdict"] == "green", "exactly the limit is still read"


@pytest.mark.parametrize("first", [
    pytest.param((502, b"bad gateway", {}), id="http_502"),
    pytest.param((200, b'{"workflow_runs": [', {}), id="cut_off"),
])
def test_a_passing_trouble_is_asked_once_more(github: GitHub, first: Any) -> None:
    github.runs = [first, _runs(_run())]
    assert github.verdict()["verdict"] == "green" and len(github.asked) == 2


@pytest.mark.parametrize(("status", "headers", "why"), [
    pytest.param(403, {"X-RateLimit-Remaining": "0"}, "GitHub's limit of requests is used up (HTTP 403)", id="the_limit"),
    pytest.param(429, {}, "GitHub's limit of requests is used up (HTTP 429)", id="too_many"),
    pytest.param(403, {}, "GitHub answered HTTP 403", id="forbidden"),
    pytest.param(404, {}, "GitHub answered HTTP 404", id="not_found"),
])
def test_a_refusal_is_final(github: GitHub, status: int, headers: dict[str, str], why: str) -> None:
    github.runs = [(status, b"{}", headers)]
    assert github.verdict() == {"verdict": "none", "why": why, "jobs": []}
    assert len(github.asked) == 1


def test_a_redirect_is_not_followed(github: GitHub) -> None:
    github.runs = [(302, b"", {"Location": f"{github.url}/elsewhere"}), _runs(_run())]
    assert github.verdict()["why"] == "GitHub answered HTTP 302"
    assert len(github.asked) == 1


def test_a_silent_github_is_given_up_after_two_tries(github: GitHub) -> None:
    github.hang = True
    got = github.verdict(timeout=0.2)
    assert got["verdict"] == "none" and got["why"].startswith("GitHub did not answer: ")
    assert len(github.asked) == 2


def test_nobody_listening_is_no_verdict(github: GitHub) -> None:
    pauses: list[float] = []
    with ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler) as closed:
        port = closed.server_address[1]
    got = tool.verdict_of(REPO, SHA, api=f"http://127.0.0.1:{port}", timeout=1, pause=pauses.append)
    assert got.verdict == "none" and "GitHub did not answer" in got.why and pauses == [tool.PAUSE]


def test_a_long_reason_stays_one_short_line() -> None:
    lines = tool.Verdict("none", why="a\nverdict=green\n" + "x" * 999).lines()
    assert lines[0] == "verdict=none" and len(lines) == 2
    assert "\n" not in lines[1] and len(lines[1]) == len("why=") + tool.MAX_WHY


# ── the tool on the command line, and what it knows of ci.yml ────────────────
@pytest.mark.parametrize("argv", [
    [], [REPO], [REPO, SHA[:12]], [REPO, SHA + "\n"], ["../../x", SHA], ["a/b/c", SHA], [f"{REPO}?x=1", SHA], [REPO, SHA, "x"],
], ids=["nothing", "no_sha", "short_sha", "line_break", "dots", "three_parts", "a_query", "too_many"])
def test_anything_but_a_repository_and_a_full_sha_is_refused(argv: list[str]) -> None:
    done = subprocess.run([sys.executable, "-I", str(TOOL), *argv], capture_output=True, text=True, timeout=30, check=False)
    assert done.returncode == 2 and done.stdout == ""


def test_the_limits_and_the_address_are_the_agreed_ones() -> None:
    assert (tool.API, tool.TIMEOUT, tool.TRIES, tool.MAX_BYTES) == ("https://api.github.com", 15.0, 2, 1_000_000)
    source = TOOL.read_text(encoding="utf-8")
    assert "environ" not in source and "\n    assert " not in source, "no knob for the address, no assert on data"


def test_the_job_names_are_those_of_ci_yml() -> None:
    text = CI_YML.read_text(encoding="utf-8")
    names = dict(re.findall(r"^  ([a-z0-9-]+):\n(?:    .*\n|\n|  #.*\n)*?    name: (.+)$", text, re.MULTILINE))
    assert CI_YML.name == tool.WORKFLOW
    assert names["dependency-audit"] == tool.AUDIT_JOB
    assert names["already-tested"] == tool.PLAN_JOB
    assert names["tests"].startswith(tool.TESTS_JOB) and names["tests"] == "Tests Python ${{ matrix.python-version }}"
    assert sum(name.startswith(tool.TESTS_JOB) for name in names.values()) == 1
    plan = text[text.index("\n  already-tested:\n"):text.index("\n  dependency-audit:\n")]
    assert "\n    continue-on-error: true\n" in plan, "this file ignores a red plan job"
