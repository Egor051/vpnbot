"""Repository metafiles stay consistent with each other (zone Z12 of the audit).

What CI enforces is spread over pyproject.toml, the Makefile, the workflow and the
dependency files. Each test here pins one place where two of them must agree, so a
drift fails here with a message that names both sides, instead of a gate quietly
checking less than it claims.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CI = ROOT / ".github" / "workflows" / "ci.yml"
MAKEFILE = ROOT / "Makefile"
# Installed by deploy.sh from deploy/run-mtproxy-managed into the checkout and
# .gitignore'd there: a runtime copy, not a source (see .gitignore).
RUNTIME_COPIES = frozenset({"scripts/run-mtproxy-managed"})


def _first_line(path: Path) -> str:
    with path.open("rb") as handle:
        return handle.readline(256).decode("utf-8", "replace")


def _python_helpers_on_disk() -> set[str]:
    found: set[str] = set()
    for top in ("scripts", "deploy"):
        for path in (ROOT / top).rglob("*"):
            rel = path.relative_to(ROOT).as_posix()
            if not path.is_file() or path.suffix or rel in RUNTIME_COPIES:
                continue
            line = _first_line(path)
            if line.startswith("#!") and "python" in line:
                found.add(rel)
    return found


def _ruff_extend_include() -> list[str]:
    with (ROOT / "pyproject.toml").open("rb") as handle:
        return list(tomllib.load(handle)["tool"]["ruff"]["extend-include"])


def test_every_python_root_helper_is_in_the_lint_and_type_gates() -> None:
    """The helpers have no .py extension: `ruff check .` and MYPY_PATHS skip them
    unless pyproject.toml lists them (make typecheck-scripts reads the same list)."""
    listed = set(_ruff_extend_include())
    on_disk = _python_helpers_on_disk()
    assert on_disk, "no Python helpers found under scripts/ and deploy/"
    missing = sorted(on_disk - listed)
    assert not missing, f"add these to [tool.ruff] extend-include in pyproject.toml: {missing}"
    stale = sorted(listed - on_disk)
    assert not stale, f"not a Python helper (bash, renamed or removed) — drop from extend-include: {stale}"


def test_the_helper_list_has_no_duplicates_and_unique_module_names() -> None:
    """mypy --scripts-are-modules names each helper after its file: two helpers
    with one basename would collide."""
    listed = _ruff_extend_include()
    assert len(listed) == len(set(listed))
    names = [Path(entry).name for entry in listed]
    assert len(names) == len(set(names)), sorted(n for n in names if names.count(n) > 1)


def test_ci_runs_the_gates_through_the_makefile() -> None:
    """One definition per gate: the workflow calls the Makefile, never restates it."""
    workflow = CI.read_text(encoding="utf-8")
    for target in ("lint", "typecheck", "typecheck-scripts", "shellcheck", "audit", "audit-dev", "test-rss"):
        assert re.search(rf"^\s*(?:run:\s*)?make {re.escape(target)}\s*$", workflow, re.M), f"ci.yml never runs `make {target}`"
    assert "python -m mypy" not in workflow, "ci.yml restates a mypy command — call `make typecheck` instead"
    makefile = MAKEFILE.read_text(encoding="utf-8")
    check = re.search(r"^check:(.*)$", makefile, re.M)
    assert check is not None
    for target in ("lint", "typecheck", "typecheck-scripts", "shellcheck", "test", "audit", "audit-dev"):
        assert target in check.group(1).split(), f"`make check` does not run {target}"


def _jobs() -> dict[str, str]:
    """ci.yml's jobs, the text of each."""
    text = CI.read_text(encoding="utf-8")
    parts = re.split(r"^  ([a-z0-9-]+):\n", text[text.index("\njobs:\n") + len("\njobs:\n"):], flags=re.M)
    return dict(zip(parts[1::2], parts[2::2], strict=True))


def _job(name: str) -> str:
    return _jobs()[name]


NOT_TESTED = "!cancelled() && needs.already-tested.outputs.tested != 'true'"
LIMITS = f"{NOT_TESTED} && needs.already-tested.outputs.limits != 'false'"


def _condition(job: str) -> str | None:
    """The job's own `if:` (a step's is indented deeper)."""
    found = re.findall(r"^    if: (?:\$\{\{ )?(.+?)(?: \}\})?$", job, re.M)
    assert len(found) <= 1, found
    return found[0] if found else None


