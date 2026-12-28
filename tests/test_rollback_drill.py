"""tests/e2e/run_rollback_drill_e2e.sh — why its build B may leave nearly all the tests out.

The drill's CHECK=1 of B is a real Phase 1. With the whole suite in B it was a third full run
of pytest in one CI run (27 of the job's 28 minutes); the suite is the CI job `tests`. B keeps a
handful, and that is sound only while all of this holds:

1. no gate of deploy.sh but its pytest reads a tests/test_*.py;
2. the main server's way back to A — the health poll's rollback and «↩️ Откатить версию» —
   runs no tests, so A's whole suite never runs either;
3. what B keeps runs by itself, without the files that are gone;
4. the drill counts what Phase 1 ran, so a B with the whole suite fails it.

Its last phase is the one place where the real deploy.sh asks "GitHub" and believes it: the API is
played on loopback by tests/e2e/mock_github_api.py, held here to what deploy/ci-verdict.py reads.
"""

from __future__ import annotations

import json
import re
import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parents[1]
DEPLOY_SH = ROOT / "scripts" / "deploy.sh"
DRILL = ROOT / "tests" / "e2e" / "run_rollback_drill_e2e.sh"
IMPORTS = re.compile(r"^\s*(?:from|import)\s+(?:tests\.)?([A-Za-z_][A-Za-z0-9_]*)", re.M)


def _code(path: Path) -> list[str]:
    return [line for line in path.read_text(encoding="utf-8").splitlines() if not line.lstrip().startswith("#")]


def _function(text: str, name: str) -> str:
    body = text[text.index(f"\n{name}() {{\n"):]
    return body[: body.index("\n}\n")]


def _kept() -> list[str]:
    names = re.search(r"^B_TESTS=\((.+)\)$", DRILL.read_text(encoding="utf-8"), re.M)
    assert names
    return names.group(1).split()


def test_no_gate_but_pytest_reads_the_test_files() -> None:
    assert not [line for line in _code(DEPLOY_SH) if "tests/" in line or "test_*" in line]
    # What else Phase 1 starts out of the worktree under test: "$WT/<a file of the repo>".
    started = set(re.findall(r"\$(?:WT|\{WT\})\"?/((?:scripts|deploy)/[A-Za-z0-9_./-]+)", "\n".join(_code(DEPLOY_SH))))
    started |= {"scripts/vpn-bot-host-check", "scripts/vpn-bot-ufw-apply", "scripts/vpn-bot-ssh-port"}
    files = [ROOT / name for name in sorted(started) if (ROOT / name).is_file()]
    assert ROOT / "deploy/backend-config-sync.py" in files and ROOT / "scripts/vpn-relay-apply" in files
    for path in files:
        named = [line for line in _code(path) if re.search(r"[\"'/]tests/|open\(.*test_", line)]
        assert not named, (path.name, named)


def test_the_main_servers_way_back_runs_no_tests() -> None:
    text = DEPLOY_SH.read_text(encoding="utf-8")
    calls = [match.start() for match in re.finditer(r"^ *run_checkout_tests$", text, re.M)]
    assert len(calls) == 2, "the relay's deploy and the main server's"
    relay, main = calls
    assert text.index("\nrelay_deploy() {\n") < relay < text.index("\nrequire_tools git sqlite3 flock")
    # The version rollback is over (exit 0) before the deploy's own Phase 1 begins.
    block = text.index('\nif [[ -n "$ROLLBACK_ARCHIVE" ]]; then\n  version_rollback_phase1\n')
    end = text.index("\nfi\n\nstep fetch\n", block)
    assert text[block:end].endswith("\n  exit 0") and block < end < main
    for name in ("rollback", "rollback_now", "version_rollback_phase1"):
        body = _function(text, name)
        assert "run_checkout_tests" not in body and "phase1_pytest" not in body, name
    assert 'step_skip tests "a version rollback goes back to a revision this host ran' in _function(text, "version_rollback_phase1")


def test_what_b_keeps_needs_no_file_that_is_gone() -> None:
    kept = _kept()
    assert "test_optimize_guard.py" in kept, "it guards the very block of main.py the break goes into"
    modules = {path.stem for path in (ROOT / "tests").glob("*.py")}
    needed, look = set(), {Path(name).stem for name in kept} | {"conftest"}
    while look:
        name = look.pop()
        needed.add(name)
        look |= set(IMPORTS.findall((ROOT / "tests" / f"{name}.py").read_text(encoding="utf-8"))) & modules - needed
    gone = {name for name in needed if name.startswith("test_")} - {Path(name).stem for name in kept}
    assert not gone, f"B does not have {sorted(gone)}"


def test_the_drill_counts_the_tests_phase1_ran() -> None:
    text = DRILL.read_text(encoding="utf-8")
    assert "\nB_TESTS_MAX=200\n" in text
    check, count = text.index("redeploy check CHECK=1"), text.index("(( total > 0 && total < B_TESTS_MAX ))")
    assert text.index("ls-files -z -- 'tests/test_*.py'") < check < count < text.index('redeploy drill)"')


def _load(path: Path, name: str) -> ModuleType:
    spec = spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_the_first_deploys_get_no_verdict_and_the_last_one_a_green_one() -> None:
    text = DRILL.read_text(encoding="utf-8")
    assert "\nORIGIN=/var/tmp/rollback-drill-origin.git\n" in text and 'remote set-url origin "$ORIGIN"' in text
    check, github = text.index("redeploy check CHECK=1"), text.index("remote set-url origin git@github.com:Egor051/vpnbot.git")
    pending, green = text.index('rc="$(redeploy pending)"'), text.index('rc="$(redeploy green)"')
    assert check < text.index('rc="$(redeploy deploy)"') < github < pending < green
    assert "origin is not a repository on github.com: CI has no verdict" in text[check:github]
    assert "FORCE_TESTS" not in text and "DEPLOY_SELFTEST" not in text, "the deploy is a real one"
    after = text[green:]
    for proof in ("DEPLOY OK", "CI green: run 4242, commit ${C:0:12}", r"\[deploy:tests total=", "smoke: OK in", "taskset -c 0"):
        assert proof in after, proof


def test_the_played_github_answers_as_the_real_one_is_read(tmp_path: Path) -> None:
    mock = _load(ROOT / "tests" / "e2e" / "mock_github_api.py", "mock_github_api_drill")
    tool = _load(ROOT / "deploy" / "ci-verdict.py", "ci_verdict_drill")
    assert (f"https://{mock.NAME}", mock.RUNS.rsplit("/", 2)[1]) == (tool.API, tool.WORKFLOW)
    for status, conclusion in (("in_progress", None), ("completed", "success")):
        mock.say(tmp_path, "a" * 40, status, conclusion)
        run = tool.pick_run(json.loads((tmp_path / "runs.json").read_text(encoding="utf-8")), mock.REPO, "a" * 40)
        assert run is not None and (run["id"], run["status"], run["conclusion"]) == (4242, status, conclusion)
