"""The run's one message of «⬆️ Обновить все серверы» (services/fleet.py): the servers as the steps of
bot/progress.py, animated while the run moves, before and after the bot's restarts."""

from __future__ import annotations

from aiogram import Bot

from bot.fleet_views import run_keyboard, run_view
from bot.progress import PROGRESS_EDIT_INTERVAL_SECONDS, ProgressMessage, running_step
from bot.stored_message import StoredMessage
from bot.wizard_views import progress_view
from i18n import t, use_locale
from models.dto import WizardRun
from services.fleet import RUNNING, FleetRun, FleetService
from services.wizard import StatusSnapshot


class TelegramFleetScreen:
    def __init__(self, bot: Bot, fleet: FleetService) -> None:
        self.bot = bot
        self.fleet = fleet
        # The message of the run and what moves in it.
        self._live: tuple[StoredMessage, ProgressMessage] | None = None

    async def show(self, run: FleetRun, now: bool) -> int | None:
        """The message's id, when it had to be sent anew. Raises when it did not arrive."""
        chat = run.chat_id if run.chat_id is not None else run.actor
        with use_locale(await self.fleet.locale()):
            title, steps, footer = run_view(run)
            markup, moved = run_keyboard(run), t("wizard_progress_moved")
        if self._live is not None and (self._live[0].chat_id, self._live[0].message_id) != (chat, run.message_id):
            (left, view), self._live = self._live, None
            await view.end()
            await left.frame(moved)
        if self._live is not None and run.state == RUNNING and self._live[1].gone:
            # Deleted in the chat: the run may take hours, so it gets a message with its buttons again.
            (_, view), self._live = self._live, None
            await view.end()
        live = self._live
        if live is None:
            at = StoredMessage(bot=self.bot, chat_id=chat, message_id=run.message_id)
            view = ProgressMessage(None, title, steps, edit=at.edit, frame=at.frame, footer=footer, markup=markup)
            if run.state == RUNNING:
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
            view.title, view.steps, view.footer, view.markup, shown = title, steps, footer, markup, True
            if run.state != RUNNING:
                self._live = None
                shown = await view.finish(footer, markup)
            elif now:
                await view.push(force=True)
                shown = not view.gone
        if not shown:
            raise RuntimeError("Telegram did not take the message")
        return at.message_id if at.message_id != run.message_id else None

    # ── the main server's step: a run of the wizard without a message of its own ──
    async def wizard_progress(self, run: WizardRun, snap: StatusSnapshot) -> bool:
        """True: the run is a step here (bot/wizard_notifier.py asks)."""
        if not await self.fleet.owns(run.id):
            return False
        with use_locale(await self.fleet.locale()):
            step = running_step(progress_view(run, snap)[1])
        if step is not None:
            await self.fleet.progress(step.title, step.done, step.total)
        return True

    async def wizard_finished(self, run: WizardRun, snap: StatusSnapshot) -> bool:
        """True: all there is to say is said here, the wizard's own report has nothing to add."""
        return run.state == "succeeded" and not snap.deploy_warnings and not snap.notes and await self.fleet.owns(run.id)
