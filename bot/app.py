
import asyncio
import dataclasses
import logging
import time
from functools import partial
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any, Protocol

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.enums import ParseMode
from bot.handlers.first_setup import SetupNotifier
from bot.fsm.ttl_storage import TTLMemoryStorage

from adapters import ip_asn
from adapters.awg_config import AwgConfigAdapter
from adapters.backup import BackupAdapter
from adapters.bot_releases import BotRelease, BotReleases
from adapters.clock import ClockProvider
from adapters.cloudflare_dns import CLOUDFLARE_API, CloudflareDns, CloudflareTokenFile, doh_resolve_a
from adapters.hysteria_auth_health import Hysteria2AuthHealthProbe
from adapters.hysteria_stats import HysteriaStatsAdapter
from adapters.warp_feed_fetcher import WarpFeedFetcher
from adapters.dante_users import DanteUserAdapter
from adapters.id_generator import IdGenerator
from adapters.ip_allocator import IpAllocator
from adapters.mtproxy import MtProxyAdapter
from adapters.privileged_helpers import PrivilegedHelperRunner
from adapters.shell_runner import ShellRunner
from adapters.systemctl import SystemCtlAdapter
from adapters.xray_config import XrayConfigAdapter, vless_inbound_present
from adapters.xray_stats import XrayStatsAdapter
from bot.access_notifier import AccessNotifier
from bot.container import Services
from bot.geo import geo_failed_text
from bot.miniapp import MiniAppNotifier
from bot.keyboards import geo as geo_keyboards
from bot.backend_health_views import TelegramRecoveryNotifier
from bot.handlers import admin, admin_access, admin_backup, admin_packages, admin_params, admin_bundles, admin_cert, admin_fleet, admin_geo, admin_key_templates, admin_key_type_sources, admin_key_types, admin_miniapp, admin_template_text, admin_dns, admin_domain, admin_drift, admin_fallback, admin_dashboard, admin_ipchange, admin_maintenance, admin_modules, admin_relay_setup, admin_relays, admin_repair, admin_rescue, admin_resilience, admin_rotation, admin_routing, admin_schedule, admin_servers, admin_site, admin_subscription_info, admin_user_texts, admin_warp, admin_warp_split, admin_warp_split_sources, admin_warp_split_ui, admin_wizard, backend_buttons, callbacks, common, devices, first_setup, key_bundles, keys, proxy, relay_hardening, relay_sshd, relay_watch, routing_rules, security, settings as settings_handler, ssh_port, start, ufw
from bot.bundle_choice import longest_screen
from bot.bundles import subscription_host
from bot.cert_views import offer_keyboard, offer_text
from bot.details import DetailsMiddleware
from bot.drift_views import host_alert_keyboard
from bot.keyboards.warp_split_sources_keyboard import warp_split_pending_keyboard
from bot.fleet_notifier import TelegramFleetScreen
from bot.relay_setup_notifier import TelegramSetupScreen
from bot.fleet_views import notice_keyboard as release_notice_keyboard, notice_text as release_notice_text
from bot.messages import cap_telegram_html, send_html_or_plain
from bot.progress import current_timer
from bot import site_views, user_text_screens
from bot.rotation_views import core_new_version_keyboard, core_new_version_text
from bot.packages_notice_views import notice_keyboard as packages_notice_keyboard
from bot.packages_notice_views import notice_text as packages_notice_text
from bot.packages_report import PackagesReporter
from bot.wizard_notifier import TelegramWizardNotifier
from bot.middlewares.access import BlockedUserMiddleware
from bot.input_prompt import InputPromptMiddleware, ShownMessagesMiddleware, typed_states
from bot.middlewares.config_cleanup import ConfigDocumentCleanupMiddleware
from bot.middlewares.live_refresh import LiveRefreshStopMiddleware
from bot.middlewares.locale import LocaleMiddleware
from bot.middlewares.maintenance import MaintenanceModeMiddleware
from bot.middlewares.notice_ok import NoticeOkMiddleware
from bot.nav import NavOriginMiddleware
from bot.rate_limit import RateLimiter
import config.settings as settings_module
import i18n
from config.settings import Settings
from db.database import Database
from models.enums import AuditEntityType, ProxyAccessType, VpnKeyType
from repositories.access_requests import AccessRequestRepository
from repositories.access_state import AccessStateRepository
from repositories.announcements import AnnouncementRepository
from repositories.audit_log import AuditLogRepository
from repositories.claimed_superadmins import ClaimedSuperadminRepository
from repositories.dashboard import DashboardRepository
from repositories.devices import FILE_NAME as DEVICES_FILE, DeviceStore
from repositories.key_bundles import KeyBundleRepository
from repositories.key_templates import KeyTemplateRepository
from repositories.key_types import KeyTypeRepository
from repositories.routing_profiles import RoutingRepository
from repositories.protocol_modules import ProtocolModulesRepository
from repositories.proxy_entries import ProxyRepository
from repositories.proxy_accesses import ProxyAccessRepository
from repositories.failover import FailoverRepository
from repositories.relays import RelayRepository
from repositories.traffic_stats import TrafficStatsRepository
from repositories.trial_requests import TrialKeyRequestRepository
from repositories.user_limits import UserLimitsRepository
from repositories.user_texts import UserTextRepository
from repositories.users import UserRepository
from repositories.maintenance_settings import MaintenanceSettingsRepository
from repositories.server_status_settings import ServerStatusSettingsRepository
from repositories.warp_split_sources import WarpSplitSourceRepository
from repositories.vpn_keys import VpnKeyRepository
from repositories.totp import TotpRepository
from repositories.dns_records import DnsRecordsRepository
from repositories.wizard_runs import WizardRunRepository
from services.access_approval import AccessApprovalService
from services.access_state import AccessStateService
from services.anomaly_detection import AnomalyDetectionService
from services.auto_refresh import LiveRefreshManager
from services.announcements import AnnouncementService
from services.audit import AuditService
from services.awg import AwgService
from services.backend_health import HY2_AUTH_SILENT, STARTUP_FAILED, BackendHealth, BackendType
from services.backend_recovery import BackendRecovery, RecoveryTarget
from services.dashboard import DashboardService
from services.devices import DeviceService
from services.hysteria import HysteriaService
from services.key_bundle_views import KeyBundleViewService
from services.key_bundles import KeyBundleService
from services.key_naming import SingleNames
from services.key_templates_admin import KeyTemplateService
from services.key_titles import name_types_by
from services.key_types import KeyTypeCatalog
from services.key_types_admin import KeyTypeService
from services.errors import ServiceError
from services.fleet import FleetService, RelayEnd, Server, Tell
from services.geo_admin import GeoService
from services.relay_pairing import checkout_of
from services.miniapp import MiniAppService
from services.notices import with_ok
from services.routing_admin import RoutingService
from services.key_expiry import KeyExpiryService
from services.maintenance import MaintenanceService
from services.retention import DataRetentionService
from services.notes import NotesService
from services.online_clients import OnlineClientsService
from services.first_setup import FirstSetupService, host_ipv4s
from services.heartbeat import Heartbeat
from services.protocol_install import ProtocolInstallService
from services.protocol_modules import ProtocolModulesService
from services.protocol_uninstall import ProtocolUninstallService, UninstallRegistry
from services.proxy import ProxyService
from services.proxy_endpoint import ProxyEndpoints
from services.relay import RelayCatalog
from services.host_check import HostCheckMonitor
from services.relay_hardening import RelayHardeningMonitor
from services.relay_drill import RelayDrillService
from services.relay_failover import RelayFailoverService
from services.relay_failover_monitor import RelayFailoverMonitor, RuChecks
from services.relay_net import RelayNetMonitor
from services.relay_personal_key import PersonalKeyMonitor
from services.relay_sshd_override import SshdOverrideMonitor
from services.servers import ServerService
from services.ssh_port import SshPortMonitor
from services.main_watch import MainWatchService
from services.rescue import RescueService
from services.ufw import UfwApplier, UfwDeadmanMonitor
from aiogram.types import BufferedInputFile, InlineKeyboardMarkup

from services.relay_access import RelayAccess
from services.relay_setup import RelaySetup
from services.relay_setup_ssh import RelaySetupClient
from services.relay_health import AdminsUnreachable, broadcast_to_admins, build_relay_health_supervisor, deliver_to_admins
from services.cert import CertService
from services.cert_coverage import CertCoverage, WildcardOffer
from services.settings_params import SettingsParamsService
from services.drift import DriftService
from services.repair import RepairService
from services.subscription_info import SubscriptionInfoService
from services.subscription_switch import SubscriptionSwitchService
from services.site import SiteService
from services.site_events import SiteEventsMonitor
from services.dns import DnsService
from services.dns_impact import DnsImpact
from services.fallback import FallbackService
from services.domain_change import DomainChangeService
from services.compromise import CompromiseService
from services.core_update import CoreUpdateService
from services.display_zone import DisplayZoneService
from services.packages import PackagesService
from services.packages_notices import Told as PackagesTold
from services.reality_rotation import RealityRotationService
from services.ip_change import IpChangeService
from adapters.egress_ip import egress_ipv4
from services.failover_start import FailoverStart
from services.fallback_auto import GAP_SECONDS, FallbackAutoSwitch
from services.relay_reboot_slots import RelayRebootSlots
from services.relays import RelayService, resolve_ipv4, warn_legacy_relay_env
from services.relay_ssh import RelayAgentClient, RelayKeyStore, jump_key_store
from services.server_status import ServerStatusService
from services.socks5 import Socks5Service
from services.superadmin_claim import SuperadminClaimService, claim_status
from services.full_backup import FullBackupService, warn_legacy_offsite_env
from services.full_backup import last_backup_time as full_backup_last_time
from services.postboot import PostbootService
from services.superadmins import SuperadminSet
from services.totp import TotpService
from services.wizard import WizardService
from services.mtproto import MtProtoService
from services.traffic_stats import TrafficStatsService
from services.trial_access import TrialAccessService
from services.user_texts import UserTextService
from services.user_texts_admin import UserTextAdmin
from services.user_locks import UserLockManager
from services.users import UserService
from services.vpn_keys import VpnKeyQueryService
from services.warp_split_feeds import WarpSplitFeedService
from services.xray import XrayService
from services.tracked_ops import TrackedOps
from warp.manager import WarpManager
from warp.proxy_egress import make_send_through_provider
from warp.split_analysis import Thresholds
from warp.split_manager import ApplyOutcome, WarpSplitManager

logger = logging.getLogger(__name__)


class StartupReconcileError(RuntimeError):
    """Raised when a backend's startup reconciliation fails fatally and the bot must
    not continue. Propagates out of create_app so main.py aborts with a clean exit
    instead of running with a silently broken data plane."""


class _UninstalledView(Protocol):
    def is_uninstalled(self, name: str) -> bool: ...


def _removed(uninstalled: _UninstalledView | None, name: str) -> bool:
    """True when *name* was removed from the host (protocol uninstall marker).

    Asked on EVERY pass of a background loop, not once at start: a protocol can be
    removed from the panel while the bot runs, and from then on nothing may keep
    talking to its (gone) backend.
    """
    return uninstalled is not None and uninstalled.is_uninstalled(name)


async def _prune_traffic_history(traffic_stats: TrafficStatsService) -> None:
    # traffic_hourly retention rides on the pollers that fill the table rather
    # than on a task of its own. Throttled to once an hour inside the service, so
    # three loops calling it cost one DELETE an hour.
    try:
        await traffic_stats.prune_hourly_history()
    except Exception:
        logger.warning("traffic_hourly retention failed", exc_info=True)


