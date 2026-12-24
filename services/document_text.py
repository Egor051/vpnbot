"""What every document the admin edits as text shares (services/template_document.py,
services/routing_document.py): the words of both languages, the lines, the file that comes back
and the list of everything that is wrong, each with its line. Pure logic.

A word's catalogue key holds all its spellings, ``|`` between them: the first one is written,
every one is read, whatever the reader's language.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from i18n import t, use_locale
from services.errors import InvalidOperation, ServiceError
from services.template_text import LANGUAGES

# A file larger than any document there can be is not read.
FILE_MAX_BYTES = 128 * 1024
# After so many problems the rest of a document says nothing new.
PROBLEMS_MAX = 100
_SHOWN = 40
_DASHES = str.maketrans(dict.fromkeys("‐‑‒–—−", "-"))


class DocumentError(InvalidOperation):
    """A document cannot be read, or says something that cannot be: the key says what."""


@dataclass(frozen=True, slots=True)
class Problem:
    """What is wrong, and on which line (None: with the document as a whole)."""

    error: ServiceError
    line: int | None = None


# ── words ────────────────────────────────────────────────────────────────────


def _spellings(key: str) -> tuple[str, ...]:
    return tuple(word.strip() for word in t(key).split("|"))


def norm(text: str) -> str:
    return " ".join(text.translate(_DASHES).casefold().split())


def reading(prefix: str, names: Mapping[str, str]) -> dict[str, str]:
    """{a word in any language, normalised: its meaning} for the keys ``<prefix><name>``."""
    out: dict[str, str] = {}
    for language in LANGUAGES:
        with use_locale(language):
            for meaning, name in names.items():
                for word in _spellings(prefix + name):
                    out[norm(word)] = meaning
    return out


def word(key: str) -> str:
    """How it is written in the reader's language."""
    return _spellings(key)[0]


def shown(value: str) -> str:
    return value if len(value) <= _SHOWN else value[: _SHOWN - 1] + "…"


def digest(*parts: str) -> str:
    """The version of a document: of what it holds."""
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()[:8]


def comments(key: str, **params: str) -> list[str]:
    return [f"# {line}" for line in t(key, **params).split("\n")]


# ── reading ──────────────────────────────────────────────────────────────────


def decode(data: bytes) -> str:
    """The text of a file: UTF-8, UTF-16 with its mark, or what an old Windows editor writes."""
    if len(data) > FILE_MAX_BYTES:
        raise DocumentError("the file is too large", key="tpl_doc_err_file_size", params={"max": FILE_MAX_BYTES // 1024})
    encodings = ("utf-16",) if data[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8-sig", "cp1251")
    for encoding in encodings:
        try:
            text = data.decode(encoding)
        except UnicodeDecodeError:
            continue
        if "\x00" not in text:
            return text
    raise DocumentError("the file is not text", key="tpl_doc_err_file_encoding")


def lines_of(text: str) -> list[str]:
    return text.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n").split("\n")


def head(line: str) -> tuple[str, str] | None:
    """(the word before the first colon, what follows), None without a colon."""
    first, colon, value = line.partition(":")
    return (norm(first), value.strip()) if colon else None


class Reader:
    """The problems of one document."""

    def __init__(self) -> None:
        self.problems: list[Problem] = []

    def wrong(self, line: int | None, key: str, **params: object) -> None:
        self.failed(line, DocumentError(key, key=key, params=params))

    def failed(self, line: int | None, error: ServiceError) -> None:
        if len(self.problems) < PROBLEMS_MAX:
            self.problems.append(Problem(error, line))

    def choice(self, line: int, field_name: str, value: str, words: Mapping[str, str], known: Sequence[str]) -> str | None:
        """The meaning of *value*, one of *words*."""
        found = words.get(norm(value))
        if found is None:
            self.wrong(line, "tpl_doc_err_value", field=field_name, value=shown(value), known=", ".join(known))
        return found
