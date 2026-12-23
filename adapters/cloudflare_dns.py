"""The bot's DNS: the Cloudflare API, DNS-over-HTTPS and the API token's file.

docs/relay.md «Режим фолбэка (hub)». Three small pieces, all behind one injectable
HTTP transport so the tests never leave the process:

* :class:`CloudflareDns` — the Cloudflare API v4 calls the bot needs: verify the
  token, find the zone of a name (``GET /zones?name=`` walking up its labels — this
  works with a token that has nothing but «Zone · DNS · Edit» on that zone), list the
  zones the token sees and their records page by page, read / create / patch / delete
  a record of the editable types (:data:`EDITABLE_TYPES`; services/dns.py is THE layer
  over this one), and the A-record writes of the bot's own names: every one of those
  sets ``proxied=false`` and ``ttl=60`` — a proxied (orange) record would send the VPN
  to Cloudflare's HTTP proxy, and a long TTL would keep clients on the old address.
  HTTP 429 (Cloudflare's rate limit) is waited out — its ``Retry-After``, else 1, 2, 4
  s — up to :data:`RATE_LIMIT_TRIES` requests; any other failure is a
  :class:`DnsApiError` carrying Cloudflare's own ``code: message`` text.
* :func:`doh_resolve_a` — what public resolvers answer for a name RIGHT NOW, asked
  over DNS-over-HTTPS (JSON API of cloudflare-dns.com and dns.google). Never the
  system resolver: the host's own cache (and its TTL) says nothing about clients.
* :class:`CloudflareTokenFile` — the token (ONE per bot: the fallback mode, the
  bot's DNS records and the certificate's DNS-01 all use it — root's vpn-bot-cert
  reads this same file), one line in a 0600 file owned by the
  bot (the checks of the relay SSH key and the TOTP key: a regular file, no
  symlink, private to the bot's uid). It is entered in the admin panel only — no
  ``.env``, no CLI — and registered with :func:`utils.redact.register_secret`
  whenever it is read or written, so no log line or audit record can carry it.

The token never leaves this module except in the ``Authorization`` header.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import stat
from collections.abc import Awaitable, Callable, Mapping, Sequence
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Generic, Protocol, TypeVar
from urllib.parse import quote

import aiohttp

from config import validators
from utils.redact import forget_secret, redact_value, register_secret

logger = logging.getLogger(__name__)

CLOUDFLARE_API = "https://api.cloudflare.com/client/v4"
# The TTL of every record the bot writes: a switch reaches clients within a minute.
FAILOVER_TTL = 60
TOKEN_DIR = Path("/etc/vpn-bot/dns_failover")
TOKEN_FILE = TOKEN_DIR / "cloudflare_token"
# Cloudflare API tokens are 40 URL-safe characters today; leave room for a longer
# format, refuse anything that could not be one (a pasted sentence, a key file).
_TOKEN_RE = re.compile(r"[A-Za-z0-9_.-]{20,200}")
_MAX_TOKEN_FILE_BYTES = 1024
_MAX_BODY_BYTES = 1024 * 1024
# The public resolvers asked over DoH (JSON API, RFC 8484's JSON flavour).
DOH_RESOLVERS: tuple[tuple[str, str], ...] = (
    ("cloudflare", "https://cloudflare-dns.com/dns-query"),
    ("google", "https://dns.google/resolve"),
)
_DNS_TYPE_A = 1
# HTTP 429: Cloudflare's rate limit (1200 requests / 5 min per user). Waited out —
# Retry-After when it says how long, else 1, 2, 4 s — each pause at most
# RATE_LIMIT_MAX_WAIT, at most RATE_LIMIT_TRIES requests in all (≤ a minute of waiting).
RATE_LIMIT_TRIES = 4
RATE_LIMIT_MAX_WAIT = 20.0
# The record types the bot creates and edits; every other type is shown read-only.
EDITABLE_TYPES: tuple[str, ...] = ("A", "AAAA", "CNAME", "TXT", "MX")
# The types Cloudflare can proxy (the «orange cloud»).
PROXIABLE_TYPES = frozenset({"A", "AAAA", "CNAME"})
# ``ttl: 1`` is Cloudflare's «Auto» (and the only TTL of a proxied record).
AUTO_TTL = 1
# Cloudflare's own page-size limits: zones 5-50 a page, records up to 5000 (asked for fewer).
MAX_ZONES_PER_PAGE = 50
MAX_RECORDS_PER_PAGE = 100


class DnsApiError(RuntimeError):
    """The DNS API refused or failed a request. The message is redacted at
    construction (it may be cut further down the line, and a cut secret no longer
    matches any pattern)."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(redact_value(message))
        self.status = status


