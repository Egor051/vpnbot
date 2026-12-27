"""«🔗 All-in-One» on and off: the subscription endpoint, seen from the bot (docs/subscription.md).

The work is a run of the wizard's ``subscription`` mode (scripts/wizard/vpn-bot-wizard-subscription).
On: a plan first — it finds the name, the certificate and a port, or says what is missing —, then
«✅ Применить». Off: the screen says what stops working, its button is the one confirmation.

``SUBSCRIPTION_ENABLED`` is read at the bot's start, and the run restarts the bot: the screens
change by themselves, nothing is kept here.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Protocol

from models.dto import WizardRun
from models.enums import KeyBundleStatus
from services.errors import ServiceError
from services.wizard import WizardService

MODE = "subscription"


class _Users(Protocol):
    async def require_superadmin(self, telegram_user_id: int) -> object: ...


class _Bundles(Protocol):
    async def list_ids_by_status(self, status: KeyBundleStatus) -> list[int]: ...


class SubscriptionSwitchService:
    def __init__(self, *, users: _Users, wizard: WizardService | None, bundles: _Bundles,
                 relays_follow: Callable[[], object] | None = None,
                 relays_leave: Callable[[], Awaitable[object]] | None = None) -> None:
        self.users = users
        self.wizard = wizard
        self.bundles = bundles
        # The relays that carry main's ports take the subscription's (services/relay_failover.py).
        self.relays_follow = relays_follow
        # … and do without it before it closes: a required port would make main look dead to them.
        self.relays_leave = relays_leave
        if wizard is not None:
            wizard.register_after_success(MODE, self.after_success)

    def _wizard(self) -> WizardService:
        if self.wizard is None:
            raise ServiceError("мастер не подключён", key="wizard_unavailable")
        return self.wizard

    async def given_out(self, actor: int) -> int:
        """How many subscriptions work now: they stop updating when the endpoint is off."""
        await self.users.require_superadmin(actor)
        return len(await self.bundles.list_ids_by_status(KeyBundleStatus.ACTIVE))

    async def start(self, actor: int, on: bool, *, chat_id: int | None, message_id: int | None) -> WizardRun:
        """The plan of switching on; switching off goes on by itself (its screen confirmed it).
        SUPERADMIN; TOTP is the handler's."""
        await self.users.require_superadmin(actor)
        wizard = self._wizard()
        if not on and self.relays_leave is not None:
            await self.relays_leave()
        return await wizard.start(actor, MODE, {"action": "on" if on else "off"},
                                          chat_id=chat_id, message_id=message_id, confirmed=not on)

    async def after_success(self, run: WizardRun) -> str | None:
        """Runs in whichever process reports the run: the relays may be told twice, it is the same.
        The audit has the run already, with what it did (services/wizard.py)."""
        if self.relays_follow is not None:
            self.relays_follow()
        return None
