"""MTPROTO_SECRET formats (audit Z04-039), the subscription's two ports and the
IP drift interval floor: settings normalise, never refuse at start; deploy Phase 1
prints a secret's class (never the secret) and refuses the port clash.

The deploy side runs the real bash functions through the DEPLOY_SELFTEST seam, with
.env in tmp_path — never the host's.
"""

from __future__ import annotations

import base64
import html
import logging
import os
import re
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from bot.formatters import (
    admin_proxy_stats_text,
    mtproto_proxy_text,
    mtproto_secret_class_line,
    proxy_admin_combined_text,
)
from config.settings import Settings, SettingsError, load_settings
from i18n import t
from models.dto import ProxyAdminStats, ProxyLifecycleStats, ProxyRuntimeStats
from services.proxy_endpoint import ProxyEndpoint, mtproto_links
from utils import mtproto_secret
from utils.mtproto_secret import classify, normalized

ROOT = Path(__file__).resolve().parents[1]
DEPLOY_SH = ROOT / "scripts" / "deploy.sh"
CLASSIFIER = ROOT / "utils" / "mtproto_secret.py"

KEY = "0123456789abcdef0123456789abcdef"
DOMAIN_HEX = b"cdn.example.net".hex()
EE = f"ee{KEY}{DOMAIN_HEX}"


def _b64(hex_value: str, *, urlsafe: bool = False) -> str:
    raw = bytes.fromhex(hex_value)
    return (base64.urlsafe_b64encode(raw) if urlsafe else base64.b64encode(raw)).decode()


CASES = [
    pytest.param(KEY, "plain", KEY, id="plain"),
    pytest.param(KEY.upper(), "plain", KEY, id="plain_upper"),
    pytest.param(f"  {KEY}\n", "plain", KEY, id="plain_spaces"),
    pytest.param(f"dd{KEY}", "dd", KEY, id="dd"),
    pytest.param(f"DD{KEY.upper()}", "dd", KEY, id="dd_upper"),
    pytest.param(EE, "ee", EE, id="ee"),
    pytest.param(_b64(KEY), "plain", KEY, id="base64_plain"),
    pytest.param(_b64(f"dd{KEY}").rstrip("="), "dd", KEY, id="base64_dd_unpadded"),
    pytest.param(_b64(EE, urlsafe=True), "ee", EE, id="base64url_ee"),
    pytest.param("", "", "", id="empty"),
    pytest.param("super-secret", "invalid", "", id="word"),
    pytest.param(f"ee{KEY}", "invalid", "", id="ee_without_domain"),
    pytest.param(KEY[:-2], "invalid", "", id="short_hex"),
    pytest.param(f"{KEY}zz", "invalid", "", id="not_hex"),
    pytest.param("a" * 601, "invalid", "", id="too_long"),
]


@pytest.mark.parametrize(("raw", "kind", "value"), CASES)
def test_classify(raw: str, kind: str, value: str) -> None:
    info = classify(raw)
    assert (info.kind, info.value) == (kind, value)
    assert info.usable is (kind in {"plain", "dd", "ee"})


def test_normalized_keeps_an_unknown_value_as_it_was() -> None:
    assert normalized(f"dd{KEY}") == KEY
    assert normalized("legacy-value") == "legacy-value"


