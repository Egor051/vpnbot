#!/usr/bin/env python3
"""Does the new version's code migrate a COPY of the live database? — deploy.sh's Phase 1
(``db_migration_phase1``), before anything is stopped or changed.

``python -I deploy/db-migration-check.py <checkout> <copy>`` with the interpreter of the test venv:
the checkout's own ``Database.connect()`` and ``bootstrap()`` run on the copy, exactly as at the
bot's start. Then the schema version is the code's, ``integrity_check`` is ok, and
``foreign_key_check`` finds nothing that was not there before.

The LAST line of the output is ``ok <from> <to>`` (exit 0) or ``failed <why>`` (exit 1), and it goes
to the deploy's log and to Telegram: SQLite's own words name tables and columns, the messages of our
checks may quote rows. So the text of an ``sqlite3.Error`` is shown, and of any other exception only
its type; the place in the code is shown for both.
"""

from __future__ import annotations

import asyncio
import sqlite3
import sys
import traceback
from collections import Counter
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

MAX_CHARS = 240
Violations = Counter[tuple[str, str]]


class CheckError(Exception):
    """The migrated copy is not what it must be; the text has nothing from the tables."""


def schema_version(conn: sqlite3.Connection) -> int:
    """The copy's version; 0 for a database of before the versions."""
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_meta'").fetchone() is None:
        return 0
    row = conn.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()
    return int(row[0]) if row is not None and str(row[0]).isascii() and str(row[0]).isdigit() else 0


def violations(conn: sqlite3.Connection) -> Violations:
    """Broken references per (table, parent). Not per row: a migration may number the rows anew."""
    rows: Iterator[tuple[str, int | None, str, int]] = conn.execute("PRAGMA foreign_key_check")
    return Counter((str(table), str(parent)) for table, _rowid, parent, _key in rows)


async def migrate(path: Path) -> None:
    """connect() and bootstrap() of the checkout."""
    from db.database import Database

    db = Database(path, spider_x_pool=())
    await db.connect()
    try:
        await db.bootstrap()
    finally:
        await db.close()


def check(path: Path) -> tuple[int, int]:
    """(version before, version after) of the copy at *path*, migrated and verified."""
    from db.database import CURRENT_SCHEMA_VERSION as target

    with closing(sqlite3.connect(path)) as conn:
        before, broken = schema_version(conn), violations(conn)
    if before > target:
        raise CheckError(f"the database is at schema {before}, the new version knows only {target}")
    asyncio.run(migrate(path))
    with closing(sqlite3.connect(path)) as conn:
        after = schema_version(conn)
        if after != target:
            raise CheckError(f"the schema is at version {after} after the migration, the code needs {target}")
        if conn.execute("PRAGMA integrity_check(1)").fetchall() != [("ok",)]:
            raise CheckError("PRAGMA integrity_check fails after the migration")
        new = violations(conn) - broken
    if new:
        named = ", ".join(f"{table} -> {parent} ({count})" for (table, parent), count in sorted(new.items())[:3])
        raise CheckError(f"the migration leaves broken references: {named}")
    return before, after


def where(exc: BaseException, root: Path) -> str:
    """The line of the checkout that raised it: the migration's own, not of the wrapper it called."""
    own = [frame for frame in traceback.extract_tb(exc.__traceback__) if Path(frame.filename).is_relative_to(root)]
    if not own:
        return ""
    frame = next((frame for frame in reversed(own) if frame.name.startswith("_migrate_")), own[-1])
    return f" in {frame.name} ({Path(frame.filename).relative_to(root)}:{frame.lineno})"


def why(exc: Exception, root: Path) -> str:
    if isinstance(exc, CheckError):
        return str(exc)
    said = f"{type(exc).__name__}: {exc}" if isinstance(exc, sqlite3.Error) else type(exc).__name__
    return " ".join(said.split())[:MAX_CHARS] + where(exc, root)


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: db-migration-check.py <checkout> <copy of the database>", file=sys.stderr)
        return 2
    root, path = Path(argv[0]).resolve(), Path(argv[1])
    sys.path.insert(0, str(root))
    try:
        before, after = check(path)
    except Exception as exc:  # whatever it is: one safe line
        print(f"failed {why(exc, root)}")
        return 1
    print(f"ok {before} {after}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
