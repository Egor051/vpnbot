"""A broadcast to the keys' owners that runs after its button answered.

A few hundred users take a while, so the handler does not wait for it: the broadcast has a message
of its own, which counts the owners (:func:`bot.progress.working`) and ends as the summary.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

from aiogram.types import InaccessibleMessage, Message

from bot.handlers.common import service_error_text
from bot.progress import working
from i18n import t
from services.notices import with_ok
from utils.formatting import h
from utils.stages import OnStage

logger = logging.getLogger(__name__)

# The broadcasts going on (the event loop itself keeps only weak references to its tasks).
SENDING: set[asyncio.Task[None]] = set()


async def _run(message: Message, send: Callable[[OnStage], Awaitable[str]]) -> None:
    async with working(message, t("ipc_notice_title"), [("send", t("ipc_notice_step"))], reply=True) as view:
        try:
            text = await send(view.stage)
        except Exception as exc:
            # A refusal in its own words; never raised out of the task.
            logger.warning("Notice to the owners failed (%s: %s)", type(exc).__name__, exc)
            text = t("ipc_notice_failed", error=h(service_error_text(exc)))
    await view.result(text, with_ok())  # logged when the admin cannot be reached either


def notify_in_background(message: Message | InaccessibleMessage | None, send: Callable[[OnStage], Awaitable[str]]) -> None:
    """*send* does the broadcast, telling its ``on_stage`` (stage ``send``) how far it is, and
    returns the summary; *message*: the screen under which it is told."""
    if not hasattr(message, "answer"):
        raise TypeError("no message to answer under")
    task = asyncio.create_task(_run(message, send))  # type: ignore[arg-type]
    SENDING.add(task)
    task.add_done_callback(SENDING.discard)
