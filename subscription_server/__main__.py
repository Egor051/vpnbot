
import asyncio
import logging
import signal
from typing import NoReturn

from aiohttp import web

import i18n
from subscription_server.config import (
    SubscriptionConfig,
    SubscriptionConfigError,
    build_ssl_context,
    load_config,
)
from services.geo_serving import GEO_ROOT
from subscription_server.geo import GeoShelf, counter_from_env
from subscription_server.server import build_app
from subscription_server.store import ReadOnlyBundleStore
from utils.optimize_guard import refuse_optimized
from utils.single_instance import SingleInstanceLock

logger = logging.getLogger("subscription_server")

# How long a connection may stay idle — before its first request and between two
# requests — before it is closed. aiohttp's default (3630 s, armed at accept)
# let anyone hold a connection on the public TLS port for an hour by sending
# nothing, or a header byte at a time: with LimitNOFILE=65536 that is enough
# connections to exhaust the memory of the 1 GB host. A VPN client fetches one
# URL and goes, so 15 s costs it nothing. (audit Z10-002)
KEEPALIVE_TIMEOUT = 15.0
# A stop waits this long for the answers that are still going out: a geo file on a slow phone must
# not hold up a restart (the app asks again).
SHUTDOWN_TIMEOUT = 5.0


def make_runner(app: web.Application, *, keepalive_timeout: float = KEEPALIVE_TIMEOUT) -> web.AppRunner:
    """The runner of the endpoint's app: no access log, a short idle timeout.

    access_log=None is a security control, not tidiness: aiohttp's access log
    prints the request line, and the request line contains the subscription
    token. It must never reach a log file.
    """
    return web.AppRunner(app, access_log=None, keepalive_timeout=keepalive_timeout, shutdown_timeout=SHUTDOWN_TIMEOUT)


async def _listen(site: web.TCPSite, where: str) -> None:
    """Start *site*; a port that cannot be bound is a refusal to start.

    Raised as :class:`SubscriptionConfigError`, so ``main`` logs one «refuses to
    start» line naming the port instead of an EADDRINUSE traceback.
    """
    try:
        await site.start()
    except OSError as exc:
        raise SubscriptionConfigError(f"не удалось занять порт {where}: {exc}") from exc


async def _start_sites(runner: web.AppRunner, config: SubscriptionConfig) -> None:
    """Bind the loopback plain-HTTP site and, when configured, the public TLS one.

    The loopback site is unconditional: it is what an operator curls and what a
    future local component would use. The public site exists only when TLS
    material is configured — this process terminates TLS itself (there is no
    reverse proxy in this stack), so "public" and "encrypted" are the same
    switch and a cleartext public port cannot be produced by any configuration.
    """
    site = web.TCPSite(runner, config.bind_host, config.bind_port)
    await _listen(site, f"{config.bind_host}:{config.bind_port}")
    logger.info(
        "subscription endpoint listening on %s:%s (db=%s, read-only, enabled=%s)",
        config.bind_host,
        config.bind_port,
        config.db_path,
        config.enabled,
    )
    if not config.enabled:
        # A switched-off feature holds no public socket: while the flag is false
        # every request is a 404 anyway, so a public listener would be pure
        # attack surface with no function. The loopback site above stays up so
        # the unit's state does not flap with the flag.
        logger.info("subscription: public listener not started while SUBSCRIPTION_ENABLED=false")
        return
    ssl_context = build_ssl_context(config)
    if ssl_context is None:
        if config.public_port:  # pragma: no cover - load_config refuses this combination
            logger.error("subscription: public port set without TLS material — public listener NOT started")
        return
    # host=None binds every interface (v4 + v6); the deploy opens the port in UFW
    # (scripts/vpn-bot-ufw-apply, module `subscription`).
    public = web.TCPSite(runner, None, config.public_port, ssl_context=ssl_context)
    await _listen(public, f":{config.public_port}")
    logger.info("subscription endpoint listening on :%s (HTTPS, cert=%s)", config.public_port, config.tls_cert)


async def _run(config: SubscriptionConfig) -> None:
    if not config.enabled:
        # Deliberately still binds: the route answers 404 while the flag is off,
        # so flipping SUBSCRIPTION_ENABLED needs a restart, not an install, and
        # the unit's active state does not flap with the feature flag.
        logger.warning("SUBSCRIPTION_ENABLED=false — every request will be answered with 404")
    store = ReadOnlyBundleStore(config.db_path)
    await store.connect()
    app = build_app(store, config, geo=GeoShelf(GEO_ROOT), geo_counter=counter_from_env())
    runner = make_runner(app)
    await runner.setup()
    try:
        await _start_sites(runner, config)

        # systemd stops the unit with SIGTERM; without handlers the default
        # action kills the process outright and the cleanup below never runs.
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(sig, stop.set)
            except NotImplementedError:  # pragma: no cover - non-Unix fallback
                signal.signal(sig, lambda *_: stop.set())
        await stop.wait()
        logger.info("subscription endpoint shutting down")
    finally:
        await runner.cleanup()
        await store.close()


def _refuse(exc: SubscriptionConfigError) -> NoReturn:
    # A misconfigured endpoint stops loudly, in one line, instead of starting in
    # a weaker posture (e.g. a public port without TLS) or dying on a traceback.
    logger.error("subscription endpoint refuses to start: %s", exc)
    raise SystemExit(1) from exc


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    try:
        config = load_config()
        if config.enabled:
            # The TLS pair is read HERE, before the database is opened or any
            # socket is bound: an unreadable key used to surface only from inside
            # the running loop, after the loopback site was up, as a traceback.
            build_ssl_context(config)
    except SubscriptionConfigError as exc:
        _refuse(exc)
    # Whoever chose no language is told why their subscription is stopped in the bot's.
    i18n.configure(config.settings.bot_language)
    try:
        # One endpoint per host: two instances would race for the same loopback
        # port anyway, and the lock turns that into a clear message instead of an
        # EADDRINUSE traceback (and still catches two differently-bound copies).
        with SingleInstanceLock(config.lock_path):
            asyncio.run(_run(config))
    except SubscriptionConfigError as exc:
        # A port held by another process, or a TLS file gone since the check above.
        _refuse(exc)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    refuse_optimized("subscription_server")
    main()
