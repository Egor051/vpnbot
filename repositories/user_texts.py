"""The owner's texts for the users (``user_texts``, ``user_text_flags``, v58). docs/user-texts.md.

What a slot is and how a text is shown: services/user_texts.py; this is storage only.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from db.database import Database

logger = logging.getLogger(__name__)

# More rows than any version of the bot has slots, in two languages: a bound for the reader.
_ROWS_MAX = 1000
# Bytes of the longest text a slot takes with its marks, at four a character (services/user_texts.py), and of
# the other columns. More than that is damage, and SQLite does not hand it over.
TEXT_BYTES_MAX = 26_000
_NAME_BYTES_MAX = 100


def _bounded(column: str, limit: int) -> str:
    """*column*, or an empty BLOB in place of a value too long: it is read at the start of the bot, and a
    restored or damaged table may hold anything."""
    return f"CASE WHEN length(CAST({column} AS BLOB)) > {limit:d} THEN x'' ELSE {column} END AS {column}"


_TEXTS = (
    "SELECT " + ", ".join([
        *(_bounded(column, _NAME_BYTES_MAX) for column in ("slot", "language", "updated_at")),
        *(_bounded(column, TEXT_BYTES_MAX) for column in ("text", "previous")),
        "updated_by"])
    + " FROM user_texts ORDER BY user_texts.slot, user_texts.language LIMIT ?")
_HIDDEN = f"SELECT {_bounded('slot', _NAME_BYTES_MAX)} FROM user_text_flags WHERE hidden = 1 LIMIT ?"


@dataclass(frozen=True, slots=True)
class StoredText:
    """A row of ``user_texts``. *text* None: none of the owner's own is shown; *previous* None: there was
    none before it."""

    slot: str
    language: str
    text: str | None
    previous: str | None
    updated_at: str
    updated_by: int | None


def _text(value: object, slot: object) -> str | None:
    """A TEXT column may hold anything SQLite takes: what is not a text, or too long for one, is none."""
    if value is None or isinstance(value, str):
        return value
    logger.warning("user_texts: what is stored for %r is not a text or is too long, the placeholder is shown", slot)
    return None


class UserTextRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def texts(self) -> list[StoredText]:
        """Every stored text; also of a slot this version does not know."""
        cursor = await self.db.conn.execute(_TEXTS, (_ROWS_MAX,))
        return [
            StoredText(
                slot=str(row["slot"]), language=str(row["language"]), text=_text(row["text"], row["slot"]),
                previous=_text(row["previous"], row["slot"]), updated_at=str(row["updated_at"]),
                updated_by=int(row["updated_by"]) if row["updated_by"] is not None else None)
            for row in await cursor.fetchall()
        ]

    async def hidden(self) -> frozenset[str]:
        """The slots that are not shown."""
        cursor = await self.db.conn.execute(_HIDDEN, (_ROWS_MAX,))
        return frozenset(str(row["slot"]) for row in await cursor.fetchall())
