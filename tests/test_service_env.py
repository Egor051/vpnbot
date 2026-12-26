"""Per-service environment files (Z10-003, Z04-037): each sidecar gets only its keys.

deploy.sh cuts /etc/vpn-bot/env/<name>.env from .env with the allowlist
deploy/service-env/<name>.keys (MANAGED_HOST_FILES, render=service-env) and the unit
reads that file instead of the whole .env. These tests pin:
  * the allowlists against what each process reads (the drift test);
  * BOT_TOKEN in no allowlist and in no generated file;
  * the renderer (verbatim entries, multi-line values, refusals, no values in the
    Phase 1 key report);
  * that a process under its file never reads .env and never needs BOT_TOKEN;
  * the units and the registry entries that wire it up.
"""

from __future__ import annotations

import ast
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RENDER = ROOT / "deploy" / "service-env.py"
KEYS_DIR = ROOT / "deploy" / "service-env"
DEPLOY_SH = ROOT / "scripts" / "deploy.sh"

pytestmark = pytest.mark.timeout(60)


def _keys(name: str) -> list[str]:
    lines = (KEYS_DIR / f"{name}.keys").read_text(encoding="utf-8").splitlines()
    return [ln.strip() for ln in lines if ln.strip() and not ln.strip().startswith("#")]


def _settings_keys() -> set[str]:
    """Every key config/settings.py reads through its _helper("KEY", ...) calls."""
    tree = ast.parse((ROOT / "config" / "settings.py").read_text(encoding="utf-8"))
    keys: set[str] = set()
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id.startswith("_")
                and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)
                and re.fullmatch(r"[A-Z][A-Z0-9_]{2,}", node.args[0].value)):
            keys.add(node.args[0].value)
    return keys


def _render(tmp_path: Path, name: str, keys: str, env: str) -> subprocess.CompletedProcess[str]:
    kf = tmp_path / f"{name}.keys"
    kf.write_text(keys, encoding="utf-8")
    ef = tmp_path / ".env"
    ef.write_text(env, encoding="utf-8")
    return subprocess.run([sys.executable, "-I", str(RENDER), "render", name, str(kf), str(ef)],
                          capture_output=True, text=True, timeout=30, check=False)


# --- the allowlists ----------------------------------------------------------------
def test_the_subscription_allowlist_is_every_settings_key_but_bot_token() -> None:
    keys = _keys("subscription")
    assert len(keys) == len(set(keys)), "a key listed twice"
    assert set(keys) == _settings_keys() - {"BOT_TOKEN"}


def test_the_hy2_auth_allowlist_is_what_hy2_auth_reads() -> None:
    read: set[str] = set()
    for path in (ROOT / "hy2_auth").glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get"
                    and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)
                    and re.fullmatch(r"[A-Z][A-Z0-9_]{2,}", node.args[0].value)):
                read.add(node.args[0].value)
    # RUNTIME_DIRECTORY-like systemd variables are not .env keys; the marker is generated.
    read -= {"VPNBOT_SERVICE_ENV"}
    assert read == {"DB_PATH", "HYSTERIA2_AUTH_LISTEN"}
    assert set(_keys("hy2-auth")) == read


def test_the_ip2asn_allowlist_covers_every_knob_of_the_script() -> None:
    script = (ROOT / "deploy" / "update-ip2asn.sh").read_text(encoding="utf-8")
    knobs = set(re.findall(r"\$\{(IP2ASN_[A-Z_]+)", script))
    assert knobs, "the script reads no IP2ASN_* knob any more?"
    assert knobs <= set(_keys("ip2asn"))
    assert {"HTTPS_PROXY", "https_proxy", "NO_PROXY", "no_proxy"} <= set(_keys("ip2asn"))


@pytest.mark.parametrize("name", ["subscription", "hy2-auth", "ip2asn"])
def test_no_allowlist_carries_bot_token(name: str) -> None:
    assert "BOT_TOKEN" not in _keys(name)


def test_the_marker_is_one_name_everywhere() -> None:
    import hy2_auth.config as hy2
    from config import settings

    assert hy2.SERVICE_ENV_MARKER == settings.SERVICE_ENV_MARKER == "VPNBOT_SERVICE_ENV"
    assert 'MARKER = "VPNBOT_SERVICE_ENV"' in RENDER.read_text(encoding="utf-8")


