"""The setup wizard's Telegram side of the background monitor (services/wizard.py).

One progress message per run: animated in place while the run moves (bot/progress.py),
turned into the plan (with «Применить» / «Отменить») or into the final report.

The animation goes by TIME, not by the run's events: a step that says nothing for ten
minutes still shows that it is alive. It only ever edits — a frame Telegram refuses (429,
no network) is skipped. The plan and the report stop it, wait for its last frame and then
write; when Telegram is busy or away they are tried again by the monitor's next pass
(services/wizard.py), and only a message that really cannot be edited — deleted, too old —
is replaced by a new one, which is remembered.

A restart of the bot loses nothing: the run's chat and message are in ``wizard_runs``, the
first pass of the monitor goes on in the same message.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from collections.abc import Set as AbstractSet

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.types import BufferedInputFile, InlineKeyboardMarkup

from bot.messages import cap_telegram_html, edit_by_id_for_refresh
from bot.progress import PROGRESS_EDIT_INTERVAL_SECONDS, ProgressMessage, current_timer
from bot.wizard_views import (
    final_keyboard,
    final_text,
    listed_backups,
    plan_keyboard,
    plan_text,
    progress_keyboard,
    progress_view,
    scheduled_alert_text,
)
from i18n import t
from models.dto import WizardRun
from services.notices import with_ok
from services.wizard import StatusSnapshot, WizardService

logger = logging.getLogger(__name__)

Elsewhere = Callable[[WizardRun, StatusSnapshot], Awaitable[bool]]


class TelegramWizardNotifier:
    def __init__(self, *, bot: Bot, service: WizardService, admin_ids: AbstractSet[int] | Callable[[], AbstractSet[int]]) -> None:
        self.bot = bot
        self.service = service
        self._admin_ids = admin_ids
        # The run on the screen (one is active at a time): its id, chat and message, and the
        # animation in it.
        self._live: tuple[tuple[int, int, int], ProgressMessage] | None = None
        # «⬆️ Обновить все серверы» shows the update of the main server as a step of its own message
        # (bot/fleet_notifier.py); True from it: nothing is said here.
        self.elsewhere_moves: Elsewhere | None = None
        self.elsewhere_over: Elsewhere | None = None
        # Telegram's flood control: no plan and no report before this time of the timer.
        self._not_before = 0.0

    def admins(self) -> AbstractSet[int]:
        return self._admin_ids() if callable(self._admin_ids) else self._admin_ids

    def _chat(self, run: WizardRun) -> int | None:
        return run.chat_id if run.chat_id is not None else run.started_by

    async def _show(self, run: WizardRun, text: str, markup: InlineKeyboardMarkup | None) -> bool:
        """The plan or the report in the run's message, in a new one when Telegram says that this
        one cannot be edited. False: not shown (yet) — the monitor's next pass tries again."""
        await self._still(run.id)
        text = cap_telegram_html(text)
        chat = self._chat(run)
        if chat is None or current_timer().now() < self._not_before:
            return False
        try:
            if run.message_id is not None:
                try:
                    await self.bot.edit_message_text(text, chat_id=chat, message_id=run.message_id, reply_markup=markup)
                    return True
                except TelegramBadRequest as exc:
                    if "message is not modified" in str(exc).lower():
                        return True
                    logger.info("wizard run %d: its message is not editable (%s) — sending a new one", run.id, exc)
            sent = await self.bot.send_message(chat, text, reply_markup=markup)
        except TelegramRetryAfter as exc:
            self._not_before = current_timer().now() + exc.retry_after
            logger.info("wizard run %d: Telegram asks to wait %s s", run.id, exc.retry_after)
            return False
        except Exception as exc:
            logger.warning("wizard run %d: its message is not shown (%s: %s)", run.id, type(exc).__name__, exc)
            return False
        await self.service.attach_message(run.id, chat, sent.message_id)
        return True

    async def _still(self, run_id: int | None = None) -> None:
        """The animation (of *run_id*, or any) is over and its last frame has landed."""
        if self._live is None or (run_id is not None and self._live[0][0] != run_id):
            return
        (_, view), self._live = self._live, None
        await view.stop()
        self._not_before = max(self._not_before, view.not_before)

    async def progress(self, run: WizardRun, snap: StatusSnapshot) -> None:
        """The run moved, or moved to another message: what the animation draws from now on."""
        chat = self._chat(run)
        if self.elsewhere_moves is not None and await self.elsewhere_moves(run, snap):
            return
        if run.message_id is None or chat is None:
            return  # the handler that started it attaches the message right after
        where = (run.id, chat, run.message_id)
        title, steps, footer = progress_view(run, snap)
        if self._live is None or self._live[0] != where:
            left = self._live
            await self._still()
            if left is not None and left[0][0] == run.id:
                await self._moved(left[0][1], left[0][2], run)
            view = ProgressMessage(None, title, steps, frame=self._frame(where))
            view.tick = 1  # the handler has drawn the first one
            self._live = (where, view)
            view.begin(delay=PROGRESS_EDIT_INTERVAL_SECONDS)
        view = self._live[1]
        view.title, view.steps, view.footer, view.markup = title, steps, footer, progress_keyboard(run, snap)

    def _frame(self, where: tuple[int, int, int]) -> Callable[[str, InlineKeyboardMarkup | None], Awaitable[bool]]:
        async def frame(text: str, markup: InlineKeyboardMarkup | None) -> bool:
            return await edit_by_id_for_refresh(self.bot, where[1], where[2], text, reply_markup=markup)

        return frame

    async def _moved(self, chat: int, message_id: int, run: WizardRun) -> None:
        """The run is followed in another message now: the old one does not stand still as if it
        went on."""
        try:
            await self.bot.edit_message_text(t("wizard_progress_moved"), chat_id=chat, message_id=message_id,
                                             reply_markup=progress_keyboard(run))
        except Exception as exc:
            logger.info("wizard run %d: the message left behind was not edited (%s)", run.id, type(exc).__name__)

    async def plan_ready(self, run: WizardRun, snap: StatusSnapshot) -> bool:
        return await self._show(run, plan_text(run, snap), plan_keyboard(run))

    async def finished(self, run: WizardRun, snap: StatusSnapshot) -> bool:
        if self.elsewhere_over is not None and await self.elsewhere_over(run, snap):
            return True
        ok = await self._show(run, final_text(run, snap), final_keyboard(
            run, artifact=snap.artifact is not None, backups=listed_backups(run, snap), snap=snap))
        chat = self._chat(run)
        # The differences of a stopped update and of a fix have a button of their own.
        if ok and chat is not None and snap.artifact and run.state == "succeeded" and run.mode != "drift":
            try:
                await self.send_artifact(chat, run, snap.artifact)
            except Exception as exc:
                # The report is delivered and its keyboard offers the file again: a failed upload
                # must not mark the report undelivered (it would be shown and uploaded every pass).
                logger.warning("wizard run %d: cannot send the artifact %s (%s: %s)",
                               run.id, snap.artifact, type(exc).__name__, exc)
        return ok

    async def send_artifact(self, chat_id: int, run: WizardRun, name: str) -> bool:
        doc = await self.service.artifact_document(run, name)
        if doc is None:
            await self.bot.send_message(chat_id, t("wizard_artifact_missing", id=run.id), reply_markup=with_ok())
            return False
        filename, data = doc
        await self.bot.send_document(chat_id, BufferedInputFile(data, filename=filename), caption=t("wizard_artifact_caption", id=run.id))
        return True

    async def scheduled_alert(self, run: WizardRun, snap: StatusSnapshot) -> bool:
        text = cap_telegram_html(scheduled_alert_text(run, snap))
        markup = with_ok(final_keyboard(run, snap=snap))
        delivered = False
        for admin_id in self.admins():
            try:
                await self.bot.send_message(admin_id, text, reply_markup=markup)
                delivered = True
            except Exception as exc:
                logger.warning("Failed to send the self-check alert to admin %d (%s: %s)", admin_id, type(exc).__name__, exc)
        return delivered or not self.admins()
