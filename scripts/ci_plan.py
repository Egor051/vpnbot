#!/usr/bin/env python3
"""What a run of CI still has to do (.github/workflows/ci.yml, the job `already-tested`).

    python3 scripts/ci_plan.py      # in a checkout with fetch-depth 2, GH_TOKEN set

Three answers, each a line of $GITHUB_OUTPUT:

tested   `true` only for a push to main that brings the very tree a pull request's run has
         already passed. Every heavy job is skipped then, and the run ends green in a minute.
limits   `false` only when nothing Phase 1's memory limits depend on has changed and the commit
         cannot become a release: the jobs phase1-rss and phase1-oom-e2e are skipped then.
tree     the tree under test. A pull request's run keeps it as an artifact, tested-tree-<tree>.

Why the artifact. A pull request's run does not test the head of the branch: it tests the merge
of the head with the base as it was when the run started. The tree of the merge commit in main
may equal the head's and still not be the one that was tested (a base with a commit that main
never got, or got and lost), so the run says itself which tree it was.

A doubt costs a full run, never a skipped one: no answer from GitHub, an answer that cannot be
read or a commit of another shape is tested=false, limits=true.
"""

from __future__ import annotations

import json
import os
import re
import subprocess  # noqa: S404 — fixed argv lists (git), never a shell
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from release import CI_WORKFLOW, DEFAULT_REPO, MAIN, Git, GitHub, GitHubError, project_version, reader

ARTIFACT = "tested-tree-"
RELEASE_BRANCH = "release/"
# What the peak of Phase 1's pytest and its cgroup limit depend on. The constraints are every
# constraints*.txt.
LIMITS_FILES = frozenset({"tests/conftest.py", "scripts/deploy.sh", "scripts/pytest_rss_gate.py"})

Answer = tuple[bool, str]


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603 — argv list, no shell
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True, timeout=60,  # noqa: S607
    ).stdout


def parents(repo: Path) -> list[str]:
    return _git(repo, "rev-list", "--parents", "--max-count=1", "HEAD").split()[1:]


def tree_of(repo: Path, rev: str) -> str:
    return _git(repo, "rev-parse", "--verify", f"{rev}^{{tree}}").strip()


def pull_request_run(gh: GitHub, sha: str) -> dict[str, Any] | None:
    """The newest CI run for a pull request of this repository with that head."""
    answer = json.loads(gh.get(f"actions/workflows/{CI_WORKFLOW}/runs?event=pull_request&head_sha={sha}&per_page=100"))
    runs = [
        run for run in answer["workflow_runs"]
        if run["event"] == "pull_request" and run["head_sha"] == sha
        and (run.get("head_repository") or {}).get("full_name") == gh.repo
    ]
    return max(runs, key=lambda run: int(run["run_number"]), default=None)


def tested(env: Mapping[str, str], repo: Path, gh: GitHub) -> Answer:
    if env.get("GITHUB_EVENT_NAME") != "push" or env.get("GITHUB_REF") != f"refs/heads/{MAIN}":
        return False, f"{env.get('GITHUB_EVENT_NAME')} of {env.get('GITHUB_REF')}, not a push to {MAIN}"
    of = parents(repo)
    if len(of) != 2:
        return False, f"HEAD has {len(of)} parent(s): not the merge commit of a pull request"
    head, tree = of[1], tree_of(repo, "HEAD")
    if tree_of(repo, head) != tree:
        return False, f"the merge changed the tree of the pull request's head {head}"
    run = pull_request_run(gh, head)
    if run is None:
        return False, f"no pull request run of CI for {head}"
    name = f"run {run['id']} of the pull request ({head})"
    if run["status"] != "completed" or run["conclusion"] != "success":
        return False, f"{name}: {run['status']}, {run['conclusion']}"
    kept = json.loads(gh.get(f"actions/runs/{int(run['id'])}/artifacts?name={ARTIFACT}{tree}&per_page=100"))
    if not any(item["name"] == f"{ARTIFACT}{tree}" for item in kept["artifacts"]):
        return False, f"{name} does not say that it tested the tree {tree}"
    return True, f"{name} passed on this very tree {tree}"


def limits(env: Mapping[str, str], repo: Path, gh: GitHub) -> Answer:
    if env.get("GITHUB_EVENT_NAME") == "workflow_dispatch":
        return True, "started by hand"
    if env.get("GITHUB_HEAD_REF", "").startswith(RELEASE_BRANCH):
        return True, f"a release pull request ({env['GITHUB_HEAD_REF']})"
    changed = _git(repo, "diff", "--name-only", "--no-renames", "HEAD^1", "HEAD").splitlines()
    hits = [path for path in changed if path in LIMITS_FILES or re.fullmatch(r"constraints[^/]*\.txt", path)]
    if hits:
        return True, f"it changes {', '.join(sorted(hits))}"
    # release.py releases any commit of main whose version has no tag yet: also the pull request
    # that repairs a release commit whose CI failed.
    version = project_version(reader(Git(repo), "HEAD"))
    try:
        gh.get(f"git/ref/tags/v{version}")
    except GitHubError as exc:
        if exc.status != 404:
            raise
        return True, f"v{version} has no tag yet: this commit may become a release"
    return False, f"v{version} is released and no file of the limits is changed"


def answer(ask: Callable[[Mapping[str, str], Path, GitHub], Answer], doubt: bool,
           env: Mapping[str, str], repo: Path, gh: GitHub) -> Answer:
    try:
        return ask(env, repo, gh)
    except Exception as exc:  # whatever went wrong, the run does the whole work
        return doubt, f"{type(exc).__name__}: {str(exc)[:500]}"


def main(env: Mapping[str, str] | None = None, repo: Path | None = None) -> int:
    env = os.environ if env is None else env
    repo = Path.cwd() if repo is None else repo
    gh = GitHub(env.get("GITHUB_REPOSITORY") or DEFAULT_REPO)
    lines = [f"tree={tree_of(repo, 'HEAD')}"]
    for name, ask, doubt in (("tested", tested, False), ("limits", limits, True)):
        value, why = answer(ask, doubt, env, repo, gh)
        lines.append(f"{name}={str(value).lower()}")
        print(f"{lines[-1]} — {why}")
    if output := env.get("GITHUB_OUTPUT"):
        with Path(output).open("a", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