# --- the renderer ------------------------------------------------------------------
def test_render_copies_only_listed_entries_verbatim_in_env_order(tmp_path: Path) -> None:
    env = (
        "# a comment\n"
        "BOT_TOKEN=123:secret\n"
        "DB_PATH=/opt/vpn-service/data/vpn.db\n"
        "export HYSTERIA2_AUTH_LISTEN='127.0.0.1:8444'   # inline\n"
        "OTHER=x\n"
        "DB_PATH = \"/srv/vpn.db\"\n"
    )
    proc = _render(tmp_path, "hy2-auth", "DB_PATH\nHYSTERIA2_AUTH_LISTEN\n", env)
    assert proc.returncode == 0, proc.stderr
    lines = proc.stdout.splitlines()
    assert lines[2] == "VPNBOT_SERVICE_ENV=hy2-auth"
    assert lines[3:] == [
        "DB_PATH=/opt/vpn-service/data/vpn.db",
        "export HYSTERIA2_AUTH_LISTEN='127.0.0.1:8444'   # inline",
        'DB_PATH = "/srv/vpn.db"',
    ]
    assert "secret" not in proc.stdout and "OTHER" not in proc.stdout


def test_render_keeps_a_multi_line_value_whole(tmp_path: Path) -> None:
    env = 'A="one\ntwo"\nB=x\\\ny\nC=1\n'
    proc = _render(tmp_path, "svc", "A\nB\n", env)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.endswith('A="one\ntwo"\nB=x\\\ny\n')


@pytest.mark.parametrize("value", [
    pytest.param("Bob's", id="an_apostrophe_inside"),
    pytest.param("a \"b", id="after_a_space"),
    pytest.param("\\'x", id="an_escaped_quote"),
])
def test_a_quote_inside_a_value_takes_no_neighbour_with_it(tmp_path: Path, value: str) -> None:
    """systemd opens a quote only at the start of a value: the next line is its own entry — here
    one that must never get into a service's file."""
    out = _render(tmp_path, "svc", "ONE\n", f"ONE={value}\nBOT_TOKEN=secret\nTWO=it's\n")
    assert out.stdout.splitlines()[3:] == [f"ONE={value}"]


def test_render_is_deterministic(tmp_path: Path) -> None:
    first = _render(tmp_path, "svc", "A\n", "A=1\n").stdout
    assert first == _render(tmp_path, "svc", "A\n", "A=1\n").stdout


@pytest.mark.parametrize(
    ("keys", "env", "why"),
    [
        pytest.param("BOT_TOKEN\n", "BOT_TOKEN=x\n", "never goes into", id="bot-token"),
        pytest.param("VPNBOT_SERVICE_ENV\n", "", "written by the generator", id="marker"),
        pytest.param("A-B\n", "", "not an environment variable name", id="bad-name"),
        pytest.param("# only a comment\n", "", "lists no key", id="empty"),
        pytest.param("A\n", "A=\0\n", "NUL", id="nul"),
    ],
)
def test_render_refuses(tmp_path: Path, keys: str, env: str, why: str) -> None:
    proc = _render(tmp_path, "svc", keys, env)
    assert proc.returncode == 2
    assert why in proc.stderr
    assert proc.stdout == ""


def test_render_refuses_a_bad_service_name(tmp_path: Path) -> None:
    proc = _render(tmp_path, "../x", "A\n", "A=1\n")
    assert proc.returncode == 2 and "not a service name" in proc.stderr


def test_render_refuses_an_oversized_env(tmp_path: Path) -> None:
    kf = tmp_path / "svc.keys"
    kf.write_text("A\n", encoding="utf-8")
    ef = tmp_path / ".env"
    with ef.open("wb") as fh:
        fh.truncate(1024 * 1024 + 1)  # sparse: nothing big in memory
    proc = subprocess.run([sys.executable, "-I", str(RENDER), "render", "svc", str(kf), str(ef)],
                          capture_output=True, text=True, timeout=30, check=False)
    assert proc.returncode == 2 and "larger than" in proc.stderr


def test_keys_changed_names_keys_and_never_a_value(tmp_path: Path) -> None:
    old = tmp_path / "old.env"
    new = tmp_path / "new.env"
    old.write_text("VPNBOT_SERVICE_ENV=s\nA=old-secret\nB=same\nC=gone\n", encoding="utf-8")
    new.write_text("VPNBOT_SERVICE_ENV=s\nA=new-secret\nB=same\nD=fresh\n", encoding="utf-8")
    proc = subprocess.run([sys.executable, "-I", str(RENDER), "keys-changed", str(old), str(new)],
                          capture_output=True, text=True, timeout=30, check=False)
    assert proc.returncode == 0
    assert proc.stdout.splitlines() == ["A changed", "C removed", "D added"]
    assert "secret" not in proc.stdout and "fresh" not in proc.stdout


# --- the processes -----------------------------------------------------------------
def _minimal_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for key in list(__import__("os").environ):
        if key in _settings_keys() or key == "VPNBOT_SERVICE_ENV":
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("ADMIN_IDS", "1")
    monkeypatch.setenv("DB_PATH", str(tmp_path / "vpn.db"))


