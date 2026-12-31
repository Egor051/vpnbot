"""What people hear about their access (docs/access-limits.md#what-the-person-sees): most of the quota is
used, all of it is, a pause, the return, another term.

services/access_state.py says that something has happened, under its locks and in the middle of its work.
:meth:`AccessNotifier.put` only takes that down, and one task of the bot (:meth:`AccessNotifier.run`) sends
the messages one after another: nobody waits for Telegram. What is said of an access is read when it is said,
so what is not true any more by then is left out. A restart loses what waits; the bot's screens and the
subscription say the same.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from itertools import islice

from aiogram import Bot

from bot.formatters import bundle_title, key_title
from i18n import t, use_locale
from models.access import is_blocked_user
from models.dto import UserLimits
from models.enums import SuspendReason
from repositories.access_state import AccessRow
from repositories.key_bundles import KeyBundleRepository
from repositories.users import UserRepository
from repositories.vpn_keys import VpnKeyRepository
from services.access_state import AccessEvent, AccessNews, AccessStateService
from services.access_view import in_period, pause_of, quota_text, stop_text, term_text
from services.announcements import AnnouncementService
from services.user_texts import user_text
from utils.formatting import h, sentence

logger = logging.getLogger(__name__)

# At the start of a month everybody whose traffic ran out returns in the same minute.
_WAITING = 2000
# Telegram takes about thirty messages a second from one bot.
_PAUSE_SECONDS = 0.05
# The names in one message, the rest is a number.
NAMES = 10


class AccessNotifier:
    def __init__(
        self, *, access: AccessStateService, users: UserRepository, vpn_keys: VpnKeyRepository,
        bundles: KeyBundleRepository, announcements: AnnouncementService,
    ) -> None:
        self.access = access
        self.users = users
        self.vpn_keys = vpn_keys
        self.bundles = bundles
        self.announcements = announcements
        # The app hands it over before :meth:`run`; what is put earlier waits for it.
        self.bot: Bot | None = None
        self._events: asyncio.Queue[AccessEvent] = asyncio.Queue(maxsize=_WAITING)

    @property
    def waiting(self) -> int:
        return self._events.qsize()

    def put(self, event: AccessEvent) -> None:
        """Take *event* down (``AccessStateService.tell``)."""
        try:
            self._events.put_nowait(event)
        except asyncio.QueueFull:
            logger.warning("Access notices: too many at once, %s for the user %s is not sent", event.news.value, event.user_id)

    async def run(self) -> None:
        """Send whatever comes, for as long as the bot runs."""
        while True:
            await self.send_next()
            await asyncio.sleep(_PAUSE_SECONDS)

    async def send_next(self) -> None:
        """Wait for an event and send its message. A message that cannot be sent is a line in the log."""
        event = await self._events.get()
        try:
            person = await self.users.get_by_id(event.user_id)
            if self.bot is None or person is None or is_blocked_user(person):
                return
            with use_locale(person.language):
                text = await self.text(event)
                if text is not None:
                    await self.announcements.send_notice(self.bot, event.user_id, text)
        except Exception:
            logger.warning("Access notices: %s for the user %s is not sent", event.news.value, event.user_id, exc_info=True)

    async def text(self, event: AccessEvent) -> str | None:
        """The message in the language of the current locale; None: there is nothing to say any more."""
        rows, limits, now = await self.access.of_person(event.user_id)
        limits = in_period(limits, now)
        if event.news in (AccessNews.QUOTA_WARNING, AccessNews.QUOTA_ENDED):
            return _quota_notice(event.news, limits, quota_text(limits, now))
        told = [row for row in rows if (row.kind, row.id) in event.accesses]
        if event.news is AccessNews.RESUMED:
            told = _returned(event, rows)
        if not told:
            return None
        single = event.reason is SuspendReason.KEY_PAUSED
        named, more = await self._named(told, each_key=single)
        if event.news is AccessNews.TERM_CHANGED:
            terms = [f"• {h(name)}: {term_text((row.expires_at,), now)}" for name, row in named]
            return user_text(event.news.value, terms="\n".join([*terms, *([t("access_more", count=more)] if more else [])]))
        what = ", ".join(h(name) for name, _ in named) + (f" {t('access_more', count=more)}" if more else "")
        if event.news is AccessNews.RESUMED:
            return user_text(event.news.value, what=what)
        bundle = None if event.reason is SuspendReason.USER_PAUSED else told[0].bundle
        stop = pause_of(event.reason or SuspendReason.USER_PAUSED, told[0] if single else None, bundle, limits, now)
        return user_text(event.news.value, reason=sentence(stop_text(stop, now)), what=what)

    async def _named(self, rows: Sequence[AccessRow], *, each_key: bool) -> tuple[list[tuple[str, AccessRow]], int]:
        """What the person calls *rows*, and how many more there are. The keys of a subscription go by the
        subscription, unless *each_key* is meant."""
        things: dict[tuple[str, int], AccessRow] = {}
        for row in rows:
            whole = row.bundle_id if not each_key else None
            things.setdefault(("subscription", whole) if whole is not None else (row.kind, row.id), row)
        named = []
        for (kind, thing_id), row in islice(things.items(), NAMES):
            name = await self._name(kind, thing_id)
            if name is not None:
                named.append((name, row))
        return named, max(len(things) - NAMES, 0)

    async def _name(self, kind: str, thing_id: int) -> str | None:
        """As the lists of the bot call it; None: it is gone."""
        if kind == "socks5":
            return "SOCKS5"
        if kind == "subscription":
            bundle = await self.bundles.get_by_id(thing_id)
            return bundle_title(bundle) if bundle is not None else None
        key = await self.vpn_keys.get_by_id(thing_id)
        return key_title(key) if key is not None else None


def _quota_notice(news: AccessNews, limits: UserLimits | None, quota: str | None) -> str | None:
    ended = limits is not None and limits.quota_exhausted
    if quota is None or ended is not (news is AccessNews.QUOTA_ENDED):
        return None  # another quota since, or more of it is used: the next notice says so
    return user_text(news.value, quota=quota)


def _returned(event: AccessEvent, rows: Sequence[AccessRow]) -> list[AccessRow]:
    """What is back of the accesses of *event*. A subscription is back with the first of its keys: of those
    that follow, when a backend took longer, nobody is told."""
    earlier = {row.bundle_id for row in rows if not row.suspended and (row.kind, row.id) not in event.accesses}
    single = event.reason is SuspendReason.KEY_PAUSED
    return [row for row in rows if (row.kind, row.id) in event.accesses and not row.suspended
            and (single or row.bundle_id is None or row.bundle_id not in earlier)]
