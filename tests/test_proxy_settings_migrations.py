
import asyncio
import re
import sqlite3
from pathlib import Path

import pytest

from config.settings import SettingsError, load_settings
from db.database import CURRENT_SCHEMA_VERSION, Database


def _base_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("BOT_TOKEN", "token")
    monkeypatch.setenv("ADMIN_IDS", "1")
    monkeypatch.setenv("DB_PATH", str(tmp_path / "vpn.db"))
    for name in (
        "SOCKS5_ENABLED",
        "SOCKS5_HOST",
        "SOCKS5_PORT",
        "SOCKS5_LOGIN_PREFIX",
        "MTPROTO_ENABLED",
        "MTPROTO_MODE",
        "MTPROTO_HOST",
        "MTPROTO_PORT",
        "MTPROTO_SECRET",
        "MTPROTO_SERVICE_NAME",
        "MTPROTO_BINARY_PATH",
        "MTPROTO_RUN_USER",
        "MTPROTO_RUN_GROUP",
        "MTPROTO_CONFIG_DIR",
        "MTPROTO_PROXY_SECRET_PATH",
        "MTPROTO_PROXY_MULTI_CONF_PATH",
        "MTPROTO_MANAGED_DIR",
        "MTPROTO_MANAGED_SECRETS_PATH",
        "MTPROTO_MANAGED_ENV_PATH",
        "MTPROTO_MANAGED_WRAPPER_PATH",
        "MTPROTO_BACKUP_DIR",
        "MTPROTO_INTERNAL_STATS_PORT",
        "MTPROTO_WORKERS",
        "MTPROTO_APPLY_TIMEOUT_SECONDS",
        "MTPROTO_ROLLBACK_ON_APPLY_FAILURE",
        "MTPROTO_KEEP_LAST_BACKUPS",
        "PRIVILEGE_HELPERS_ENABLED",
        "HELPER_STAGING_ROOT",
        "SOCKS5_USER_HELPER_PATH",
        "XRAY_APPLY_HELPER_PATH",
        "AWG_APPLY_HELPER_PATH",
        "MTPROTO_APPLY_HELPER_PATH",
        "XRAY_HELPER_STAGING_DIR",
        "AWG_HELPER_STAGING_DIR",
        "MTPROTO_HELPER_STAGING_DIR",
    ):
        monkeypatch.delenv(name, raising=False)


