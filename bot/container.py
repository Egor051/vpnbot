
from dataclasses import dataclass

from adapters.hysteria_auth_health import Hysteria2AuthHealthProbe
from bot.access_notifier import AccessNotifier
from config.settings import Settings
from db.database import Database
from services.access_approval import AccessApprovalService
from services.access_state import AccessStateService
from services.announcements import AnnouncementService
from services.audit import AuditService
from services.awg import AwgService
from services.backend_health import BackendHealth
from services.backend_recovery import BackendRecovery
from services.dashboard import DashboardService
from services.devices import DeviceService
from services.host_check import HostCheckMonitor
from services.hysteria import HysteriaService
from services.key_bundle_views import KeyBundleViewService
from services.key_bundles import KeyBundleService
from services.key_expiry import KeyExpiryService
from services.maintenance import MaintenanceService
from services.mtproto import MtProtoService
from services.notes import NotesService
from services.anomaly_detection import AnomalyDetectionService
from services.auto_refresh import LiveRefreshManager
from services.online_clients import OnlineClientsService
from services.protocol_modules import ProtocolModulesService
from services.first_setup import FirstSetupService
from services.protocol_install import ProtocolInstallService
from services.protocol_uninstall import ProtocolUninstallService
from services.proxy import ProxyService
from services.relay_access import RelayAccess
from services.relay_setup import RelaySetup
from services.relay_drill import RelayDrillService
from services.relay_failover import RelayFailoverService
from services.relay_failover_monitor import RelayFailoverMonitor, RuChecks
from services.relay_health import RelayHealthSupervisor
from services.cert import CertService
from services.full_backup import FullBackupService
from services.postboot import PostbootService
from services.compromise import CompromiseService
from services.core_update import CoreUpdateService
from services.key_templates_admin import KeyTemplateService
from services.key_types_admin import KeyTypeService
from services.geo_admin import GeoService
from services.miniapp import MiniAppService
from services.routing_admin import RoutingService
from services.display_zone import DisplayZoneService
from services.packages import PackagesService
from services.reality_rotation import RealityRotationService
from services.servers import ServerService
from services.settings_params import SettingsParamsService
from services.drift import DriftService
from services.repair import RepairService
from services.fleet import FleetService
from services.main_watch import MainWatchService
from services.rescue import RescueService
from services.subscription_info import SubscriptionInfoService
from services.subscription_switch import SubscriptionSwitchService
from services.site import SiteService
from services.site_events import SiteEventsMonitor
from services.dns import DnsService
from services.fallback import FallbackService
from services.failover_start import FailoverStart
from services.fallback_auto import FallbackAutoSwitch
from services.domain_change import DomainChangeService
from services.ip_change import IpChangeService
from services.relay_reboot_slots import RelayRebootSlots
from services.relays import RelayService
from services.server_status import ServerStatusService
from services.relay_hardening import RelayHardeningMonitor
from services.relay_personal_key import PersonalKeyMonitor
from services.relay_sshd_override import SshdOverrideMonitor
from services.ssh_port import SshPortMonitor
from services.ufw import UfwDeadmanMonitor
from services.socks5 import Socks5Service
from services.superadmin_claim import SuperadminClaimService
from services.totp import TotpService
from services.wizard import WizardService
from services.traffic_stats import TrafficStatsService
from services.trial_access import TrialAccessService
from services.user_texts_admin import UserTextAdmin
from services.users import UserService
from services.vpn_keys import VpnKeyQueryService
from services.warp_split_feeds import WarpSplitFeedService
from services.xray import XrayService
from services.tracked_ops import TrackedOps
from repositories.server_status_settings import ServerStatusSettingsRepository
from warp.manager import WarpManager
from warp.split_manager import WarpSplitManager