def test_every_heavy_job_is_left_out_only_when_the_tree_is_tested() -> None:
    """A broken first job has no outputs: `!= 'true'` and `!= 'false'` run everything then, and
    `!cancelled()` runs it although a job it needs has failed."""
    jobs = _jobs()
    assert {"already-tested", "dependency-audit", "tests", "phase1-rss", "restore-e2e"} <= set(jobs)
    for name, job in jobs.items():
        needs = re.findall(r"^    needs: \[(.+)\]$", job, re.M)
        if name in {"already-tested", "dependency-audit"}:
            assert needs == [] and _condition(job) is None, name
        elif name == "restore-e2e":  # its input is setup-e2e's backup: no backup, no job
            assert needs == ["setup-e2e"]
            assert _condition(job) == "!cancelled() && needs.setup-e2e.result == 'success'"
        else:
            assert needs == ["already-tested"], name
            assert _condition(job) == (LIMITS if name in {"phase1-rss", "phase1-oom-e2e"} else NOT_TESTED), name


def test_the_first_job_can_only_read_and_never_decides_the_result() -> None:
    job = _job("already-tested")
    assert "\n    continue-on-error: true\n" in job
    assert "\n    permissions:\n      contents: read\n      actions: read" in job and ": write" not in job
    assert "fetch-depth: 2\n" in job, "HEAD^2 and its tree"
    assert "python3 scripts/ci_plan.py\n" in job
    for output in ("tested", "limits"):
        assert f"      {output}: ${{{{ steps.plan.outputs.{output} }}}}\n" in job
    # What the push after the merge looks for: scripts/ci_plan.py ARTIFACT.
    record = job[job.index("      - name: Keep the tree"):]
    assert "        if: github.event_name == 'pull_request'\n" in record
    assert "          name: tested-tree-${{ steps.plan.outputs.tree }}\n" in record
    assert 'ARTIFACT = "tested-tree-"\n' in (ROOT / "scripts" / "ci_plan.py").read_text(encoding="utf-8")


def test_an_ordinary_pull_request_runs_the_whole_suite_once() -> None:
    """The second full run, in one process, is phase1-rss's: only when scripts/ci_plan.py asks."""
    full = {
        name: re.findall(r"^(?!\s*#).*(?:python -m pytest\b|make test(?:-rss)?$).*", job, re.M) for name, job in _jobs().items()
    }
    assert {name: len(runs) for name, runs in full.items() if runs} == {"tests": 1, "phase1-rss": 1}


def test_coverage_floors_are_the_same_in_ci_and_the_makefile() -> None:
    makefile = MAKEFILE.read_text(encoding="utf-8")
    workflow = CI.read_text(encoding="utf-8")
    make_floors = {name.lower(): int(value) for name, value in re.findall(r"^FLOOR_([A-Z]+)\s*=\s*(\d+)\s*$", makefile, re.M)}
    ci_floors = {layer: int(value) for layer, value in re.findall(r"--include='([a-z_]+)/\*' --fail-under=(\d+)", workflow)}
    assert make_floors, "no FLOOR_* in the Makefile"
    assert make_floors == ci_floors, f"Makefile {make_floors} != ci.yml {ci_floors}"
    total_make = re.findall(r"--cov-fail-under=(\d+)", makefile)
    total_ci = re.findall(r"--cov-fail-under=(\d+)", workflow)
    assert total_make and set(total_make) == set(total_ci), (total_make, total_ci)
    workers = re.search(r"^PYTEST_WORKERS = (-n .+)$", makefile, re.M)
    assert workers and f" {workers.group(1)}\n" in _job("tests"), "`make test` runs the suite as CI does"


def _lint_venv_recipe() -> str:
    makefile = MAKEFILE.read_text(encoding="utf-8")
    match = re.search(r"^lint-venv:\n((?:\t.*\n)+)", makefile, re.M)
    assert match is not None, "no lint-venv target in the Makefile"
    return match.group(1)


def test_the_lint_venv_installs_ruff_by_hash() -> None:
    """CI lints through `make lint`; its ruff wheel is checked like every other
    package CI installs, against constraints-dev-hashed.txt."""
    recipe = _lint_venv_recipe()
    assert "--require-hashes" in recipe and "--no-deps" in recipe
    assert "-c $(LINT_PIN_FILE) ruff" not in recipe, "ruff installed by name, without a hash"


