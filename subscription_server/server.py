
import asyncio
import hashlib
import hmac
import ipaddress
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from contextlib import suppress

from aiohttp import hdrs, web
from aiohttp.typedefs import Handler

from bot.rate_limit import RateLimitExceeded, RateLimiter
from models.dto import Relay
from repositories.devices import FILE_NAME, DeviceStore, Places
from services.geo_files import FILE_NAMES
from subscription_server.config import SubscriptionConfig
from subscription_server.devices import DeviceDesk
from subscription_server.formats import Format, format_for
from subscription_server.geo import CHECK_USER_AGENT, DownloadCounter, GeoFileResponse, GeoShelf
from subscription_server.hosts import HostCounter, hosts_file_from_env
from subscription_server.page import HEADERS as PAGE_HEADERS
from subscription_server.page import is_browser, render_page
from subscription_server.render import SubscriptionRenderError, page_address, render_subscription
from subscription_server.store import BundleStoreUnavailable, ReadOnlyBundleStore

logger = logging.getLogger(__name__)

# (host, port, timeout seconds) -> did a TCP connection open. Only ever called with
# the probing relay's own address (see _relay_ssh_probe_handler).
ProbeConnect = Callable[[str, int, float], Awaitable[bool]]

_STORE_KEY: web.AppKey[ReadOnlyBundleStore] = web.AppKey("subscription_store", ReadOnlyBundleStore)
_CONFIG_KEY: web.AppKey[SubscriptionConfig] = web.AppKey("subscription_config", SubscriptionConfig)
_LIMITER_KEY: web.AppKey[RateLimiter] = web.AppKey("subscription_limiter", RateLimiter)
# Wall clock (unix seconds) the renderer reads once per response — only the
# rotating spiderX of bundle children depends on it. Injectable for tests.
_CLOCK_KEY: web.AppKey[Callable[[], float]] = web.AppKey("subscription_clock")
# The devices of the subscriptions and their places (subscription_server/devices.py).
_DEVICES_KEY: web.AppKey[DeviceDesk] = web.AppKey("subscription_devices", DeviceDesk)
# The TCP connect of POST /relay/ssh-probe. Injectable for tests (every test client
# is 127.0.0.1, which the handler refuses to connect to).
_PROBE_CONNECT_KEY: web.AppKey[ProbeConnect] = web.AppKey("relay_probe_connect")
# Which host each served subscription came through (subscription_server/hosts.py); None
# outside the unit (no RuntimeDirectory to write to).
_HOSTS_KEY: web.AppKey[HostCounter | None] = web.AppKey("subscription_hosts")
# The geo files of the routing rules (subscription_server/geo.py); None: this process gives none.
_GEO_KEY: web.AppKey[GeoShelf | None] = web.AppKey("geo_shelf")
_GEO_COUNTER_KEY: web.AppKey[DownloadCounter | None] = web.AppKey("geo_counter")


class _HubNetworks:
    """The source IPs of every relay whose place is known, in Russia or abroad
    (docs/failover.md), cached for :attr:`ttl` seconds.

    The rate limiter asks on every ``GET /sub`` BEFORE anything else, and that check
    exists to keep a flood away from the database — so it must not read the database
    per request. A relay added or removed in the panel is picked up within ``ttl``; a
    failed read keeps the previous set (fails toward the per-peer limit it had).
    """

    def __init__(self, ttl: float = 30.0, clock: Callable[[], float] = time.monotonic) -> None:
        self.ttl = ttl
        self._clock = clock
        self._networks: tuple[ipaddress.IPv4Network, ...] = ()
        self._expires: float | None = None
        # Single flight: when the cache expires under load, ONE request reads the
        # table and the others wait for it instead of queueing reads of their own
        # in front of the store's lock (each before the rate limit could refuse it).
        self._refresh = asyncio.Lock()

    def _stale(self) -> bool:
        return self._expires is None or self._clock() >= self._expires

    async def get(self, store: ReadOnlyBundleStore) -> tuple[ipaddress.IPv4Network, ...]:
        if self._stale():
            async with self._refresh:
                if self._stale():
                    try:
                        self._networks = (await store.load_relays()).shared_networks
                    except BundleStoreUnavailable:
                        pass
                    self._expires = self._clock() + self.ttl
        return self._networks


_HUB_NETWORKS_KEY: web.AppKey[_HubNetworks] = web.AppKey("hub_networks", _HubNetworks)


