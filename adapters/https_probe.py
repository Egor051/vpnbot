"""One file fetched as a client would: by its name, the certificate checked for that name, and —
when asked — over a connection to another address (a relay's), whatever DNS says of the name.
:func:`fetch` counts and hashes a large one, :func:`ask` keeps a small one and says where a redirect
leads.
"""

from __future__ import annotations

import asyncio
import hashlib
import socket
import ssl
import time
from dataclasses import dataclass

import aiohttp
from aiohttp.abc import AbstractResolver, ResolveResult

_BLOCK = 64 * 1024


@dataclass(frozen=True, slots=True)
class Fetched:
    """*failed*: ``""``, or tls (the certificate), timeout, network, status (*status* says which), size."""

    failed: str = ""
    status: int = 0
    size: int = 0
    sha256: str = ""
    seconds: float = 0.0


@dataclass(frozen=True, slots=True)
class Answer:
    """*failed*: ``""`` (whatever the *status*), or tls, timeout, network, size. A redirect is not
    followed: *location* is where it leads."""

    failed: str = ""
    status: int = 0
    location: str = ""
    body: bytes = b""


class _Via(AbstractResolver):
    """Every name is at *address*."""

    def __init__(self, address: str) -> None:
        self.address = address

    async def resolve(self, host: str, port: int = 0, family: socket.AddressFamily = socket.AF_INET) -> list[ResolveResult]:
        found = await asyncio.get_running_loop().getaddrinfo(self.address, port, type=socket.SOCK_STREAM, family=family)
        return [ResolveResult(hostname=host, host=str(address[0]), port=port, family=af, proto=proto, flags=socket.AI_NUMERICHOST)
                for af, _, proto, _, address in found]

    async def close(self) -> None:
        return None


def _why(error: Exception) -> str:
    if isinstance(error, aiohttp.ClientConnectorCertificateError | aiohttp.ClientConnectorSSLError | ssl.SSLError):
        return "tls"
    return "timeout" if isinstance(error, TimeoutError) else "network"


def _session(via: str | None, seconds: float, user_agent: str, context: ssl.SSLContext | None) -> aiohttp.ClientSession:
    connector = aiohttp.TCPConnector(resolver=_Via(via) if via else None, ssl=context if context is not None else True)
    return aiohttp.ClientSession(connector=connector, timeout=aiohttp.ClientTimeout(total=seconds), headers={"User-Agent": user_agent})


async def ask(
    url: str, *, via: str | None = None, seconds: float, max_bytes: int, user_agent: str, context: ssl.SSLContext | None = None,
) -> Answer:
    """GET *url* and keep the body of a 200. *via*: connect there. Never raises."""
    try:
        async with _session(via, seconds, user_agent, context) as session, session.get(url, allow_redirects=False) as response:
            location = response.headers.get("Location", "")[:500]
            body = b""
            if response.status == 200:
                async for block in response.content.iter_chunked(_BLOCK):
                    body += block
                    if len(body) > max_bytes:
                        return Answer("size", 200)
            return Answer("", response.status, location, body)
    except (aiohttp.ClientError, OSError, ValueError) as exc:
        return Answer(_why(exc))


async def fetch(
    url: str, *, via: str | None = None, seconds: float, max_bytes: int, user_agent: str, context: ssl.SSLContext | None = None,
) -> Fetched:
    """GET *url*, its body counted and hashed, not kept. *via*: connect there. Never raises."""
    began = time.monotonic()
    digest, size = hashlib.sha256(), 0
    try:
        async with _session(via, seconds, user_agent, context) as session, session.get(url, allow_redirects=False) as response:
            if response.status != 200:
                return Fetched("status", response.status, seconds=time.monotonic() - began)
            async for block in response.content.iter_chunked(_BLOCK):
                size += len(block)
                if size > max_bytes:
                    return Fetched("size", 200, size, seconds=time.monotonic() - began)
                digest.update(block)
    except (aiohttp.ClientError, OSError, ValueError) as exc:
        return Fetched(_why(exc), seconds=time.monotonic() - began)
    return Fetched("", 200, size, digest.hexdigest(), time.monotonic() - began)