@pytest.mark.skipif(shutil.which("make") is None, reason="make is not installed on this host")
def test_the_lint_venv_never_deletes_what_is_not_its_venv(tmp_path: Path) -> None:
    """The rebuild starts with rm -rf "$(LINT_VENV)": `make lint LINT_VENV=bot`
    (or an absolute path, or one with ..) must refuse instead. Run in a copy of the
    Makefile under tmp_path, with python3 stubbed, so a regression can delete only
    the sandbox and never reaches PyPI."""
    for name in ("Makefile", "requirements-dev.txt", "constraints-dev-hashed.txt"):
        shutil.copy(ROOT / name, tmp_path / name)
    keep = tmp_path / "bot" / "keep.py"
    keep.parent.mkdir()
    keep.write_text("x = 1\n", encoding="utf-8")
    stub = tmp_path / "stub-bin"
    stub.mkdir()
    for tool in ("python3", "python"):
        (stub / tool).write_text("#!/bin/sh\nexit 97\n", encoding="utf-8")
        (stub / tool).chmod(0o755)
    env = {**os.environ, "PATH": f"{stub}{os.pathsep}{os.environ.get('PATH', '')}"}
    for venv in ("bot", "/nonexistent/vpn-bot-test/venv", "../outside", "."):
        proc = subprocess.run(  # noqa: S603 — fixed argv, sandboxed in tmp_path
            ["make", "-s", "-C", str(tmp_path), "lint-venv", f"LINT_VENV={venv}"],  # noqa: S607
            env=env, capture_output=True, text=True, timeout=60, check=False,
        )
        assert proc.returncode != 0, (venv, proc.stdout, proc.stderr)
        assert "LINT_VENV" in proc.stderr or "not a venv" in proc.stderr, (venv, proc.stderr)
    assert keep.read_text(encoding="utf-8") == "x = 1\n"


# ── dependency files ──────────────────────────────────────────────────────────
_PIN_LINE = re.compile(r"^([A-Za-z0-9._-]+)(?:\[[^\]]*\])?==([^\s\;]+)", re.M)


def _pins(name: str) -> dict[str, str]:
    return {pkg.lower(): ver for pkg, ver in _PIN_LINE.findall((ROOT / name).read_text(encoding="utf-8"))}


def _sync_constraints_module() -> object:
    import importlib.machinery
    import importlib.util

    loader = importlib.machinery.SourceFileLoader("sync_constraints", str(ROOT / "scripts" / "sync-constraints.py"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def test_sync_constraints_keeps_a_pin_that_has_extras() -> None:
    """pip-compile writes `pkg[extra]==ver`: such a package must reach constraints.txt,
    the set pip-audit checks, instead of being dropped by the parser."""
    module = _sync_constraints_module()
    hashed = (
        "cachecontrol[filecache]==0.14.4 \\\n    --hash=sha256:00\n"
        'colorama==0.4.6 ; sys_platform == "win32" \\\n    --hash=sha256:01\n'
        "idna==3.18 \\\n    --hash=sha256:02\n"
    )
    pins = module.parse_pins(hashed)  # type: ignore[attr-defined]
    assert pins == {"cachecontrol": "0.14.4", "colorama": "0.4.6", "idna": "3.18"}
    assert "cachecontrol==0.14.4\n" in module.render(pins)  # type: ignore[attr-defined]


def test_the_dev_set_pins_the_runtime_packages_at_their_production_versions() -> None:
    """The two hashed files are compiled separately. CI and deploy.sh Phase 1 install
    the runtime set and then the dev set over it: a runtime package pinned to another
    version in the dev set means the tests run against a version production does not."""
    runtime, dev = _pins("constraints-hashed.txt"), _pins("constraints-dev-hashed.txt")
    differ = {pkg: (ver, dev.get(pkg)) for pkg, ver in runtime.items() if dev.get(pkg) != ver}
    assert not differ, f"runtime pin (production, dev set): {differ} — run make update-hashes"


def test_every_direct_dev_pin_is_the_hashed_one() -> None:
    """requirements-dev.txt is what a human edits; constraints-dev-hashed.txt is what
    is installed. `make lint` reads the ruff pin from the first and installs the
    second, so they must name the same versions."""
    wanted, hashed = _pins("requirements-dev.txt"), _pins("constraints-dev-hashed.txt")
    assert wanted
    differ = {pkg: (ver, hashed.get(pkg)) for pkg, ver in wanted.items() if hashed.get(pkg) != ver}
    assert not differ, f"requirements-dev.txt vs constraints-dev-hashed.txt: {differ} — run make update-hashes"


def test_the_hashed_files_were_generated_by_make_update_hashes_under_python_312() -> None:
    for name in ("constraints-hashed.txt", "constraints-dev-hashed.txt"):
        head = (ROOT / name).read_text(encoding="utf-8")[:400]
        assert "autogenerated by pip-compile with Python 3.12" in head, name
        assert "#    make update-hashes" in head, name


def test_the_dev_set_pins_a_pip_its_pip_compile_runs_with() -> None:
    """pip-tools 7.6.0 next to pip 26.2.1 crashed in make_requirement_preparer: the
    dev set must pin a pip that its own pip-tools accepts, or `make update-hashes`
    cannot run in the environment it is documented for."""
    importlib_metadata = pytest.importorskip("importlib.metadata")
    requirements = pytest.importorskip("packaging.requirements")
    pins = _pins("constraints-dev-hashed.txt")
    try:
        installed = importlib_metadata.version("pip-tools")
    except importlib_metadata.PackageNotFoundError:
        pytest.skip("pip-tools is not installed here (the runtime venv)")
    if installed != pins["pip-tools"]:
        pytest.skip(f"installed pip-tools {installed} is not the pinned {pins['pip-tools']}")
    for line in importlib_metadata.requires("pip-tools") or []:
        req = requirements.Requirement(line)
        if req.name.lower() != "pip" or (req.marker is not None and not req.marker.evaluate({"extra": ""})):
            continue
        assert req.specifier.contains(pins["pip"], prereleases=True), (
            f"pip-tools {installed} requires {req}, the dev set pins pip=={pins['pip']}"
        )


# ── workflows ─────────────────────────────────────────────────────────────────
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))