class DnsTokenMissing(DnsApiError):
    """No API token is stored (or it cannot be read)."""


class DnsZoneNotFound(DnsApiError):
    """The token sees no zone a name belongs to (not an API failure: the answer was empty)."""


# ── transport ─────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class HttpReply:
    status: int
    # The parsed JSON body; None when the body is not JSON.
    body: object
    # The seconds of a ``Retry-After`` header (an HTTP-date or no header: None).
    retry_after: float | None = None


def retry_after_seconds(value: str | None) -> float | None:
    """``Retry-After: 7`` → 7.0; an HTTP-date, a negative or absurd value → None."""
    if not value:
        return None
    try:
        seconds = float(value.strip())
    except ValueError:
        return None
    return seconds if math.isfinite(seconds) and 0 <= seconds <= 3600 else None


class HttpTransport(Protocol):
    async def __call__(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str],
        params: Mapping[str, str] | None = None,
        json_body: Mapping[str, object] | None = None,
        timeout: float,
    ) -> HttpReply: ...


async def aiohttp_transport(
    method: str,
    url: str,
    *,
    headers: Mapping[str, str],
    params: Mapping[str, str] | None = None,
    json_body: Mapping[str, object] | None = None,
    timeout: float,
) -> HttpReply:
    """One HTTPS request with aiohttp (certificate verified, no redirects, bounded body)."""
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session:
            async with session.request(
                method,
                url,
                headers=dict(headers),
                params=dict(params) if params else None,
                json=dict(json_body) if json_body is not None else None,
                allow_redirects=False,
            ) as response:
                status = response.status
                retry_after = retry_after_seconds(response.headers.get("Retry-After"))
                raw = b""
                while len(raw) <= _MAX_BODY_BYTES:
                    chunk = await response.content.read(64 * 1024)
                    if not chunk:
                        break
                    raw += chunk
    except (aiohttp.ClientError, TimeoutError, OSError) as exc:
        raise DnsApiError(f"{method} {url.split('?', 1)[0]}: {type(exc).__name__}: {exc}") from None
    if len(raw) > _MAX_BODY_BYTES:
        raise DnsApiError(f"{method} {url.split('?', 1)[0]}: answer too large", status=status)
    try:
        body: object = json.loads(raw.decode("utf-8")) if raw else None
    except (UnicodeDecodeError, ValueError):
        body = None
    return HttpReply(status=status, body=body, retry_after=retry_after)


# ── Cloudflare API ────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class DnsZone:
    id: str
    name: str
    # Cloudflare's status of the zone (active, pending, …); "" where it was not asked.
    status: str = ""


@dataclass(frozen=True, slots=True)
class DnsRecord:
    id: str
    type: str
    name: str
    content: str
    proxied: bool
    ttl: int
    # An MX record's priority (None for every other type).
    priority: int | None = None


T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class Page(Generic[T]):
    """One page of a Cloudflare list (``result_info``): its items, its number (from
    1), how many pages and items there are in all."""

    items: tuple[T, ...]
    page: int
    total_pages: int
    total_count: int


