"""Where the report of a relay's packages run goes (services/packages_notices.py RelayRunReport).

An admin started the run: its progress edits the message that started it. Its end is a message of its
own — a report half an hour later must notify, an edit does not — and the starting message then says
that it is over, unless another relay of the queue shows its progress there. A report that
turns out wrong (the relay's verdict came after «failed») is corrected in place. A run the
bot started itself has no chat and never comes here: its end is a notice, at the level the admin
chose (bot/packages_notice_views.py).
"""

from __future__ import annotations

import logging
from contextlib import suppress

from aiogram import Bot

from bot.packages_views import ended_text, report_keyboard, report_text
from services.notices import with_ok
from services.packages_notices import RelayRunReport

logger = logging.getLogger(__name__)


class PackagesReporter:
    def __init__(self, bot: Bot) -> None:
        self.bot = bot

    async def __call__(self, report: RelayRunReport) -> tuple[int, int] | None:
        """Show *report*; the message a later correction may edit. Raises when the end of a run could
        not be sent: it is kept and sent again."""
        chat, message = report.chat_id, report.message_id
        if chat is None:
            raise ValueError("a run the bot started itself is a notice (services/packages_notices.py)")
        text, markup = report_text(report), report_keyboard(report)
        if report.kind == "progress":
            if message is not None:
                with suppress(Exception):
                    await self.bot.edit_message_text(text, chat_id=chat, message_id=message)
            return None
        markup = with_ok(markup)
        if report.kind == "corrected" and message is not None:
            try:
                await self.bot.edit_message_text(text, chat_id=chat, message_id=message, reply_markup=markup)
                return chat, message
            except Exception as exc:
                logger.info("The wrong packages report cannot be edited (%s): a new message says it", type(exc).__name__)
        sent = await self.bot.send_message(chat, text, reply_markup=markup)
        if message is not None and report.last_here and not report.waiting and report.kind != "corrected":
            with suppress(Exception):
                await self.bot.edit_message_text(ended_text(report), chat_id=chat, message_id=message, reply_markup=with_ok())
        sent_id = getattr(sent, "message_id", None)
        return (chat, sent_id) if isinstance(sent_id, int) else None
