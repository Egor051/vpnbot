"""The account the MTProto proxy runs as, in scripts/deploy.sh (cross-zone Z04/Z08).

Phase 1 decides it read-only (mtproxy_run_user_plan) and prints it; Phase 2 creates
the dedicated system account when MTProxy is enabled and it is missing
(ensure_mtproxy_run_user); the rollback removes an account this deploy created.
Driven through the DEPLOY_SELFTEST seam with stubbed id/useradd/userdel/pgrep — no
test creates a user.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DEPLOY_SH = ROOT / "scripts" / "deploy.sh"

pytestmark = pytest.mark.timeout(60)


def _stub(path: Path, body: str) -> None:
    path.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
    path.chmod(0o755)


def _drive(tmp_path: Path, env_lines: str, body: str, *, accounts: dict[str, int]) -> subprocess.CompletedProcess[str]:
    stub = tmp_path / "bin"
    stub.mkdir(exist_ok=True)
    log = tmp_path / "calls.log"
    known = " ".join(f"{name}={uid}" for name, uid in accounts.items())
    _stub(stub / "id", (
        f'for pair in {known}; do\n'
        '  if [[ "$1" == "-u" && "$2" == "${pair%%=*}" ]]; then echo "${pair#*=}"; exit 0; fi\n'
        "done\n"
        "exit 1\n"
    ))
    for tool in ("useradd", "userdel"):
        _stub(stub / tool, f'echo "{tool} $*" >> "{log}"\nexit 0\n')
    _stub(stub / "pgrep", "exit 1\n")
    env_file = tmp_path / ".env"
    env_file.write_text(env_lines, encoding="utf-8")
    driver = tmp_path / "driver.sh"
    driver.write_text(
        "set -uo pipefail\n"
        "export DEPLOY_SELFTEST=1\n"
        f'export PATH="{stub}:$PATH"\n'
        f'source "{DEPLOY_SH}"\n'
        "set +e\n"
        f'ENV_FILE="{env_file}"\n'
        'rollback_now() { echo "ROLLBACK: $1"; }\n'
        "resolve_backend_units >/dev/null 2>&1\n"
        f"{body}\n",
        encoding="utf-8",
    )
    env = dict(os.environ)
    env["TMPDIR"] = str(tmp_path)
    return subprocess.run(["bash", str(driver)], env=env, cwd=str(tmp_path), capture_output=True, text=True,
                          timeout=60, check=False)


def _calls(tmp_path: Path) -> list[str]:
    log = tmp_path / "calls.log"
    return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


# Invariant: Phase 1 names the account mtproxy will run as — root in any spelling
# (and an empty value) is the dedicated account — and whether Phase 2 creates it.
@pytest.mark.parametrize(
    ("run_user", "accounts", "line"),
    [
        pytest.param("mtproxy", {"mtproxy": 991}, "mtproxy run user  : mtproxy", id="present"),
        pytest.param("", {}, "mtproxy run user  : mtproxy (system account missing — Phase 2 creates it)", id="empty"),
        pytest.param("root", {"root": 0}, "names root", id="root"),
        pytest.param("toor", {"toor": 0, "mtproxy": 991}, "MTPROTO_RUN_USER='toor' names root", id="uid-0-alias"),
        pytest.param("nobody", {"nobody": 65534}, "mtproxy run user  : nobody", id="other"),
    ],
)
def test_phase1_reports_the_run_user(tmp_path: Path, run_user: str, accounts: dict[str, int], line: str) -> None:
    proc = _drive(tmp_path, f"MTPROTO_ENABLED=true\nMTPROTO_RUN_USER={run_user}\n",
                  "mtproxy_run_user_plan; mtproxy_run_user_report_line; echo", accounts=accounts)
    assert line in proc.stdout, proc.stdout + proc.stderr
    assert _calls(tmp_path) == []


def test_phase1_says_na_without_mtproxy(tmp_path: Path) -> None:
    proc = _drive(tmp_path, "MTPROTO_ENABLED=false\nMTPROTO_RUN_USER=root\n",
                  "mtproxy_run_user_plan; mtproxy_run_user_report_line; echo; ensure_mtproxy_run_user", accounts={})
    assert "n/a (MTProxy not enabled here)" in proc.stdout
    assert _calls(tmp_path) == []


# Invariant: Phase 2 creates the missing dedicated account once (idempotent), and
# the rollback removes exactly the account it created.
def test_phase2_creates_the_missing_account_and_the_rollback_removes_it(tmp_path: Path) -> None:
    proc = _drive(tmp_path, "MTPROTO_ENABLED=true\nMTPROTO_RUN_USER=root\n",
                  "mtproxy_run_user_plan; ensure_mtproxy_run_user; mtproxy_run_user_rollback", accounts={"root": 0})
    assert proc.returncode == 0, proc.stderr
    calls = _calls(tmp_path)
    assert calls[0].startswith("useradd --system --user-group") and calls[0].endswith(" mtproxy")
    assert calls[1] == "userdel mtproxy"
    assert "ROLLBACK" not in proc.stdout


def test_phase2_leaves_an_existing_account_alone(tmp_path: Path) -> None:
    proc = _drive(tmp_path, "MTPROTO_ENABLED=true\n",
                  "mtproxy_run_user_plan; ensure_mtproxy_run_user; mtproxy_run_user_rollback",
                  accounts={"mtproxy": 991})
    assert proc.returncode == 0, proc.stderr
    assert _calls(tmp_path) == []


def test_the_deploy_creates_the_account_before_the_host_files_and_reports_it() -> None:
    text = DEPLOY_SH.read_text(encoding="utf-8")
    # The main flow: from the call of resolve_backend_units on, which the plan follows
    # (resolve_warp_srcs may sit between them).
    main = text[text.index("\nresolve_backend_units\n"):]
    assert main.index("\nmtproxy_run_user_plan\n") < main.index("ensure_mtproxy_run_user\n")
    assert main.index("ensure_mtproxy_run_user\n") < main.index("\ninstall_managed_host_files\n")
    assert "mtproxy_run_user_report_line" in text[text.index("phase1_report() {"):]
    assert "mtproxy_run_user_rollback" in text[text.index("\nrollback() {"):text.index("\ndataplane_after_restore() {")]
