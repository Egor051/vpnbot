"""Documentation-drift guard for environment variables.

Every environment variable that ``config/settings.py`` actually reads must be
documented in the canonical reference (``docs/configuration.md``) and, unless it
is a legacy alias, also offered in the .env.example template. This catches the
case where a new tunable is wired into settings but never surfaced to operators
(exactly how ``WARP_PING_TARGET`` slipped through once).

The doc corpus is the README plus every English doc under ``docs/`` (``.ru.md``
mirrors are excluded), so a variable documented in any of them counts.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SETTINGS = ROOT / "config" / "settings.py"
ENV_EXAMPLE = ROOT / ".env.example"
README = ROOT / "README.md"
DOCS = ROOT / "docs"


def _docs_corpus() -> str:
    """README + every English doc (excluding ``*.ru.md`` mirrors)."""
    parts = [README.read_text()]
    parts.extend(
        p.read_text()
        for p in sorted(DOCS.rglob("*.md"))
        if not p.name.endswith(".ru.md")
    )
    return "\n".join(parts)


# Helper calls in settings.py whose first string argument is an env var name.
_ENV_CALL = re.compile(
    r"(?:os\.getenv|_required|_optional|_optional_path|_int|_int_range|_optional_int_range"
    r"|_int_list_positive|_path_list|_glob_list|_bool|_choice|_fernet_key"
    r"|_param_int|_param_bool|_param_choice|_param_days)\(\s*\"([A-Z][A-Z0-9_]*)\""
)

# Legacy aliases: accepted for backwards compatibility, documented as aliases in
# README, intentionally NOT advertised in .env.example for new deployments.
LEGACY_ALIASES = frozenset(
    {
        "XRAY_SERVER_ADDRESS",
        "XRAY_SERVER_PORT",
        "XRAY_PUBLIC_KEY",
        "XRAY_SERVER_NAME",
        "AWG_CLIENT_DNS",
        "WARP_PROXY_EGRESS",
    }
)


def _settings_env_vars() -> set[str]:
    return set(_ENV_CALL.findall(SETTINGS.read_text()))


def test_every_setting_is_documented_in_readme() -> None:
    corpus = _docs_corpus()
    undocumented = sorted(v for v in _settings_env_vars() if v not in corpus)
    assert not undocumented, f"env vars read by settings.py but absent from README.md/docs: {undocumented}"


def test_non_alias_settings_are_in_env_example() -> None:
    env_text = ENV_EXAMPLE.read_text()
    missing = sorted(
        v
        for v in _settings_env_vars()
        if v not in LEGACY_ALIASES and v not in env_text
    )
    assert not missing, f"env vars missing from .env.example (add as commented/placeholder): {missing}"


def test_env_example_has_no_dead_variables() -> None:
    """Anything assigned in .env.example must be a real setting (or a known alias)."""
    declared = set(re.findall(r"^\s*#?\s*([A-Z][A-Z0-9_]*)=", ENV_EXAMPLE.read_text(), re.M))
    known = _settings_env_vars() | LEGACY_ALIASES
    dead = sorted(declared - known)
    assert not dead, f".env.example declares variables not read by settings.py: {dead}"


# The canonical reference is docs/configuration.md + its Russian twin. The corpus test
# above accepts a variable mentioned anywhere in any English doc, so one documented
# only in, say, docs/relay.md — or missing from the Russian reference altogether —
# passed. These pin the reference itself, in both languages, matched as whole names
# (SOCKS5_PORT must not count as documented because SOCKS5_PORTS is).
CONFIG_DOCS = (DOCS / "configuration.md", DOCS / "configuration.ru.md")
_TABLE_ROW_VAR = re.compile(r"^\|\s*`([A-Z][A-Z0-9_]+)`", re.M)


def _mentions(text: str, var: str) -> bool:
    return re.search(rf"(?<![A-Z0-9_]){var}(?![A-Z0-9_])", text) is not None


def test_every_setting_is_in_the_canonical_reference_in_both_languages() -> None:
    for doc in CONFIG_DOCS:
        text = doc.read_text(encoding="utf-8")
        missing = sorted(v for v in _settings_env_vars() if not _mentions(text, v))
        assert not missing, f"{doc.name} does not document: {missing}"


def test_both_references_have_a_row_for_the_same_variables() -> None:
    en, ru = (set(_TABLE_ROW_VAR.findall(doc.read_text(encoding="utf-8"))) for doc in CONFIG_DOCS)
    assert en == ru, f"rows only in configuration.md: {sorted(en - ru)}; only in .ru.md: {sorted(ru - en)}"


def test_reference_rows_name_only_real_settings() -> None:
    from config.settings import LEGACY_OFFSITE_ENV_VARS, LEGACY_RELAY_ENV_VARS

    known = _settings_env_vars() | LEGACY_ALIASES | set(LEGACY_RELAY_ENV_VARS) | set(LEGACY_OFFSITE_ENV_VARS)
    for doc in CONFIG_DOCS:
        rows = set(_TABLE_ROW_VAR.findall(doc.read_text(encoding="utf-8")))
        assert not rows - known, f"{doc.name} documents variables settings.py does not read: {sorted(rows - known)}"
