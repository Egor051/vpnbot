"""No program of this repo runs under ``python -O`` / PYTHONOPTIMIZE (audit Z12-035).

* :func:`utils.optimize_guard.refuse_optimized` exits with EX_CONFIG and a clear reason
  when asserts are stripped, and does nothing otherwise.
* Every long-running entrypoint calls it first thing in its ``__main__`` block; the two
  light ones are run for real under ``-O`` and PYTHONOPTIMIZE.
* Phase 1 of scripts/deploy.sh refuses a PYTHONOPTIMIZE in .env before it changes anything.
* An ``assert`` in runtime code only states an invariant (``is not None``, ``isinstance``):
  untrusted input is checked by an explicit raise, never by an assert.
"""

from __future__ import annotations

import ast
import io
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from utils import optimize_guard
from utils.optimize_guard import EXIT_OPTIMIZED, refuse_optimized

ROOT = Path(__file__).resolve().parents[1]
DEPLOY_SH = ROOT / "scripts" / "deploy.sh"

pytestmark = pytest.mark.timeout(60)

ENTRYPOINTS = ["main.py", "init_db.py", "subscription_server/__main__.py", "hy2_auth/__main__.py"]


def test_refuse_optimized_exits_with_a_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(optimize_guard.sys, "flags", SimpleNamespace(optimize=1))
    out = io.StringIO()
    with pytest.raises(SystemExit) as caught:
        refuse_optimized("vpn-bot", stream=out)
    assert caught.value.code == EXIT_OPTIMIZED == 78
    assert out.getvalue().startswith("vpn-bot: refusing to start under python -O / PYTHONOPTIMIZE")
    assert "sys.flags.optimize=1" in out.getvalue()


def test_refuse_optimized_lets_a_normal_run_through() -> None:
    assert sys.flags.optimize == 0
    out = io.StringIO()
    assert refuse_optimized("vpn-bot", stream=out) is None
    assert out.getvalue() == ""


@pytest.mark.parametrize("path", ENTRYPOINTS)
def test_every_entrypoint_refuses_first_thing(path: str) -> None:
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    blocks = [
        node for node in tree.body
        if isinstance(node, ast.If) and ast.unparse(node.test) == "__name__ == '__main__'"
    ]
    assert len(blocks) == 1, path
    first = blocks[0].body[0]
    assert isinstance(first, ast.Expr) and isinstance(first.value, ast.Call), path
    assert ast.unparse(first.value.func) == "refuse_optimized", path


@pytest.mark.parametrize(
    ("argv", "extra_env"),
    [
        pytest.param(["-O", "-m", "hy2_auth"], {}, id="hy2_auth-O"),
        pytest.param(["-m", "hy2_auth"], {"PYTHONOPTIMIZE": "1"}, id="hy2_auth-PYTHONOPTIMIZE"),
        pytest.param(["-OO", "init_db.py"], {}, id="init_db-OO"),
    ],
)
def test_a_light_entrypoint_really_refuses(argv: list[str], extra_env: dict[str, str]) -> None:
    env = {k: v for k, v in os.environ.items() if k != "PYTHONOPTIMIZE"}
    env.update(extra_env)
    result = subprocess.run([sys.executable, *argv], cwd=str(ROOT), env=env, capture_output=True, text=True,
                            timeout=50, check=False)
    assert result.returncode == EXIT_OPTIMIZED, result.stderr
    assert "refusing to start under python -O / PYTHONOPTIMIZE" in result.stderr


def _phase1(tmp_path: Path, env_lines: str) -> subprocess.CompletedProcess[str]:
    env_file = tmp_path / ".env"
    env_file.write_text(env_lines, encoding="utf-8")
    driver = tmp_path / "driver.sh"
    driver.write_text(
        "set -uo pipefail\n"
        "export DEPLOY_SELFTEST=1\n"
        f'source "{DEPLOY_SH}"\n'
        "set +e\n"
        f'ENV_FILE="{env_file}"\n'
        'die() { echo "DIE: $*"; exit 3; }\n'
        "python_optimize_check\n"
        "echo PASSED\n",
        encoding="utf-8",
    )
    env = dict(os.environ)
    env["TMPDIR"] = str(tmp_path)
    return subprocess.run(["bash", str(driver)], env=env, cwd=str(tmp_path), capture_output=True, text=True,
                          timeout=50, check=False)


@pytest.mark.parametrize(
    ("line", "refused"),
    [
        pytest.param("", False, id="unset"),
        pytest.param("PYTHONOPTIMIZE=\n", False, id="empty"),
        pytest.param("PYTHONOPTIMIZE=0\n", False, id="zero"),
        pytest.param("# PYTHONOPTIMIZE=1\n", False, id="commented"),
        pytest.param("PYTHONOPTIMIZE=1\n", True, id="one"),
        pytest.param("PYTHONOPTIMIZE=2\n", True, id="two"),
        pytest.param('PYTHONOPTIMIZE="yes"\n', True, id="any-string"),
    ],
)
def test_phase1_refuses_pythonoptimize_in_env(tmp_path: Path, line: str, refused: bool) -> None:
    proc = _phase1(tmp_path, "BOT_TOKEN=x\n" + line)
    if refused:
        assert proc.returncode == 3 and "DIE: " in proc.stdout, proc.stdout + proc.stderr
        assert "PYTHONOPTIMIZE=" in proc.stdout and "nothing was changed" in proc.stdout
    else:
        assert proc.returncode == 0 and "PASSED" in proc.stdout, proc.stdout + proc.stderr


def test_phase1_checks_before_any_mutation() -> None:
    text = DEPLOY_SH.read_text(encoding="utf-8")
    # The main flow, from the call of resolve_backend_units on (resolve_warp_srcs and the
    # mtproxy plan follow it).
    flow = text[text.index("\nresolve_backend_units\n"):]
    check = flow.index("\npython_optimize_check\n")
    assert check < flow.index("\n# Model-switch gate ")
    assert check < flow.index("ensure_mtproxy_run_user\n")
    assert check < flow.index("\ninstall_managed_host_files\n")


RUNTIME_DIRS = ["adapters", "bot", "config", "db", "hy2_auth", "i18n", "repositories", "services",
                "subscription_server", "utils", "warp"]
# An assert of an internal invariant: a None narrowing or an isinstance, joined by `and`.
# The one other: services/relay_pairing.py checks what secrets.token_urlsafe returned.
INVARIANT_ONLY_EXCEPTIONS = {("services/relay_pairing.py", "TOKEN_PATTERN.fullmatch(token)")}


def _is_invariant(test: ast.expr) -> bool:
    if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.And):
        return all(_is_invariant(value) for value in test.values)
    if isinstance(test, ast.Compare) and len(test.ops) == 1 and isinstance(test.ops[0], ast.IsNot):
        return isinstance(test.comparators[0], ast.Constant) and test.comparators[0].value is None
    return isinstance(test, ast.Call) and ast.unparse(test.func) == "isinstance"


def test_runtime_asserts_state_invariants_only() -> None:
    files = [ROOT / "main.py", ROOT / "init_db.py"]
    for name in RUNTIME_DIRS:
        files += sorted((ROOT / name).rglob("*.py"))
    offenders = []
    for path in files:
        rel = path.relative_to(ROOT).as_posix()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Assert) and not _is_invariant(node.test):
                if (rel, ast.unparse(node.test)) not in INVARIANT_ONLY_EXCEPTIONS:
                    offenders.append(f"{rel}:{node.lineno}: assert {ast.unparse(node.test)}")
    assert not offenders, "check untrusted input with an explicit raise, not an assert:\n" + "\n".join(offenders)