class _HubMissBudget:
    """A budget for the token misses of each hub and relay (audit Z10-013).

    Through one the limit is per token (:func:`_token_key`), so a stream of tokens
    that resolve to nothing was not limited at all: one database lookup each. Every
    lookup through a hub that finds no active bundle costs one unit of that hub's budget,
    ``SUBSCRIPTION_HUB_MISS_PER_MINUTE`` a minute — of its own, so a stream of junk through
    one relay does not close the others. While it is spent, a token no active bundle has
    (:class:`_ActiveTokens`) is answered 429 without a lookup of its own; every other one is
    served as before, so whoever spends the budget closes nobody's subscription.
    """

    WINDOW_SECONDS = 60
    # More networks than the relays have; an evicted one only starts its minute anew.
    NETWORKS_MAX = 256
    _ACTION = "subscription-hub-miss"

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        # Its own limiter: the shared one's LRU churns with every per-token bucket,
        # which would evict (and so reset) this single bucket.
        self._limiter = RateLimiter(max_entries=self.NETWORKS_MAX)
        self._clock = clock
        self._warned_until: dict[int, float] = {}

    @staticmethod
    def _bucket(network: ipaddress.IPv4Network) -> int:
        return int(network.network_address) << 6 | network.prefixlen

    def spent(self, network: ipaddress.IPv4Network, per_minute: int) -> int:
        """The seconds until the budget of *network* (the relay's, that the request came
        from) is back, 0 while some of it is left."""
        if per_minute <= 0:
            return 0
        bucket, now = self._bucket(network), self._clock()
        retry = self._limiter.retry_after(bucket, self._ACTION, self.WINDOW_SECONDS, burst=per_minute)
        if retry and now >= self._warned_until.get(bucket, 0.0):
            # One line per window, not one per refused request.
            self._warned_until = {b: until for b, until in self._warned_until.items() if until > now} | {bucket: now + retry}
            logger.warning(
                "subscription: the hub miss budget (%d unknown tokens per %ds) of %s is spent — "
                "tokens of no active subscription get 429 (Retry-After: %ds)",
                per_minute, self.WINDOW_SECONDS, _bucket_tag(_client_bucket(str(network))), retry,
            )
        return retry

    def missed(self, network: ipaddress.IPv4Network, per_minute: int) -> None:
        if per_minute > 0:
            with suppress(RateLimitExceeded):
                self._limiter.check(self._bucket(network), self._ACTION, self.WINDOW_SECONDS, burst=per_minute)


class _ActiveTokens:
    """The keys (:func:`_token_key`, never the tokens) of the active bundles, for the
    requests that come while a miss budget is spent: one read of the table per :attr:`ttl`
    seconds whatever the flood. A failed read keeps the previous set; a subscription issued
    since the last read comes through after the next one.
    """

    # The newest ones when there are more: about a megabyte at most.
    MAX = 10_000

    def __init__(self, ttl: float = 10.0, clock: Callable[[], float] = time.monotonic) -> None:
        self.ttl = ttl
        self._clock = clock
        self._keys: frozenset[int] = frozenset()
        self._expires: float | None = None
        self._refresh = asyncio.Lock()  # single flight, as in _HubNetworks

    def _stale(self) -> bool:
        return self._expires is None or self._clock() >= self._expires

    async def has(self, store: ReadOnlyBundleStore, key: int) -> bool:
        if self._stale():
            async with self._refresh:
                if self._stale():
                    with suppress(BundleStoreUnavailable):  # logged and counted by the store
                        self._keys = frozenset(map(_token_key, await store.active_tokens(self.MAX)))
                    self._expires = self._clock() + self.ttl
        return key in self._keys


_HUB_MISS_KEY: web.AppKey[_HubMissBudget] = web.AppKey("hub_miss_budget", _HubMissBudget)
_ACTIVE_TOKENS_KEY: web.AppKey[_ActiveTokens] = web.AppKey("active_tokens", _ActiveTokens)

# POST /relay/ssh-probe — main proves to a relay that a NEW TCP connection from the
# outside reaches its SSH ports through the relay's input filter (docs/relay.md).
RELAY_PROBE_PATH = "/relay/ssh-probe"
RELAY_PROBE_MAX_PORTS = 4
RELAY_PROBE_CONNECT_TIMEOUT = 5.0
# Its own limiter bucket, fixed and always on: every accepted probe makes this host
# open up to RELAY_PROBE_MAX_PORTS connections, so the limit must not depend on the
# subscription's SUBSCRIPTION_RATE_LIMIT_* (which may be 0). A relay's apply asks at
# most twice per run.
RELAY_PROBE_RATE_WINDOW_SECONDS = 60
RELAY_PROBE_RATE_BURST = 6

