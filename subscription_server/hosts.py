"""Which host the subscriptions are fetched through, per day (docs/domain-change.md).

«🌐 Смена домена» moves the subscription's host (``HYSTERIA2_SNI``) to the new domain, but a
subscription URL a client imported keeps the host it was imported with until its user adds
it again — and after «Завершить» the old host's certificate name is gone, so such a
subscription stops refreshing. To tell when that is safe, the endpoint counts, per local day
and per ``Host`` of the request, the subscriptions it served: the token's log fingerprint
(:func:`subscription_server.server.token_fingerprint` — 12 hex of SHA-256, never the token),
each once.

The counts go to ``$RUNTIME_DIRECTORY/hosts.json`` (systemd sets the variable for the unit's
``RuntimeDirectory=``, ``/run/vpn-bot-subscription``, 0700, the bot's own user): the bot
reads the file and keeps what it saw in its database, so a restart of the endpoint (which
empties the directory) loses at most what the bot has not read yet. Written atomically, at
most once a minute and when the process stops. Without the variable (a test, a run by hand)
nothing is counted.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

logger = logging.getLogger(__name__)

HOSTS_FILE_NAME = "hosts.json"
FLUSH_EVERY_SECONDS = 60.0
KEEP_DAYS = 3
MAX_HOSTS = 16
MAX_PER_HOST = 20_000
# A subscription is imported with ONE host (two around a domain change, a hub's in
# the fallback mode), so this many is plenty — and keeps one token that cycles junk
# Host headers from taking all MAX_HOSTS slots of the day before the real host is
# counted (audit Z10-014).
MAX_HOSTS_PER_FINGERPRINT = 4
_HOST_RE = re.compile(r"^[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?$")


def hosts_file_from_env(environ: dict[str, str] | None = None) -> Path | None:
    """``$RUNTIME_DIRECTORY/hosts.json`` (its first entry), or None outside the unit."""
    value = (os.environ if environ is None else environ).get("RUNTIME_DIRECTORY", "")
    first = value.split(":", 1)[0].strip()
    return Path(first) / HOSTS_FILE_NAME if first.startswith("/") else None


def request_host(raw: str | None) -> str | None:
    """The request's ``Host`` without its port, lower-case; None for anything odd."""
    text = (raw or "").strip().lower()
    if text.startswith("["):
        return None  # an IPv6 literal: not a name of the domain
    name = text.rsplit(":", 1)[0] if text.count(":") == 1 else text
    name = name.rstrip(".")
    return name if _HOST_RE.match(name) else None


class HostCounter:
    def __init__(
        self,
        path: Path,
        *,
        clock: Callable[[], float] = time.time,
        flush_every: float = FLUSH_EVERY_SECONDS,
    ) -> None:
        self.path = path
        self.clock = clock
        self.flush_every = flush_every
        self.days: dict[str, dict[str, set[str]]] = {}
        self._last_flush = 0.0
        self._dirty = False

    def record(self, host: str | None, fingerprint: str) -> None:
        """One served subscription: *fingerprint* fetched through *host* today."""
        name = request_host(host)
        if name is None:
            return
        day = time.strftime("%Y-%m-%d", time.localtime(self.clock()))
        per_day = self.days.setdefault(day, {})
        if name not in per_day and (
            len(per_day) >= MAX_HOSTS
            or sum(fingerprint in seen for seen in per_day.values()) >= MAX_HOSTS_PER_FINGERPRINT
        ):
            return
        seen = per_day.setdefault(name, set())
        if fingerprint not in seen and len(seen) < MAX_PER_HOST:
            seen.add(fingerprint)
            self._dirty = True
        for old in sorted(self.days)[:-KEEP_DAYS]:
            del self.days[old]
        if self._dirty and self.clock() - self._last_flush >= self.flush_every:
            self.flush()

    def snapshot(self) -> dict[str, object]:
        return {
            "version": 1,
            "updated": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(self.clock())),
            "days": {day: {name: sorted(fps) for name, fps in sorted(hosts.items())}
                     for day, hosts in sorted(self.days.items())},
        }

    def flush(self) -> None:
        """Write the file (atomically, 0600). Never raises: counting must not cost a
        subscription its answer."""
        self._last_flush = self.clock()
        try:
            data = json.dumps(self.snapshot(), sort_keys=True).encode("utf-8")
            fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), prefix=f".{self.path.name}.")
            try:
                os.fchmod(fd, 0o600)
                with os.fdopen(fd, "wb") as fh:
                    fh.write(data)
                os.replace(tmp, self.path)
            except BaseException:
                with contextlib.suppress(OSError):
                    os.unlink(tmp)
                raise
            self._dirty = False
        except OSError as exc:
            logger.warning("subscription: the host counter could not be written (%s)", type(exc).__name__)
