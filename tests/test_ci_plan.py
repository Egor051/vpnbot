"""scripts/ci_plan.py — what a run of CI may leave out (.github/workflows/ci.yml, `already-tested`).

Pinned here, on a small real repository with a fake GitHub:

* a push to main is «tested» only when all of it holds: the merge commit of a pull request, the
  tree of the pull request's head, that head's newest CI run of this repository green, and that
  run's own word (an artifact) that this very tree is what it tested;
* anything else, an error or an answer that cannot be read is a full run;
* the jobs of Phase 1's memory limits are left out only for a commit that touches none of their
  files and whose version is released already: no release goes out without them.
"""

from __future__ import annotations

import importlib
import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[1]
REPO = "Egor051/vpnbot"

pytestmark = pytest.mark.timeout(60)


@pytest.fixture(scope="module")
def ci_plan() -> ModuleType:
    """Imported as CI runs it: from scripts/, next to release.py."""
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        return importlib.import_module("ci_plan")
    finally:
        sys.path.remove(str(ROOT / "scripts"))


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false", *args],
        capture_output=True, text=True, check=True, timeout=30,
    ).stdout.strip()


def _commit(repo: Path, files: dict[str, str]) -> str:
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "c")
    return _git(repo, "rev-parse", "HEAD")


class Merge:
    """A repository whose HEAD is the merge commit of a pull request into main."""

    def __init__(self, repo: Path, change: dict[str, str] | None = None, *, main_moved: bool = False) -> None:
        self.repo = repo
        repo.mkdir()
        _git(repo, "-c", "init.defaultBranch=main", "init", "-q")
        _commit(repo, {"pyproject.toml": '[project]\nversion = "3.8.2"\n', "bot.py": "a\n"})
        _git(repo, "checkout", "-q", "-b", "feature")
        self.head = _commit(repo, change or {"bot.py": "b\n"})
        _git(repo, "checkout", "-q", "main")
        if main_moved:
            _commit(repo, {"other.py": "x\n"})
        _git(repo, "merge", "-q", "--no-ff", "--no-edit", "feature")
        self.tree = _git(repo, "rev-parse", "HEAD^{tree}")
        self.gh = FakeGitHub(self)


class FakeGitHub:
    """Everything ci_plan asks, answered for a merge that needs no second run."""

    repo = REPO

    def __init__(self, merge: Merge) -> None:
        self.asked: list[str] = []
        self.raises: Exception | None = None
        self.raw: bytes | None = None
        self.tags = {"v3.8.2"}
        self.artifacts = {7: [f"tested-tree-{merge.tree}"]}
        self.runs = [self.run(7, merge.head)]

    @staticmethod
    def run(number: int, sha: str, **override: Any) -> dict[str, Any]:
        return {"id": number, "run_number": number, "event": "pull_request", "head_sha": sha, "status": "completed",
                "conclusion": "success", "head_repository": {"full_name": REPO}, **override}

    def get(self, path: str) -> bytes:
        self.asked.append(path)
        if self.raises is not None:
            raise self.raises
        if self.raw is not None:
            return self.raw
        parts = urlsplit(path)
        query = {key: value[0] for key, value in parse_qs(parts.query).items()}
        if parts.path == "actions/workflows/ci.yml/runs":
            assert query["event"] == "pull_request"
            # GitHub filters; ci_plan does not rely on it (test_a_run_that_is_not_proof).
            return json.dumps({"workflow_runs": self.runs}).encode()
        if parts.path.startswith("actions/runs/"):
            names = self.artifacts.get(int(parts.path.split("/")[2]), [])
            return json.dumps({"artifacts": [{"name": name} for name in names]}).encode()
        assert parts.path.startswith("git/ref/tags/"), path
        if parts.path.removeprefix("git/ref/tags/") not in self.tags:
            import release  # ci_plan has imported it

            raise release.GitHubError("HTTP 404", 404)
        return b"{}"


PUSH = {"GITHUB_EVENT_NAME": "push", "GITHUB_REF": "refs/heads/main", "GITHUB_REPOSITORY": REPO}
PULL = {"GITHUB_EVENT_NAME": "pull_request", "GITHUB_REF": "refs/pull/5/merge", "GITHUB_HEAD_REF": "fix/x",
        "GITHUB_REPOSITORY": REPO}


