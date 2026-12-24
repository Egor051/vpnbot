"""Which names the subscription's certificate covers (docs/certificate.md).

A client gets an address of the subscription only when the certificate it will see there is
accepted for that name: the backup address through an internal relay
(services/relay_failover.py), the hub's ``fallback-url`` (subscription_server/render.py).

The answer is the certificate itself, SUBSCRIPTION_TLS_CERT — the very file the endpoint
serves, whoever issued it. It is read again whenever the file changes (a renewal by cron too),
and its names are kept in ``schema_meta``: while the file cannot be read, the last answer
stands. Nothing known at all is None, never «covered».
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from adapters.shell_runner import ShellRunner
from repositories.failover import FailoverRepository
from services.errors import ServiceError
from utils.dns_names import covers, is_dns_name

if TYPE_CHECKING:
    from services.cert import CertService

logger = logging.getLogger(__name__)

READ_TIMEOUT = 15.0
MAX_SAN = 100  # what a public CA puts in one certificate
_DNS_ENTRY = re.compile(r"DNS:([^\s,]+)")
# The offer of a wildcard: looked at once in this many seconds, first a while after the start.
OFFER_SECONDS = 6 * 3600.0
OFFER_DELAY_SECONDS = 600.0
META_OFFERED = "cert_wildcard_offered"


class CertCoverage:
    def __init__(self, *, path: Path | None, repo: FailoverRepository, shell: ShellRunner) -> None:
        self.path = path
        self.repo = repo
        self.shell = shell
        # None: no certificate was ever read.
        self.names: tuple[str, ...] | None = None
        self._read_at: tuple[int, int, int] | None = None

    def covers(self, host: str) -> bool | None:
        return None if self.names is None else covers(self.names, host)

    async def refresh(self) -> bool:
        """Read the certificate again if its file changed. True: the names are others now."""
        before = self.names
        if self.names is None:
            self.names = await self.repo.cert_names()
        stamp = await asyncio.to_thread(self._stamp)
        if stamp is not None and stamp != self._read_at and (found := await self._read()) is not None:
            self._read_at = stamp
            if found != self.names:
                await self.repo.set_cert_names(found)
                self.names = found
        return self.names != before

    def _stamp(self) -> tuple[int, int, int] | None:
        try:
            st = os.stat(self.path) if self.path is not None else None
        except OSError as exc:
            logger.warning("The subscription's certificate cannot be read (%s): its last known names stand", type(exc).__name__)
            return None
        return (st.st_ino, st.st_mtime_ns, st.st_size) if st is not None else None

    async def _read(self) -> tuple[str, ...] | None:
        try:
            result = await self.shell.run(
                ["openssl", "x509", "-in", str(self.path), "-noout", "-ext", "subjectAltName"], timeout=READ_TIMEOUT)
        except Exception as exc:
            logger.warning("The subscription's certificate was not read (%s): its last known names stand", type(exc).__name__)
            return None
        names = (n.lower() for n in _DNS_ENTRY.findall(result.stdout or ""))
        found = tuple(n for n in dict.fromkeys(names) if is_dns_name(n, wildcard=True))[:MAX_SAN]
        if result.returncode != 0 or not found:
            logger.warning("The subscription's certificate names no DNS name (openssl exit %s): its last known names stand",
                           result.returncode)
            return None
        return found


class MetaStore(Protocol):
    async def get_meta(self, key: str) -> str | None: ...

    async def set_meta(self, key: str, value: str) -> None: ...


class WildcardOffer:
    """A certificate without ``*.<domain>``: the superadmins are offered the reissue ONCE per
    domain. Nothing is issued without their button, plan and confirmation."""

    def __init__(self, *, cert: CertService, store: MetaStore, monotonic: Callable[[], float]) -> None:
        self.cert = cert
        self.store = store
        self._monotonic = monotonic
        self._next = monotonic() + OFFER_DELAY_SECONDS
        # Raises when no admin received it: it is then offered again (bot/app.py).
        self.notify: Callable[[str, str], Awaitable[None]] | None = None

    async def tick(self) -> bool:
        """A tick hook of the wizard's monitor; it never asks for the short interval."""
        if self.notify is not None and self._monotonic() >= self._next:
            self._next = self._monotonic() + OFFER_SECONDS
            try:
                await self._offer()
            except ServiceError as exc:
                logger.info("The wildcard certificate was not offered: %s", exc)
        return False

    async def _offer(self) -> None:
        if not self.cert.dns.token_set() or not self.cert.installed():
            return
        status = await self.cert.read()
        wildcard = status.missing_wildcard
        if wildcard is None or await self.store.get_meta(META_OFFERED) == wildcard:
            return
        assert self.notify is not None
        await self.notify(wildcard.removeprefix("*."), wildcard)
        await self.store.set_meta(META_OFFERED, wildcard)
