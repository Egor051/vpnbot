"""The devices the subscriptions are on and the apps that fetch them: ``data/subscription.db`` (docs/devices.md).

A file of its own beside ``vpn.db``, which the subscription endpoint opens read-only: the endpoint counts the
devices whether the bot runs or not. Only the endpoint makes the file. The bot may run as root, and a file of
root's would not open for the endpoint. No backup has it: the devices are written down again as they come.

A device is the HWID its app sends, kept as its SHA-256. What has not come for 60 days is forgotten.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

logger = logging.getLogger(__name__)

FILE_NAME = "subscription.db"
FORGET_SECONDS = 60 * 86400
# A person gives back the place of one device in so long.
UNBIND_SECONDS = 86400
# How long one process waits for the other.
BUSY_SECONDS = 2.0
# Of one person and of one subscription: a client with a new name at every request fills no disk.
MAX_DEVICE_ROWS, MAX_APPS = 300, 20
# As many characters of a device's id name it in a button and in the audit.
SHORT_ID = 12

# One device of a person in two of their subscriptions is two rows and one place.
_TABLES = (
    """
    CREATE TABLE IF NOT EXISTS devices (
      user_id INTEGER NOT NULL,
      device TEXT NOT NULL,
      bundle_id INTEGER NOT NULL,
      os TEXT NOT NULL,
      model TEXT NOT NULL,
      app TEXT NOT NULL,
      first_seen INTEGER NOT NULL,
      last_seen INTEGER NOT NULL,
      PRIMARY KEY (user_id, device, bundle_id)
    ) WITHOUT ROWID
    """,
    """
    CREATE TABLE IF NOT EXISTS fetches (
      bundle_id INTEGER NOT NULL,
      app TEXT NOT NULL,
      hwid INTEGER NOT NULL,
      last_at INTEGER NOT NULL,
      PRIMARY KEY (bundle_id, app, hwid)
    ) WITHOUT ROWID
    """,
    "CREATE TABLE IF NOT EXISTS unbinds (user_id INTEGER PRIMARY KEY, at INTEGER NOT NULL)",
)


@dataclass(frozen=True, slots=True)
class Fetch:
    """One request for a subscription, as its headers tell it. *device*: None: the app names none."""

    user_id: int
    bundle_id: int
    app: str
    at: int
    device: str | None = None
    os: str = ""
    model: str = ""


@dataclass(frozen=True, slots=True)
class Device:
    """One device of a person, as it was the last time it came. *bundle_ids*: the subscriptions it is on."""

    id: str
    os: str
    model: str
    app: str
    first_seen: int
    last_seen: int
    bundle_ids: tuple[int, ...]

    @property
    def short_id(self) -> str:
        return self.id[:SHORT_ID]


@dataclass(frozen=True, slots=True)
class Places:
    """The places a person has taken: one for each device of their subscriptions and for each single key.
    *limit*: how many there are, 0: as many as they like."""

    devices: int
    keys: int
    limit: int = 0

    @property
    def used(self) -> int:
        return self.devices + self.keys

    @property
    def full(self) -> bool:
        return 0 < self.limit <= self.used


@dataclass(frozen=True, slots=True)
class AppSeen:
    """An app that has fetched a subscription. *hwid*: whether it named its device."""

    bundle_id: int
    app: str
    hwid: bool


class UnbindTooSoon(RuntimeError):
    """The person has given a device back less than a day ago."""

    def __init__(self, again_at: int) -> None:
        super().__init__(f"the next device can be unbound at {again_at}")
        self.again_at = again_at


class DeviceStore:
    """The file. Every call opens it anew, in the thread it is called in: one that is deleted, put back or
    damaged is no more than the next call. *creates*: this process may make it (the endpoint).

    Whatever is wrong with the file is ``sqlite3.Error`` or ``OSError``; a missing one is empty.
    """

    def __init__(self, path: Path, *, creates: bool = False) -> None:
        self.path = path
        self.creates = creates
        # Of two threads that find the file damaged only one puts it aside.
        self._turn = threading.Lock()

    def admit(self, fetch: Fetch, *, live: Collection[int], keys: int, limit: int) -> Places | None:
        """Write *fetch* down and give its device a place among those of the person: the devices of their
        *live* subscriptions and *keys* single keys, *limit* at most (0: no limit). The places when none is
        left for it. A device that has one keeps it, however many there are."""
        with self._turn:
            try:
                return self._admit(fetch, live, keys, limit)
            except sqlite3.DatabaseError as exc:
                if getattr(exc, "sqlite_errorcode", 0) & 0xFF not in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
                    raise
                self._put_aside(exc)
                return self._admit(fetch, live, keys, limit)

    def _admit(self, fetch: Fetch, live: Collection[int], keys: int, limit: int) -> Places | None:
        with self._locked(fetch.at) as db:
            db.execute(
                "INSERT INTO fetches (bundle_id, app, hwid, last_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT (bundle_id, app, hwid) DO UPDATE SET last_at = excluded.last_at",
                (fetch.bundle_id, fetch.app, fetch.device is not None, fetch.at),
            )
            db.execute(
                "DELETE FROM fetches WHERE bundle_id = ? AND (app, hwid) NOT IN "
                "(SELECT app, hwid FROM fetches WHERE bundle_id = ? ORDER BY last_at DESC LIMIT ?)",
                (fetch.bundle_id, fetch.bundle_id, MAX_APPS),
            )
            if fetch.device is None:
                return None
            bound = _devices(db, fetch.user_id, live)
            places = Places(len(bound), keys, limit)
            if places.full and all(device.id != fetch.device for device in bound):
                return places
            db.execute(
                "INSERT INTO devices (user_id, device, bundle_id, os, model, app, first_seen, last_seen) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (user_id, device, bundle_id) DO UPDATE SET "
                "os = excluded.os, model = excluded.model, app = excluded.app, last_seen = excluded.last_seen",
                (fetch.user_id, fetch.device, fetch.bundle_id, fetch.os, fetch.model, fetch.app, fetch.at, fetch.at),
            )
            db.execute(
                "DELETE FROM devices WHERE user_id = ? AND (device, bundle_id) NOT IN "
                "(SELECT device, bundle_id FROM devices WHERE user_id = ? ORDER BY last_seen DESC LIMIT ?)",
                (fetch.user_id, fetch.user_id, MAX_DEVICE_ROWS),
            )
            return None

    def of_person(self, user_id: int, live: Collection[int], *, now: int) -> tuple[list[Device], int | None]:
        """The devices of the person's *live* subscriptions, the one that came last first, and until when the
        person cannot unbind another one; None: they can."""
        if self._missing():
            return [], None
        with self._locked(now) as db:
            return _devices(db, user_id, live), _unbind_again_at(db, user_id)

    def unbind(self, user_id: int, short_id: str, *, now: int, by_person: bool) -> Device | None:
        """Take the place of a device back; None: there is no such device (any more). *by_person*: one a day,
        otherwise :class:`UnbindTooSoon`."""
        if self._missing():
            return None
        with self._locked(now) as db:
            device = next((found for found in _devices(db, user_id) if found.short_id == short_id), None)
            if device is None:
                return None
            if by_person:
                again_at = _unbind_again_at(db, user_id)
                if again_at is not None:
                    raise UnbindTooSoon(again_at)
                db.execute("INSERT INTO unbinds (user_id, at) VALUES (?, ?)", (user_id, now))
            db.execute("DELETE FROM devices WHERE user_id = ? AND device = ?", (user_id, device.id))
            return device

    def apps(self, *, since: int, now: int) -> list[AppSeen]:
        """Every app that has fetched a subscription since *since*, the last one first."""
        if self._missing():
            return []
        with self._locked(now) as db:
            rows = db.execute("SELECT bundle_id, app, hwid FROM fetches WHERE last_at >= ? ORDER BY last_at DESC, app", (since,))
            return [AppSeen(row["bundle_id"], row["app"], bool(row["hwid"])) for row in rows]

    def _missing(self) -> bool:
        return not self.creates and not self.path.exists()

    @contextmanager
    def _locked(self, now: int) -> Iterator[sqlite3.Connection]:
        """The file in one transaction that holds the write lock from its start: two new devices never see
        the same free place. What is too old is gone from it."""
        uri = f"file://{quote(os.path.abspath(self.path), safe='/')}?mode={'rwc' if self.creates else 'rw'}"
        db = sqlite3.connect(uri, uri=True, timeout=BUSY_SECONDS, isolation_level=None)
        try:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            for table in _TABLES:
                db.execute(table)
            db.execute("DELETE FROM devices WHERE last_seen < ?", (now - FORGET_SECONDS,))
            db.execute("DELETE FROM fetches WHERE last_at < ?", (now - FORGET_SECONDS,))
            db.execute("DELETE FROM unbinds WHERE at <= ?", (now - UNBIND_SECONDS,))
            yield db
            db.execute("COMMIT")
        finally:
            db.close()  # what is not committed is rolled back

    def _put_aside(self, exc: Exception) -> None:
        """Start anew in place of a damaged file. Its journal would be taken for the new one's."""
        broken = self.path.with_name(f"{self.path.name}.broken")
        for suffix in ("-journal", "-wal", "-shm"):
            Path(f"{self.path}{suffix}").unlink(missing_ok=True)
        os.replace(self.path, broken)
        logger.error("%s is damaged (%s): it is %s now, and the devices are written down anew", self.path, exc, broken.name)


def _devices(db: sqlite3.Connection, user_id: int, live: Collection[int] | None = None) -> list[Device]:
    """The devices of the person, of their *live* subscriptions only when those are given."""
    rows: dict[str, list[sqlite3.Row]] = {}
    for row in db.execute("SELECT * FROM devices WHERE user_id = ? ORDER BY last_seen DESC, device", (user_id,)):
        if live is None or row["bundle_id"] in live:
            rows.setdefault(row["device"], []).append(row)
    return [
        Device(id=device, os=last["os"], model=last["model"], app=last["app"], last_seen=last["last_seen"],
               first_seen=min(row["first_seen"] for row in (last, *others)),
               bundle_ids=tuple(row["bundle_id"] for row in (last, *others)))
        for device, (last, *others) in rows.items()
    ]


def _unbind_again_at(db: sqlite3.Connection, user_id: int) -> int | None:
    row = db.execute("SELECT at FROM unbinds WHERE user_id = ?", (user_id,)).fetchone()
    return int(row["at"]) + UNBIND_SECONDS if row is not None else None
