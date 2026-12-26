"""The one message of a relay's installation (services/relay_setup.py), before and after the bot's
restarts, and the password the bot set in place of an expired one."""

from __future__ import annotations

from aiogram import Bot, Dispatcher

from bot.fsm.states import AdminRelayStates
from bot.relay_setup_views import new_password_text, run_keyboard, run_view
from bot.run_screen import RunScreen
from i18n import t, use_locale
from services.relay_setup import ADDRESS, OPERATOR, RUN, SECRET, RelaySetup, Setup
from services.relay_setup_ssh import sweep

# The stages that wait for a typed answer.
TYPED = {ADDRESS: AdminRelayStates.setup_address, OPERATOR: AdminRelayStates.setup_key, SECRET: AdminRelayStates.setup_password}


class TelegramSetupScreen:
    def __init__(self, bot: Bot, service: RelaySetup) -> None:
        self.bot = bot
        self.service = service
        self._screen = RunScreen(bot)

    async def show(self, setup: Setup, now: bool) -> int | None:
        with use_locale(await self.service.locale()):
            title, steps, footer = run_view(setup)
            markup, moved = run_keyboard(setup), t("wizard_progress_moved")
        return await self._screen.show(setup.chat_id if setup.chat_id is not None else setup.actor, setup.message_id, title, steps, footer,
                                       markup, running=setup.stage == RUN, now=now, moved=moved)

    async def hand_over(self, setup: Setup, password: str) -> None:
        """Shown once, to whoever started the installation; raises when it did not arrive."""
        with use_locale(await self.service.locale()):
            text = new_password_text(setup, password)
        await self.bot.send_message(setup.actor, text)


async def restore_setup(dp: Dispatcher, bot: Bot, service: RelaySetup) -> None:
    """The bot's start: the run goes on; a question that waits for a typed answer waits for it again —
    a password sent after the restart is deleted from the chat like one sent before it."""
    sweep()
    setup = await service.current()
    if setup is None:
        return
    if (typed := TYPED.get(setup.stage)) is not None:
        state = dp.fsm.get_context(bot=bot, chat_id=setup.actor, user_id=setup.actor)
        await state.set_state(typed)
        await state.update_data(relay_setup=setup.id)
    await service.resume()
