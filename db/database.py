
import asyncio
import json
import logging
import os
import re
import secrets
import sqlite3
from contextlib import asynccontextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from collections.abc import AsyncIterator
from typing import Any, ClassVar

import aiosqlite

from utils.spider_x import parse_spider_x_pool, pick_spider_x


CURRENT_SCHEMA_VERSION = 59

# bundle_templates (v49; v51 adds description_en) — restated in schema.sql; tests/test_schema_drift.py
# keeps the two equal.
BUNDLE_TEMPLATES_DDL = """
CREATE TABLE IF NOT EXISTS bundle_templates (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  slug TEXT UNIQUE,
  name TEXT NOT NULL UNIQUE,
  description TEXT NOT NULL DEFAULT '',
  builtin INTEGER NOT NULL DEFAULT 0 CHECK (builtin IN (0, 1)),
  is_default INTEGER NOT NULL DEFAULT 0 CHECK (is_default IN (0, 1)),
  visibility TEXT NOT NULL DEFAULT 'approved' CHECK (visibility IN ('approved', 'admins')),
  kind TEXT NOT NULL DEFAULT 'extended' CHECK (kind IN ('basic', 'extended')),
  members TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  created_by INTEGER REFERENCES users(telegram_user_id) ON DELETE SET NULL
)
"""

# server_policies / server_hidden_templates (v52, docs/servers.md) — restated in schema.sql.
SERVER_POLICIES_DDL = """
CREATE TABLE IF NOT EXISTS server_policies (
  server_id INTEGER PRIMARY KEY,
  subs TEXT NOT NULL DEFAULT 'on' CHECK (subs IN ('on', 'kept', 'off')),
  singles TEXT NOT NULL DEFAULT 'approved' CHECK (singles IN ('approved', 'admins', 'nobody')),
  protocols_off TEXT NOT NULL DEFAULT '',
  closed TEXT NOT NULL DEFAULT '' CHECK (closed IN ('', 'all', 'subs', 'singles')),
  closed_at TEXT,
  notified_at TEXT
)
"""
SERVER_HIDDEN_TEMPLATES_DDL = """
CREATE TABLE IF NOT EXISTS server_hidden_templates (
  server_id INTEGER NOT NULL,
  template_id INTEGER NOT NULL REFERENCES bundle_templates(id) ON DELETE CASCADE,
  PRIMARY KEY (server_id, template_id)
)
"""
# key_types (v56, docs/key-types.md) — restated in schema.sql.
KEY_TYPES_DDL = """
CREATE TABLE IF NOT EXISTS key_types (
  code TEXT PRIMARY KEY NOT NULL,
  name TEXT NOT NULL,
  base TEXT NOT NULL CHECK (base IN ('xray_tcp', 'hysteria2', 'xray_http_base', 'xray_http_multi', 'xray_http_antisib')),
  settings TEXT NOT NULL DEFAULT '{}',
  name_template TEXT,
  visibility TEXT NOT NULL DEFAULT 'admins' CHECK (visibility IN ('approved', 'admins')),
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  created_by INTEGER REFERENCES users(telegram_user_id) ON DELETE SET NULL,
  deleted_at TEXT
)
"""
# user_texts / user_text_flags (v58, docs/user-texts.md) — restated in schema.sql.
USER_TEXTS_DDL = """
CREATE TABLE IF NOT EXISTS user_texts (
  slot TEXT NOT NULL,
  language TEXT NOT NULL CHECK (language IN ('ru', 'en')),
  text TEXT,
  previous TEXT,
  updated_at TEXT NOT NULL,
  updated_by INTEGER REFERENCES users(telegram_user_id) ON DELETE SET NULL,
  PRIMARY KEY (slot, language)
)
"""
USER_TEXT_FLAGS_DDL = """
CREATE TABLE IF NOT EXISTS user_text_flags (
  slot TEXT PRIMARY KEY NOT NULL,
  hidden INTEGER NOT NULL DEFAULT 0 CHECK (hidden IN (0, 1))
)
"""
# v57 (docs/access-limits.md): the two tables whose status learns 'suspended'. A CHECK changes only by a
# rebuild (Database._rebuild_table), {name} is the table being filled. Both and user_limits are
# restated in schema.sql.
VPN_KEYS_V57_DDL = """
CREATE TABLE {name} (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  owner_user_id INTEGER NOT NULL REFERENCES users(telegram_user_id) ON DELETE CASCADE,
  username TEXT,
  key_type TEXT NOT NULL CHECK(key_type IN ('xray','awg','hysteria2')),
  status TEXT NOT NULL CHECK(status IN ('pending_apply','active','suspended','apply_failed','pending_revoke','revoked','pending_delete','delete_failed','deleted','failed')),
  note TEXT,
  uuid TEXT,
  email_label TEXT,
  public_key TEXT,
  client_ip TEXT,
  payload_json TEXT NOT NULL,
  public_payload_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  revoked_at TEXT,
  expires_at TEXT DEFAULT NULL,
  expiry_notified_days TEXT DEFAULT NULL,
  transport TEXT NOT NULL DEFAULT 'tcp',
  xhttp_profile TEXT NOT NULL DEFAULT 'base',
  spider_x TEXT,
  deleted_at TEXT,
  created_by INTEGER NOT NULL,
  revoked_by INTEGER,
  deleted_by INTEGER,
  bundle_id INTEGER REFERENCES key_bundles(id) ON DELETE RESTRICT,
  relay TEXT,
  name_rand TEXT,
  own_type TEXT,
  suspend_reason TEXT,
  suspended_at TEXT,
  paused_at TEXT,
  paused_until TEXT
)
"""
PROXY_ACCESSES_V57_DDL = """
CREATE TABLE {name} (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  owner_user_id INTEGER NOT NULL REFERENCES users(telegram_user_id) ON DELETE CASCADE,
  username TEXT,
  access_type TEXT NOT NULL CHECK(access_type IN ('socks5','mtproto')),
  status TEXT NOT NULL CHECK(status IN (
    'pending_apply','active','suspended','apply_failed','pending_revoke','revoked','revoke_failed','inactive',
    'pending_delete','delete_failed','deleted'
  )),
  secret_fingerprint TEXT,
  apply_generation INTEGER NOT NULL DEFAULT 0,
  payload_json TEXT NOT NULL,
  public_payload_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  activated_at TEXT,
  last_apply_at TEXT,
  last_shown_at TEXT,
  revoked_at TEXT,
  deleted_at TEXT,
  created_by INTEGER NOT NULL REFERENCES users(telegram_user_id) ON DELETE RESTRICT,
  revoked_by INTEGER REFERENCES users(telegram_user_id) ON DELETE SET NULL,
  deleted_by INTEGER REFERENCES users(telegram_user_id) ON DELETE SET NULL,
  reason TEXT,
  error TEXT,
  suspend_reason TEXT,
  suspended_at TEXT
)
"""
USER_LIMITS_DDL = """
CREATE TABLE IF NOT EXISTS user_limits (
  user_id INTEGER PRIMARY KEY REFERENCES users(telegram_user_id) ON DELETE CASCADE,
  quota_bytes INTEGER CHECK (quota_bytes IS NULL OR quota_bytes > 0),
  quota_period TEXT NOT NULL DEFAULT 'never' CHECK (quota_period IN ('never', 'day', 'week', 'month', 'days30')),
  period_started_at TEXT,
  used_down_bytes INTEGER NOT NULL DEFAULT 0,
  used_up_bytes INTEGER NOT NULL DEFAULT 0,
  warned_percent INTEGER NOT NULL DEFAULT 0,
  paused_at TEXT,
  paused_until TEXT,
  device_limit INTEGER CHECK (device_limit IS NULL OR device_limit >= 0),
  updated_at TEXT NOT NULL,
  updated_by INTEGER REFERENCES users(telegram_user_id) ON DELETE SET NULL
)
"""
# routing_profiles (v54, docs/routing.md) — restated in schema.sql.
ROUTING_PROFILES_DDL = """
CREATE TABLE IF NOT EXISTS routing_profiles (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL UNIQUE,
  data TEXT NOT NULL,
  v2raytun TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  created_by INTEGER REFERENCES users(telegram_user_id) ON DELETE SET NULL
)
"""
# The one profile v54 seeds, as the apps read it: the owner's own of Happ. Switched off until the admin
# switches the rules on (services/routing_profiles.py STARTER).
ROUTING_STARTER = (
    '{"Name":"RU без VPN","GlobalProxy":"true","RouteOrder":"block-direct-proxy",'
    '"DomainStrategy":"IPIfNonMatch","DirectSites":["geosite:category-ru","geosite:private",'
    '"geosite:category-ntp","domain:2gis.com"],"DirectIp":["geoip:ru","geoip:private"],'
    '"ProxySites":[],"ProxyIp":[],"BlockSites":[],"BlockIp":[],"RemoteDNSType":"DoH",'
    '"RemoteDNSDomain":"https://cloudflare-dns.com/dns-query","RemoteDNSIP":"1.1.1.1",'
    '"DomesticDNSType":"DoU","DomesticDNSDomain":"https://dns.google/dns-query",'
    '"DomesticDNSIP":"77.88.8.8","DnsHosts":{"cloudflare-dns.com":"1.1.1.1"},"FakeDNS":"true",'
    '"Geoipurl":"https://github.com/Loyalsoldier/v2ray-rules-dat/releases/latest/download/geoip.dat",'
    '"Geositeurl":"https://github.com/Loyalsoldier/v2ray-rules-dat/releases/latest/download/geosite.dat"}'
)
# The two templates every database starts with, in serving order (services/key_templates.py
# FACTORY_MEMBERS is the same list for the running bot; tests/test_key_templates.py compares
# them). "all" = main, then every relay that is enabled and «в подписках»; "name": null = the
# kind's own naming rule (services/key_naming.py).
BUILTIN_TEMPLATE_MEMBERS: dict[str, str] = {
    "basic": '[{"member":"xray_tcp","route":"all","name":null},{"member":"hysteria2","route":"all","name":null}]',
    "extended": '[{"member":"xray_tcp","route":"all","name":null},{"member":"hysteria2","route":"all","name":null},{"member":"xray_http_base","route":"all","name":null},{"member":"xray_http_multi","route":"all","name":null},{"member":"xray_http_antisib","route":"all","name":null}]',
}
# The same as v49 seeds them: the direct members, then the same through "relays" (one group per
# relay). v55 rewrites every template that still holds one of these lists.
V49_TEMPLATE_MEMBERS: dict[str, str] = {
    "basic": '[{"member":"xray_tcp","route":"direct","name":null},{"member":"hysteria2","route":"direct","name":null},{"member":"xray_tcp","route":"relays","name":null},{"member":"hysteria2","route":"relays","name":null}]',
    "extended": '[{"member":"xray_tcp","route":"direct","name":null},{"member":"hysteria2","route":"direct","name":null},{"member":"xray_http_base","route":"direct","name":null},{"member":"xray_http_multi","route":"direct","name":null},{"member":"xray_http_antisib","route":"direct","name":null},{"member":"xray_tcp","route":"relays","name":null},{"member":"hysteria2","route":"relays","name":null},{"member":"xray_http_base","route":"relays","name":null},{"member":"xray_http_multi","route":"relays","name":null},{"member":"xray_http_antisib","route":"relays","name":null}]',
}
# The seeded templates are part of the schema, not an admin's edit: one fixed creation time, so a
# fresh database is the same whenever it is made (the tests copy one made earlier —
# tests/conftest.py, pinned by tests/test_bootstrap_template.py).
BUILTIN_TEMPLATE_CREATED_AT = "2026-12-19T00:00:00+00:00"
logger = logging.getLogger(__name__)

# Transport/profile-aware Xray email scheme (see _migrate_v28). A label already on
# one of these prefixes is left untouched, making the relabel idempotent.
_V28_NEW_PREFIXES = ("xray_tcp_", "xray_http_base_", "xray_http_multi_", "xray_http_antisib_")
_V28_SUFFIX_RE = re.compile(r"^[A-Za-z0-9]{5}$")
# Mirrors adapters.id_generator.KEY_NAME_ALPHABET (kept local to avoid a db->adapters import).
_V28_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
_ACTIVE_TRANSACTION_DB: ContextVar["Database | None"] = ContextVar("active_transaction_db", default=None)


def _proxy_access_default_expr(column: str) -> str:
    defaults = {
        "secret_fingerprint": "NULL AS secret_fingerprint",
        "apply_generation": "0 AS apply_generation",
        "activated_at": "NULL AS activated_at",
        "last_apply_at": "NULL AS last_apply_at",
    }
    try:
        return defaults[column]
    except KeyError as exc:
        raise RuntimeError(f"Unsupported proxy_accesses migration column: {column}") from exc


def _split_sql_statements(script: str) -> list[str]:
    """Split a .sql file into individually executable statements.

    Used for the DDL that must run INSIDE bootstrap's transaction (db/indexes.sql):
    sqlite3.executescript() would COMMIT everything pending before it starts, so a
    failure after it could no longer be rolled back with the rest of bootstrap.

    Statement boundaries come from sqlite3.complete_statement, not from splitting on
    ';', so a semicolon inside a string literal or a comment cannot cut a statement
    in half. Leading comments stay attached to the statement that follows them —
    SQLite accepts them, and _strip_leading_sql_noise looks past them when the
    connection proxy classifies the statement.
    """
    statements: list[str] = []
    buffer = ""
    for line in script.splitlines(keepends=True):
        buffer += line
        if sqlite3.complete_statement(buffer):
            statements.append(buffer.strip())
            buffer = ""
    # Anything left is either a trailing comment/blank block (fine, nothing to run)
    # or a statement missing its terminating ';' — which must not be swallowed.
    if any(line.split("--", 1)[0].strip() for line in buffer.splitlines()):
        raise RuntimeError(f"Незавершённый SQL-оператор в скрипте: {buffer.strip()[:80]!r}")
    return statements


def _normalize_synchronous(value: str) -> str:
    normalized = value.strip().upper()
    if normalized not in {"FULL", "NORMAL", "EXTRA"}:
        raise ValueError("SQLite synchronous must be FULL, NORMAL, or EXTRA")
    return normalized