def test_socks5_disabled_does_not_require_host_or_port(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _base_env(monkeypatch, tmp_path)

    settings = load_settings()

    assert settings.socks5_enabled is False
    assert settings.socks5_host == ""
    assert settings.socks5_port is None
    assert settings.privilege_helpers_enabled is False


def test_privilege_helper_settings_are_explicit_opt_in(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _base_env(monkeypatch, tmp_path)
    monkeypatch.setenv("PRIVILEGE_HELPERS_ENABLED", "true")
    # api apply mode is incompatible with privilege helpers, so helper mode requires a
    # non-api apply mode (restart/reload) — set it here to match a valid deployment.
    monkeypatch.setenv("XRAY_APPLY_MODE", "restart")
    monkeypatch.setenv("HELPER_STAGING_ROOT", "/run/custom-vpn-bot")
    monkeypatch.setenv("SOCKS5_USER_HELPER_PATH", "/usr/local/sbin/custom-socks")

    settings = load_settings()

    assert settings.privilege_helpers_enabled is True
    assert settings.helper_staging_root == Path("/run/custom-vpn-bot")
    assert settings.socks5_user_helper_path == Path("/usr/local/sbin/custom-socks")
    assert settings.xray_helper_staging_dir == Path("/run/custom-vpn-bot/xray")
    assert settings.awg_helper_staging_dir == Path("/run/custom-vpn-bot/awg")
    assert settings.mtproto_helper_staging_dir == Path("/run/custom-vpn-bot/mtproxy")


def test_socks5_enabled_requires_host_and_port(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _base_env(monkeypatch, tmp_path)
    monkeypatch.setenv("SOCKS5_ENABLED", "true")
    monkeypatch.setenv("SOCKS5_PORT", "31337")

    with pytest.raises(SettingsError, match="SOCKS5_HOST"):
        load_settings()

    monkeypatch.setenv("SOCKS5_HOST", "127.0.0.1")
    monkeypatch.delenv("SOCKS5_PORT", raising=False)

    with pytest.raises(SettingsError, match="SOCKS5_PORT"):
        load_settings()


@pytest.mark.parametrize("port", ["0", "65536", "bad"])
def test_socks5_port_validation(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, port: str) -> None:
    _base_env(monkeypatch, tmp_path)
    monkeypatch.setenv("SOCKS5_ENABLED", "true")
    monkeypatch.setenv("SOCKS5_HOST", "127.0.0.1")
    monkeypatch.setenv("SOCKS5_PORT", port)

    with pytest.raises(SettingsError, match="SOCKS5_PORT"):
        load_settings()


@pytest.mark.parametrize("prefix", ["root", "admin", "user", "test", "ubuntu", "www", "daemon", "bad-prefix"])
def test_socks5_login_prefix_validation(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, prefix: str) -> None:
    _base_env(monkeypatch, tmp_path)
    monkeypatch.setenv("SOCKS5_LOGIN_PREFIX", prefix)

    with pytest.raises(SettingsError, match="SOCKS5_LOGIN_PREFIX"):
        load_settings()


def test_mtproto_disabled_does_not_require_host_or_secret(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _base_env(monkeypatch, tmp_path)

    settings = load_settings()

    assert settings.mtproto_enabled is False
    assert settings.mtproto_host == ""
    assert settings.mtproto_secret == ""


def test_mtproto_enabled_requires_host_and_secret(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _base_env(monkeypatch, tmp_path)
    monkeypatch.setenv("MTPROTO_ENABLED", "true")
    monkeypatch.setenv("MTPROTO_SECRET", "a" * 32)

    with pytest.raises(SettingsError, match="MTPROTO_HOST"):
        load_settings()

    monkeypatch.setenv("MTPROTO_HOST", "127.0.0.1")
    monkeypatch.delenv("MTPROTO_SECRET", raising=False)

    with pytest.raises(SettingsError, match="MTPROTO_SECRET"):
        load_settings()


def test_mtproto_managed_does_not_require_static_secret(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _base_env(monkeypatch, tmp_path)
    monkeypatch.setenv("MTPROTO_ENABLED", "true")
    monkeypatch.setenv("MTPROTO_MODE", "managed")
    monkeypatch.setenv("MTPROTO_HOST", "127.0.0.1")

    settings = load_settings()

    assert settings.mtproto_enabled is True
    assert settings.mtproto_mode == "managed"
    assert settings.mtproto_secret == ""
    assert settings.mtproto_service_name == "mtproxy"
    assert settings.mtproto_managed_dir == Path("/etc/mtproxy/vpn-bot")
    assert settings.mtproto_managed_secrets_path == Path("/etc/mtproxy/vpn-bot/managed-secrets.json")
    assert settings.mtproto_managed_env_path == Path("/etc/mtproxy/vpn-bot/mtproxy.env")
    assert settings.mtproto_backup_dir == Path("/etc/mtproxy/vpn-bot/backups")


def test_mtproto_managed_requires_managed_paths_when_blank(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _base_env(monkeypatch, tmp_path)
    monkeypatch.setenv("MTPROTO_ENABLED", "true")
    monkeypatch.setenv("MTPROTO_MODE", "managed")
    monkeypatch.setenv("MTPROTO_HOST", "127.0.0.1")
    monkeypatch.setenv("MTPROTO_MANAGED_SECRETS_PATH", "")

    with pytest.raises(SettingsError, match="MTPROTO_MANAGED_SECRETS_PATH"):
        load_settings()


@pytest.mark.parametrize("port", ["0", "65536", "bad"])
def test_mtproto_port_validation(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, port: str) -> None:
    _base_env(monkeypatch, tmp_path)
    monkeypatch.setenv("MTPROTO_PORT", port)

    with pytest.raises(SettingsError, match="MTPROTO_PORT"):
        load_settings()


@pytest.mark.parametrize(("name", "value"), [("MTPROTO_WORKERS", "0"), ("MTPROTO_APPLY_TIMEOUT_SECONDS", "0")])
def test_mtproto_managed_numeric_validation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    name: str,
    value: str,
) -> None:
    _base_env(monkeypatch, tmp_path)
    monkeypatch.setenv("MTPROTO_ENABLED", "true")
    monkeypatch.setenv("MTPROTO_MODE", "managed")
    monkeypatch.setenv("MTPROTO_HOST", "127.0.0.1")
    monkeypatch.setenv(name, value)

    with pytest.raises(SettingsError, match=name):
        load_settings()


def test_mtproto_secret_is_not_in_settings_repr(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _base_env(monkeypatch, tmp_path)
    monkeypatch.setenv("MTPROTO_ENABLED", "true")
    monkeypatch.setenv("MTPROTO_HOST", "127.0.0.1")
    monkeypatch.setenv("MTPROTO_SECRET", "super-secret")

    settings = load_settings()

    assert "super-secret" not in repr(settings)


def test_proxy_accesses_migration_from_legacy_schema_is_idempotent(tmp_path: Path) -> None:
    # Only the table has to be stripped: the proxy_accesses indexes live in
    # db/indexes.sql, which bootstrap runs AFTER the migration that recreates the
    # table, so they can no longer be reached before their columns exist.
    schema = Path("db/schema.sql").read_text(encoding="utf-8")
    schema = re.sub(
        r"\nCREATE TABLE IF NOT EXISTS proxy_accesses \(.*?\n\);\n",
        "\n",
        schema,
        flags=re.S,
    )
    old_schema_path = tmp_path / "schema_v7.sql"
    old_schema_path.write_text(schema, encoding="utf-8")

    async def run() -> None:
        db = Database(tmp_path / "vpn.db")
        await db.connect()
        try:
            await db.bootstrap(old_schema_path)
            await db.bootstrap(old_schema_path)
            row = await db.conn.execute_fetchone("SELECT value FROM schema_meta WHERE key = 'schema_version'")
            assert row is not None
            assert int(row["value"]) == CURRENT_SCHEMA_VERSION
            table = await db.conn.execute_fetchone(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'proxy_accesses'"
            )
            assert table is not None
        finally:
            await db.close()

    asyncio.run(run())


def test_proxy_accesses_v9_migration_preserves_static_records_and_is_idempotent(tmp_path: Path) -> None:
    old_schema = Path("db/schema.sql").read_text(encoding="utf-8")
    old_schema = old_schema.replace("'revoked','revoke_failed','inactive'", "'revoked','inactive'")
    old_schema = old_schema.replace("  secret_fingerprint TEXT,\n  apply_generation INTEGER NOT NULL DEFAULT 0,\n", "")
    old_schema = old_schema.replace("  activated_at TEXT,\n  last_apply_at TEXT,\n", "")
    # A v8 proxy_accesses has no secret_fingerprint column, yet db/indexes.sql
    # declares an index ON it — and this still bootstraps, because that file runs
    # after _migrate_proxy_accesses_v9 has rebuilt the table. The same statement in
    # the baseline would raise "no such column" before the migration ever ran.
    old_schema_path = tmp_path / "schema_v8.sql"
    old_schema_path.write_text(old_schema, encoding="utf-8")

    async def run() -> None:
        db = Database(tmp_path / "vpn.db")
        await db.connect()
        try:
            await db.conn.executescript(old_schema)
            await db.conn.execute(
                "INSERT INTO schema_meta (key, value) VALUES ('schema_version', '8') "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value"
            )
            await db.conn.execute(
                """
                INSERT INTO users (telegram_user_id, username, first_name, role, created_at, updated_at)
                VALUES (1, 'admin', 'Admin', 'SUPERADMIN', 'now', 'now'),
                       (100, 'user', 'User', 'APPROVED_USER', 'now', 'now')
                """
            )
            await db.conn.execute(
                """
                INSERT INTO proxy_accesses (
                  owner_user_id, username, access_type, status,
                  payload_json, public_payload_json,
                  created_at, updated_at, created_by
                )
                VALUES (100, 'user', 'mtproto', 'active', '{"type":"mtproto"}', '{"type":"mtproto"}', 'now', 'now', 100)
                """
            )
            await db.commit()

            await db.bootstrap(old_schema_path)
            await db.bootstrap(old_schema_path)

            row = await db.conn.execute_fetchone("SELECT value FROM schema_meta WHERE key = 'schema_version'")
            assert row is not None
            assert int(row["value"]) == CURRENT_SCHEMA_VERSION
            columns = await db.conn.execute_fetchall("PRAGMA table_info(proxy_accesses)")
            column_names = {str(item["name"]) for item in columns}
            assert {"secret_fingerprint", "apply_generation", "activated_at", "last_apply_at"} <= column_names
            access = await db.conn.execute_fetchone("SELECT * FROM proxy_accesses WHERE access_type = 'mtproto'")
            assert access is not None
            assert access["status"] == "active"
            await db.conn.execute(
                """
                INSERT INTO proxy_accesses (
                  owner_user_id, access_type, status, payload_json, public_payload_json,
                  created_at, updated_at, created_by
                )
                VALUES (100, 'mtproto', 'revoke_failed', '{}', '{}', 'now', 'now', 1)
                """
            )
        finally:
            await db.close()

    asyncio.run(run())


def test_proxy_access_unique_live_per_user_type(tmp_path: Path) -> None:
    async def run() -> None:
        db = Database(tmp_path / "vpn.db")
        await db.connect()
        try:
            await db.bootstrap()
            await db.conn.execute(
                """
                INSERT INTO users (telegram_user_id, username, first_name, role, created_at, updated_at)
                VALUES (1, 'admin', 'Admin', 'SUPERADMIN', 'now', 'now'),
                       (100, 'user', 'User', 'APPROVED_USER', 'now', 'now')
                """
            )
            await db.conn.execute(
                """
                INSERT INTO proxy_accesses (
                  owner_user_id, access_type, status, payload_json, public_payload_json,
                  created_at, updated_at, created_by
                )
                VALUES (100, 'mtproto', 'active', '{}', '{}', 'now', 'now', 1)
                """
            )
            await db.commit()
            with pytest.raises(sqlite3.IntegrityError):
                await db.conn.execute(
                    """
                    INSERT INTO proxy_accesses (
                      owner_user_id, access_type, status, payload_json, public_payload_json,
                      created_at, updated_at, created_by
                    )
                    VALUES (100, 'mtproto', 'pending_apply', '{}', '{}', 'now', 'now', 1)
                    """
                )
            await db.rollback()
            await db.conn.execute(
                """
                INSERT INTO proxy_accesses (
                  owner_user_id, access_type, status, payload_json, public_payload_json,
                  created_at, updated_at, created_by
                )
                VALUES (100, 'socks5', 'active', '{}', '{}', 'now', 'now', 1),
                       (100, 'mtproto', 'revoked', '{}', '{}', 'now', 'now', 1)
                """
            )
        finally:
            await db.close()

    asyncio.run(run())


def test_proxy_access_unique_live_migration_fails_on_existing_duplicates(tmp_path: Path) -> None:
    old_schema = Path("db/schema.sql").read_text(encoding="utf-8")
    old_schema = re.sub(r"\nCREATE UNIQUE INDEX IF NOT EXISTS idx_proxy_accesses_one_live_per_user_type.*?;\n", "\n", old_schema, flags=re.S)
    old_schema_path = tmp_path / "schema_v9_duplicate.sql"
    old_schema_path.write_text(old_schema, encoding="utf-8")

    async def run() -> None:
        db = Database(tmp_path / "vpn.db")
        await db.connect()
        try:
            await db.conn.executescript(old_schema)
            await db.conn.execute(
                "INSERT INTO schema_meta (key, value) VALUES ('schema_version', '9') "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value"
            )
            await db.conn.execute(
                """
                INSERT INTO users (telegram_user_id, username, first_name, role, created_at, updated_at)
                VALUES (1, 'admin', 'Admin', 'SUPERADMIN', 'now', 'now'),
                       (100, 'user', 'User', 'APPROVED_USER', 'now', 'now')
                """
            )
            await db.conn.execute(
                """
                INSERT INTO proxy_accesses (
                  owner_user_id, access_type, status, payload_json, public_payload_json,
                  created_at, updated_at, created_by
                )
                VALUES (100, 'mtproto', 'active', '{}', '{}', 'now', 'now', 1),
                       (100, 'mtproto', 'pending_revoke', '{}', '{}', 'now', 'now', 1)
                """
            )
            await db.commit()

            with pytest.raises(RuntimeError, match="дубли live proxy_accesses"):
                await db.bootstrap(old_schema_path)
        finally:
            await db.close()

    asyncio.run(run())


# Invariant (cross-zone Z04/Z08): MTPROTO_RUN_USER / MTPROTO_RUN_GROUP never name
# root (by name, as "0", or as a uid/gid-0 alias) and are never empty — such a
# value is replaced by the dedicated "mtproxy" account with a WARNING, and the
# bot still starts (the .env carried it before), in managed mode too.
@pytest.mark.parametrize(
    ("user", "group", "want_user", "want_group"),
    [
        pytest.param("nobody", "nogroup", "nobody", "nogroup", id="unprivileged-kept"),
        pytest.param("root", "root", "mtproxy", "mtproxy", id="root"),
        pytest.param("0", "0", "mtproxy", "mtproxy", id="numeric-zero"),
        pytest.param("", "", "mtproxy", "mtproxy", id="empty"),
        pytest.param("  ", "\t", "mtproxy", "mtproxy", id="blank"),
    ],
)
def test_mtproto_run_account_is_never_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture,
    user: str, group: str, want_user: str, want_group: str,
) -> None:
    _base_env(monkeypatch, tmp_path)
    monkeypatch.setenv("MTPROTO_ENABLED", "true")
    monkeypatch.setenv("MTPROTO_MODE", "managed")
    monkeypatch.setenv("MTPROTO_HOST", "proxy.example.net")
    monkeypatch.setenv("MTPROTO_RUN_USER", user)
    monkeypatch.setenv("MTPROTO_RUN_GROUP", group)

    with caplog.at_level("WARNING", logger="config.settings"):
        settings = load_settings()

    assert (settings.mtproto_run_user, settings.mtproto_run_group) == (want_user, want_group)
    assert ("dedicated 'mtproxy' account" in caplog.text) is (want_user != user)


def test_mtproto_run_account_uid_zero_alias_is_replaced(monkeypatch: pytest.MonkeyPatch) -> None:
    import pwd
    import types

    from config import settings as settings_module

    monkeypatch.setattr(pwd, "getpwnam", lambda name: types.SimpleNamespace(pw_uid=0 if name == "toor" else 991))
    assert settings_module._mtproto_run_account("MTPROTO_RUN_USER", "toor", group=False) == "mtproxy"
    assert settings_module._mtproto_run_account("MTPROTO_RUN_USER", "svc", group=False) == "svc"
