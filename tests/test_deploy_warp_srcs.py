"""The WARP sources deploy.sh checks follow AWG_NETWORK (cross-zone Z07 → Z08).

warp_dataplane_ok (the rollback's WARP check) looks for `ip rule from <src>`; the AWG
client subnet among them is the one scripts/vpn-bot-warp-routes diverts — AWG_NETWORK —
not a literal 10.0.0.0/24. Driven through the DEPLOY_SELFTEST seam.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DEPLOY_SH = ROOT / "scripts" / "deploy.sh"

pytestmark = pytest.mark.timeout(60)


def _srcs(tmp_path: Path, env_lines: str, *, override: str | None = None) -> list[str]:
    env_file = tmp_path / ".env"
    env_file.write_text(env_lines, encoding="utf-8")
    driver = tmp_path / "driver.sh"
    driver.write_text(
        "set -uo pipefail\n"
        "export DEPLOY_SELFTEST=1\n"
        f'source "{DEPLOY_SH}"\n'
        "set +e\n"
        f'ENV_FILE="{env_file}"\n'
        "resolve_warp_srcs\n"
        'printf "%s\\n" "${WARP_SRCS[@]}"\n',
        encoding="utf-8",
    )
    env = {k: v for k, v in os.environ.items() if k != "WARP_SRCS"}
    if override is not None:
        env["WARP_SRCS"] = override
    proc = subprocess.run(["bash", str(driver)], env=env, cwd=str(tmp_path), capture_output=True, text=True,
                          timeout=50, check=False)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.split()


@pytest.mark.parametrize(
    ("env_lines", "expected"),
    [
        pytest.param("", ["10.0.0.0/24", "172.16.0.2"], id="default"),
        pytest.param("AWG_NETWORK=10.8.0.0/24\n", ["10.8.0.0/24", "172.16.0.2"], id="custom"),
        pytest.param("AWG_NETWORK=10.8.0.1/24\n", ["10.8.0.0/24", "172.16.0.2"], id="host-bits"),
        pytest.param('AWG_NETWORK="10.9.0.0/23"\n', ["10.9.0.0/23", "172.16.0.2"], id="quoted"),
        pytest.param("AWG_NETWORK=not-a-net\n", ["10.0.0.0/24", "172.16.0.2"], id="invalid-keeps-default"),
    ],
)
def test_the_client_subnet_is_awg_network(tmp_path: Path, env_lines: str, expected: list[str]) -> None:
    assert _srcs(tmp_path, env_lines) == expected


def test_an_explicit_warp_srcs_wins(tmp_path: Path) -> None:
    assert _srcs(tmp_path, "AWG_NETWORK=10.8.0.0/24\n", override="192.0.2.0/24") == ["192.0.2.0/24"]


def test_the_deploy_resolves_them_once_env_is_read() -> None:
    text = DEPLOY_SH.read_text(encoding="utf-8")
    assert "\nresolve_backend_units\nresolve_warp_srcs\n" in text