def _plan(ci_plan: ModuleType, merge: Merge, monkeypatch: pytest.MonkeyPatch, env: dict[str, str]) -> dict[str, str]:
    """main() as the job runs it: the lines of $GITHUB_OUTPUT."""
    output = merge.repo.parent / "output"
    output.unlink(missing_ok=True)
    monkeypatch.setattr(ci_plan, "GitHub", lambda _repo: merge.gh)
    assert ci_plan.main({**env, "GITHUB_OUTPUT": str(output)}, merge.repo) == 0
    return dict(line.split("=", 1) for line in output.read_text(encoding="utf-8").splitlines())


# --------------------------------------------------------------------------- #
# tested
# --------------------------------------------------------------------------- #
def test_the_push_of_a_tree_the_pull_request_has_passed_is_tested(
    ci_plan: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    merge = Merge(tmp_path / "repo")
    assert _plan(ci_plan, merge, monkeypatch, PUSH) == {"tree": merge.tree, "tested": "true", "limits": "false"}


def test_a_push_with_another_tree_runs_in_full(
    ci_plan: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    merge = Merge(tmp_path / "repo", main_moved=True)
    assert _plan(ci_plan, merge, monkeypatch, PUSH)["tested"] == "false"
    assert "the merge changed the tree" in capsys.readouterr().out


@pytest.mark.parametrize("env", [
    pytest.param(PULL, id="pull_request"),
    pytest.param({**PUSH, "GITHUB_EVENT_NAME": "workflow_dispatch"}, id="by-hand"),
    pytest.param({**PUSH, "GITHUB_REF": "refs/heads/release/v3.9.0"}, id="another-branch"),
    pytest.param({}, id="no-environment"),
])
def test_only_a_push_to_main_can_be_tested_already(
    ci_plan: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, env: dict[str, str]
) -> None:
    assert _plan(ci_plan, Merge(tmp_path / "repo"), monkeypatch, env)["tested"] == "false"


def test_a_commit_that_is_no_merge_is_not_tested(
    ci_plan: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A squash merge or a direct push: there is no head to look the run up by."""
    merge = Merge(tmp_path / "repo")
    _commit(merge.repo, {"bot.py": "c\n"})
    assert _plan(ci_plan, merge, monkeypatch, PUSH)["tested"] == "false"
    assert not [path for path in merge.gh.asked if path.startswith("actions/")]


@pytest.mark.parametrize("override", [
    pytest.param({"conclusion": "failure"}, id="failure"),
    pytest.param({"conclusion": "cancelled"}, id="cancelled"),
    pytest.param({"status": "in_progress", "conclusion": None}, id="still-running"),
    pytest.param({"event": "push"}, id="another-event"),
    pytest.param({"event": "workflow_dispatch"}, id="by-hand"),
    pytest.param({"head_sha": "0" * 40}, id="another-commit"),
    pytest.param({"head_repository": {"full_name": "someone/vpnbot"}}, id="a-fork"),
    pytest.param({"head_repository": None}, id="a-deleted-fork"),
])
def test_a_run_that_is_not_proof(
    ci_plan: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, override: dict[str, Any]
) -> None:
    merge = Merge(tmp_path / "repo")
    merge.gh.runs = [merge.gh.run(7, merge.head, **override)]
    assert _plan(ci_plan, merge, monkeypatch, PUSH)["tested"] == "false"


def test_the_newest_run_of_the_head_decides(
    ci_plan: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    merge = Merge(tmp_path / "repo")
    merge.gh.runs = [merge.gh.run(7, merge.head), merge.gh.run(9, merge.head, conclusion="failure")]
    assert _plan(ci_plan, merge, monkeypatch, PUSH)["tested"] == "false"
    merge.gh.runs = [merge.gh.run(5, merge.head, conclusion="failure"), merge.gh.run(7, merge.head)]
    assert _plan(ci_plan, merge, monkeypatch, PUSH)["tested"] == "true"


def test_a_run_that_tested_another_tree_is_not_proof(
    ci_plan: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A pull request's run tests the merge with the base of its moment. The head's tree may be
    main's in the end and not the one the run saw: 29 of the 44 same-tree merges of December 2026
    had a main that was no ancestor of the head."""
    merge = Merge(tmp_path / "repo")
    for kept in ([], [f"tested-tree-{'0' * 40}"], ["full-backup-e2e"]):
        merge.gh.artifacts = {7: kept}
        assert _plan(ci_plan, merge, monkeypatch, PUSH)["tested"] == "false"
        assert "does not say that it tested the tree" in capsys.readouterr().out


@pytest.mark.parametrize("broken", [
    pytest.param(b"", id="empty"),
    pytest.param(b'{"workflow_runs": [', id="cut-short"),
    pytest.param(b"{}", id="no-runs-key"),
    pytest.param(b'{"workflow_runs": null}', id="null"),
    pytest.param(b'{"workflow_runs": []}', id="no-runs"),
    pytest.param(b'{"workflow_runs": [{}]}', id="an-empty-run"),
    pytest.param(OSError("no network"), id="no-network"),
])
def test_an_answer_that_cannot_be_read_is_a_full_run(
    ci_plan: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, broken: bytes | Exception
) -> None:
    merge = Merge(tmp_path / "repo")
    if isinstance(broken, Exception):
        merge.gh.raises = broken
        expected = {"tested": "false", "limits": "true"}
    else:
        merge.gh.raw = broken
        expected = {"tested": "false"}
    plan = _plan(ci_plan, merge, monkeypatch, PUSH)
    assert expected.items() <= plan.items()


# --------------------------------------------------------------------------- #
# limits
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("path", [
    "tests/conftest.py", "scripts/deploy.sh", "scripts/pytest_rss_gate.py",
    "constraints.txt", "constraints-hashed.txt", "constraints-dev-hashed.txt",
])
def test_a_file_the_limits_depend_on_asks_for_them(
    ci_plan: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    assert (ROOT / path).is_file(), "the list names a file that is gone"
    merge = Merge(tmp_path / "repo", {path: "x\n"})
    assert _plan(ci_plan, merge, monkeypatch, PULL)["limits"] == "true"


def test_an_ordinary_pull_request_has_one_full_run(
    ci_plan: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    merge = Merge(tmp_path / "repo", {"bot.py": "b\n", "docs/constraints.txt": "x\n", "tests/test_x.py": "\n"})
    assert _plan(ci_plan, merge, monkeypatch, PULL)["limits"] == "false"


@pytest.mark.parametrize("env", [
    pytest.param({**PULL, "GITHUB_HEAD_REF": "release/v3.9.0"}, id="release-branch"),
    pytest.param({**PUSH, "GITHUB_EVENT_NAME": "workflow_dispatch"}, id="by-hand"),
])
def test_a_release_pull_request_and_a_run_by_hand_ask_for_them(
    ci_plan: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, env: dict[str, str]
) -> None:
    assert _plan(ci_plan, Merge(tmp_path / "repo"), monkeypatch, env)["limits"] == "true"


@pytest.mark.parametrize("env", [PULL, PUSH], ids=["pull_request", "push"])
def test_a_commit_that_may_become_a_release_asks_for_them(
    ci_plan: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, env: dict[str, str]
) -> None:
    """release.py releases any commit of main whose version has no tag: also the ordinary pull
    request that repairs a release commit whose CI failed."""
    merge = Merge(tmp_path / "repo")
    merge.gh.tags = {"v3.8.1"}
    assert _plan(ci_plan, merge, monkeypatch, env)["limits"] == "true"


# --------------------------------------------------------------------------- #
# The job
# --------------------------------------------------------------------------- #
def test_it_starts_as_the_job_starts_it(tmp_path: Path) -> None:
    """`python3 scripts/ci_plan.py`, no gh within reach: no crash, the whole work."""
    merge = Merge(tmp_path / "repo")
    git = tmp_path / "bin" / "git"
    git.parent.mkdir()
    git.symlink_to(str(shutil.which("git")))
    output = tmp_path / "output"
    done = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "ci_plan.py")], cwd=merge.repo, capture_output=True, text=True,
        check=False, timeout=50, env={**PUSH, "PATH": str(git.parent), "GITHUB_OUTPUT": str(output)},
    )
    assert done.returncode == 0, done.stderr
    assert output.read_text(encoding="utf-8") == f"tree={merge.tree}\ntested=false\nlimits=true\n"
