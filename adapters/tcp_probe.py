"""Does an SSH server answer at an address: one TCP connection and the first bytes it sends.

The same question as the relay agent's ``tcp-probe`` (scripts/vpn-relay-agent), asked from the
main server (services/relay_access.py). Nothing is sent: an SSH server speaks first.
"""

from __future__ import annotations

import asyncio
import errno
import time
from dataclasses import dataclass

CONNECT_TIMEOUT = 6.0
BANNER_TIMEOUT = 5.0
# RFC 4253: other lines may come before the version, a line is 255 bytes at most.
_BANNER = b"SSH-2.0-"
_MAX_BYTES = 2048

TIMEOUT, REFUSED, NO_ROUTE, RESET, OTHER = "timeout", "refused", "no_route", "reset", "other"


@dataclass(frozen=True, slots=True)
class TcpAnswer:
    """*open*: the TCP connection was made; *banner*: an SSH server spoke on it; *error*: one of
    the words above, "" when an SSH server answered; *ms*: how long the connection took."""

    open: bool
    banner: bool = False
    error: str = ""
    ms: int = 0


def error_word(exc: BaseException) -> str:
    if isinstance(exc, TimeoutError) or getattr(exc, "errno", None) == errno.ETIMEDOUT:
        return TIMEOUT
    if isinstance(exc, ConnectionRefusedError):
        return REFUSED
    if isinstance(exc, (ConnectionResetError, BrokenPipeError)):
        return RESET
    if getattr(exc, "errno", None) in (errno.EHOSTUNREACH, errno.ENETUNREACH):
        return NO_ROUTE
    return OTHER


async def tcp_probe(ip: str, port: int, *, connect: float = CONNECT_TIMEOUT, banner: float = BANNER_TIMEOUT) -> TcpAnswer:
    start = time.monotonic()
    try:
        async with asyncio.timeout(connect):
            reader, writer = await asyncio.open_connection(ip, port, limit=_MAX_BYTES)
    except OSError as exc:
        return TcpAnswer(False, error=error_word(exc), ms=int((time.monotonic() - start) * 1000))
    ms = int((time.monotonic() - start) * 1000)
    seen = b""
    try:
        async with asyncio.timeout(banner):
            while len(seen) < _MAX_BYTES:
                part = await reader.read(256)
                if not part:
                    return TcpAnswer(True, error=RESET, ms=ms)
                seen += part
                if seen.startswith(_BANNER) or b"\n" + _BANNER in seen:
                    return TcpAnswer(True, banner=True, ms=ms)
        return TcpAnswer(True, error=OTHER, ms=ms)
    except OSError as exc:
        return TcpAnswer(True, error=error_word(exc), ms=ms)
    finally:
        writer.close()