async def _awg_stats_loop(
    traffic_stats: TrafficStatsService, interval: int, uninstalled: _UninstalledView | None = None
) -> None:
    while True:
        if not _removed(uninstalled, "awg"):
            try:
                await traffic_stats.refresh_all_awg()
            except Exception:
                logger.warning("AWG background stats collection failed", exc_info=True)
        # Retention is a database job, not a backend call: it runs either way.
        await _prune_traffic_history(traffic_stats)
        await asyncio.sleep(interval)


async def _xray_stats_loop(
    traffic_stats: TrafficStatsService, interval: int, uninstalled: _UninstalledView | None = None
) -> None:
    # statsquery is read without -reset (non-destructive), so manual stat views poll
    # it live; this loop only keeps the cache warm between them so the dashboard
    # stays fresh without user interaction (see TrafficStatsService.refresh_all_xray).
    while True:
        if not _removed(uninstalled, "xray"):
            try:
                await traffic_stats.refresh_all_xray()
            except Exception:
                logger.warning("Xray background stats collection failed", exc_info=True)
        await _prune_traffic_history(traffic_stats)
        await asyncio.sleep(interval)


async def _hysteria_stats_loop(
    traffic_stats: TrafficStatsService, interval: int, uninstalled: _UninstalledView | None = None
) -> None:
    # GET /traffic is read without ?clear (non-destructive), so manual per-key views
    # poll it live; this loop only keeps the cache warm between them, mirroring the
    # Xray loop (see TrafficStatsService.refresh_all_hysteria). A no-op when the
    # Traffic Stats API is not configured.
    while True:
        if not _removed(uninstalled, "hysteria2"):
            try:
                await traffic_stats.refresh_all_hysteria()
            except Exception:
                logger.warning("Hysteria2 background stats collection failed", exc_info=True)
        await _prune_traffic_history(traffic_stats)
        await traffic_stats.until_next_hysteria_poll(interval)


async def _hysteria_health_loop(
    probe: Hysteria2AuthHealthProbe,
    backend_health: BackendHealth,
    interval: int,
    uninstalled: _UninstalledView | None = None,
) -> None:
    # Poll hy2_auth /healthz and reflect it in backend_health so the dashboard and
    # health panel show "Hysteria2: OK/DEGRADED" like Xray/AWG. Hysteria2 has no
    # data-plane apply — its mutations are pure DB writes that never call
    # require_mutation_allowed — so a degraded mark here is purely informational
    # (data-plane liveness) and never blocks issuance/revocation. Once Hysteria2 is
    # removed from the host there is no hy2_auth to probe: it is reported as
    # removed, never as degraded.
    while True:
        if _removed(uninstalled, "hysteria2"):
            backend_health.mark_uninstalled(VpnKeyType.HYSTERIA2)
        else:
            try:
                if await probe.healthy():
                    backend_health.mark_healthy(VpnKeyType.HYSTERIA2)
                else:
                    backend_health.mark_degraded(VpnKeyType.HYSTERIA2, HY2_AUTH_SILENT)
            except Exception:
                logger.warning("Hysteria2 health probe failed", exc_info=True)
        await asyncio.sleep(interval)


async def create_app(settings: Settings) -> tuple[Bot, Dispatcher, Database, BackendHealth, Services]:
    db = Database(
        settings.db_path,
        synchronous=settings.sqlite_synchronous,
        spider_x_pool=settings.xray_spider_x_pool,
    )
    await db.connect()
    try:
        return await _build_app(settings, db)
    except BaseException:
        # create_app is not atomic: if startup fails after connect() (bootstrap,
        # admin seeding, reconciliation, …) close the DB so the aiosqlite
        # connection/background thread is not leaked when startup aborts.
        with suppress(Exception):
            await db.close()
        raise


def bot_session(settings: Settings) -> AiohttpSession | None:
    """The Bot API session: None (aiogram's api.telegram.org) unless TELEGRAM_API_BASE."""
    if not settings.telegram_api_base:
        return None
    return AiohttpSession(api=TelegramAPIServer.from_base(settings.telegram_api_base))


async def _log_superadmin_state(
    superadmins: SuperadminSet, claims: ClaimedSuperadminRepository, claim_path: Path
) -> None:
    """One line on who administers this bot — loud when the answer is nobody."""
    if len(superadmins) > 0:
        logger.info(
            "Superadmins: %d from ADMIN_IDS, %d claimed", len(superadmins.configured), len(superadmins.claimed)
        )
        return
    if await claims.any_superadmin():
        logger.warning(
            "ADMIN_IDS is empty and nobody has claimed the bot, but users with the SUPERADMIN role "
            "exist in the database: they keep their role but receive no alerts — set ADMIN_IDS in .env"
        )
        return
    status = claim_status(claim_path, time.time())
    if status == "pending":
        logger.info("No superadmin yet: waiting for the install claim link (%s)", claim_path)
        return
    logger.warning(
        "NO SUPERADMIN: ADMIN_IDS is empty, nobody has claimed the bot and the install claim is %s "
        "(%s). Nobody can administer this bot. Issue a new claim link with "
        "`sudo bash install.sh --reclaim`, or set ADMIN_IDS in .env and restart.",
        status,
        claim_path,
    )