@dataclass(frozen=True, slots=True)
class RecordSpec:
    """A record as it is sent to Cloudflare (create, or patch every field). Checked by
    services/dns.py before it gets here; :meth:`body` refuses a type the bot does not edit."""

    type: str
    name: str
    content: str
    ttl: int = AUTO_TTL
    proxied: bool = False
    priority: int | None = None

    def body(self) -> dict[str, object]:
        if self.type not in EDITABLE_TYPES:
            raise DnsApiError(f"DNS API: the bot does not write {self.type} records")
        body: dict[str, object] = {"type": self.type, "name": self.name.lower(), "content": self.content, "ttl": self.ttl}
        if self.type in PROXIABLE_TYPES:
            body["proxied"] = self.proxied
        if self.type == "MX":
            body["priority"] = 10 if self.priority is None else self.priority
        return body


def _record(data: object) -> DnsRecord:
    if not isinstance(data, dict):
        raise DnsApiError("DNS API: a record is not an object")
    try:
        return DnsRecord(
            id=str(data["id"]),
            type=str(data["type"]),
            name=str(data["name"]).lower(),
            content=str(data["content"]),
            proxied=bool(data.get("proxied", False)),
            ttl=int(data.get("ttl", 0)),
            priority=None if data.get("priority") is None else int(data["priority"]),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise DnsApiError(f"DNS API: a malformed record ({type(exc).__name__})") from None


def _zone(data: object) -> DnsZone:
    if not isinstance(data, dict):
        raise DnsApiError("DNS API: a zone is not an object")
    zone_id, name = data.get("id"), data.get("name")
    if not isinstance(zone_id, str) or not zone_id or not isinstance(name, str) or not name:
        raise DnsApiError("DNS API: a malformed zone")
    return DnsZone(id=zone_id, name=name.lower(), status=str(data.get("status") or ""))


def _page(body: Mapping[str, Any], parse: Callable[[object], T], page: int) -> Page[T]:
    result = body.get("result")
    if not isinstance(result, list):
        raise DnsApiError("DNS API: the list is not a list")
    items = tuple(parse(item) for item in result)
    info = body.get("result_info")
    info = info if isinstance(info, dict) else {}
    total_pages = _count(info.get("total_pages"), 1)
    total_count = _count(info.get("total_count"), len(items))
    return Page(items=items, page=_count(info.get("page"), page), total_pages=max(total_pages, 1), total_count=total_count)


def _count(value: object, default: int) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 10**9 else default


def zone_candidates(name: str) -> list[str]:
    """``a.b.example.net`` → ``a.b.example.net``, ``b.example.net``, ``example.net``."""
    labels = name.lower().rstrip(".").split(".")
    return [".".join(labels[i:]) for i in range(len(labels) - 1)]


class CloudflareDns:
    """The Cloudflare API v4 calls of the fallback mode. *token* is asked for on
    every call (the admin may replace it at any time)."""

    def __init__(
        self,
        token: Callable[[], str],
        *,
        transport: HttpTransport | None = None,
        base_url: str = CLOUDFLARE_API,
        timeout: float = 15.0,
        sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self._token = token
        self._transport: HttpTransport = transport or aiohttp_transport
        self._base = base_url.rstrip("/")
        self._timeout = timeout
        self._sleep: Callable[[float], Awaitable[None]] = sleep or asyncio.sleep

    def with_token(self, token: str) -> CloudflareDns:
        """The same API with another token (to check a new one before storing it)."""
        return CloudflareDns(
            lambda: token, transport=self._transport, base_url=self._base, timeout=self._timeout, sleep=self._sleep,
        )

    async def _call(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str] | None = None,
        json_body: Mapping[str, object] | None = None,
    ) -> Any:
        return (await self._request(method, path, params=params, json_body=json_body)).get("result")

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str] | None = None,
        json_body: Mapping[str, object] | None = None,
    ) -> dict[str, Any]:
        """One API request — repeated while Cloudflare answers 429 (the module docstring) —
        and its whole JSON body; a failure is a :class:`DnsApiError` with Cloudflare's text."""
        token = self._token()
        for attempt in range(1, RATE_LIMIT_TRIES + 1):
            reply = await self._transport(
                method,
                f"{self._base}{path}",
                headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                params=params,
                json_body=json_body,
                timeout=self._timeout,
            )
            if reply.status != 429 or attempt == RATE_LIMIT_TRIES:
                break
            pause = reply.retry_after if reply.retry_after is not None else float(2 ** (attempt - 1))
            pause = min(max(pause, 0.5), RATE_LIMIT_MAX_WAIT)
            logger.info(
                "DNS API %s %s: rate limited (HTTP 429), try %d of %d in %.1f s",
                method, path.split("?", 1)[0], attempt + 1, RATE_LIMIT_TRIES, pause,
            )
            await self._sleep(pause)
        body = reply.body if isinstance(reply.body, dict) else {}
        if reply.status >= 400 or not body.get("success", False):
            raw_errors = body.get("errors")
            errors: list[Any] = raw_errors if isinstance(raw_errors, list) else []
            detail = "; ".join(
                f"{e.get('code', '?')}: {e.get('message', '')}" for e in errors if isinstance(e, dict)
            )
            raise DnsApiError(
                f"DNS API {method} {path.split('?', 1)[0]}: HTTP {reply.status}"
                + (f" — {detail[:300]}" if detail else ""),
                status=reply.status,
            )
        return body

    async def verify_token(self) -> str:
        """``GET /user/tokens/verify``: the token's status ("active" when usable)."""
        result = await self._call("GET", "/user/tokens/verify")
        return str(result.get("status", "")) if isinstance(result, dict) else ""

    async def find_zone(self, name: str) -> DnsZone:
        """The zone *name* belongs to — the longest suffix the token can see."""
        for candidate in zone_candidates(name):
            result = await self._call("GET", "/zones", params={"name": candidate})
            if isinstance(result, list):
                for zone in result:
                    if isinstance(zone, dict) and str(zone.get("name", "")).lower() == candidate:
                        zone_id = zone.get("id")
                        if not isinstance(zone_id, str) or not zone_id:
                            raise DnsApiError(f"DNS API: the zone {candidate} has no id")
                        return DnsZone(id=zone_id, name=candidate)
        raise DnsZoneNotFound(f"DNS API: no zone of {name} is visible to the token")

    async def list_zones(self, page: int = 1, per_page: int = 20) -> Page[DnsZone]:
        """One page of the zones the token sees (by name)."""
        per_page = min(max(per_page, 5), MAX_ZONES_PER_PAGE)
        body = await self._request(
            "GET", "/zones",
            params={"page": str(max(page, 1)), "per_page": str(per_page), "order": "name", "direction": "asc"},
        )
        return _page(body, _zone, page)

    async def get_zone(self, zone_id: str) -> DnsZone:
        return _zone(await self._call("GET", f"/zones/{quote(zone_id, safe='')}"))

    async def list_records(
        self, zone_id: str, page: int = 1, per_page: int = 20, *, rtype: str | None = None, name: str | None = None,
    ) -> Page[DnsRecord]:
        """One page of a zone's records (every type unless *rtype*), by name."""
        params = {
            "page": str(max(page, 1)), "per_page": str(min(max(per_page, 5), MAX_RECORDS_PER_PAGE)),
            "order": "name", "direction": "asc",
        }
        if rtype:
            params["type"] = rtype
        if name:
            params["name"] = name.lower()
        body = await self._request("GET", f"/zones/{quote(zone_id, safe='')}/dns_records", params=params)
        return _page(body, _record, page)

    async def get_record(self, zone_id: str, record_id: str) -> DnsRecord:
        return _record(await self._call(
            "GET", f"/zones/{quote(zone_id, safe='')}/dns_records/{quote(record_id, safe='')}",
        ))

    async def create_record(self, zone_id: str, spec: RecordSpec) -> DnsRecord:
        return _record(await self._call("POST", f"/zones/{quote(zone_id, safe='')}/dns_records", json_body=spec.body()))

    async def update_record(self, zone_id: str, record_id: str, spec: RecordSpec) -> DnsRecord:
        """Every field of *spec* patched onto the record (its type included: Cloudflare
        refuses a change of type — the bot never asks for one)."""
        return _record(await self._call(
            "PATCH", f"/zones/{quote(zone_id, safe='')}/dns_records/{quote(record_id, safe='')}",
            json_body=spec.body(),
        ))

    async def records(self, zone_id: str, name: str, rtype: str = "A") -> list[DnsRecord]:
        result = await self._call(
            "GET", f"/zones/{quote(zone_id, safe='')}/dns_records",
            params={"type": rtype, "name": name.lower(), "per_page": "100"},
        )
        if not isinstance(result, list):
            raise DnsApiError("DNS API: the record list is not a list")
        return [record for record in map(_record, result) if record.name == name.lower() and record.type == rtype]

    async def create_a(self, zone_id: str, name: str, ipv4: str) -> DnsRecord:
        _require_ipv4(ipv4)
        return _record(
            await self._call(
                "POST", f"/zones/{quote(zone_id, safe='')}/dns_records",
                json_body={"type": "A", "name": name.lower(), "content": ipv4, "ttl": FAILOVER_TTL, "proxied": False},
            )
        )

    async def update_a(self, zone_id: str, record_id: str, ipv4: str) -> DnsRecord:
        _require_ipv4(ipv4)
        return _record(
            await self._call(
                "PATCH", f"/zones/{quote(zone_id, safe='')}/dns_records/{quote(record_id, safe='')}",
                json_body={"content": ipv4, "ttl": FAILOVER_TTL, "proxied": False},
            )
        )

    async def create_txt(self, zone_id: str, name: str, content: str) -> DnsRecord:
        """A TXT record (the token check's probe — services/dns.py — creates one and deletes it)."""
        return _record(
            await self._call(
                "POST", f"/zones/{quote(zone_id, safe='')}/dns_records",
                json_body={"type": "TXT", "name": name.lower(), "content": content, "ttl": FAILOVER_TTL},
            )
        )

    async def delete_record(self, zone_id: str, record_id: str) -> None:
        await self._call("DELETE", f"/zones/{quote(zone_id, safe='')}/dns_records/{quote(record_id, safe='')}")


