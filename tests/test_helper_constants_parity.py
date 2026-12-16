"""The root helpers' hardcoded names match the bot's defaults (audit Z04/Z08).

``vpn-bot-socks5-user`` (LOGIN_PREFIX) and ``vpn-bot-mtproxy-apply`` (TARGET_DIR and the
files under it, SERVICE_NAME) keep their names hardcoded on purpose: a root helper must not
take paths or names from configuration the bot can write. So nothing ties them to the bot's
settings but this test: a default changed on one side alone fails here, not on a host
where the bot and its helper quietly disagree.
"""

from __future__ import annotations

import dataclasses
import importlib.machinery
import importlib.util
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

import pytest

from config.settings import Settings, load_settings

ROOT = Path(__file__).resolve().parent.parent
HELPERS = ROOT / "deploy" / "helpers"


def _load(name: str) -> Iterator[ModuleType]:
    loader = importlib.machinery.SourceFileLoader(f"{name.replace('-', '_')}_parity", str(HELPERS / name))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = module  # dataclasses look their module up while it executes
    try:
        loader.exec_module(module)
        yield module
    finally:
        sys.modules.pop(loader.name, None)


@pytest.fixture
def socks5_user() -> Iterator[ModuleType]:
    yield from _load("vpn-bot-socks5-user")


@pytest.fixture
def mtproxy_apply() -> Iterator[ModuleType]:
    yield from _load("vpn-bot-mtproxy-apply")


_KEYS = (
    "SOCKS5_LOGIN_PREFIX", "MTPROTO_SERVICE_NAME", "MTPROTO_CONFIG_DIR", "MTPROTO_MANAGED_DIR",
    "MTPROTO_MANAGED_SECRETS_PATH", "MTPROTO_MANAGED_ENV_PATH",
)


@pytest.fixture
def loaded(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Settings:
    """What load_settings() makes of a .env that does not set these keys."""
    for key in _KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("BOT_TOKEN", "token")
    monkeypatch.setenv("ADMIN_IDS", "1")
    monkeypatch.setenv("DB_PATH", str(tmp_path / "vpn.db"))
    return load_settings(tmp_path / "absent.env")


def _field_default(name: str) -> object:
    for field in dataclasses.fields(Settings):
        if field.name == name:
            return field.default
    raise AssertionError(f"Settings has no field {name}")


def test_the_socks5_login_prefix_is_the_bots_default(socks5_user: ModuleType, loaded: Settings) -> None:
    assert socks5_user.LOGIN_PREFIX == _field_default("socks5_login_prefix") == loaded.socks5_login_prefix


def test_the_mtproxy_names_are_the_bots_defaults(mtproxy_apply: ModuleType, loaded: Settings) -> None:
    pairs = {
        "SERVICE_NAME": (mtproxy_apply.SERVICE_NAME, "mtproto_service_name"),
        "TARGET_DIR": (str(mtproxy_apply.TARGET_DIR), "mtproto_managed_dir"),
        "TARGET_SECRETS": (str(mtproxy_apply.TARGET_SECRETS), "mtproto_managed_secrets_path"),
        "TARGET_ENV": (str(mtproxy_apply.TARGET_ENV), "mtproto_managed_env_path"),
    }
    for helper_name, (value, field) in pairs.items():
        assert value == str(_field_default(field)), f"{helper_name} vs Settings.{field}"
        assert value == str(getattr(loaded, field)), f"{helper_name} vs load_settings().{field}"


def test_the_env_example_shows_the_helpers_values(socks5_user: ModuleType, mtproxy_apply: ModuleType) -> None:
    """.env.example is what an operator copies: it must not suggest a value the helper ignores."""
    example: dict[str, str] = {}
    for line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines():
        key, sep, value = line.partition("=")
        if sep and key in _KEYS:
            example[key] = value.strip()
    assert example.get("SOCKS5_LOGIN_PREFIX") == socks5_user.LOGIN_PREFIX
    assert example.get("MTPROTO_SERVICE_NAME") == mtproxy_apply.SERVICE_NAME
    assert example.get("MTPROTO_MANAGED_DIR") == str(mtproxy_apply.TARGET_DIR)
    assert example.get("MTPROTO_MANAGED_SECRETS_PATH") == str(mtproxy_apply.TARGET_SECRETS)
    assert example.get("MTPROTO_MANAGED_ENV_PATH") == str(mtproxy_apply.TARGET_ENV)