def _steps(text: str) -> list[str]:
    """The workflow split into its steps (each from `- name:`/`- uses:` to the next)."""
    return re.split(r"\n(?=\s+- (?:name|uses):)", text)


def test_every_action_is_pinned_by_commit_sha_with_its_version() -> None:
    for workflow in WORKFLOWS:
        for line in workflow.read_text(encoding="utf-8").splitlines():
            if "uses:" not in line or line.lstrip().startswith("#"):
                continue
            assert re.search(r"uses: [\w.-]+/[\w./-]+@[0-9a-f]{40} # v\d+(?:\.\d+)*\s*$", line), f"{workflow.name}: {line.strip()}"


def test_no_checkout_leaves_the_token_in_git_config() -> None:
    """actions/checkout keeps GITHUB_TOKEN in .git/config unless told not to; no
    step after it needs it (the release job's gh reads GH_TOKEN from its env)."""
    for workflow in WORKFLOWS:
        for step in _steps(workflow.read_text(encoding="utf-8")):
            if "uses: actions/checkout@" in step:
                assert "persist-credentials: false" in step, f"{workflow.name}: {step.strip()[:120]}"


def test_no_workflow_installs_anything_unhashed_before_the_hashed_sets() -> None:
    for workflow in WORKFLOWS:
        text = workflow.read_text(encoding="utf-8")
        assert "pip install --upgrade pip" not in text, workflow.name
        for command in re.findall(r"pip install [^\n]*", text):
            assert "--require-hashes" in command, f"{workflow.name}: {command}"


def test_a_push_to_main_never_cancels_the_run_of_the_commit_before() -> None:
    """With cancel-in-progress off a group still holds one waiting run, and the next arrival
    cancels it: in a group shared by all of main, commits merged within minutes got no CI
    result (2026-12-23), and a release commit without one is never released."""
    text = CI.read_text(encoding="utf-8")
    assert "cancel-in-progress: ${{ github.event_name == 'pull_request' }}" in text
    assert "group: ${{ github.workflow }}-${{ github.event_name == 'pull_request' && github.ref || github.sha }}" in text


def test_the_release_workflow_publishes_only_a_version_tag() -> None:
    """install.sh installs GitHub's "latest" release, which this workflow creates."""
    text = (ROOT / ".github" / "workflows" / "release-installer.yml").read_text(encoding="utf-8")
    assert re.search(r"^permissions:\n  contents: read$", text, re.M)
    assert text.count("contents: write") == 1
    assert r"^v[0-9]+\.[0-9]+\.[0-9]+$" in text
    assert "ref: refs/tags/${{ github.event.inputs.tag || github.ref_name }}" in text
    validate = text.index("Refuse anything but a vMAJOR.MINOR.PATCH tag")
    assert validate < text.index("uses: actions/checkout@") < text.index("gh release create")
    for line in text.splitlines():
        if line.strip().startswith(("run:", "gh ", "if ", "printf ")):
            assert "${{" not in line, f"expression expanded into a shell line: {line.strip()}"