# GET /geo/<secret>/<file>: the geo files (docs/geo-files.md). An app asks for two files and their
# digests about once a week, but many people of one mobile operator come from ONE address; through a
# relay all of its clients do. A limit of its own: the subscriptions' is counted apart.
GEO_PATH = "/geo/{secret}/{name}"
GEO_RATE_WINDOW_SECONDS = 600
GEO_RATE_BURST = 60
GEO_RATE_BURST_RELAY = 1200

# Tokens are ``secrets.token_urlsafe(32)`` — 43 URL-safe characters. Anything
# outside this shape cannot be a token we issued, so it is rejected before the
# database is touched: a public endpoint must not turn junk paths into queries.
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{16,128}$")

# GET /sub reads no body and POST /relay/ssh-probe reads at most a few ports, so cap
# it low: a caller cannot make us buffer anything.
_MAX_BODY_BYTES = 4 * 1024


def token_fingerprint(token: str) -> str:
    """A short, non-reversible tag for logs.

    The token IS the credential: logging it (or letting aiohttp's access log
    print the request line, which is why the runner disables that log) would put
    working subscription URLs in a file that is rotated, backed up and read over
    someone's shoulder. Twelve hex chars of SHA-256 are enough to correlate two
    log lines and useless to an attacker.
    """
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:12]


class _TokenRedactingFilter(logging.Filter):
    """Rewrites ``/sub/<token>`` into ``/sub/<redacted:fingerprint>`` in a record (and the secret
    of ``/geo/<secret>`` the same way).

    Attached to ``aiohttp.access``, whose format string contains the request line
    — i.e. the token in full, on a logger this package does not control.
    """

    _PATH_RE = re.compile(r"/(sub|geo)/([A-Za-z0-9_-]{16,128})")

    def _redact(self, value: str) -> str:
        return self._PATH_RE.sub(lambda m: f"/{m.group(1)}/<redacted:{token_fingerprint(m.group(2))}>", value)

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = self._redact(record.msg)
        if record.args and isinstance(record.args, tuple):
            record.args = tuple(self._redact(arg) if isinstance(arg, str) else arg for arg in record.args)
        return True


def install_log_guards() -> None:
    """Make it impossible for this process to print a subscription token.

    Two loggers outside this package would otherwise do exactly that, and both
    are easy to re-enable by accident (a debug session, a changed runner), so the
    guard lives with the app rather than with one call site:

    * ``aiohttp.access`` logs the request line — the token is in the URL. The
      runner also passes ``access_log=None``; this filter is what holds if that
      ever changes.
    * ``aiosqlite`` logs every statement WITH ITS BOUND PARAMETERS at DEBUG, and
      the token is a bound parameter of the bundle lookup. Pinned to INFO.

    Idempotent: re-running it adds no duplicate filter.
    """
    access = logging.getLogger("aiohttp.access")
    if not any(isinstance(existing, _TokenRedactingFilter) for existing in access.filters):
        access.addFilter(_TokenRedactingFilter())
    logging.getLogger("aiosqlite").setLevel(max(logging.getLogger("aiosqlite").level, logging.INFO))


def _client_network(remote: str | None) -> str:
    """The part of the peer address one client is: an IPv4 address, an IPv6 /64.

    An IPv6 host normally holds a whole /64 and picks source addresses inside it
    at will (privacy extensions do it on their own), so a bucket per IPv6 address
    is no limit at all — and every fresh address would also push a real client
    out of the limiter's bounded table. An IPv4-mapped peer is its IPv4 address.
    (audit Z10-001)
    """
    if not remote:
        return "unknown"
    try:
        address = ipaddress.ip_address(remote)
    except ValueError:
        return remote
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return str(address.ipv4_mapped)
        prefix = ipaddress.IPv6Address(int(address) & ~((1 << 64) - 1))
        return f"{prefix}/64"
    return str(address)


def _client_key(request: web.Request) -> int:
    """Stable integer bucket for the rate limiter, derived from the peer address
    (its /64 for IPv6, see :func:`_client_network`)."""
    return _client_bucket(_client_network(request.remote))


def _client_bucket(network: str) -> int:
    return int.from_bytes(hashlib.sha256(network.encode("utf-8")).digest()[:8], "big")


