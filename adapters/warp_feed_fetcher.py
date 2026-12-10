"""HTTP fetcher for WARP selective-split prefix feeds.

Conditional GET plus a disk cache, because the two together are what make a feed
failure harmless: if the upstream is down, malformed, truncated or simply empty,
this adapter hands back the last body that parsed, and the caller recomputes the
exact same list it already had. Nothing about a bad fetch is allowed to shorten
the routed list.

Both validator styles are implemented because the real feeds disagree (measured
2026-08-06): ``core.telegram.org/resources/cidr.txt`` serves an ``ETag`` *and* a
``Last-Modified``, while ``gstatic.com/ipranges/*.json`` serves ``Last-Modified``
only. Sending whichever we hold, and accepting a 304 from either, is what keeps
the Google feeds from re-downloading 112 KB every six hours.

Only public destinations are fetched. A feed URL is typed by an admin and every
redirect is chosen by whoever answers it (on a plain-http feed, by anyone on the
path), so an unchecked fetch was a request primitive into the box itself — the
hy2 auth and stats listeners on loopback, a cloud metadata address. Each hop is
checked: an IP-literal host directly, a name through a resolver that drops every
non-global address before aiohttp can connect to it (so a DNS answer cannot
smuggle 127.0.0.1 in either). Redirects are followed by hand for the same
reason, one checked hop at a time.
"""
from __future__ import annotations

import asyncio
import errno
import ipaddress
import logging
import os
import socket
import tempfile
from dataclasses import dataclass
from pathlib import Path

import aiohttp
from aiohttp.abc import AbstractResolver, ResolveResult
from aiohttp.resolver import DefaultResolver
from yarl import URL

from utils.redact import redact_value

logger = logging.getLogger(__name__)

# Only these schemes may be fetched. An admin types the URL for a custom source,
# so the check is here rather than only in the UI.
_ALLOWED_SCHEMES = ("http://", "https://")

# A redirect chain longer than this is a misconfigured or hostile endpoint.
_MAX_REDIRECTS = 5
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})


