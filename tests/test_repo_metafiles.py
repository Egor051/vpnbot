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
    for target in ("lint", "typecheck", "typecheck-scripts", "shellcheck", "audit", "test-rss"):
        assert re.search(rf"^\s*(?:run:\s*)?make {re.escape(target)}\s*$", workflow, re.M), f"ci.yml never runs `make {target}`"
    assert "python -m mypy" not in workflow, "ci.yml restates a mypy command — call `make typecheck` instead"
    makefile = MAKEFILE.read_text(encoding="utf-8")
    check = re.search(r"^check:(.*)$", makefile, re.M)
    assert check is not None
    for target in ("lint", "typecheck", "typecheck-scripts", "shellcheck", "test", "audit"):
        assert target in check.group(1).split(), f"`make check` does not run {target}"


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