def _token_key(token: str) -> int:
    """The limiter bucket of one subscription token (a request that came through a relay: a «hub» here).

    Every client behind one reaches this server from the relay's address, so
    a bucket per peer would be ONE bucket for everybody behind it. Such requests are
    limited per token instead — keyed by a hash under its own prefix (neither the
    token nor its log fingerprint can be read back from the bucket or its tag), and
    still checked BEFORE the token is looked up, so a 429 says nothing about whether
    the token exists.
    """
    digest = hashlib.sha256(b"vpnbot-sub-token\0" + token.encode("utf-8", errors="replace")).digest()
    return int.from_bytes(digest[:8], "big")


def _peer_ipv4(remote: str | None) -> ipaddress.IPv4Address | None:
    """The peer as an IPv4 address (an IPv4-mapped IPv6 peer unwrapped), or None."""
    if not remote:
        return None
    try:
        address = ipaddress.ip_address(remote)
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv6Address):
        return address.ipv4_mapped
    return address


def _hub_network(remote: str | None, hubs: tuple[ipaddress.IPv4Network, ...]) -> ipaddress.IPv4Network | None:
    """The network of the hub or relay the request came from; None for any other peer."""
    peer = _peer_ipv4(remote)
    return next((network for network in hubs if peer in network), None) if peer is not None else None


def _bucket_tag(bucket: int) -> str:
    """The limiter bucket as a short, stable tag for logs.

    Hex rather than the raw integer so two lines about the same client are easy
    to grep together; it is a hash of the peer address (its /64 for IPv6), so it
    identifies the bucket without printing the address itself.
    """
    return f"{bucket:016x}"


def _header_value_ok(value: str) -> bool:
    """Printable ASCII only: no CR/LF or other control character, nothing to encode."""
    return value.isascii() and value.isprintable()


def _not_found() -> web.Response:
    """The single negative answer: empty 404, identical in every rejection case.

    Unknown token, revoked bundle, deleted bundle, disabled feature and internal
    fault all land here, so the response can never be used to tell a token that
    exists from one that does not, nor a revoked subscription from a typo.
    """
    return web.Response(status=404, text="", content_type="text/plain")


