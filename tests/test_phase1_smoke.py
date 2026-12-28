"""deploy/phase1-smoke.py: does the new version load on this host? (deploy.sh ``phase1_smoke``)

On small checkouts under tmp_path. The bot's own 379 modules are imported by the rollback drill
(tests/e2e/run_rollback_drill_e2e.sh), on a machine of its own: next to this suite they would add
200 MB to the memory of Phase 1's tests.
"""

from __future__ import annotations

import subprocess
import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "deploy" / "phase1-smoke.py"

pytestmark = pytest.mark.timeout(60)


def _load() -> ModuleType:
    spec = spec_from_file_location("phase1_smoke_tool", TOOL)
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


tool = _load()


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    root = tmp_path / "wt"
    for package in tool.RUNTIME_PACKAGES:
        (root / package).mkdir(parents=True)
        (root / package / "__init__.py").write_text("", encoding="utf-8")
    (root / "bot" / "handlers").mkdir()
    (root / "bot" / "handlers" / "menu.py").write_text("from services import keys\nassert keys.READY\n", encoding="utf-8")
    (root / "services" / "keys.py").write_text("READY = True\n", encoding="utf-8")
    (root / "main.py").write_text("import bot.handlers.menu\nif __name__ == '__main__':\n    raise SystemExit('started')\n", encoding="utf-8")
    (root / "init_db.py").write_text("import db\n", encoding="utf-8")
    return root


def _smoke(*args: str) -> tuple[int, str]:
    """(exit code, the last line of the output) — as deploy.sh reads it, with an empty environment."""
    done = subprocess.run([sys.executable, "-I", str(TOOL), *args], capture_output=True, text=True, timeout=50, check=False, env={})
    return done.returncode, (done.stdout.strip().splitlines() or [""])[-1]


def test_the_packages_are_all_of_the_bots() -> None:
    """A new top-level package is part of the smoke, or this fails."""
    tracked = subprocess.run(["git", "ls-files", "*.py"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()
    top = {name.split("/")[0] for name in tracked if "/" in name}
    assert top - {"tests", "scripts", "deploy", "docs"} == set(tool.RUNTIME_PACKAGES)
    assert {name for name in tracked if "/" not in name} == set(tool.RUNTIME_FILES)


def test_every_module_is_imported_once_under_its_own_name(checkout: Path) -> None:
    names = tool.module_names(checkout)
    assert len(names) == len(set(names))
    assert {"bot", "bot.handlers.menu", "services.keys", "main", "init_db"} <= set(names)
    rc, said = _smoke("imports", str(checkout))
    assert rc == 0, said
    assert said.startswith(f"{len(names)} modules load in ") and said.endswith(" MB")


def test_a_module_that_does_not_import_fails_with_its_name(checkout: Path) -> None:
    (checkout / "services" / "keys.py").write_text("import no_such_wheel\n", encoding="utf-8")
    rc, said = _smoke("imports", str(checkout))
    assert rc == 1
    assert "services.keys (ModuleNotFoundError: No module named 'no_such_wheel')" in said
    assert "bot.handlers.menu (" in said and "main (" in said, "and what depends on it"


@pytest.mark.parametrize(("source", "shown"), [
    pytest.param("raise SystemExit('PYTHONOPTIMIZE')", "warp.late (SystemExit: PYTHONOPTIMIZE)", id="exits_at_import"),
    pytest.param("raise OSError('a\\nb')", "warp.late (OSError: a b)", id="a_message_of_two_lines"),
])
def test_any_way_out_of_an_import_is_a_failure(checkout: Path, source: str, shown: str) -> None:
    (checkout / "warp" / "late.py").write_text(source + "\n", encoding="utf-8")
    rc, said = _smoke("imports", str(checkout))
    assert rc == 1 and shown in said


def test_a_syntax_error_stops_before_any_import(checkout: Path) -> None:
    (checkout / "utils" / "broken.py").write_text("def f(:\n", encoding="utf-8")
    rc, said = _smoke("imports", str(checkout))
    assert (rc, said) == (1, "1 of 14 packages fail: utils")


def test_many_failures_are_cut(checkout: Path) -> None:
    for n in range(9):
        (checkout / "warp" / f"m{n}.py").write_text("raise ValueError('x' * 5000)\n", encoding="utf-8")
    rc, said = _smoke("imports", str(checkout))
    assert rc == 1 and said.endswith(" and 4 more") and said.startswith("9 of ") and len(said) < 1400


def test_a_checkout_without_a_package_fails(checkout: Path) -> None:
    (checkout / "init_db.py").unlink()
    assert _smoke("imports", str(checkout)) == (1, "the checkout has no init_db.py")


def test_a_relays_helpers_are_only_parsed(tmp_path: Path) -> None:
    (tmp_path / "good").write_text("#!/usr/bin/python3 -I\nimport no_such_module\nraise SystemExit(3)\n", encoding="utf-8")
    (tmp_path / "bad").write_text("def f(:\n", encoding="utf-8")
    rc, said = _smoke("compile", str(tmp_path), "good")
    assert rc == 0 and said.startswith("1 helpers load in ")
    rc, said = _smoke("compile", str(tmp_path), "good", "bad", "gone")
    assert rc == 1 and said.startswith("2 of 3 helpers fail: bad (SyntaxError: ") and "gone (FileNotFoundError" in said
    assert sorted(p.name for p in tmp_path.iterdir()) == ["bad", "good"], "nothing is written next to them"


def test_it_says_how_it_is_called() -> None:
    assert _smoke()[0] == 2 and _smoke("imports")[0] == 2 and _smoke("run", "x")[0] == 2
