
import asyncio
import hashlib
import hmac
import json
import logging
import os
from contextlib import suppress
from pathlib import Path
from urllib.parse import quote

import aiosqlite

logger = logging.getLogger(__name__)

# Hardcoded so this process stays fully decoupled from the bot package. These
# mirror models.enums.VpnKeyType.HYSTERIA2 and VpnKeyStatus.ACTIVE — kept in sync
# by hand (a value rename there must be reflected here).
_KEY_TYPE_HYSTERIA2 = "hysteria2"
_STATUS_ACTIVE = "active"

# Constant query (no interpolation of any value) against a read-only connection.
_ACTIVE_SECRETS_SQL = (
    "SELECT email_label, payload_json FROM vpn_keys "
    "WHERE key_type = ? AND status = ?"
)


def readonly_uri(path: str | Path) -> str:
    """The ``mode=ro`` SQLite URI of *path*, with the path percent-encoded.

    SQLite parses everything after the first ``?`` as the query and after ``#`` as
    a fragment, and decodes ``%XX`` in the path: an unescaped ``?`` in the path
    silently DROPS ``mode=ro`` (a read-write connection, plus an empty file at the
    truncated path), a ``#`` truncates it, a ``%3F`` opens another file. The
    absolute path is used so the URI always has an empty authority (``file:///``),
    whatever the path starts with. (audit Z10-005)
    """
    return "file://" + quote(os.path.abspath(path), safe="/") + "?mode=ro"


class KeyStoreUnavailable(RuntimeError):
    """The backing DB could not be read (locked, corrupt, missing, disconnected).

    Distinct from a routine auth mismatch: the caller still fails closed, but this
    is an infrastructure fault worth logging loudly and counting, not a quiet
    'wrong token'. Mixing the two would either hide a broken data plane behind a
    flood of benign rejections or spam error logs on every bad guess.
    """


