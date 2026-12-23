"""Documentation content guards (doc-lint).

These tests assert that key operational and security guidance stays present — and
free of dangerous recommendations — in the project docs and READMEs. They check
*wording*, not runtime behaviour: the behavioural guarantees they describe are
enforced by the service / adapter / privileged-helper tests. They are kept
separate from the deploy-manifest guards (test_deploy_manifests_and_security_docs)
so that a docs rewrite fails here as a docs signal, rather than masquerading as a
privilege-separation regression.
"""

import importlib.metadata
import re
import sqlite3
from pathlib import Path

import pytest

from db.database import Database


ROOT = Path(__file__).resolve().parents[1]


def _read(relative_path: str) -> str:
    return (ROOT / relative_path).read_text(encoding="utf-8")


def test_readme_and_security_docs_do_not_recommend_recursive_user_chown() -> None:
    text = (
        _read("README.md")
        + "\n"
        + _read("docs/deployment.md")
        + "\n"
        + _read("docs/security/privilege-separation-plan.md")
        + "\n"
        + _read("deploy/helpers/README.md")
    )

    forbidden = re.compile(
        r"chown -R\s+(?:\"\$USER\":\"\$USER\"|\$USER:\$USER|vpn-bot:vpn-bot)\s+/opt/vpn-service(?:\s|$)"
    )
    assert forbidden.search(text) is None


def test_docs_require_nonroot_helper_preflight_postflight() -> None:
    check_path = ROOT / "deploy" / "check-nonroot-helper-mode.py"
    assert check_path.exists()

    text = (
        _read("README.md")
        + "\n"
        + _read("docs/deployment.md")
        + "\n"
        + _read("docs/operations.md")
        + "\n"
        + _read("docs/security/privilege-separation-plan.md")
        + "\n"
        + _read("deploy/helpers/README.md")
    )

    # Presence check only: the preflight/postflight script must be referenced in the
    # docs. A fixed occurrence count (>= 3) was brittle against harmless doc edits.
    assert "deploy/check-nonroot-helper-mode.py" in text
    assert "mandatory preflight and postflight" in text.lower()


def test_helper_install_docs_pin_ownership_and_modes() -> None:
    text = _read("deploy/helpers/README.md") + "\n" + _read("deploy/sudoers.d/vpn-bot.example")

    assert "root:root" in text
    assert "0755" in text
    assert "0440" in text
    assert "not a generic root shell" in text


def test_privilege_plan_mentions_required_components() -> None:
    text = _read("docs/security/privilege-separation-plan.md").lower()

    for term in (
        "xray",
        "awg",
        "socks5",
        "mtproto",
        "sqlite",
        ".env",
        "systemd",
    ):
        assert term in text


def test_helper_contracts_require_socks5_prefix_password_stdin_and_secret_redaction() -> None:
    text = (
        _read("docs/security/privilege-separation-plan.md")
        + "\n"
        + _read("deploy/helpers/README.md")
    ).lower()

    assert "configured login prefix" in text
    assert "password read from stdin" in text or "password remains stdin-only" in text
    assert "never print passwords" in text
    assert "never prints raw mtproto secrets" in text or "never print raw mtproto secrets" in text
    assert "redact" in text


# --------------------------------------------------------------------------- #
# README / CONTRIBUTING drift: each list below is checked against what it lists.
# --------------------------------------------------------------------------- #
READMES = ("README.md", "README_RU.md")
DEV_DOCS = (*READMES, "CONTRIBUTING.md")


def _section(relative_path: str, *titles: str) -> str:
    """The body of the first ``## <title>`` section of a Markdown file."""
    text = _read(relative_path)
    for title in titles:
        match = re.search(rf"^## {re.escape(title)}\n(.*?)(?=^## |\Z)", text, re.M | re.S)
        if match:
            return match.group(1)
    raise AssertionError(f"{relative_path}: no section {titles}")


async def test_the_readmes_name_every_table_a_fresh_database_has(tmp_path: Path) -> None:
    db = Database(tmp_path / "vpn.db")
    await db.connect()
    try:
        await db.bootstrap()
    finally:
        await db.close()
    with sqlite3.connect(tmp_path / "vpn.db") as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    tables -= {name for name in tables if name.startswith("sqlite_")}
    assert len(tables) > 20, tables

    for readme in READMES:
        section = _section(readme, "Database", "База данных")
        named = set(re.findall(r"`([a-z_]+)`", section))
        assert tables <= named, f"{readme}: tables missing from the Database section: {sorted(tables - named)}"
        assert named <= tables, f"{readme}: the Database section names tables a fresh database lacks: {sorted(named - tables)}"


def test_the_readmes_list_every_doc() -> None:
    # docs/releases/ is not documentation: the texts of the GitHub releases, one per version.
    english = sorted(
        path.relative_to(ROOT).as_posix()
        for path in (ROOT / "docs").rglob("*.md")
        if not path.name.endswith(".ru.md") and not {"images", "releases"} & set(path.relative_to(ROOT).parts)
    )
    assert "docs/configuration.md" in english

    for readme, docs in (
        ("README.md", english),
        ("README_RU.md", [doc.removesuffix(".md") + ".ru.md" for doc in english]),
    ):
        table = _section(readme, "Documentation", "Документация")
        listed = re.findall(r"^\| \[[^\]]+\]\(([^)]+)\)", table, re.M)
        missing = sorted(set(docs) - set(listed))
        assert not missing, f"{readme}: docs missing from the Documentation table: {missing}"
        assert len(listed) == len(set(listed)), f"{readme}: a doc is listed twice"
        for doc in listed:
            assert (ROOT / doc).is_file(), f"{readme}: the Documentation table links a missing {doc}"


