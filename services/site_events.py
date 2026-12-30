"""The events of the decoy site, the bot's side (docs/site.md#events-by-a-schedule).

The schedule is root's: vpn-bot-site keeps it and vpn-bot-site-events.timer updates the pages.
The bot has two things here:

* the KIT for people, «⬇️ Шаблон сайта»: deploy/site-events-kit/ and the engine itself
  (scripts/vpn-bot-site-events, as site_events.py), one zip. There is one engine, so what a
  person checks at home is what the plan checks;
* two NOTICES to the superadmins, each sent once: the schedule paused, and its end is 60 days
  away. Both are read from ``/var/lib/vpn-bot-site/state.json`` (root, 0644), which names no
  event. What was told is kept in ``schema_meta``, so a restart repeats nothing.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import zipfile
from collections.abc import Callable, Mapping
from collections.abc import Set as AbstractSet
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from aiogram import Bot
from aiogram.types import InlineKeyboardMarkup

from i18n import service_en, t
from services.errors import ServiceError
from services.host_check import MetaStore
from services.relay_health import deliver_to_admins
from services.service_text import ServiceText, coded_phrase, say
from utils.display_time import DATE, when
from utils.formatting import h

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[1]
KIT_DIR = ROOT / "deploy" / "site-events-kit"
ENGINE = ROOT / "scripts" / "vpn-bot-site-events"
KIT_FILE = "site-events.zip"
KIT_TOP = "site-events"

# Written by scripts/vpn-bot-site: hashes of the pages of six versions at most.
STATE_PATH = Path("/var/lib/vpn-bot-site/state.json")
MAX_STATE_BYTES = 4 << 20
# schema_meta key: what was told, as JSON {"paused": "...", "ending": "..."}.
META_KEY = "site_events_told"
CHECK_SECONDS = 300
ENDS_SOON = timedelta(days=60)


# ── the kit ──────────────────────────────────────────────────────────────────
def build_kit(kit: Path = KIT_DIR, engine: Path = ENGINE) -> bytes:
    """The kit as one zip: the same bytes for the same files."""
    files = {str(path.relative_to(kit)): path for path in kit.rglob("*") if path.is_file()}
    files["site_events.py"] = engine
    if "README.md" not in files or not engine.is_file():
        raise ServiceError("комплекта сайта нет в каталоге бота", key="site_err_kit")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, path in sorted(files.items()):
            info = zipfile.ZipInfo(f"{KIT_TOP}/{name}")
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (0o755 if path is engine else 0o644) << 16
            archive.writestr(info, path.read_bytes())
    return buffer.getvalue()


# ── the notices ──────────────────────────────────────────────────────────────
def pause_reason(paused: Mapping[str, Any]) -> ServiceText:
    """Why the schedule stands: the helper's own phrase (vpn-bot-site pause_text)."""
    code = f"events_paused_{paused.get('code')}"
    if f"svc_{code}" not in service_en.PHRASES:
        code = "events_paused_render"
    return coded_phrase(code, page=str(paused.get("page") or "?"))


def read_events(path: Path = STATE_PATH) -> dict[str, Any]:
    """The schedule of the live version, or {}: no site of the bot's, or one without events."""
    try:
        with path.open("rb") as fh:
            raw = fh.read(MAX_STATE_BYTES + 1)
        current = json.loads(raw)["current"] if len(raw) <= MAX_STATE_BYTES else None
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    events = current.get("events") if isinstance(current, dict) else None
    return events if isinstance(events, dict) else {}


def _notice(events: Mapping[str, Any], now: datetime) -> tuple[str, str, str] | None:
    """(which notice, what it is about, its text): the same thing is told once. A paused schedule
    is not told of its end: nothing changes until it runs again."""
    paused = events.get("paused")
    if isinstance(paused, dict):
        return "paused", f"{events.get('source')} {paused.get('at')}", t("site_events_paused_notice", why=h(say(pause_reason(paused))))
    try:
        last = datetime.fromisoformat(str(events.get("last_change")))
    except ValueError:
        return None
    if last.tzinfo is None or last - now > ENDS_SOON:
        return None
    # The schedule itself, not its version: the same one put back is the same end.
    return "ending", str(events.get("schedule")), t("site_events_ending_notice", when=when(last, DATE, label=False))


class SiteEventsMonitor:
    """Reads state.json, tells the superadmins once of a pause and once of the end."""

    def __init__(
        self,
        *,
        store: MetaStore,
        admin_ids: AbstractSet[int],
        keyboard: Callable[[], InlineKeyboardMarkup],
        path: Path = STATE_PATH,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._store = store
        self._admin_ids = admin_ids
        self._keyboard = keyboard
        self._path = path
        self._now = now
        self.bot: Bot | None = None

    async def _told(self) -> dict[str, str]:
        try:
            told = json.loads(await self._store.get_meta(META_KEY) or "{}")
        except ValueError:
            told = None
        return {str(k): str(v) for k, v in told.items()} if isinstance(told, dict) else {}

    async def check_once(self) -> None:
        if self.bot is None:
            return
        events = await asyncio.to_thread(read_events, self._path)
        notice = _notice(events, self._now()) if events else None
        if notice is None:
            return
        name, about, text = notice
        told = await self._told()
        if told.get(name) == about:
            return
        # No admin got it: AdminsUnreachable, and the next pass tries again.
        await deliver_to_admins(self.bot, self._admin_ids, text, self._keyboard())
        await self._store.set_meta(META_KEY, json.dumps({**told, name: about}, sort_keys=True))


async def site_events_loop(monitor: SiteEventsMonitor, interval: int = CHECK_SECONDS) -> None:
    while True:
        try:
            await monitor.check_once()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("Site events notice pass failed", exc_info=True)
        await asyncio.sleep(interval)
