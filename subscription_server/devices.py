"""The device that asks for a subscription: what its request says of it, and whether it gets the servers
(docs/devices.md)."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from collections.abc import Callable, Mapping

from config.settings import Settings
from repositories.devices import DeviceStore, Fetch, Places
from services.devices import APP_NAMES, NoHwid, limit_of, switched_off
from services.routing_profiles import client_of
from subscription_server.store import BundleView

logger = logging.getLogger(__name__)

_HWID_RE = re.compile(r"[A-Za-z0-9=-]{10,64}")
# Of every other header; what does not fit is cut off.
TEXT_MAX = 64
# They open the link and use no server of it: a browser, and Telegram for the preview in a chat.
_NO_APPS = frozenset({"Mozilla", "TelegramBot"})
# A subscription waits no longer for the file of the devices.
WAIT_SECONDS = 3.0


def fetch_of(view: BundleView, headers: Mapping[str, str], at: int) -> Fetch:
    """What the *headers* of a request say. An HWID of another form is none."""
    hwid, agent = headers.get("x-hwid", ""), headers.get("User-Agent", "")
    client = client_of(agent)
    return Fetch(
        user_id=view.bundle.user_id,
        bundle_id=view.bundle.id,
        app=APP_NAMES[client] if client is not None else _text(re.split(r"[/\s(]", agent.strip(), maxsplit=1)[0]),
        at=at,
        device=hashlib.sha256(hwid.encode("ascii")).hexdigest() if _HWID_RE.fullmatch(hwid) else None,
        os=_text(f"{headers.get('x-device-os', '')} {headers.get('x-ver-os', '')}"),
        model=_text(headers.get("x-device-model", "")),
    )


def _text(value: str) -> str:
    """A client may send anything: only what can be shown, and not much of it."""
    return "".join(char for char in value if char.isprintable()).strip()[:TEXT_MAX]


class DeviceDesk:
    """Writes the devices down and gives them their places. Whatever is wrong with the file, the
    subscriptions are served: a failed count disconnects nobody."""

    def __init__(self, store: DeviceStore, settings: Settings, clock: Callable[[], float]) -> None:
        self._store = store
        self._settings = settings
        self._clock = clock

    async def refusal(self, view: BundleView, headers: Mapping[str, str]) -> Places | NoHwid | None:
        """Why the request gets no servers; None: it gets them."""
        fetch = fetch_of(view, headers, int(self._clock()))
        limit = limit_of(view.limits, self._settings)
        places = None
        if fetch.device is not None or fetch.app not in _NO_APPS:
            try:
                async with asyncio.timeout(WAIT_SECONDS):
                    places = await asyncio.to_thread(
                        self._store.admit, fetch, live=view.owner_bundles, keys=view.single_keys, limit=limit)
            except Exception as exc:
                logger.error("subscription: bundle_id=%s — its device is not counted, %s cannot be used: %r",
                             view.bundle.id, self._store.path, exc)
        if limit and fetch.device is None:
            return NoHwid(off=switched_off(fetch.app))
        return places