async def _subscription_handler(request: web.Request) -> web.Response:
    """Serve ``GET /sub/{token}`` and ``GET /sub/{token}/{format}``: the bundle's keys in the
    format of the app that asks or of the path (subscription_server/formats.py), the page
    (subscription_server/page.py) to a browser, or a bare 404.

    Fail-closed by construction — every failure path returns the same empty 404,
    and the only 200 is one that carries a fully rendered set of keys, or the
    reason why an active subscription has none now (docs/access-limits.md),
    gives none to this device (docs/devices.md) or has none this app can use. The
    endpoint never emits a 5xx (a traceback would leak internals to the internet),
    never a partial config, and never the token itself into the log.
    """
    store: ReadOnlyBundleStore = request.app[_STORE_KEY]
    config: SubscriptionConfig = request.app[_CONFIG_KEY]
    limiter: RateLimiter = request.app[_LIMITER_KEY]
    # The hub's network and the token's key when the request came through one and the miss
    # budget applies.
    through: tuple[ipaddress.IPv4Network, int] | None = None
    try:
        cooldown = config.settings.subscription_rate_limit_seconds
        if cooldown > 0:
            burst = config.settings.subscription_rate_limit_burst
            # The hubs come from the database, which a switched-off endpoint never
            # reads (audit Z10-012): while it is off every peer is just a peer.
            hubs = await request.app[_HUB_NETWORKS_KEY].get(store) if config.enabled else ()
            hub = _hub_network(request.remote, hubs)
            bucket = _token_key(request.match_info.get("token", "")) if hub is not None else _client_key(request)
            try:
                # Deliberately BEFORE the token is looked at: a 429 must not
                # depend on whether the token exists, or the refusal itself would
                # answer the one question this endpoint keeps behind its 404.
                limiter.check(bucket, "subscription", cooldown, burst=burst)
            except RateLimitExceeded as exc:
                # The only visible trace of a throttled client. No token and no
                # fingerprint of one: the limit is keyed by peer, so the bucket
                # is all a diagnosis needs, and a rejected request must not put
                # anything token-shaped in the log.
                logger.warning(
                    "subscription: rate limit hit for %s %s — %d requests per %ds exhausted, "
                    "answering 429 (Retry-After: %ds)",
                    "token bucket (via hub)" if hub is not None else "client",
                    _bucket_tag(bucket),
                    burst,
                    cooldown,
                    exc.retry_after,
                )
                return web.Response(
                    status=429,
                    text="",
                    content_type="text/plain",
                    headers={"Retry-After": str(exc.retry_after)},
                )
            if hub is not None:
                through = hub, bucket

        if not config.enabled:
            # The flag has teeth here too: with SUBSCRIPTION_ENABLED=false the
            # route exists (so the unit does not flap on a toggle) but resolves
            # nothing and never reads the database.
            logger.debug("subscription: request while SUBSCRIPTION_ENABLED=false — 404")
            return _not_found()

        token, asked = request.match_info.get("token", ""), request.match_info.get("format")
        user_agent = request.headers.get(hdrs.USER_AGENT)
        made = format_for(user_agent, asked)
        # fullmatch, not match: `$` alone would also accept a trailing newline.
        if made is None or not _TOKEN_RE.fullmatch(token):
            return _not_found()
        fingerprint = token_fingerprint(token)
        misses = request.app[_HUB_MISS_KEY]
        per_minute = config.settings.subscription_hub_miss_per_minute
        if through is not None:
            retry = misses.spent(through[0], per_minute)
            if retry and not await request.app[_ACTIVE_TOKENS_KEY].has(store, through[1]):
                # Without a lookup of its own; it says no more than the 404 it stands for.
                return web.Response(status=429, text="", content_type="text/plain", headers={"Retry-After": str(retry)})

        try:
            view = await store.load_active_bundle(token, whole=made is Format.XRAY)
        except BundleStoreUnavailable:
            # Already error-logged and counted by the store; fail closed quietly.
            return _not_found()
        if view is None:
            logger.debug("subscription: token %s resolves to no active bundle", fingerprint)
            if through is not None:
                misses.missed(through[0], per_minute)
            return _not_found()

        try:
            address = page_address(view, config.settings, request.host) if asked is None and is_browser(request.headers) else None
            if address is not None:
                # In a thread: a QR code is a few milliseconds of computing.
                page = await asyncio.to_thread(render_page, view, config.settings, address, clock=request.app[_CLOCK_KEY])
                logger.info("subscription: bundle_id=%s (token %s) — the page for a browser", view.bundle.id, fingerprint)
                return web.Response(text=page, content_type="text/html", headers=PAGE_HEADERS)
            refusal = await request.app[_DEVICES_KEY].refusal(view, request.headers)
            shelf = request.app[_GEO_KEY]
            rendered = render_subscription(view, config.settings, clock=request.app[_CLOCK_KEY],
                                           user_agent=user_agent, host=request.host,
                                           serving=shelf.current() if shelf is not None else None,
                                           refusal=refusal, made=made, asked=asked)
        except SubscriptionRenderError as exc:
            # A malformed/incomplete child: serve nothing rather than a
            # subscription that is quietly missing a protocol.
            logger.error(
                "subscription: bundle_id=%s (token %s) failed to render — serving 404: %s",
                view.bundle.id,
                fingerprint,
                exc,
            )
            return _not_found()

        headers = dict(rendered.headers)
        if not all(_header_value_ok(value) for value in headers.values()):
            # aiohttp refuses a control character only while it writes the
            # response, AFTER this handler returned: the connection is dropped
            # and an "Unhandled exception" logged — not the empty 404 every
            # refusal of this endpoint is. A value from the database (a relay
            # host edited by hand) is the only way in. (audit Z10-011)
            logger.error(
                "subscription: bundle_id=%s (token %s) — a response header is not printable ASCII; serving 404",
                view.bundle.id,
                fingerprint,
            )
            return _not_found()
        # The body is a live credential set: never let a proxy or the client
        # store it beyond the request.
        headers["Cache-Control"] = "no-store"
        if rendered.stop is not None:
            logger.info("subscription: bundle_id=%s (token %s) is stopped (%s) — served the reason instead of links",
                        view.bundle.id, fingerprint, rendered.stop.reason.value)
        elif refusal is not None:
            logger.info("subscription: bundle_id=%s (token %s): the device gets no servers (%s) — served the reason instead",
                        view.bundle.id, fingerprint, "no place is left" if isinstance(refusal, Places) else "it sends no HWID")
        elif not rendered.link_count:
            logger.info("subscription: bundle_id=%s (token %s): none of its keys exists in the format %s — served the reason instead",
                        view.bundle.id, fingerprint, rendered.made)
        else:
            logger.info(
                "subscription: served bundle_id=%s (token %s) as %s with %d links",
                view.bundle.id,
                fingerprint,
                rendered.made,
                rendered.link_count,
            )
        counter = request.app[_HOSTS_KEY]
        if counter is not None:
            # «🌐 Смена домена»: the subscriptions still fetched through the old host.
            with suppress(Exception):
                counter.record(request.host, fingerprint)
        return web.Response(status=200, text=rendered.body, content_type=rendered.made.content_type, headers=headers)
    except Exception:
        # Final safety net: an unexpected fault still leaves as a plain 404, so
        # aiohttp never renders a 500 with a traceback to an internet client.
        logger.warning("subscription: unexpected error — answering 404", exc_info=True)
        return _not_found()


