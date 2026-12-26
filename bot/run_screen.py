"""The one message of a long run the bot carries on after its restart (services/fleet.py,
services/relay_setup.py): a list of steps, animated while something moves in it."""

from __future__ import annotations

from collections.abc import Sequence

from aiogram import Bot
from aiogram.types import InlineKeyboardMarkup

from bot.progress import PROGRESS_EDIT_INTERVAL_SECONDS, ProgressMessage, Step
from bot.stored_message import StoredMessage


class RunScreen:
    def __init__(self, bot: Bot) -> None:
        self.bot = bot
        # The message of the run and what moves in it.
        self._live: tuple[StoredMessage, ProgressMessage] | None = None

    async def show(
        self, chat: int, message_id: int | None, title: str, steps: Sequence[Step], footer: str, markup: InlineKeyboardMarkup, *,
        running: bool, now: bool, moved: str,
    ) -> int | None:
        """The message's id, when it had to be sent anew. Raises when it did not arrive. *now*: do not
        wait for its next frame. *moved*: what the message says that the run has left."""
        if self._live is not None and (self._live[0].chat_id, self._live[0].message_id) != (chat, message_id):
            (left, view), self._live = self._live, None
            await view.end()
            await left.frame(moved)
        if self._live is not None and running and self._live[1].gone:
            # Deleted in the chat: the run may take hours, so it gets a message with its buttons again.
            (_, view), self._live = self._live, None
            await view.end()
        live = self._live
        if live is None:
            at = StoredMessage(bot=self.bot, chat_id=chat, message_id=message_id)
            view = ProgressMessage(None, title, list(steps), edit=at.edit, frame=at.frame, footer=footer, markup=markup)
            if running:
                self._live = (at, view)
                shown = await view.open()
                if shown:
                    view.begin(delay=PROGRESS_EDIT_INTERVAL_SECONDS)
                elif self._live is not None and self._live[1] is view:
                    self._live = None   # only an opening sends a message anew: the next try is one too
            else:
                shown = await view.finish(footer, markup)
        else:
            at, view = live
            view.title, view.steps, view.footer, view.markup, shown = title, list(steps), footer, markup, True
            if not running:
                self._live = None
                shown = await view.finish(footer, markup)
            elif now:
                await view.push(force=True)
                shown = not view.gone
        if not shown:
            raise RuntimeError("Telegram did not take the message")
        return at.message_id if at.message_id != message_id else None