RELEASE = ROOT / ".github" / "workflows" / "release.yml"
RELEASE_INSTALLER = ROOT / ".github" / "workflows" / "release-installer.yml"


def _shell_lines(text: str) -> list[str]:
    """Every line of every `run:`, the one-line ones and the `run: |` blocks."""
    lines: list[str] = []
    block: int | None = None  # the indent of the open block's `run:`
    for line in text.splitlines():
        indent = len(line) - len(line.lstrip())
        if block is not None and (not line.strip() or indent > block):
            lines.append(line.strip())
            continue
        block = None
        if match := re.match(r"\s*(?:- )?run: (.*)", line):
            if match.group(1) in {"|", ">"}:
                block = indent
            else:
                lines.append(match.group(1))
    return [line for line in lines if line]


def test_the_release_workflows_expand_nothing_into_the_shell() -> None:
    """A tag, a branch or an input reaches a script through env, never as its text."""
    for workflow in (RELEASE, RELEASE_INSTALLER):
        lines = _shell_lines(workflow.read_text(encoding="utf-8"))
        assert lines, workflow.name
        assert not [line for line in lines if "${{" in line], workflow.name


def test_the_release_workflow_writes_in_one_job_and_needs_no_secret() -> None:
    text = RELEASE.read_text(encoding="utf-8")
    assert re.search(r"^permissions:\n  contents: read$", text, re.M)
    assert re.findall(r"^ +([a-z-]+): write$", text, re.M) == ["contents"]
    decide, publish = text.split("\n  publish:\n")
    assert "contents: write" not in decide and "contents: write" in publish
    assert "if: needs.decide.outputs.publish == 'true'" in publish
    assert "secrets." not in text


def test_the_release_workflow_follows_ci_of_main_and_runs_only_mains_code() -> None:
    """workflow_run has this repository's rights: the commit CI tested is read, never run."""
    text = RELEASE.read_text(encoding="utf-8")
    assert re.search(r"^name: CI$", CI.read_text(encoding="utf-8"), re.M)
    assert "  workflow_run:\n    workflows: [CI]\n    types: [completed]\n    branches: [main]\n" in text
    checkouts = [step for step in _steps(text) if "uses: actions/checkout@" in step]
    assert len(checkouts) == 2
    for step in checkouts:
        assert not re.search(r"^\s+(?:ref|repository):", step, re.M), step
        assert "fetch-depth: 0" in step  # the first-parent line of main, all of it
    assert [line.split(" --")[0] for line in _shell_lines(text)] == [
        "python3 scripts/release.py decide", "python3 scripts/release.py publish",
    ]
    for name in ("event", "conclusion", "head_branch", "head_repository.full_name", "head_sha"):
        assert re.search(rf"^          RUN_[A-Z]+: \$\{{\{{ github\.event\.workflow_run\.{re.escape(name)} \}}\}}$", text, re.M), name


def test_one_release_at_a_time_and_none_is_thrown_out_of_the_queue() -> None:
    text = RELEASE.read_text(encoding="utf-8")
    assert re.search(r"^concurrency:\n  group: release\n  cancel-in-progress: false\n  queue: max$", text, re.M)
    # A group shared with the spare workflow would let the two cancel each other.
    assert "group: release-installer-" in RELEASE_INSTALLER.read_text(encoding="utf-8")


def test_a_release_run_by_hand_is_a_dry_one_unless_asked_otherwise() -> None:
    dry_run = re.search(r"^      dry_run:\n((?:        .*\n)+)", RELEASE.read_text(encoding="utf-8"), re.M)
    assert dry_run and "default: true" in dry_run.group(1) and "type: boolean" in dry_run.group(1)


def test_the_installer_files_are_built_in_one_place() -> None:
    text = RELEASE_INSTALLER.read_text(encoding="utf-8")
    assert "python3 tools/scripts/release.py installer --repo tag --rev HEAD --out dist" in text
    assert text.index("release.py installer") < text.index("gh release create")
    for workflow in (RELEASE, RELEASE_INSTALLER):
        shell = "\n".join(_shell_lines(workflow.read_text(encoding="utf-8")))
        assert "bash -n" not in shell and "sha256sum" not in shell, workflow.name