async def _geo_handler(request: web.Request) -> web.StreamResponse:
    """Serve ``GET /geo/<secret>/geoip.dat`` and ``geosite.dat`` (and ``<file>.sha256``, which some apps
    look for): the small files the routing profiles point at.

    Neither a subscription nor its token is asked for: the files are the same for everybody and say
    nothing of anybody. The secret keeps the address from being found; a wrong one, a file that is
    not there and a switched-off endpoint are the same empty 404 as everything else here. The limit
    is counted before the secret is looked at, so a 429 says nothing of it either.
    """
    config: SubscriptionConfig = request.app[_CONFIG_KEY]
    try:
        hubs = await request.app[_HUB_NETWORKS_KEY].get(request.app[_STORE_KEY]) if config.enabled else ()
        through_relay = _hub_network(request.remote, hubs) is not None
        try:
            request.app[_LIMITER_KEY].check(_client_key(request), "geo", GEO_RATE_WINDOW_SECONDS,
                                            burst=GEO_RATE_BURST_RELAY if through_relay else GEO_RATE_BURST)
        except RateLimitExceeded as exc:
            logger.warning("geo files: rate limit hit for %s %s, answering 429 (Retry-After: %ds)",
                           "relay" if through_relay else "client", _bucket_tag(_client_key(request)), exc.retry_after)
            return web.Response(status=429, text="", content_type="text/plain", headers={"Retry-After": str(exc.retry_after)})
        shelf = request.app[_GEO_KEY]
        serving = shelf.current() if shelf is not None and config.enabled else None
        if shelf is None or serving is None or not hmac.compare_digest(
                request.match_info["secret"].encode("utf-8", errors="replace"), serving.secret.encode("ascii")):
            return _not_found()
        name = request.match_info["name"]
        kind = next((kind for kind, file_name in FILE_NAMES.items() if name in (file_name, f"{file_name}.sha256")), None)
        if kind is None:
            return _not_found()
        file = serving.files[kind]
        if name.endswith(".sha256"):
            return web.Response(text=file.sha256, content_type="text/plain", headers={hdrs.CACHE_CONTROL: "no-cache"})
        counter = request.app[_GEO_COUNTER_KEY]
        own_check = request.headers.get(hdrs.USER_AGENT, "") == CHECK_USER_AGENT

        def sent() -> None:
            if counter is not None and not own_check:
                counter.record(kind)

        return GeoFileResponse(shelf.path(file), sent)
    except Exception:
        logger.warning("geo files: unexpected error — answering 404", exc_info=True)
        return _not_found()


async def tcp_connect(host: str, port: int, timeout: float) -> bool:
    """Open a TCP connection to *host*:*port* and close it; True when it opened.

    A connection that opens is the whole answer: nothing is sent or read, so the
    far end (sshd) sees a client that came and went before its banner.
    """
    try:
        _reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
    except (OSError, TimeoutError):
        return False
    writer.close()
    with suppress(Exception):
        await asyncio.wait_for(writer.wait_closed(), 1.0)
    return True


class _BadProbeRequest(ValueError):
    """The body of a relay's ssh-probe is not 1 to 4 distinct ports in 1..65535."""


def _probe_ports(raw: bytes) -> tuple[int, ...]:
    """The ports of a probe request: a JSON array of 1 to 4 distinct integers, 1..65535."""
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise _BadProbeRequest("body is not JSON") from exc
    if not isinstance(value, list) or not 1 <= len(value) <= RELAY_PROBE_MAX_PORTS:
        raise _BadProbeRequest(f"body must be a JSON array of 1 to {RELAY_PROBE_MAX_PORTS} ports")
    # `type(...) is int`: a JSON true/false is a Python bool, which isinstance() calls an int.
    if not all(type(port) is int and 1 <= port <= 65535 for port in value):
        raise _BadProbeRequest("every port must be an integer in 1..65535")
    if len(set(value)) != len(value):
        raise _BadProbeRequest("ports must be distinct")
    return tuple(value)


