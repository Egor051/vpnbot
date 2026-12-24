"""Where a relay's packages report goes (services/packages.py RelayRunReport).

The progress edits the message that started the run. Its end is a message of its own — a
report half an hour later must notify, an edit does not — and the starting message then says
that it is over, unless another relay of the queue shows its progress there. A report that
turns out wrong (the relay's verdict came after «failed») is corrected in place. A run the
bot started itself (the maintenance window) has no chat: every admin gets its end.
"""

from __future__ import annotations

import logging
from collections.abc import Set as AbstractSet
from contextlib import suppress

from aiogram import Bot

from bot.packages_views import ended_text, report_keyboard, report_text
from services.packages import RelayRunReport
from services.relay_health import broadcast_to_admins

logger = logging.getLogger(__name__)


class PackagesReporter:
    def __init__(self, bot: Bot, admin_ids: AbstractSet[int]) -> None:
        self.bot = bot
        self.admin_ids = admin_ids

    async def __call__(self, report: RelayRunReport) -> tuple[int, int] | None:
        """Show *report*; the message a later correction may edit (None: none of one chat)."""
        text, markup = report_text(report), report_keyboard(report)
        chat, message = report.chat_id, report.message_id
        if report.kind == "progress":
            if chat is not None and message is not None:
                with suppress(Exception):
                    await self.bot.edit_message_text(text, chat_id=chat, message_id=message)
            return None
        if chat is None:
            await broadcast_to_admins(self.bot, self.admin_ids, text, markup)
            return None
        if report.kind == "corrected" and message is not None:
            try:
                await self.bot.edit_message_text(text, chat_id=chat, message_id=message, reply_markup=markup)
                return chat, message
            except Exception as exc:
                logger.info("The wrong packages report cannot be edited (%s): a new message says it", type(exc).__name__)
        sent = await self.bot.send_message(chat, text, reply_markup=markup)
        if message is not None and report.last_here and not report.waiting and report.kind != "corrected":
            with suppress(Exception):
                await self.bot.edit_message_text(ended_text(report), chat_id=chat, message_id=message)
        sent_id = getattr(sent, "message_id", None)
        return (chat, sent_id) if isinstance(sent_id, int) else None
