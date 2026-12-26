"""Where the report of a relay's packages run goes (services/packages_notices.py RelayRunReport).

An admin started the run: its progress moves in the message that started it (bot/progress.py) — the
relay is asked every 15 s, the stars move between the answers without asking it more often. Its end is
a message of its own — a report half an hour later must notify, an edit does not — and the starting
message then says that it is over, unless another relay of the queue shows its progress there. The
animation has ended, its last frame included, before either is written: a queue shows its relays
one after the other in one message. A restarted bot goes on in the same message. A report that
turns out wrong (the relay's verdict came after «failed») is corrected in place. A run the
bot started itself has no chat and never comes here: its end is a notice, at the level the admin
chose (bot/packages_notice_views.py).
"""

from __future__ import annotations

import logging
from contextlib import suppress

from aiogram import Bot
from aiogram.types import InlineKeyboardMarkup

from bot.messages import edit_by_id_for_refresh
from bot.packages_views import ended_text, progress_parts, report_keyboard, report_text
from bot.progress import PROGRESS_EDIT_INTERVAL_SECONDS, Frame, ProgressMessage
from i18n import t
from services.notices import with_ok
from services.packages_notices import RelayRunReport

logger = logging.getLogger(__name__)

# (the relay, the chat, the message)
Where = tuple[int, int, int]


class PackagesReporter:
    def __init__(self, bot: Bot) -> None:
        self.bot = bot
        # The one run that moves: relays are upgraded one at a time.
        self._live: tuple[Where, ProgressMessage] | None = None

    async def __call__(self, report: RelayRunReport) -> tuple[int, int] | None:
        """Show *report*; the message a later correction may edit. Raises when the end of a run could
        not be sent: it is kept and sent again."""
        chat, message = report.chat_id, report.message_id
        if chat is None:
            raise ValueError("a run the bot started itself is a notice (services/packages_notices.py)")
        if report.kind == "progress":
            if report.stopped:
                await self._still(report.relay_id)
            elif message is not None:
                await self._move((report.relay_id, chat, message), report)
            return None
        text, markup = report_text(report), with_ok(report_keyboard(report))
        if report.kind == "corrected":
            if message is not None:
                try:
                    await self.bot.edit_message_text(text, chat_id=chat, message_id=message, reply_markup=markup)
                    return chat, message
                except Exception as exc:
                    logger.info("The wrong packages report cannot be edited (%s): a new message says it", type(exc).__name__)
        else:
            view = await self._still(report.relay_id)
            if view is not None and report.waiting:
                # Nobody knows where it is now: its list stands still and says so.
                view.footer = t("packages_relay_waiting")
                await self._edit(chat, message, view.text(activity=False))
        sent = await self.bot.send_message(chat, text, reply_markup=markup)
        if report.last_here and not report.waiting and report.kind != "corrected":
            await self._edit(chat, message, ended_text(report), with_ok())
        sent_id = getattr(sent, "message_id", None)
        return (chat, sent_id) if isinstance(sent_id, int) else None

    async def _edit(self, chat: int, message: int | None, text: str, markup: InlineKeyboardMarkup | None = None) -> None:
        """The message that started the run, once it no longer moves; gone — there is nothing to say in it."""
        if message is not None:
            with suppress(Exception):
                await self.bot.edit_message_text(text, chat_id=chat, message_id=message, reply_markup=markup)

    async def _move(self, where: Where, report: RelayRunReport) -> None:
        """What the animation draws from now on."""
        title, steps, footer = progress_parts(report)
        if self._live is None or self._live[0] != where:
            if self._live is not None:
                await self._still(self._live[0][0])
            view = ProgressMessage(None, title, steps, frame=self._frame(where))
            self._live = (where, view)
            # After a restart its last picture stands there: the relay's answer comes first.
            view.begin(delay=0.0 if report.run else PROGRESS_EDIT_INTERVAL_SECONDS)
        view = self._live[1]
        view.title, view.steps, view.footer = title, steps, footer

    async def _still(self, relay_id: int) -> ProgressMessage | None:
        """The animation of *relay_id* is over: its last frame has landed and a flood control it ran
        into has been waited out."""
        if self._live is None or self._live[0][0] != relay_id:
            return None
        (_, view), self._live = self._live, None
        await view.end()
        return view

    def _frame(self, where: Where) -> Frame:
        async def frame(text: str, markup: InlineKeyboardMarkup | None) -> bool:
            return await edit_by_id_for_refresh(self.bot, where[1], where[2], text, reply_markup=markup)

        return frame