def _probe_caller(remote: str | None) -> ipaddress.IPv4Address | None:
    """The peer of a probe as the IPv4 address main may connect back to, or None.

    Relays are IPv4 (their source IPs are IPv4 networks), so an IPv4-mapped IPv6 peer
    is unwrapped and any other IPv6 peer is nobody. Loopback, unspecified, multicast,
    link-local and reserved addresses are refused whatever a relay's source IPs say:
    the probe connects to the caller, and none of those is a relay out there.
    """
    if not remote:
        return None
    try:
        address = ipaddress.ip_address(remote)
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is None:
            return None
        address = address.ipv4_mapped
    if (
        address.is_loopback
        or address.is_unspecified
        or address.is_multicast
        or address.is_link_local
        or address.is_reserved
    ):
        return None
    return address


def _relay_of(relays: tuple[Relay, ...], address: ipaddress.IPv4Address) -> Relay | None:
    """The first ENABLED relay whose source IPs cover *address*."""
    for relay in relays:
        if relay.enabled and any(address in network for network in relay.source_ips):
            return relay
    return None


async def _relay_ssh_probe_handler(request: web.Request) -> web.Response:
    """Serve ``POST /relay/ssh-probe``: TCP-connect back to the caller's SSH ports.

    A relay's apply asks this after it installed an input filter that is not
    confirmed yet (scripts/vpn-relay-apply): every port that answers proves that a
    NEW connection from the outside passes the filter — what ``input-confirm`` from
    a new ssh session proves by hand.

    * Rate limit first, keyed by the peer, so a 429 cannot tell a relay from anyone.
    * The peer must be inside the source IPs of an ENABLED relay of the ``relays``
      table, read live; otherwise — and while ``SUBSCRIPTION_ENABLED=false``, and
      on any internal fault — the same empty 404 as every refusal of this server.
    * Only then the body is judged: a JSON array of 1 to 4 distinct ports in 1..65535,
      anything else is an empty 400.
    * The connections go to the caller's own address and nowhere else — no address
      is taken from the body — concurrently, 5 s each. The answer is
      ``{"<port>": "ok" | "fail"}``.
    """
    config: SubscriptionConfig = request.app[_CONFIG_KEY]
    limiter: RateLimiter = request.app[_LIMITER_KEY]
    store: ReadOnlyBundleStore = request.app[_STORE_KEY]
    try:
        bucket = _client_key(request)
        try:
            limiter.check(
                bucket, "relay-ssh-probe", RELAY_PROBE_RATE_WINDOW_SECONDS, burst=RELAY_PROBE_RATE_BURST
            )
        except RateLimitExceeded as exc:
            logger.warning(
                "relay ssh-probe: rate limit hit for client %s — %d requests per %ds exhausted, "
                "answering 429 (Retry-After: %ds)",
                _bucket_tag(bucket),
                RELAY_PROBE_RATE_BURST,
                RELAY_PROBE_RATE_WINDOW_SECONDS,
                exc.retry_after,
            )
            return web.Response(
                status=429, text="", content_type="text/plain", headers={"Retry-After": str(exc.retry_after)}
            )
        if not config.enabled:
            return _not_found()
        caller = _probe_caller(request.remote)
        if caller is None:
            return _not_found()
        try:
            relays = await store.load_relays()
        except BundleStoreUnavailable:
            return _not_found()
        if any(caller in network for network in relays.carrier_networks):
            # An external relay masquerades what it forwards: with the failover in use the
            # probe of a relay in Russia may reach this server from ITS address, and
            # connecting back would test the external relay's SSH ports and "confirm" the
            # other one's filter. The caller cannot be told apart, so nothing is confirmed —
            # the external relay's own filter included (input-confirm by hand, docs/relay.md).
            logger.info("relay ssh-probe: client %s may carry another relay — 404, nothing confirmed", _bucket_tag(bucket))
            return _not_found()
        relay = _relay_of(relays.relays, caller)
        if relay is None:
            # Routine for anyone who finds the route: quiet, and no address in the log.
            logger.debug("relay ssh-probe: client %s is no enabled relay — 404", _bucket_tag(bucket))
            return _not_found()
        try:
            ports = _probe_ports(await request.read())
        except (web.HTTPRequestEntityTooLarge, _BadProbeRequest) as exc:
            reason = str(exc) if isinstance(exc, _BadProbeRequest) else "body too large"
            logger.info("relay ssh-probe: relay %s sent a bad request (%s) — 400", relay.name, reason)
            return web.Response(status=400, text="", content_type="text/plain")

        connect = request.app[_PROBE_CONNECT_KEY]
        target = str(caller)
        opened = await asyncio.gather(*(connect(target, port, RELAY_PROBE_CONNECT_TIMEOUT) for port in ports))
        answer = {str(port): ("ok" if ok else "fail") for port, ok in zip(ports, opened, strict=True)}
        logger.info(
            "relay ssh-probe: relay %s — tcp %s",
            relay.name,
            ", ".join(f"{port} {verdict}" for port, verdict in answer.items()),
        )
        return web.Response(
            status=200,
            text=json.dumps(answer, separators=(",", ":")),
            content_type="application/json",
            headers={"Cache-Control": "no-store"},
        )
    except Exception:
        logger.warning("relay ssh-probe: unexpected error — answering 404", exc_info=True)
        return _not_found()


