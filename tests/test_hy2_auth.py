import logging
import subprocess
import sys
from pathlib import Path

import aiosqlite
import pytest
from aiohttp.test_utils import TestClient, TestServer
from conftest import wait_for_sqlite_workers

import hy2_auth.store as store_mod
from db.database import Database
from hy2_auth.config import Hy2AuthConfigError, load_config, parse_loopback_listen
from hy2_auth.server import build_app
from hy2_auth.store import KeyStoreUnavailable, ReadOnlyKeyStore
from models.dto import TelegramUserProfile
from models.enums import UserRole, VpnKeyType
from repositories.users import UserRepository
from repositories.vpn_keys import VpnKeyRepository

ROOT = Path(__file__).resolve().parents[1]

ACTIVE_LABEL = "hy2_aaaaaaaaaaaaaaaa"
ACTIVE_SECRET = "a" * 48
REVOKED_LABEL = "hy2_bbbbbbbbbbbbbbbb"
REVOKED_SECRET = "b" * 48


async def _seed_db(tmp_path: Path) -> Database:
    db = Database(tmp_path / "vpn.db")
    await db.connect()
    await db.bootstrap()
    users = UserRepository(db)
    await users.upsert_profile(TelegramUserProfile(100, "user", "User"), UserRole.APPROVED_USER, "now")
    repo = VpnKeyRepository(db)
    active = await repo.create_pending(
        owner_user_id=100,
        username="user",
        key_type=VpnKeyType.HYSTERIA2,
        note=None,
        payload={"secret": ACTIVE_SECRET, "email_label": ACTIVE_LABEL},
        public_payload={"email_label": ACTIVE_LABEL},
        created_by=100,
        now="now",
        email_label=ACTIVE_LABEL,
    )
    await repo.mark_active(active.id, "now")
    revoked = await repo.create_pending(
        owner_user_id=100,
        username="user",
        key_type=VpnKeyType.HYSTERIA2,
        note=None,
        payload={"secret": REVOKED_SECRET, "email_label": REVOKED_LABEL},
        public_payload={"email_label": REVOKED_LABEL},
        created_by=100,
        now="now",
        email_label=REVOKED_LABEL,
    )
    await repo.mark_active(revoked.id, "now")
    await repo.mark_revoked(revoked.id, 100, "now")
    return db


# ── config: loopback-only bind ───────────────────────────────────────────────

def test_parse_loopback_listen_default_is_127() -> None:
    assert parse_loopback_listen("127.0.0.1:8444") == ("127.0.0.1", 8444)
    assert parse_loopback_listen("localhost:9000") == ("127.0.0.1", 9000)
    assert parse_loopback_listen("[::1]:8444") == ("::1", 8444)


def test_load_config_defaults_to_loopback() -> None:
    cfg = load_config({})
    assert cfg.host == "127.0.0.1"
    assert cfg.port == 8444


def test_load_config_survives_a_dotenv_it_cannot_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """On an install.sh host .env is root:root 0600 and this process runs as vpn-bot:
    python-dotenv raises PermissionError opening it. The unit's EnvironmentFile= has
    set the environment already — the endpoint must come up on it, not crash."""
    import hy2_auth.config as config_mod

    def unreadable(*_: object, **__: object) -> bool:
        raise PermissionError(13, "Permission denied", "/opt/vpn-service/.env")

    monkeypatch.setattr(config_mod, "load_dotenv", unreadable)
    cfg = load_config({"HYSTERIA2_AUTH_LISTEN": "127.0.0.1:8555", "DB_PATH": "/srv/vpn.db"})
    assert (cfg.host, cfg.port, str(cfg.db_path)) == ("127.0.0.1", 8555, "/srv/vpn.db")


@pytest.mark.parametrize("listen", ["0.0.0.0:8444", "10.0.0.5:8444", "8.8.8.8:80"])
def test_parse_loopback_listen_rejects_non_loopback(listen: str) -> None:
    with pytest.raises(Hy2AuthConfigError):
        parse_loopback_listen(listen)


