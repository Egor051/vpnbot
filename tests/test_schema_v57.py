"""Schema 57 (docs/access-limits.md): the two tables with a new status are rebuilt around every row, and
nobody is paused or limited after it. The upgrade as such: tests/test_schema_upgrade_path.py."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from test_schema_upgrade_path import _materialise

from db.database import Database
from models.enums import KeyBundleStatus, ProxyAccessStatus, VpnKeyStatus

T0 = "2026-12-01T00:00:00+00:00"
KEY_STATUSES = [status.value for status in VpnKeyStatus if status is not VpnKeyStatus.SUSPENDED]
PROXY_STATUSES = [status.value for status in ProxyAccessStatus if status is not ProxyAccessStatus.SUSPENDED]
TYPES = ("xray", "awg", "hysteria2")
TABLES = ("users", "vpn_keys", "proxy_accesses", "key_bundles", "traffic_hourly", "vpn_key_traffic_stats",
          "deleted_key_traffic_archive", "trial_key_requests")


def _insert(conn: sqlite3.Connection, table: str, **values: Any) -> None:
    marks = ", ".join("?" * len(values))
    conn.execute(f"INSERT INTO {table} ({', '.join(values)}) VALUES ({marks})", tuple(values.values()))  # noqa: S608


def _rows(conn: sqlite3.Connection, table: str) -> list[dict[str, Any]]:
    return [dict(row) for row in conn.execute(f"SELECT * FROM {table} ORDER BY 1, 2")]  # noqa: S608


def _connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _live_in_v56(conn: sqlite3.Connection) -> None:
    """Every key type and every proxy type in every status, two subscriptions, traffic, a deleted key."""
    _insert(conn, "users", telegram_user_id=1, first_name="Owner", role="SUPERADMIN", created_at=T0, updated_at=T0)
    for number in range(len(PROXY_STATUSES)):
        _insert(conn, "users", telegram_user_id=100 + number, first_name="User", role="APPROVED_USER", created_at=T0, updated_at=T0)
    for number, status in enumerate((KeyBundleStatus.ACTIVE, KeyBundleStatus.REVOKED), start=1):
        _insert(conn, "key_bundles", id=number, user_id=100, label=f"b{number}", status=status.value, token=f"t{number}",
                created_at=T0, updated_at=T0, display_no=900 + number)
    for number, (key_type, status) in enumerate(((t, s) for s in KEY_STATUSES for t in TYPES), start=1):
        _insert(conn, "vpn_keys", id=number, owner_user_id=100 + number % 3, username="user", key_type=key_type, status=status,
                note=f"note {number}", uuid=f"uuid-{number}", email_label=f"label-{number}", public_key=f"pub-{number}",
                client_ip=f"10.0.0.{number}" if key_type == "awg" else None, payload_json=f'{{"n": {number}}}',
                public_payload_json="{}", created_at=T0, updated_at=T0, revoked_at=T0 if status == "revoked" else None,
                expires_at="2027-01-01T00:00:00+00:00" if number % 2 else None, expiry_notified_days="7" if number % 2 else None,
                transport="http" if number % 4 == 0 else "tcp", xhttp_profile="multi" if number % 4 == 0 else "base",
                spider_x=f"/{number}", created_by=1, revoked_by=1 if status == "revoked" else None,
                bundle_id=1 if number in (1, 3) else None, relay="de" if number % 5 == 0 else None, name_rand="r", own_type=None)
        _insert(conn, "vpn_key_traffic_stats", key_id=number, downloaded_bytes=number, uploaded_bytes=1, available=1)
        _insert(conn, "traffic_hourly", hour_utc=497000, key_id=number, protocol=key_type, downloaded_bytes=number, uploaded_bytes=1)
    for number, status in enumerate(PROXY_STATUSES):
        for offset, access_type in enumerate(("socks5", "mtproto")):
            _insert(conn, "proxy_accesses", id=1 + 2 * number + offset, owner_user_id=100 + number, access_type=access_type,
                    status=status, secret_fingerprint=f"f{number}-{offset}", apply_generation=number, payload_json='{"login": "u"}',
                    public_payload_json="{}", created_at=T0, updated_at=T0, created_by=1, reason="r", error="e")
    _insert(conn, "trial_key_requests", id=1, telegram_user_id=100, key_type="xray", status="approved", key_id=1, requested_at=T0)
    # A key deleted long ago (its owner is in the archive), and one nobody remembers.
    _insert(conn, "deleted_key_traffic_archive", key_id=700, owner_user_id=102, key_type="awg", downloaded_bytes=5,
            uploaded_bytes=5, deleted_at=T0)
    for key_id in (700, 701):
        _insert(conn, "traffic_hourly", hour_utc=497000, key_id=key_id, protocol="awg", downloaded_bytes=5, uploaded_bytes=5)
    # The numbers above the last key are given out already: keys that are gone, and subscriptions.
    conn.execute("UPDATE sqlite_sequence SET seq = 902 WHERE name = 'vpn_keys'")
    conn.execute("UPDATE sqlite_sequence SET seq = 77 WHERE name = 'proxy_accesses'")


async def _bootstrap(path: Path) -> None:
    db = Database(path)
    await db.connect()
    try:
        await db.bootstrap()
    finally:
        await db.close()


@pytest.fixture
async def path(tmp_path: Path) -> Path:
    path = tmp_path / "vpn.db"
    await _materialise(path, 56)
    with _connect(path) as conn:
        _live_in_v56(conn)
    conn.close()
    return path


async def test_keys_in_every_status_survive_the_rebuild(path: Path) -> None:
    before = _connect(path)
    old = {table: _rows(before, table) for table in TABLES}
    before.close()
    assert len(old["vpn_keys"]) == 27 and len(old["proxy_accesses"]) == 20

    await _bootstrap(path)

    conn = _connect(path)
    for table in TABLES:
        new = _rows(conn, table)
        assert [{name: row[name] for name in kept} for row, kept in zip(new, old[table], strict=True)] == old[table], table
    # Nobody is paused, nobody is limited.
    for table, added in (("vpn_keys", ("suspend_reason", "suspended_at", "paused_at", "paused_until")),
                         ("proxy_accesses", ("suspend_reason", "suspended_at")), ("key_bundles", ("paused_at", "paused_until"))):
        assert {row[name] for row in _rows(conn, table) for name in added} == {None}, table
    assert _rows(conn, "user_limits") == []
    # The next number is still above every one that was given out.
    assert dict(conn.execute("SELECT name, seq FROM sqlite_sequence WHERE name IN ('vpn_keys', 'proxy_accesses')")) == {
        "vpn_keys": 902, "proxy_accesses": 77}
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == [] and conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE name LIKE '%_new' OR name LIKE 'idx_v57%'").fetchone()[0] == 0
    # The rows that refer to a key still do: a deleted key takes its counters along.
    conn.execute("DELETE FROM vpn_keys WHERE id = 1")
    assert conn.execute("SELECT COUNT(*) FROM vpn_key_traffic_stats WHERE key_id = 1").fetchone()[0] == 0
    assert conn.execute("SELECT key_id FROM trial_key_requests").fetchone()[0] is None
    conn.close()


async def test_the_hours_know_their_person(path: Path) -> None:
    await _bootstrap(path)
    conn = _connect(path)
    hours = {row["key_id"]: row["owner_user_id"] for row in _rows(conn, "traffic_hourly")}
    owners = {row["id"]: row["owner_user_id"] for row in _rows(conn, "vpn_keys")}
    conn.close()
    assert hours == {**owners, 700: 102, 701: None}


async def test_a_second_start_changes_nothing(path: Path) -> None:
    await _bootstrap(path)
    conn = _connect(path)
    shape = [tuple(row) for row in conn.execute("SELECT type, name, sql FROM sqlite_master ORDER BY 1, 2")]
    rows = {table: _rows(conn, table) for table in TABLES}
    conn.close()
    await _bootstrap(path)
    conn = _connect(path)
    assert [tuple(row) for row in conn.execute("SELECT type, name, sql FROM sqlite_master ORDER BY 1, 2")] == shape
    assert {table: _rows(conn, table) for table in TABLES} == rows
    conn.close()


async def test_what_the_new_tables_refuse(path: Path) -> None:
    await _bootstrap(path)
    conn = _connect(path)
    # The address of a suspended key is not given to another one, and a person has one SOCKS5 access.
    conn.execute("UPDATE vpn_keys SET status = 'suspended' WHERE id = (SELECT id FROM vpn_keys WHERE key_type = 'awg' AND status = 'active')")
    conn.execute("UPDATE proxy_accesses SET status = 'suspended' WHERE access_type = 'socks5' AND status = 'active'")
    taken = conn.execute("SELECT client_ip FROM vpn_keys WHERE status = 'suspended'").fetchone()[0]
    owner = conn.execute("SELECT owner_user_id FROM proxy_accesses WHERE status = 'suspended'").fetchone()[0]
    key = {"owner_user_id": 100, "key_type": "awg", "payload_json": "{}", "public_payload_json": "{}", "created_at": T0,
           "updated_at": T0, "created_by": 1}
    access = {**key, "owner_user_id": owner, "access_type": "socks5"}
    del access["key_type"]
    limits = {"user_id": 100, "updated_at": T0}
    for table, row in (
        ("vpn_keys", {**key, "status": "active", "client_ip": taken}),
        ("vpn_keys", {**key, "status": "stopped"}),
        ("proxy_accesses", {**access, "status": "active"}),
        ("proxy_accesses", {**access, "status": "stopped"}),
        ("user_limits", {**limits, "quota_bytes": 0}),
        ("user_limits", {**limits, "quota_period": "year"}),
        ("user_limits", {**limits, "device_limit": -1}),
        ("user_limits", {**limits, "user_id": 5}),
    ):
        with pytest.raises(sqlite3.IntegrityError):
            _insert(conn, table, **row)
    _insert(conn, "vpn_keys", **{**key, "status": "active", "client_ip": "10.0.0.250"})
    # The limits of a person go with them.
    _insert(conn, "users", telegram_user_id=555, first_name="User", role="APPROVED_USER", created_at=T0, updated_at=T0)
    _insert(conn, "user_limits", **{**limits, "user_id": 555})
    conn.execute("DELETE FROM users WHERE telegram_user_id = 555")
    assert _rows(conn, "user_limits") == []
    conn.close()


async def test_a_table_nobody_expected_is_left_as_it_was(path: Path) -> None:
    """A column this version does not know would be lost with its values: refused, nothing is changed."""
    conn = _connect(path)
    conn.execute("ALTER TABLE vpn_keys ADD COLUMN from_the_future TEXT")
    conn.execute("UPDATE vpn_keys SET from_the_future = 'kept'")
    conn.commit()
    before = _rows(conn, "vpn_keys")
    conn.close()
    with pytest.raises(RuntimeError, match="from_the_future"):
        await _bootstrap(path)
    conn = _connect(path)
    assert _rows(conn, "vpn_keys") == before
    assert conn.execute("SELECT value FROM schema_meta WHERE key = 'schema_version'").fetchone()[0] == "56"
    assert conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE name = 'vpn_keys_new'").fetchone()[0] == 0
    conn.close()