@pytest.mark.parametrize(("raw", "kind", "value"), CASES)
def test_the_script_prints_the_class_from_stdin_only(raw: str, kind: str, value: str) -> None:
    """Phase 1 runs the file itself (python3 -I, the secret on stdin): it prints the
    class and nothing of the secret."""
    proc = subprocess.run(
        [sys.executable, "-I", str(CLASSIFIER)], input=raw, capture_output=True, text=True, timeout=30
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == f"{kind or 'empty'}\n"
    if raw.strip() and len(raw) < 100:
        assert raw.strip() not in proc.stdout + proc.stderr


def test_the_module_needs_only_the_standard_library() -> None:
    """It runs outside the venv, on the host's python3: no project import."""
    text = CLASSIFIER.read_text(encoding="utf-8")
    imports = re.findall(r"^(?:from|import) ([\w.]+)", text, re.MULTILINE)
    assert set(imports) <= {"__future__", "base64", "binascii", "re", "sys", "dataclasses"}
    assert mtproto_secret.MAX_INPUT_CHARS >= len(_b64(f"ee{KEY}{'61' * 253}"))


# --------------------------------------------------------------------------- #
# Settings: normalised, never fatal
# --------------------------------------------------------------------------- #
def _env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, **values: str) -> Settings:
    monkeypatch.setenv("BOT_TOKEN", "token")
    monkeypatch.setenv("ADMIN_IDS", "1")
    monkeypatch.setenv("DB_PATH", str(tmp_path / "vpn.db"))
    for name in ("MTPROTO_ENABLED", "MTPROTO_MODE", "MTPROTO_HOST", "MTPROTO_SECRET",
                 "IP_DRIFT_CHECK_INTERVAL", "SUBSCRIPTION_ENABLED", "SUBSCRIPTION_BIND_PORT",
                 "SUBSCRIPTION_PUBLIC_PORT"):
        monkeypatch.delenv(name, raising=False)
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    return load_settings(tmp_path / "missing.env")


def test_a_dd_secret_is_normalised(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    settings = _env(monkeypatch, tmp_path, MTPROTO_ENABLED="true", MTPROTO_HOST="203.0.113.7",
                    MTPROTO_SECRET=f"dd{KEY}")
    assert (settings.mtproto_secret, settings.mtproto_secret_class) == (KEY, "dd")


def test_an_invalid_secret_turns_the_links_off_and_the_bot_starts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="config.settings"):
        settings = _env(monkeypatch, tmp_path, MTPROTO_ENABLED="true", MTPROTO_HOST="203.0.113.7",
                        MTPROTO_SECRET="not-a-secret-value")
    assert (settings.mtproto_secret, settings.mtproto_secret_class) == ("", "invalid")
    assert "MTPROTO_SECRET is in no known format" in caplog.text
    assert "not-a-secret-value" not in caplog.text
    assert "not-a-secret-value" not in repr(settings)


