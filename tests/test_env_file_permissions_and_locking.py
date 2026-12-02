
import asyncio
import logging
import os
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from adapters.awg_config import AwgConfigAdapter
from adapters.errors import AwgConfigError, XrayConfigError
from adapters.file_lock import ConfigFileLock, ConfigLockBusyError
from adapters.xray_config import XrayConfigAdapter
from bot.messages import cap_telegram_html
from config.settings import SettingsError, load_settings
from db.database import Database
from utils.logging import setup_logging


def _base_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("BOT_TOKEN", "token")
    monkeypatch.setenv("ADMIN_IDS", "1")
    monkeypatch.setenv("DB_PATH", str(tmp_path / "vpn.db"))
    monkeypatch.setenv("LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("BOT_LOCK_PATH", str(tmp_path / "bot.lock"))
    monkeypatch.setenv("XRAY_CONFIG_PATH", str(tmp_path / "xray.json"))
    monkeypatch.setenv("AWG_CONFIG_PATH", str(tmp_path / "awg.conf"))
    monkeypatch.setenv("AWG_ENDPOINT_PORT", "443")


def test_strict_bool_env_rejects_invalid_value(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _base_env(monkeypatch, tmp_path)
    monkeypatch.setenv("XRAY_MANAGE_SHORT_IDS", "treu")

    with pytest.raises(SettingsError, match="boolean"):
        load_settings()


def test_strict_bool_env_accepts_explicit_false(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _base_env(monkeypatch, tmp_path)
    monkeypatch.setenv("BOT_DROP_PENDING_UPDATES", "off")
    monkeypatch.setenv("AWG_USE_PRESHARED_KEY", "0")

    settings = load_settings()

    assert settings.bot_drop_pending_updates is False
    assert settings.awg_use_preshared_key is False


def test_sqlite_synchronous_defaults_full_and_accepts_override(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _base_env(monkeypatch, tmp_path)
    monkeypatch.delenv("SQLITE_SYNCHRONOUS", raising=False)

    assert load_settings().sqlite_synchronous == "FULL"

    monkeypatch.setenv("SQLITE_SYNCHRONOUS", "normal")
    assert load_settings().sqlite_synchronous == "NORMAL"


def test_sqlite_synchronous_rejects_invalid_value(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _base_env(monkeypatch, tmp_path)
    monkeypatch.setenv("SQLITE_SYNCHRONOUS", "unsafe")

    with pytest.raises(SettingsError, match="SQLITE_SYNCHRONOUS"):
        load_settings()


def test_xray_invalid_network_type_rejected(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _base_env(monkeypatch, tmp_path)
    monkeypatch.setenv("XRAY_NETWORK_TYPE", "ws")

    with pytest.raises(SettingsError, match="XRAY_NETWORK_TYPE"):
        load_settings()


def test_xray_invalid_public_key_rejected_when_ready(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _base_env(monkeypatch, tmp_path)
    monkeypatch.setenv("XRAY_APPLY_MODE", "reload")
    monkeypatch.setenv("XRAY_PUBLIC_HOST", "vpn.example.com")
    monkeypatch.setenv("XRAY_REALITY_PUBLIC_KEY", "bad key!")
    monkeypatch.setenv("XRAY_SNI", "example.com")
    monkeypatch.setenv("XRAY_MANAGE_SHORT_IDS", "true")
    settings = load_settings()

    with pytest.raises(SettingsError, match="XRAY_REALITY_PUBLIC_KEY"):
        settings.validate_xray_ready()


def test_xray_current_valid_values_pass(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _base_env(monkeypatch, tmp_path)
    monkeypatch.setenv("XRAY_APPLY_MODE", "reload")
    monkeypatch.setenv("XRAY_PUBLIC_HOST", "vpn.example.com")
    monkeypatch.setenv("XRAY_REALITY_PUBLIC_KEY", "abc_DEF-123")
    monkeypatch.setenv("XRAY_SNI", "example.com")
    monkeypatch.setenv("XRAY_NETWORK_TYPE", "raw")
    monkeypatch.setenv("XRAY_FINGERPRINT", "firefox")
    monkeypatch.setenv("XRAY_MANAGE_SHORT_IDS", "true")

    load_settings().validate_xray_ready()


def test_symlink_config_path_rejected(tmp_path: Path) -> None:
    real_path = tmp_path / "real.json"
    real_path.write_text("{}", encoding="utf-8")
    link_path = tmp_path / "linked.json"
    try:
        link_path.symlink_to(real_path)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation is unavailable")

    with pytest.raises(XrayConfigError, match="symlink"):
        XrayConfigAdapter(
            config_path=link_path,
            service_name="xray",
            apply_mode="restart",
            inbound_tag="",
            allow_restart_on_rollback=False,
            backup=SimpleNamespace(),
            systemctl=SimpleNamespace(),
        )
    with pytest.raises(AwgConfigError, match="symlink"):
        AwgConfigAdapter(
            config_path=link_path,
            interface="awg0",
            backup=SimpleNamespace(),
            shell=SimpleNamespace(),
            persistent_keepalive=25,
        )


@pytest.mark.skipif(os.name != "posix", reason="fcntl lock timeout is POSIX-only")
def test_config_file_lock_times_out_when_held(tmp_path: Path) -> None:
    import fcntl

    target = tmp_path / "config.json"
    target.write_text("{}", encoding="utf-8")
    lock_path = target.with_name(f".{target.name}.lock")
    lock_path.touch()
    with lock_path.open("a+", encoding="utf-8") as held:
        fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        # The lock is held, so acquiring with a short timeout must raise rather than
        # hang. Assert the fact (the timeout fires) — not a wall-clock duration,
        # which flakes under CI load.
        with pytest.raises(ConfigLockBusyError, match="config lock busy"):
            with ConfigFileLock(target, timeout=0.05, poll_interval=0.01):
                pass
        fcntl.flock(held.fileno(), fcntl.LOCK_UN)


@pytest.mark.skipif(os.name != "posix", reason="POSIX modes are Linux-only")
def test_sqlite_and_log_files_are_private_on_posix(tmp_path: Path) -> None:
    async def run() -> None:
        db = Database(tmp_path / "data" / "vpn.db")
        await db.connect()
        try:
            await db.bootstrap()
            for path in (db.path, db.path.with_name(db.path.name + "-wal"), db.path.with_name(db.path.name + "-shm")):
                if path.exists():
                    assert stat.S_IMODE(path.stat().st_mode) == 0o600
        finally:
            await db.close()

    asyncio.run(run())
    setup_logging(tmp_path / "logs")
    try:
        assert stat.S_IMODE((tmp_path / "logs" / "bot.log").stat().st_mode) == 0o600
    finally:
        logging.getLogger().handlers.clear()


@pytest.mark.skipif(os.name != "posix", reason="POSIX modes are Linux-only")
@pytest.mark.parametrize("name", ["vpn.db", "vpn.db-wal", "vpn.db-shm"])
@pytest.mark.parametrize("dangling", [False, True])
def test_a_symlink_at_a_sqlite_path_is_refused_untouched(tmp_path: Path, name: str, dangling: bool) -> None:
    """The data dir belongs to the reader user (vpn-bot), so a link there may be
    planted. The bot (root in the root model) used to chmod 0600 through it and let
    SQLite create / write the link's target; it now refuses to open the database and
    the link's target keeps its mode and content."""
    data = tmp_path / "data"
    data.mkdir()

    async def first() -> None:
        db = Database(data / "vpn.db")
        await db.connect()
        try:
            await db.bootstrap()
        finally:
            await db.close()

    if name != "vpn.db":
        asyncio.run(first())
    victim = tmp_path / "victim"
    if not dangling:
        victim.write_text("root-owned file\n", encoding="utf-8")
        victim.chmod(0o644)
    link = data / name
    if link.exists():
        link.unlink()
    link.symlink_to(victim)

    async def second() -> None:
        db = Database(data / "vpn.db")
        with pytest.raises(RuntimeError, match="символическая ссылка"):
            await db.connect()

    asyncio.run(second())
    if dangling:
        assert not victim.exists(), "the link's target must not be created"
    else:
        assert stat.S_IMODE(victim.stat().st_mode) == 0o644
        assert victim.read_text(encoding="utf-8") == "root-owned file\n"


@pytest.mark.skipif(os.name != "posix", reason="POSIX modes are Linux-only")
def test_private_chmod_never_follows_a_symlink(tmp_path: Path) -> None:
    """Defence in depth for a link that appears after connect(): the chmod at the end
    of bootstrap skips it instead of changing the file it points at."""
    victim = tmp_path / "victim"
    victim.write_text("x", encoding="utf-8")
    victim.chmod(0o644)
    link = tmp_path / "vpn.db-wal"
    link.symlink_to(victim)
    Database(tmp_path / "vpn.db")._chmod_private_file(link)
    assert stat.S_IMODE(victim.stat().st_mode) == 0o644


@pytest.mark.skipif(os.name != "posix", reason="POSIX modes are Linux-only")
def test_rotated_log_files_stay_private_on_rollover(tmp_path: Path) -> None:
    log_dir = tmp_path / "logs"
    setup_logging(log_dir)
    try:
        handler = next(
            h for h in logging.getLogger().handlers if hasattr(h, "doRollover")
        )
        handler.doRollover()  # type: ignore[attr-defined]
        logging.getLogger().info("after rollover")
        for path in log_dir.glob("bot.log*"):
            assert stat.S_IMODE(path.stat().st_mode) == 0o600, path
    finally:
        logging.getLogger().handlers.clear()


def test_logging_formatter_redacts_secret_tokens(tmp_path: Path) -> None:
    log_dir = tmp_path / "logs"
    setup_logging(log_dir)
    try:
        logging.getLogger("test.redact").warning(
            "bot_token=123456789:AAFakeFakeFakeFakeFakeFakeFakeFakeFak leaked"
        )
        for handler in logging.getLogger().handlers:
            handler.flush()
        contents = (log_dir / "bot.log").read_text(encoding="utf-8")
        assert "AAFakeFakeFakeFakeFakeFakeFakeFakeFak" not in contents
        assert "***" in contents
    finally:
        logging.getLogger().handlers.clear()


def test_cap_telegram_html_closes_tags_and_limits_length() -> None:
    text = "<b>" + ("x" * 5000)

    capped = cap_telegram_html(text, limit=100)

    assert len(capped) <= 100
    assert capped.endswith("...обрезано")
    assert "</b>" in capped


@pytest.mark.parametrize(
    ("name", "value", "message"),
    [
        # timedelta(days=…) overflowed in the expiry loop on every pass.
        ("KEY_EXPIRY_NOTIFY_DAYS", "7,4000000000", "не больше 3650"),
        # Stored in users.telegram_user_id: beyond int64 SQLite raised OverflowError at startup.
        ("ADMIN_IDS", "9223372036854775808", "слишком велик"),
    ],
)
def test_numbers_beyond_what_their_consumer_holds_are_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str, value: str, message: str
) -> None:
    _base_env(monkeypatch, tmp_path)
    monkeypatch.setenv(name, value)
    with pytest.raises(SettingsError, match=message):
        load_settings(tmp_path / "missing.env")


def test_key_expiry_notify_days_upper_bound_is_accepted(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _base_env(monkeypatch, tmp_path)
    monkeypatch.setenv("KEY_EXPIRY_NOTIFY_DAYS", "1,3650")
    assert load_settings(tmp_path / "missing.env").key_expiry_notify_days == (3650, 1)


@pytest.mark.parametrize("name", ["AWG_SERVER_PUBLIC_KEY", "XRAY_REALITY_PUBLIC_KEY", "MTPROTO_SECRET"])
def test_values_written_into_client_configs_reject_control_characters(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str
) -> None:
    """python-dotenv expands \\n inside double quotes: such a value would add lines to
    every AWG client config ("PostUp = …" runs on the client) or break the links."""
    _base_env(monkeypatch, tmp_path)
    monkeypatch.setenv(name, "abc\nPostUp = touch /tmp/pwned")
    with pytest.raises(SettingsError, match="управляющие символы") as exc_info:
        load_settings(tmp_path / "missing.env")
    assert "PostUp" not in str(exc_info.value), "the value itself must not be echoed"