class ReadOnlyKeyStore:
    """Live, read-only view of active Hysteria2 secrets in vpn.db.

    Opens the database with ``mode=ro`` (writes raise). A revoke (status flip away
    from 'active') or delete takes effect on the very next authentication: every
    handshake asks SQLite for ``PRAGMA data_version``, which changes whenever ANY
    other connection (the bot) has committed since the last read, and the secrets
    are re-read whenever it changed. Between two commits nothing in the database
    can differ, so the handshake is answered from an index of SHA-256(secret) ->
    secret built from the last read — one dict lookup plus one constant-time
    compare instead of a full scan, JSON decode and an O(active keys) compare
    loop per handshake, whose duration also gave the number of keys away.
    (audit Z10-007)

    The connection pins an inode. To keep the revoke guarantee across an operator
    restoring vpn.db by swapping the file (atomic rename), each read checks whether
    the on-disk inode changed and reopens before querying — otherwise it would keep
    reading the stale, deleted inode and authenticate revoked keys.
    """

    def __init__(self, db_path: str | Path) -> None:
        self._db_path = str(db_path)
        self._conn: aiosqlite.Connection | None = None
        self._lock = asyncio.Lock()
        self._infra_failures = 0
        # (st_dev, st_ino) of the file backing the open connection, so a file swap
        # (restore/atomic rename) can be detected and the connection reopened.
        self._file_id: tuple[int, int] | None = None
        # SHA-256(secret) -> (auth id, secret) of the last read, valid while the
        # connection it was read on reports the same data_version.
        self._index: dict[bytes, tuple[str, bytes]] = {}
        self._index_conn: aiosqlite.Connection | None = None
        self._index_version: int | None = None

    @property
    def uri(self) -> str:
        return readonly_uri(self._db_path)

    @property
    def infra_failures(self) -> int:
        """Number of live reads that failed with an infrastructure error.

        Exposed as a lightweight metric: a steadily climbing value means the data
        plane is failing closed (DB locked/corrupt), not that clients are sending
        bad tokens.
        """
        return self._infra_failures

    async def connect(self) -> None:
        """Open the read-only connection. Raises if the DB file is missing."""
        await self._open()

    async def _open(self) -> None:
        conn = await aiosqlite.connect(self.uri, uri=True)
        try:
            # busy_timeout matters here: the bot is the live writer, so a read that
            # lands during a checkpoint/commit must wait briefly instead of failing.
            await conn.execute("PRAGMA busy_timeout = 5000")
        except BaseException:
            # Not handed over: close it, or its worker thread outlives the failure.
            with suppress(Exception):
                await conn.close()
            raise
        self._conn = conn
        self._file_id = self._current_file_id()

    def _current_file_id(self) -> tuple[int, int] | None:
        """Return ``(st_dev, st_ino)`` of the DB file, or ``None`` if unstatable."""
        try:
            st = os.stat(self._db_path)
        except OSError:
            return None
        return (st.st_dev, st.st_ino)

    async def _reopen_if_replaced(self) -> None:
        """Reopen the connection if vpn.db was swapped on disk (restore/rename).

        A missing/unstatable file leaves an open connection in place: it keeps
        reading the unlinked inode — the very file the bot's own open connection
        keeps writing until it restarts, so a revoke still lands in it — rather
        than us reopening against a half-written file.

        Without a connection (the reopen after a swap failed) every read tries to
        open again, whatever the file's inode: comparing it with the inode of the
        file that failed would never reopen once the filesystem hands the fixed
        file that same, freed, inode number — every handshake rejected until a
        restart. A missing file then fails the open, i.e. closed. (audit Z10-006)
        """
        current = self._current_file_id()
        if self._conn is not None and (current is None or current == self._file_id):
            return
        if self._conn is not None:
            logger.warning(
                "hy2_auth: vpn.db was replaced on disk (inode changed) — reopening read-only connection"
            )
            with suppress(Exception):
                await self._conn.close()
            self._conn = None
        try:
            await self._open()
        except (aiosqlite.Error, OSError) as exc:
            # A swap to a missing/broken DB must stay fail-closed, matching a live
            # read fault: count it and surface KeyStoreUnavailable so healthcheck
            # returns 503 and auth returns ok:false rather than a raw 5xx.
            self._infra_failures += 1
            logger.error(
                "hy2_auth: reopening vpn.db failed (infra failure #%d): %s",
                self._infra_failures,
                exc,
            )
            raise KeyStoreUnavailable(str(exc)) from exc

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    async def _read_active_rows(self) -> list[aiosqlite.Row]:
        """Run the live SELECT, mapping any DB fault to KeyStoreUnavailable."""
        async with self._lock:
            conn = await self._connected()
            try:
                cursor = await conn.execute(_ACTIVE_SECRETS_SQL, (_KEY_TYPE_HYSTERIA2, _STATUS_ACTIVE))
                return list(await cursor.fetchall())
            except aiosqlite.Error as exc:
                raise self._infra_failure(exc) from exc

    async def _connected(self) -> aiosqlite.Connection:
        """The live connection (reopened after a swap); the caller holds the lock."""
        await self._reopen_if_replaced()
        if self._conn is None:
            raise KeyStoreUnavailable("ReadOnlyKeyStore is not connected")
        return self._conn

    def _infra_failure(self, exc: BaseException) -> KeyStoreUnavailable:
        """Count and log a failed live read; the exception to raise for it."""
        self._infra_failures += 1
        # Loud, distinguishable from a token mismatch: this is the data
        # plane breaking (DB locked beyond busy_timeout, corrupt, gone).
        logger.error(
            "hy2_auth: live DB read failed (infra failure #%d) — failing closed: %s",
            self._infra_failures,
            exc,
        )
        return KeyStoreUnavailable(str(exc))

    async def _data_version(self) -> tuple[aiosqlite.Connection, int]:
        """The connection and its ``PRAGMA data_version`` — read BEFORE the rows.

        Read first, a commit that lands between the two reads makes the rows newer
        than the version they are stored under, so the next handshake reads them
        again; the other order could keep a revoked secret under a version that
        already contains its revoke.
        """
        async with self._lock:
            conn = await self._connected()
            try:
                cursor = await conn.execute("PRAGMA data_version")
                row = await cursor.fetchone()
            except aiosqlite.Error as exc:
                raise self._infra_failure(exc) from exc
        if row is None:
            raise self._infra_failure(RuntimeError("PRAGMA data_version returned no row"))
        return conn, int(row[0])

    async def fetch_active_secrets(self) -> list[tuple[str, str]]:
        """Return ``(auth id, secret)`` for every active Hysteria2 key, read live.

        The auth id is the label of the key until the key is given another secret. With
        it the bot stores another id (``auth_id``), so that the core can tell the
        sessions of the old secret, which are to end, from the new ones.

        Raises :class:`KeyStoreUnavailable` if the underlying DB read fails.
        """
        rows = await self._read_active_rows()
        result: list[tuple[str, str]] = []
        for label, payload_json in rows:
            # A skipped row is a silent per-user auth outage otherwise; log it at
            # debug (by label — never the secret) so "my key stopped working" is
            # diagnosable and distinguishable from "no active key".
            try:
                data = json.loads(payload_json)
            except (TypeError, ValueError):
                logger.debug("hy2_auth: skipping active key %r — unparseable payload_json", label)
                continue
            if not isinstance(data, dict):
                logger.debug("hy2_auth: skipping active key %r — payload_json is not an object", label)
                continue
            secret, auth_id = data.get("secret"), data.get("auth_id")
            if isinstance(label, str) and label and isinstance(secret, str) and secret:
                result.append((auth_id if isinstance(auth_id, str) and auth_id else label, secret))
            else:
                logger.debug("hy2_auth: skipping active key %r — missing/invalid label or secret", label)
        return result

    async def _secret_index(self) -> dict[bytes, tuple[str, bytes]]:
        """SHA-256(secret) -> (auth id, secret) of every active key, as of now.

        Rebuilt from a live read whenever the connection changed or another
        connection committed since the last build (``PRAGMA data_version``).
        """
        conn, version = await self._data_version()
        if conn is self._index_conn and version == self._index_version:
            return self._index
        index: dict[bytes, tuple[str, bytes]] = {}
        for auth_id, secret in await self.fetch_active_secrets():
            secret_bytes = secret.encode("utf-8")
            # setdefault: two active keys with one secret keep the first, as the
            # scan in row order did.
            index.setdefault(hashlib.sha256(secret_bytes).digest(), (auth_id, secret_bytes))
        self._index, self._index_conn, self._index_version = index, conn, version
        return index

    async def match(self, incoming_auth: str) -> str | None:
        """Return the auth id of the active key whose secret matches, else None.

        The candidate is found by the SHA-256 of the presented token (a dict
        lookup: its timing depends on that hash, which says nothing usable about
        a secret) and then confirmed with ``hmac.compare_digest`` on the secret
        itself. A plain non-match returns ``None`` and is logged only at debug —
        that is the routine 'wrong token' path and must stay quiet. An
        infrastructure fault propagates as :class:`KeyStoreUnavailable` (already
        error-logged + counted).
        """
        if not isinstance(incoming_auth, str) or not incoming_auth:
            return None
        # Compare on bytes, not str: hmac.compare_digest rejects a non-ASCII str
        # operand with TypeError. Encoding to UTF-8 first turns a weird/non-ASCII
        # client token into a clean non-match instead of relying on a broad
        # except upstream.
        incoming_bytes = incoming_auth.encode("utf-8")
        candidate = (await self._secret_index()).get(hashlib.sha256(incoming_bytes).digest())
        if candidate is not None and hmac.compare_digest(candidate[1], incoming_bytes):
            return candidate[0]
        logger.debug("hy2_auth: presented token matched no active key")
        return None

    async def healthcheck(self) -> bool:
        """Probe the DB with the live read; ``True`` if healthy, ``False`` if not.

        Backs ``GET /healthz``. A failure here is the same infrastructure fault
        that makes auth fail closed, so it is counted/logged identically.
        """
        try:
            await self._read_active_rows()
            return True
        except KeyStoreUnavailable:
            return False