@dataclass(slots=True)
class Services:
    settings: Settings
    db: Database
    users: UserService
    access: AccessApprovalService
    xray: XrayService
    awg: AwgService
    hysteria: HysteriaService
    proxy: ProxyService
    socks5: Socks5Service
    mtproto: MtProtoService
    notes: NotesService
    vpn_keys: VpnKeyQueryService
    traffic_stats: TrafficStatsService
    audit: AuditService
    announcements: AnnouncementService
    backend_health: BackendHealth
    key_expiry: KeyExpiryService
    trial_access: TrialAccessService
    anomaly_detection: AnomalyDetectionService
    warp: WarpManager
    warp_split: WarpSplitManager
    # Prefix feeds for the split list. Wired unconditionally so the panel can
    # always manage sources; WARP_SPLIT_FEEDS_INTERVAL_SEC gates only the
    # unattended refresh loop, never the manual one.
    warp_split_feeds: WarpSplitFeedService
    modules: ProtocolModulesService
    dashboard: DashboardService
    server_status: ServerStatusService
    server_status_settings: ServerStatusSettingsRepository
    online_clients: OnlineClientsService
    auto_refresh: LiveRefreshManager
    maintenance: MaintenanceService
    # All-in-one subscription bundles: lifecycle (create/revoke/delete) and the
    # read side the UI renders. Wired unconditionally; SUBSCRIPTION_ENABLED gates
    # every method on both, so with the flag off neither is reachable.
    key_bundles: KeyBundleService
    key_bundle_views: KeyBundleViewService
    # L4 relays — ONE service (admin panel → «🛰 Relay», services/relays.py): every
    # relay, its agent and the pairing codes. It owns the in-process snapshot every
    # link builder reads (``relays.snapshot``); the supervisor runs the one health
    # loop (traffic + agent) and keeps each relay's latest verdict.
    relays: RelayService
    relay_health: RelayHealthSupervisor
    # Loopback /healthz probe for the hy2_auth data plane; None when Hysteria2 is
    # disabled. Drives the background health loop that marks the Hysteria2 backend
    # degraded/healthy in BackendHealth.
    hysteria_health_probe: Hysteria2AuthHealthProbe | None = None
    # Cascade removal of a protocol from the host (Protocol modules panel). Its
    # registry (the /etc/vpn-bot/uninstalled markers) is what every backend
    # consumer asks before talking to a backend. None only in lightweight test
    # doubles; the real app always wires it.
    protocol_uninstall: ProtocolUninstallService | None = None
    # Superadmin alerts from the host invariants check (scripts/vpn-bot-host-check):
    # reads /var/lib/vpn-bot-host-check/last.json, alerts on a change. None only in
    # lightweight test doubles; HOST_CHECK_INTERVAL gates the loop in main.py.
    host_check: HostCheckMonitor | None = None
    # The decoy site's schedule of events (services/site_events.py): one notice when it
    # pauses, one 60 days before it ends. None only in lightweight test doubles.
    site_events: SiteEventsMonitor | None = None
    # Brings Xray, AWG and SOCKS5 back after a fault (services/backend_recovery.py); the
    # «🔁 Проверить сейчас» of the diagnostics. None only in lightweight test doubles.
    backend_recovery: BackendRecovery | None = None
    # The SSH port migration (SSH_PORT, scripts/vpn-bot-ssh-port): tells the
    # superadmins when phase 1 starts (with «Подтвердить») and when it is done; the
    # button runs the helper's confirm. None only in lightweight test doubles.
    ssh_port: SshPortMonitor | None = None
    # «Довести relay до нормы» (services/relay_hardening.py): tells the superadmins once
    # per pairing that a relay is on SSH 22 / without the input filter; remembers «Позже».
    # None only in lightweight test doubles.
    relay_hardening: RelayHardeningMonitor | None = None
    # A foreign sshd override on a relay (services/relay_sshd_override.py): tells the
    # superadmins once per file and mtime, with «🧹 Убрать чужую настройку входа»; resolves the
    # button's path. None only in lightweight test doubles.
    sshd_override: SshdOverrideMonitor | None = None
    # A relay whose root has no personal key (services/relay_personal_key.py): tells the
    # superadmins once per pairing, in bold. None only in lightweight test doubles.
    personal_key: PersonalKeyMonitor | None = None
    # The UFW dead-man (scripts/vpn-bot-ufw-apply): tells the superadmins when a change
    # of the incoming policy waits for its proof (with «Подтвердить») and how it ended.
    # None only in lightweight test doubles.
    ufw_deadman: UfwDeadmanMonitor | None = None
    # The first-superadmin claim (/start claim_<code>, scripts/install.sh). Inert
    # while any superadmin exists. None only in lightweight test doubles.
    superadmin_claim: SuperadminClaimService | None = None
    # The superadmins' TOTP second factor (services/totp.py, «🔐 Безопасность») and
    # the gate in front of dangerous actions (bot/totp_gate.py). None only in
    # lightweight test doubles: the gate is then open.
    totp: TotpService | None = None
    # The setup wizard (services/wizard.py, «🧙 Мастер настройки»): runs of fixed root
    # helper modes in their own systemd units. None only in lightweight test doubles.
    wizard: WizardService | None = None
    # The spare server (services/fallback.py, admin panel → «🛰 Relay» → «🛟 Режим
    # фолбэка»): the origin, the DNS failover set, the switch. None in test
    # doubles: the relay screens then show nothing about it.
    fallback: FallbackService | None = None
    # The same switch made by the bot itself (services/fallback_auto.py): kept here for the
    # shutdown. None in test doubles.
    fallback_auto: FallbackAutoSwitch | None = None
    # «🛡 Отказоустойчивость» (services/relay_failover.py, docs/failover.md): internal and
    # external relays, the internal ones' upstreams, the proxies and the subscription's
    # second URL through them — and the checks from Russia
    # (services/relay_failover_monitor.py). None in test doubles.
    relay_failover: RelayFailoverService | None = None
    ru_checks: RuChecks | None = None
    # What the relays report about their way, told to the admins: kept here for the shutdown.
    relay_failover_monitor: RelayFailoverMonitor | None = None
    # It switches itself on (services/failover_start.py). None in test doubles.
    failover_start: FailoverStart | None = None
    # The relays' slots of the scheduled reboot (services/relay_reboot_slots.py).
    relay_reboot_slots: RelayRebootSlots | None = None
    # «🧪 Учебная проверка» (services/relay_drill.py). None in test doubles.
    relay_drill: RelayDrillService | None = None
    # The bot installs a relay itself (services/relay_setup.py). None in test doubles.
    relay_setup: RelaySetup | None = None
    # «🔎 Проверить доступ» (services/relay_access.py). None in test doubles.
    relay_access: RelayAccess | None = None
    # The bot's ONE Cloudflare token and the DNS records it owns (services/dns.py). None
    # in test doubles.
    dns: DnsService | None = None
    # «🔐 Сертификат и DNS» (services/cert.py): vpn-bot-cert's status and the wizard's
    # «cert» runs. None in test doubles.
    cert: CertService | None = None
    # «📦 Установить» (services/protocol_install.py): whether a protocol is on the host,
    # and the wizard's «protocol» runs that install it. None in test doubles.
    protocol_install: ProtocolInstallService | None = None
    # «🌐 Сайт» (services/site.py): the decoy site — reads `vpn-bot-site status --json`,
    # stages an uploaded archive, changes the site only through the wizard's «site» runs.
    site: SiteService | None = None
    # «🧭 Первичная настройка» (services/first_setup.py): offered after the claim while no
    # protocol is on the host; resumable. None in test doubles.
    first_setup: FirstSetupService | None = None
    # «🌐 Смена IP» (services/ip_change.py): the address drift detector, the bot's part of
    # the wizard's «ipchange» runs and «🔗 Ссылки на DNS-имя». None in test doubles.
    ip_change: IpChangeService | None = None
    # «⚙️ Параметры» (services/settings_params.py): .env's catalogued settings, the draft and
    # the run that applies it. None in test doubles.
    settings_params: SettingsParamsService | None = None
    # «⚠️ Что разошлось» (services/drift.py): the choices under an update a check stopped.
    drift: DriftService | None = None
    # «🔧 Починить» (services/repair.py): the buttons under a self-check's report.
    repair: RepairService | None = None
    # «🛟 Бот-спасатель» (services/rescue.py): its token and whom it answers.
    rescue: RescueService | None = None
    # «⬆️ Обновить все серверы» and the notice of a new release (services/fleet.py).
    fleet: FleetService | None = None
    # «🛟 Следить за main» on a relay abroad (services/main_watch.py).
    main_watch: MainWatchService | None = None
    # «🔗 All-in-One» on and off (services/subscription_switch.py): the endpoint's switch.
    subscription_switch: SubscriptionSwitchService | None = None
    # «🌐 Смена домена» (services/domain_change.py): the bot's part of the wizard's «domain»
    # runs and the migration counter. None in test doubles.
    domain_change: DomainChangeService | None = None
    # «💾 Бэкап и восстановление» (services/full_backup.py): the wizard's «backup» runs
    # encrypted and sent, a restore's upload decrypted, checked and staged, and the IP
    # change and the relays after a restore. None in test doubles.
    full_backup: FullBackupService | None = None
    # «🔁 Безопасный ребут» and the report after a boot (services/postboot.py): which boot is
    # reported, to whom, and the setting. None in test doubles.
    postboot: PostbootService | None = None
    # «🔑 Ротация REALITY», «🚨 Компрометация», «⬆️ Xray / Hysteria2» (services/reality_rotation.py,
    # services/compromise.py, services/core_update.py): the bot's part of those wizard modes and
    # their screens. None in test doubles.
    reality: RealityRotationService | None = None
    compromise: CompromiseService | None = None
    core_update: CoreUpdateService | None = None
    # «📦 Пакеты» (services/packages.py, docs/packages.md): the checks of main and the
    # relays, the setting, the notices, the relays' upgrades. None in test doubles.
    packages: PackagesService | None = None
    # «🕒 Часовой пояс» (services/display_zone.py, docs/timezone.md): the zone every time is
    # shown in. None in test doubles.
    display_zone: DisplayZoneService | None = None
    # «🧩 Шаблоны» (services/key_templates_admin.py, docs/key-templates.md): the
    # subscription templates, the single keys' names, who sees what. None in test doubles.
    key_templates: KeyTemplateService | None = None
    # The admin's own key types (services/key_types_admin.py, docs/key-types.md). None in test doubles.
    key_types: KeyTypeService | None = None
    # «✏️ Тексты бота» (services/user_texts_admin.py, docs/user-texts.md). None in test doubles.
    user_texts: UserTextAdmin | None = None
    # «🧭 Маршрутизация» (services/routing_admin.py, docs/routing.md).
    routing: RoutingService | None = None
    # «📦 Geo-файлы» (services/geo_admin.py, docs/geo-files.md).
    geo: GeoService | None = None
    # «💬 Поддержка и объявление» (services/subscription_info.py, docs/subscription.md). None in test doubles.
    subscription_info: SubscriptionInfoService | None = None
    # «🧩 Мини-апп» (services/miniapp.py, docs/miniapp.md).
    miniapp: MiniAppService | None = None
    # «🖥 Серверы» (services/servers.py, docs/servers.md): what is handed out through the main
    # server and each relay. None in test doubles.
    servers: ServerService | None = None
    # The pause, the traffic quota and the term of a person's access (services/access_state.py,
    # docs/access-limits.md). None in test doubles.
    access_state: AccessStateService | None = None
    # The devices of the subscriptions and the device limit (services/devices.py, docs/devices.md). None in
    # test doubles.
    devices: DeviceService | None = None
    # Tells the people about it (bot/access_notifier.py). None in test doubles.
    access_notifier: AccessNotifier | None = None
    # Long operations the bot watches across a dropped connection and its own restart
    # (services/tracked_ops.py): the relay's update / rollback today. None in test doubles.
    tracked_ops: TrackedOps | None = None
