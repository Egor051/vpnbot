"""The run's one message of «⬆️ Обновить все серверы» (services/fleet.py): the servers as the steps of
bot/progress.py, animated while the run moves, before and after the bot's restarts."""

from __future__ import annotations

from aiogram import Bot

from bot.fleet_views import run_keyboard, run_view
from bot.progress import running_step
from bot.run_screen import RunScreen
from bot.wizard_views import progress_view
from i18n import t, use_locale
from models.dto import WizardRun
from services.fleet import RUNNING, FleetRun, FleetService
from services.wizard import StatusSnapshot


class TelegramFleetScreen:
    def __init__(self, bot: Bot, fleet: FleetService) -> None:
        self.fleet = fleet
        self._screen = RunScreen(bot)

    async def show(self, run: FleetRun, now: bool) -> int | None:
        """The message's id, when it had to be sent anew. Raises when it did not arrive."""
        with use_locale(await self.fleet.locale()):
            title, steps, footer = run_view(run)
            markup, moved = run_keyboard(run), t("wizard_progress_moved")
        return await self._screen.show(run.chat_id if run.chat_id is not None else run.actor, run.message_id, title, steps, footer, markup,
                                       running=run.state == RUNNING, now=now, moved=moved)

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
