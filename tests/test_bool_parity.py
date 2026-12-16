"""One truth table for a boolean in .env (cross-zone Z07 → Z08).

config/settings.py ``_bool`` is what the bot does with a value; scripts/deploy.sh
``is_true`` (the protocol gates, PRIVILEGE_HELPERS_ENABLED) and scripts/vpn-bot-host-check
``is_true`` (its ``gate_open``) must read the same value the same way, or a host the bot
calls «on» is «off» for the deploy (``SOCKS5_ENABLED=y`` was exactly that).
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from config import settings as settings_module
from config.settings import SettingsError

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = [ROOT / "scripts" / "deploy.sh", ROOT / "scripts" / "vpn-bot-host-check"]

VALUES = ["1", "true", "TRUE", "True", " yes ", "yes", "y", "Y", "on", "ON", "0", "false", "no", "n", "off",
          "", "  ", "2", "tru", "yes please", "enabled", "-1", "o n"]


def _is_true_function(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    match = re.search(r"^is_true\(\) \{\n.*?^\}\n", text, re.MULTILINE | re.DOTALL)
    assert match is not None, f"{path.name}: no multi-line is_true() function"
    return match.group(0)


def _settings_truth(value: str, monkeypatch: pytest.MonkeyPatch) -> bool:
    monkeypatch.setenv("PARITY_FLAG", value)
    try:
        return settings_module._bool("PARITY_FLAG", default=False)
    except SettingsError:
        return False  # the bot refuses it; for a gate that is «not on»


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_the_shell_truth_table_is_settings_bool(script: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    function = _is_true_function(script)
    loop = 'for v in "$@"; do if is_true "$v"; then echo 1; else echo 0; fi; done\n'
    proc = subprocess.run(["bash", "-c", function + loop, "parity", *VALUES], capture_output=True, text=True,
                          timeout=30, check=True)
    shell = [line == "1" for line in proc.stdout.split()]
    expected = [_settings_truth(value, monkeypatch) for value in VALUES]
    assert dict(zip(VALUES, shell, strict=True)) == dict(zip(VALUES, expected, strict=True))


def test_host_check_gate_open_uses_is_true() -> None:
    text = (ROOT / "scripts" / "vpn-bot-host-check").read_text(encoding="utf-8")
    body = text[text.index("gate_open() {"):]
    body = body[: body.index("\n}\n")]
    assert 'is_true "$val"' in body and "true|1|yes|on)" not in body