def test_service_env_settings_need_no_bot_token_and_read_no_dotenv(monkeypatch: pytest.MonkeyPatch,
                                                                    tmp_path: Path) -> None:
    from config import settings as settings_module

    _minimal_env(monkeypatch, tmp_path)

    def _no_dotenv(*_a: object, **_k: object) -> bool:
        raise AssertionError("a service process must not read .env")

    monkeypatch.setattr(settings_module, "load_dotenv", _no_dotenv)
    loaded = settings_module.load_settings(service_env=True)
    assert loaded.bot_token == ""


def test_without_service_env_bot_token_stays_required(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from config import settings as settings_module

    _minimal_env(monkeypatch, tmp_path)
    monkeypatch.setattr(settings_module, "load_dotenv", lambda *_a, **_k: False)
    with pytest.raises(settings_module.SettingsError, match="BOT_TOKEN"):
        settings_module.load_settings()


def test_the_subscription_process_uses_its_file_when_the_marker_is_set(monkeypatch: pytest.MonkeyPatch,
                                                                       tmp_path: Path) -> None:
    import subscription_server.config as sub_config

    seen: list[bool] = []

    def _fake_load(*_a: object, service_env: bool = False, **_k: object) -> object:
        seen.append(service_env)
        raise sub_config.SettingsError("stop here")

    monkeypatch.setattr(sub_config, "load_settings", _fake_load)
    monkeypatch.setenv("VPNBOT_SERVICE_ENV", "subscription")
    with pytest.raises(sub_config.SettingsError):
        sub_config.load_config()
    monkeypatch.delenv("VPNBOT_SERVICE_ENV")
    with pytest.raises(sub_config.SettingsError):
        sub_config.load_config()
    assert seen == [True, False]


def test_hy2_auth_under_its_file_never_reads_dotenv(monkeypatch: pytest.MonkeyPatch) -> None:
    import hy2_auth.config as hy2

    def _no_dotenv(*_a: object, **_k: object) -> bool:
        raise AssertionError("hy2_auth must not read .env under its service file")

    monkeypatch.setattr(hy2, "load_dotenv", _no_dotenv)
    cfg = hy2.load_config({"VPNBOT_SERVICE_ENV": "hy2-auth", "DB_PATH": "/x/vpn.db",
                           "HYSTERIA2_AUTH_LISTEN": "127.0.0.1:9000"})
    assert (str(cfg.db_path), cfg.port) == ("/x/vpn.db", 9000)


# --- the wiring --------------------------------------------------------------------
@pytest.mark.parametrize(
    ("unit", "line"),
    [
        pytest.param("vpn-bot-subscription.service", "EnvironmentFile=/etc/vpn-bot/env/subscription.env", id="sub"),
        pytest.param("vpnbot-hy2-auth.service", "EnvironmentFile=-/etc/vpn-bot/env/hy2-auth.env", id="hy2"),
        pytest.param("vpn-bot-ip2asn.service", "EnvironmentFile=-/etc/vpn-bot/env/ip2asn.env", id="ip2asn"),
    ],
)
def test_each_sidecar_unit_reads_its_own_file_not_dotenv(unit: str, line: str) -> None:
    text = (ROOT / "deploy" / unit).read_text(encoding="utf-8")
    env_lines = [ln for ln in text.splitlines() if ln.startswith("EnvironmentFile=")]
    assert env_lines == [line]


def test_the_bot_keeps_the_whole_dotenv() -> None:
    text = (ROOT / "deploy" / "vpn-bot.service").read_text(encoding="utf-8")
    assert "EnvironmentFile=/opt/vpn-service/.env" in text


def test_the_registry_renders_each_file_before_its_unit() -> None:
    text = DEPLOY_SH.read_text(encoding="utf-8")
    block = text[text.index("MANAGED_HOST_FILES=(\n"):]
    block = block[: block.index("\n)\n")]
    entries = [ln.strip().strip('"') for ln in block.splitlines() if ln.strip().startswith('"')]
    rows = {e.split("|")[1]: (i, e) for i, e in enumerate(entries)}
    for name, unit in (("subscription", "vpn-bot-subscription.service"), ("ip2asn", "vpn-bot-ip2asn.service")):
        idx, entry = rows[f"/etc/vpn-bot/env/{name}.env"]
        src, _dst, mode, owner, cls, role, opts = entry.split("|")
        assert (src, mode, owner, cls, role) == (f"deploy/service-env/{name}.keys", "0640", "root:vpn-bot",
                                                 "plain", "main")
        assert "render=service-env" in opts.split(";")
        assert idx < rows[f"/etc/systemd/system/{unit}"][0]
    assert "render=service-env" in rows["/etc/vpn-bot/env/hy2-auth.env"][1]
