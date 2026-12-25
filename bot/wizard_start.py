"""A section's run of the wizard, started from a message of the bot.

What comes before the run — the file is downloaded and checked, the DNS is asked — is shown by
:func:`bot.progress.working`; the run's own screen then takes the same message, and
:mod:`bot.wizard_notifier` moves it on from there.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import cast

from aiogram.types import InlineKeyboardMarkup, Message

from bot.progress import ProgressMessage
from bot.wizard_views import mode_title, run_view
from i18n import t
from models.dto import WizardRun
from services.wizard import WizardService
from utils.formatting import h


def run_title(mode: str) -> str:
    """The heading of what precedes a run of *mode*."""
    return f"<b>{h(mode_title(mode))}</b>"


async def start_run(
    view: ProgressMessage,
    wizard: WizardService,
    start: Callable[[int, int | None], Awaitable[WizardRun]],
    back: InlineKeyboardMarkup,
    *,
    before: str = "",
) -> bool:
    """Start the run (*start* gets the chat and the message it will live in) and write its screen
    in *view*'s message, *before* above it. False: another run goes on — said, with *back*.

    An answer to something typed has no message until something is written in it: the run is told
    of it right after, still under the wizard's ``exclusive()``, so nobody draws it elsewhere."""
    async with wizard.exclusive():
        busy = await wizard.active()
        if busy is not None:
            await view.result(t("wizard_already_running", id=busy.id, mode=h(mode_title(busy.mode))), back)
            return False
        known = view.message.message_id if view.message is not None else None
        chat = cast(Message, view.message or view.source).chat.id
        run = await start(chat, known)
        text, markup = run_view(run, await wizard.snapshot(run.id))
        await view.result(before + text, markup)
        if view.message is not None and view.message.message_id != known:
            await wizard.attach_message(run.id, view.message.chat.id, view.message.message_id)
    return True
