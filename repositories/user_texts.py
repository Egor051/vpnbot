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
    """A TEXT column may hold anything SQLite takes: what is not a text is none."""
    if value is None or isinstance(value, str):
        return value
    logger.warning("user_texts: what is stored for %r is not a text, the placeholder is shown", slot)
    return None


class UserTextRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def texts(self) -> list[StoredText]:
        """Every stored text; also of a slot this version does not know."""
        cursor = await self.db.conn.execute(
            "SELECT slot, language, text, previous, updated_at, updated_by FROM user_texts ORDER BY slot, language LIMIT ?",
            (_ROWS_MAX,))
        return [
            StoredText(
                slot=str(row["slot"]), language=str(row["language"]), text=_text(row["text"], row["slot"]),
                previous=_text(row["previous"], row["slot"]), updated_at=str(row["updated_at"]),
                updated_by=int(row["updated_by"]) if row["updated_by"] is not None else None)
            for row in await cursor.fetchall()
        ]

    async def hidden(self) -> frozenset[str]:
        """The slots that are not shown."""
        cursor = await self.db.conn.execute("SELECT slot FROM user_text_flags WHERE hidden = 1 LIMIT ?", (_ROWS_MAX,))
        return frozenset(str(row["slot"]) for row in await cursor.fetchall())