def test_a_missing_static_secret_is_still_required(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Unchanged: enabled static mode without any MTPROTO_SECRET is refused as before."""
    with pytest.raises(SettingsError, match="MTPROTO_SECRET"):
        _env(monkeypatch, tmp_path, MTPROTO_ENABLED="true", MTPROTO_HOST="203.0.113.7")


# --------------------------------------------------------------------------- #
# Links and the cards
# --------------------------------------------------------------------------- #
ENDPOINT = ProxyEndpoint("203.0.113.7", 8443)


def test_a_dd_prefixed_secret_gives_one_dd() -> None:
    link, link_dd = mtproto_links(ENDPOINT, f"dd{KEY}")
    assert link.endswith(f"secret={KEY}")
    assert link_dd.endswith(f"secret=dd{KEY}")


def test_a_plain_secret_keeps_both_links() -> None:
    assert mtproto_links(ENDPOINT, KEY) == (
        f"https://t.me/proxy?server=203.0.113.7&port=8443&secret={KEY}",
        f"https://t.me/proxy?server=203.0.113.7&port=8443&secret=dd{KEY}",
    )


def test_a_fake_tls_secret_has_no_dd_link() -> None:
    link, link_dd = mtproto_links(ENDPOINT, _b64(EE, urlsafe=True))
    assert link.endswith(f"secret={EE}") and link_dd == ""


def test_the_card_of_a_fake_tls_secret_shows_one_link() -> None:
    link, link_dd = mtproto_links(ENDPOINT, EE)
    text = mtproto_proxy_text({"mode": "static", "link": link, "link_dd": link_dd,
                               "host": ENDPOINT.host, "port": ENDPOINT.port})
    assert t("mtproto_single_link") in text and html.escape(link) in text
    assert t("mtproto_variant2") not in text and t("mtproto_try_note") not in text


def test_the_card_of_a_key_keeps_both_options() -> None:
    link, link_dd = mtproto_links(ENDPOINT, KEY)
    text = mtproto_proxy_text({"mode": "static", "link": link, "link_dd": link_dd,
                               "host": ENDPOINT.host, "port": ENDPOINT.port})
    assert t("mtproto_variant1") in text and t("mtproto_variant2") in text and html.escape(link_dd) in text


@pytest.mark.parametrize("cls", ["plain", "dd", "ee", "invalid", ""])
def test_the_admin_sees_the_class_never_the_secret(cls: str) -> None:
    line = mtproto_secret_class_line(cls)
    assert line.startswith(t("mtproto_secret_class_line", value="").rstrip())
    if cls == "invalid":
        assert "MTPROTO_SECRET" in line


def test_both_proxy_panels_show_the_secret_class() -> None:
    runtime = ProxyRuntimeStats(mtproto_enabled=True, mtproto_host="203.0.113.7", mtproto_port=8443,
                                mtproto_mode="static", mtproto_secret_class="invalid")
    stats = ProxyAdminStats(
        total_accesses=0, active_total=0, active_socks5=0, active_mtproto=0, apply_failed=0,
        revoked=0, deleted=0, pending=0, users_with_active_proxies=0, last_issued_at=None,
        last_failed_at=None, type_status_counts={}, mtproto_mode_counts={}, users=(), total_users=0,
        runtime=runtime,
    )
    lifecycle = ProxyLifecycleStats(socks5_issued=0, socks5_active=0, socks5_revoked=0,
                                    mtproto_issued=0, mtproto_active=0, mtproto_deactivated=0)
    for text in (admin_proxy_stats_text(stats), proxy_admin_combined_text(lifecycle, stats)):
        assert t("mtproto_secret_class_invalid") in text
    managed = replace(stats, runtime=ProxyRuntimeStats(mtproto_enabled=True, mtproto_mode="managed"))
    assert t("mtproto_secret_class_line", value="").rstrip() not in proxy_admin_combined_text(lifecycle, managed)


# --------------------------------------------------------------------------- #
# The subscription's ports, the drift interval
# --------------------------------------------------------------------------- #
def test_the_settings_refuse_a_public_port_equal_to_the_bind_port(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    settings = _env(monkeypatch, tmp_path, SUBSCRIPTION_ENABLED="true", SUBSCRIPTION_BIND_PORT="2096",
                    SUBSCRIPTION_PUBLIC_PORT="2096")
    with pytest.raises(SettingsError, match="SUBSCRIPTION_BIND_PORT"):
        settings.validate_subscription_ready()


def test_the_port_clash_never_stops_the_bot(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Only the endpoint calls validate_subscription_ready: loading the settings works."""
    settings = _env(monkeypatch, tmp_path, SUBSCRIPTION_ENABLED="false", SUBSCRIPTION_BIND_PORT="2096",
                    SUBSCRIPTION_PUBLIC_PORT="2096")
    assert settings.subscription_public_port == settings.subscription_bind_port == 2096


@pytest.mark.parametrize(("raw", "expected"), [("0", 0), ("1", 60), ("59", 60), ("60", 60), ("600", 600)])
def test_the_drift_interval_floor(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture, raw: str, expected: int
) -> None:
    with caplog.at_level(logging.WARNING, logger="config.settings"):
        settings = _env(monkeypatch, tmp_path, IP_DRIFT_CHECK_INTERVAL=raw)
    assert settings.ip_drift_check_interval == expected
    assert ("below the minimum" in caplog.text) is (raw in {"1", "59"})


# --------------------------------------------------------------------------- #
# Deploy Phase 1 (settings_env_phase1), through the DEPLOY_SELFTEST seam
# --------------------------------------------------------------------------- #
def _phase1(tmp_path: Path, env_text: str, *, mtproto_on: str = "yes") -> subprocess.CompletedProcess[str]:
    env_file = tmp_path / "dot.env"
    env_file.write_text(env_text, encoding="utf-8")
    driver = tmp_path / "driver.sh"
    driver.write_text(
        "set -uo pipefail\n"
        "export DEPLOY_SELFTEST=1\n"
        f'source "{DEPLOY_SH}"\n'
        'VENV=/nonexistent; VENV_PREV=/nonexistent; WT=""; STAGE=""\n'
        f'ENV_FILE="{env_file}"; MTPROTO_ON="{mtproto_on}"\n'
        f'settings_env_phase1 "{ROOT}"\n'
        "echo PHASE1-OK\n",
        encoding="utf-8",
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MTPROTO_", "SUBSCRIPTION_"))}
    return subprocess.run(["bash", str(driver)], cwd=str(tmp_path), env=env, capture_output=True,
                          text=True, timeout=120)


@pytest.mark.parametrize(
    ("secret", "expected"),
    [
        pytest.param(KEY, "MTPROTO_SECRET format: plain", id="plain"),
        pytest.param(f"dd{KEY}", "MTPROTO_SECRET format: dd", id="dd"),
        pytest.param(EE, "MTPROTO_SECRET format: ee", id="ee"),
        pytest.param("not-a-secret-value", "MTPROTO_SECRET is in no known format", id="invalid"),
    ],
)
def test_phase1_prints_the_class_never_the_secret(tmp_path: Path, secret: str, expected: str) -> None:
    proc = _phase1(tmp_path, f'MTPROTO_ENABLED=true\nMTPROTO_SECRET="{secret}"\n')
    out = proc.stdout + proc.stderr
    assert proc.returncode == 0 and "PHASE1-OK" in proc.stdout, out
    assert expected in out
    assert secret not in out and KEY not in out


def test_phase1_says_nothing_of_a_managed_or_disabled_mtproto(tmp_path: Path) -> None:
    proc = _phase1(tmp_path, "MTPROTO_ENABLED=true\nMTPROTO_MODE=managed\n")
    assert proc.returncode == 0 and "MTPROTO_SECRET" not in proc.stdout + proc.stderr
    proc = _phase1(tmp_path, f"MTPROTO_SECRET={KEY}\n", mtproto_on="no")
    assert proc.returncode == 0 and "MTPROTO_SECRET" not in proc.stdout + proc.stderr


def test_the_secret_reaches_the_classifier_on_stdin_only() -> None:
    text = DEPLOY_SH.read_text(encoding="utf-8")
    body = text[text.index("settings_env_phase1() {"):]
    body = body[: body.index("\n}\n")]
    assert 'env_val MTPROTO_SECRET | python3 -I "${root}/utils/mtproto_secret.py"' in body
    assert "MTPROTO_SECRET)\"" not in body.replace('"$(env_val MTPROTO_SECRET)"', "")


@pytest.mark.parametrize(
    ("env_text", "refused"),
    [
        pytest.param("SUBSCRIPTION_ENABLED=true\nSUBSCRIPTION_PUBLIC_PORT=8445\n", True, id="default_bind"),
        pytest.param("SUBSCRIPTION_ENABLED=true\nSUBSCRIPTION_BIND_PORT=2096\nSUBSCRIPTION_PUBLIC_PORT=2096\n",
                     True, id="same"),
        pytest.param("SUBSCRIPTION_ENABLED=true\nSUBSCRIPTION_PUBLIC_PORT=2096\n", False, id="different"),
        pytest.param("SUBSCRIPTION_ENABLED=true\nSUBSCRIPTION_PUBLIC_PORT=0\nSUBSCRIPTION_BIND_PORT=0\n",
                     False, id="public_off"),
        pytest.param("SUBSCRIPTION_ENABLED=false\nSUBSCRIPTION_PUBLIC_PORT=8445\n", False, id="disabled"),
    ],
)
def test_phase1_refuses_the_subscription_port_clash(tmp_path: Path, env_text: str, refused: bool) -> None:
    proc = _phase1(tmp_path, env_text, mtproto_on="no")
    if refused:
        assert proc.returncode == 1, proc.stdout + proc.stderr
        assert "is also SUBSCRIPTION_BIND_PORT" in proc.stderr and "nothing was changed" in proc.stderr
    else:
        assert proc.returncode == 0 and "PHASE1-OK" in proc.stdout, proc.stdout + proc.stderr


def test_phase1_runs_the_check_before_the_model_switch_gate() -> None:
    """In Phase 1 — after the compatibility matrix, before any step that changes the host."""
    text = DEPLOY_SH.read_text(encoding="utf-8")
    call = text.index('\nsettings_env_phase1 "$WT"\n')
    assert text.index("\nresolve_backend_units\n") < call < text.index("# Model-switch gate")
    assert call < text.index("\nstep backup")