class Database:
    def __init__(
        self,
        path: Path,
        synchronous: str = "FULL",
        *,
        spider_x_pool: tuple[str, ...] | None = None,
    ) -> None:
        self.path = path
        self.synchronous = _normalize_synchronous(synchronous)
        # The REALITY spiderX pool for the bootstrap backfill, from Settings
        # (XRAY_SPIDER_X_POOL, validated there). Keyword-only, so the test suite's
        # __init__.__defaults__ patch (tests/conftest.py, synchronous) is unaffected.
        # None reads the raw environment instead: the compatibility path for tests
        # that set XRAY_SPIDER_X_POOL and build a Database without the argument,
        # including conftest's bootstrap-template wrapper (audit Z01-022).
        # TODO: remove the None/env path once no test sets XRAY_SPIDER_X_POOL for a
        # Database it builds without spider_x_pool= (grep tests/ for the variable)
        # and the conftest wrapper passes the pool it means; then make it required.
        self._spider_x_pool = spider_x_pool
        self._conn: aiosqlite.Connection | None = None
        self._conn_proxy = _ConnectionProxy(self)
        self._transaction_lock = asyncio.Lock()
        self._transaction_owner: asyncio.Task[object] | None = None
        self._transaction_depth = 0
        self._implicit_write_owner: asyncio.Task[object] | None = None
        self._implicit_write_depth = 0
        # Rollbacks of implicit writes whose owning task ended without commit() or
        # rollback() (see _on_implicit_write_owner_done); held so they are not GC'd.
        self._orphan_rollbacks: set[asyncio.Task[None]] = set()

    @property
    def conn(self) -> "_ConnectionProxy":
        if self._conn is None:
            raise RuntimeError("Database is not connected")
        return self._conn_proxy

    def _raw_conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database is not connected")
        return self._conn

    async def connect(self) -> None:
        for path in self._sqlite_paths():
            if path.is_symlink():
                # The data dir belongs to the reader user (scripts/vpn-bot-db-perms),
                # so a link here is what a compromised reader would plant, and SQLite
                # follows it: it would create a dangling link's target, or write the
                # WAL/shm — as root in the root model — into whatever file the link
                # names. Point DB_PATH at the real file instead of linking to it.
                raise RuntimeError(
                    f"SQLite: {path} — символическая ссылка; открытие БД остановлено. "
                    "Укажите в DB_PATH сам файл, а не ссылку на него."
                )
        created = not self.path.exists()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._chmod_private_dir(self.path.parent)
        if created:
            # Create the database file with private permissions BEFORE aiosqlite
            # opens it, so there is no window where the freshly created DB is
            # world-readable. The -wal/-shm files SQLite creates later are still
            # covered by the 0700 parent directory set above.
            self._precreate_private_file(self.path)
        self._conn = await aiosqlite.connect(self.path)
        self._conn.row_factory = aiosqlite.Row
        await self._raw_conn().execute("PRAGMA foreign_keys = ON")
        await self._raw_conn().execute("PRAGMA journal_mode = WAL")
        await self._raw_conn().execute(f"PRAGMA synchronous = {self.synchronous}")
        await self._raw_conn().execute("PRAGMA busy_timeout = 5000")
        await self._raw_conn().commit()
        if created or os.name == "posix":
            self._chmod_sqlite_files()

    async def close(self) -> None:
        if self._conn is not None:
            # Truncate the WAL on a clean shutdown so it does not grow unbounded
            # across long-running deployments. Best-effort: a checkpoint can fail
            # if a transaction is still open at close time (e.g. tests that never
            # commit) — that is benign, so it is logged at debug and must not
            # prevent the connection from closing.
            try:
                await self._raw_conn().execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except Exception:
                logger.debug("wal_checkpoint при закрытии SQLite пропущен", exc_info=True)
            await self._raw_conn().close()
            self._conn = None

    async def bootstrap(self, schema_path: Path | None = None, indexes_path: Path | None = None) -> None:
        # THREE PHASES, and the order is the whole design:
        #
        #   1. schema.sql — baseline TABLES and seed rows. Runs first because the
        #      migrations are not self-sufficient: they assume these tables exist.
        #      On an existing database every CREATE TABLE IF NOT EXISTS is a no-op,
        #      which is exactly why nothing here may reference a column: the columns
        #      later migrations add are not there yet.
        #   2. the migration chain — brings an old database up to
        #      CURRENT_SCHEMA_VERSION (adds columns, rebuilds tables, cleans data).
        #   3. indexes.sql — every index, created only now that both "all columns
        #      exist" and "the data is clean" hold on BOTH paths (fresh DB and
        #      upgraded DB alike). Putting an index in phase 1 instead is what
        #      crash-looped the bot on live v32 databases with "no such column:
        #      display_no" — the baseline referenced a column _migrate_v33 had not
        #      added yet, and phase 1 runs before phase 2 gets its chance.
        #
        # Phase 3 goes through _execute_script_statements rather than executescript
        # because sqlite3.executescript COMMITs whatever is pending before it runs —
        # that would commit the migrations behind bootstrap's back and break the
        # all-or-nothing rollback below.
        if schema_path is None:
            schema_path = Path(__file__).with_name("schema.sql")
        if indexes_path is None:
            indexes_path = Path(__file__).with_name("indexes.sql")
        sql = schema_path.read_text(encoding="utf-8")
        indexes_sql = indexes_path.read_text(encoding="utf-8")
        try:
            # A database written by a NEWER release is refused BEFORE phase 1 touches
            # it: executescript() autocommits statement by statement, so by the time
            # the migration chain got to refuse, schema.sql would already have
            # recreated tables and seed rows the newer release dropped — changes the
            # rollback below cannot undo.
            if await self._table_exists("schema_meta"):
                self._refuse_newer_schema(await self._schema_version())
            await self.conn.executescript(sql)
            await self._apply_migrations()
            await self._execute_script_statements(indexes_sql)
            # Re-run on every bootstrap (idempotent, not version-gated) so enabling
            # XRAY_SPIDER_X_POOL after the one-shot v31 migration still backfills
            # pre-existing xray keys. No-op when the pool is empty.
            await self._ensure_spider_x_backfill()
            await self.commit()
            self._chmod_sqlite_files()
        except Exception:
            await self.rollback()
            raise

    async def _execute_script_statements(self, script: str) -> None:
        for statement in _split_sql_statements(script):
            await self.conn.execute(statement)

    @staticmethod
    def _refuse_newer_schema(version: int) -> None:
        if version > CURRENT_SCHEMA_VERSION:
            raise RuntimeError(
                f"SQLite schema version {version} новее поддерживаемой {CURRENT_SCHEMA_VERSION}"
            )

    async def _apply_migrations(self) -> None:
        version = await self._schema_version()
        self._refuse_newer_schema(version)
        if version < 1:
            await self._set_schema_version(1)
            version = 1
        if version < 2:
            await self.conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_vpn_keys_owner_type_status "
                "ON vpn_keys(owner_user_id, key_type, status)"
            )
            await self._set_schema_version(2)
            version = 2
        if version < 3:
            await self.conn.execute(
                """
                CREATE TABLE IF NOT EXISTS vpn_key_traffic_stats (
                  key_id INTEGER PRIMARY KEY,
                  downloaded_bytes INTEGER NOT NULL DEFAULT 0,
                  uploaded_bytes INTEGER NOT NULL DEFAULT 0,
                  last_raw_downloaded_bytes INTEGER,
                  last_raw_uploaded_bytes INTEGER,
                  last_success_at TEXT,
                  last_attempt_at TEXT,
                  available INTEGER NOT NULL DEFAULT 0,
                  unavailable_reason TEXT,
                  source TEXT,
                  FOREIGN KEY(key_id) REFERENCES vpn_keys(id) ON DELETE CASCADE
                )
                """
            )
            await self.conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_vpn_key_traffic_stats_success "
                "ON vpn_key_traffic_stats(last_success_at)"
            )
            await self._set_schema_version(3)
            version = 3
        if version < 4:
            now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
            await self._collapse_duplicate_pending_access_requests(now)
            await self.conn.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS idx_access_requests_one_pending
                ON access_requests(telegram_user_id)
                WHERE status = 'pending'
                """
            )
            await self.conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_access_requests_pending_created
                ON access_requests(status, requested_at)
                """
            )
            await self.conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_vpn_keys_status_type
                ON vpn_keys(status, key_type)
                """
            )
            await self._set_schema_version(4)
            version = 4
        if version < 5:
            await self._validate_reserved_awg_client_ip_duplicates()
            await self.conn.execute("DROP INDEX IF EXISTS idx_vpn_keys_client_ip_active")
            await self.conn.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS idx_vpn_keys_client_ip_reserved
                ON vpn_keys(client_ip)
                WHERE client_ip IS NOT NULL
                  AND key_type = 'awg'
                  AND status IN ('pending_apply','active','pending_revoke','pending_delete','delete_failed')
                """
            )
            await self._set_schema_version(5)
            version = 5
        if version < 6:
            await self._validate_reserved_awg_client_ip_duplicates()
            await self.conn.execute("DROP INDEX IF EXISTS idx_vpn_keys_client_ip_reserved")
            await self.conn.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS idx_vpn_keys_client_ip_reserved
                ON vpn_keys(client_ip)
                WHERE client_ip IS NOT NULL
                  AND key_type = 'awg'
                  AND status IN ('pending_apply','active','apply_failed','pending_revoke','pending_delete','delete_failed')
                """
            )
            await self._set_schema_version(6)
            version = 6
        if version < 7:
            await self._create_announcement_tables()
            await self._set_schema_version(7)
            version = 7
        if version < 8:
            await self._create_proxy_access_tables()
            await self._set_schema_version(8)
            version = 8
        if version < 9:
            await self._migrate_proxy_accesses_v9()
            await self._set_schema_version(9)
            version = 9
        if version < 10:
            await self._create_proxy_access_live_unique_index()
            await self._set_schema_version(10)
            version = 10
        if version < 11:
            await self._normalize_user_roles()
            await self._set_schema_version(11)
            version = 11
        if version < 12:
            await self._create_performance_indexes()
            await self._set_schema_version(12)
            version = 12
        if version < 13:
            await self._migrate_v13()
            await self._set_schema_version(13)
            version = 13
        if version < 14:
            await self._migrate_v14()
            await self._set_schema_version(14)
            version = 14
        if version < 15:
            await self._migrate_v15()
            await self._set_schema_version(15)
            version = 15
        if version < 16:
            await self._migrate_v16()
            await self._set_schema_version(16)
            version = 16
        if version < 17:
            await self._migrate_v17()
            await self._set_schema_version(17)
            version = 17
        if version < 18:
            await self._migrate_v18()
            await self._set_schema_version(18)
            version = 18
        if version < 19:
            await self._migrate_v19()
            await self._set_schema_version(19)
            version = 19
        if version < 20:
            await self._migrate_v20()
            await self._set_schema_version(20)
            version = 20
        if version < 21:
            await self._migrate_v21()
            await self._set_schema_version(21)
            version = 21
        if version < 22:
            await self._migrate_v22()
            await self._set_schema_version(22)
            version = 22
        if version < 23:
            await self._migrate_v23()
            await self._set_schema_version(23)
            version = 23
        if version < 24:
            await self._migrate_v24()
            await self._set_schema_version(24)
            version = 24
        if version < 25:
            await self._migrate_v25()
            await self._set_schema_version(25)
            version = 25
        if version < 26:
            await self._migrate_v26()
            await self._set_schema_version(26)
            version = 26
        if version < 27:
            await self._migrate_v27()
            await self._set_schema_version(27)
            version = 27
        if version < 28:
            await self._migrate_v28()
            await self._set_schema_version(28)
            version = 28
        if version < 29:
            await self._migrate_v29()
            await self._set_schema_version(29)
            version = 29
        if version < 30:
            await self._migrate_v30()
            await self._set_schema_version(30)
            version = 30
        if version < 31:
            await self._migrate_v31()
            await self._set_schema_version(31)
            version = 31
        if version < 32:
            await self._migrate_v32()
            await self._set_schema_version(32)
            version = 32
        if version < 33:
            await self._migrate_v33()
            await self._set_schema_version(33)
            version = 33
        if version < 34:
            await self._migrate_v34()
            await self._set_schema_version(34)
            version = 34
        if version < 35:
            await self._migrate_v35()
            await self._set_schema_version(35)
            version = 35
        if version < 36:
            await self._migrate_v36()
            await self._set_schema_version(36)
            version = 36
        if version < 37:
            await self._migrate_v37()
            await self._set_schema_version(37)
            version = 37
        if version < 38:
            await self._migrate_v38()
            await self._set_schema_version(38)
            version = 38
        if version < 39:
            await self._migrate_v39()
            await self._set_schema_version(39)
            version = 39
        if version < 40:
            await self._migrate_v40()
            await self._set_schema_version(40)
            version = 40
        if version < 41:
            await self._migrate_v41()
            await self._set_schema_version(41)
            version = 41
        if version < 42:
            await self._migrate_v42()
            await self._set_schema_version(42)
            version = 42
        if version < 43:
            await self._migrate_v43()
            await self._set_schema_version(43)
            version = 43
        if version < 44:
            await self._migrate_v44()
            await self._set_schema_version(44)
            version = 44
        if version < 45:
            await self._migrate_v45()
            await self._set_schema_version(45)
            version = 45
        if version < 46:
            await self._migrate_v46()
            await self._set_schema_version(46)
            version = 46
        if version < 47:
            await self._migrate_v47()
            await self._set_schema_version(47)
            version = 47
        if version < 48:
            await self._migrate_v48()
            await self._set_schema_version(48)
            version = 48
        if version < 49:
            await self._migrate_v49()
            await self._set_schema_version(49)
            version = 49
        if version < 50:
            await self._migrate_v50()
            await self._set_schema_version(50)
            version = 50
        if version < 51:
            await self._migrate_v51()
            await self._set_schema_version(51)
            version = 51
        if version < 52:
            await self._migrate_v52()
            await self._set_schema_version(52)
            version = 52
        if version < 53:
            await self._migrate_v53()
            await self._set_schema_version(53)
            version = 53
        if version < 54:
            await self._migrate_v54()
            await self._set_schema_version(54)
            version = 54
        if version < 55:
            await self._migrate_v55()
            await self._set_schema_version(55)
            version = 55
        if version < 56:
            await self._migrate_v56()
            await self._set_schema_version(56)
            version = 56
        if version < 57:
            await self._migrate_v57()
            await self._set_schema_version(57)
            version = 57
        if version < 58:
            await self._migrate_v58()
            await self._set_schema_version(58)
            version = 58
        if version < 59:
            await self._migrate_v59()
            await self._set_schema_version(59)
            version = 59
        await self._validate_reference_integrity()
        await self._validate_enum_values()

    async def _create_announcement_tables(self) -> None:
        await self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS announcement_batches (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              actor_user_id INTEGER NOT NULL REFERENCES users(telegram_user_id) ON DELETE RESTRICT,
              from_chat_id INTEGER NOT NULL,
              message_id INTEGER NOT NULL,
              status TEXT NOT NULL CHECK(status IN ('pending','sending','completed','failed','cancelled')),
              total_count INTEGER NOT NULL DEFAULT 0,
              success_count INTEGER NOT NULL DEFAULT 0,
              failed_count INTEGER NOT NULL DEFAULT 0,
              skipped_count INTEGER NOT NULL DEFAULT 0,
              created_at TEXT NOT NULL,
              updated_at TEXT NOT NULL,
              completed_at TEXT
            )
            """
        )
        await self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS announcement_deliveries (
              announcement_id INTEGER NOT NULL REFERENCES announcement_batches(id) ON DELETE CASCADE,
              user_id INTEGER NOT NULL REFERENCES users(telegram_user_id) ON DELETE CASCADE,
              status TEXT NOT NULL CHECK(status IN ('pending','sent','failed','skipped')),
              error_text TEXT,
              created_at TEXT NOT NULL,
              updated_at TEXT NOT NULL,
              PRIMARY KEY (announcement_id, user_id)
            )
            """
        )
        await self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_announcement_batches_status "
            "ON announcement_batches(status, updated_at)"
        )
        await self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_announcement_deliveries_status "
            "ON announcement_deliveries(announcement_id, status, user_id)"
        )

    async def _create_proxy_access_tables(self) -> None:
        await self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS proxy_accesses (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              owner_user_id INTEGER NOT NULL REFERENCES users(telegram_user_id) ON DELETE CASCADE,
              username TEXT,
              access_type TEXT NOT NULL CHECK(access_type IN ('socks5','mtproto')),
              status TEXT NOT NULL CHECK(status IN (
                'pending_apply','active','apply_failed','pending_revoke','revoked','revoke_failed','inactive',
                'pending_delete','delete_failed','deleted'
              )),
              secret_fingerprint TEXT,
              apply_generation INTEGER NOT NULL DEFAULT 0,
              payload_json TEXT NOT NULL,
              public_payload_json TEXT NOT NULL,
              created_at TEXT NOT NULL,
              updated_at TEXT NOT NULL,
              activated_at TEXT,
              last_apply_at TEXT,
              last_shown_at TEXT,
              revoked_at TEXT,
              deleted_at TEXT,
              created_by INTEGER NOT NULL REFERENCES users(telegram_user_id) ON DELETE RESTRICT,
              revoked_by INTEGER REFERENCES users(telegram_user_id) ON DELETE SET NULL,
              deleted_by INTEGER REFERENCES users(telegram_user_id) ON DELETE SET NULL,
              reason TEXT,
              error TEXT
            )
            """
        )
        await self._create_proxy_access_indexes()

    async def _create_proxy_access_indexes(self) -> None:
        await self.conn.execute("CREATE INDEX IF NOT EXISTS idx_proxy_accesses_owner ON proxy_accesses(owner_user_id)")
        await self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_proxy_accesses_owner_type_status "
            "ON proxy_accesses(owner_user_id, access_type, status)"
        )
        await self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_proxy_accesses_status_type "
            "ON proxy_accesses(status, access_type)"
        )
        await self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_proxy_accesses_login "
            "ON proxy_accesses(json_extract(payload_json, '$.login')) WHERE access_type = 'socks5'"
        )
        await self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_proxy_accesses_mtproto_fingerprint "
            "ON proxy_accesses(secret_fingerprint) "
            "WHERE access_type = 'mtproto' AND secret_fingerprint IS NOT NULL"
        )

    async def _create_proxy_access_live_unique_index(self) -> None:
        await self._validate_proxy_live_duplicates()
        await self.conn.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_proxy_accesses_one_live_per_user_type
            ON proxy_accesses(owner_user_id, access_type)
            WHERE status IN ('pending_apply','active','pending_revoke')
            """
        )

    async def _migrate_proxy_accesses_v9(self) -> None:
        table = await self.conn.execute_fetchone(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'proxy_accesses'"
        )
        if table is None:
            await self._create_proxy_access_tables()
            return
        sql = str(table["sql"] or "")
        columns = await self._table_columns("proxy_accesses")
        required_columns = {"secret_fingerprint", "apply_generation", "activated_at", "last_apply_at"}
        if required_columns.issubset(columns) and "revoke_failed" in sql:
            await self._create_proxy_access_indexes()
            return

        await self.conn.execute("DROP INDEX IF EXISTS idx_proxy_accesses_owner")
        await self.conn.execute("DROP INDEX IF EXISTS idx_proxy_accesses_owner_type_status")
        await self.conn.execute("DROP INDEX IF EXISTS idx_proxy_accesses_status_type")
        await self.conn.execute("DROP INDEX IF EXISTS idx_proxy_accesses_login")
        await self.conn.execute("DROP INDEX IF EXISTS idx_proxy_accesses_mtproto_fingerprint")
        await self.conn.execute("ALTER TABLE proxy_accesses RENAME TO proxy_accesses_v8")
        await self._create_proxy_access_tables()

        target_columns = [
            "id",
            "owner_user_id",
            "username",
            "access_type",
            "status",
            "secret_fingerprint",
            "apply_generation",
            "payload_json",
            "public_payload_json",
            "created_at",
            "updated_at",
            "activated_at",
            "last_apply_at",
            "last_shown_at",
            "revoked_at",
            "deleted_at",
            "created_by",
            "revoked_by",
            "deleted_by",
            "reason",
            "error",
        ]
        source_expressions = [
            column if column in columns else _proxy_access_default_expr(column) for column in target_columns
        ]
        await self.conn.execute(
            f"""
            INSERT INTO proxy_accesses ({",".join(target_columns)})
            SELECT {",".join(source_expressions)}
            FROM proxy_accesses_v8
            """
        )
        await self.conn.execute("DROP TABLE proxy_accesses_v8")
        await self._create_proxy_access_indexes()

    async def _table_columns(self, table_name: str) -> set[str]:
        cursor = await self.conn.execute(f"PRAGMA table_info({table_name})")
        rows = await cursor.fetchall()
        return {str(row["name"]) for row in rows}

    async def _schema_version(self) -> int:
        await self.conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        cursor = await self.conn.execute("SELECT value FROM schema_meta WHERE key = 'schema_version'")
        row = await cursor.fetchone()
        if row is None:
            return 0
        try:
            return int(row["value"])
        except (TypeError, ValueError) as exc:
            raise RuntimeError("Некорректное значение schema_meta.schema_version") from exc

    async def _set_schema_version(self, version: int) -> None:
        await self.conn.execute(
            """
            INSERT INTO schema_meta (key, value)
            VALUES ('schema_version', ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (str(version),),
        )

    async def get_meta(self, key: str) -> str | None:
        cursor = await self.conn.execute("SELECT value FROM schema_meta WHERE key = ?", (key,))
        row = await cursor.fetchone()
        return str(row["value"]) if row is not None else None

    async def set_meta(self, key: str, value: str) -> None:
        await self.conn.execute(
            "INSERT INTO schema_meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        await self.conn.commit()

    async def _collapse_duplicate_pending_access_requests(self, now: str) -> None:
        await self.conn.execute(
            """
            UPDATE access_requests
            SET status = 'rejected',
                decided_at = COALESCE(decided_at, ?),
                decision_note = COALESCE(decision_note, 'Автоматически закрыта миграцией: дубликат pending-заявки')
            WHERE id IN (
                SELECT id
                FROM (
                    SELECT
                        id,
                        ROW_NUMBER() OVER (
                            PARTITION BY telegram_user_id
                            ORDER BY requested_at ASC, id ASC
                        ) AS rn
                    FROM access_requests
                    WHERE status = 'pending'
                )
                WHERE rn > 1
            )
            """,
            (now,),
        )

    async def _validate_reference_integrity(self) -> None:
        checks = (
            ("access_requests", "telegram_user_id", False),
            ("access_requests", "decided_by", True),
            ("vpn_keys", "owner_user_id", False),
            ("vpn_keys", "created_by", False),
            ("vpn_keys", "revoked_by", True),
            ("vpn_keys", "deleted_by", True),
            ("key_bundles", "user_id", False),
            ("user_limits", "user_id", False),
            ("proxy_accesses", "owner_user_id", False),
            ("proxy_accesses", "created_by", False),
            ("proxy_accesses", "revoked_by", True),
            ("proxy_accesses", "deleted_by", True),
        )
        for table, column, nullable in checks:
            null_filter = f"{table}.{column} IS NOT NULL AND " if nullable else ""
            cursor = await self.conn.execute(
                f"""
                SELECT COUNT(*) AS cnt
                FROM {table}
                LEFT JOIN users ON users.telegram_user_id = {table}.{column}
                WHERE {null_filter}users.telegram_user_id IS NULL
                """
            )
            row = await cursor.fetchone()
            count = int(row["cnt"]) if row is not None else 0
            if count:
                raise RuntimeError(
                    "Найдены записи без связанного пользователя: "
                    f"table={table} column={column} count={count}. "
                    "Остановите запуск, сделайте backup SQLite DB и вручную восстановите владельца "
                    "или удалите orphan-записи после проверки."
                )
        cursor = await self.conn.execute(
            """
            SELECT COUNT(*) AS cnt
            FROM vpn_key_traffic_stats
            LEFT JOIN vpn_keys ON vpn_keys.id = vpn_key_traffic_stats.key_id
            WHERE vpn_keys.id IS NULL
            """
        )
        row = await cursor.fetchone()
        count = int(row["cnt"]) if row is not None else 0
        if count:
            raise RuntimeError(
                "Найдены orphan-записи traffic stats: table=vpn_key_traffic_stats "
                f"column=key_id count={count}. Остановите запуск, сделайте backup SQLite DB "
                "и вручную удалите/восстановите статистику после проверки."
            )

    async def _validate_enum_values(self) -> None:
        enum_checks = (
            (
                "users",
                "role",
                ("SUPERADMIN", "MODERATOR", "APPROVED_USER", "PENDING_USER", "BLOCKED_USER"),
            ),
            ("access_requests", "status", ("pending", "approved", "rejected")),
            (
                "vpn_keys",
                "key_type",
                ("xray", "awg", "hysteria2"),
            ),
            ("vpn_keys", "transport", ("tcp", "http")),
            # 'basic' | 'extended' — the all-in-one variant. No CHECK in the DDL
            # (same as transport): validated in code on write and here at boot.
            ("key_bundles", "kind", ("basic", "extended")),
            (
                "vpn_keys",
                "status",
                (
                    "pending_apply",
                    "active",
                    "suspended",
                    "apply_failed",
                    "pending_revoke",
                    "revoked",
                    "pending_delete",
                    "delete_failed",
                    "deleted",
                    "failed",
                ),
            ),
            (
                "key_bundles",
                "status",
                (
                    "active",
                    "pending_revoke",
                    "revoked",
                    "pending_delete",
                    "delete_failed",
                    "deleted",
                ),
            ),
            ("proxy_entries", "proxy_type", ("socks5", "socks4", "http", "https")),
            ("proxy_entries", "status", ("active", "disabled")),
            ("proxy_accesses", "access_type", ("socks5", "mtproto")),
            (
                "proxy_accesses",
                "status",
                (
                    "pending_apply",
                    "active",
                    "suspended",
                    "apply_failed",
                    "pending_revoke",
                    "revoked",
                    "revoke_failed",
                    "inactive",
                    "pending_delete",
                    "delete_failed",
                    "deleted",
                ),
            ),
            ("announcement_batches", "status", ("pending", "sending", "completed", "failed", "cancelled", "scheduled")),
            ("announcement_deliveries", "status", ("pending", "sent", "failed", "skipped")),
            ("warp_split_sources", "kind", ("cidr_text", "google_json")),
            ("warp_split_sources", "mode", ("add", "subtract")),
        )
        for table, column, allowed_values in enum_checks:
            placeholders = ",".join("?" for _ in allowed_values)
            cursor = await self.conn.execute(
                f"SELECT COUNT(*) AS cnt FROM {table} WHERE {column} NOT IN ({placeholders})",
                allowed_values,
            )
            row = await cursor.fetchone()
            count = int(row["cnt"]) if row is not None else 0
            if count:
                raise RuntimeError(
                    "Найдены некорректные enum-значения в SQLite: "
                    f"table={table} column={column} count={count}. "
                    "Остановите запуск, сделайте backup SQLite DB и исправьте значения вручную."
                )

    async def _validate_reserved_awg_client_ip_duplicates(self) -> None:
        cursor = await self.conn.execute(
            """
            SELECT client_ip, COUNT(*) AS cnt
            FROM vpn_keys
            WHERE key_type = 'awg'
              AND client_ip IS NOT NULL
              AND status IN ('pending_apply','active','apply_failed','pending_revoke','pending_delete','delete_failed')
            GROUP BY client_ip
            HAVING COUNT(*) > 1
            LIMIT 1
            """
        )
        row = await cursor.fetchone()
        if row is not None:
            raise RuntimeError(
                "Найдены дубли AWG client_ip в reserved статусах: "
                f"client_ip={row['client_ip']} count={row['cnt']}. "
                "Остановите запуск, сделайте backup SQLite DB и вручную разберите конфликт перед миграцией."
            )

    async def _migrate_v13(self) -> None:
        vpn_cols = await self._table_columns("vpn_keys")
        if "expires_at" not in vpn_cols:
            await self.conn.execute("ALTER TABLE vpn_keys ADD COLUMN expires_at TEXT DEFAULT NULL")
        user_cols = await self._table_columns("users")
        if "trial_quota_reset_at" not in user_cols:
            await self.conn.execute("ALTER TABLE users ADD COLUMN trial_quota_reset_at TEXT DEFAULT NULL")
        await self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS trial_key_requests (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              telegram_user_id INTEGER NOT NULL REFERENCES users(telegram_user_id) ON DELETE CASCADE,
              key_type TEXT NOT NULL CHECK(key_type IN ('xray','awg')),
              status TEXT NOT NULL CHECK(status IN ('pending','approved','rejected')),
              key_id INTEGER REFERENCES vpn_keys(id) ON DELETE SET NULL,
              requested_at TEXT NOT NULL,
              decided_by INTEGER REFERENCES users(telegram_user_id) ON DELETE SET NULL,
              decided_at TEXT
            )
            """
        )
        await self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_vpn_keys_expires_at "
            "ON vpn_keys(expires_at) WHERE expires_at IS NOT NULL AND status = 'active'"
        )
        await self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_trial_requests_user "
            "ON trial_key_requests(telegram_user_id, status)"
        )

    async def _migrate_v14(self) -> None:
        user_cols = await self._table_columns("users")
        if "note" not in user_cols:
            await self.conn.execute("ALTER TABLE users ADD COLUMN note TEXT DEFAULT NULL")

    async def _migrate_v15(self) -> None:
        vpn_cols = await self._table_columns("vpn_keys")
        if "expiry_notified_days" not in vpn_cols:
            await self.conn.execute(
                "ALTER TABLE vpn_keys ADD COLUMN expiry_notified_days TEXT DEFAULT NULL"
            )

    async def _migrate_v16(self) -> None:
        cols = await self._table_columns("announcement_batches")
        if "scheduled_at" in cols:
            return
        # SQLite always rewrites FK references in sibling tables when renaming,
        # regardless of PRAGMA foreign_keys state in 3.26+. Instead we:
        # 1. create a _new table with the updated schema;
        # 2. copy data;
        # 3. drop the old table (FK OFF to avoid cascade complications);
        # 4. rename _new → original (no sibling FK references _new, so nothing to rewrite).
        #
        # All statements run on the RAW connection (mirroring _migrate_v17): the
        # pragma toggles only take effect outside an open transaction, so we
        # commit() first, then run the rebuild on a single raw transaction, and
        # re-enable FK in `finally` AFTER the raw.commit() closes that
        # transaction — otherwise PRAGMA foreign_keys = ON would be silently
        # ignored and FK enforcement would stay OFF.
        await self.commit()
        raw = self._raw_conn()
        await raw.execute("PRAGMA foreign_keys = OFF")
        try:
            # One explicit transaction so a crash mid-rebuild rolls back atomically;
            # the DROP IF EXISTS guard makes a re-run self-healing if an older build
            # ever left an orphan _new table behind (see _migrate_v29 for the full
            # rationale on sqlite3 legacy autocommit-of-leading-DDL).
            await raw.execute("BEGIN")
            await raw.execute("DROP TABLE IF EXISTS announcement_batches_new")
            await raw.execute("DROP INDEX IF EXISTS idx_announcement_batches_status")
            await raw.execute(
                """
                CREATE TABLE announcement_batches_new (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  actor_user_id INTEGER NOT NULL REFERENCES users(telegram_user_id) ON DELETE RESTRICT,
                  from_chat_id INTEGER NOT NULL,
                  message_id INTEGER NOT NULL,
                  status TEXT NOT NULL CHECK(status IN ('pending','sending','completed','failed','cancelled','scheduled')),
                  total_count INTEGER NOT NULL DEFAULT 0,
                  success_count INTEGER NOT NULL DEFAULT 0,
                  failed_count INTEGER NOT NULL DEFAULT 0,
                  skipped_count INTEGER NOT NULL DEFAULT 0,
                  created_at TEXT NOT NULL,
                  updated_at TEXT NOT NULL,
                  completed_at TEXT,
                  scheduled_at TEXT
                )
                """
            )
            await raw.execute(
                """
                INSERT INTO announcement_batches_new (
                  id, actor_user_id, from_chat_id, message_id, status,
                  total_count, success_count, failed_count, skipped_count,
                  created_at, updated_at, completed_at, scheduled_at
                )
                SELECT id, actor_user_id, from_chat_id, message_id, status,
                       total_count, success_count, failed_count, skipped_count,
                       created_at, updated_at, completed_at, NULL
                FROM announcement_batches
                """
            )
            await raw.execute("DROP TABLE announcement_batches")
            await raw.execute("ALTER TABLE announcement_batches_new RENAME TO announcement_batches")
            await raw.execute(
                "CREATE INDEX IF NOT EXISTS idx_announcement_batches_status "
                "ON announcement_batches(status, updated_at)"
            )
            await raw.execute(
                "CREATE INDEX IF NOT EXISTS idx_announcement_batches_scheduled "
                "ON announcement_batches(scheduled_at) "
                "WHERE status = 'scheduled' AND scheduled_at IS NOT NULL"
            )
            await raw.commit()
        except Exception:
            await raw.rollback()
            raise
        finally:
            # Re-enable FK after committing so the pragma actually takes effect
            # (SQLite ignores it inside a transaction).
            await raw.execute("PRAGMA foreign_keys = ON")

    async def _migrate_v17(self) -> None:
        # Idempotency guard, like every other rebuild in the chain (v9, v16, v29,
        # v36): the rebuild widens the role CHECK to MODERATOR, so a table whose
        # CHECK already lists it (a fresh DB from schema.sql, or the chain re-run on
        # a database whose schema_version went missing) has nothing to gain from it.
        # And re-running it would LOSE data: it copies only the nine v16 columns, so
        # every users column added later (language, expiry_notifications_enabled —
        # _migrate_v26) would be dropped and come back with its default.
        users = await self.conn.execute_fetchone(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'users'"
        )
        if users is not None and "'MODERATOR'" in str(users["sql"] or ""):
            return
        # Commit any writes buffered by previous migrations so that
        # PRAGMA foreign_keys = OFF takes effect (SQLite silently ignores
        # the pragma when a transaction is already open).
        await self.commit()
        raw = self._raw_conn()
        await raw.execute("PRAGMA foreign_keys = OFF")
        try:
            # One explicit transaction so a crash mid-rebuild rolls back atomically;
            # the DROP IF EXISTS guard makes a re-run self-healing if an older build
            # ever left an orphan _new table behind (see _migrate_v29 for the full
            # rationale on sqlite3 legacy autocommit-of-leading-DDL).
            await raw.execute("BEGIN")
            await raw.execute("DROP TABLE IF EXISTS users_new")
            await raw.execute("DROP INDEX IF EXISTS idx_users_role")
            await raw.execute("DROP INDEX IF EXISTS idx_users_active_role")
            await raw.execute(
                """
                CREATE TABLE users_new (
                  telegram_user_id INTEGER PRIMARY KEY,
                  username TEXT,
                  first_name TEXT,
                  role TEXT NOT NULL CHECK(role IN ('SUPERADMIN','MODERATOR','APPROVED_USER','PENDING_USER','BLOCKED_USER')),
                  created_at TEXT NOT NULL,
                  updated_at TEXT NOT NULL,
                  blocked_at TEXT,
                  trial_quota_reset_at TEXT DEFAULT NULL,
                  note TEXT DEFAULT NULL
                )
                """
            )
            # Explicit column list (not SELECT *) so a future divergence in
            # column order between schema.sql and this rebuild cannot silently
            # misalign data.
            await raw.execute(
                """
                INSERT INTO users_new (
                  telegram_user_id, username, first_name, role,
                  created_at, updated_at, blocked_at, trial_quota_reset_at, note
                )
                SELECT
                  telegram_user_id, username, first_name, role,
                  created_at, updated_at, blocked_at, trial_quota_reset_at, note
                FROM users
                """
            )
            await raw.execute("DROP TABLE users")
            await raw.execute("ALTER TABLE users_new RENAME TO users")
            await raw.execute("CREATE INDEX IF NOT EXISTS idx_users_role ON users(role)")
            await raw.execute(
                "CREATE INDEX IF NOT EXISTS idx_users_active_role ON users(role) WHERE blocked_at IS NULL"
            )
            await raw.commit()
        except Exception:
            await raw.rollback()
            raise
        finally:
            # Re-enable FK after committing so the pragma takes effect
            # (SQLite ignores it inside a transaction).
            await raw.execute("PRAGMA foreign_keys = ON")

    async def _migrate_v18(self) -> None:
        # Prevents double-grant at the DB level: a second INSERT while a pending
        # row already exists for the same user raises IntegrityError instead of
        # silently creating a duplicate pending trial request.
        await self.conn.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_trial_requests_one_pending
            ON trial_key_requests(telegram_user_id)
            WHERE status = 'pending'
            """
        )

    async def _migrate_v19(self) -> None:
        # Repair installations where the IP allocator reused the client_ip of a
        # revoked-but-not-deleted AWG key before that key was cleaned up.  When
        # such a row later transitions from 'revoked' (outside the partial unique
        # index) to 'pending_delete' (inside it) it would collide with the active
        # key that now owns the same IP.  Nulling the IP here is safe: the AWG
        # peer was already removed from the config when the key was revoked.
        await self.conn.execute(
            """
            UPDATE vpn_keys
            SET client_ip = NULL
            WHERE key_type = 'awg'
              AND status = 'revoked'
              AND client_ip IS NOT NULL
              AND client_ip IN (
                SELECT client_ip FROM vpn_keys
                WHERE key_type = 'awg'
                  AND status IN (
                    'pending_apply','active','apply_failed',
                    'pending_revoke','pending_delete','delete_failed'
                  )
                  AND client_ip IS NOT NULL
              )
            """
        )

    async def _migrate_v20(self) -> None:
        # WARP outbound-IP masking module settings (single-row table, id = 1).
        # Disabled by default; runtime columns are reset on every bot restart.
        await self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS warp_settings (
              id              INTEGER PRIMARY KEY DEFAULT 1,
              enabled         INTEGER NOT NULL DEFAULT 0,
              config_path     TEXT    NOT NULL DEFAULT '/etc/amnezia/out-warp.conf',
              interface_name  TEXT    NOT NULL DEFAULT 'out-warp',
              routes_count    INTEGER NOT NULL DEFAULT 0,
              tunnel_up       INTEGER NOT NULL DEFAULT 0,
              routes_active   INTEGER NOT NULL DEFAULT 0,
              fail_streak     INTEGER NOT NULL DEFAULT 0,
              success_streak  INTEGER NOT NULL DEFAULT 0,
              last_handshake  INTEGER NOT NULL DEFAULT 0,
              last_check_ts   INTEGER NOT NULL DEFAULT 0,
              updated_at      INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        await self.conn.execute("INSERT OR IGNORE INTO warp_settings (id) VALUES (1)")

    async def _migrate_v21(self) -> None:
        # Protocol modules table — tracks which protocols are enabled/disabled.
        # All four protocols are seeded as enabled.
        await self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS protocol_modules (
              name        TEXT PRIMARY KEY,
              enabled     INTEGER NOT NULL DEFAULT 1,
              disabled_at TEXT,
              disabled_by INTEGER REFERENCES users(telegram_user_id) ON DELETE SET NULL
            )
            """
        )
        for name in ("xray", "awg", "socks5", "mtproto"):
            await self.conn.execute(
                "INSERT OR IGNORE INTO protocol_modules (name, enabled) VALUES (?, 1)",
                (name,),
            )

    async def _migrate_v22(self) -> None:
        # Archive of traffic bytes for hard-deleted VPN keys, so dashboard
        # lifetime totals keep counting traffic from keys that no longer exist.
        # The covering indexes let the dashboard aggregations run as index-only
        # scans. The table is also declared in schema.sql (re-ensured on every
        # bootstrap); this migration backfills the object on legacy databases.
        await self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS deleted_key_traffic_archive (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              key_id INTEGER NOT NULL,
              owner_user_id INTEGER NOT NULL,
              key_type TEXT NOT NULL,
              downloaded_bytes INTEGER NOT NULL DEFAULT 0,
              uploaded_bytes INTEGER NOT NULL DEFAULT 0,
              deleted_at TEXT NOT NULL
            )
            """
        )
        await self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_deleted_key_traffic_archive_type "
            "ON deleted_key_traffic_archive(key_type, downloaded_bytes, uploaded_bytes)"
        )
        await self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_deleted_key_traffic_archive_owner "
            "ON deleted_key_traffic_archive(owner_user_id, downloaded_bytes, uploaded_bytes)"
        )

    async def _migrate_v23(self) -> None:
        # VLESS transport selector on vpn_keys: 'tcp' (vless-in, flow=xtls-rprx-vision)
        # or 'http' (vless-xhttp-reality, no flow). Adding the column with a NOT NULL
        # DEFAULT 'tcp' backfills every existing row to 'tcp' (all pre-XHTTP keys are
        # TCP), which is exactly the desired migration. Guarded by a column check so
        # the migration is idempotent. Also declared in schema.sql for fresh DBs.
        vpn_cols = await self._table_columns("vpn_keys")
        if "transport" not in vpn_cols:
            await self.conn.execute(
                "ALTER TABLE vpn_keys ADD COLUMN transport TEXT NOT NULL DEFAULT 'tcp'"
            )

    async def _migrate_v24(self) -> None:
        # Server-status panel settings (single-row table, id = 1). Holds the
        # "detailed metrics" toggle (load average, uptime, network smoothing),
        # disabled by default. Also declared in schema.sql for fresh DBs.
        await self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS server_status_settings (
              id               INTEGER PRIMARY KEY DEFAULT 1,
              detailed_enabled INTEGER NOT NULL DEFAULT 0,
              updated_at       INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        await self.conn.execute("INSERT OR IGNORE INTO server_status_settings (id) VALUES (1)")

    async def _migrate_v25(self) -> None:
        # Maintenance-mode settings (single-row table, id = 1). Holds the global
        # maintenance toggle, an optional custom banner message, and who/when it
        # was turned on. Disabled by default. Also declared in schema.sql for
        # fresh DBs.
        await self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS maintenance_settings (
              id         INTEGER PRIMARY KEY DEFAULT 1,
              enabled    INTEGER NOT NULL DEFAULT 0,
              message    TEXT,
              started_at INTEGER NOT NULL DEFAULT 0,
              started_by INTEGER,
              updated_at INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        await self.conn.execute("INSERT OR IGNORE INTO maintenance_settings (id) VALUES (1)")

    async def _migrate_v26(self) -> None:
        # Per-user settings on the users table:
        #  - language: NULL means "follow the global BOT_LANGUAGE default"; values
        #    'ru'/'en' override it for that user.
        #  - expiry_notifications_enabled: opt-out toggle for the "key expires in N
        #    days" reminders (1 = receive, default). Guarded by column checks so the
        #    migration is idempotent. Also declared in schema.sql for fresh DBs.
        user_cols = await self._table_columns("users")
        if "language" not in user_cols:
            await self.conn.execute("ALTER TABLE users ADD COLUMN language TEXT DEFAULT NULL")
        if "expiry_notifications_enabled" not in user_cols:
            await self.conn.execute(
                "ALTER TABLE users ADD COLUMN expiry_notifications_enabled INTEGER NOT NULL DEFAULT 1"
            )

    async def _migrate_v27(self) -> None:
        # Segmented announcements: persist the audience filter (roles/protocols/
        # transports as JSON) on each batch so scheduled/resumed sends re-validate
        # against the chosen segment instead of the default approved-users audience.
        # NULL means an unsegmented (legacy "send to all") batch. Guarded by a
        # column check so the migration is idempotent. Also declared in schema.sql
        # for fresh DBs.
        batch_cols = await self._table_columns("announcement_batches")
        if "recipient_filter_json" not in batch_cols:
            await self.conn.execute(
                "ALTER TABLE announcement_batches ADD COLUMN recipient_filter_json TEXT"
            )

    async def _migrate_v28(self) -> None:
        # Transport/profile-aware Xray key naming. Two idempotent parts:
        #  1) Add the xhttp_profile column (NOT NULL DEFAULT 'base') — meaningful
        #     only for http keys; tcp/AWG/legacy rows stay 'base'. Also declared in
        #     schema.sql for fresh DBs.
        #  2) Rewrite Xray email labels into the scheme that encodes transport+
        #     profile: tcp -> xray_tcp_<rnd>, http -> xray_http_base_<rnd> (every
        #     pre-profile http key is base). UUIDs are NEVER touched (client
        #     identity). The live Xray config is reconciled to match on the next
        #     startup (XrayService.reconcile_email_labels). NOTE: Xray stats are
        #     keyed by email, so the rename resets accumulated per-label stats — an
        #     accepted trade-off.
        vpn_cols = await self._table_columns("vpn_keys")
        if "xhttp_profile" not in vpn_cols:
            await self.conn.execute(
                "ALTER TABLE vpn_keys ADD COLUMN xhttp_profile TEXT NOT NULL DEFAULT 'base'"
            )
        await self._relabel_xray_emails_v28()

    async def _migrate_v29(self) -> None:
        # Hysteria2 integration. Two idempotent parts:
        #  1) Allow 'hysteria2' as a vpn_keys.key_type. SQLite cannot ALTER a CHECK
        #     constraint, so the table is rebuilt when the legacy CHECK is present.
        #     Skipped when the CHECK already lists hysteria2 (fresh DBs created from
        #     schema.sql already include it), so the migration is a no-op there.
        #  2) Seed the 'hysteria2' protocol module row (mirrors schema.sql).
        await self._migrate_v29_vpn_keys_key_type_check()
        await self.conn.execute(
            "INSERT OR IGNORE INTO protocol_modules (name, enabled) VALUES ('hysteria2', 1)"
        )

    async def _migrate_v29_vpn_keys_key_type_check(self) -> None:
        table = await self.conn.execute_fetchone(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'vpn_keys'"
        )
        if table is None:
            return
        if "hysteria2" in str(table["sql"] or ""):
            # CHECK already lists hysteria2 (fresh DB / re-run) — nothing to rebuild.
            return
        # Rebuild vpn_keys to widen the key_type CHECK. UUIDs and every other column
        # are copied verbatim (client identity is never touched). Same approach as
        # _migrate_v16/_migrate_v17: run on the RAW connection with FK enforcement
        # OFF so dropping the old table does not cascade into vpn_key_traffic_stats
        # / trial_key_requests, then re-enable FK AFTER the commit (SQLite ignores
        # the pragma inside a transaction).
        #
        # Crash safety: the whole rebuild runs inside one explicit BEGIN…COMMIT.
        # Without it the leading `CREATE TABLE vpn_keys_new` (DDL) would autocommit
        # under sqlite3's legacy isolation mode — an implicit transaction only opens
        # before the first DML — so a crash between that CREATE and the final commit
        # would leave an orphan vpn_keys_new behind and the re-run would die on
        # "table vpn_keys_new already exists". The `DROP TABLE IF EXISTS` guard makes
        # the re-run self-healing even for a DB orphaned by an older build, and the
        # explicit transaction makes the rebuild atomic going forward.
        #
        # FORWARD-NOTE (not implemented here): if the connection default ever flips
        # to PRAGMA foreign_keys=ON *without* this local OFF toggle, the RENAME step
        # would have to keep foreign_keys=OFF for the duration anyway, because
        # vpn_key_traffic_stats holds an FK → vpn_keys(id). Today the toggle above
        # already guarantees that, so it does not bite.
        await self.commit()
        raw = self._raw_conn()
        await raw.execute("PRAGMA foreign_keys = OFF")
        try:
            await raw.execute("BEGIN")
            await raw.execute("DROP TABLE IF EXISTS vpn_keys_new")
            for index_name in (
                "idx_vpn_keys_owner",
                "idx_vpn_keys_type_status",
                "idx_vpn_keys_status_type",
                "idx_vpn_keys_owner_type_status",
                "idx_vpn_keys_uuid",
                "idx_vpn_keys_email_label",
                "idx_vpn_keys_public_key",
                "idx_vpn_keys_short_id",
                "idx_vpn_keys_client_ip_reserved",
                "idx_vpn_keys_expires_at",
            ):
                await raw.execute(f"DROP INDEX IF EXISTS {index_name}")
            await raw.execute(
                """
                CREATE TABLE vpn_keys_new (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  owner_user_id INTEGER NOT NULL REFERENCES users(telegram_user_id) ON DELETE CASCADE,
                  username TEXT,
                  key_type TEXT NOT NULL CHECK(key_type IN ('xray','awg','hysteria2')),
                  status TEXT NOT NULL CHECK(status IN ('pending_apply','active','apply_failed','pending_revoke','revoked','pending_delete','delete_failed','deleted','failed')),
                  note TEXT,
                  uuid TEXT,
                  email_label TEXT,
                  public_key TEXT,
                  client_ip TEXT,
                  payload_json TEXT NOT NULL,
                  public_payload_json TEXT NOT NULL,
                  created_at TEXT NOT NULL,
                  updated_at TEXT NOT NULL,
                  revoked_at TEXT,
                  expires_at TEXT DEFAULT NULL,
                  expiry_notified_days TEXT DEFAULT NULL,
                  transport TEXT NOT NULL DEFAULT 'tcp',
                  xhttp_profile TEXT NOT NULL DEFAULT 'base',
                  deleted_at TEXT,
                  created_by INTEGER NOT NULL,
                  revoked_by INTEGER,
                  deleted_by INTEGER
                )
                """
            )
            # Explicit column list (not SELECT *) so a future column-order divergence
            # between schema.sql and this rebuild cannot silently misalign data.
            await raw.execute(
                """
                INSERT INTO vpn_keys_new (
                  id, owner_user_id, username, key_type, status, note, uuid, email_label,
                  public_key, client_ip, payload_json, public_payload_json, created_at,
                  updated_at, revoked_at, expires_at, expiry_notified_days, transport,
                  xhttp_profile, deleted_at, created_by, revoked_by, deleted_by
                )
                SELECT
                  id, owner_user_id, username, key_type, status, note, uuid, email_label,
                  public_key, client_ip, payload_json, public_payload_json, created_at,
                  updated_at, revoked_at, expires_at, expiry_notified_days, transport,
                  xhttp_profile, deleted_at, created_by, revoked_by, deleted_by
                FROM vpn_keys
                """
            )
            await raw.execute("DROP TABLE vpn_keys")
            await raw.execute("ALTER TABLE vpn_keys_new RENAME TO vpn_keys")
            # Recreate every vpn_keys index so a single bootstrap ends with the full
            # set (mirrors schema.sql plus the migration-only partials from v5/v6/v13).
            await raw.execute("CREATE INDEX IF NOT EXISTS idx_vpn_keys_owner ON vpn_keys(owner_user_id)")
            await raw.execute("CREATE INDEX IF NOT EXISTS idx_vpn_keys_type_status ON vpn_keys(key_type, status)")
            await raw.execute("CREATE INDEX IF NOT EXISTS idx_vpn_keys_status_type ON vpn_keys(status, key_type)")
            await raw.execute(
                "CREATE INDEX IF NOT EXISTS idx_vpn_keys_owner_type_status ON vpn_keys(owner_user_id, key_type, status)"
            )
            await raw.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_vpn_keys_uuid ON vpn_keys(uuid) WHERE uuid IS NOT NULL"
            )
            await raw.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_vpn_keys_email_label ON vpn_keys(email_label) WHERE email_label IS NOT NULL"
            )
            await raw.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_vpn_keys_public_key ON vpn_keys(public_key) WHERE public_key IS NOT NULL"
            )
            await raw.execute(
                "CREATE INDEX IF NOT EXISTS idx_vpn_keys_short_id "
                "ON vpn_keys(json_extract(payload_json, '$.short_id')) "
                "WHERE key_type = 'xray' AND json_valid(payload_json) AND json_extract(payload_json, '$.short_id') IS NOT NULL"
            )
            await raw.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_vpn_keys_client_ip_reserved "
                "ON vpn_keys(client_ip) "
                "WHERE client_ip IS NOT NULL AND key_type = 'awg' "
                "AND status IN ('pending_apply','active','apply_failed','pending_revoke','pending_delete','delete_failed')"
            )
            await raw.execute(
                "CREATE INDEX IF NOT EXISTS idx_vpn_keys_expires_at "
                "ON vpn_keys(expires_at) WHERE expires_at IS NOT NULL AND status = 'active'"
            )
            await raw.commit()
        except Exception:
            await raw.rollback()
            raise
        finally:
            # Re-enable FK after committing so the pragma actually takes effect
            # (SQLite ignores PRAGMA foreign_keys while a transaction is open).
            await raw.execute("PRAGMA foreign_keys = ON")

    async def _migrate_v30(self) -> None:
        # WARP module: two new warp_settings columns, both idempotent and also
        # declared in schema.sql for fresh DBs.
        #  1) kill_switch — operator opt-in fail-closed. When ON (and the monitor
        #     runs in legacy non-observer mode) the health monitor keeps the tunnel
        #     routes on a tunnel-down instead of removing them, so masked traffic
        #     blackholes on the down interface rather than leaking out the real IP.
        #     Defaults OFF (0) to preserve the existing fallback-to-direct behaviour.
        #  2) config_installed — decouples "a config is installed" from "routes_count
        #     > 0". A full-tunnel AllowedIPs (0.0.0.0/0) is stripped by the routes
        #     helper, leaving routes_count == 0, which previously made the module
        #     refuse to start. Backfilled to 1 for any row that already produced
        #     routes so existing installs keep their "config present" state.
        warp_cols = await self._table_columns("warp_settings")
        if "kill_switch" not in warp_cols:
            await self.conn.execute(
                "ALTER TABLE warp_settings ADD COLUMN kill_switch INTEGER NOT NULL DEFAULT 0"
            )
        if "config_installed" not in warp_cols:
            await self.conn.execute(
                "ALTER TABLE warp_settings ADD COLUMN config_installed INTEGER NOT NULL DEFAULT 0"
            )
            await self.conn.execute(
                "UPDATE warp_settings SET config_installed = 1 WHERE routes_count > 0"
            )

    async def _migrate_v31(self) -> None:
        # Per-key REALITY spiderX (spx) for VLESS client links. Purely client-side:
        # the value is emitted into the client link only, never into the server
        # inbound, so xray is never touched or restarted. This migration only adds
        # the nullable spider_x column. NULL means "do not emit spx", so every
        # pre-v31 row (and every non-xray row) stays fully backward compatible.
        # Guarded by a column check; also declared in schema.sql for fresh DBs.
        #
        # The pool BACKFILL is intentionally NOT done here: a version-gated
        # migration runs only once, so an operator who first boots this version
        # with an empty XRAY_SPIDER_X_POOL and enables it on a later restart would
        # never get their existing keys backfilled. The fill lives in
        # _ensure_spider_x_backfill(), which bootstrap() re-runs every startup
        # (idempotent), so enabling the pool at any time backfills the old keys.
        vpn_cols = await self._table_columns("vpn_keys")
        if "spider_x" not in vpn_cols:
            await self.conn.execute("ALTER TABLE vpn_keys ADD COLUMN spider_x TEXT")

    async def _migrate_v32(self) -> None:
        # All-in-one subscription: the key_bundles table plus a vpn_keys.bundle_id
        # link. Pure DB layer — no observable bot behaviour changes until PR-2 wires
        # a service on top. All statements are idempotent (IF NOT EXISTS + a column
        # guard) and mirror schema.sql for fresh DBs.
        #
        # No table-rebuild is needed here, so none is done: bundle_id is added with a
        # plain ADD COLUMN. SQLite allows ADD COLUMN with a REFERENCES clause ONLY
        # when the column's default is NULL, so bundle_id has no DEFAULT at all (its
        # implicit default is NULL) and every pre-v32 row becomes a standalone key
        # (bundle_id IS NULL). Foreign-key enforcement stays ON throughout — a plain
        # ADD COLUMN never re-checks existing rows (they are all NULL) and never
        # cascades, so there is nothing to toggle off.
        #
        # key_bundles must exist BEFORE the ALTER that references it, so it is
        # created first. ON DELETE RESTRICT on bundle_id is deliberate (see
        # schema.sql): a bundle cannot be deleted while any child key still points at
        # it. CASCADE would silently drop the children and orphan their backend
        # credentials, so PR-2's service must revoke on the backends and clear the
        # children before deleting a bundle row.
        await self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS key_bundles (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              user_id INTEGER NOT NULL REFERENCES users(telegram_user_id) ON DELETE CASCADE,
              label TEXT NOT NULL UNIQUE,
              note TEXT,
              status TEXT NOT NULL CHECK(status IN ('active','pending_revoke','revoked','pending_delete','delete_failed','deleted')),
              token TEXT NOT NULL UNIQUE,
              created_at TEXT NOT NULL,
              updated_at TEXT NOT NULL,
              revoked_at TEXT,
              deleted_at TEXT
            )
            """
        )
        await self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_key_bundles_user_id ON key_bundles(user_id)"
        )
        await self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_key_bundles_status ON key_bundles(status)"
        )
        vpn_cols = await self._table_columns("vpn_keys")
        if "bundle_id" not in vpn_cols:
            await self.conn.execute(
                "ALTER TABLE vpn_keys ADD COLUMN bundle_id INTEGER REFERENCES key_bundles(id) ON DELETE RESTRICT"
            )
        await self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_vpn_keys_bundle_id ON vpn_keys(bundle_id) WHERE bundle_id IS NOT NULL"
        )

    async def _migrate_v33(self) -> None:
        # key_bundles.display_no: the number the user reads as «All-in-One #N».
        #
        # Until now a bundle showed its own primary key, and because key_bundles has
        # an AUTOINCREMENT sequence separate from vpn_keys, the first subscription
        # read «#1» while ordinary keys were already at «#176» — two counters where
        # the user sees one list. display_no is reserved out of the vpn_keys id space
        # instead, which is what makes the count single (see
        # repositories.vpn_keys.reserve_key_number for the mechanism and why bumping
        # sqlite_sequence is the safe way to do it).
        #
        # The column is nullable because SQLite cannot ADD COLUMN a NOT NULL column
        # without a constant default, and there is no sensible constant here. The
        # backfill below leaves no NULL behind and the repository always writes the
        # column, so "nullable" is a statement about ALTER TABLE, not about the data.
        # Mirrors schema.sql.
        cols = await self._table_columns("key_bundles")
        if "display_no" not in cols:
            await self.conn.execute("ALTER TABLE key_bundles ADD COLUMN display_no INTEGER")
        # Existing bundles are renumbered oldest-first, so their order in the merged
        # list matches the order they were created in. Every row is reserved through
        # the same allocator the runtime uses, which also advances the vpn_keys
        # counter past all of them — no future key can collide with a number already
        # on screen. Idempotent: a re-run finds no NULL rows and reserves nothing.
        cursor = await self.conn.execute(
            "SELECT id FROM key_bundles WHERE display_no IS NULL ORDER BY created_at ASC, id ASC"
        )
        pending = [int(row["id"]) for row in await cursor.fetchall()]
        for bundle_id in pending:
            await self.conn.execute(
                """
                INSERT OR IGNORE INTO sqlite_sequence (name, seq)
                VALUES ('vpn_keys', (SELECT IFNULL(MAX(id), 0) FROM vpn_keys))
                """
            )
            await self.conn.execute(
                "UPDATE sqlite_sequence SET seq = seq + 1 WHERE name = 'vpn_keys'"
            )
            seq_cursor = await self.conn.execute(
                "SELECT seq FROM sqlite_sequence WHERE name = 'vpn_keys'"
            )
            seq_row = await seq_cursor.fetchone()
            if seq_row is None:
                raise RuntimeError("vpn_keys AUTOINCREMENT counter is missing — cannot renumber bundles")
            await self.conn.execute(
                "UPDATE key_bundles SET display_no = ? WHERE id = ?",
                (int(seq_row["seq"]), bundle_id),
            )
        await self.conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_key_bundles_display_no ON key_bundles(display_no)"
        )

    async def _migrate_v34(self) -> None:
        # WARP selective-split prefix feeds: three new tables and three seed rows.
        # Mirrors schema.sql; every statement is idempotent (IF NOT EXISTS /
        # INSERT OR IGNORE) so a re-run is a no-op.
        #
        # Nothing is backfilled here, and that is the whole backward-compatibility
        # story. The manual prefixes that exist today live in
        # /etc/vpn-bot/warp-split.list, which this layer must not read (the DB
        # layer has no business touching /etc, and on a dev box the file is not
        # even there). They are adopted lazily by WarpSplitFeedService the first
        # time it runs, so a deploy that never enables a feed leaves both the file
        # and this table exactly as they were.
        #
        # No index is created on purpose: warp_split_sources.slug is UNIQUE (SQLite
        # indexes it implicitly) and warp_split_prefixes has a composite PRIMARY KEY
        # on (origin, prefix), whose leftmost column already serves every
        # "rows for this origin" query. An extra index here would be dead weight.
        await self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS warp_split_sources (
              id                   INTEGER PRIMARY KEY AUTOINCREMENT,
              slug                 TEXT    NOT NULL UNIQUE,
              title                TEXT    NOT NULL,
              url                  TEXT    NOT NULL,
              kind                 TEXT    NOT NULL CHECK(kind IN ('cidr_text','google_json')),
              mode                 TEXT    NOT NULL DEFAULT 'add' CHECK(mode IN ('add','subtract')),
              scope_slug           TEXT,
              enabled              INTEGER NOT NULL DEFAULT 0,
              include_in_list      INTEGER NOT NULL DEFAULT 1,
              refresh_interval_sec INTEGER NOT NULL DEFAULT 21600,
              last_attempt_ts      INTEGER NOT NULL DEFAULT 0,
              last_success_ts      INTEGER NOT NULL DEFAULT 0,
              last_etag            TEXT,
              last_modified        TEXT,
              last_status          TEXT,
              prefix_count         INTEGER NOT NULL DEFAULT 0,
              last_error           TEXT,
              CHECK (mode = 'subtract' OR scope_slug IS NULL),
              CHECK (scope_slug IS NULL OR scope_slug <> slug)
            )
            """
        )
        await self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS warp_split_prefixes (
              origin   TEXT    NOT NULL,
              prefix   TEXT    NOT NULL,
              added_at INTEGER NOT NULL DEFAULT 0,
              PRIMARY KEY (origin, prefix)
            )
            """
        )
        await self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS warp_split_exclusions (
              prefix     TEXT PRIMARY KEY,
              created_at INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        seeds = (
            (
                "telegram-cidr",
                "Telegram",
                "https://core.telegram.org/resources/cidr.txt",
                "cidr_text",
                "add",
                None,
                1,
                1,
            ),
            (
                "google-goog",
                "Google (all announced ranges)",
                "https://www.gstatic.com/ipranges/goog.json",
                "google_json",
                "add",
                None,
                0,
                1,
            ),
            (
                "google-cloud",
                "Google Cloud (GCP customer ranges)",
                "https://www.gstatic.com/ipranges/cloud.json",
                "google_json",
                "subtract",
                "google-goog",
                0,
                0,
            ),
        )
        for seed in seeds:
            await self.conn.execute(
                """
                INSERT OR IGNORE INTO warp_split_sources
                  (slug, title, url, kind, mode, scope_slug, enabled, include_in_list)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                seed,
            )

    async def _migrate_v35(self) -> None:
        # Supervised unattended refresh for the split feeds: the state the review
        # and auto modes need to hold a change back instead of applying it.
        # Mirrors schema.sql; every statement is idempotent.
        #
        # Nothing is backfilled, and that is again the whole compatibility story.
        # An empty warp_split_baseline means "no state has been observed as
        # applied yet", which the service reads as "nothing to ratchet against"
        # and fills from the list file on its first run — so an upgrade neither
        # holds a change it has no evidence about nor applies one it has not
        # measured.
        await self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS warp_split_baseline (
              scope       TEXT PRIMARY KEY,
              addresses   INTEGER NOT NULL DEFAULT 0,
              prefixes    INTEGER NOT NULL DEFAULT 0,
              list_hash   TEXT,
              applied_ts  INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        await self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS warp_split_pending (
              id          INTEGER PRIMARY KEY CHECK (id = 1),
              ts          INTEGER NOT NULL DEFAULT 0,
              list_hash   TEXT    NOT NULL,
              list_text   TEXT    NOT NULL,
              reason      TEXT    NOT NULL DEFAULT '',
              deltas_json TEXT    NOT NULL DEFAULT '{}'
            )
            """
        )
        await self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS warp_split_runs (
              id           INTEGER PRIMARY KEY AUTOINCREMENT,
              ts           INTEGER NOT NULL DEFAULT 0,
              mode         TEXT    NOT NULL,
              decision     TEXT    NOT NULL,
              reason       TEXT    NOT NULL DEFAULT '',
              list_hash    TEXT    NOT NULL DEFAULT '',
              sources_json TEXT    NOT NULL DEFAULT '[]',
              metrics_json TEXT    NOT NULL DEFAULT '{}'
            )
            """
        )
        # Consecutive-failure counter, so "this feed has been dead for three runs"
        # can be told apart from "this feed failed three times since April".
        columns = await self._table_columns("warp_split_sources")
        if "fail_streak" not in columns:
            await self.conn.execute(
                "ALTER TABLE warp_split_sources ADD COLUMN fail_streak INTEGER NOT NULL DEFAULT 0"
            )

    async def _migrate_v36(self) -> None:
        # Allow 'hysteria2' as a trial_key_requests.key_type.
        #
        # The trial wizard draws a Hysteria2 button whenever the protocol is
        # enabled, and services/trial_access.py has always branched on
        # VpnKeyType.HYSTERIA2 to provision one — but the CHECK dating back to
        # _migrate_v13 still listed only ('xray','awg'), so the INSERT that records
        # the request died with IntegrityError before any of that ran. The button
        # was unusable for the whole life of the Hysteria2 integration.
        #
        # SQLite cannot ALTER a CHECK constraint, so the table is rebuilt. Unlike
        # the vpn_keys rebuild in _migrate_v29 this one runs with foreign-key
        # enforcement left ON: nothing in the schema REFERENCES trial_key_requests
        # (verified — its FKs all point outward, to users and vpn_keys), so
        # dropping it cascades into nothing, and keeping enforcement on means a row
        # that violates those outward FKs surfaces here instead of being copied
        # forward silently.
        await self._migrate_v36_trial_key_type_check()

    async def _migrate_v36_trial_key_type_check(self) -> None:
        table = await self.conn.execute_fetchone(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'trial_key_requests'"
        )
        if table is None:
            return
        if "hysteria2" in str(table["sql"] or ""):
            # CHECK already lists hysteria2 (fresh DB / re-run) — nothing to rebuild.
            return
        # Crash safety, as in _migrate_v29: the whole rebuild runs inside one
        # explicit BEGIN…COMMIT, because the leading CREATE TABLE would otherwise
        # autocommit under sqlite3's legacy isolation mode (an implicit transaction
        # only opens before the first DML) and a crash before the final rename
        # would strand trial_key_requests_new. The DROP … IF EXISTS makes a re-run
        # self-healing even for a database orphaned by an older build.
        await self.commit()
        raw = self._raw_conn()
        try:
            await raw.execute("BEGIN")
            await raw.execute("DROP TABLE IF EXISTS trial_key_requests_new")
            await raw.execute(
                """
                CREATE TABLE trial_key_requests_new (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  telegram_user_id INTEGER NOT NULL REFERENCES users(telegram_user_id) ON DELETE CASCADE,
                  key_type TEXT NOT NULL CHECK(key_type IN ('xray','awg','hysteria2')),
                  status TEXT NOT NULL CHECK(status IN ('pending','approved','rejected')),
                  key_id INTEGER REFERENCES vpn_keys(id) ON DELETE SET NULL,
                  requested_at TEXT NOT NULL,
                  decided_by INTEGER REFERENCES users(telegram_user_id) ON DELETE SET NULL,
                  decided_at TEXT
                )
                """
            )
            # Explicit column list (not SELECT *) so a future column-order
            # divergence between schema.sql and this rebuild cannot misalign data.
            await raw.execute(
                """
                INSERT INTO trial_key_requests_new (
                  id, telegram_user_id, key_type, status, key_id,
                  requested_at, decided_by, decided_at
                )
                SELECT
                  id, telegram_user_id, key_type, status, key_id,
                  requested_at, decided_by, decided_at
                FROM trial_key_requests
                """
            )
            await raw.execute("DROP TABLE trial_key_requests")
            await raw.execute("ALTER TABLE trial_key_requests_new RENAME TO trial_key_requests")
            # DROP TABLE took both indexes with it. indexes.sql re-creates them in
            # phase 3 of bootstrap, but they are restored here too so the table is
            # never left un-indexed mid-chain — in particular
            # idx_trial_requests_one_pending, which is the DB-level guard against a
            # double-granted trial.
            await raw.execute(
                "CREATE INDEX IF NOT EXISTS idx_trial_requests_user "
                "ON trial_key_requests(telegram_user_id, status)"
            )
            await raw.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_trial_requests_one_pending "
                "ON trial_key_requests(telegram_user_id) WHERE status = 'pending'"
            )
            await raw.commit()
        except Exception:
            await raw.rollback()
            raise

    async def _migrate_v37(self) -> None:
        # Relay mode + two kinds of all-in-one bundle. Two idempotent ADD COLUMNs,
        # both mirrored in schema.sql for fresh DBs:
        #
        #  1) vpn_keys.relay — NULL means a DIRECT key (every pre-v37 row), any
        #     other value names the L4 relay the key's link points at. Relay is an
        #     ATTRIBUTE of a key, not a new key_type or transport: the key rides
        #     the very same inbounds with the same email-label prefix, so
        #     hy2_auth, reconcile_email_labels and XRAY_MANAGED_LABEL_RE are
        #     untouched. Nullable with no CHECK (like transport/xhttp_profile);
        #     the ^[a-z0-9][a-z0-9-]{0,31}$ format is validated in code on write.
        #  2) key_bundles.kind — 'basic' | 'extended'. NOT NULL DEFAULT
        #     'extended', so every existing bundle keeps exactly the composition
        #     and the subscription rendering it had before. No CHECK (SQLite
        #     cannot add one without a table rebuild); _validate_enum_values
        #     guards the vocabulary at boot.
        vpn_cols = await self._table_columns("vpn_keys")
        if "relay" not in vpn_cols:
            await self.conn.execute("ALTER TABLE vpn_keys ADD COLUMN relay TEXT")
        bundle_cols = await self._table_columns("key_bundles")
        if "kind" not in bundle_cols:
            await self.conn.execute(
                "ALTER TABLE key_bundles ADD COLUMN kind TEXT NOT NULL DEFAULT 'extended'"
            )

    async def _migrate_v38(self) -> None:
        # Relays move from .env (RELAY_*) into the database, so the admin panel
        # can add, edit, switch off and delete them — several of them. Mirrors
        # schema.sql; idempotent. (schema.sql runs first and already creates the
        # table on every path; it is restated here so the chain alone describes
        # the schema, as _migrate_v35 does.)
        #
        # Nothing is backfilled from vpn_keys.relay: a migration cannot know a
        # relay's host or egress IPs. The one existing relay of a deployment was
        # seeded from the legacy RELAY_* variables at bot startup at the time (that
        # seed is gone since the relay model became one, v44; RELAY_* in .env now
        # only draw a warning). Until a relay row exists its keys are refused,
        # never pointed at the main host.
        #
        # vpn_keys.relay deliberately gets NO foreign key here: legacy rows with
        # status 'deleted' keep the name forever and a RESTRICT would make the
        # relay undeletable; the relay service guards integrity instead.
        await self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS relays (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              name TEXT NOT NULL UNIQUE,
              label TEXT NOT NULL UNIQUE DEFAULT 'relay',
              host TEXT NOT NULL,
              source_ips TEXT NOT NULL,
              enabled INTEGER NOT NULL DEFAULT 1,
              in_subscriptions INTEGER NOT NULL DEFAULT 1,
              note TEXT,
              created_at TEXT NOT NULL,
              updated_at TEXT NOT NULL,
              created_by INTEGER REFERENCES users(telegram_user_id) ON DELETE SET NULL,
              updated_by INTEGER REFERENCES users(telegram_user_id) ON DELETE SET NULL
            )
            """
        )

    async def _migrate_v39(self) -> None:
        # Hourly traffic buckets, so the dashboard can show the last 1/7/30/90/180/
        # 365 days and not only the lifetime totals. Mirrors schema.sql; the index
        # on hour_utc lives in indexes.sql (phase 3 of bootstrap). Idempotent.
        #
        # One row per (hour, key, protocol): hour_utc = unix_time // 3600, and the
        # poller adds to it exactly the delta it adds to vpn_key_traffic_stats, in
        # the same transaction (TrafficStatsRepository.upsert_success).
        #
        # key_id deliberately has NO foreign key to vpn_keys: hard-deleting a key
        # must not take its buckets with it, so the windows keep counting traffic
        # of deleted keys the way deleted_key_traffic_archive does for the
        # lifetime totals. Rows go away only through the 400-day retention.
        #
        # Nothing is backfilled. The only history there is — the lifetime totals
        # and the archive's deleted_at — says how much, not when: spreading it over
        # hours would invent the very numbers this table exists to report. The
        # windows start empty and fill from the first poll after the upgrade.
        await self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS traffic_hourly (
              hour_utc INTEGER NOT NULL,
              key_id INTEGER NOT NULL,
              protocol TEXT NOT NULL,
              downloaded_bytes INTEGER NOT NULL DEFAULT 0,
              uploaded_bytes INTEGER NOT NULL DEFAULT 0,
              PRIMARY KEY (hour_utc, key_id, protocol)
            )
            """
        )

    async def _migrate_v40(self) -> None:
        # Cascade removal of a protocol from the host ("uninstall"). Three
        # idempotent ADD COLUMNs on protocol_modules, mirrored in schema.sql for
        # fresh DBs (phase 1 creates the table with them; this phase adds them to an
        # existing one; nothing here is indexed, so indexes.sql is untouched).
        #
        # The columns are for the panel and the audit trail ONLY. The source of
        # truth is the marker /etc/vpn-bot/uninstalled/<name> the root helper
        # writes as its very last step; bot startup reconciles these columns
        # against it (services.protocol_uninstall). So nothing is backfilled: a
        # migration cannot know which protocol was removed from the host.
        cols = await self._table_columns("protocol_modules")
        if "uninstalled_at" not in cols:
            await self.conn.execute("ALTER TABLE protocol_modules ADD COLUMN uninstalled_at TEXT")
        if "uninstalled_by" not in cols:
            await self.conn.execute(
                "ALTER TABLE protocol_modules ADD COLUMN uninstalled_by INTEGER "
                "REFERENCES users(telegram_user_id) ON DELETE SET NULL"
            )
        if "uninstall_backup" not in cols:
            await self.conn.execute("ALTER TABLE protocol_modules ADD COLUMN uninstall_backup TEXT")

    async def _migrate_v41(self) -> None:
        # The first superadmin of a fresh install claims the bot with a one-time
        # deep link instead of being written into ADMIN_IDS by hand
        # (scripts/install.sh, services/superadmin_claim.py). Mirrors schema.sql;
        # idempotent. Nothing is backfilled: a superadmin from ADMIN_IDS is not a
        # claim, and this table only ever grows through a successful claim.
        await self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS claimed_superadmins (
              telegram_user_id INTEGER PRIMARY KEY CHECK (telegram_user_id > 0),
              claimed_at TEXT NOT NULL
            )
            """
        )

    async def _migrate_v42(self) -> None:
        # The setup wizard (services/wizard.py) and the TOTP second factor of the
        # superadmins (services/totp.py). Three new tables, mirrored in schema.sql;
        # their indexes — the wizard's one-active-run lock among them — live in
        # indexes.sql (phase 3). Idempotent; nothing is backfilled: there were no
        # wizard runs and no second factor before this version.
        await self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS totp_credentials (
              telegram_user_id INTEGER PRIMARY KEY REFERENCES users(telegram_user_id) ON DELETE CASCADE,
              secret_enc TEXT NOT NULL,
              enabled INTEGER NOT NULL DEFAULT 0 CHECK (enabled IN (0, 1)),
              created_at TEXT NOT NULL,
              enabled_at TEXT,
              last_used_step INTEGER NOT NULL DEFAULT 0,
              failed_attempts INTEGER NOT NULL DEFAULT 0,
              locked_until INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        await self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS totp_backup_codes (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              telegram_user_id INTEGER NOT NULL REFERENCES totp_credentials(telegram_user_id) ON DELETE CASCADE,
              salt_hex TEXT NOT NULL,
              hash_hex TEXT NOT NULL,
              created_at TEXT NOT NULL,
              used_at TEXT
            )
            """
        )
        await self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS wizard_runs (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              mode TEXT NOT NULL,
              state TEXT NOT NULL CHECK (state IN ('planned', 'running', 'verifying', 'succeeded', 'rolled_back', 'failed', 'cancelled')),
              phase TEXT NOT NULL DEFAULT 'plan' CHECK (phase IN ('plan', 'execute')),
              current_step TEXT NOT NULL DEFAULT '',
              params_json TEXT NOT NULL DEFAULT '{}',
              started_by INTEGER REFERENCES users(telegram_user_id) ON DELETE SET NULL,
              origin TEXT NOT NULL DEFAULT 'manual' CHECK (origin IN ('manual', 'scheduled')),
              chat_id INTEGER,
              message_id INTEGER,
              log_path TEXT NOT NULL DEFAULT '',
              summary TEXT NOT NULL DEFAULT '',
              plan_ready INTEGER NOT NULL DEFAULT 0 CHECK (plan_ready IN (0, 1)),
              active INTEGER CHECK (active IS NULL OR active = 1),
              created_at TEXT NOT NULL,
              updated_at TEXT NOT NULL,
              finished_at TEXT,
              reported_at TEXT
            )
            """
        )

    async def _migrate_v43(self) -> None:
        # Relays the bot manages over SSH (the relay installer's pairing). Two new
        # tables; the pairings' index lives in indexes.sql (phase 3). Idempotent;
        # nothing is backfilled. relay_agents lived only until v44, which folds it
        # into relays (_migrate_v44) — it is still created here so the chain alone
        # describes every intermediate schema.
        await self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS relay_agents (
              relay_id INTEGER PRIMARY KEY REFERENCES relays(id) ON DELETE CASCADE,
              ssh_host TEXT NOT NULL,
              ssh_port INTEGER NOT NULL CHECK (ssh_port BETWEEN 1 AND 65535),
              host_key TEXT NOT NULL,
              target_host TEXT NOT NULL,
              tcp_ports TEXT NOT NULL,
              udp_ports TEXT NOT NULL,
              agent_version TEXT NOT NULL DEFAULT '',
              paired_at TEXT NOT NULL,
              last_status_json TEXT,
              last_status_at TEXT
            )
            """
        )
        await self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS relay_pairings (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              name TEXT NOT NULL,
              token TEXT NOT NULL DEFAULT '',
              target_host TEXT NOT NULL,
              tcp_ports TEXT NOT NULL,
              udp_ports TEXT NOT NULL,
              state TEXT NOT NULL CHECK (state IN ('pending', 'completed', 'cancelled', 'expired')),
              expires_at INTEGER NOT NULL,
              created_by INTEGER REFERENCES users(telegram_user_id) ON DELETE SET NULL,
              created_at TEXT NOT NULL,
              relay_id INTEGER REFERENCES relays(id) ON DELETE SET NULL,
              completed_at TEXT
            )
            """
        )

    # The agent columns _migrate_v44 adds to relays, in schema.sql order, with the
    # relay_agents column each one is copied from.
    _V44_AGENT_COLUMNS: ClassVar[tuple[tuple[str, str, str], ...]] = (
        ("ssh_host", "TEXT", "ssh_host"),
        ("ssh_port", "INTEGER CHECK (ssh_port IS NULL OR ssh_port BETWEEN 1 AND 65535)", "ssh_port"),
        ("host_key", "TEXT", "host_key"),
        ("target_host", "TEXT", "target_host"),
        ("tcp_ports", "TEXT", "tcp_ports"),
        ("udp_ports", "TEXT", "udp_ports"),
        ("agent_version", "TEXT", "agent_version"),
        ("agent_paired_at", "TEXT", "paired_at"),
        ("agent_status_json", "TEXT", "last_status_json"),
        ("agent_status_at", "TEXT", "last_status_at"),
    )

    async def _migrate_v44(self) -> None:
        # ONE relay model. Until v43 a relay the bot manages over SSH was a row in
        # relays PLUS a row in relay_agents, and the two admin sections that read
        # them did not see each other: a relay set up by hand (the legacy RELAY_*
        # seed) could never get an agent, and pairing the same VPS made a second
        # relay. From v44 the agent is a property of the relay (services.relays):
        #
        #  1) relays gets the agent columns, all NULLable — «the relay has an
        #     agent» = ssh_host IS NOT NULL. Plain ADD COLUMNs, mirrored in
        #     schema.sql: nothing about an existing relay row changes (name, label,
        #     host, source_ips — what keys and links read — are not touched).
        #  2) every relay_agents row is copied onto its relay (relay_agents is 1:1
        #     with relays and cascades with it, so each row has its relay), then
        #     relay_agents is dropped.
        #  3) relay_pairings (temporary rows) gets kind ('new' | 'attach') and
        #     relay_host — the public host of a NEW relay. A pending pre-v44 code
        #     is a 'new' one with no relay_host; it still completes as before.
        #
        # Idempotent: each column is added only when missing, and step 2 runs only
        # while relay_agents exists (a re-run finds it gone). On a fresh database
        # schema.sql already created both tables with the new columns and
        # _migrate_v43 just created an empty relay_agents, which is dropped here.
        relay_cols = await self._table_columns("relays")
        for column, decl, _ in self._V44_AGENT_COLUMNS:
            if column not in relay_cols:
                await self.conn.execute(f"ALTER TABLE relays ADD COLUMN {column} {decl}")
        if await self._table_exists("relay_agents"):
            sources = ", ".join(source for _, _, source in self._V44_AGENT_COLUMNS)
            assignments = ", ".join(f"{column} = ?" for column, _, _ in self._V44_AGENT_COLUMNS)
            cursor = await self.conn.execute(f"SELECT relay_id, {sources} FROM relay_agents ORDER BY relay_id")
            for row in await cursor.fetchall():
                values = tuple(row[source] for _, _, source in self._V44_AGENT_COLUMNS)
                await self.conn.execute(
                    f"UPDATE relays SET {assignments} WHERE id = ?", (*values, int(row["relay_id"]))
                )
            await self.conn.execute("DROP TABLE relay_agents")
        pairing_cols = await self._table_columns("relay_pairings")
        if "kind" not in pairing_cols:
            await self.conn.execute(
                "ALTER TABLE relay_pairings ADD COLUMN kind TEXT NOT NULL DEFAULT 'new' "
                "CHECK (kind IN ('new', 'attach'))"
            )
        if "relay_host" not in pairing_cols:
            await self.conn.execute("ALTER TABLE relay_pairings ADD COLUMN relay_host TEXT")

    async def _migrate_v45(self) -> None:
        # Server visibility in BASIC subscriptions (docs/subscription.md). One
        # idempotent ADD COLUMN, mirrored in schema.sql:
        #
        #   relays.basic_visible — 0: the subscription endpoint does not serve this
        #   relay's children in a BASIC bundle (EXTENDED bundles are unaffected).
        #   NOT NULL DEFAULT 1, so every existing relay keeps being served exactly
        #   as before. A render-time filter only: no key, no Xray client and no
        #   bundle row changes when it flips, so the switch is instant and
        #   reversible. The main server's twin of this flag is the schema_meta key
        #   repositories.relays.MAIN_BASIC_VISIBLE_META_KEY (absent = visible), so
        #   it needs no column here.
        #
        # Deliberately NOT part of this migration: relays.in_subscriptions keeps
        # DEFAULT 1. A new relay is created with 0, but that value is written by
        # the code (RelayRepository.create / RelayService), not by the column
        # default: SQLite cannot change a column default without rebuilding the
        # table, and rebuilding relays inside bootstrap's transaction (where
        # PRAGMA foreign_keys cannot be switched off) would fire the ON DELETE
        # SET NULL of relay_pairings.relay_id on the DROP and orphan pending
        # attach codes. Every insert names the column explicitly, so the default
        # is never used.
        cols = await self._table_columns("relays")
        if "basic_visible" not in cols:
            await self.conn.execute("ALTER TABLE relays ADD COLUMN basic_visible INTEGER NOT NULL DEFAULT 1")

    async def _migrate_v46(self) -> None:
        # The fallback mode (its hub role: until v53, docs/failover.md). Both steps are
        # idempotent and additive, mirrored in schema.sql:
        #
        #  1) relays.role — 'edge' | 'hub'. NOT NULL DEFAULT 'edge', so every
        #     existing relay stays exactly what it was; nothing a key or a link
        #     reads changes. An ADD COLUMN, not a rebuild: rebuilding relays inside
        #     bootstrap's transaction would fire relay_pairings.relay_id's ON DELETE
        #     SET NULL (see _migrate_v45).
        #  2) failover_names — the DNS failover set (empty: the mode is off and has
        #     nothing to switch until an admin adds names in the panel).
        #
        # The mode itself, the main/hub addresses, the subscription's fallback-url
        # switch and the direct links' host are runtime settings in schema_meta
        # (repositories.failover), so they need no DDL.
        cols = await self._table_columns("relays")
        if "role" not in cols:
            await self.conn.execute(
                "ALTER TABLE relays ADD COLUMN role TEXT NOT NULL DEFAULT 'edge' CHECK (role IN ('edge', 'hub'))"
            )
        await self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS failover_names (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              name TEXT NOT NULL UNIQUE,
              applied TEXT CHECK (applied IS NULL OR applied IN ('normal', 'failover')),
              applied_ipv4 TEXT,
              applied_at TEXT,
              last_error TEXT,
              created_at TEXT NOT NULL,
              created_by INTEGER REFERENCES users(telegram_user_id) ON DELETE SET NULL
            )
            """
        )

    async def _migrate_v47(self) -> None:
        # Managing RU relays through the hub — docs/relay.md «Управление RU-relay
        # через hub». One idempotent ADD COLUMN, mirrored in schema.sql:
        #
        #   relays.via_hub — 1: the bot reaches this relay's agent through the hub
        #   (SSH to the hub with the jump key, -W on to the relay), always. NOT NULL
        #   DEFAULT 0, so every existing relay is still managed exactly as before
        #   (directly; through the hub only while the fallback mode is on — that
        #   rule needs no column). An ADD COLUMN, not a rebuild (see _migrate_v45).
        cols = await self._table_columns("relays")
        if "via_hub" not in cols:
            await self.conn.execute("ALTER TABLE relays ADD COLUMN via_hub INTEGER NOT NULL DEFAULT 0")

    async def _migrate_v48(self) -> None:
        # The DNS records the bot owns — docs/certificate.md «DNS-записи». Idempotent and
        # additive, mirrored in schema.sql:
        #
        #  1) dns_records — ONE list of the A records the bot keeps (services/dns.py).
        #  2) The backfill: the fallback hub's origin (relays.target_host of the relay
        #     with role 'hub') was the one record the bot already kept, but only
        #     implicitly. It becomes a row: purpose 'fallback_origin', adopted = 1 (the
        #     database never recorded whether the bot created it, so the bot will not
        #     delete it at Cloudflare), content unknown until the next read. INSERT OR
        #     IGNORE: a re-run, or a name already there, changes nothing.
        #
        # failover_names is NOT folded in: those names are the server's own domain —
        # the bot switches their address but never created them and never deletes them.
        await self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS dns_records (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              name TEXT NOT NULL,
              type TEXT NOT NULL DEFAULT 'A' CHECK (type IN ('A')),
              purpose TEXT NOT NULL CHECK (purpose IN ('fallback_origin', 'host')),
              content TEXT,
              zone_id TEXT,
              record_id TEXT,
              adopted INTEGER NOT NULL DEFAULT 0 CHECK (adopted IN (0, 1)),
              last_error TEXT,
              created_at TEXT NOT NULL,
              updated_at TEXT NOT NULL,
              created_by INTEGER REFERENCES users(telegram_user_id) ON DELETE SET NULL,
              UNIQUE (name, type)
            )
            """
        )
        if "role" in await self._table_columns("relays"):
            now = datetime.now(timezone.utc).isoformat(timespec="seconds")
            await self.conn.execute(
                "INSERT OR IGNORE INTO dns_records (name, type, purpose, adopted, created_at, updated_at) "
                "SELECT DISTINCT lower(target_host), 'A', 'fallback_origin', 1, ?, ? FROM relays "
                "WHERE role = 'hub' AND target_host IS NOT NULL AND trim(target_host) != '' "
                "AND target_host NOT GLOB '[0-9]*.[0-9]*.[0-9]*.[0-9]*' AND target_host GLOB '*.*'",
                (now, now),
            )

    async def _migrate_v49(self) -> None:
        # Subscription templates (docs/key-templates.md). Idempotent and additive,
        # mirrored in schema.sql:
        #
        #  1) bundle_templates — the admin's subscription templates. The two
        #     built-ins (slug 'basic' / 'extended') are today's compositions,
        #     seeded with their member lists; their names keep today's naming
        #     rule (a member's "name" is null). 'extended' is the default.
        #  2) key_bundles.template_id — the template a subscription was made
        #     from. NULL never survives this migration: every bundle points at the
        #     built-in of its kind, which is exactly what it serves today.
        #  3) vpn_keys.name_rand — the {rand} of a key's display name, drawn ONCE
        #     here (or when the key is created) and stored, so a name built from
        #     it never changes between two fetches of a subscription.
        await self.conn.execute(BUNDLE_TEMPLATES_DDL)
        now = BUILTIN_TEMPLATE_CREATED_AT
        for slug, members in V49_TEMPLATE_MEMBERS.items():
            await self.conn.execute(
                "INSERT OR IGNORE INTO bundle_templates "
                "(slug, name, description, builtin, is_default, visibility, kind, members, created_at, updated_at) "
                "VALUES (?, ?, '', 1, ?, 'approved', ?, ?, ?, ?)",
                (slug, slug, 1 if slug == "extended" else 0, slug, members, now, now),
            )
        if "template_id" not in await self._table_columns("key_bundles"):
            await self.conn.execute(
                "ALTER TABLE key_bundles ADD COLUMN template_id INTEGER REFERENCES bundle_templates(id) ON DELETE RESTRICT"
            )
        await self.conn.execute(
            "UPDATE key_bundles SET template_id = (SELECT t.id FROM bundle_templates t WHERE t.slug = key_bundles.kind) "
            "WHERE template_id IS NULL"
        )
        if "name_rand" not in await self._table_columns("vpn_keys"):
            await self.conn.execute("ALTER TABLE vpn_keys ADD COLUMN name_rand TEXT")
        await self.conn.execute("UPDATE vpn_keys SET name_rand = lower(hex(randomblob(6))) WHERE name_rand IS NULL")

    async def _migrate_v50(self) -> None:
        # Internal and external relays — docs/failover.md. Idempotent and additive,
        # mirrored in schema.sql:
        #
        #  1) relays.location — 'internal' (in Russia, clients connect to it) or
        #     'external' (abroad: another way to main); NULL — not known, the admin
        #     chooses on the roles' screen. Not relays.role ('edge' / 'hub'), which
        #     keeps saying who the failover names point at.
        #  2) What today's data says, set once (only where it is NULL): the hub is
        #     external; a relay reached through the hub, labelled with the Russian flag
        #     or named ru / ru1 / ru-2 … is internal. Anything else stays NULL: a wrong
        #     guess would make a relay abroad «the way in for Russia».
        #  3) relay_names — the DNS names the bot points at an internal relay and moves
        #     to another one when it dies (the proxies' name, a dead relay's own host).
        if "location" not in await self._table_columns("relays"):
            await self.conn.execute(
                "ALTER TABLE relays ADD COLUMN location TEXT CHECK (location IS NULL OR location IN ('internal', 'external'))"
            )
        await self.conn.execute("UPDATE relays SET location = 'external' WHERE location IS NULL AND role = 'hub'")
        await self.conn.execute(
            "UPDATE relays SET location = 'internal' WHERE location IS NULL AND role != 'hub' AND "
            "(via_hub = 1 OR instr(label, '\U0001F1F7\U0001F1FA') > 0 "
            "OR name = 'ru' OR name GLOB 'ru[0-9]*' OR name GLOB 'ru-[0-9]*')"
        )
        await self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS relay_names (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              name TEXT NOT NULL UNIQUE,
              kind TEXT NOT NULL CHECK (kind IN ('proxy', 'host')),
              home_relay_id INTEGER REFERENCES relays(id) ON DELETE SET NULL,
              relay_id INTEGER REFERENCES relays(id) ON DELETE SET NULL,
              ipv4 TEXT,
              applied_at TEXT,
              last_error TEXT,
              created_at TEXT NOT NULL,
              created_by INTEGER REFERENCES users(telegram_user_id) ON DELETE SET NULL
            )
            """
        )

    async def _migrate_v51(self) -> None:
        # Every subscription template can be changed and deleted — docs/key-templates.md.
        # Idempotent and additive, mirrored in schema.sql:
        #
        #  1) bundle_templates.description_en — the English description; `description`
        #     is the Russian one from here on. The text of the admin's own templates is
        #     shown to everybody today, so it becomes both. The two seeded templates'
        #     was never shown to a user: it stays Russian only.
        #  2) bundle_templates.builtin = 0 — nothing is locked any more and nothing reads
        #     the column. `slug` still says which two came from the factory: as long as
        #     such a template keeps the factory members, its subscriptions are ordered and
        #     named exactly as before (services/key_templates.BundleTemplate.factory).
        if "description_en" not in await self._table_columns("bundle_templates"):
            await self.conn.execute("ALTER TABLE bundle_templates ADD COLUMN description_en TEXT NOT NULL DEFAULT ''")
            await self.conn.execute("UPDATE bundle_templates SET description_en = description WHERE builtin = 0")
        await self.conn.execute("UPDATE bundle_templates SET builtin = 0 WHERE builtin != 0")

    async def _migrate_v52(self) -> None:
        # What is handed out through each server is one policy (docs/servers.md): the main
        # server (server_id 0) and every relay (its id) have a row in server_policies, and
        # server_hidden_templates says in which templates it is hidden. Takes the place of
        # relays.in_subscriptions, relays.basic_visible and schema_meta basic_visible_main.
        # What a subscription serves stays exactly as it was:
        #
        #  * a relay «в подписках» → 'on'; another one → 'off', but 'kept' while a
        #    subscription still has a working key of it: those are served today;
        #  * a server hidden «в базовых» → hidden in the templates whose subscriptions are
        #    basic. The filter went by the SUBSCRIPTION's style, so a template whose style
        #    was changed and not applied yet counts by the subscriptions it has; one that
        #    has both kinds — by its own style.
        await self.conn.execute(SERVER_POLICIES_DDL)
        await self.conn.execute(SERVER_HIDDEN_TEMPLATES_DDL)
        await self.conn.execute("INSERT OR IGNORE INTO server_policies (server_id) VALUES (0)")
        # Without a template of its own a subscription is one of its kind's seeded template.
        await self.conn.execute(
            "UPDATE key_bundles SET template_id = (SELECT t.id FROM bundle_templates t WHERE t.slug = key_bundles.kind) "
            "WHERE template_id IS NULL"
        )
        cols = await self._table_columns("relays")
        hidden = ["SELECT 0 AS server_id FROM schema_meta WHERE key = 'basic_visible_main' AND value = '0'"]
        if "in_subscriptions" in cols:
            await self.conn.execute(
                """
                INSERT OR IGNORE INTO server_policies (server_id, subs)
                SELECT r.id, CASE
                  WHEN r.in_subscriptions = 1 THEN 'on'
                  WHEN EXISTS (SELECT 1 FROM vpn_keys k WHERE k.relay = r.name AND k.bundle_id IS NOT NULL
                               AND k.status = 'active') THEN 'kept'
                  ELSE 'off' END
                FROM relays r
                """
            )
        if "basic_visible" in cols:
            hidden.append("SELECT id FROM relays WHERE basic_visible = 0")
        await self.conn.execute(
            f"""
            INSERT OR IGNORE INTO server_hidden_templates (server_id, template_id)
            SELECT s.server_id, t.id FROM ({" UNION ".join(hidden)}) s
            JOIN (
              SELECT t.id, t.kind,
                     (SELECT group_concat(DISTINCT b.kind) FROM key_bundles b
                      WHERE b.template_id = t.id AND b.status = 'active') AS served
              FROM bundle_templates t
            ) t ON CASE WHEN t.served IN ('basic', 'extended') THEN t.served ELSE t.kind END = 'basic'
            """
        )
        for column in ("in_subscriptions", "basic_visible"):
            if column in cols:
                await self.conn.execute(f"ALTER TABLE relays DROP COLUMN {column}")
        await self.conn.execute("DELETE FROM schema_meta WHERE key = 'basic_visible_main'")

    async def _migrate_v53(self) -> None:
        # No relay is «the hub» any more (docs/failover.md): a relay stands in Russia or
        # abroad, and the bot takes the first live external one as the spare. What the role
        # said moves to schema_meta; nothing is switched, no record and no relay is touched:
        #
        #  * failover_spare — the relay the DNS names point at now (the hub, while the mode is
        #    on or a name was left at it);
        #  * failover_origin — the name every relay will forward to: the hub's upstream;
        #  * failover_spare_ipv4 — {relay id: address} instead of the one failover_hub_ipv4;
        #  * relay_failover — the hub comes first in the order of the external relays; `dns`
        #    (the bot moves the names by itself) — where the automatic switch was on, and where
        #    the names are at the hub with the relays' own failover on: the way back to main
        #    is automatic then.
        if "role" not in await self._table_columns("relays"):
            return

        async def put(key: str, value: str) -> None:  # set_meta commits: not inside bootstrap
            await self.conn.execute("INSERT OR REPLACE INTO schema_meta (key, value) VALUES (?, ?)", (key, value))

        await self.conn.execute("UPDATE relays SET location = 'external' WHERE role = 'hub'")
        hubs = await self.conn.execute_fetchall("SELECT id, enabled, target_host FROM relays WHERE role = 'hub' ORDER BY id")
        enabled = [row for row in hubs if row["enabled"]]
        hub = enabled[0] if len(enabled) == 1 else hubs[0] if len(hubs) == 1 else None
        mode_on = await self.get_meta("failover_mode") == "on"
        try:
            stored = json.loads(await self.get_meta("relay_failover") or "null")
        except ValueError:
            stored = None
        settings = dict(stored) if isinstance(stored, dict) else {}
        before = dict(settings)
        if await self.get_meta("fallback_auto_switch") == "1" or (mode_on and settings.get("enabled") is True):
            settings["dns"] = True
        if hub is not None:
            left = await self.conn.execute_fetchone("SELECT 1 FROM failover_names WHERE applied = 'failover'")
            if mode_on or left is not None:
                await put("failover_spare", str(hub["id"]))
            origin = str(hub["target_host"] or "").strip().lower().rstrip(".")
            if "." in origin and not origin.replace(".", "").isdigit():
                await put("failover_origin", origin)
            address = (await self.get_meta("failover_hub_ipv4") or "").strip()
            if address:
                await put("failover_spare_ipv4", json.dumps({str(hub["id"]): address}))
            order = [i for i in settings.get("order") or [] if type(i) is int]
            others = await self.conn.execute_fetchall("SELECT id FROM relays WHERE location = 'external' ORDER BY id")
            if (order or [int(row["id"]) for row in others])[0] != hub["id"]:
                settings["order"] = [int(hub["id"]), *(i for i in order if i != hub["id"])]
        if settings != before:
            if not before and not settings.get("dns"):
                settings["back"] = 21600  # never set up: the default of a first switching on
            await put("relay_failover", json.dumps(settings, sort_keys=True, separators=(",", ":")))
        await self.conn.execute("DELETE FROM schema_meta WHERE key IN ('fallback_auto_switch', 'failover_hub_ipv4')")
        await self.conn.execute("ALTER TABLE relays DROP COLUMN role")

    async def _migrate_v54(self) -> None:
        # The routing rules a subscription carries (docs/routing.md). Idempotent and additive,
        # mirrored in schema.sql. Nothing is served until the admin switches the rules on
        # (schema_meta `routing`), so every subscription stays byte for byte as it was:
        #
        #  1) routing_profiles — the profiles, each the JSON of the client apps. One is
        #     seeded into an empty table.
        #  2) bundle_templates.routing_* — another profile, or none, for a template's subscriptions.
        #  3) key_bundles.routing_* — the person's own «no rules», and when a subscription lost them.
        await self.conn.execute(ROUTING_PROFILES_DDL)
        if await self.conn.execute_fetchone("SELECT 1 FROM routing_profiles LIMIT 1") is None:
            await self.conn.execute(
                "INSERT INTO routing_profiles (name, data, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (json.loads(ROUTING_STARTER)["Name"], ROUTING_STARTER, BUILTIN_TEMPLATE_CREATED_AT, BUILTIN_TEMPLATE_CREATED_AT),
            )
        for table, columns in (
            ("bundle_templates", (("routing_none", "INTEGER NOT NULL DEFAULT 0 CHECK (routing_none IN (0, 1))"),
                                  ("routing_profile_id", "INTEGER REFERENCES routing_profiles(id) ON DELETE SET NULL"),
                                  ("routing_stopped_at", "INTEGER NOT NULL DEFAULT 0"))),
            ("key_bundles", (("routing_none", "INTEGER NOT NULL DEFAULT 0 CHECK (routing_none IN (0, 1))"),
                             ("routing_stopped_at", "INTEGER NOT NULL DEFAULT 0"))),
        ):
            present = await self._table_columns(table)
            for name, definition in columns:
                if name not in present:
                    await self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")

    async def _migrate_v55(self) -> None:
        # A route for all the servers, and the order of a template (docs/key-templates.md). Idempotent and
        # additive, mirrored in schema.sql. Every subscription stays byte for byte as it was:
        #
        #  1) bundle_templates.key_order — 'server' for every template there is: the order
        #     they have had. 'protocol' is the admin's to choose.
        #  2) A template whose members are exactly the list v49 seeds, every name by the style,
        #     gets the short one of today: "direct" + "relays" member by member are the keys of
        #     "all", in the same order whatever the relays are (tests/test_template_servers.py).
        #     The seeded ones must follow: an untouched one is known by its members
        #     (services/key_templates.BundleTemplate.factory). updated_at stays: nobody edited it.
        if "key_order" not in await self._table_columns("bundle_templates"):
            await self.conn.execute(
                "ALTER TABLE bundle_templates ADD COLUMN key_order TEXT NOT NULL DEFAULT 'server' "
                "CHECK (key_order IN ('server', 'protocol'))"
            )

        def plain(raw: str) -> list[tuple[object, object, object]] | None:
            try:
                data = json.loads(raw)
            except ValueError:
                return None
            if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
                return None  # damaged: the bot says so when it is opened
            return [(item.get("member"), item.get("route", "direct"), item.get("name")) for item in data]

        lists = [(plain(old), BUILTIN_TEMPLATE_MEMBERS[kind]) for kind, old in V49_TEMPLATE_MEMBERS.items()]
        cursor = await self.conn.execute("SELECT id, members FROM bundle_templates ORDER BY id")
        for row in await cursor.fetchall():
            members = plain(str(row["members"]))
            for old, new in lists:
                if members == old:
                    await self.conn.execute("UPDATE bundle_templates SET members = ? WHERE id = ?", (new, row["id"]))

    async def _migrate_v56(self) -> None:
        # The admin's own key types (docs/key-types.md). Idempotent and additive, mirrored in
        # schema.sql. There are none yet and no key names one, so every link stays byte for byte
        # as it was:
        #
        #  1) key_types — the types; a deleted one keeps its row, so its code is never reused.
        #  2) vpn_keys.own_type — the code of the type a key was issued with, NULL: a factory one.
        await self.conn.execute(KEY_TYPES_DDL)
        if "own_type" not in await self._table_columns("vpn_keys"):
            await self.conn.execute("ALTER TABLE vpn_keys ADD COLUMN own_type TEXT")

    async def _migrate_v57(self) -> None:
        # The reversible stop of an access and the limits of a person (docs/access-limits.md).
        # Nobody is paused and nobody has a limit after it: every link and every access stays as it was.
        #
        #  1) 'suspended' in the CHECK of vpn_keys and proxy_accesses, with the columns that go with
        #     it: a rebuild of both, everything else copied as it is.
        #  2) key_bundles.paused_at/paused_until, the pause of a whole subscription.
        #  3) user_limits, empty.
        #  4) traffic_hourly.owner_user_id, filled from the keys there are and, for deleted ones, from
        #     deleted_key_traffic_archive.
        #  5) The two UNIQUE partial indexes that list the statuses holding an address or the only
        #     access of its type: dropped here, created by indexes.sql with 'suspended' in the list.
        #     On a fresh database the chain above has just created the older ones, so this step is not
        #     part of the rebuild.
        await self._rebuild_table("vpn_keys", VPN_KEYS_V57_DDL, unless="'suspended'")
        await self._rebuild_table("proxy_accesses", PROXY_ACCESSES_V57_DDL, unless="'suspended'")
        present = await self._table_columns("key_bundles")
        for column in ("paused_at", "paused_until"):
            if column not in present:
                await self.conn.execute(f"ALTER TABLE key_bundles ADD COLUMN {column} TEXT")
        await self.conn.execute(USER_LIMITS_DDL)
        if "owner_user_id" not in await self._table_columns("traffic_hourly"):
            await self.conn.execute("ALTER TABLE traffic_hourly ADD COLUMN owner_user_id INTEGER")
        # The archive has no index on key_id, and there is an hour row per key and hour of 400 days.
        await self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_v57_archive_key ON deleted_key_traffic_archive(key_id, owner_user_id)"
        )
        await self.conn.execute(
            """
            UPDATE traffic_hourly
            SET owner_user_id = COALESCE(
              (SELECT k.owner_user_id FROM vpn_keys k WHERE k.id = traffic_hourly.key_id),
              (SELECT a.owner_user_id FROM deleted_key_traffic_archive a WHERE a.key_id = traffic_hourly.key_id LIMIT 1)
            )
            WHERE owner_user_id IS NULL
            """
        )
        await self.conn.execute("DROP INDEX IF EXISTS idx_v57_archive_key")
        await self.conn.execute("DROP INDEX IF EXISTS idx_vpn_keys_client_ip_reserved")
        await self.conn.execute("DROP INDEX IF EXISTS idx_proxy_accesses_one_live_per_user_type")

    async def _migrate_v58(self) -> None:
        # The texts the owner says to the users (docs/user-texts.md). Idempotent and additive, mirrored in
        # schema.sql:
        #
        #  1) user_texts — the owner's text of a slot in a language; text NULL: the placeholder of the
        #     catalogue is shown, previous: what one button brings back.
        #  2) user_text_flags — the slots that are not shown at all.
        #
        # Up to here these texts were strings of the catalogues, where only neutral placeholders stay. A bot
        # that has users keeps every word it said to them: all of them are written here, also those whose
        # placeholder is the same today, so that a later change of a placeholder never changes the owner's
        # words. A new bot (nobody in `users` yet) gets none.
        from db.legacy_user_texts import LEGACY_USER_TEXTS  # only ever needed once in the life of a database

        await self.conn.execute(USER_TEXTS_DDL)
        await self.conn.execute(USER_TEXT_FLAGS_DDL)
        if await self.conn.execute_fetchone("SELECT 1 FROM users LIMIT 1") is None:
            return
        for slot, texts in LEGACY_USER_TEXTS.items():
            for language, text in texts.items():
                await self.conn.execute(
                    "INSERT OR IGNORE INTO user_texts (slot, language, text, updated_at) VALUES (?, ?, ?, ?)",
                    (slot, language, text, BUILTIN_TEMPLATE_CREATED_AT),
                )

    async def _migrate_v59(self) -> None:
        # «⚡️ Авто» of a subscription template (docs/subscription.md). Idempotent and additive, mirrored in
        # schema.sql. Off for every template there is: every subscription stays byte for byte as it was.
        if "auto" not in await self._table_columns("bundle_templates"):
            await self.conn.execute(
                "ALTER TABLE bundle_templates ADD COLUMN auto INTEGER NOT NULL DEFAULT 0 CHECK (auto IN (0, 1))"
            )

    async def _rebuild_table(self, table: str, ddl: str, *, unless: str) -> None:
        """Replace *table* by the one *ddl* describes, with every row, value and id it has and with its
        AUTOINCREMENT counter: the only way to change a CHECK. A table whose DDL already holds *unless*
        is left alone (a fresh database, a second run).

        The same way as _migrate_v29_vpn_keys_key_type_check, which explains it: on the raw connection,
        in one transaction of its own, with foreign keys OFF around it, so that dropping the old table
        does not take the rows that refer to it along. The indexes go with the old table; indexes.sql
        creates them at the end of the same bootstrap, and of every later one.
        """
        existing = await self.conn.execute_fetchone(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
        )
        if existing is None or unless in str(existing["sql"] or ""):
            return
        await self.commit()
        raw = self._raw_conn()
        await raw.execute("PRAGMA foreign_keys = OFF")
        try:
            await raw.execute("BEGIN")
            await raw.execute(f"DROP TABLE IF EXISTS {table}_new")
            await raw.execute(ddl.format(name=f"{table}_new"))
            columns = [str(row["name"]) for row in await raw.execute_fetchall(f"PRAGMA table_info({table})")]
            known = {str(row["name"]) for row in await raw.execute_fetchall(f"PRAGMA table_info({table}_new)")}
            unknown = [name for name in columns if name not in known]
            if unknown:
                raise RuntimeError(f"SQLite: {table} has columns this version does not know: {', '.join(unknown)}")
            names = ", ".join(columns)
            await raw.execute(f"INSERT INTO {table}_new ({names}) SELECT {names} FROM {table}")
            # The counter is not MAX(id): the numbers of deleted keys and of the subscriptions
            # (repositories.vpn_keys.reserve_key_number) are above it and must not be given out again.
            counter = await raw.execute_fetchall("SELECT seq FROM sqlite_sequence WHERE name = ?", (table,))
            await raw.execute(f"DROP TABLE {table}")
            await raw.execute(f"ALTER TABLE {table}_new RENAME TO {table}")
            for row in counter:
                await raw.execute("DELETE FROM sqlite_sequence WHERE name = ?", (table,))
                await raw.execute("INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)", (table, row["seq"]))
            await raw.commit()
        except Exception:
            await raw.rollback()
            raise
        finally:
            await raw.execute("PRAGMA foreign_keys = ON")

    async def _table_exists(self, table_name: str) -> bool:
        row = await self.conn.execute_fetchone(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table_name,)
        )
        return row is not None

    async def _ensure_spider_x_backfill(self) -> None:
        # Idempotent per-key spiderX backfill, run on EVERY bootstrap (not gated by
        # schema version) so enabling XRAY_SPIDER_X_POOL at any later restart fills
        # the keys that predate it — the one-shot v31 migration alone could not do
        # that. Runs inside bootstrap()'s transaction (committed by bootstrap), so a
        # failure rolls back with everything else; no separate rollback is needed.
        #
        # Fills only xray rows whose spider_x IS NULL, each with a value picked
        # deterministically from the pool by hashing the key UUID (reproducible,
        # never random). An empty/unset pool is a no-op (spx stays disabled for
        # everyone). Because only NULL rows are touched, a re-run never overwrites
        # an already assigned value, and the value never drifts across restarts.
        vpn_cols = await self._table_columns("vpn_keys")
        if "spider_x" not in vpn_cols:
            # Column not present yet (e.g. helper invoked before migrations in a
            # test); the v31 migration adds it, so there is nothing to fill.
            return
        # Defensive: settings already rejects any pool entry not starting with '/',
        # but the env fallback (spider_x_pool=None) reads the raw variable, so filter
        # here too so a malformed value can never reach a stored link.
        raw_pool = (
            self._spider_x_pool
            if self._spider_x_pool is not None
            else parse_spider_x_pool(os.getenv("XRAY_SPIDER_X_POOL"))
        )
        pool = tuple(p for p in raw_pool if p.startswith("/"))
        if not pool:
            return
        cursor = await self.conn.execute(
            "SELECT id, uuid, payload_json FROM vpn_keys "
            "WHERE key_type = 'xray' AND spider_x IS NULL"
        )
        rows = await cursor.fetchall()
        for row in rows:
            uuid_value = str(row["uuid"] or self._v28_load_json(row["payload_json"]).get("uuid") or "").strip()
            if not uuid_value:
                continue
            value = pick_spider_x(uuid_value, pool)
            if value is None:
                continue
            await self.conn.execute(
                "UPDATE vpn_keys SET spider_x = ? WHERE id = ?",
                (value, int(row["id"])),
            )

    async def _relabel_xray_emails_v28(self) -> None:
        cursor = await self.conn.execute(
            "SELECT id, email_label, transport, payload_json, public_payload_json "
            "FROM vpn_keys WHERE key_type = 'xray'"
        )
        rows = await cursor.fetchall()
        for row in rows:
            old_email = row["email_label"]
            # Idempotency: a label already on the new scheme is left as-is so a
            # re-run never double-prefixes and never regenerates a fresh suffix.
            if old_email and str(old_email).startswith(_V28_NEW_PREFIXES):
                continue
            transport = str(row["transport"] or "tcp").strip().lower()
            prefix = "xray_http_base" if transport == "http" else "xray_tcp"
            new_email = f"{prefix}_{self._v28_suffix_for(old_email)}"
            payload = self._v28_load_json(row["payload_json"])
            public_payload = self._v28_load_json(row["public_payload_json"])
            payload["email_label"] = new_email
            public_payload["email_label"] = new_email
            if old_email:
                display_name = public_payload.get("display_name")
                if isinstance(display_name, str):
                    public_payload["display_name"] = display_name.replace(f"#{old_email}", f"#{new_email}")
                link = public_payload.get("link")
                if isinstance(link, str) and "#" in link:
                    # The label is ASCII (alnum + '_'), so the link fragment is the
                    # bare label; rebuild it. The link itself is re-rendered on the
                    # next config view, this just keeps the stored copy consistent.
                    public_payload["link"] = f"{link.rsplit('#', 1)[0]}#{new_email}"
            await self.conn.execute(
                "UPDATE vpn_keys SET email_label = ?, payload_json = ?, public_payload_json = ? WHERE id = ?",
                (
                    new_email,
                    json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                    json.dumps(public_payload, ensure_ascii=False, separators=(",", ":")),
                    int(row["id"]),
                ),
            )

    @staticmethod
    def _v28_suffix_for(email: object) -> str:
        """Reuse an existing 5-char suffix if it matches the alphabet; else fresh."""
        if email:
            text = str(email)
            candidate = text[5:] if text.startswith("xray_") else text.rsplit("_", 1)[-1]
            if _V28_SUFFIX_RE.fullmatch(candidate):
                return candidate
        return "".join(secrets.choice(_V28_ALPHABET) for _ in range(5))

    @staticmethod
    def _v28_load_json(value: object) -> dict[str, Any]:
        if not isinstance(value, (str, bytes, bytearray)):
            return {}
        try:
            data = json.loads(value)
        except (TypeError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    async def _create_performance_indexes(self) -> None:
        await self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_users_active_role "
            "ON users(role) WHERE blocked_at IS NULL"
        )
        await self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_vpn_keys_short_id "
            "ON vpn_keys(json_extract(payload_json, '$.short_id')) "
            "WHERE key_type = 'xray' AND json_valid(payload_json) AND json_extract(payload_json, '$.short_id') IS NOT NULL"
        )

    async def _normalize_user_roles(self) -> None:
        legacy_map = {
            "superadmin": "SUPERADMIN",
            "super_admin": "SUPERADMIN",
            "approved": "APPROVED_USER",
            "approved_user": "APPROVED_USER",
            "pending": "PENDING_USER",
            "pending_user": "PENDING_USER",
            "blocked": "BLOCKED_USER",
            "blocked_user": "BLOCKED_USER",
            "banned": "BLOCKED_USER",
            "ban": "BLOCKED_USER",
            "revoked": "BLOCKED_USER",
        }
        for legacy, canonical in legacy_map.items():
            await self.conn.execute(
                "UPDATE users SET role = ? WHERE role = ?",
                (canonical, legacy),
            )

    async def _validate_proxy_live_duplicates(self) -> None:
        cursor = await self.conn.execute(
            """
            SELECT owner_user_id, access_type, COUNT(*) AS cnt
            FROM proxy_accesses
            WHERE status IN ('pending_apply','active','pending_revoke')
            GROUP BY owner_user_id, access_type
            HAVING COUNT(*) > 1
            LIMIT 1
            """
        )
        row = await cursor.fetchone()
        if row is not None:
            raise RuntimeError(
                "Найдены дубли live proxy_accesses перед созданием unique index: "
                f"owner_user_id={row['owner_user_id']} access_type={row['access_type']} count={row['cnt']}. "
                "Остановите запуск, сделайте backup SQLite DB и вручную разберите конфликт перед миграцией."
            )

    async def commit(self) -> None:
        # A commit()/rollback() issued by a task that owns neither an explicit
        # transaction nor the implicit-write slot is an intentional safe no-op
        # (it waits for any in-flight transaction to finish, then commits the
        # autocommit-empty connection). This lets repository helpers call
        # commit() unconditionally without corrupting another task's transaction.
        current_task = asyncio.current_task()
        if self._transaction_owner is current_task and self._transaction_depth > 0:
            return
        if self._implicit_write_owner is current_task:
            try:
                await self._raw_conn().commit()
            finally:
                self._clear_implicit_write_owner()
            return
        if self._transaction_lock.locked():
            await self._wait_for_connection_turn()
        await self._raw_conn().commit()

    async def rollback(self) -> None:
        current_task = asyncio.current_task()
        if self._transaction_owner is current_task and self._transaction_depth > 0:
            return
        if self._implicit_write_owner is current_task:
            try:
                await self._raw_conn().rollback()
            finally:
                self._clear_implicit_write_owner()
            return
        if self._transaction_lock.locked():
            await self._wait_for_connection_turn()
        await self._raw_conn().rollback()

    @asynccontextmanager
    async def transaction(self, immediate: bool = True) -> AsyncIterator["_ConnectionProxy"]:
        # Nested transactions are intentionally FLATTENED (join semantics), NOT
        # implemented with SAVEPOINTs: a nested `transaction()` in the same task
        # joins the outer transaction, and only the outermost commits/rolls back.
        # This makes repository writes (whose internal `commit()` is a no-op while
        # an explicit transaction is open) composable into one atomic unit — see
        # test_approve_rolls_back_request_if_role_update_fails. A consequence is
        # that an exception caught *inside* an inner block is NOT independently
        # rolled back; callers needing partial rollback must use explicit SAVEPOINTs.
        current_task = asyncio.current_task()
        if current_task is None:
            raise RuntimeError("Database transaction requires an asyncio task")

        outermost = self._transaction_owner is not current_task
        context_token = None
        if outermost:
            if self._implicit_write_owner is current_task:
                raise RuntimeError("Нельзя открыть явную транзакцию после записи без commit/rollback")
            await self._transaction_lock.acquire()
            try:
                self._transaction_owner = current_task
                self._transaction_depth = 0
                await self._raw_conn().execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
                context_token = _ACTIVE_TRANSACTION_DB.set(self)
            except BaseException:
                # BaseException, not Exception: a task cancelled while BEGIN was in
                # flight must still give the lock back, or every later read and
                # write of the process waits on it forever. aiosqlite runs the queued
                # BEGIN on its worker thread regardless of the cancellation, so a
                # rollback is queued behind it before the next task gets the
                # connection (a no-op when BEGIN itself failed).
                try:
                    await self._raw_conn().rollback()
                except BaseException:
                    logger.warning("Не удалось откатить SQLite-транзакцию после сбоя BEGIN", exc_info=True)
                finally:
                    self._transaction_owner = None
                    self._transaction_depth = 0
                    self._transaction_lock.release()
                raise
        self._transaction_depth += 1
        try:
            yield self.conn
        except BaseException:
            # BaseException, not Exception: asyncio.CancelledError (a task cancelled
            # inside the block) must roll back and release the lock as well.
            self._transaction_depth -= 1
            if outermost:
                try:
                    await self._raw_conn().rollback()
                finally:
                    if context_token is not None:
                        _ACTIVE_TRANSACTION_DB.reset(context_token)
                    self._transaction_owner = None
                    self._transaction_lock.release()
            raise
        else:
            self._transaction_depth -= 1
            if outermost:
                try:
                    await self._raw_conn().commit()
                finally:
                    if context_token is not None:
                        _ACTIVE_TRANSACTION_DB.reset(context_token)
                    self._transaction_owner = None
                    self._transaction_lock.release()

    async def _before_connection_execute(self, sql: str, *, write: bool | None = None) -> bool:
        current_task = asyncio.current_task()
        if current_task is None:
            raise RuntimeError("Database operation requires an asyncio task")
        is_write = _is_write_statement(sql) if write is None else write
        if self._transaction_owner is current_task:
            return False
        # Intentional, covered by test_connection_proxy_select_during_active_transaction_does_not_wait:
        # a task that INHERITED the active-transaction ContextVar (i.e. an asyncio
        # child task spawned within the owner's `async with transaction()` scope)
        # is treated as part of that transaction. Its reads proceed immediately
        # (read-your-writes) instead of waiting on the lock — this also prevents a
        # parent→child read deadlock when the owner awaits such a child before
        # committing. Independent reader tasks (which did NOT inherit the context)
        # fall through to the lock wait below, so they never see uncommitted data.
        if _ACTIVE_TRANSACTION_DB.get() is self and not is_write:
            return False
        if self._implicit_write_owner is current_task:
            if is_write:
                self._implicit_write_depth += 1
                return True
            return False

        if is_write:
            await self._transaction_lock.acquire()
            self._implicit_write_owner = current_task
            self._implicit_write_depth = 1
            # Only this task's commit()/rollback() releases the slot. If it ends
            # without either — cancelled between its write and its commit, say —
            # the callback rolls the write back instead of leaving the lock held.
            current_task.add_done_callback(self._on_implicit_write_owner_done)
            return True

        if self._transaction_lock.locked():
            await self._wait_for_connection_turn()
        return False

    async def _wait_for_connection_turn(self) -> None:
        await self._transaction_lock.acquire()
        self._transaction_lock.release()

    async def _rollback_implicit_write_owner(self) -> None:
        try:
            await self._raw_conn().rollback()
        except Exception:
            logger.warning("Не удалось откатить неявную SQLite-транзакцию после ошибки", exc_info=True)
        finally:
            self._clear_implicit_write_owner()

    def _clear_implicit_write_owner(self) -> None:
        owner = self._implicit_write_owner
        if owner is not None:
            owner.remove_done_callback(self._on_implicit_write_owner_done)
            self._implicit_write_owner = None
            self._implicit_write_depth = 0
            if self._transaction_lock.locked():
                self._transaction_lock.release()

    def _on_implicit_write_owner_done(self, task: asyncio.Task[Any]) -> None:
        """Roll back an implicit write whose task ended without commit()/rollback().

        Nothing else can ever release that slot: commit()/rollback() only release it
        for the owning task, and every other reader/writer waits on the lock. Left
        alone, one task cancelled between its write and its commit would freeze
        every later query of the process.
        """
        if self._implicit_write_owner is not task:
            return
        logger.warning(
            "SQLite: задача %r завершилась с незакоммиченной записью — откатываю её и освобождаю соединение",
            task.get_name(),
        )
        rollback = task.get_loop().create_task(self._rollback_orphaned_implicit_write(task))
        self._orphan_rollbacks.add(rollback)
        rollback.add_done_callback(self._orphan_rollbacks.discard)

    async def _rollback_orphaned_implicit_write(self, task: asyncio.Task[Any]) -> None:
        if self._implicit_write_owner is task:
            await self._rollback_implicit_write_owner()

    def _chmod_private_dir(self, path: Path) -> None:
        if os.name != "posix":
            return
        try:
            path.chmod(0o700)
        except OSError:
            logger.warning("Не удалось выставить права 700 на директорию %s", path, exc_info=True)

    def _precreate_private_file(self, path: Path) -> None:
        if os.name != "posix":
            return
        try:
            # O_EXCL | O_NOFOLLOW: create a NEW regular file or nothing — never the
            # target of a symlink that appeared at this path. Runs before SQLite
            # opens the file, so this open()/close() cannot cost SQLite its locks.
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            os.close(fd)
        except FileExistsError:
            logger.debug("Файл SQLite %s уже существует — предсоздание пропущено", path)
        except OSError:
            logger.warning("Не удалось предсоздать файл SQLite с правами 600 %s", path, exc_info=True)

    def _chmod_private_file(self, path: Path) -> None:
        if os.name != "posix":
            return
        if path.is_symlink():
            # The data dir belongs to the reader user: chmod through a link planted
            # there would change an arbitrary file (as root in the root model).
            logger.warning("Файл SQLite %s — символическая ссылка: права 600 не выставляю", path)
            return
        try:
            # follow_symlinks=False closes the window between the check above and the
            # chmod. It is fchmodat(AT_SYMLINK_NOFOLLOW), done through an O_PATH
            # descriptor: unlike an open()/close() of a file SQLite holds open — which
            # would drop every POSIX lock this process has on it — closing an O_PATH
            # descriptor leaves those locks alone.
            os.chmod(path, 0o600, follow_symlinks=False)
        except NotImplementedError:
            logger.warning("Файл SQLite %s — символическая ссылка: права 600 не выставляю", path)
        except OSError:
            logger.warning("Не удалось выставить права 600 на файл SQLite %s", path, exc_info=True)

    def _sqlite_paths(self) -> tuple[Path, Path, Path]:
        """The database file and its two WAL-mode sidecars."""
        return (
            self.path,
            self.path.with_name(self.path.name + "-wal"),
            self.path.with_name(self.path.name + "-shm"),
        )

    def _chmod_sqlite_files(self) -> None:
        if os.name != "posix":
            return
        for path in self._sqlite_paths():
            if path.exists() or path.is_symlink():
                self._chmod_private_file(path)


