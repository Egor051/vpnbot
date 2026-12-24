"""The geo files under the subscription's own address (docs/geo-files.md): what stands there, how
one is sent, and how many were.

The bot builds the files and says what stands (services/geo_serving.py); this process reads. The
count holds no word about who: hour by hour, how many copies of each file were sent whole. It goes
to ``$RUNTIME_DIRECTORY/geo.json``, which the bot reads, and is read back after a restart (the unit
keeps the folder: ``RuntimeDirectoryPreserve=restart``).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

from aiohttp import hdrs, web
from aiohttp.abc import AbstractStreamWriter

from services.geo_files import GEO_KINDS
from services.geo_serving import MANIFEST, SERVED, ServedFile, Serving, read_serving
from utils.geo_downloads import GEO_DOWNLOADS_NAME, KEEP_HOURS, read_downloads

logger = logging.getLogger(__name__)

FLUSH_EVERY_SECONDS = 60.0
# One block in memory per download, and the longest a client may take over one file.
CHUNK = 64 * 1024
SEND_SECONDS = 600.0
# The bot's own check («🔍 Проверить раздачу») is no download.
CHECK_USER_AGENT = "vpnbot-geo-check"


class GeoShelf:
    """:func:`read_serving`, read again only when its file is another one."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self._stamp: tuple[int, int, int] | None = None
        self._serving: Serving | None = None

    def current(self) -> Serving | None:
        try:
            st = os.stat(self.root / MANIFEST)
        except OSError:
            self._stamp = self._serving = None
            return None
        stamp = (st.st_ino, st.st_mtime_ns, st.st_size)
        if stamp != self._stamp:
            self._serving = read_serving(self.root)
            self._stamp = stamp if self._serving is not None else None
        return self._serving

    def path(self, file: ServedFile) -> Path:
        return self.root / SERVED / file.name


class DownloadCounter:
    def __init__(self, path: Path, *, clock: Callable[[], float] = time.time) -> None:
        self.path = path
        self.clock = clock
        self.hours: dict[int, dict[str, int]] = read_downloads(path)
        self._last_flush = 0.0
        self._dirty = False

    def record(self, kind: str) -> None:
        hour = int(self.clock()) // 3600
        counts = self.hours.setdefault(hour, dict.fromkeys(GEO_KINDS, 0))
        counts[kind] += 1
        for old in [h for h in self.hours if h <= hour - KEEP_HOURS]:
            del self.hours[old]
        self._dirty = True
        if self.clock() - self._last_flush >= FLUSH_EVERY_SECONDS:
            self.flush()

    def flush(self) -> None:
        """Write the file (atomically, 0600). Never raises: counting must cost nobody a file."""
        if not self._dirty:
            return
        self._last_flush = self.clock()
        try:
            fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), prefix=f".{self.path.name}.")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump({"version": 1, "hours": self.hours}, fh, sort_keys=True)
                os.replace(tmp, self.path)
            except BaseException:
                with contextlib.suppress(OSError):
                    os.unlink(tmp)
                raise
            self._dirty = False
        except OSError as exc:
            logger.warning("geo files: the download counter could not be written (%s)", type(exc).__name__)


def counter_from_env(environ: dict[str, str] | None = None) -> DownloadCounter | None:
    """The counter in ``$RUNTIME_DIRECTORY`` (its first entry), or None outside the unit."""
    first = (os.environ if environ is None else environ).get("RUNTIME_DIRECTORY", "").split(":", 1)[0].strip()
    return DownloadCounter(Path(first) / GEO_DOWNLOADS_NAME) if first.startswith("/") else None


class GeoFileResponse(web.FileResponse):
    """One of the files, in small blocks and in a bounded time; *sent* is called when a whole copy went out.

    ETag, 304 and ranges are aiohttp's own: they are made of the file's time and size, and a file here
    is never written over (another content is another name)."""

    def __init__(self, path: Path, sent: Callable[[], None]) -> None:
        super().__init__(path, chunk_size=CHUNK, headers={
            hdrs.CONTENT_TYPE: "application/octet-stream", hdrs.CACHE_CONTROL: "no-cache"})
        self._sent = sent

    async def prepare(self, request: web.BaseRequest) -> AbstractStreamWriter | None:
        try:
            async with asyncio.timeout(SEND_SECONDS):
                writer = await super().prepare(request)
        except TimeoutError:
            if request.transport is not None:
                request.transport.abort()
            raise ConnectionResetError("a client too slow for a geo file") from None
        if self.status == 200 and request.method == hdrs.METH_GET:
            self._sent()
        return writer