async def _build_app(
    settings: Settings, db: Database
) -> tuple[Bot, Dispatcher, Database, BackendHealth, Services]:
    await db.bootstrap()

    # What the owner says to the users (docs/user-texts.md): read before anything can be sent.
    user_text_service = UserTextService(UserTextRepository(db))
    await user_text_service.load()

    # The effective superadmins (services/superadmins.py): ADMIN_IDS + the users who
    # claimed the bot. From here on settings.admin_ids IS that live set, so every
    # consumer below — roles, alerts, the command menu, maintenance — sees a claim
    # the moment it is committed.
    claimed_superadmins_repo = ClaimedSuperadminRepository(db)
    superadmins = SuperadminSet(settings.admin_ids, await claimed_superadmins_repo.list_ids())
    settings = dataclasses.replace(settings, admin_ids=superadmins)
    claim_path = settings_module.SUPERADMIN_CLAIM_PATH
    await _log_superadmin_state(superadmins, claimed_superadmins_repo, claim_path)

    clock = ClockProvider()
    shell = ShellRunner(max_output_chars=4096)
    backup = BackupAdapter(clock, keep_last=settings.config_backup_keep_last)
    systemctl = SystemCtlAdapter(shell)
    helper_runner = PrivilegedHelperRunner(shell=shell) if settings.privilege_helpers_enabled else None
    ids = IdGenerator()
    user_locks = UserLockManager()
    backend_health = BackendHealth()

    users_repo = UserRepository(db)
    access_repo = AccessRequestRepository(db)
    announcement_repo = AnnouncementRepository(db)
    vpn_keys_repo = VpnKeyRepository(db)
    proxy_accesses_repo = ProxyAccessRepository(db)
    proxy_repo = ProxyRepository(db)
    audit_repo = AuditLogRepository(db)
    traffic_stats_repo = TrafficStatsRepository(db)
    trial_requests_repo = TrialKeyRequestRepository(db)

    protocol_modules_repo = ProtocolModulesRepository(db)
    protocol_modules_service = ProtocolModulesService(protocol_modules_repo, db)
    # Protocols removed from the HOST (their /etc/vpn-bot/uninstalled marker): read
    # before anything below can ask a backend for anything. A removed protocol is
    # off whatever protocol_modules says and cannot be switched back on.
    uninstall_registry = UninstallRegistry(settings.protocol_uninstall_marker_dir)
    removed_from_host = uninstall_registry.refresh()
    if removed_from_host:
        logger.info("Protocols removed from this host (uninstall markers): %s", ", ".join(sorted(removed_from_host)))
    protocol_modules_service.attach_uninstall_registry(uninstall_registry)
    # The main server's UFW is computed by scripts/vpn-bot-ufw-apply
    # (docs/host-state.md#the-firewall-ufw): switching a protocol on and removing one
    # from the host run its `apply` — through sudo in the helper model (exact-path
    # grant), directly as root otherwise.
    ufw_applier = UfwApplier(runner=PrivilegedHelperRunner(shell=shell, use_sudo=settings.privilege_helpers_enabled))
    protocol_modules_service.attach_firewall(ufw_applier)
    dashboard_repo = DashboardRepository(db)

    audit_service = AuditService(audit_repo, clock, users_repo)
    user_service = UserService(users=users_repo, settings=settings, clock=clock, audit=audit_service, user_locks=user_locks)
    await user_service.bootstrap_admins()
    superadmin_claim_service = SuperadminClaimService(
        db=db,
        claims=claimed_superadmins_repo,
        users=users_repo,
        audit=audit_service,
        superadmins=superadmins,
        claim_path=claim_path,
        clock=clock,
    )

    # Relays — ONE model, ONE service (services/relays.py, docs/relay.md): every
    # relay, whether the bot manages it over SSH with its one ed25519 key (an
    # agent) or it was set up by hand. The catalog is the in-process snapshot every
    # link builder reads; the relay service is its only writer and replaces it
    # after each change. The legacy RELAY_* variables are not read at all.
    relays_repo = RelayRepository(db)
    relay_catalog = RelayCatalog()
    # The admin's own key types (docs/key-types.md), read by everything that builds a link.
    # KeyTypeService is the only writer and replaces the snapshot after each change.
    key_type_catalog = KeyTypeCatalog()
    name_types_by(key_type_catalog)
    relay_keys = RelayKeyStore()
    # The jump key (next to the agent key): an external relay forwards it to the relays
    # in Russia — every one of them while the DNS names point at a spare server.
    relay_client = RelayAgentClient(ShellRunner(max_output_chars=200_000), relay_keys, jump_keys=jump_key_store())
    relay_service = RelayService(
        relays=relays_repo,
        users=user_service,
        audit=audit_service,
        clock=clock,
        catalog=relay_catalog,
        settings=settings,
        keys=relay_keys,
        client=relay_client,
        source_root=Path(__file__).resolve().parents[1],
    )
    warn_legacy_relay_env(settings)
    await relay_service.refresh_catalog()

    protocol_uninstall_service = ProtocolUninstallService(
        settings=settings,
        shell=shell,
        registry=uninstall_registry,
        modules=protocol_modules_service,
        modules_repo=protocol_modules_repo,
        users=user_service,
        audit=audit_service,
        backend_health=backend_health,
        relays=relays_repo,
        firewall=ufw_applier,
    )
    # The marker is the truth; the protocol_modules.uninstalled_* columns follow it.
    # A mismatch is logged as a warning and corrected, never a startup failure.
    await protocol_uninstall_service.reconcile_markers()

    access_service = AccessApprovalService(
        requests=access_repo,
        users=user_service,
        clock=clock,
        audit=audit_service,
    )

    # When WARP proxy egress is enabled, every Xray config write binds the freedom
    # outbound's egress source to the tunnel IP (sendThrough) so its traffic is
    # diverted into the tunnel by vpn-bot-warp-routes. Both adapters share it because
    # they write the same config.json (and therefore the same outbounds).
    warp_send_through = make_send_through_provider(
        enabled=settings.warp_proxy_egress_enabled,
        config_path=settings.warp_config_path,
    )
    xray_adapter = XrayConfigAdapter(
        config_path=settings.xray_config_path,
        service_name=settings.xray_service_name,
        apply_mode=settings.xray_apply_mode,
        inbound_tag=settings.xray_inbound_tag,
        allow_restart_on_rollback=settings.xray_allow_restart_on_rollback,
        backup=backup,
        systemctl=systemctl,
        shell=shell,
        stats_server=settings.xray_stats_server,
        helper_runner=helper_runner,
        helper_path=settings.xray_apply_helper_path,
        helper_staging_dir=settings.xray_helper_staging_dir,
        warp_send_through=warp_send_through,
        backup_keep=settings.xray_config_backup_keep,
    )
    # Second VLESS transport (XHTTP+REALITY) inbound. Shares the same config.json,
    # service, apply_mode and stats_server; only the inbound_tag differs. Both
    # adapters serialise on the same ConfigFileLock (keyed by config_path).
    #
    # The adapter is built from the *actual* presence of the XHTTP inbound in
    # config.json — NOT from XRAY_XHTTP_ENABLED. This keeps already-issued VLESS
    # (HTTP) keys revocable/deletable/reconcilable even after the flag is turned
    # back off (the flag gates only the issuance of NEW http keys: UI buttons +
    # create). When the inbound is absent (or the config is unreadable) the
    # adapter is None and the feature stays fully inert, identical to before.
    #
    # In the fallback topology the XHTTP inbound is the dest of vless-in's REALITY
    # fallback and carries `security: none` itself, so it is detected by VLESS
    # presence (not REALITY) and the adapter runs with require_reality=False: it
    # mutates only that inbound's settings.clients[] and never its (absent) REALITY.
    xray_xhttp_adapter = (
        XrayConfigAdapter(
            config_path=settings.xray_config_path,
            service_name=settings.xray_service_name,
            apply_mode=settings.xray_apply_mode,
            inbound_tag=settings.xray_xhttp_inbound_tag,
            allow_restart_on_rollback=settings.xray_allow_restart_on_rollback,
            backup=backup,
            systemctl=systemctl,
            shell=shell,
            stats_server=settings.xray_stats_server,
            helper_runner=helper_runner,
            helper_path=settings.xray_apply_helper_path,
            helper_staging_dir=settings.xray_helper_staging_dir,
            require_reality=False,
            warp_send_through=warp_send_through,
            backup_keep=settings.xray_config_backup_keep,
        )
        if vless_inbound_present(settings.xray_config_path, settings.xray_xhttp_inbound_tag)
        else None
    )
    xray_stats_adapter = XrayStatsAdapter(shell=shell, stats_server=settings.xray_stats_server)
    # Hysteria2 Traffic Stats API client — only when the operator configured it
    # (listen + secret). None keeps hy2 traffic/online/kick fully inert.
    hysteria_stats_adapter = (
        HysteriaStatsAdapter(
            listen=settings.hysteria2_stats_listen,
            secret=settings.hysteria2_stats_secret,
        )
        if settings.is_hysteria2_stats_ready()
        else None
    )
    # Loopback /healthz probe for the hy2_auth endpoint. Present whenever Hysteria2
    # is enabled (independent of the Traffic Stats API): it drives the background
    # health loop that marks the Hysteria2 backend degraded/healthy.
    hysteria_health_probe = (
        Hysteria2AuthHealthProbe(auth_listen=settings.hysteria2_auth_listen)
        if settings.hysteria2_enabled
        else None
    )
    awg_adapter = AwgConfigAdapter(
        config_path=settings.awg_config_path,
        interface=settings.awg_interface,
        backup=backup,
        shell=shell,
        persistent_keepalive=settings.awg_persistent_keepalive,
        helper_runner=helper_runner,
        helper_path=settings.awg_apply_helper_path,
        helper_staging_dir=settings.awg_helper_staging_dir,
    )
    ip_allocator = IpAllocator(vpn_keys_repo, settings.awg_network, settings.awg_server_address, awg_config=awg_adapter)
    dante_adapter = DanteUserAdapter(
        shell=shell,
        login_prefix=settings.socks5_login_prefix,
        system_user_shell=settings.socks5_system_user_shell,
        helper_runner=helper_runner,
        helper_path=settings.socks5_user_helper_path,
    )
    mtproxy_adapter = (
        MtProxyAdapter(
            shell=shell,
            systemctl=systemctl,
            service_name=settings.mtproto_service_name,
            binary_path=settings.mtproto_binary_path,
            run_user=settings.mtproto_run_user,
            run_group=settings.mtproto_run_group,
            proxy_secret_path=settings.mtproto_proxy_secret_path,
            proxy_multi_conf_path=settings.mtproto_proxy_multi_conf_path,
            managed_secrets_path=settings.mtproto_managed_secrets_path,
            managed_env_path=settings.mtproto_managed_env_path,
            managed_wrapper_path=settings.mtproto_managed_wrapper_path,
            backup_dir=settings.mtproto_backup_dir,
            port=settings.mtproto_port,
            internal_stats_port=settings.mtproto_internal_stats_port,
            workers=settings.mtproto_workers,
            apply_timeout_seconds=settings.mtproto_apply_timeout_seconds,
            rollback_on_apply_failure=settings.mtproto_rollback_on_apply_failure,
            keep_last_backups=settings.mtproto_keep_last_backups,
            helper_runner=helper_runner,
            helper_path=settings.mtproto_apply_helper_path,
            helper_staging_dir=settings.mtproto_helper_staging_dir,
        )
        if settings.mtproto_mode == "managed"
        else None
    )

    xray_service = XrayService(
        vpn_keys=vpn_keys_repo,
        users=user_service,
        adapter=xray_adapter,
        settings=settings,
        clock=clock,
        ids=ids,
        audit=audit_service,
        user_locks=user_locks,
        backend_health=backend_health,
        xhttp_adapter=xray_xhttp_adapter,
        relays=relay_catalog,
        modules=protocol_modules_service,
        types=key_type_catalog,
    )
    awg_service = AwgService(
        vpn_keys=vpn_keys_repo,
        users=user_service,
        adapter=awg_adapter,
        ip_allocator=ip_allocator,
        settings=settings,
        clock=clock,
        ids=ids,
        audit=audit_service,
        user_locks=user_locks,
        backend_health=backend_health,
        modules=protocol_modules_service,
        relays=relay_catalog,
    )
    hysteria_service = HysteriaService(
        vpn_keys=vpn_keys_repo,
        users=user_service,
        settings=settings,
        clock=clock,
        ids=ids,
        audit=audit_service,
        modules=protocol_modules_service,
        user_locks=user_locks,
        stats=hysteria_stats_adapter,
        relays=relay_catalog,
        types=key_type_catalog,
    )
    # Deleting a relay together with its keys removes each key through the very
    # path the key screen uses (backend, traffic archive, audit).
    relay_service.attach_key_deleters(
        {
            VpnKeyType.XRAY: xray_service.delete_xray_key,
            VpnKeyType.AWG: awg_service.delete_awg_key,
            VpnKeyType.HYSTERIA2: hysteria_service.delete_hysteria2_key,
        }
    )
    # block_user is reachable by moderators, who are neither superadmin nor the
    # key owner. Wire the *system* revokers (authorisation is already done by
    # block_user) so a moderator-initiated block actually revokes backend access
    # instead of failing with AccessDenied and leaving keys live.
    user_service.attach_key_management(
        vpn_keys_repo,
        {
            VpnKeyType.XRAY: lambda actor, key_id: xray_service.revoke_xray_key_system(
                key_id, actor_user_id=actor, action="xray_key_revoked", owed=True
            ),
            VpnKeyType.AWG: lambda actor, key_id: awg_service.revoke_awg_key_system(
                key_id, actor_user_id=actor, action="awg_key_revoked", owed=True
            ),
            VpnKeyType.HYSTERIA2: lambda actor, key_id: hysteria_service.revoke_hysteria2_key_system(
                key_id, actor_user_id=actor, action="hysteria2_key_revoked"
            ),
        },
    )
    # THE public address of each proxy now (services/proxy_endpoint.py): the fallback
    # mode routes it through the spare server; every place that shows a proxy reads this one.
    proxy_endpoints = ProxyEndpoints(settings)
    proxy_service = ProxyService(
        accesses=proxy_accesses_repo, users=user_service, settings=settings, endpoints=proxy_endpoints,
    )
    socks5_service = Socks5Service(
        accesses=proxy_accesses_repo,
        users=user_service,
        adapter=dante_adapter,
        settings=settings,
        clock=clock,
        audit=audit_service,
        user_locks=user_locks,
        backend_health=backend_health,
        endpoints=proxy_endpoints,
    )
    mtproto_service = MtProtoService(
        accesses=proxy_accesses_repo,
        users=user_service,
        settings=settings,
        clock=clock,
        audit=audit_service,
        adapter=mtproxy_adapter,
        user_locks=user_locks,
        backend_health=backend_health,
        endpoints=proxy_endpoints,
    )
    user_service.attach_proxy_access_management(
        proxy_accesses_repo,
        {
            ProxyAccessType.SOCKS5: socks5_service.revoke_socks5_proxy_system,
            ProxyAccessType.MTPROTO: mtproto_service.revoke_mtproto_proxy_system,
        },
    )
    # Disabling a protocol must revoke each key/access on the backend before the
    # DB row is removed — otherwise live access is orphaned with no DB trace.
    protocol_modules_service.attach_purge_handlers(
        users=user_service,
        audit=audit_service,
        vpn_keys=vpn_keys_repo,
        proxy_accesses=proxy_accesses_repo,
        key_purgers={
            VpnKeyType.XRAY: xray_service.delete_xray_key,
            VpnKeyType.AWG: awg_service.delete_awg_key,
            VpnKeyType.HYSTERIA2: hysteria_service.delete_hysteria2_key,
        },
        proxy_purgers={
            ProxyAccessType.SOCKS5: socks5_service.delete_socks5_proxy,
            ProxyAccessType.MTPROTO: mtproto_service.delete_mtproto_proxy,
        },
    )
    notes_service = NotesService(
        vpn_keys=vpn_keys_repo,
        proxies=proxy_repo,
        users=user_service,
        users_repo=users_repo,
        audit=audit_service,
    )
    vpn_key_service = VpnKeyQueryService(vpn_keys=vpn_keys_repo, users=user_service)
    traffic_stats_service = TrafficStatsService(
        stats=traffic_stats_repo,
        vpn_keys=vpn_keys_repo,
        users_repo=users_repo,
        users=user_service,
        awg=awg_adapter,
        xray=xray_stats_adapter,
        hysteria=hysteria_stats_adapter,
    )
    announcement_service = AnnouncementService(
        users=user_service,
        users_repo=users_repo,
        announcements=announcement_repo,
        audit=audit_service,
    )
    # Who has access now, and why not (services/access_state.py): the one place that suspends and
    # returns the keys and the SOCKS5 access of a person. The issuing services ask it first.
    key_bundles_repo = KeyBundleRepository(db)
    user_limits_repo = UserLimitsRepository(db)
    access_state_service = AccessStateService(
        rows=AccessStateRepository(db),
        limits=user_limits_repo,
        vpn_keys=vpn_keys_repo,
        accesses=proxy_accesses_repo,
        bundles=key_bundles_repo,
        users=user_service,
        settings=settings,
        audit=audit_service,
        clock=clock,
        user_locks=user_locks,
        # Hysteria2 first: a database write and a kick. A change of Xray's config takes seconds.
        backends={
            VpnKeyType.HYSTERIA2.value: hysteria_service,
            ProxyAccessType.SOCKS5.value: socks5_service,
            VpnKeyType.AWG.value: awg_service,
            VpnKeyType.XRAY.value: xray_service,
        },
        traffic=traffic_stats_service,
    )
    key_expiry_service = KeyExpiryService(
        vpn_keys=vpn_keys_repo,
        users=users_repo,
        xray=xray_service,
        awg=awg_service,
        hysteria=hysteria_service,
        audit=audit_service,
        clock=clock,
        notify_days=settings.key_expiry_notify_days,
        retention=DataRetentionService(announcements=announcement_repo, relays=relays_repo, clock=clock),
        access_state=access_state_service,
        keep_days=settings.key_expired_keep_days,
    )
    # All-in-one subscription bundles. Built on top of the per-protocol services
    # (it never re-implements their create/revoke/delete paths) and inert until
    # SUBSCRIPTION_ENABLED is turned on: with the flag off the UI offers nothing
    # and both services refuse every call.
    key_templates_repo = KeyTemplateRepository(db)
    key_bundle_service = KeyBundleService(
        bundles=key_bundles_repo,
        users=user_service,
        xray=xray_service,
        hysteria=hysteria_service,
        modules=protocol_modules_service,
        settings=settings,
        clock=clock,
        ids=ids,
        audit=audit_service,
        backend_health=backend_health,
        relays=relay_catalog,
        templates=key_templates_repo,
        types=key_type_catalog,
    )
    # Nothing new for a person who is paused or out of traffic.
    for issuer in (xray_service, awg_service, hysteria_service, socks5_service, mtproto_service, key_bundle_service):
        issuer.access = access_state_service
    device_service = DeviceService(
        store=DeviceStore(settings.db_path.with_name(DEVICES_FILE)), limits=user_limits_repo, bundles=key_bundles_repo,
        vpn_keys=vpn_keys_repo, users=user_service, settings=settings, audit=audit_service, clock=clock,
    )
    xray_service.devices = awg_service.devices = hysteria_service.devices = device_service
    access_state_service.hold_bundles = key_bundle_service.still
    access_notifier = AccessNotifier(
        access=access_state_service,
        users=users_repo,
        vpn_keys=vpn_keys_repo,
        bundles=key_bundles_repo,
        announcements=announcement_service,
    )
    access_state_service.tell = access_notifier.put
    traffic_stats_service.begin_periods = access_state_service.begin_periods
    # The single keys' names (docs/key-templates.md): one holder, read by both link builders.
    single_names = SingleNames(key_type_catalog)
    xray_service.single_names = single_names
    hysteria_service.single_names = single_names
    key_template_service = KeyTemplateService(
        repo=key_templates_repo, bundles=key_bundle_service, users=user_service, audit=audit_service,
        clock=clock, relays=relay_catalog, single_names=single_names, flag=settings.server_flag_emoji,
        types=key_type_catalog,
    )
    key_type_service = KeyTypeService(
        repo=KeyTypeRepository(db), templates=key_template_service, users=user_service, audit=audit_service,
        clock=clock, settings=settings,
    )
    key_template_service.copy_hidden = relays_repo.copy_hidden
    key_template_service.servers_changed = relay_service.reload
    # «✏️ Тексты бота» (docs/user-texts.md): the only writer of the owner's texts.
    user_text_admin = UserTextAdmin(
        repo=UserTextRepository(db), texts=user_text_service, users=user_service, audit=audit_service, clock=clock)
    # What is handed out through each server (docs/servers.md): the only writer of the policies.
    server_service = ServerService(
        relays=relay_service, bundles=key_bundle_service, templates=key_templates_repo, users=user_service,
        users_repo=users_repo, audit=audit_service, clock=clock,
        revokers={
            VpnKeyType.XRAY: xray_service.revoke_xray_key,
            VpnKeyType.AWG: awg_service.revoke_awg_key,
            VpnKeyType.HYSTERIA2: hysteria_service.revoke,
        },
        settle=(key_bundle_service.settle, xray_service.settle, awg_service.settle, hysteria_service.settle),
    )
    key_bundle_view_service = KeyBundleViewService(
        bundles=key_bundles_repo,
        users=user_service,
        settings=settings,
        audit=audit_service,
    )
    # The geo files the routing rules are looked up in (docs/geo-files.md).
    geo_service = GeoService(
        store=db, routing=RoutingRepository(db), templates=key_templates_repo, users=user_service, audit=audit_service,
        settings=settings, relays=lambda: relay_catalog.snapshot,
    )
    # The routing rules the subscriptions carry (docs/routing.md).
    routing_service = RoutingService(
        repo=RoutingRepository(db), templates=key_templates_repo, bundles=key_bundles_repo, users=user_service,
        audit=audit_service, clock=clock, bundle_for=key_bundle_view_service.get_for_actor,
        key_for=vpn_key_service.get_for_actor, in_bundle=vpn_keys_repo.is_bundle_member, geo=geo_service,
    )
    trial_access_service = TrialAccessService(
        trial_requests=trial_requests_repo,
        users_repo=users_repo,
        xray=xray_service,
        awg=awg_service,
        hysteria=hysteria_service,
        audit=audit_service,
        clock=clock,
    )

    # The detector and the fallback country lookups read the IP-to-ASN table from
    # the path Settings names (IP2ASN_DB_PATH), not from the raw environment.
    ip_asn.configure(settings.ip2asn_db_path)
    anomaly_detection_service = AnomalyDetectionService(
        vpn_keys=vpn_keys_repo,
        awg=awg_adapter,
        xray_service=xray_service,
        awg_service=awg_service,
        admin_ids=settings.admin_ids,
        window_seconds=settings.anomaly_window_seconds,
        unique_nets=settings.anomaly_unique_nets,
        auto_revoke=settings.anomaly_auto_revoke,
        cooldown_seconds=settings.anomaly_cooldown_seconds,
        xray_access_log_path=settings.xray_access_log_path,
        concurrent_window_seconds=settings.anomaly_concurrent_window_seconds,
        hysteria_stats=hysteria_stats_adapter,
        hysteria_service=hysteria_service,
        hysteria2_max_conn=settings.anomaly_hysteria2_max_conn,
        backend_health=backend_health,
        uninstalled=uninstall_registry,
        # Alert shaping only: lets an alert about a bundle child name the bundle
        # the user actually holds, and roll several children of one bundle into a
        # single alert. Detection is untouched and still runs per child key.
        bundles=key_bundles_repo,
        # Relay egress IPs are not a client signal (L4 DNAT): never recorded.
        # Re-read from the relays table at the start of every cycle.
        relays=relays_repo,
    )
    # ONE health verdict per relay: traffic through it (TLS, QUIC) and, for a relay
    # with an agent, the agent's own status — one latch, one alert per change.
    relay_health_supervisor = build_relay_health_supervisor(settings, relays_repo.list_all, relay_service.poll_agent)
    # The spare server (services/fallback.py, docs/failover.md): the origin, the DNS
    # failover set and the switch, through the DNS API with a token the admin enters in
    # the panel (adapters/cloudflare_dns.py). The health loop asks it which relays main
    # cannot be expected to reach right now (no alert storm).
    fallback_token = CloudflareTokenFile()
    # CLOUDFLARE_API_BASE: only the CI mock of the first setup's end-to-end job sets it.
    cf_base = settings.cloudflare_api_base or CLOUDFLARE_API
    # The bot's ONE Cloudflare token (the same file) and the DNS records it owns
    # (services/dns.py, docs/certificate.md): the failover's origin, the certificate's
    # names. Every A write is proxied=false; a token is checked before it is stored.
    # Every record the DNS editor shows is marked with whose it is and who reaches the
    # server through it (services/dns_impact.py) — read from these tables and .env.
    dns_records_repo = DnsRecordsRepository(db)
    failover_repo = FailoverRepository(db)
    dns_service = DnsService(
        repo=dns_records_repo,
        users=user_service,
        audit=audit_service,
        clock=clock,
        token_file=fallback_token,
        dns=CloudflareDns(fallback_token.load, base_url=cf_base),
        impact=DnsImpact(settings=settings, records=dns_records_repo, failover=failover_repo, relays=relays_repo),
    )
    fallback_service = FallbackService(
        repo=failover_repo,
        relays_repo=relays_repo,
        relays=relay_service,
        users=user_service,
        audit=audit_service,
        clock=clock,
        settings=settings,
        token_file=fallback_token,
        dns_service=dns_service,
        doh=doh_resolve_a,
        endpoints=proxy_endpoints,
        modules=protocol_modules_service,
    )
    await fallback_service.refresh_state()
    relay_health_supervisor.behind_hub = fallback_service.behind_hub
    # Of several external relays the one that answers is tried first (services/relays.py).
    relay_service.looks_dead = lambda relay_id: relay_health_supervisor.healthy(relay_id) is False
    # Main cut off from Russia, the spare server dead, main back: the switch itself — or,
    # with the failover off, one suggestion (services/fallback_auto.py). Two checks of main
    # from Russia are one run while no more than a pass is missing between them.
    fallback_auto = FallbackAutoSwitch(
        fallback_service, gap_seconds=max(GAP_SECONDS, 2.5 * settings.relay_health_interval),
    )
    relay_health_supervisor.pass_listeners.append(fallback_auto.observe)
    # «🛡 Отказоустойчивость» (docs/failover.md): what the internal relays are told to choose
    # from, the proxies' and the subscription's names through them. Every kept status of a
    # relay is compared with it, so a change cut short by a restart finishes by itself.
    relay_failover_service = RelayFailoverService(
        relays_repo=relays_repo, relays=relay_service, fallback=fallback_service, dns=dns_service,
        users=user_service, audit=audit_service, clock=clock, settings=settings,
        coverage=CertCoverage(path=settings.subscription_tls_cert, repo=failover_repo, shell=shell),
    )
    # «⏹ Выключить» pressed before there was a setting for it: the audit knows.
    await relay_failover_service.decided()
    await relay_failover_service.refresh()
    relay_service.status_listeners.append(relay_failover_service.relay_status)
    relay_service.catalog_listeners.append(relay_failover_service.refresh)
    # What they did, a dead internal relay, and whether Russia still reaches the
    # subscription and the keys (services/relay_failover_monitor.py).
    relay_failover_monitor = RelayFailoverMonitor(
        failover=relay_failover_service, relays=relay_service, store=db, admin_ids=settings.admin_ids, settings=settings,
    )
    relay_service.status_listeners.append(relay_failover_monitor.relay_status)
    relay_health_supervisor.pass_listeners.append(relay_failover_monitor.observe)
    ru_checks = RuChecks(
        failover=relay_failover_service, relays=relay_service, templates=key_templates_repo, store=db,
        admin_ids=settings.admin_ids, settings=settings, subscription_host=subscription_host(settings),
    )
    relay_health_supervisor.pass_listeners.append(ru_checks.observe)
    # «🔎 Проверить доступ»: which own server reaches a relay's SSH (services/relay_access.py).
    relay_access = RelayAccess(relays=relay_service, users=user_service, health=relay_health_supervisor, ssh_port=settings.ssh_port,
                               ru_report=lambda: ru_checks.last)
    # «🧪 Учебная проверка»: a relay in Russia through a spare for two minutes, on purpose.
    relay_drill_service = RelayDrillService(relays=relay_service, fallback=fallback_service, users=user_service, store=db, settings=settings)
    # The failover switches itself on (services/failover_start.py): a look after every change
    # of a relay, of the token, the origin, the names or its own settings, and on every pass —
    # the last of the pass's listeners, so a switch that has just begun is seen.
    failover_start = FailoverStart(relay_failover_service, drills=relay_drill_service)
    relay_service.catalog_listeners.append(failover_start.changed)
    for changes in (dns_service.listeners, fallback_service.listeners, relay_failover_service.listeners):
        changes.append(failover_start.kick)
    # Two relays never reboot at once (services/relay_reboot_slots.py).
    relay_reboot_slots = RelayRebootSlots(relay_service, store=db, busy=failover_start.busy)
    relay_health_supervisor.pass_listeners.append(relay_reboot_slots.observe)
    relay_health_supervisor.pass_listeners.append(failover_start.observe)
    # What the host check (vpn-bot-host-check.timer) last found; alerts the
    # superadmins on a change, remembering what it reported in schema_meta.
    host_check_monitor = HostCheckMonitor(store=db, admin_ids=settings.admin_ids, keyboard=host_alert_keyboard)
    # The decoy site's schedule of events: a pause and its coming end, each told once.
    site_events_monitor = SiteEventsMonitor(store=db, admin_ids=settings.admin_ids, keyboard=site_views.notice_keyboard)
    # The SSH port migration (docs/host-state.md#the-ssh-port): one message per step
    # to the superadmins; «Подтвердить» runs the root helper — through sudo in the
    # helper model (exact-path grant), directly as root otherwise.
    ssh_port_monitor = SshPortMonitor(
        store=db,
        admin_ids=settings.admin_ids,
        runner=PrivilegedHelperRunner(shell=shell, use_sudo=settings.privilege_helpers_enabled),
    )
    # A relay in phase 1 of its migration (its agent's status says so): asked once.
    relay_service.status_listeners.append(ssh_port_monitor.relay_status)
    # A relay still on SSH 22 / without the input filter (what install.sh leaves a new
    # relay with): «довести до нормы?» once per pairing (services/relay_hardening.py).
    relay_hardening_monitor = RelayHardeningMonitor(store=db, admin_ids=settings.admin_ids)
    relay_service.status_listeners.append(relay_hardening_monitor.relay_status)
    # A foreign file in a relay's sshd_config.d that re-opens password login (a hoster's
    # «password reset»): told once per file and mtime, with the button that removes it.
    sshd_override_monitor = SshdOverrideMonitor(
        store=db, admin_ids=settings.admin_ids,
        check=lambda relay_id: relay_service.sshd_check(None, relay_id),
    )
    relay_service.status_listeners.append(sshd_override_monitor.relay_status)
    # A relay whose root has no personal key (only the agent's / the jump key's command=
    # lines): its deploys neither enable key-only login nor move SSH — told once, in bold.
    personal_key_monitor = PersonalKeyMonitor(store=db, admin_ids=settings.admin_ids)
    relay_service.status_listeners.append(personal_key_monitor.relay_status)
    # A relay without DNS or egress (its agent's network check, agent 13+): one alert after
    # a few failed statuses in a row, one when it passes again (services/relay_net.py).
    relay_net_monitor = RelayNetMonitor(store=db, admin_ids=settings.admin_ids)
    relay_service.status_listeners.append(relay_net_monitor.relay_status)
    # A UFW policy change waiting for its proof (docs/host-state.md#the-firewall-ufw):
    # one message with «Подтвердить», one when it was confirmed or reverted.
    ufw_deadman_monitor = UfwDeadmanMonitor(
        store=db,
        admin_ids=settings.admin_ids,
        runner=PrivilegedHelperRunner(shell=shell, use_sudo=settings.privilege_helpers_enabled),
    )

    await audit_service.prune_old_audit_logs(settings.audit_retention_days)

    warp_manager = WarpManager(db=db, settings=settings, shell=shell)

    async def _warp_split_alert(text: str) -> None:
        """Broadcast a split-list alert to the admins, best effort.

        Mirrors WarpManager._broadcast_admins rather than reusing it: this fires
        for list/feed faults, which are independent of the tunnel-health alerts
        and must still reach the admin when the WARP module itself is stopped.
        """
        for admin_id in settings.admin_ids:
            try:
                # Names and errors from outside: a broken HTML falls back to plain text.
                await send_html_or_plain(bot, admin_id, text, reply_markup=with_ok())
            except Exception:
                logger.warning("Failed to send WARP split alert to admin %d", admin_id, exc_info=True)

    async def _warp_split_card(text: str) -> None:
        """Same broadcast, with the approve/decline buttons attached.

        Separate from ``_warp_split_alert`` so the service can stay free of
        aiogram: it decides *that* a change needs a decision, this decides what a
        decision looks like on Telegram. The buttons are superadmin-gated in the
        handler, never by hiding them — a callback can be fired by anyone who can
        see the message.
        """
        keyboard = warp_split_pending_keyboard()
        for admin_id in settings.admin_ids:
            try:
                await send_html_or_plain(bot, admin_id, text, reply_markup=keyboard)
            except Exception:
                logger.warning(
                    "Failed to send WARP split approval card to admin %d", admin_id, exc_info=True
                )

    async def _warp_split_audited(outcome: ApplyOutcome) -> None:
        """One audit row per applied list, carrying the +N/-N delta.

        Skipped when the apply was a no-op: a row saying "nothing changed" on
        every six-hourly refresh would bury the ones that did.
        """
        if outcome.unchanged:
            return
        details: dict[str, object] = {
            "count": outcome.count,
            "delta": outcome.delta_text,
            "added": list(outcome.added[:20]),
            "removed": list(outcome.removed[:20]),
        }
        if outcome.filtered:
            # Special-purpose ranges the apply left out (Z11-031).
            details["filtered"] = list(outcome.filtered[:20])
            details["filtered_count"] = len(outcome.filtered)
        await audit_service.write(
            actor_user_id=outcome.actor_user_id,
            action="warp_split_applied",
            entity_type=AuditEntityType.SYSTEM,
            entity_id="warp-split",
            details=details,
        )

    warp_split_manager = WarpSplitManager(
        list_path=settings.warp_split_list_path,
        apply_helper_path=settings.warp_split_apply_helper_path,
        awg_network=settings.awg_network,
        shell=shell,
        state_helper_path=settings.warp_split_state_helper_path,
        status_helper_path=settings.warp_status_helper_path,
        marker_path=settings.warp_split_disabled_marker_path,
        interface_name=settings.warp_interface,
        max_prefixes=settings.warp_split_max_prefixes,
        min_prefixlen=settings.warp_split_min_prefixlen,
        on_applied=_warp_split_audited,
        on_alert=_warp_split_alert,
    )
    warp_split_feed_service = WarpSplitFeedService(
        db=db,
        repo=WarpSplitSourceRepository(db),
        fetcher=WarpFeedFetcher(
            cache_dir=settings.warp_split_feed_cache_dir,
            timeout=float(settings.warp_split_feed_timeout_sec),
            max_bytes=settings.warp_split_feed_max_bytes,
        ),
        manager=warp_split_manager,
        mode=settings.warp_split_feeds_mode,
        thresholds=Thresholds(
            max_shrink_pct=settings.warp_split_max_shrink_pct,
            max_growth_pct=settings.warp_split_max_growth_pct,
            stale_after_sec=settings.warp_split_feed_stale_after_sec,
        ),
        confirm_streak=settings.warp_split_confirm_streak,
        alert_cooldown_sec=settings.warp_split_alert_cooldown_sec,
        fail_streak_alert=settings.warp_split_feed_fail_streak,
        notify=_warp_split_alert,
        notify_card=_warp_split_card,
    )

    server_status_service = ServerStatusService()
    server_status_settings_repo = ServerStatusSettingsRepository(db)
    # Restore the persisted detailed-metrics toggle so the sampler resumes
    # (or stays out of) background history collection across restarts.
    server_status_service.set_detailed(await server_status_settings_repo.get())
    maintenance_settings_repo = MaintenanceSettingsRepository(db)
    maintenance_service = MaintenanceService(maintenance_settings_repo, user_service, audit_service)
    # Restore the persisted maintenance flag so the request gate resumes the same
    # state across restarts (e.g. a crash mid-maintenance must not silently reopen).
    await maintenance_service.load()
    online_clients_service = OnlineClientsService(
        awg_adapter=awg_service.adapter,
        xray_stats=xray_stats_adapter,
        hysteria_stats=hysteria_stats_adapter,
    )
    auto_refresh_manager = LiveRefreshManager()

    dashboard_service = DashboardService(
        repo=dashboard_repo,
        access_requests=access_repo,
        trial_requests=trial_requests_repo,
        proxy_accesses=proxy_accesses_repo,
        audit_log=audit_repo,
        backend_health=backend_health,
        warp=warp_manager,
        last_backup=lambda: full_backup_last_time(db),
        modules=protocol_modules_service,
        clock=clock,
        db_path=settings.db_path,
    )

    async def _totp_alert(render: Callable[[], str]) -> None:
        """Five wrong TOTP codes in a row: every superadmin hears about it, in their
        own language (the active locale is the locked-out admin's)."""
        for admin_id in settings.admin_ids:
            try:
                admin = await users_repo.get_by_id(admin_id)
                with i18n.use_locale(admin.language if admin is not None else None):
                    text, markup = render(), with_ok()
                await bot.send_message(admin_id, text, reply_markup=markup)
            except Exception:
                logger.warning("Failed to send the TOTP lockout alert to admin %d", admin_id, exc_info=True)

    totp_service = TotpService(repo=TotpRepository(db), audit=audit_service, clock=clock, alert=_totp_alert)
    # The setup wizard launches its root helper through sudo in the helper model
    # (exact-path grant `vpn-bot-wizard launch *`), directly as root otherwise — the
    # same split as the UFW helper.
    wizard_service = WizardService(
        repo=WizardRunRepository(db),
        audit=audit_service,
        clock=clock,
        shell=shell,
        runner=PrivilegedHelperRunner(shell=shell, use_sudo=settings.privilege_helpers_enabled),
        store=db,
    )
    # «🔐 Сертификат и DNS» (services/cert.py): reads `vpn-bot-cert status --json` (sudo in
    # the helper model, the one exact grant), changes the certificate only through the
    # wizard's «cert» runs.
    cert_service = CertService(
        runner=PrivilegedHelperRunner(shell=shell, use_sudo=settings.privilege_helpers_enabled),
        wizard=wizard_service,
        dns=dns_service,
        users=user_service,
        settings=settings,
    )
    cert_service.client_hosts = relay_failover_service.client_hosts
    # A certificate issued or put back: what clients may get by its names is decided again.
    wizard_service.add_finish_listener(relay_failover_service.wizard_finished)
    failover_start.runs = wizard_service
    wizard_service.add_finish_listener(failover_start.wizard_finished)
    # A certificate without «*.<domain>»: the reissue is offered once.
    wildcard_offer = WildcardOffer(cert=cert_service, store=db, monotonic=time.monotonic)
    wizard_service.add_tick_hook(wildcard_offer.tick)

    # «🌐 Сайт» (services/site.py): reads `vpn-bot-site status --json` (sudo in the helper
    # model, the one exact grant), stages an uploaded archive in the bot's RuntimeDirectory,
    # changes the site only through the wizard's «site» runs — and after one, re-lays the
    # keys whose stored spiderX the new site no longer has.
    site_service = SiteService(
        runner=PrivilegedHelperRunner(shell=shell, use_sudo=settings.privilege_helpers_enabled),
        wizard=wizard_service,
        users=user_service,
        keys=vpn_keys_repo,
        audit=audit_service,
        clock=clock,
        staging_dir=settings.helper_staging_root / "site",
    )

    # «📦 Установить» (services/protocol_install.py): reads the host's paths, installs only
    # through the wizard's «protocol» runs; the firewall follows once a run succeeded.
    protocol_install_service = ProtocolInstallService(
        wizard=wizard_service,
        users=user_service,
        registry=uninstall_registry,
        firewall=ufw_applier,
        root=Path("/"),
        modules=protocol_modules_service,
    )

    # «⚙️ Параметры» (services/settings_params.py, docs/parameters.md): reads .env, changes it
    # only through the wizard's «settings» runs; a protocol switched on there gets its module
    # and the firewall as an installed one does.
    settings_params_service = SettingsParamsService(
        env_path=Path(__file__).resolve().parents[1] / ".env",
        store=db,
        users=user_service,
        wizard=wizard_service,
        audit=audit_service,
        clock=clock,
        protocol_on=protocol_install_service.follow,
    )

    # «⚠️ Что разошлось» (services/drift.py, docs/drift.md): what stopped an update — brought to
    # the repository by the wizard's «drift» runs, or left as it is for one update.
    drift_service = DriftService(
        store=db, users=user_service, wizard=wizard_service, clock=clock,
        answer_dir=settings.helper_staging_root / "wizard",
    )

    # «🔧 Починить» (services/repair.py, docs/repair.md): the wizard's «repair» runs from a
    # self-check's report; the parts that are the WARP managers' are answered through its asks.
    repair_service = RepairService(users=user_service, wizard=wizard_service, warp=warp_manager, split=warp_split_manager,
                                   answer_dir=settings.helper_staging_root / "wizard")

    # «🔗 All-in-One» on and off (services/subscription_switch.py, docs/subscription.md): the
    # wizard's «subscription» runs; the relays that carry main's ports follow.
    subscription_switch_service = SubscriptionSwitchService(
        users=user_service, wizard=wizard_service, bundles=key_bundles_repo,
        relays_follow=relay_failover_service.sync_in_background, relays_leave=relay_failover_service.subscription_leaves)

    # «🌐 Смена IP» (services/ip_change.py, docs/ip-change.md): the address drift detector
    # (WAN interface + egress against the address stored in schema_meta), the bot's part of
    # the wizard's «ipchange» runs — its A records and the failover set, answered through
    # the wizard's asks into its RuntimeDirectory — and «🔗 Ссылки на DNS-имя».
    ip_change_service = IpChangeService(
        store=db,
        settings=settings,
        shell=shell,
        egress=egress_ipv4,
        failover=FailoverRepository(db),
        records=DnsRecordsRepository(db),
        relays_repo=relays_repo,
        users=user_service,
        audit=audit_service,
        clock=clock,
        doh=doh_resolve_a,
        answer_dir=settings.helper_staging_root / "wizard",
        fallback=fallback_service,
        dns=dns_service,
        relays=relay_service,
        wizard=wizard_service,
        get_user=users_repo.get_by_id,
    )

    # «🌐 Смена домена» (services/domain_change.py, docs/domain-change.md): the bot's part of
    # the wizard's «domain» runs (its A records, the failover set, the direct links' name,
    # its relays' forward and TLS check), answered through the wizard's asks, and the
    # migration counter (`vpn-bot-domain-stats --json` through sudo — the exact grant —
    # and the subscription endpoint's hosts.json).
    domain_change_service = DomainChangeService(
        store=db,
        settings=settings,
        failover=FailoverRepository(db),
        records=DnsRecordsRepository(db),
        relays_repo=relays_repo,
        users=user_service,
        audit=audit_service,
        clock=clock,
        doh=doh_resolve_a,
        answer_dir=settings.helper_staging_root / "wizard",
        runner=PrivilegedHelperRunner(shell=shell, use_sudo=settings.privilege_helpers_enabled),
        cert=cert_service,
        fallback=fallback_service,
        dns=dns_service,
        relays=relay_service,
        wizard=wizard_service,
        ip_change=ip_change_service,
    )

    # «🔑 Ротация REALITY» (services/reality_rotation.py, docs/reality-rotation.md): the keys'
    # stored shortId (asked by the root helper), the grace, «обновите ключ» (through ip_change).
    reality_service = RealityRotationService(
        store=db,
        settings=settings,
        vpn_keys=vpn_keys_repo,
        failover=FailoverRepository(db),
        users=user_service,
        audit=audit_service,
        clock=clock,
        answer_dir=settings.helper_staging_root / "wizard",
        wizard=wizard_service,
        ip_change=ip_change_service,
    )
    # «🚨 Компрометация» (services/compromise.py, docs/compromise.md): the ticked secrets of the
    # bot (Hysteria2 / SOCKS5 passwords, subscription tokens, TOTP re-encryption) and the ONE
    # broadcast after the run.
    compromise_service = CompromiseService(
        store=db,
        vpn_keys=vpn_keys_repo,
        bundles=key_bundles_repo,
        accesses=proxy_accesses_repo,
        failover=FailoverRepository(db),
        users=user_service,
        audit=audit_service,
        clock=clock,
        answer_dir=settings.helper_staging_root / "wizard",
        hysteria=hysteria_service,
        socks5=socks5_service,
        totp=totp_service,
        reality=reality_service,
        wizard=wizard_service,
    )
    compromise_service.get_user = users_repo.get_by_id
    # «⬆️ Xray / Hysteria2» (services/core_update.py, docs/core-update.md): the installed and the
    # pinned versions, GitHub's releases (any version), the binaries the host kept, the settings,
    # the pin after a run that succeeded and the optional new-version notice.
    core_update_service = CoreUpdateService(store=db, shell=shell, users=user_service, audit=audit_service,
                                            wizard=wizard_service)
    # «🕒 Часовой пояс» (services/display_zone.py): in force before anything is shown.
    display_zone_service = DisplayZoneService(store=db, users=user_service, audit=audit_service)
    await display_zone_service.load()
    # Long operations the bot watches across a lost connection and its own restart
    # (services/tracked_ops.py): a relay's deploy, a relay's packages upgrade.
    tracked_ops = TrackedOps(db)
    failover_start.ops = tracked_ops
    # The scheduled update of the geo files, in the background.
    geo_service.cert_names = lambda: relay_failover_service.coverage.names
    geo_service.spawn = lambda work: tracked_ops.spawn(work, name="geo-scheduled")
    wizard_service.add_tick_hook(geo_service.tick)
    # The page of the template editor: whether it opens, and the wizard of its own domain.
    miniapp_service = MiniAppService(
        store=db, users=user_service, audit=audit_service, dns=dns_service, doh=doh_resolve_a, sni=settings.xray_sni,
        enabled=settings.subscription_enabled, cert_names=lambda: relay_failover_service.coverage.names, site_domain=site_service.domain,
    )
    miniapp_service.spawn = lambda work: tracked_ops.spawn(work, name="miniapp-check")
    key_template_service.editor_ready = miniapp_service.ready
    wizard_service.add_tick_hook(miniapp_service.tick)
    # «📦 Пакеты» (services/packages.py, docs/packages.md): the daily checks (main's
    # check.json, the relays' summaries), the main server's upgrade as a wizard run, the
    # relays' through their agents (followed with tracked_ops), the mode and its window.
    packages_service = PackagesService(store=db, users=user_service, audit=audit_service, wizard=wizard_service,
                                       relays=relay_service, tracked=tracked_ops)

    # «⬆️ Обновить все серверы» (services/fleet.py, docs/fleet-update.md): the relays one after
    # another, main last; the notice of a new release of the bot.
    async def _language_of(user_id: int) -> str | None:
        user = await users_repo.get_by_id(user_id)
        return user.language if user is not None else None

    checkout = Path(__file__).resolve().parents[1]
    fleet_service = FleetService(
        store=db, users=user_service, relays=relay_service, wizard=wizard_service, packages=packages_service,
        releases=BotReleases(lambda: checkout_of(checkout)[:2]), tracked=tracked_ops, audit=audit_service,
        root=checkout, timer=current_timer(), language=_language_of,
    )
    # «Добавить relay»: the bot logs in with the hoster's password or its own key and installs it
    # (services/relay_setup.py, docs/relay.md «The bot installs a relay»).
    relay_setup_service = RelaySetup(
        store=db, users=user_service, relays=relay_service, access=relay_access, ssh=RelaySetupClient(relay_client, checkout),
        tracked=tracked_ops, audit=audit_service, timer=current_timer(), locate=relay_failover_service.set_location,
        dns=dns_service, language=_language_of,
    )
    packages_service.held = fleet_service.busy
    failover_start.held += (fleet_service.busy, relay_setup_service.running)
    wizard_service.add_finish_listener(fleet_service.wizard_finished)
    wizard_service.add_tick_hook(fleet_service.tick)

    # «💾 Бэкап и восстановление» (services/full_backup.py, docs/backup-restore.md): the wizard's
    # read-only «backup» runs (root takes the full snapshot) encrypted with the offsite key and
    # sent — on request and every OFFSITE_BACKUP_INTERVAL —, a restore's upload decrypted,
    # checked and staged for the «restore» run, and after one the IP change and the relays.
    superadmin_set = settings.admin_ids
    full_backup_service = FullBackupService(
        wizard=wizard_service,
        store=db,
        audit=audit_service,
        users=user_service,
        staging_root=settings.helper_staging_root,
        key=lambda: settings.offsite_backup_encryption_key,
        interval=settings.offsite_backup_interval,
        bot_token=settings.bot_token,
        admins=lambda: superadmin_set,
        relays=relay_service,
        relays_repo=relays_repo,
        firewall=ufw_applier,
    )
    # The old three-file backup's variables: one warning, never read. And a schedule that is
    # configured but cannot run (the wizard's helpers are not on the host) is said once.
    warn_legacy_offsite_env(settings.legacy_offsite_env_vars)
    if (problem := full_backup_service.schedule_problem()) is not None:
        logger.warning("Scheduled backup (OFFSITE_BACKUP_INTERVAL) cannot run: %s", problem)

    # «🔁 Безопасный ребут» and the report after a boot (services/postboot.py, docs/reboot.md):
    # one read-only «postboot» run per boot id, a couple of minutes after the boot — always
    # reported after a safe reboot, after any other boot as «📨 Отчёт после загрузки» says.
    postboot_service = PostbootService(wizard=wizard_service, store=db, audit=audit_service)

    # Xray, AWG and SOCKS5 come back by themselves (services/backend_recovery.py): the start's
    # reconcile again, with pauses, while a backend is marked as degraded.
    recovery_targets: dict[BackendType, RecoveryTarget] = {
        VpnKeyType.XRAY: RecoveryTarget(
            "xray", settings.xray_service_name, xray_service.startup_reconcile, config=settings.xray_config_path
        ),
        VpnKeyType.AWG: RecoveryTarget(
            "awg", f"awg-quick@{settings.awg_interface}", awg_service.startup_reconcile,
            interface=settings.awg_interface, config=settings.awg_config_path,
        ),
    }
    if settings.socks5_enabled:
        recovery_targets[ProxyAccessType.SOCKS5] = RecoveryTarget(
            "socks5", settings.socks5_service_name, socks5_service.reconcile_socks5_state
        )

    async def _units_in_work() -> bool:
        # The wizard's execute phase and a protocol's removal stop and start units on purpose.
        run = await wizard_service.active()
        return protocol_uninstall_service.running or (run is not None and run.phase == "execute")

    backend_recovery = BackendRecovery(
        health=backend_health,
        targets=recovery_targets,
        systemd=systemctl,
        store=db,
        module_on=protocol_modules_service.is_enabled,
        busy=_units_in_work,
        can_start=not settings.privilege_helpers_enabled,
    )
    backend_recovery.after_ok = access_state_service.settle_due

    # «🧭 Первичная настройка» (services/first_setup.py): walks the superadmin from a bare
    # install to a working protocol through the services above — never a second way.
    first_setup_service = FirstSetupService(
        repo=WizardRunRepository(db),
        clock=clock,
        users=user_service,
        wizard=wizard_service,
        dns=dns_service,
        cert=cert_service,
        install=protocol_install_service,
        firewall=ufw_applier,
        totp=totp_service,
        resolve=resolve_ipv4,
        host_addresses=lambda: host_ipv4s(shell),
        public_address=ip_change_service.public_ipv4,
    )

    # «🛟 Бот-спасатель» (services/rescue.py, docs/rescue-bot.md): a bot of its own that works while
    # this one does not. Here: its token, and the superadmins with their second factor.
    async def _rescue_probe(token: str) -> tuple[int, str]:
        async with Bot(token, session=bot_session(settings)) as other:
            me = await other.get_me()
        return me.id, me.username or ""

    async def _rescue_language(admin_id: int) -> str | None:
        admin = await users_repo.get_by_id(admin_id)
        return admin.language if admin is not None else None

    async def _rescue_may_offer() -> bool:
        return await first_setup_service.current() is None and not first_setup_service.nothing_installed()

    rescue_service = RescueService(
        users=user_service, audit=audit_service, store=db, totp=totp_service, admin_ids=settings.admin_ids, language=_rescue_language,
        runner=PrivilegedHelperRunner(shell=shell, use_sudo=settings.privilege_helpers_enabled),
        bot_token=settings.bot_token, api_base=settings.telegram_api_base, probe=_rescue_probe, may_offer=_rescue_may_offer,
    )
    totp_service.changed = rescue_service.poke
    totp_service.shared = rescue_service
    # «🛟 Следить за main» (services/main_watch.py): a relay abroad looks at this server from
    # outside and writes with the rescue bot's token.
    main_watch_service = MainWatchService(
        relays=relay_service, rescue=rescue_service, store=db, settings=settings, main_ipv4=fallback_service.main_ipv4,
        failover_on=lambda: relay_failover_service.config.enabled,
    )
    rescue_service.changed = main_watch_service.poke
    relay_failover_service.listeners.append(main_watch_service.poke)   # its message says what the failover does

    def _superadmins_changed() -> None:
        rescue_service.poke()
        main_watch_service.poke()

    superadmins.changed = _superadmins_changed
    relay_service.status_listeners.append(main_watch_service.relay_status)
    relay_service.leaving = main_watch_service.leaving
    wizard_service.add_finish_listener(main_watch_service.wizard_finished)

    services = Services(
        settings=settings,
        db=db,
        tracked_ops=tracked_ops,
        users=user_service,
        access=access_service,
        xray=xray_service,
        awg=awg_service,
        hysteria=hysteria_service,
        proxy=proxy_service,
        socks5=socks5_service,
        mtproto=mtproto_service,
        notes=notes_service,
        vpn_keys=vpn_key_service,
        traffic_stats=traffic_stats_service,
        audit=audit_service,
        announcements=announcement_service,
        backend_health=backend_health,
        key_expiry=key_expiry_service,
        trial_access=trial_access_service,
        anomaly_detection=anomaly_detection_service,
        warp=warp_manager,
        warp_split=warp_split_manager,
        warp_split_feeds=warp_split_feed_service,
        modules=protocol_modules_service,
        dashboard=dashboard_service,
        server_status=server_status_service,
        server_status_settings=server_status_settings_repo,
        online_clients=online_clients_service,
        auto_refresh=auto_refresh_manager,
        maintenance=maintenance_service,
        key_bundles=key_bundle_service,
        key_bundle_views=key_bundle_view_service,
        relays=relay_service,
        relay_health=relay_health_supervisor,
        relay_failover=relay_failover_service,
        ru_checks=ru_checks,
        relay_failover_monitor=relay_failover_monitor,
        failover_start=failover_start,
        relay_reboot_slots=relay_reboot_slots,
        relay_drill=relay_drill_service,
        relay_access=relay_access,
        relay_setup=relay_setup_service,
        hysteria_health_probe=hysteria_health_probe,
        protocol_uninstall=protocol_uninstall_service,
        host_check=host_check_monitor,
        site_events=site_events_monitor,
        backend_recovery=backend_recovery,
        ssh_port=ssh_port_monitor,
        relay_hardening=relay_hardening_monitor,
        sshd_override=sshd_override_monitor,
        personal_key=personal_key_monitor,
        ufw_deadman=ufw_deadman_monitor,
        superadmin_claim=superadmin_claim_service,
        totp=totp_service,
        wizard=wizard_service,
        fallback=fallback_service,
        fallback_auto=fallback_auto,
        dns=dns_service,
        cert=cert_service,
        protocol_install=protocol_install_service,
        site=site_service,
        first_setup=first_setup_service,
        ip_change=ip_change_service,
        settings_params=settings_params_service,
        drift=drift_service,
        repair=repair_service,
        rescue=rescue_service,
        main_watch=main_watch_service,
        fleet=fleet_service,
        subscription_switch=subscription_switch_service,
        domain_change=domain_change_service,
        full_backup=full_backup_service,
        postboot=postboot_service,
        reality=reality_service,
        compromise=compromise_service,
        core_update=core_update_service,
        packages=packages_service,
        display_zone=display_zone_service,
        key_templates=key_template_service,
        key_types=key_type_service,
        user_texts=user_text_admin,
        routing=routing_service,
        geo=geo_service,
        subscription_info=SubscriptionInfoService(store=db, users=user_service, audit=audit_service),
        miniapp=miniapp_service,
        servers=server_service,
        access_state=access_state_service,
        devices=device_service,
        access_notifier=access_notifier,
    )

    # «Выберите вид подписки» must fit one message: the service refuses a save that breaks it.
    key_template_service.choice_length = partial(longest_screen, services)

    async def longest_user_text(slot_id: str) -> int:
        return user_text_screens.longest_screen(slot_id, await user_text_screens.current_place(services))

    # So must every screen with a text of the owner's.
    user_text_admin.longest = longest_user_text
    await key_type_service.refresh()
    await key_template_service.refresh()
    await _startup_reconcile_keys(services)
    try:
        # What ended or ran out while the bot was down, and what an earlier run could not finish.
        await access_state_service.settle_start()
    except Exception:
        logger.warning("Access state: not settled at the start, the next pass repeats it", exc_info=True)

    bot = Bot(
        settings.bot_token,
        session=bot_session(settings),
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    # «Технические подробности» of what a helper said, at the end of the message (bot/details.py).
    bot.session.middleware(DetailsMiddleware())
    # The sign of life the rescue bot watches: every answered getUpdates (services/heartbeat.py).
    bot.session.middleware(Heartbeat())
    # What the bot shows while an update is handled: the prompts of the typed steps (bot/input_prompt.py).
    bot.session.middleware(ShownMessagesMiddleware())
    key_expiry_service.bot = bot
    access_notifier.bot = bot
    trial_access_service.bot = bot
    anomaly_detection_service.bot = bot
    relay_health_supervisor.bot = bot

    async def _admins_notify(text: str, markup: InlineKeyboardMarkup | None) -> None:
        await broadcast_to_admins(bot, settings.admin_ids, text, markup)

    async def _failover_notify(text: str, markup: InlineKeyboardMarkup | None) -> None:
        # Raises when no admin got it: kept and sent on a later pass.
        await deliver_to_admins(bot, settings.admin_ids, text, markup)

    async def _relay_place_card(text: str, markup: InlineKeyboardMarkup | None) -> None:
        """«Где стоит relay?» with its two answers: no «✅ Ок» under it. Raises when no admin
        got it: asked again later."""
        delivered = 0
        for admin_id in settings.admin_ids:
            try:
                await bot.send_message(admin_id, text, reply_markup=markup)
                delivered += 1
            except Exception:
                logger.warning("Failed to ask admin %d where a relay stands", admin_id, exc_info=True)
        if settings.admin_ids and not delivered:
            raise AdminsUnreachable("nobody was asked where a relay stands")

    fallback_auto.notify = _failover_notify
    failover_start.notify = _failover_notify
    failover_start.ask = _relay_place_card
    relay_reboot_slots.notify = _failover_notify

    async def _core_notify(component: str, tag: str) -> None:
        # Raises when no admin got it: the release is then not marked told and is tried again.
        await deliver_to_admins(bot, settings.admin_ids, core_new_version_text(component, tag),
                                core_new_version_keyboard(component))

    # A new stable release of an installed core, once per version — when the setting is on.
    core_update_service.notify = _core_notify

    async def _wildcard_notify(domain: str, wildcard: str) -> None:
        # Raises when no admin got it: offered again on a later pass.
        await deliver_to_admins(bot, settings.admin_ids, offer_text(domain, wildcard), offer_keyboard(wildcard))

    wildcard_offer.notify = _wildcard_notify

    async def _geo_notify(error: ServiceError) -> None:
        await broadcast_to_admins(bot, settings.admin_ids, geo_failed_text(error), geo_keyboards.back_keyboard())

    geo_service.notify = _geo_notify
    miniapp_notifier = MiniAppNotifier(bot, services)
    miniapp_service.show, miniapp_service.tell = miniapp_notifier.show, miniapp_notifier.tell

    async def _packages_notify(told: PackagesTold) -> None:
        # Raises when no admin got it: the notice is then not remembered and is told again.
        await deliver_to_admins(bot, settings.admin_ids, cap_telegram_html(packages_notice_text(told)), packages_notice_keyboard(told))

    # Whatever the packages have to say by themselves, at the level the admin chose
    # (services/packages_notices.py); the report of a relay's run an admin started.
    packages_service.notify = _packages_notify
    packages_service.report = PackagesReporter(bot)

    # The address drift alert (once per expected → new) and «обновите ключ» to the owners.
    ip_change_service.notify = _admins_notify
    # A safe reboot whose timer found the gate red and did not reboot.
    postboot_service.notify = _admins_notify
    ip_change_service.bot = bot
    compromise_service.bot = bot
    host_check_monitor.bot = bot
    site_events_monitor.bot = bot
    backend_recovery.notifier = TelegramRecoveryNotifier(
        bot=bot, admin_ids=settings.admin_ids, can_start=not settings.privilege_helpers_enabled
    )
    ssh_port_monitor.bot = bot
    rescue_service.bot = bot
    relay_hardening_monitor.bot = bot
    sshd_override_monitor.bot = bot
    personal_key_monitor.bot = bot
    relay_net_monitor.bot = bot
    relay_failover_monitor.bot = bot
    ru_checks.bot = bot
    ufw_deadman_monitor.bot = bot
    warp_manager.bot = bot
    wizard_notifier = TelegramWizardNotifier(bot=bot, service=wizard_service, admin_ids=settings.admin_ids)
    wizard_service.notifier = wizard_notifier
    # «⬆️ Обновить все серверы»: its one message; the main server's update is a step in it.
    fleet_screen = TelegramFleetScreen(bot, fleet_service)
    fleet_service.screen = fleet_screen.show
    setup_screen = TelegramSetupScreen(bot, relay_setup_service)
    relay_setup_service.screen, relay_setup_service.hand_over = setup_screen.show, setup_screen.hand_over
    wizard_notifier.elsewhere_moves, wizard_notifier.elsewhere_over = fleet_screen.wizard_progress, fleet_screen.wizard_finished

    async def _update_relay(actor: int, relay_id: int, tell: Tell) -> RelayEnd:
        return await admin_relays.update_relay_for_fleet(services, actor, relay_id, tell)

    fleet_service.update_relay = _update_relay

    async def _release_notify(release: BotRelease, behind: list[Server]) -> None:
        # Raises when no admin got it: the release is then not marked told and is tried again.
        await deliver_to_admins(bot, settings.admin_ids, cap_telegram_html(release_notice_text(release, behind)),
                                release_notice_keyboard(release, behind))

    fleet_service.notify = _release_notify
    first_setup_service.notify = SetupNotifier(bot, first_setup_service)

    async def _send_document(chat_id: int, data: bytes, filename: str, caption: str) -> bool:
        await bot.send_document(chat_id, BufferedInputFile(data, filename=filename), caption=caption)
        return True

    async def _send_message(chat_id: int, text: str, reply_markup: InlineKeyboardMarkup | None = None) -> int | None:
        sent = await bot.send_message(chat_id, text, reply_markup=reply_markup)
        return sent.message_id

    full_backup_service.send_document = _send_document
    full_backup_service.send_message = _send_message
    # FSM state is in-memory only — bot restart clears in-progress wizards.
    # TTLMemoryStorage expires sessions idle for >30 min via the fsm_cleanup_loop
    # background task started in main.py.
    dp = Dispatcher(storage=TTLMemoryStorage(ttl_seconds=1800))
    dp.workflow_data["services"] = services
    dp.workflow_data["rate_limiter"] = RateLimiter()
    user_service.attach_state_clearer(
        lambda user_id: dp.fsm.get_context(bot=bot, chat_id=user_id, user_id=user_id).clear()
    )

    # Locale runs as the outermost outer-middleware so the user's stored language
    # is active for everything downstream — including the maintenance and blocked
    # banners, which are localized. It does one get_user (the same lookup the
    # blocked gate already performs), so the net DB cost is unchanged. Maintenance
    # then gates the update (short-circuits non-superadmins with the banner before
    # the blocked gate or any handler sees it), and the blocked gate runs last.
    maintenance_middleware = MaintenanceModeMiddleware(maintenance_service, settings)
    blocked_middleware = BlockedUserMiddleware(user_service)
    locale_middleware = LocaleMiddleware(user_service)
    for observer in (
        dp.message,
        dp.callback_query,
        dp.edited_message,
        dp.inline_query,
        dp.channel_post,
        dp.my_chat_member,
    ):
        observer.outer_middleware(locale_middleware)
        if observer is dp.callback_query:
            # «✅ Ок» closes a message and ends here: before the gates and the cleanups below.
            observer.outer_middleware(NoticeOkMiddleware())
        observer.outer_middleware(maintenance_middleware)
        observer.outer_middleware(blocked_middleware)

    # Where a section was opened from (bot/nav.py): strips the origin off a callback
    # before any filter sees it, and carries it through a typed step.
    nav_origin_middleware = NavOriginMiddleware()
    dp.callback_query.outer_middleware(nav_origin_middleware)
    dp.message.outer_middleware(nav_origin_middleware)
    # A user who presses anything or sends anything has left their live panel: its
    # refresh loop stops (bot/middlewares/live_refresh.py) — the panel has no timer.
    live_refresh_middleware = LiveRefreshStopMiddleware()
    dp.callback_query.outer_middleware(live_refresh_middleware)
    dp.message.outer_middleware(live_refresh_middleware)
    # Runs after the blocked-user gate so the cleanup only fires for callbacks
    # that are actually about to be handled.
    dp.callback_query.outer_middleware(ConfigDocumentCleanupMiddleware())

    dp.include_router(start.router)
    # Early: its FSM-state message handlers read the TOTP codes, and the gate of a
    # dangerous action can be asked from any screen.
    dp.include_router(security.router)
    # Early too: what the editor of the templates sends back comes whatever is being typed now.
    dp.include_router(admin_miniapp.router)
    dp.include_router(common.router)
    dp.include_router(settings_handler.router)
    dp.include_router(admin.router)
    dp.include_router(admin_access.router)
    dp.include_router(devices.router)
    dp.include_router(admin_dashboard.router)
    dp.include_router(admin_warp.router)
    dp.include_router(admin_warp_split.router)
    dp.include_router(admin_warp_split_ui.router)
    # The wsplit:src* callbacks are disjoint from the ones above (a trailing colon
    # keeps "wsplit:srcdel:" from matching "wsplit:srcdelok:"), so the relative
    # order of these two routers does not change behaviour.
    dp.include_router(admin_warp_split_sources.router)
    dp.include_router(admin_modules.router)
    dp.include_router(admin_fallback.router)
    # After admin_fallback: its last handler takes every other callback of the section.
    dp.include_router(admin_resilience.router)
    # Before the relays: it answers the buttons of theirs that it replaced.
    dp.include_router(admin_servers.router)
    dp.include_router(admin_relays.router)
    dp.include_router(admin_relay_setup.router)
    dp.include_router(admin_maintenance.router)
    dp.include_router(ssh_port.router)
    dp.include_router(relay_hardening.router)
    dp.include_router(relay_sshd.router)
    dp.include_router(relay_watch.router)
    dp.include_router(backend_buttons.router)
    dp.include_router(ufw.router)
    dp.include_router(admin_wizard.router)
    dp.include_router(admin_fleet.router)
    dp.include_router(admin_cert.router)
    dp.include_router(admin_dns.router)
    dp.include_router(admin_site.router)
    dp.include_router(admin_backup.router)
    dp.include_router(admin_ipchange.router)
    dp.include_router(admin_domain.router)
    dp.include_router(admin_rotation.router)
    dp.include_router(admin_packages.router)
    dp.include_router(admin_schedule.router)
    dp.include_router(admin_params.router)
    dp.include_router(admin_drift.router)
    dp.include_router(admin_repair.router)
    dp.include_router(admin_rescue.router)
    dp.include_router(first_setup.router)
    dp.include_router(admin_bundles.router)
    dp.include_router(admin_subscription_info.router)
    dp.include_router(admin_routing.router)
    dp.include_router(admin_geo.router)
    dp.include_router(admin_key_templates.router)
    dp.include_router(admin_template_text.router)
    dp.include_router(admin_key_types.router)
    dp.include_router(admin_key_type_sources.router)
    dp.include_router(admin_user_texts.router)
    dp.include_router(routing_rules.router)
    dp.include_router(keys.router)
    dp.include_router(key_bundles.router)
    dp.include_router(proxy.router)
    dp.include_router(callbacks.router)
    # «Отправьте …» goes away once it is answered. Inner, so that it knows the handler that took
    # the update; after the routers, whose handlers say which states are typed.
    input_prompt_middleware = InputPromptMiddleware(typed_states(dp))
    dp.message.middleware(input_prompt_middleware)
    dp.callback_query.middleware(input_prompt_middleware)
    # The relay deploys a restart left running are followed again (main.py resumes them).
    admin_relays.install_relay_deploy_resumer(bot, services)
    admin_key_templates.install_bulk_resumer(bot, services)
    admin_resilience.install_drill_resumer(bot, services)
    admin_geo.install_geo_resumer(bot, services)

    return bot, dp, db, backend_health, services


# The summary of a backend that was removed from the host: nothing was asked of it.
_REMOVED_SUMMARY: dict[str, int] = {"checked": 0, "failed": 0, "uninstalled": 1}


async def _startup_reconcile_keys(services: Services) -> None:
    # A protocol removed from the host (its /etc/vpn-bot/uninstalled marker) has no
    # backend to reconcile against: Xray and AWG used to be asked unconditionally,
    # and MTProto's reconcile is fatal on error — on a removed MTProto that would
    # stop the bot from starting at all.
    registry = getattr(getattr(services, "protocol_uninstall", None), "registry", None)

    def removed(name: str) -> bool:
        if _removed(registry, name):
            logger.info("Startup reconciliation for %s skipped: removed from this host", name)
            return True
        return False

    xray_removed = removed("xray")
    xray_summary = (
        dict(_REMOVED_SUMMARY)
        if xray_removed
        else await _safe_startup_reconcile("Xray", services.xray.startup_reconcile)
    )
    # Sync the running config's client emails to the DB labels after the v28
    # relabel. Idempotent: a no-op (no restart) once they already match; a
    # failure leaves only label drift (connectivity is unaffected — UUIDs are
    # stable) so it never degrades the backend. Optional (getattr-guarded) so
    # lightweight test doubles for the xray service stay valid.
    xray_label_reconcile = getattr(services.xray, "reconcile_email_labels", None)
    xray_label_summary = (
        await _safe_startup_reconcile("Xray labels", xray_label_reconcile)
        if xray_label_reconcile is not None and not xray_removed
        else {"checked": 0, "renamed": 0, "failed": 0}
    )
    awg_summary = (
        dict(_REMOVED_SUMMARY)
        if removed("awg")
        else await _safe_startup_reconcile("AWG", services.awg.startup_reconcile)
    )
    mtproto_reconcile = getattr(getattr(services, "mtproto", None), "reconcile_mtproto_state", None)
    if removed("mtproto"):
        mtproto_summary = {**_REMOVED_SUMMARY, "fatal": 0}
    elif mtproto_reconcile is not None:
        mtproto_summary = await _safe_startup_reconcile("MTProto", mtproto_reconcile, fatal_on_error=True)
    else:
        mtproto_summary = {"checked": 0, "missing": 0, "orphaned": 0, "pending": 0, "failed": 0, "fatal": 0}
    socks5_reconcile = getattr(getattr(services, "socks5", None), "reconcile_socks5_state", None)
    if removed("socks5"):
        socks5_summary = dict(_REMOVED_SUMMARY)
    elif socks5_reconcile is not None:
        socks5_summary = await _safe_startup_reconcile("SOCKS5", socks5_reconcile)
    else:
        socks5_summary = {"checked": 0, "recovered": 0, "failed": 0}
    backend_health = getattr(services, "backend_health", None)
    if backend_health is not None:
        # A reconcile that knows why it failed has marked the backend itself (an unknown client,
        # with its name and its button): the general reason only where there is none.
        marked = {status.backend_type for status in backend_health.snapshot() if status.degraded}
        if xray_summary.get("failed", 0) and VpnKeyType.XRAY not in marked:
            backend_health.mark_degraded(VpnKeyType.XRAY, STARTUP_FAILED)
        if awg_summary.get("failed", 0) and VpnKeyType.AWG not in marked:
            backend_health.mark_degraded(VpnKeyType.AWG, STARTUP_FAILED)
        if mtproto_summary.get("fatal", 0):
            backend_health.mark_degraded(ProxyAccessType.MTPROTO, STARTUP_FAILED)
        if socks5_summary.get("failed", 0) and ProxyAccessType.SOCKS5 not in marked:
            backend_health.mark_degraded(ProxyAccessType.SOCKS5, STARTUP_FAILED)
    logger.info(
        "Startup access reconciliation: xray=%s xray_labels=%s awg=%s mtproto=%s socks5=%s",
        xray_summary,
        xray_label_summary,
        awg_summary,
        mtproto_summary,
        socks5_summary,
    )
    # MTProto manages per-user secrets on a live proxy; a fatal reconcile failure means
    # the runtime and DB have drifted in a way the bot cannot safely paper over, so abort
    # startup instead of running degraded (backend already marked degraded above).
    if mtproto_summary.get("fatal", 0):
        raise StartupReconcileError("MTProto startup reconciliation failed; aborting startup")
    any_checked = (
        xray_summary.get("checked", 0)
        or xray_label_summary.get("checked", 0)
        or awg_summary.get("checked", 0)
        or mtproto_summary.get("checked", 0)
        or socks5_summary.get("checked", 0)
    )
    if any_checked:
        try:
            await services.audit.write(
                actor_user_id=None,
                action="startup_reconciliation_completed",
                entity_type=AuditEntityType.SYSTEM,
                entity_id=None,
                details={
                    "xray": xray_summary,
                    "xray_labels": xray_label_summary,
                    "awg": awg_summary,
                    "mtproto": mtproto_summary,
                    "socks5": socks5_summary,
                },
            )
        except Exception:
            logger.warning("Startup VPN key reconciliation completed, but audit write failed", exc_info=True)


async def _safe_startup_reconcile(name: str, reconcile: Any, *, fatal_on_error: bool = False) -> dict[str, int]:
    try:
        return await reconcile()  # type: ignore[no-any-return]
    except Exception as exc:
        # Log at error (not warning) with the concrete exception type so a real backend
        # outage is diagnosable rather than blending into routine noise. Non-fatal
        # backends still let startup continue; a fatal one signals the abort via
        # summary["fatal"], which _startup_reconcile_keys turns into a StartupReconcileError.
        logger.error(
            "Startup VPN key reconciliation for %s failed (%s); %s",
            name,
            type(exc).__name__,
            "aborting startup" if fatal_on_error else "bot startup continues",
            exc_info=True,
        )
        summary = {"checked": 0, "recovered": 0, "failed": 1}
        if fatal_on_error:
            summary["fatal"] = 1
        return summary