class _ConnectionProxy:
    _GATED_METHODS: ClassVar[set[str]] = {
        "execute",
        "executemany",
        "executescript",
        "execute_insert",
        "execute_fetchall",
        "execute_fetchone",
        "commit",
        "rollback",
    }

    def __init__(self, db: Database) -> None:
        self._db = db

    # Every handler below catches BaseException, not Exception: a task cancelled
    # while its write is in flight must roll it back and free the implicit-write
    # slot too (Database._on_implicit_write_owner_done covers a cancellation that
    # lands between two statements).
    async def execute(self, sql: str, parameters: Any = None, /) -> aiosqlite.Cursor:
        implicit_write = await self._db._before_connection_execute(sql)
        try:
            if parameters is None:
                return await self._db._raw_conn().execute(sql)
            return await self._db._raw_conn().execute(sql, parameters)
        except BaseException:
            if implicit_write:
                await self._db._rollback_implicit_write_owner()
            raise

    async def executemany(self, sql: str, parameters: Any, /) -> aiosqlite.Cursor:
        implicit_write = await self._db._before_connection_execute(sql)
        try:
            return await self._db._raw_conn().executemany(sql, parameters)
        except BaseException:
            if implicit_write:
                await self._db._rollback_implicit_write_owner()
            raise

    async def executescript(self, sql_script: str) -> aiosqlite.Cursor:
        implicit_write = await self._db._before_connection_execute(sql_script, write=True)
        try:
            return await self._db._raw_conn().executescript(sql_script)
        except BaseException:
            if implicit_write:
                await self._db._rollback_implicit_write_owner()
            raise

    async def execute_insert(self, sql: str, parameters: Any = None, /) -> aiosqlite.Row | None:
        implicit_write = await self._db._before_connection_execute(sql, write=True)
        try:
            if parameters is None:
                return await self._db._raw_conn().execute_insert(sql)
            return await self._db._raw_conn().execute_insert(sql, parameters)
        except BaseException:
            if implicit_write:
                await self._db._rollback_implicit_write_owner()
            raise

    async def execute_fetchall(self, sql: str, parameters: Any = None, /) -> list[aiosqlite.Row]:
        cursor = await self.execute(sql) if parameters is None else await self.execute(sql, parameters)
        try:
            return await cursor.fetchall()  # type: ignore[return-value]
        except BaseException:
            if self._db._implicit_write_owner is asyncio.current_task():
                await self._db._rollback_implicit_write_owner()
            raise

    async def execute_fetchone(self, sql: str, parameters: Any = None, /) -> aiosqlite.Row | None:
        cursor = await self.execute(sql) if parameters is None else await self.execute(sql, parameters)
        try:
            return await cursor.fetchone()
        except BaseException:
            if self._db._implicit_write_owner is asyncio.current_task():
                await self._db._rollback_implicit_write_owner()
            raise

    async def commit(self) -> None:
        await self._db.commit()

    async def rollback(self) -> None:
        await self._db.rollback()

    def __getattr__(self, name: str) -> Any:
        if name in self._GATED_METHODS:
            raise AttributeError(f"Database connection method {name!r} is gated by Database.conn proxy")
        return getattr(self._db._raw_conn(), name)