def _require_ipv4(value: str) -> None:
    if validators.ipv4_address(value) is None:
        raise DnsApiError(f"not an IPv4 address: {value!r}")


# ── DNS over HTTPS ────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class DohAnswer:
    """What one public resolver answers for a name's A record."""

    resolver: str
    addresses: tuple[str, ...]
    # The smallest TTL of the answer; None when there is none.
    ttl: int | None = None
    # Set when the resolver could not be asked or answered with an error rcode.
    error: str | None = None


async def doh_resolve_a(
    name: str,
    *,
    transport: HttpTransport | None = None,
    resolvers: Sequence[tuple[str, str]] = DOH_RESOLVERS,
    timeout: float = 10.0,
) -> list[DohAnswer]:
    """Ask every resolver of *resolvers* for the A record of *name* over DoH."""
    send = transport or aiohttp_transport
    answers: list[DohAnswer] = []
    for label, url in resolvers:
        try:
            reply = await send(
                "GET", url, headers={"Accept": "application/dns-json"},
                params={"name": name, "type": "A"}, timeout=timeout,
            )
        except DnsApiError as exc:
            answers.append(DohAnswer(resolver=label, addresses=(), error=str(exc)))
            continue
        answers.append(_doh_answer(label, reply))
    return answers


def _doh_answer(label: str, reply: HttpReply) -> DohAnswer:
    body = reply.body
    if reply.status != 200 or not isinstance(body, dict):
        return DohAnswer(resolver=label, addresses=(), error=f"HTTP {reply.status}")
    rcode = body.get("Status")
    if rcode != 0:
        return DohAnswer(resolver=label, addresses=(), error="NXDOMAIN" if rcode == 3 else f"rcode {rcode}")
    addresses: list[str] = []
    ttls: list[int] = []
    for item in body.get("Answer") or []:
        if not isinstance(item, dict) or item.get("type") != _DNS_TYPE_A:
            continue
        data = str(item.get("data", ""))
        if validators.ipv4_address(data) is not None and data not in addresses:
            addresses.append(data)
            ttl = item.get("TTL")
            if isinstance(ttl, int):
                ttls.append(ttl)
    return DohAnswer(resolver=label, addresses=tuple(sorted(addresses)), ttl=min(ttls) if ttls else None)


