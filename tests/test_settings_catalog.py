"""config/settings_catalog.py — the parameters «⚙️ Параметры» offers (docs/parameters.md).

One row, four readers: load_settings takes the factory value and the range from it, the screen
shows it, the root helper checks a change against its own copy (SETTINGS of
scripts/wizard/vpn-bot-wizard-lib), .env.example documents it. They must agree.
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

import pytest
from test_wizard_helpers import WIZ

from config.settings import SettingsError, load_settings
from config.settings_catalog import (
    BOOL,
    CATALOG,
    CHOICE,
    DAYS,
    GROUPS,
    INT,
    NOT_OFFERED,
    PARAMETERS,
    PROTOCOL_FLAGS,
    SUBSCRIPTION,
    TEXT,
    Parameter,
)
from i18n import en, ru
from services import settings_param
from services.settings_params import spell
from utils.redact import redact_value

ROOT = Path(__file__).resolve().parents[1]
FLAGS = set(PROTOCOL_FLAGS.values())


@pytest.fixture(scope="module")
def lib() -> Iterator[ModuleType]:
    loader = importlib.machinery.SourceFileLoader("vpn_bot_wizard_lib_catalog_test", str(WIZ / "vpn-bot-wizard-lib"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = module
    try:
        loader.exec_module(module)
        yield module
    finally:
        sys.modules.pop(loader.name, None)


def _documented() -> set[str]:
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    return set(re.findall(r"^#? ?([A-Z][A-Z0-9_]*)=", text, re.M))


def test_every_variable_is_offered_or_has_a_reason() -> None:
    offered = set(PARAMETERS)
    assert len(CATALOG) == len(offered), "a parameter twice"
    assert not offered & set(NOT_OFFERED)
    known = offered | set(NOT_OFFERED)
    assert _documented() - known == set(), "neither in the catalogue nor in NOT_OFFERED"
    assert known - _documented() == set(), "not in .env.example"
    assert all(len(reason) > 5 for reason in NOT_OFFERED.values())


def test_no_secret_path_or_address_is_offered() -> None:
    for name in PARAMETERS:
        assert not re.search(r"TOKEN|SECRET|PASSWORD|LOGIN|_PATH|_HOST$|_PORT$|_SNI$|_DIR$|_SERVICE|ADMIN_IDS|HELPER", name), name


def test_the_helper_has_the_same_table(lib: ModuleType) -> None:
    assert set(lib.SETTINGS) == set(PARAMETERS) | FLAGS
    for param in CATALOG:
        spec = lib.SETTINGS[param.name]
        assert (spec.kind, spec.floor, spec.choices, spec.services) == (param.kind, param.floor, param.choices, param.services), param.name
        if param.kind in (INT, DAYS, TEXT):
            assert (spec.minimum, spec.maximum) == (param.minimum, param.maximum), param.name
    for flag in FLAGS:
        assert lib.SETTINGS[flag].kind == "flag"


def test_what_restarts_is_what_reads_the_variable() -> None:
    """The subscription endpoint reads only its allowlist: a parameter it does not restart for
    must be one it does not use, one it restarts for must be in its file."""
    keys = {line.strip() for line in (ROOT / "deploy/service-env/subscription.keys").read_text(encoding="utf-8").splitlines()}
    for param in CATALOG:
        if SUBSCRIPTION in param.services:
            assert param.name in keys, param.name


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    import os

    for name in _documented():
        # setenv first: load_settings puts the file's values into os.environ, and only what
        # monkeypatch knows of is put back.
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    assert "BOT_TOKEN" not in os.environ
    return monkeypatch


def _load(tmp_path: Path, **values: str) -> object:
    env = tmp_path / ".env"
    env.write_text("BOT_TOKEN=1:x\nADMIN_IDS=1\n" + "".join(f"{k}={v}\n" for k, v in values.items()), encoding="utf-8")
    return load_settings(env)


def test_load_settings_starts_with_the_factory_values(clean_env: pytest.MonkeyPatch, tmp_path: Path) -> None:
    settings = _load(tmp_path)
    for param in CATALOG:
        assert getattr(settings, param.name.lower()) == param.default, param.name


@pytest.mark.parametrize("param", [p for p in CATALOG if p.kind == INT], ids=lambda p: p.name)
def test_load_settings_refuses_what_the_range_does_not_have(clean_env: pytest.MonkeyPatch, tmp_path: Path, param: Parameter) -> None:
    for value in (param.minimum - 1, param.maximum + 1):
        clean_env.delenv(param.name, raising=False)
        with pytest.raises(SettingsError):
            _load(tmp_path, **{param.name: str(value)})


def _samples(param: Parameter) -> list[str]:
    if param.kind == INT:
        return [str(v) for v in {param.minimum - 1, param.minimum, 0, 1, param.floor, param.maximum, param.maximum + 1, *map(int, param.presets)}]
    if param.kind == DAYS:
        return ["", "1", "30,7,1", "0", "3651", "7;1", "x", ",".join(["1"] * 11)]
    if param.kind == TEXT:
        return ["🇩🇪", "x" * 16, "x" * 17, "", "a b", "#", "$X", "a\n", '"', "\\", "=", "\x07"]
    return ["true", "false", "yes", "", *param.choices, "chromium"]


@pytest.mark.parametrize("param", CATALOG, ids=lambda p: p.name)
def test_the_bot_and_the_helper_take_the_same_values(lib: ModuleType, param: Parameter) -> None:
    for value in _samples(param):
        raw = settings_param.encode({param.name: value})
        try:
            decoded = lib.parse_settings(raw)
        except lib.WizardError:
            assert not settings_param.valid(raw), (param.name, value)
            continue
        assert settings_param.decode(raw) == decoded == {param.name: value}
        assert redact_value(raw) == raw, "a stored run is started again from its parameters"
    reset = settings_param.encode({param.name: None})
    assert lib.parse_settings(reset) == settings_param.decode(reset) == {param.name: None}
    for preset in param.presets:
        assert settings_param.allowed(param, str(preset)), (param.name, preset)
    assert settings_param.allowed(param, spell(param.default)), param.name


def test_a_change_of_everything_fits_one_run(lib: ModuleType) -> None:
    raw = settings_param.encode({**{p.name: spell(p.default) for p in CATALOG}, **dict.fromkeys(FLAGS, "true")})
    assert redact_value(raw) == raw and len(raw) < 4096
    assert len(lib.parse_settings(raw)) == len(CATALOG) + len(FLAGS)


@pytest.mark.parametrize("raw", ["BOT_TOKEN:1", "SOCKS5_ENABLED:false", "SOCKS5_ENABLED:-", "ANOMALY_CHECK_INTERVAL", "KEY_MAX_TRIAL_DAYS:1;KEY_MAX_TRIAL_DAYS:2"])
def test_nothing_else_can_be_named(lib: ModuleType, raw: str) -> None:
    assert not settings_param.valid(raw)
    with pytest.raises(lib.WizardError):
        lib.parse_settings(raw)


def test_every_parameter_and_group_has_its_texts() -> None:
    for strings in (ru.STRINGS, en.STRINGS):
        for param in CATALOG:
            assert strings.get(param.text_key) and strings.get(param.about_key), param.name
            assert len(strings[param.text_key]) <= 50, "a button's label"
            if param.zero:
                assert strings.get(f"param_zero_{param.zero}")
            assert len(f"prm:v:{param.name}:".encode()) + max([0, *(len(str(p).encode()) for p in (*param.presets, *param.choices, "false"))]) <= 64
        for group in GROUPS:
            assert strings.get(f"param_group_{group}") and strings.get(f"param_group_{group}_about")
    assert {param.group for param in CATALOG} == set(GROUPS)
    assert all(param.kind in (INT, BOOL, CHOICE, DAYS, TEXT) for param in CATALOG)


# ── the edit of .env ──────────────────────────────────────────────────────────


@pytest.mark.parametrize(("before", "changes", "after"), [
    pytest.param("A=1\n# c\nKEY=x\nB=2\n", {"KEY": "y"}, "A=1\n# c\nKEY=y\nB=2\n", id="in_place"),
    pytest.param("KEY=1\nKEY=2\n", {"KEY": "3"}, "KEY=1\nKEY=3\n", id="the_last_one_counts"),
    pytest.param("KEY=1\nA=1\nKEY=2\n", {"KEY": None}, "A=1\n", id="reset_drops_all"),
    pytest.param("export KEY = '1'\r\nA=1\r\n", {"KEY": "2"}, "export KEY=2\r\nA=1\r\n", id="export_and_line_end"),
    pytest.param("A=1", {"KEY": "2"}, "A=1\nKEY=2\n", id="no_line_end_at_the_end"),
    pytest.param("", {"KEY": "2"}, "KEY=2\n", id="empty"),
    pytest.param("#KEY=1\n", {"KEY": "2"}, "#KEY=1\nKEY=2\n", id="a_comment_is_no_entry"),
    pytest.param('A="x\nKEY=1\ny"\nKEY=2\n', {"KEY": "3"}, 'A="x\nKEY=1\ny"\nKEY=3\n', id="inside_quotes"),
    pytest.param('KEY="a\nb"\nA=1\n', {"KEY": "3"}, "KEY=3\nA=1\n", id="a_value_of_two_lines"),
])
def test_exactly_the_asked_lines_change(lib: ModuleType, before: str, changes: dict[str, str | None], after: str) -> None:
    assert lib.edit_env(before, changes) == after
