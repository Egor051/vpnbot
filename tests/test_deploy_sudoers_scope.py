"""deploy.sh's sudoers audit: NOPASSWD: ALL is fatal only for the project's accounts (Z08-021).

check_sudoers_dir reads every file in /etc/sudoers.d/. A NOPASSWD: ALL grant that can
reach one of the project's service users (vpn-bot, hysteria, mtproxy, the bot unit's
User=) — by name, by one of their groups, through ALL or through a User_Alias — stops
the deploy before it changes anything. The same grant to an operator's own admin
account is the operator's decision: a WARNING, and the deploy goes on. Driven through
the DEPLOY_SELFTEST seam with SUDOERS_D pointed at a temporary directory; visudo is a
stub, so the files need no real sudo syntax check.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DEPLOY_SH = ROOT / "scripts" / "deploy.sh"

pytestmark = pytest.mark.timeout(60)


def _run(tmp_path: Path, files: dict[str, str], *, incoming_user: str = "vpn-bot") -> subprocess.CompletedProcess[str]:
    sudoers_d = tmp_path / "sudoers.d"
    sudoers_d.mkdir()
    for name, body in files.items():
        (sudoers_d / name).write_text(body, encoding="utf-8")
    stub_bin = tmp_path / "bin"
    stub_bin.mkdir()
    visudo = stub_bin / "visudo"
    visudo.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    visudo.chmod(0o755)
    driver = tmp_path / "driver.sh"
    driver.write_text(
        "set -uo pipefail\n"
        "export DEPLOY_SELFTEST=1\n"
        f'source "{DEPLOY_SH}"\n'
        "set +e\n"
        f'SUDOERS_D="{sudoers_d}"\n'
        f'INCOMING_USER="{incoming_user}"\n'
        "check_sudoers_dir\n"
        'echo "AUDIT-PASSED"\n',
        encoding="utf-8",
    )
    env = dict(os.environ)
    env["PATH"] = f"{stub_bin}:{env.get('PATH', '')}"
    return subprocess.run(["bash", str(driver)], env=env, cwd=str(tmp_path), capture_output=True, text=True,
                          timeout=50, check=False)


@pytest.mark.parametrize(
    "grant",
    [
        pytest.param("vpn-bot ALL=(ALL) NOPASSWD: ALL\n", id="bot-user"),
        pytest.param("hysteria ALL=(ALL:ALL) NOPASSWD:ALL\n", id="hysteria"),
        pytest.param("mtproxy ALL=(root) NOPASSWD: ALL\n", id="mtproxy"),
        pytest.param("%vpn-bot ALL=(ALL) NOPASSWD: ALL\n", id="group"),
        pytest.param("ALL ALL=(ALL) NOPASSWD: ALL\n", id="everyone"),
        pytest.param("alice, vpn-bot ALL=(ALL) NOPASSWD: ALL\n", id="spaced-list"),
        pytest.param("User_Alias SVC = alice, vpn-bot\nSVC ALL=(ALL) NOPASSWD: ALL\n", id="alias"),
        pytest.param("SOMEONE ALL=(ALL) NOPASSWD: ALL\n", id="undefined-alias"),
        pytest.param("  vpnsvc ALL=(ALL) NOPASSWD: ALL\n", id="the-units-user"),
    ],
)
def test_a_grant_that_reaches_a_service_user_is_fatal(tmp_path: Path, grant: str) -> None:
    proc = _run(tmp_path, {"50-grant": grant}, incoming_user="vpnsvc")
    assert proc.returncode != 0, proc.stdout + proc.stderr
    assert "AUDIT-PASSED" not in proc.stdout
    assert "gives a project service user" in proc.stderr
    assert "nothing was changed" in proc.stderr


@pytest.mark.parametrize(
    "grant",
    [
        pytest.param("ubuntu ALL=(ALL) NOPASSWD:ALL\n", id="cloud-init-admin"),
        pytest.param("%admins ALL=(ALL) NOPASSWD: ALL\n", id="other-group"),
        pytest.param("alice, bob ALL=(ALL) NOPASSWD: ALL\n", id="other-users"),
        pytest.param("User_Alias OPS = alice, bob\nOPS ALL=(ALL) NOPASSWD: ALL\n", id="other-alias"),
        pytest.param("User_Alias OPS = alice : SVC = vpn-bot\nOPS ALL=(ALL) NOPASSWD: ALL\n", id="first-of-two"),
    ],
)
def test_a_grant_to_another_account_is_a_warning(tmp_path: Path, grant: str) -> None:
    proc = _run(tmp_path, {"90-cloud-init-users": grant})
    assert proc.returncode == 0, proc.stderr
    assert "AUDIT-PASSED" in proc.stdout
    assert "not a service user of the project" in proc.stderr
    assert "[deploy][WARN]" in proc.stderr


def test_root_is_not_a_service_user(tmp_path: Path) -> None:
    # A bot unit without User= runs as root; root needs no sudo, so its NOPASSWD: ALL
    # line (a common default) must not turn every such host's deploy red.
    proc = _run(tmp_path, {"10-root": "root ALL=(ALL) NOPASSWD: ALL\n"}, incoming_user="root")
    assert proc.returncode == 0, proc.stderr
    assert "AUDIT-PASSED" in proc.stdout


def test_a_commented_grant_is_ignored(tmp_path: Path) -> None:
    proc = _run(tmp_path, {"50-grant": "# vpn-bot ALL=(ALL) NOPASSWD: ALL\nalice ALL=(ALL) /usr/bin/true\n"})
    assert proc.returncode == 0, proc.stderr
    assert "NOPASSWD: ALL" not in proc.stderr


def test_an_inert_file_stays_a_warning(tmp_path: Path) -> None:
    # A name with a '.' is ignored by sudo: reported, never fatal (as before).
    proc = _run(tmp_path, {"vpn-bot.bak": "vpn-bot ALL=(ALL) NOPASSWD: ALL\n"})
    assert proc.returncode == 0, proc.stderr
    assert "currently inert" in proc.stderr


def test_a_service_grant_is_fatal_even_beside_an_admin_one(tmp_path: Path) -> None:
    proc = _run(tmp_path, {"50-mixed": "ubuntu ALL=(ALL) NOPASSWD: ALL\nvpn-bot ALL=(ALL) NOPASSWD: ALL\n"})
    assert proc.returncode != 0
    assert "vpn-bot: vpn-bot ALL=(ALL) NOPASSWD: ALL" in proc.stderr
    assert "ubuntu:" not in proc.stderr


def test_the_generic_shell_grant_stays_fatal(tmp_path: Path) -> None:
    proc = _run(tmp_path, {"50-shell": "alice ALL=(ALL) NOPASSWD: /bin/bash\n"})
    assert proc.returncode != 0
    assert "generic shell" in proc.stderr
