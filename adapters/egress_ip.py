"""The main server's public IPv4 as the internet sees it — its egress (docs/ip-change.md).

The interface may hold a private address (a NAT in front of the host) and, after the
hoster moved the server, still hold nothing new; what the server's own packets leave with
is the second signal of the address drift detector (services/ip_change.py). Asked from
Cloudflare's ``/cdn-cgi/trace`` — the provider the bot already talks to for its DNS — over
HTTPS (certificate verified, no redirects, a bounded body): its ``ip=`` line. Two
endpoints of the same provider; the first one that answers with an IPv4 wins.

Nothing about the bot or its users is sent: a GET with no query and no cookie.
"""

from __future__ import annotations

import ipaddress
import logging
from collections.abc import Awaitable, Callable, Sequence

import aiohttp

logger = logging.getLogger(__name__)

TRACE_URLS: tuple[str, ...] = (
    "https://cloudflare.com/cdn-cgi/trace",
    "https://one.one.one.one/cdn-cgi/trace",
)
_MAX_BODY = 4096

TextFetch = Callable[[str, float], Awaitable[str]]


async def aiohttp_text(url: str, timeout: float) -> str:
    """GET *url* as text (at most :data:`_MAX_BODY` bytes); raises on anything but 200."""
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session:
        async with session.get(url, allow_redirects=False) as response:
            if response.status != 200:
                raise OSError(f"HTTP {response.status}")
            raw = await response.content.read(_MAX_BODY)
    return raw.decode("utf-8", errors="replace")


def parse_trace(text: str) -> str | None:
    """The ``ip=`` line of a trace answer when it is an IPv4, else None."""
    for line in text.splitlines():
        key, _, value = line.partition("=")
        if key.strip() == "ip":
            try:
                address = ipaddress.ip_address(value.strip())
            except ValueError:
                return None
            return str(address) if isinstance(address, ipaddress.IPv4Address) else None
    return None


async def egress_ipv4(
    *, fetch: TextFetch | None = None, urls: Sequence[str] = TRACE_URLS, timeout: float = 10.0
) -> str | None:
    """The IPv4 the server's requests leave with, or None when no endpoint told."""
    get = fetch or aiohttp_text
    for url in urls:
        try:
            address = parse_trace(await get(url, timeout))
        except (aiohttp.ClientError, TimeoutError, OSError, UnicodeError) as exc:
            logger.info("Egress probe %s: %s", url, type(exc).__name__)
            continue
        if address is not None:
            return address
    return None