def test_the_repository_layout_names_every_top_level_directory() -> None:
    packages = {path.parent.name for path in ROOT.glob("*/__init__.py")}
    expected = packages | {"deploy", "scripts", "tests", "docs", "data"}
    assert {"bot", "subscription_server", "i18n"} <= expected

    for readme in READMES:
        section = _section(readme, "Repository Layout", "Структура репозитория")
        block = re.search(r"```text\n(.*?)```", section, re.S)
        assert block, f"{readme}: no layout block"
        named = {line.split()[0].split("/")[0] for line in block.group(1).splitlines() if line.strip()}
        assert expected <= named, f"{readme}: directories missing from the layout: {sorted(expected - named)}"
        for entry in named:
            assert (ROOT / entry).exists(), f"{readme}: the layout names a missing {entry}"


def test_every_documented_mypy_command_checks_every_mypy_path() -> None:
    """The Makefile's MYPY_PATHS is the one list CI type-checks; a command spelled out in
    a doc that drops a package (subscription_server/ was missing) checks less than CI."""
    makefile = _read("Makefile")
    mypy_paths = set(re.search(r"^MYPY_PATHS = (.+)$", makefile, re.M).group(1).split())  # type: ignore[union-attr]
    assert "subscription_server/" in mypy_paths

    docs = [*DEV_DOCS, "AGENTS.md", "CLAUDE.md"] + [p.relative_to(ROOT).as_posix() for p in (ROOT / "docs").rglob("*.md")]
    for doc in docs:
        for line in _read(doc).splitlines():
            match = re.search(r"mypy --strict((?: [\w./-]+)+)", line)
            if match is None or not any(arg.endswith("/") for arg in match.group(1).split()):
                continue
            missing = mypy_paths - set(match.group(1).split())
            assert not missing, f"{doc}: `{line.strip()}` skips {sorted(missing)} (use make typecheck)"


def test_the_dev_docs_install_the_hashed_sets() -> None:
    for doc in DEV_DOCS:
        for line in _read(doc).splitlines():
            if re.match(r"\s*(?:\S*python\S* -m )?pip install\b", line):
                assert "--require-hashes" in line and "constraints" in line, f"{doc}: unhashed install: {line.strip()}"


def test_the_readmes_name_every_variable_redeploy_forwards() -> None:
    script = _read("scripts/redeploy.sh")
    array = re.search(r"^DEPLOY_ENV_PASSTHROUGH=\((.*?)^\)", script, re.M | re.S)
    assert array, "DEPLOY_ENV_PASSTHROUGH not found in scripts/redeploy.sh"
    forwarded = set(array.group(1).split())
    assert {"ALLOW_MODEL_SWITCH", "DEPLOY_REF"} <= forwarded

    for readme in READMES:
        text = _read(readme)
        missing = sorted(name for name in forwarded if f"`{name}`" not in text)
        assert not missing, f"{readme}: names redeploy.sh forwards that the deploy section omits: {missing}"
        assert "no-wrapper fallback" in text, f"{readme}: the no-wrapper fallback is missing"


def test_contributing_does_not_require_an_admin_id() -> None:
    """config/settings.py accepts an empty ADMIN_IDS (the installer's claim link makes the
    first superadmin); a guide that calls it required sends a contributor the wrong way."""
    text = _read("CONTRIBUTING.md")
    assert not re.search(r"ADMIN_IDS`?\s+(?:are|is)\s+required", text)
    assert not re.search(r"`BOT_TOKEN` and `ADMIN_IDS`\s+are\s+required", text)


def _spdx_family(identifier: str) -> str:
    if re.fullmatch(r"BSD-\d-Clause", identifier):
        return "BSD"
    return {"PSF-2.0": "PSF", "Python-2.0": "PSF"}.get(identifier, identifier)


def test_the_readmes_name_every_runtime_license() -> None:
    names = re.findall(r"^([A-Za-z0-9._-]+)==", _read("constraints-hashed.txt"), re.M)
    families: dict[str, str] = {}
    for name in names:
        try:
            expression = importlib.metadata.metadata(name).get("License-Expression") or ""
        except importlib.metadata.PackageNotFoundError:
            pytest.skip(f"{name} is not installed: the runtime set is not this interpreter's")
        for identifier in re.findall(r"[A-Za-z0-9.+-]+", expression):
            if identifier not in {"AND", "OR", "WITH"}:
                families[_spdx_family(identifier)] = name
    assert "MIT" in families

    for readme in READMES:
        section = _section(readme, "License", "Лицензия")
        listed = set(re.findall(r"[A-Za-z][A-Za-z0-9.-]*", section))
        missing = {family: package for family, package in families.items() if family not in listed}
        assert not missing, f"{readme}: runtime licenses the License section omits: {missing}"