@web.middleware
async def _uniform_refusals(request: web.Request, handler: Handler) -> web.StreamResponse:
    """Any other path or method gets the same empty 404 as every refusal here.

    aiohttp's own answers — ``404: Not Found``, ``405: Method Not Allowed`` with
    an ``Allow`` header — would map the two routes and tell this server apart
    from anything else on the internet. (audit Z10-010)
    """
    try:
        return await handler(request)
    except (web.HTTPNotFound, web.HTTPMethodNotAllowed):
        return _not_found()


async def _drop_server_header(_request: web.Request, response: web.StreamResponse) -> None:
    """No ``Server: Python/3.x aiohttp/3.y.z``: the exact versions on the public
    port are a fingerprint and a CVE lookup, and no client needs them.

    aiohttp sets the header before it fires ``on_response_prepare``, so the pop
    holds. (A request too malformed to route is answered by aiohttp's parser
    before any app code runs, header included.)
    """
    response.headers.popall(hdrs.SERVER, None)


def build_app(
    store: ReadOnlyBundleStore,
    config: SubscriptionConfig,
    *,
    clock: Callable[[], float] = time.time,
    probe_connect: ProbeConnect = tcp_connect,
    hosts: HostCounter | None = None,
    geo: GeoShelf | None = None,
    geo_counter: DownloadCounter | None = None,
) -> web.Application:
    """Build the aiohttp app with its routes, ``GET /sub/{token}`` (a ``/{format}`` may follow),
    ``GET /geo/{secret}/{name}`` and ``POST /relay/ssh-probe``. Without *geo* the second one finds nothing.

    No health route and no listing route on purpose: anything else on this
    process would be reachable from the internet once the public TLS listener is
    on. The last route answers only the relays of the ``relays`` table, and
    only about their own SSH ports (see :func:`_relay_ssh_probe_handler`).
    """
    install_log_guards()
    app = web.Application(client_max_size=_MAX_BODY_BYTES, middlewares=[_uniform_refusals])
    app.on_response_prepare.append(_drop_server_header)
    app[_STORE_KEY] = store
    app[_CONFIG_KEY] = config
    app[_LIMITER_KEY] = RateLimiter()
    app[_CLOCK_KEY] = clock
    app[_DEVICES_KEY] = DeviceDesk(DeviceStore(config.db_path.with_name(FILE_NAME), creates=True), config.settings, clock)
    app[_PROBE_CONNECT_KEY] = probe_connect
    app[_HUB_NETWORKS_KEY] = _HubNetworks()
    app[_HUB_MISS_KEY] = _HubMissBudget()
    app[_ACTIVE_TOKENS_KEY] = _ActiveTokens()
    if hosts is None:
        path = hosts_file_from_env()
        hosts = HostCounter(path, clock=clock) if path is not None else None
    app[_HOSTS_KEY] = hosts
    if hosts is not None:
        counter = hosts

        async def _flush_hosts(_app: web.Application) -> None:
            counter.flush()

        app.on_cleanup.append(_flush_hosts)
    app[_GEO_KEY] = geo
    app[_GEO_COUNTER_KEY] = geo_counter
    if geo_counter is not None:
        downloads = geo_counter

        async def _flush_geo(_app: web.Application) -> None:
            downloads.flush()

        app.on_cleanup.append(_flush_geo)
    app.router.add_get("/sub/{token}", _subscription_handler)
    app.router.add_get("/sub/{token}/{format}", _subscription_handler)
    app.router.add_get(GEO_PATH, _geo_handler)
    app.router.add_post(RELAY_PROBE_PATH, _relay_ssh_probe_handler)
    return app