def test_main_refuses_a_non_loopback_listen_in_one_line(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Z10-009: the bad value used to be parsed inside asyncio.run and leave as a
    traceback; it is now one «refuses to start» line and exit 1, before the loop."""
    import hy2_auth.__main__ as main_module

    started: list[object] = []

    async def _never(config: object) -> None:
        started.append(config)

    monkeypatch.setattr(main_module, "load_config", lambda: load_config({"HYSTERIA2_AUTH_LISTEN": "0.0.0.0:8444"}))
    monkeypatch.setattr(main_module, "_run", _never)
    with caplog.at_level(logging.ERROR, logger="hy2_auth"), pytest.raises(SystemExit) as exc:
        main_module.main()
    assert exc.value.code == 1
    assert started == []
    assert any(r.getMessage().startswith("hy2_auth refuses to start: ") for r in caplog.records)


def test_parse_loopback_listen_rejects_bad_format() -> None:
    with pytest.raises(Hy2AuthConfigError):
        parse_loopback_listen("127.0.0.1")
    with pytest.raises(Hy2AuthConfigError):
        parse_loopback_listen("127.0.0.1:notaport")


# ── store: read-only, live, constant-time ────────────────────────────────────

async def test_store_matches_only_active_secret(tmp_path: Path) -> None:
    db = await _seed_db(tmp_path)
    store = ReadOnlyKeyStore(db.path)
    await store.connect()
    try:
        assert await store.match(ACTIVE_SECRET) == ACTIVE_LABEL
        assert await store.match(REVOKED_SECRET) is None  # revoked: not matched
        assert await store.match("c" * 48) is None  # unknown
        assert await store.match("") is None
    finally:
        await store.close()
        await db.close()


@pytest.mark.parametrize("stored, answered", [
    ("hy2_x.1a2b3c", "hy2_x.1a2b3c"), ("", ACTIVE_LABEL), (None, ACTIVE_LABEL), (7, ACTIVE_LABEL),
])
async def test_a_key_with_another_secret_has_another_id(tmp_path: Path, stored: object, answered: str) -> None:
    """HysteriaService.rotate_secret stores it: the core tells the sessions of the old secret from the new ones.
    The bot cuts whoever has another id than this, so both read it alike."""
    db = await _seed_db(tmp_path)
    store = ReadOnlyKeyStore(tmp_path / "vpn.db")
    await store.connect()
    try:
        repo = VpnKeyRepository(db)
        [key] = await repo.list_active_hysteria2()
        await repo.update_payload(key.id, {**key.payload, "secret": "c" * 48, "auth_id": stored}, {}, "now")
        assert await store.match(ACTIVE_SECRET) is None
        assert await store.match("c" * 48) == answered
        assert await repo.hysteria2_auth_ids({ACTIVE_LABEL, REVOKED_LABEL}) == {answered}
    finally:
        await store.close()
        await db.close()


async def test_store_connection_is_read_only(tmp_path: Path) -> None:
    db = await _seed_db(tmp_path)
    store = ReadOnlyKeyStore(db.path)
    await store.connect()
    try:
        assert "mode=ro" in store.uri
        with pytest.raises(Exception) as exc:  # sqlite3.OperationalError: readonly
            await store._conn.execute("UPDATE vpn_keys SET note = 'x' WHERE id = -1")  # type: ignore[union-attr]
        assert "readonly" in str(exc.value).lower()
    finally:
        await store.close()
        await db.close()


async def test_store_reads_revoke_live_without_cache(tmp_path: Path) -> None:
    db = await _seed_db(tmp_path)
    store = ReadOnlyKeyStore(db.path)
    await store.connect()
    try:
        assert await store.match(ACTIVE_SECRET) == ACTIVE_LABEL
        # Revoke through the writer; the next read must reflect it (no cache).
        repo = VpnKeyRepository(db)
        active = next(k for k in await repo.list_active_hysteria2() if k.email_label == ACTIVE_LABEL)
        await repo.mark_revoked(active.id, 100, "now")
        assert await store.match(ACTIVE_SECRET) is None
    finally:
        await store.close()
        await db.close()


async def test_store_uses_compare_digest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = await _seed_db(tmp_path)
    store = ReadOnlyKeyStore(db.path)
    await store.connect()
    calls: list[tuple[object, object]] = []
    real = store_mod.hmac.compare_digest

    def _spy(a: object, b: object) -> bool:
        calls.append((a, b))
        return real(a, b)

    monkeypatch.setattr(store_mod.hmac, "compare_digest", _spy)
    try:
        await store.match(ACTIVE_SECRET)
        assert calls, "match() must compare via hmac.compare_digest, not =="
    finally:
        await store.close()
        await db.close()


async def test_store_reads_wal_db_with_writable_sidecars(tmp_path: Path) -> None:
    """The bot keeps vpn.db in WAL mode; a read-only reader still needs writable
    -shm/-wal sidecars (hence ReadWritePaths in the systemd unit). Reads must
    work, the sidecars must materialise, and writes to the main DB must still
    raise readonly."""
    db = await _seed_db(tmp_path)
    cur = await db.conn.execute("PRAGMA journal_mode")
    assert str((await cur.fetchone())[0]).lower() == "wal"
    store = ReadOnlyKeyStore(db.path)
    await store.connect()
    try:
        # Live read over a WAL database succeeds.
        assert await store.match(ACTIVE_SECRET) == ACTIVE_LABEL
        # The WAL sidecars the reader maps exist next to the DB.
        assert Path(f"{db.path}-shm").exists() or Path(f"{db.path}-wal").exists()
        # Still read-only: a write to the main DB raises despite the writable dir.
        with pytest.raises(Exception) as exc:  # sqlite3.OperationalError: readonly
            await store._conn.execute("UPDATE vpn_keys SET note = 'x' WHERE id = -1")  # type: ignore[union-attr]
        assert "readonly" in str(exc.value).lower()
    finally:
        await store.close()
        await db.close()


async def test_store_non_ascii_token_is_clean_non_match(tmp_path: Path) -> None:
    """A non-ASCII client token must be a constant-time non-match, NOT a TypeError
    from hmac.compare_digest (which rejects non-ASCII str). Encoding both operands
    to bytes is what keeps it a clean rejection rather than leaning on a broad
    except upstream."""
    db = await _seed_db(tmp_path)
    store = ReadOnlyKeyStore(db.path)
    await store.connect()
    try:
        assert await store.match("Ω-非ascii-токен") is None
    finally:
        await store.close()
        await db.close()


async def test_store_distinguishes_mismatch_from_infra_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A wrong token stays quiet (no error log, returns None); a DB fault is loud
    (error log + counter) and propagates as KeyStoreUnavailable. Both still fail
    closed for the caller."""
    db = await _seed_db(tmp_path)
    store = ReadOnlyKeyStore(db.path)
    await store.connect()
    try:
        # Mismatch: quiet. No error-level record, plain None.
        with caplog.at_level(logging.DEBUG, logger="hy2_auth.store"):
            caplog.clear()
            assert await store.match("z" * 48) is None
        assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
        assert store.infra_failures == 0

        # Infra fault: loud. Error-level record, counter bumped, raises.
        async def _boom(*args: object, **kwargs: object) -> object:
            raise aiosqlite.OperationalError("database disk image is malformed")

        monkeypatch.setattr(store._conn, "execute", _boom)
        with caplog.at_level(logging.ERROR, logger="hy2_auth.store"):
            caplog.clear()
            with pytest.raises(KeyStoreUnavailable):
                await store.match(ACTIVE_SECRET)
        assert [r for r in caplog.records if r.levelno >= logging.ERROR]
        assert store.infra_failures == 1
    finally:
        await store.close()
        await db.close()


# ── endpoint: always 200, {ok,id} ────────────────────────────────────────────

async def _client(tmp_path: Path) -> tuple[TestClient, Database, ReadOnlyKeyStore]:
    db = await _seed_db(tmp_path)
    store = ReadOnlyKeyStore(db.path)
    await store.connect()
    client = TestClient(TestServer(build_app(store)))
    await client.start_server()
    return client, db, store


async def test_endpoint_active_secret_authenticates(tmp_path: Path) -> None:
    client, db, store = await _client(tmp_path)
    try:
        resp = await client.post("/auth", json={"addr": "1.2.3.4:5555", "auth": ACTIVE_SECRET, "tx": 100})
        assert resp.status == 200
        assert await resp.json() == {"ok": True, "id": ACTIVE_LABEL}
    finally:
        await client.close()
        await store.close()
        await db.close()


async def test_endpoint_revoked_and_unknown_rejected(tmp_path: Path) -> None:
    client, db, store = await _client(tmp_path)
    try:
        for token in (REVOKED_SECRET, "z" * 48, ""):
            resp = await client.post("/auth", json={"addr": "1.2.3.4:5", "auth": token, "tx": 0})
            assert resp.status == 200
            assert await resp.json() == {"ok": False}
    finally:
        await client.close()
        await store.close()
        await db.close()


async def test_endpoint_malformed_body_returns_200_not_500(tmp_path: Path) -> None:
    client, db, store = await _client(tmp_path)
    try:
        # Not JSON at all.
        resp = await client.post("/auth", data=b"this is not json", headers={"Content-Type": "application/json"})
        assert resp.status == 200
        assert await resp.json() == {"ok": False}
        # Valid JSON but missing/!str auth.
        for body in ({"addr": "x", "tx": 1}, {"auth": 123}, {"auth": None}, []):
            resp = await client.post("/auth", json=body)
            assert resp.status == 200
            assert await resp.json() == {"ok": False}
    finally:
        await client.close()
        await store.close()
        await db.close()


async def test_endpoint_non_ascii_auth_rejected(tmp_path: Path) -> None:
    client, db, store = await _client(tmp_path)
    try:
        resp = await client.post("/auth", json={"auth": "Ω-非ascii-токен"})
        assert resp.status == 200
        assert await resp.json() == {"ok": False}
    finally:
        await client.close()
        await store.close()
        await db.close()


# ── healthz: read probe → 200/503 (M3) ───────────────────────────────────────

async def test_healthz_ok_when_db_readable(tmp_path: Path) -> None:
    client, db, store = await _client(tmp_path)
    try:
        resp = await client.get("/healthz")
        assert resp.status == 200
        assert await resp.json() == {"ok": True}
    finally:
        await client.close()
        await store.close()
        await db.close()


async def test_healthz_503_when_db_unavailable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client, db, store = await _client(tmp_path)
    try:
        async def _boom(*args: object, **kwargs: object) -> object:
            raise aiosqlite.OperationalError("database is locked")

        monkeypatch.setattr(store._conn, "execute", _boom)
        resp = await client.get("/healthz")
        assert resp.status == 503
        assert await resp.json() == {"ok": False}
        assert store.infra_failures >= 1
    finally:
        await client.close()
        await store.close()
        await db.close()


# ── data-plane isolation ─────────────────────────────────────────────────────

def test_hy2_auth_imports_without_bot_or_aiogram() -> None:
    code = (
        "import hy2_auth, sys; "
        "bad=[m for m in sys.modules "
        "if m=='aiogram' or m.startswith('aiogram.') or m=='bot' or m.startswith('bot.')]; "
        "print(bad); sys.exit(1 if bad else 0)"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=str(ROOT), capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, f"bot/aiogram leaked into hy2_auth import: {result.stdout}{result.stderr}"


# ── P8-002: reconnect after the DB file is swapped on disk (restore) ───────────


async def _seed_revoked_replacement(tmp_path: Path) -> Path:
    """Build a standalone vpn.db where ACTIVE_SECRET's key is revoked; return its path."""
    repl_path = tmp_path / "replacement" / "vpn.db"
    repl = Database(repl_path)
    await repl.connect()
    await repl.bootstrap()
    users = UserRepository(repl)
    await users.upsert_profile(TelegramUserProfile(100, "user", "User"), UserRole.APPROVED_USER, "now")
    keys = VpnKeyRepository(repl)
    key = await keys.create_pending(
        owner_user_id=100,
        username="user",
        key_type=VpnKeyType.HYSTERIA2,
        note=None,
        payload={"secret": ACTIVE_SECRET, "email_label": ACTIVE_LABEL},
        public_payload={"email_label": ACTIVE_LABEL},
        created_by=100,
        now="now",
        email_label=ACTIVE_LABEL,
    )
    await keys.mark_active(key.id, "now")
    await keys.mark_revoked(key.id, 100, "now")
    await repl.close()  # checkpoints the WAL into the main file
    return repl_path


async def test_store_reopens_after_db_file_swap(tmp_path: Path) -> None:
    """A restore that atomically replaces vpn.db must be reflected on the next read:
    the store pins an inode, so it has to detect the swap and reopen — otherwise a
    revoked key would keep authenticating against the old, deleted inode."""
    import os

    db = await _seed_db(tmp_path)
    store = ReadOnlyKeyStore(db.path)
    await store.connect()
    try:
        assert await store.match(ACTIVE_SECRET) == ACTIVE_LABEL
        replacement = await _seed_revoked_replacement(tmp_path)
        os.replace(replacement, db.path)
        # Remove the original's stale WAL sidecars so the reopened read-only
        # connection reads the swapped-in (checkpointed) database cleanly.
        for suffix in ("-wal", "-shm"):
            sidecar = Path(f"{db.path}{suffix}")
            if sidecar.exists():
                sidecar.unlink()
        # The revoke in the swapped-in DB must now be visible (inode change → reopen).
        assert await store.match(ACTIVE_SECRET) is None
    finally:
        await store.close()
        await db.close()


# ── P8-003: a skipped active row is logged (diagnosable, never the secret) ─────


async def test_fetch_active_secrets_logs_skipped_rows(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    db = await _seed_db(tmp_path)
    store = ReadOnlyKeyStore(db.path)
    await store.connect()

    async def _rows() -> list[tuple[str, str]]:
        return [
            ("good", '{"secret": "goodtoken"}'),
            ("bad", '{"secret": "LEAKME broken json'),  # unparseable; payload holds a sentinel
            ("nosecret", '{"email_label": "x"}'),
        ]

    store._read_active_rows = _rows  # type: ignore[assignment,method-assign]
    try:
        with caplog.at_level(logging.DEBUG, logger="hy2_auth.store"):
            caplog.clear()
            result = await store.fetch_active_secrets()
        assert result == [("good", "goodtoken")]
        messages = " ".join(r.getMessage() for r in caplog.records)
        # Labels are logged (diagnosable) but the payload/secret content never is.
        assert "bad" in messages and "nosecret" in messages
        assert "LEAKME" not in messages and "goodtoken" not in messages
    finally:
        await store.close()
        await db.close()


# ── P8-007: the auth body is bounded ──────────────────────────────────────────


async def test_endpoint_oversized_body_fails_closed(tmp_path: Path) -> None:
    client, db, store = await _client(tmp_path)
    try:
        oversized = b"a" * (64 * 1024 + 32)
        resp = await client.post(
            "/auth", data=oversized, headers={"Content-Type": "application/json"}
        )
        # Never authenticated, never a non-200: the handler catches the too-large
        # read itself, so Hysteria gets the same 200 {ok:false} as for any other
        # rejection (audit Z10-022: this used to accept a 413 as well).
        assert resp.status == 200
        assert await resp.json() == {"ok": False}
    finally:
        await client.close()
        await store.close()
        await db.close()


# ── P8-005: the /healthz probe URL matches the loopback hy2_auth binds ─────────


def test_health_probe_normalises_localhost() -> None:
    from adapters.hysteria_auth_health import Hysteria2AuthHealthProbe

    probe = Hysteria2AuthHealthProbe(auth_listen="localhost:8444")
    assert probe._url == "http://127.0.0.1:8444/healthz"


# ── audit Z10: the read-only URI, the reconnect, the secret index ─────────────


@pytest.mark.parametrize("dirname", ["we?ird", "we#ird", "we%3Fird"], ids=["question", "hash", "percent"])
async def test_store_uri_keeps_mode_ro_whatever_the_path_holds(tmp_path: Path, dirname: str) -> None:
    """Z10-005: the path goes into the SQLite URI percent-encoded. Unescaped, a `?`
    dropped `mode=ro` (a read-write connection, and an empty file created at the
    truncated path), a `#` cut the path and a `%3F` opened another file."""
    base = tmp_path / dirname
    base.mkdir()
    db = await _seed_db(base)
    store = ReadOnlyKeyStore(db.path)
    await store.connect()
    try:
        assert store.uri.startswith("file:///") and store.uri.endswith("?mode=ro")
        assert await store.match(ACTIVE_SECRET) == ACTIVE_LABEL
        with pytest.raises(aiosqlite.OperationalError, match="readonly"):
            await store._conn.execute("CREATE TABLE evil (x)")  # type: ignore[union-attr]
        assert sorted(p.name for p in tmp_path.iterdir()) == [dirname], "no stray file at a truncated path"
    finally:
        await store.close()
        await db.close()


async def test_store_reconnects_after_a_failed_reopen_even_on_a_reused_inode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Z10-006: a reopen that fails leaves no connection; the next read must open
    again even when the fixed file has the inode number the store remembered (a
    freed inode is reused) — it used to answer "not connected" until a restart."""
    import os

    db = await _seed_db(tmp_path)
    store = ReadOnlyKeyStore(db.path)
    await store.connect()
    try:
        assert await store.match(ACTIVE_SECRET) == ACTIVE_LABEL
        replacement = tmp_path / "copy.db"
        await db.close()
        os.link(db.path, replacement)
        os.replace(replacement, db.path)  # same content; the store must reopen

        real_open = store._open

        async def _broken() -> None:
            raise aiosqlite.OperationalError("unable to open database file")

        monkeypatch.setattr(store, "_open", _broken)
        store._file_id = (-1, -1)  # an inode change is what triggers the reopen
        with pytest.raises(KeyStoreUnavailable):
            await store.match(ACTIVE_SECRET)
        assert store._conn is None
        monkeypatch.setattr(store, "_open", real_open)
        # The file now has exactly the inode the store has on record.
        store._file_id = store._current_file_id()
        assert await store.match(ACTIVE_SECRET) == ACTIVE_LABEL
    finally:
        await store.close()


async def test_store_without_a_connection_and_without_the_file_fails_closed_and_loud(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    db = await _seed_db(tmp_path)
    await db.close()
    store = ReadOnlyKeyStore(db.path)
    await store.connect()
    await store.close()  # no connection left
    db.path.unlink()
    try:
        with caplog.at_level(logging.ERROR, logger="hy2_auth.store"):
            with pytest.raises(KeyStoreUnavailable):
                await store.match(ACTIVE_SECRET)
        assert store.infra_failures == 1
        assert [r for r in caplog.records if r.levelno >= logging.ERROR]
        assert not db.path.exists(), "a read-only open must never create the database"
    finally:
        await store.close()
        wait_for_sqlite_workers()


async def test_store_keeps_reading_an_unlinked_database_the_bot_still_writes(tmp_path: Path) -> None:
    """Z10-018: the docstring used to claim a missing file fails the read. It does
    not: the open connection keeps the unlinked inode — and so does the bot's own
    connection, so a revoke it commits still reaches this store."""
    db = await _seed_db(tmp_path)
    store = ReadOnlyKeyStore(db.path)
    await store.connect()
    try:
        assert await store.match(ACTIVE_SECRET) == ACTIVE_LABEL
        db.path.unlink()
        assert await store.match(ACTIVE_SECRET) == ACTIVE_LABEL
        repo = VpnKeyRepository(db)
        active = next(k for k in await repo.list_active_hysteria2() if k.email_label == ACTIVE_LABEL)
        await repo.mark_revoked(active.id, 100, "now")
        assert await store.match(ACTIVE_SECRET) is None
    finally:
        await store.close()
        await db.close()


async def test_secrets_are_reread_only_when_another_connection_committed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Z10-007: handshakes between two commits are answered from the index of the
    last read (no scan, no JSON decode per handshake); any commit of the bot makes
    the very next handshake read again, so a revoke and a new key apply at once."""
    db = await _seed_db(tmp_path)
    store = ReadOnlyKeyStore(db.path)
    await store.connect()
    reads = 0
    real = store.fetch_active_secrets

    async def _counting() -> list[tuple[str, str]]:
        nonlocal reads
        reads += 1
        return await real()

    monkeypatch.setattr(store, "fetch_active_secrets", _counting)
    try:
        for _ in range(5):
            assert await store.match(ACTIVE_SECRET) == ACTIVE_LABEL
            assert await store.match("c" * 48) is None
        assert reads == 1

        repo = VpnKeyRepository(db)
        new = await repo.create_pending(
            owner_user_id=100,
            username="user",
            key_type=VpnKeyType.HYSTERIA2,
            note=None,
            payload={"secret": "d" * 48, "email_label": "hy2_new"},
            public_payload={"email_label": "hy2_new"},
            created_by=100,
            now="now",
            email_label="hy2_new",
        )
        await repo.mark_active(new.id, "now")
        assert await store.match("d" * 48) == "hy2_new"
        assert reads == 2

        active = next(k for k in await repo.list_active_hysteria2() if k.email_label == ACTIVE_LABEL)
        await repo.mark_revoked(active.id, 100, "now")
        assert await store.match(ACTIVE_SECRET) is None
        assert reads == 3
    finally:
        await store.close()
        await db.close()


async def test_a_secret_sharing_the_hash_bucket_is_still_compared_in_full(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The index only finds the candidate: the answer is hmac.compare_digest on the
    secret itself, so a forged index hit cannot authenticate a wrong token."""
    db = await _seed_db(tmp_path)
    store = ReadOnlyKeyStore(db.path)
    await store.connect()
    try:
        index = await store._secret_index()
        import hashlib

        forged = hashlib.sha256(b"wrong-token").digest()
        index[forged] = (ACTIVE_LABEL, ACTIVE_SECRET.encode("utf-8"))
        assert await store.match("wrong-token") is None
    finally:
        await store.close()
        await db.close()


def test_the_unit_backs_off_and_talks_to_loopback_only() -> None:
    """Z10-015: a unit that kept failing restarted every 5 s for ever, and nothing
    but the process itself kept it off the network."""
    text = (ROOT / "deploy" / "vpnbot-hy2-auth.service").read_text(encoding="utf-8")
    lines = {line.strip() for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")}
    for directive in (
        "Restart=on-failure",
        "RestartSec=5",
        "RestartSteps=4",
        "RestartMaxDelaySec=60",
        "IPAddressDeny=any",
        "IPAddressAllow=localhost",
        "User=vpn-bot",
        "NoNewPrivileges=yes",
        "ProtectSystem=strict",
        "RestrictAddressFamilies=AF_INET AF_INET6",
    ):
        assert directive in lines, directive
