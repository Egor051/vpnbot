"""A document the admin edits as text comes back: as a message or as a file (docs/key-templates.md,
docs/routing.md). What it says is for services/template_document.py, services/routing_document.py."""

from __future__ import annotations

from io import BytesIO

from aiogram import Bot
from aiogram.types import Message, MessageEntity

from bot.messages import TELEGRAM_TEXT_LIMIT
from services.document_text import FILE_MAX_BYTES, DocumentError, decode
from utils.formatting import pre

# A longer message may be one half of a text Telegram split in two.
MESSAGE_MAX = 3900


def _units(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def fits_message(text: str) -> bool:
    """Whether *text* can be sent whole in one message, to be copied and sent back."""
    return _units(text) <= MESSAGE_MAX and len(pre(text)) <= TELEGRAM_TEXT_LIMIT


async def read_document(
    message: Message, bot: Bot, *, max_bytes: int = FILE_MAX_BYTES,
) -> tuple[str, list[MessageEntity] | None]:
    """The text of a message, with its entities, or of its file (up to *max_bytes*);
    :class:`DocumentError` when there is none to read."""
    document = message.document
    if document is not None:
        if (document.file_size or 0) > max_bytes:
            raise DocumentError("the file is too large", key="tpl_doc_err_file_size", params={"max": max_bytes // 1024})
        buffer = BytesIO()
        await bot.download(document, destination=buffer)
        return decode(buffer.getvalue()), None
    text = message.text or ""
    if not text.strip():
        raise DocumentError("no text", key="tpl_doc_err_nothing")
    if _units(text) > MESSAGE_MAX:
        raise DocumentError("maybe a half", key="tpl_doc_err_cut")
    return text, message.entities
