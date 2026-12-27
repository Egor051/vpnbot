"""The sign of life of the main bot (docs/rescue-bot.md).

``/run/vpn-bot/heartbeat`` holds the CLOCK_BOOTTIME of the last moment the bot was known to work:
Telegram had just answered its ``getUpdates``. Written by that answer itself, every
:data:`BEAT_SECONDS`: a bot that hangs, lost its token or cannot reach Telegram writes nothing,
whatever systemd says about its process. The rescue bot (scripts/vpn-bot-rescue) reads it; the file
goes with the unit's RuntimeDirectory= when the bot stops.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

try:
    from typing import override
except ImportError:  # pragma: no cover - Python < 3.12
    from typing_extensions import override

from aiogram import Bot
from aiogram.client.session.middlewares.base import BaseRequestMiddleware, NextRequestMiddlewareType
from aiogram.methods import GetUpdates, Response, TelegramMethod
from aiogram.methods.base import TelegramType

logger = logging.getLogger(__name__)

HEARTBEAT_PATH = Path("/run/vpn-bot/heartbeat")
BEAT_SECONDS = 30.0


def boottime() -> float:
    return time.clock_gettime(time.CLOCK_BOOTTIME)


class Heartbeat(BaseRequestMiddleware):
    def __init__(self, path: Path = HEARTBEAT_PATH) -> None:
        self._path = path
        self._beat = 0.0
        self._failed = False

    @override
    async def __call__(self, make_request: NextRequestMiddlewareType[TelegramType], bot: Bot, method: TelegramMethod[TelegramType]) -> Response[TelegramType]:
        answer: Any = await make_request(bot, method)
        if isinstance(method, GetUpdates):
            self.beat()
        return answer  # type: ignore[no-any-return]

    def beat(self) -> None:
        now = boottime()
        if self._beat and now - self._beat < BEAT_SECONDS:
            return
        self._beat = now
        tmp = self._path.with_name(f".{self._path.name}.tmp")
        try:
            tmp.write_text(f"{now:.3f}\n", encoding="ascii")
            tmp.replace(self._path)
        except OSError as exc:
            if not self._failed:   # once: outside of the unit there is no such directory
                logger.info("The heartbeat is not written (%s)", exc.strerror)
            self._failed = True