def _is_write_statement(sql: str) -> bool:
    stripped = _strip_leading_sql_noise(sql)
    if not stripped:
        return False
    first = stripped.split(None, 1)[0].rstrip(";").upper()
    if first in {"SELECT", "EXPLAIN"}:
        return False
    if first == "PRAGMA":
        return _pragma_mutates(stripped)
    if first == "WITH":
        return _cte_is_write(stripped)
    if first in {
        "INSERT",
        "UPDATE",
        "DELETE",
        "REPLACE",
        "CREATE",
        "DROP",
        "ALTER",
        "VACUUM",
        "REINDEX",
        "ANALYZE",
        "ATTACH",
        "DETACH",
        "BEGIN",
        "COMMIT",
        "ROLLBACK",
    }:
        return True
    return True


def _strip_leading_sql_noise(sql: str) -> str:
    stripped = sql.lstrip()
    while True:
        if stripped.startswith("--"):
            newline = stripped.find("\n")
            if newline == -1:
                return ""
            stripped = stripped[newline + 1 :].lstrip()
            continue
        if stripped.startswith("/*"):
            end = stripped.find("*/", 2)
            if end == -1:
                return stripped
            stripped = stripped[end + 2 :].lstrip()
            continue
        return stripped


def _cte_is_write(sql: str) -> bool:
    """Return True if a WITH/CTE statement's final DML clause is a write operation.

    Walks past balanced parentheses (CTE bodies) and inspects the first token
    of the statement that follows.  A read-only ``WITH … SELECT`` returns False;
    ``WITH … INSERT/UPDATE/DELETE/REPLACE`` returns True.
    """
    depth = 0
    i = 0
    n = len(sql)
    while i < n:
        c = sql[i]
        if c in ("'", '"', "`"):
            # Skip quoted string / identifier — they may contain parens.
            q = c
            i += 1
            while i < n:
                if sql[i] == q:
                    # SQLite uses doubled-quote for escaping.
                    if i + 1 < n and sql[i + 1] == q:
                        i += 2
                        continue
                    break
                i += 1
        elif c == "[":
            # SQLite bracket-quoted identifier.
            while i < n and sql[i] != "]":
                i += 1
        elif c == "-" and i + 1 < n and sql[i + 1] == "-":
            while i < n and sql[i] != "\n":
                i += 1
            continue
        elif c == "/" and i + 1 < n and sql[i + 1] == "*":
            i += 2
            while i < n - 1 and not (sql[i] == "*" and sql[i + 1] == "/"):
                i += 1
            i += 2
            continue
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                rest = sql[i + 1 :].lstrip()
                if rest.startswith(","):
                    # Comma separates CTE definitions — keep scanning.
                    i += 1
                    continue
                first_word = rest.split(None, 1)[0].upper().rstrip(";") if rest else ""
                if first_word == "AS" or first_word.startswith("AS("):
                    # That ")" closed a CTE's column list — `name(a, b) AS (...)` —
                    # not its body; the body follows. Stopping here read
                    # `WITH x(a) AS (...) INSERT …` as a read, i.e. a write that would
                    # bypass the connection lock.
                    i += 1
                    continue
                # Whatever follows is the main DML statement.
                return first_word in {"INSERT", "UPDATE", "DELETE", "REPLACE"}
        i += 1
    return True  # Cannot parse — conservatively treat as write.


def _pragma_mutates(sql: str) -> bool:
    parts = sql.split(None, 1)
    body = parts[1].strip() if len(parts) > 1 else ""
    if "=" in body:
        return True
    name = body.split("(", 1)[0].split(";", 1)[0].strip().lower()
    name = name.split(None, 1)[0] if name else ""
    return name in {
        "application_id",
        "auto_vacuum",
        "busy_timeout",
        "foreign_keys",
        "incremental_vacuum",
        "journal_mode",
        "locking_mode",
        "optimize",
        "synchronous",
        "user_version",
        "vacuum",
        "wal_checkpoint",
    }