def test_the_agents_are_told_how_to_release() -> None:
    for guide in ("CLAUDE.md", "AGENTS.md"):
        assert "docs/releasing.ru.md" in (ROOT / guide).read_text(encoding="utf-8"), guide


# --------------------------------------------------------------------------- #
# What a reporter or a contributor reads in .github/ and CODE_OF_CONDUCT.md.
# --------------------------------------------------------------------------- #
GITHUB = ROOT / ".github"


def _checkboxes(path: Path, heading: str) -> list[str]:
    text = path.read_text(encoding="utf-8")
    match = re.search(rf"^## {re.escape(heading)}\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    assert match, f"{path.name}: no ## {heading}"
    return re.findall(r"^- \[ \] (.+)$", match.group(1), re.M)


def test_the_security_policy_supports_what_install_sh_installs() -> None:
    """install.sh installs the latest release and a relay deploys it: a policy that
    supports only `main` leaves every installed host out of it."""
    policy = (GITHUB / "SECURITY.md").read_text(encoding="utf-8")
    supported = re.search(r"^## Supported Versions\n(.*?)(?=^## )", policy, re.M | re.S)
    assert supported
    assert "latest release" in supported.group(1) and "`main`" in supported.group(1)
    assert "releases/latest" in (ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")


def test_the_security_contact_works_while_private_reporting_is_off() -> None:
    """The advisory form exists only while private vulnerability reporting is on; the
    contact link and the policy must give a reporter a way in either way."""
    config = (GITHUB / "ISSUE_TEMPLATE" / "config.yml").read_text(encoding="utf-8")
    assert re.search(r"url: https://github\.com/Egor051/vpnbot/security/policy$", config, re.M)
    policy = (GITHUB / "SECURITY.md").read_text(encoding="utf-8")
    assert "Report a vulnerability" in policy and "if it is not offered" in policy
    assert "open a minimal public issue asking for a private security contact" in policy


def test_the_security_scope_names_the_privileged_surfaces() -> None:
    scope = re.search(r"^## Scope\n(.*?)(?=^## )", (GITHUB / "SECURITY.md").read_text(encoding="utf-8"), re.M | re.S)
    assert scope
    for term in ("TOTP", "hy2_auth/", "subscription_server/", "relay agent", "deploy/helpers/", "Cloudflare", "install.sh", "supply chain"):
        assert term in scope.group(1), f"SECURITY.md scope omits {term!r}"


def test_the_templates_offer_the_same_areas_and_every_subsystem() -> None:
    areas = _checkboxes(GITHUB / "pull_request_template.md", "Affected Areas")
    for template in ("bug_report.md", "feature_request.md"):
        assert _checkboxes(GITHUB / "ISSUE_TEMPLATE" / template, "Affected Area") == areas, template
    for area in ("L4 relay / relay agent", "Subscription endpoint", "Setup wizard / root helpers", "CI/dependencies/tests"):
        assert area in areas
    hardening = " ".join(_checkboxes(GITHUB / "ISSUE_TEMPLATE" / "security_hardening.md", "Security Area"))
    for term in ("TOTP", "relay", "Root helpers", "Cloudflare", "Supply chain"):
        assert term in hardening, f"security_hardening.md omits {term!r}"


def test_the_code_of_conduct_says_how_to_reach_the_maintainer() -> None:
    """GitHub has no private messages: "a private contact via GitHub" named no way at all."""
    enforcement = re.search(
        r"^## Enforcement\n(.*?)(?=^## )", (ROOT / "CODE_OF_CONDUCT.md").read_text(encoding="utf-8"), re.M | re.S
    )
    assert enforcement
    text = enforcement.group(1)
    assert "private contact with the maintainer via GitHub" not in text
    assert "Code of conduct: private contact requested" in text and "Report content" in text


def _ignored(paths: list[str]) -> dict[str, bool]:
    """Whether .gitignore ignores each path (tracked or not, existing or not)."""
    git = shutil.which("git")
    if git is None or not (ROOT / ".git").exists():
        pytest.skip("needs git and a checkout")
    result = subprocess.run(
        [git, "-C", str(ROOT), "check-ignore", "--no-index", "-v", "-n", "--", *paths],
        capture_output=True, text=True, check=False, timeout=30,
    )
    assert result.returncode in (0, 1), result.stderr
    verdict: dict[str, bool] = {}
    for line in result.stdout.splitlines():
        source, _, path = line.partition("\t")
        pattern = source.split(":", 2)[2] if source.count(":") >= 2 else ""
        verdict[path] = bool(pattern) and not pattern.startswith("!")
    assert set(verdict) == set(paths), result.stdout
    return verdict


def test_gitignore_keeps_data_gitkeep_and_ignores_the_runtime_data() -> None:
    verdict = _ignored(["data/.gitkeep", "data/vpn.db", "data/vpn.db-wal", "data/backup/x.tar", "logs/bot.log"])
    assert verdict == {
        "data/.gitkeep": False,
        "data/vpn.db": True,
        "data/vpn.db-wal": True,
        "data/backup/x.tar": True,
        "logs/bot.log": True,
    }


def test_gitignore_hides_no_source_directory_below_the_root() -> None:
    sources = [
        "tests/data/fixture.json",
        "services/backups/__init__.py",
        "deploy/host/lib/helper.sh",
        "bot/logs/view.py",
        "deploy/relay/tmp/notes.md",
        "scripts/build/step.sh",
        "docs/cover/page.md",
        "deploy/env/units.list",
        "adapters/target/x.py",
    ]
    hidden = sorted(path for path, ignored in _ignored(sources).items() if ignored)
    assert not hidden, f".gitignore hides sources: {hidden}"


def test_gitignore_hides_secrets_anywhere() -> None:
    secrets = [".env", "deploy/.env.relay", "id_ed25519", "deploy/relay/id_rsa", "x.pem", "x.key", "x.ppk", "data/vpn.db"]
    shown = sorted(path for path, ignored in _ignored(secrets).items() if not ignored)
    assert not shown, f".gitignore lets secrets through: {shown}"


def _changelog_sections() -> list[tuple[str, list[str]]]:
    sections: list[tuple[str, list[str]]] = []
    for line in (ROOT / "CHANGELOG.md").read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            sections.append((line, []))
        elif line.startswith("### ") and sections:
            sections[-1][1].append(line[4:].strip())
    return sections


def test_each_changelog_release_has_each_subsection_once() -> None:
    sections = _changelog_sections()
    assert sections[0][0] == "## [Unreleased]"
    for heading, subsections in sections:
        repeated = sorted({name for name in subsections if subsections.count(name) > 1})
        assert not repeated, f"{heading}: repeated subsections {repeated}"
    order = ["Added", "Changed", "Deprecated", "Removed", "Security", "Fixed"]
    unreleased = sections[0][1]
    assert unreleased == sorted(unreleased, key=order.index), f"[Unreleased] order: {unreleased}"


def test_the_unreleased_heading_links_the_changes_since_the_last_release() -> None:
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    latest = re.search(r"^## \[(\d+\.\d+\.\d+)\]", text, re.M)
    assert latest
    assert f"[Unreleased]: https://github.com/Egor051/vpnbot/compare/v{latest.group(1)}...HEAD" in text


def test_mypy_ignores_missing_imports_only_of_untyped_packages() -> None:
    """aiogram, aiosqlite, aiohttp and magic_filter ship py.typed; listing them under
    ignore_missing_imports did nothing but would hide the day one stops being typed."""
    import importlib.util

    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    ignored = [
        module.removesuffix(".*")
        for override in config["tool"]["mypy"].get("overrides", [])
        if override.get("ignore_missing_imports")
        for module in ([override["module"]] if isinstance(override["module"], str) else override["module"])
    ]
    assert ignored, "no ignore_missing_imports override: drop this test with the last one"
    for module in ignored:
        spec = importlib.util.find_spec(module)
        if spec is None or spec.origin is None:
            pytest.skip(f"{module} is not installed here")
        assert not (Path(spec.origin).parent / "py.typed").exists(), (
            f"{module} is typed (py.typed): take it out of ignore_missing_imports in pyproject.toml"
        )


def test_the_timeout_comment_names_no_test_that_is_no_longer_slow() -> None:
    """The comment sized the 120 s ceiling on a "~30s dead-port poll" that a stubbed
    sleep has since made instant; it now says how to measure instead of a number."""
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "~30s dead-port poll" not in text
    assert "--durations" in text