def _is_public_address(value: str) -> bool:
    """True for a globally routable unicast address (IPv4-mapped IPv6 unwrapped)."""
    try:
        address = ipaddress.ip_address(value.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return address.is_global and not address.is_multicast


class _PublicOnlyResolver(AbstractResolver):
    """Resolve through *inner*, then keep only public addresses.

    Filtering the answer (rather than checking the name beforehand) is what
    closes the DNS-rebinding gap: aiohttp connects to exactly the addresses
    returned here, so there is no second lookup to race.
    """

    def __init__(self, inner: AbstractResolver) -> None:
        self._inner = inner

    async def resolve(
        self, host: str, port: int = 0, family: socket.AddressFamily = socket.AF_INET
    ) -> list[ResolveResult]:
        answers = await self._inner.resolve(host, port, family)
        public = [answer for answer in answers if _is_public_address(answer["host"])]
        if not public:
            # (errno, strerror): aiohttp quotes strerror in its connector error.
            raise OSError(errno.EHOSTUNREACH, f"{host} resolves only to non-public addresses")
        return public

    async def close(self) -> None:
        await self._inner.close()


class FeedFetchError(RuntimeError):
    """The feed could not be retrieved. The caller falls back to the cache.

    The message is redacted HERE, at construction, because it is cut further down
    the line — 512 characters on the source row, 200 in the run journal and the
    fail-streak alert, 160 in the panel — and a cut credential no longer matches
    any redaction pattern. The URL is typed by an admin and may carry one
    (``https://user:pass@…``, ``?token=…``), and transport errors quote it.
    """

    def __init__(self, message: str) -> None:
        super().__init__(redact_value(message))


@dataclass(frozen=True, slots=True)
class FeedPayload:
    """A feed body plus the validators to send next time.

    ``status`` is the short token stored on the source row and rendered in the
    panel:

      ``ok``            — a fresh body was downloaded and cached;
      ``not-modified``  — the server answered 304; the cached body is returned;
      ``cached``        — the fetch failed and the caller fell back (set by the
                          service, never by this adapter).
    """

    text: str
    etag: str | None
    last_modified: str | None
    status: str


class WarpFeedFetcher:
    """Downloads feed documents into ``cache_dir`` and reads them back."""

    def __init__(
        self,
        *,
        cache_dir: Path,
        timeout: float = 20.0,
        max_bytes: int = 2_000_000,
        allow_private_hosts: bool = False,
    ) -> None:
        self._cache_dir = cache_dir
        self._timeout = timeout
        self._max_bytes = max_bytes
        # Test seam only: the loopback test servers are, by definition, not public.
        self._allow_private_hosts = allow_private_hosts

    # ── cache ─────────────────────────────────────────────────────────────────

    def cache_path(self, slug: str) -> Path:
        """Path of *slug*'s cached body.

        *slug* is validated at source-creation time (``validate_slug``); the
        assertion here is a second lock on the same door, because this value is
        being joined onto a filesystem path.
        """
        if "/" in slug or "\\" in slug or slug in {"", ".", ".."}:
            raise FeedFetchError(f"refusing to use {slug!r} as a cache file name")
        return self._cache_dir / f"{slug}.raw"

    def read_cache(self, slug: str) -> str | None:
        """Return the last cached body for *slug*, or None if there is none."""
        try:
            return self.cache_path(slug).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError, FeedFetchError):
            return None

    def _write_cache(self, slug: str, text: str) -> None:
        """Atomically replace the cached body, 0600, creating the dir at 0700.

        Best-effort: a cache write failure is logged but never fails the refresh,
        because the freshly downloaded body in memory is already good enough for
        this run. The next run just has one less fallback.
        """
        target = self.cache_path(slug)
        try:
            self._cache_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            fd, tmp_name = tempfile.mkstemp(dir=str(self._cache_dir), prefix=f".{slug}.", suffix=".tmp")
            try:
                # mkstemp already creates the file 0600; fdopen takes ownership of
                # the descriptor, so the only cleanup left is the path itself.
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(text)
                os.replace(tmp_name, target)
            except BaseException:
                Path(tmp_name).unlink(missing_ok=True)
                raise
        except OSError:
            logger.warning("warp-split feed %s: cache write failed", slug, exc_info=True)

    # ── fetch ─────────────────────────────────────────────────────────────────

    async def fetch(
        self,
        *,
        slug: str,
        url: str,
        etag: str | None = None,
        last_modified: str | None = None,
    ) -> FeedPayload:
        """GET *url*, conditionally when we already hold a cached body.

        Raises :class:`FeedFetchError` for every failure mode — transport,
        timeout, non-200/304 status, oversized body, undecodable bytes, or an
        empty body. An empty response is a failure on purpose: "zero prefixes"
        and "the download broke" look identical from here, and only one of them
        is safe to act on.
        """
        if not url.startswith(_ALLOWED_SCHEMES):
            raise FeedFetchError(f"unsupported URL scheme in {url!r} (http/https only)")

        cached = self.read_cache(slug)
        headers: dict[str, str] = {}
        # Validators are only worth sending when a 304 would leave us something to
        # return. Without a cached body a 304 is unusable, so ask for the full one.
        if cached is not None:
            if etag:
                headers["If-None-Match"] = etag
            if last_modified:
                headers["If-Modified-Since"] = last_modified

        timeout = aiohttp.ClientTimeout(total=self._timeout)
        resolver: AbstractResolver = DefaultResolver()
        if not self._allow_private_hosts:
            resolver = _PublicOnlyResolver(resolver)
        try:
            connector = aiohttp.TCPConnector(resolver=resolver)
            async with aiohttp.ClientSession(timeout=timeout, connector=connector) as session:
                current = URL(url)
                for _hop in range(_MAX_REDIRECTS + 1):
                    self._check_destination(current)
                    async with session.get(current, headers=headers, allow_redirects=False) as response:
                        if response.status in _REDIRECT_STATUSES:
                            location = response.headers.get("Location")
                            if not location:
                                raise FeedFetchError(f"HTTP {response.status} without a Location")
                            current = response.url.join(URL(location))
                            continue
                        if response.status == 304:
                            if cached is None:
                                raise FeedFetchError("server answered 304 but no cached body exists")
                            return FeedPayload(
                                text=cached,
                                etag=etag,
                                last_modified=last_modified,
                                status="not-modified",
                            )
                        if response.status != 200:
                            raise FeedFetchError(f"HTTP {response.status}")
                        raw = await self._read_capped(response)
                        new_etag = response.headers.get("ETag")
                        new_last_modified = response.headers.get("Last-Modified")
                        break
                else:
                    raise FeedFetchError(f"more than {_MAX_REDIRECTS} redirects")
        except FeedFetchError:
            raise
        except asyncio.TimeoutError as exc:
            raise FeedFetchError(f"timed out after {self._timeout:g}s") from exc
        except (aiohttp.ClientError, ValueError) as exc:
            raise FeedFetchError(f"transport error: {exc}") from exc
        finally:
            await resolver.close()

        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise FeedFetchError(f"body is not valid UTF-8: {exc}") from exc
        if not text.strip():
            raise FeedFetchError("empty response body")

        self._write_cache(slug, text)
        return FeedPayload(
            text=text, etag=new_etag, last_modified=new_last_modified, status="ok"
        )

    def _check_destination(self, url: URL) -> None:
        """Refuse a hop that is not http(s) or names a non-public IP literal.

        Host NAMES are checked by the resolver, on the addresses actually
        connected to; an IP literal never reaches a resolver, so it is checked
        here.
        """
        if url.scheme not in {"http", "https"}:
            raise FeedFetchError(f"unsupported URL scheme in {str(url)!r} (http/https only)")
        if self._allow_private_hosts:
            return
        host = url.host or ""
        try:
            ipaddress.ip_address(host.split("%", 1)[0])
        except ValueError:
            return  # a name: the resolver filters its answers
        if not _is_public_address(host):
            raise FeedFetchError(f"refusing to fetch from a non-public address ({host})")

    async def _read_capped(self, response: aiohttp.ClientResponse) -> bytes:
        """Stream the body, aborting past ``max_bytes``.

        Streamed rather than ``await response.read()`` so a hostile or broken
        endpoint cannot make the bot buffer an unbounded body before the check
        happens. Content-Length is honoured first when present, so the usual case
        costs nothing.
        """
        declared = response.headers.get("Content-Length")
        if declared is not None:
            try:
                if int(declared) > self._max_bytes:
                    raise FeedFetchError(
                        f"response declares {declared} bytes, over the {self._max_bytes} limit"
                    )
            except ValueError:
                pass  # unparseable header — fall through to the streaming cap
        chunks: list[bytes] = []
        total = 0
        async for chunk in response.content.iter_chunked(64 * 1024):
            total += len(chunk)
            if total > self._max_bytes:
                raise FeedFetchError(f"response exceeded the {self._max_bytes} byte limit")
            chunks.append(chunk)
        return b"".join(chunks)
