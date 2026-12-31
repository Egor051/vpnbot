
import asyncio
import ipaddress
import logging
import os

from aiohttp import web

import i18n
from bot.app import StartupReconcileError
from config.settings import SettingsError, load_settings
from utils.logging import setup_logging
from utils.optimize_guard import refuse_optimized
from utils.single_instance import SingleInstanceError, SingleInstanceLock

logger = logging.getLogger(__name__)

# Cadence of the background task that expires idle in-memory FSM sessions. Kept next
# to the log line below so the two cannot drift; the per-session TTL lives on the
# TTLMemoryStorage instance (see bot/app.py) and is read back for the log.
FSM_CLEANUP_INTERVAL_SECONDS = 3600


def _is_loopback_host(host: str) -> bool:
    if host in {"localhost", ""}:
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


async def main() -> None:
    settings = load_settings()
    i18n.configure(settings.bot_language)
    setup_logging(settings.log_dir)

    if settings.xray_apply_mode == "api" and os.name == "posix" and os.geteuid() != 0:
        logger.warning(
            "XRAY_APPLY_MODE=api requires root but the bot is running as uid=%d — "
            "Xray key apply operations will fail",
            os.geteuid(),
        )

    from adapters.health_server import create_health_app
    from bot.app import (
        _awg_stats_loop,
        _hysteria_health_loop,
        _hysteria_stats_loop,
        _xray_stats_loop,
        create_app,
    )
    from bot.commands import publish_moderator_menus, setup_bot_commands
    from bot.fsm.ttl_storage import TTLMemoryStorage, fsm_cleanup_loop
    from bot.handlers.admin_bundles import runner as bundle_reconcile_runner
    from bot.relay_setup_notifier import restore_setup
    from services.access_state import access_state_loop
    from services.anomaly_detection import anomaly_detection_loop
    from services.backend_recovery import backend_recovery_loop
    from services.host_check import host_check_loop
    from services.hysteria_sessions import hysteria_sessions_loop
    from services.ssh_port import ssh_port_loop
    from services.ufw import ufw_deadman_loop
    from services.wizard import wizard_loop
    from services.domain_change import domain_counter_loop
    from services.ip_change import ip_drift_loop
    from services.key_expiry import key_expiry_loop
    from services.relay_health import relay_health_loop
    from services.scheduled_announcements import scheduled_announcements_loop
    from services.site_events import site_events_loop
    from services.warp_split_feeds import warp_split_feeds_loop

    with SingleInstanceLock(settings.bot_lock_path):
        bot, dp, db, backend_health, services = await create_app(settings)
        # create_app swaps admin_ids for the live superadmin set (ADMIN_IDS + the
        # claimed superadmins, services/superadmins.py): read everything from the
        # app's settings from here on.
        settings = services.settings
        runner: web.AppRunner | None = None
        awg_stats_task: asyncio.Task[None] | None = None
        xray_stats_task: asyncio.Task[None] | None = None
        hysteria_stats_task: asyncio.Task[None] | None = None
        hysteria_health_task: asyncio.Task[None] | None = None
        hysteria_sessions_task: asyncio.Task[None] | None = None
        expiry_task: asyncio.Task[None] | None = None
        access_state_task: asyncio.Task[None] | None = None
        access_notifier_task: asyncio.Task[None] | None = None
        anomaly_task: asyncio.Task[None] | None = None
        scheduled_announcements_task: asyncio.Task[None] | None = None
        fsm_cleanup_task: asyncio.Task[None] | None = None
        server_status_task: asyncio.Task[None] | None = None
        moderator_menus_task: asyncio.Task[int] | None = None
        warp_split_feeds_task: asyncio.Task[None] | None = None
        relay_health_task: asyncio.Task[None] | None = None
        backend_recovery_task: asyncio.Task[None] | None = None
        host_check_task: asyncio.Task[None] | None = None
        site_events_task: asyncio.Task[None] | None = None
        ssh_port_task: asyncio.Task[None] | None = None
        ufw_deadman_task: asyncio.Task[None] | None = None
        wizard_task: asyncio.Task[None] | None = None
        rescue_task: asyncio.Task[None] | None = None
        ip_drift_task: asyncio.Task[None] | None = None
        domain_counter_task: asyncio.Task[None] | None = None
        # Protocols removed from the host: every backend loop below asks this on
        # each pass (a protocol can be removed while the bot runs).
        uninstalled = services.protocol_uninstall.registry if services.protocol_uninstall is not None else None
        try:
            if isinstance(dp.storage, TTLMemoryStorage):
                fsm_cleanup_task = asyncio.create_task(
                    fsm_cleanup_loop(dp.storage, interval_seconds=FSM_CLEANUP_INTERVAL_SECONDS),
                    name="fsm-cleanup",
                )
                logger.info(
                    "FSM session cleanup started (TTL=%ds, interval=%ds)",
                    getattr(dp.storage, "_ttl", 1800),
                    FSM_CLEANUP_INTERVAL_SECONDS,
                )
            if settings.awg_stats_interval > 0:
                awg_stats_task = asyncio.create_task(
                    _awg_stats_loop(services.traffic_stats, settings.awg_stats_interval, uninstalled),
                    name="awg-stats-collector",
                )
                logger.info("AWG stats collector started (interval=%ds)", settings.awg_stats_interval)
            if settings.xray_stats_interval > 0:
                xray_stats_task = asyncio.create_task(
                    _xray_stats_loop(services.traffic_stats, settings.xray_stats_interval, uninstalled),
                    name="xray-stats-collector",
                )
                logger.info("Xray stats collector started (interval=%ds)", settings.xray_stats_interval)
            if settings.is_hysteria2_stats_ready() and settings.hysteria2_stats_interval > 0:
                hysteria_stats_task = asyncio.create_task(
                    _hysteria_stats_loop(services.traffic_stats, settings.hysteria2_stats_interval, uninstalled),
                    name="hysteria-stats-collector",
                )
                logger.info(
                    "Hysteria2 stats collector started (interval=%ds)", settings.hysteria2_stats_interval
                )
            if services.hysteria_health_probe is not None and settings.hysteria2_health_interval > 0:
                hysteria_health_task = asyncio.create_task(
                    _hysteria_health_loop(
                        services.hysteria_health_probe,
                        backend_health,
                        settings.hysteria2_health_interval,
                        uninstalled,
                    ),
                    name="hysteria-health-probe",
                )
                logger.info(
                    "Hysteria2 health probe started (interval=%ds)", settings.hysteria2_health_interval
                )
            # The sessions that outlive a revoked or deleted key, or its old secret (docs/hysteria.md).
            if services.hysteria.sessions is not None:
                hysteria_sessions_task = asyncio.create_task(
                    hysteria_sessions_loop(services.hysteria.sessions, uninstalled), name="hysteria-sessions"
                )
            if settings.key_expiry_check_interval > 0:
                expiry_task = asyncio.create_task(
                    key_expiry_loop(services.key_expiry, settings.key_expiry_check_interval),
                    name="key-expiry-checker",
                )
                logger.info("Key expiry checker started (interval=%ds)", settings.key_expiry_check_interval)
            # The end of a pause, a new period of a quota, traffic that ran out, a backend that
            # was not told yet (docs/access-limits.md).
            if services.access_state is not None:
                access_state_task = asyncio.create_task(access_state_loop(services.access_state), name="access-state")
            if services.access_notifier is not None:
                access_notifier_task = asyncio.create_task(services.access_notifier.run(), name="access-notifier")
            if settings.anomaly_check_interval > 0:
                anomaly_task = asyncio.create_task(
                    anomaly_detection_loop(services.anomaly_detection, settings.anomaly_check_interval),
                    name="anomaly-detector",
                )
                logger.info("Anomaly detector started (interval=%ds)", settings.anomaly_check_interval)
            if settings.scheduled_announcements_interval > 0:
                scheduled_announcements_task = asyncio.create_task(
                    scheduled_announcements_loop(
                        services.announcements, bot, settings.scheduled_announcements_interval
                    ),
                    name="scheduled-announcements",
                )
                logger.info(
                    "Scheduled announcements checker started (interval=%ds)",
                    settings.scheduled_announcements_interval,
                )
            # Two independent switches, and both must be on: the interval says how
            # often a run may happen, the mode says what a run may do. Either one at
            # its "off" value leaves the routing policy to the panel alone.
            if settings.warp_split_feeds_interval_sec > 0 and settings.warp_split_feeds_mode != "off":
                warp_split_feeds_task = asyncio.create_task(
                    warp_split_feeds_loop(
                        services.warp_split_feeds, settings.warp_split_feeds_interval_sec
                    ),
                    name="warp-split-feeds",
                )
                logger.info(
                    "WARP split feed refresher started (interval=%ds, mode=%s)",
                    settings.warp_split_feeds_interval_sec,
                    settings.warp_split_feeds_mode,
                )
            elif settings.warp_split_feeds_interval_sec > 0:
                logger.info("WARP split feed refresher not started: WARP_SPLIT_FEEDS_MODE=off")
            # Relay health: one loop for every relay. It reads the relays table
            # on each pass, so relays added in the admin panel later are probed
            # with no restart (and with none it simply has nothing to probe).
            # The probe's TLS handshake needs the REALITY SNI to verify against.
            if settings.relay_health_interval > 0:
                if settings.xray_sni:
                    relay_health_task = asyncio.create_task(
                        relay_health_loop(services.relay_health, settings.relay_health_interval, uninstalled),
                        name="relay-health",
                    )
                    logger.info(
                        "Relay health monitor started (interval=%ds, relays from the admin panel)",
                        settings.relay_health_interval,
                    )
                else:
                    logger.warning("Relay health monitor not started: XRAY_SNI is empty")
            # The relays that watch this server: what one of them did not take before the restart.
            if services.main_watch is not None:
                services.main_watch.poke()
            # Xray, AWG and SOCKS5 marked as degraded are reconciled again until they pass
            # (docs/operations.md, "A backend in trouble").
            if services.backend_recovery is not None:
                backend_recovery_task = asyncio.create_task(
                    backend_recovery_loop(services.backend_recovery), name="backend-recovery"
                )
            # Host invariants: what vpn-bot-host-check.timer (and every deploy) last
            # wrote to /var/lib/vpn-bot-host-check/last.json; an alert on a change.
            if settings.host_check_interval > 0 and services.host_check is not None:
                host_check_task = asyncio.create_task(
                    host_check_loop(services.host_check, settings.host_check_interval),
                    name="host-check-alerts",
                )
                logger.info("Host check alerts started (interval=%ds)", settings.host_check_interval)
            # The decoy site's events (/var/lib/vpn-bot-site/state.json): a pause, the coming end.
            if services.site_events is not None:
                site_events_task = asyncio.create_task(site_events_loop(services.site_events), name="site-events-alerts")
            # The SSH port migration (/var/lib/vpn-bot/ssh-migration.json): one
            # message per step, on the host check's interval.
            if settings.host_check_interval > 0 and services.ssh_port is not None:
                ssh_port_task = asyncio.create_task(
                    ssh_port_loop(services.ssh_port, settings.host_check_interval),
                    name="ssh-port-alerts",
                )
            # A UFW policy change waiting for its proof (/var/lib/vpn-bot/ufw-deadman.json):
            # its own short interval — the dead-man reverts after 10 minutes.
            if services.ufw_deadman is not None:
                ufw_deadman_task = asyncio.create_task(ufw_deadman_loop(services.ufw_deadman), name="ufw-deadman-alerts")
            # The setup wizard (docs/wizard.md): picks up a run a restart interrupted —
            # `update` restarts the bot itself — and starts the daily self-check.
            if services.wizard is not None:
                wizard_task = asyncio.create_task(wizard_loop(services.wizard), name="setup-wizard")
            # Whom the rescue bot answers, kept up to date (docs/rescue-bot.md).
            if services.rescue is not None:
                rescue_task = asyncio.create_task(services.rescue.loop(), name="rescue-bot-access")
            # The main server's address (docs/ip-change.md): at startup, then every
            # IP_DRIFT_CHECK_INTERVAL seconds; a drift alerts the superadmins once.
            if settings.ip_drift_check_interval > 0 and services.ip_change is not None:
                ip_drift_task = asyncio.create_task(
                    ip_drift_loop(services.ip_change, settings.ip_drift_check_interval), name="ip-drift"
                )
                logger.info("IP drift detector started (interval=%ds)", settings.ip_drift_check_interval)
            # «🌐 Смена домена» (docs/domain-change.md): during a grace, the migration counter.
            if services.domain_change is not None:
                domain_counter_task = asyncio.create_task(
                    domain_counter_loop(services.domain_change), name="domain-counter"
                )
            server_status_task = asyncio.create_task(
                services.server_status.run(),
                name="server-status-sampler",
            )
            logger.info("Server status sampler started (continuous /proc sampling)")
            if settings.health_port is not None:
                if not _is_loopback_host(settings.health_host):
                    logger.warning(
                        "Health check endpoint bound to non-loopback host %s — it is unauthenticated; "
                        "expose it off-localhost only behind a trusted proxy/firewall",
                        settings.health_host,
                    )
                health_app = create_health_app(backend_health)
                # No access log: a monitor polling /health wrote a line per probe
                # into the bot's log (the endpoint logs its own failures).
                runner = web.AppRunner(health_app, access_log=None)
                await runner.setup()
                site = web.TCPSite(runner, settings.health_host, settings.health_port)
                await site.start()
                logger.info("Health check endpoint started on port %d", settings.health_port)
            await services.warp.reset_runtime_state()
            if await services.warp.is_enabled():
                try:
                    await services.warp.start()
                    logger.info("WARP routing module autostarted")
                except Exception:
                    logger.warning("WARP routing module autostart failed; continuing", exc_info=True)
            await bot.delete_webhook(drop_pending_updates=settings.bot_drop_pending_updates)
            await setup_bot_commands(bot, settings)
            # The moderators' /moderator menus, paced for Telegram's flood limits,
            # without holding up polling (one pass, not a loop).
            moderator_menus_task = asyncio.create_task(
                publish_moderator_menus(bot, settings, services.users.users.list_moderator_ids_after),
                name="moderator-menus",
            )
            # Long operations a restart left running (a relay's deploy): watched again,
            # in the message that showed them (services/tracked_ops.py).
            if services.tracked_ops is not None:
                try:
                    resumed = await services.tracked_ops.resume_on_startup()
                    if resumed:
                        logger.info("Resumed the watch of %d long operation(s)", resumed)
                except Exception:
                    logger.warning("Resuming the watched operations failed", exc_info=True)
            if services.fleet is not None:
                try:
                    await services.fleet.resume()
                except Exception:
                    logger.warning("Resuming the update of all servers failed", exc_info=True)
            if services.relay_setup is not None:
                try:
                    await restore_setup(dp, bot, services.relay_setup)
                except Exception:
                    logger.warning("Resuming the installation of a relay failed", exc_info=True)
            # «🛡 Отказоустойчивость» switches itself on: a first look, once things are quiet.
            if services.failover_start is not None:
                services.failover_start.kick()
            if services.relay_reboot_slots is not None:
                services.relay_reboot_slots.kick()
            logger.info("VPN bot started")
            await dp.start_polling(bot)
        finally:
            # First of all: the bot stops — a connection that dies from here on died with it
            # (never a long operation's failure); their followers stop and stay stored.
            if services.tracked_ops is not None:
                try:
                    await services.tracked_ops.shutdown()
                except Exception:
                    logger.warning("Watched operations shutdown failed", exc_info=True)
            # First, while the DB, the backends and the bot session are all still
            # open: a bulk All-in-One reconcile finishes the bundle it is on and
            # stops, so no bundle is left half-provisioned.
            try:
                await bundle_reconcile_runner.shutdown()
            except Exception:
                logger.warning("All-in-One bulk reconcile shutdown failed", exc_info=True)
            # The live panels' refresh loops (they have no timer of their own).
            try:
                await services.auto_refresh.shutdown()
            except Exception:
                logger.warning("Live refresh loops shutdown failed", exc_info=True)
            # The relays' failover brought up to its settings, the DNS names' way back, a check from
            # Russia and the watch over a relay in trouble: the first and the last are taken up again
            # by the next status, the others by the next pass. A switch cut short here is finished
            # after the start. The relays that watch this server: as the first. Their reboot slots: the
            # next pass.
            stopped = ("failover_start", "relay_failover", "fallback_auto", "ru_checks", "relay_failover_monitor", "main_watch",
                       "relay_reboot_slots")
            for background in (getattr(services, name, None) for name in stopped):
                if background is not None:
                    try:
                        await background.shutdown()
                    except Exception:
                        logger.warning("Relay failover shutdown failed", exc_info=True)
            if fsm_cleanup_task is not None:
                fsm_cleanup_task.cancel()
                await asyncio.gather(fsm_cleanup_task, return_exceptions=True)
            if awg_stats_task is not None:
                awg_stats_task.cancel()
                await asyncio.gather(awg_stats_task, return_exceptions=True)
            if xray_stats_task is not None:
                xray_stats_task.cancel()
                await asyncio.gather(xray_stats_task, return_exceptions=True)
            if hysteria_stats_task is not None:
                hysteria_stats_task.cancel()
                await asyncio.gather(hysteria_stats_task, return_exceptions=True)
            if hysteria_health_task is not None:
                hysteria_health_task.cancel()
                await asyncio.gather(hysteria_health_task, return_exceptions=True)
            if hysteria_sessions_task is not None:
                hysteria_sessions_task.cancel()
                await asyncio.gather(hysteria_sessions_task, return_exceptions=True)
            if expiry_task is not None:
                expiry_task.cancel()
                await asyncio.gather(expiry_task, return_exceptions=True)
            if access_state_task is not None:
                access_state_task.cancel()
                await asyncio.gather(access_state_task, return_exceptions=True)
            if access_notifier_task is not None:
                access_notifier_task.cancel()
                await asyncio.gather(access_notifier_task, return_exceptions=True)
            if anomaly_task is not None:
                anomaly_task.cancel()
                await asyncio.gather(anomaly_task, return_exceptions=True)
            if scheduled_announcements_task is not None:
                scheduled_announcements_task.cancel()
                await asyncio.gather(scheduled_announcements_task, return_exceptions=True)
            if warp_split_feeds_task is not None:
                warp_split_feeds_task.cancel()
                await asyncio.gather(warp_split_feeds_task, return_exceptions=True)
            if relay_health_task is not None:
                relay_health_task.cancel()
                await asyncio.gather(relay_health_task, return_exceptions=True)
            if backend_recovery_task is not None:
                backend_recovery_task.cancel()
                await asyncio.gather(backend_recovery_task, return_exceptions=True)
            if host_check_task is not None:
                host_check_task.cancel()
                await asyncio.gather(host_check_task, return_exceptions=True)
            if site_events_task is not None:
                site_events_task.cancel()
                await asyncio.gather(site_events_task, return_exceptions=True)
            if ssh_port_task is not None:
                ssh_port_task.cancel()
                await asyncio.gather(ssh_port_task, return_exceptions=True)
            if ufw_deadman_task is not None:
                ufw_deadman_task.cancel()
                await asyncio.gather(ufw_deadman_task, return_exceptions=True)
            if rescue_task is not None:
                rescue_task.cancel()
                await asyncio.gather(rescue_task, return_exceptions=True)
            if wizard_task is not None:
                wizard_task.cancel()
                await asyncio.gather(wizard_task, return_exceptions=True)
            if ip_drift_task is not None:
                ip_drift_task.cancel()
                await asyncio.gather(ip_drift_task, return_exceptions=True)
            ip_change = getattr(services, "ip_change", None)
            if ip_change is not None:
                try:
                    await ip_change.shutdown()
                except Exception:
                    logger.warning("IP change answers shutdown failed", exc_info=True)
            if domain_counter_task is not None:
                domain_counter_task.cancel()
                await asyncio.gather(domain_counter_task, return_exceptions=True)
            domain_change = getattr(services, "domain_change", None)
            if domain_change is not None:
                try:
                    await domain_change.shutdown()
                except Exception:
                    logger.warning("Domain change answers shutdown failed", exc_info=True)
            # «🔑 Ротация REALITY» and «🚨 Компрометация»: their answers to a run's asks.
            for name in ("reality", "compromise"):
                rotation = getattr(services, name, None)
                if rotation is not None:
                    try:
                        await rotation.asks.shutdown()
                    except Exception:
                        logger.warning("%s answers shutdown failed", name, exc_info=True)
            if server_status_task is not None:
                server_status_task.cancel()
                await asyncio.gather(server_status_task, return_exceptions=True)
            if moderator_menus_task is not None:
                moderator_menus_task.cancel()
                await asyncio.gather(moderator_menus_task, return_exceptions=True)
            try:
                await services.warp.stop()
            except Exception:
                logger.warning("WARP routing module shutdown failed", exc_info=True)
            if runner is not None:
                try:
                    await runner.cleanup()
                except Exception:
                    logger.warning("Health check endpoint shutdown failed", exc_info=True)
            try:
                await db.close()
            except Exception:
                logger.warning("Database close failed", exc_info=True)
            try:
                await bot.session.close()
            except Exception:
                logger.warning("Bot session close failed", exc_info=True)


if __name__ == "__main__":
    refuse_optimized("vpn-bot (main.py)")
    try:
        asyncio.run(main())
    except SingleInstanceError as exc:
        logger.error("%s", exc)
        raise SystemExit(1) from exc
    except SettingsError as exc:
        logger.error("Configuration error: %s", exc)
        raise SystemExit(1) from exc
    except StartupReconcileError as exc:
        logger.error("%s", exc)
        raise SystemExit(1) from exc
