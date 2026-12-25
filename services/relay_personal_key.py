"""A relay whose root has no personal key, as the superadmins see it (docs/relay.md «No personal key, no key-only»).

WHAT. A relay's root ``authorized_keys`` holds the bot's agent line and, on a relay abroad, the
jump line — both with ``command=``: nobody gets a shell with them. A relay's deploy makes
login key-only (``00-vpnrelay-keyonly.conf``) and moves the SSH port; with no key of a
person's in the file that is a relay only the bot can enter (he3, 2026-12-18: 22 → 54321,
password off, no shell for anyone). Since agent 9 the relay holds both back while it has
no such key — deploy.sh (gate ``PERSONAL_KEY``), vpn-bot-ssh-port's plan (``keyless``) and
the agent (``ssh-port-set`` / ``ssh-port-finish`` refused) — and its status says
``personal_keys``.

THIS MODULE tells the superadmins (``ADMIN_IDS``), in bold, once per relay and pairing,
when a kept status says ``personal_keys: 0`` (a listener of RelayService: the pairing's
``hello``, the health loop, a check). The relay's card carries the same warning
(bot/relays.py) for as long as it holds. A relay that gets a key and later loses it
again is told again: the mark goes when a status shows a key. What was told lives in
``schema_meta`` (keyed by the relay id and its pairing time), so a restart — every deploy
is one — does not repeat it.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable, Mapping
from collections.abc import Set as AbstractSet
from typing import Protocol

from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from i18n import t
from models.dto import Relay
from services.notices import with_ok
from services.relays import agent_uninstalled, personal_keys_of
from utils.formatting import h

logger = logging.getLogger(__name__)

# schema_meta: {"<relay id>": "<paired_at>"} — told while the relay has no personal key.
TOLD_META_KEY = "relay_personal_key_told"


class MetaStore(Protocol):
    async def get_meta(self, key: str) -> str | None: ...

    async def set_meta(self, key: str, value: str) -> None: ...


Sender = Callable[[str, InlineKeyboardMarkup | None], Awaitable[None]]


def card_warning(relay: Relay) -> str | None:
    """The card's bold line while the relay's last status says it has no personal key."""
    agent = relay.agent
    if agent is None or agent_uninstalled(agent) or personal_keys_of(agent.last_status) != 0:
        return None
    return t("relay_personal_key_card_warning")


def render_alert(relay: Relay) -> str:
    return t("relay_personal_key_alert", name=h(relay.name), label=h(relay.label))


def alert_keyboard(relay_id: int) -> InlineKeyboardMarkup:
    """«🔑 Добавить мой SSH-ключ» (bot/handlers/admin_relays.py) and the relay's card."""
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=t("btn_relay_ssh_key"), callback_data=f"admin:relay:{relay_id}:ag:key")],
        [InlineKeyboardButton(text=t("btn_relay_harden_to_card"), callback_data=f"admin:relay:{relay_id}")],
    ])


class PersonalKeyMonitor:
    """Tells the superadmins once per relay and pairing that it has no personal key."""

    def __init__(
        self,
        *,
        store: MetaStore,
        admin_ids: AbstractSet[int],
        bot: Bot | None = None,
        send: Sender | None = None,
    ) -> None:
        self._store = store
        self._admin_ids = admin_ids
        self.bot = bot
        self._send_override = send

    async def _send(self, text: str, markup: InlineKeyboardMarkup | None) -> None:
        markup = with_ok(markup)
        if self._send_override is not None:
            await self._send_override(text, markup)
            return
        if self.bot is None:
            return
        for admin_id in self._admin_ids:
            try:
                await self.bot.send_message(admin_id, text, reply_markup=markup)
            except Exception:
                logger.warning("Failed to send the no-personal-key alert to admin %d", admin_id, exc_info=True)

    async def _told(self) -> dict[str, str]:
        raw = await self._store.get_meta(TOLD_META_KEY)
        try:
            data = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            return {}
        if not isinstance(data, dict):
            return {}
        return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, str)}

    async def relay_status(self, relay: Relay, payload: Mapping[str, object]) -> None:
        """A kept status / the pairing's hello (a listener of services/relays.py)."""
        agent = relay.agent
        if agent is None or agent_uninstalled(agent):
            return
        count = personal_keys_of(payload)
        if count is None:
            return
        told = await self._told()
        key, mark = str(relay.id), agent.paired_at or ""
        if count > 0:
            if key in told:
                # It has a key now: a later loss is told again.
                del told[key]
                await self._store.set_meta(TOLD_META_KEY, json.dumps(told, sort_keys=True))
            return
        if told.get(key) == mark or (self.bot is None and self._send_override is None):
            return
        await self._send(render_alert(relay), alert_keyboard(relay.id))
        told[key] = mark
        await self._store.set_meta(TOLD_META_KEY, json.dumps(told, sort_keys=True))