# ── the token's file ──────────────────────────────────────────────────────────


def valid_token(value: str) -> bool:
    return bool(_TOKEN_RE.fullmatch(value))


class CloudflareTokenFile:
    """The API token in ``path`` (0600, the bot's own), registered for redaction."""

    def __init__(self, path: Path = TOKEN_FILE) -> None:
        self.path = path

    def exists(self) -> bool:
        return os.path.lexists(self.path)

    def load(self) -> str:
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError:
            raise DnsTokenMissing("no DNS API token is stored") from None
        except OSError as exc:
            raise DnsTokenMissing(f"the DNS API token file cannot be opened: {type(exc).__name__}") from None
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_size > _MAX_TOKEN_FILE_BYTES:
                raise DnsTokenMissing("the DNS API token file is not a regular file")
            if os.name == "posix" and (st.st_uid != os.geteuid() or st.st_mode & 0o077):
                logger.warning(
                    "DNS API token %s: owner %s mode %o is not private to uid %s",
                    self.path, st.st_uid, st.st_mode & 0o777, os.geteuid(),
                )
                raise DnsTokenMissing("the DNS API token file is not private")
            raw = os.read(fd, _MAX_TOKEN_FILE_BYTES + 1)
        finally:
            os.close(fd)
        token = raw.decode("ascii", errors="replace").strip()
        if not valid_token(token):
            raise DnsTokenMissing("the DNS API token file is damaged")
        register_secret(token)
        return token

    def save(self, token: str) -> None:
        """Replace the token atomically (a temporary 0600 file renamed over it)."""
        if not valid_token(token):
            raise ValueError("not a DNS API token")
        register_secret(token)
        directory = self.path.parent
        try:
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            tmp = directory / f".{self.path.name}.tmp"
            with contextlib.suppress(FileNotFoundError):
                os.unlink(tmp)
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            try:
                try:
                    data = token.encode("ascii") + b"\n"
                    if os.write(fd, data) != len(data):
                        raise OSError("a short write")
                    os.fsync(fd)
                finally:
                    os.close(fd)
                os.replace(tmp, self.path)
            except BaseException:
                # Never left behind: it holds (part of) the token.
                with contextlib.suppress(OSError):
                    os.unlink(tmp)
                raise
            # The rename itself survives a crash: the directory's entry is on disk.
            with contextlib.suppress(OSError):
                dir_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(dir_fd)
                finally:
                    os.close(dir_fd)
        except OSError as exc:
            logger.warning("DNS API token %s cannot be written: %s", self.path, type(exc).__name__)
            raise DnsTokenMissing(f"the DNS API token cannot be written: {type(exc).__name__}") from None

    def delete(self) -> bool:
        """Remove the token; False when there was none."""
        try:
            old = self.load()
        except DnsTokenMissing:
            old = None
        try:
            os.unlink(self.path)
        except FileNotFoundError:
            return False
        if old is not None:
            forget_secret(old)
        return True


def fingerprint(token: str) -> str:
    """A short, non-reversible tag of the token for the audit and the screen."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:8]


Resolve = Callable[[str], Awaitable[list[DohAnswer]]]
