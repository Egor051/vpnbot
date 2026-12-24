"""The originals of geoip.dat and geosite.dat: the releases of Loyalsoldier/v2ray-rules-dat
(docs/geo-files.md).

Three requests to github.com, none to its API (which counts them per address): where «latest»
leads names the release; then each file and the digest published next to it. A file goes to the
disk block by block and its sha256 is counted on the way: nothing is in memory whole. The size is
bounded, the certificate verified, and a redirect may lead only to another https address.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from collections.abc import Awaitable, Callable
from pathlib import Path

import aiohttp

logger = logging.getLogger(__name__)

RELEASES = "https://github.com/Loyalsoldier/v2ray-rules-dat/releases"
# A release is called by its time: 202612232203.
TAG_RE = re.compile(r"^[0-9]{8,14}$")
_DIGEST_RE = re.compile(r"^([0-9a-f]{64})(?:\s|$)")

ANSWER_SECONDS = 30.0
# A file: no longer than this in all, and never this long without a byte.
FILE_SECONDS = 1200.0
SILENCE_SECONDS = 60.0
BLOCK = 256 * 1024
FILE_MAX = 128 * 1024 * 1024
_HEADERS = {"User-Agent": "vpn-bot"}

# (bytes so far, bytes in all or 0)
Progress = Callable[[int, int], Awaitable[None]]


class GeoSourceError(Exception):
    """*code*: network (GitHub cannot be reached), answer (it says something else), size, digest."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code


class GeoSource:
    def __init__(self, releases: str = RELEASES) -> None:
        self.releases = releases.rstrip("/")

    async def latest(self) -> str:
        """The tag of the latest release."""
        name = "geosite.dat.sha256sum"
        try:
            async with self._session(ANSWER_SECONDS) as session, session.get(
                    f"{self.releases}/latest/download/{name}", allow_redirects=False) as response:
                target = response.headers.get("Location", "")
        except (aiohttp.ClientError, TimeoutError, OSError) as exc:
            raise GeoSourceError("network", type(exc).__name__) from None
        match = re.search(rf"/releases/download/([^/]+)/{re.escape(name)}$", target)
        if match is None or not TAG_RE.match(match.group(1)):
            raise GeoSourceError("answer", f"HTTP {response.status}, no release in the redirect")
        return match.group(1)

    async def digest(self, tag: str, name: str) -> str:
        """The sha256 published next to the file *name* of release *tag*."""
        try:
            async with self._session(ANSWER_SECONDS) as session, session.get(self._url(tag, f"{name}.sha256sum")) as response:
                self._accept(response)
                raw = await response.content.read(1024)
        except (aiohttp.ClientError, TimeoutError, OSError) as exc:
            raise GeoSourceError("network", type(exc).__name__) from None
        match = _DIGEST_RE.match(raw.decode("ascii", errors="replace").strip().lower())
        if match is None:
            raise GeoSourceError("answer", "no sha256")
        return match.group(1)

    async def download(self, tag: str, name: str, target: Path, *, sha256: str, on_progress: Progress | None = None) -> None:
        """The file *name* of release *tag* into *target*; anything but the bytes of *sha256* is an
        error, and *target* is gone then."""
        try:
            await self._download(self._url(tag, name), target, sha256, on_progress)
        except BaseException as exc:
            await asyncio.to_thread(target.unlink, missing_ok=True)
            if isinstance(exc, aiohttp.ClientError | TimeoutError):
                raise GeoSourceError("network", type(exc).__name__) from None
            raise

    async def _download(self, url: str, target: Path, sha256: str, on_progress: Progress | None) -> None:
        digest, done = hashlib.sha256(), 0
        async with self._session(FILE_SECONDS) as session, session.get(url) as response:
            self._accept(response)
            total = response.content_length or 0
            if total > FILE_MAX:
                raise GeoSourceError("size", f"{total} bytes")
            fh = await asyncio.to_thread(target.open, "wb")
            try:
                async for block in response.content.iter_chunked(BLOCK):
                    done += len(block)
                    if done > FILE_MAX:
                        raise GeoSourceError("size", f"over {FILE_MAX} bytes")
                    digest.update(block)
                    await asyncio.to_thread(fh.write, block)
                    if on_progress is not None:
                        await on_progress(done, total)
            finally:
                await asyncio.to_thread(fh.close)
        if digest.hexdigest() != sha256:
            raise GeoSourceError("digest", f"{done} bytes")

    def _url(self, tag: str, name: str) -> str:
        if not TAG_RE.match(tag):
            raise GeoSourceError("answer", "not a release")
        return f"{self.releases}/download/{tag}/{name}"

    def _session(self, seconds: float) -> aiohttp.ClientSession:
        return aiohttp.ClientSession(headers=_HEADERS, timeout=aiohttp.ClientTimeout(total=seconds, sock_read=SILENCE_SECONDS))

    def _accept(self, response: aiohttp.ClientResponse) -> None:
        if self.releases.startswith("https:") and any(hop.url.scheme != "https" for hop in (*response.history, response)):
            raise GeoSourceError("answer", "a redirect to an address without TLS")
        if response.status != 200:
            raise GeoSourceError("answer", f"HTTP {response.status}")
