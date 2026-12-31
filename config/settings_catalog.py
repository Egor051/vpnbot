"""The settings the owner changes from the bot («⚙️ Параметры», docs/parameters.md).

One declarative list. A row is the ONE source of a parameter's factory value and range:
``load_settings`` (config/settings.py) reads it through ``_param_*``, the screen
(bot/handlers/admin_params.py) shows it, and the root helper's own copy — the wizard's
``settings`` mode checks every change against it (scripts/wizard/vpn-bot-wizard-lib,
SETTINGS) — is compared with it by tests/test_settings_catalog.py.

``.env`` stays the only store of the VALUES: nothing here or in the database holds a copy.

Every other variable of ``.env.example`` is in :data:`NOT_OFFERED` with the reason why the
bot does not offer it; the same test fails when a variable is in neither.
"""

from __future__ import annotations

from dataclasses import dataclass

from utils import fingerprints

INT = "int"
BOOL = "bool"
CHOICE = "choice"
DAYS = "days"  # a comma list of day counts; empty = none
TEXT = "text"  # a short decoration (the flag)

# What a number counts. The first three are typed as «5м», «2ч», «1д» as well.
SECONDS = "s"
HOURS = "h"
DAY = "d"
PERCENT = "pct"
BYTES = "bytes"
COUNT = ""

# What 0 does, where it is not just a number (i18n ``param_zero_<this>``).
OFF = "off"
FOREVER = "forever"
UNLIMITED = "unlimited"
NO_PAUSE = "no_pause"
AT_ONCE = "at_once"
ANY = "any"
NONE_KEPT = "all"

BOT = "bot"
SUBSCRIPTION = "subscription"


@dataclass(frozen=True, slots=True)
class Parameter:
    """One variable. Its texts are ``param_<name>`` (the name) and ``param_<name>_about``."""

    name: str
    group: str
    kind: str
    default: int | bool | str | tuple[int, ...]
    minimum: int = 0
    maximum: int = 0
    unit: str = COUNT
    zero: str = ""
    # The smallest value besides 0 (load_settings raises a smaller one to it).
    floor: int = 0
    choices: tuple[str, ...] = ()
    # Choices of the past. An .env that still says one is no broken .env: the factory value counts.
    gone: tuple[str, ...] = ()
    # The values offered as buttons; typing stays possible for a number.
    presets: tuple[int | str, ...] = ()
    # What restarts besides the bot, which reads every one of them at its start.
    services: tuple[str, ...] = ()

    @property
    def text_key(self) -> str:
        return f"param_{self.name.lower()}"

    @property
    def about_key(self) -> str:
        return f"param_{self.name.lower()}_about"


GROUPS: tuple[str, ...] = ("anomaly", "expiry", "intervals", "warp", "subscription", "links", "storage")

_HOUR = 3600
_DAY = 86400
_SUB = (SUBSCRIPTION,)

CATALOG: tuple[Parameter, ...] = (
    # -- anomaly ---------------------------------------------------------------
    Parameter("ANOMALY_CHECK_INTERVAL", "anomaly", INT, 300, 0, _DAY, SECONDS, OFF, presets=(0, 60, 300, 900, _HOUR)),
    Parameter("ANOMALY_WINDOW_SECONDS", "anomaly", INT, _HOUR, 60, _DAY, SECONDS,
              presets=(900, 1800, _HOUR, 6 * _HOUR, _DAY)),
    Parameter("ANOMALY_UNIQUE_NETS", "anomaly", INT, 3, 1, 1000, presets=(2, 3, 4, 5, 10)),
    Parameter("ANOMALY_CONCURRENT_WINDOW_SECONDS", "anomaly", INT, 600, 0, _DAY, SECONDS, OFF,
              presets=(0, 300, 600, 1800, _HOUR)),
    Parameter("ANOMALY_HYSTERIA2_MAX_CONN", "anomaly", INT, 0, 0, 10000, COUNT, OFF, presets=(0, 3, 5, 10, 20)),
    Parameter("ANOMALY_COOLDOWN_SECONDS", "anomaly", INT, 7200, 0, _DAY, SECONDS, NO_PAUSE,
              presets=(1800, _HOUR, 7200, 6 * _HOUR, _DAY)),
    Parameter("ANOMALY_AUTO_REVOKE", "anomaly", BOOL, False),
    # -- key expiry ------------------------------------------------------------
    # Further ahead than KEY_MAX_TRIAL_DAYS' ceiling a reminder means nothing (and a huge value
    # overflowed timedelta in the expiry loop).
    Parameter("KEY_EXPIRY_NOTIFY_DAYS", "expiry", DAYS, (), 1, 3650, DAY, presets=("", "1", "3,1", "7,3,1", "14,7,3,1")),
    Parameter("KEY_EXPIRY_CHECK_INTERVAL", "expiry", INT, 1800, 0, _DAY, SECONDS, OFF,
              presets=(600, 1800, _HOUR, 6 * _HOUR)),
    Parameter("KEY_EXPIRED_KEEP_DAYS", "expiry", INT, 30, 0, 3650, DAY, AT_ONCE, presets=(0, 7, 14, 30, 90)),
    Parameter("KEY_MAX_TRIAL_DAYS", "expiry", INT, 365, 1, 3650, DAY, presets=(7, 30, 90, 180, 365)),
    # -- intervals -------------------------------------------------------------
    Parameter("XRAY_STATS_INTERVAL", "intervals", INT, 60, 0, _HOUR, SECONDS, OFF, presets=(0, 30, 60, 300, 900)),
    Parameter("HYSTERIA2_STATS_INTERVAL", "intervals", INT, 60, 0, _HOUR, SECONDS, OFF, presets=(0, 30, 60, 300, 900)),
    Parameter("AWG_STATS_INTERVAL", "intervals", INT, 60, 0, _HOUR, SECONDS, OFF, presets=(0, 30, 60, 300, 900)),
    Parameter("HYSTERIA2_HEALTH_INTERVAL", "intervals", INT, 60, 0, _HOUR, SECONDS, OFF, presets=(0, 30, 60, 300, 900)),
    Parameter("RELAY_HEALTH_INTERVAL", "intervals", INT, 300, 0, _DAY, SECONDS, OFF, presets=(0, 60, 180, 300, 900)),
    Parameter("HOST_CHECK_INTERVAL", "intervals", INT, 300, 0, _DAY, SECONDS, OFF, presets=(0, 300, 900, _HOUR)),
    Parameter("IP_DRIFT_CHECK_INTERVAL", "intervals", INT, 600, 0, _DAY, SECONDS, OFF, floor=60,
              presets=(0, 300, 600, 1800, _HOUR)),
    Parameter("SCHEDULED_ANNOUNCEMENTS_INTERVAL", "intervals", INT, 60, 0, _DAY, SECONDS, OFF, presets=(0, 60, 300, 900)),
    Parameter("OFFSITE_BACKUP_INTERVAL", "intervals", INT, 7 * _DAY, 0, 365 * _DAY, SECONDS, OFF,
              presets=(0, _DAY, 3 * _DAY, 7 * _DAY, 14 * _DAY, 30 * _DAY)),
    # -- WARP ------------------------------------------------------------------
    Parameter("WARP_MONITOR_FAIL_WINDOW_SECONDS", "warp", INT, 60, 1, _HOUR, SECONDS, presets=(30, 60, 120, 300)),
    Parameter("WARP_MONITOR_RECOVER_WINDOW_SECONDS", "warp", INT, 60, 1, _HOUR, SECONDS, presets=(30, 60, 120, 300)),
    Parameter("WARP_MONITOR_INTERVAL_SECONDS", "warp", INT, 10, 1, _HOUR, SECONDS, presets=(5, 10, 30, 60)),
    Parameter("WARP_MONITOR_FAST_INTERVAL_SECONDS", "warp", INT, 3, 1, _HOUR, SECONDS, presets=(1, 3, 5, 10)),
    Parameter("WARP_SPLIT_FEEDS_INTERVAL_SEC", "warp", INT, 0, 0, 7 * _DAY, SECONDS, OFF,
              presets=(0, 6 * _HOUR, 12 * _HOUR, _DAY, 7 * _DAY)),
    Parameter("WARP_SPLIT_FEEDS_MODE", "warp", CHOICE, "review", choices=("off", "review", "auto")),
    Parameter("WARP_SPLIT_MAX_SHRINK_PCT", "warp", INT, 20, 1, 100, PERCENT, presets=(10, 20, 30, 50)),
    Parameter("WARP_SPLIT_MAX_GROWTH_PCT", "warp", INT, 50, 1, 100_000, PERCENT, presets=(20, 50, 100, 200)),
    Parameter("WARP_SPLIT_CONFIRM_STREAK", "warp", INT, 2, 1, 10, presets=(1, 2, 3, 5)),
    Parameter("WARP_SPLIT_FEED_STALE_AFTER_SEC", "warp", INT, 3 * _DAY, _HOUR, 30 * _DAY, SECONDS,
              presets=(_DAY, 3 * _DAY, 7 * _DAY, 14 * _DAY)),
    Parameter("WARP_SPLIT_ALERT_COOLDOWN_SEC", "warp", INT, _HOUR, 0, _DAY, SECONDS, NO_PAUSE,
              presets=(1800, _HOUR, 6 * _HOUR, _DAY)),
    Parameter("WARP_SPLIT_FEED_FAIL_STREAK", "warp", INT, 3, 1, 100, presets=(1, 3, 5, 10)),
    Parameter("WARP_SPLIT_MAX_PREFIXES", "warp", INT, 1500, 1, 100_000, presets=(500, 1000, 1500, 3000)),
    Parameter("WARP_SPLIT_MIN_PREFIXLEN", "warp", INT, 8, 0, 32, COUNT, ANY, presets=(8, 12, 16)),
    Parameter("WARP_SPLIT_FEED_TIMEOUT_SEC", "warp", INT, 20, 5, 300, SECONDS, presets=(10, 20, 60, 120)),
    Parameter("WARP_SPLIT_FEED_MAX_BYTES", "warp", INT, 2_000_000, 10_000, 50_000_000, BYTES,
              presets=(1_000_000, 2_000_000, 5_000_000, 10_000_000)),
    # -- subscription ----------------------------------------------------------
    Parameter("SUBSCRIPTION_UPDATE_INTERVAL_HOURS", "subscription", INT, 12, 1, 168, HOURS, services=_SUB,
              presets=(1, 6, 12, 24)),
    Parameter("SUBSCRIPTION_RATE_LIMIT_SECONDS", "subscription", INT, 5, 0, _HOUR, SECONDS, OFF, services=_SUB,
              presets=(0, 5, 10, 30, 60)),
    Parameter("SUBSCRIPTION_RATE_LIMIT_BURST", "subscription", INT, 5, 1, 100, services=_SUB, presets=(3, 5, 10, 20)),
    Parameter("DEVICE_LIMIT_DEFAULT", "subscription", INT, 0, 0, 100, COUNT, OFF, services=_SUB, presets=(0, 1, 2, 3, 5, 10)),
    Parameter("SUBSCRIPTION_HUB_MISS_PER_MINUTE", "subscription", INT, 60, 0, 6000, COUNT, UNLIMITED, services=_SUB,
              presets=(0, 30, 60, 120, 300)),
    # -- links -----------------------------------------------------------------
    Parameter("XRAY_FINGERPRINT", "links", CHOICE, fingerprints.DEFAULT, services=_SUB,
              choices=fingerprints.FINGERPRINTS, gone=fingerprints.GONE),
    Parameter("XRAY_SPIDER_X_ROTATION_HOURS", "links", INT, 0, 0, 720, HOURS, OFF, services=_SUB,
              presets=(0, 12, 24, 72, 168)),
    Parameter("SERVER_FLAG_EMOJI", "links", TEXT, "🇫🇮", 1, 16, services=_SUB,
              presets=("🇫🇮", "🇩🇪", "🇳🇱", "🇸🇪", "🇷🇺", "🇰🇿")),
    # -- storage ---------------------------------------------------------------
    Parameter("AUDIT_RETENTION_DAYS", "storage", INT, 180, 0, 3650, DAY, FOREVER, presets=(30, 90, 180, 365, 0)),
    Parameter("CONFIG_BACKUP_KEEP_LAST", "storage", INT, 20, 1, 500, presets=(5, 10, 20, 50)),
    Parameter("XRAY_CONFIG_BACKUP_KEEP", "storage", INT, 10, 1, 500, presets=(5, 10, 20, 50)),
    Parameter("MTPROTO_KEEP_LAST_BACKUPS", "storage", INT, 10, 0, 1000, COUNT, NONE_KEPT, presets=(5, 10, 20, 50)),
)

PARAMETERS: dict[str, Parameter] = {parameter.name: parameter for parameter in CATALOG}

# The switches of the protocols: no row of a group (a protocol has its own screen), only ON,
# from «🧩 Протоколы», through the same mode of the wizard.
PROTOCOL_FLAGS: dict[str, str] = {
    "hysteria2": "HYSTERIA2_ENABLED",
    "socks5": "SOCKS5_ENABLED",
    "mtproto": "MTPROTO_ENABLED",
}

# Lines the bot no longer reads (config/settings.py LEGACY_RELAY_ENV_VARS), or must not have
# (utils/optimize_guard.py): «🔧 Починить» removes them through the same mode, nothing sets them.
RETIRED: tuple[str, ...] = ("RELAY_ENABLED", "RELAY_NAME", "RELAY_HOST", "RELAY_SOURCE_IPS", "PYTHONOPTIMIZE")

_SECRET = "a secret: never shown, never changed from here"  # noqa: S105 - a reason, not a secret
_PATH = "a path or a directory of this server"
_UNIT = "the name of a systemd unit, of an interface or of an account"
_MODEL = "how the bot gets its rights on this server"
_ADDRESS = "an address, a port or a name: it has its own wizard, or belongs to an installed service"
_PROTOCOL = "a setting of a protocol's config: the bot and the service must agree on it"
_OLD = "deprecated"
_TEXT = "a caption or a prefix written into the accesses at issue"
_TEST = "only for the installer's test servers"

# Every other variable of .env.example, and why «⚙️ Параметры» does not offer it.
NOT_OFFERED: dict[str, str] = {
    "BOT_TOKEN": _SECRET,
    "ADMIN_IDS": "who the superadmins are: a wrong value locks everyone out",
    "DB_PATH": _PATH,
    "SQLITE_SYNCHRONOUS": "how safely the database is written",
    "LOG_DIR": _PATH,
    "BOT_LOCK_PATH": _PATH,
    "BOT_DROP_PENDING_UPDATES": "would drop the messages sent while the bot restarts",
    "TELEGRAM_API_BASE": _TEST,
    "CLOUDFLARE_API_BASE": _TEST,
    "BOT_LANGUAGE": "the language of the whole bot; every user picks their own in «⚙️ Настройки»",
    "HEALTH_HOST": _ADDRESS,
    "HEALTH_PORT": _ADDRESS,
    "PRIVILEGE_HELPERS_ENABLED": _MODEL,
    "HELPER_STAGING_ROOT": _MODEL,
    "SOCKS5_USER_HELPER_PATH": _MODEL,
    "XRAY_APPLY_HELPER_PATH": _MODEL,
    "AWG_APPLY_HELPER_PATH": _MODEL,
    "MTPROTO_APPLY_HELPER_PATH": _MODEL,
    "PROTOCOL_UNINSTALL_HELPER_PATH": _MODEL,
    "XRAY_HELPER_STAGING_DIR": _MODEL,
    "AWG_HELPER_STAGING_DIR": _MODEL,
    "MTPROTO_HELPER_STAGING_DIR": _MODEL,
    "WARP_HELPER_STAGING_DIR": _MODEL,
    "WARP_INSTALL_HELPER_PATH": _MODEL,
    "WARP_IFACE_HELPER_PATH": _MODEL,
    "WARP_ROUTES_HELPER_PATH": _MODEL,
    "WARP_STATUS_HELPER_PATH": _MODEL,
    "WARP_SPLIT_APPLY_HELPER_PATH": _MODEL,
    "WARP_SPLIT_STATE_HELPER_PATH": _MODEL,
    "XRAY_CONFIG_PATH": _PATH,
    "XRAY_SERVICE_NAME": _UNIT,
    "XRAY_APPLY_MODE": _MODEL,
    "XRAY_INBOUND_TAG": _PROTOCOL,
    "XRAY_PUBLIC_HOST": _ADDRESS,
    "XRAY_PUBLIC_PORT": _ADDRESS,
    "XRAY_REALITY_PUBLIC_KEY": "goes with the key in the Xray config: «🔑 Ротация REALITY» changes both",
    "XRAY_SNI": _ADDRESS,
    "XRAY_FLOW": _PROTOCOL,
    "XRAY_NETWORK_TYPE": _PROTOCOL,
    "XRAY_SHORT_ID": "goes with the Xray config: «🔑 Ротация REALITY» changes both",
    "XRAY_MANAGE_SHORT_IDS": _PROTOCOL,
    "XRAY_ALLOW_RESTART_ON_ROLLBACK": _PROTOCOL,
    "XRAY_STATS_SERVER": _ADDRESS,
    "XRAY_XHTTP_ENABLED": _PROTOCOL,
    "XRAY_XHTTP_INBOUND_TAG": _PROTOCOL,
    "XRAY_XHTTP_PORT": _ADDRESS,
    "XRAY_XHTTP_PATH": _PROTOCOL,
    "XRAY_XHTTP_MODE": _PROTOCOL,
    "XRAY_SPIDER_X_POOL": "a list of paths written into the keys at issue",
    "XRAY_ACCESS_LOG_PATH": _PATH,
    "AWG_CONFIG_PATH": _PATH,
    "AWG_INTERFACE": _UNIT,
    "AWG_NETWORK": _PROTOCOL,
    "AWG_SERVER_ADDRESS": _PROTOCOL,
    "AWG_ENDPOINT_HOST": _ADDRESS,
    "AWG_ENDPOINT_PORT": _ADDRESS,
    "AWG_SERVER_PUBLIC_KEY": _PROTOCOL,
    "AWG_DNS": _PROTOCOL,
    "AWG_MTU": _PROTOCOL,
    "AWG_ALLOWED_IPS": _PROTOCOL,
    "AWG_PERSISTENT_KEEPALIVE": _PROTOCOL,
    "AWG_USE_PRESHARED_KEY": _PROTOCOL,
    "WARP_CONFIG_PATH": _PATH,
    "WARP_INTERFACE": _UNIT,
    "WARP_PING_TARGET": _ADDRESS,
    "WARP_MONITOR_OBSERVER_MODE": "who owns the tunnel, systemd or the bot",
    "WARP_SPLIT_LIST_PATH": _PATH,
    "WARP_SPLIT_DISABLED_MARKER_PATH": _PATH,
    "WARP_SPLIT_FEED_CACHE_DIR": _PATH,
    "WARP_PROXY_EGRESS_ENABLED": "one step of several on the host (docs/warp.md): alone it breaks the proxies' way out",
    "DEFAULT_PROXY_TYPE": _TEXT,
    "DEFAULT_PROXY_HOST": _ADDRESS,
    "DEFAULT_PROXY_PORT": _ADDRESS,
    "DEFAULT_PROXY_LOGIN": _SECRET,
    "DEFAULT_PROXY_PASSWORD": _SECRET,
    "DEFAULT_PROXY_NOTE": _TEXT,
    "SOCKS5_ENABLED": "switched on from «🧩 Протоколы» (PROTOCOL_FLAGS)",
    "SOCKS5_HOST": _ADDRESS,
    "SOCKS5_PORT": _ADDRESS,
    "SOCKS5_LOGIN_PREFIX": _TEXT,
    "SOCKS5_SYSTEM_USER_SHELL": _PATH,
    "SOCKS5_SERVICE_NAME": _UNIT,
    "SOCKS5_PUBLIC_NAME": _TEXT,
    "SOCKS5_NOTE": _TEXT,
    "MTPROTO_ENABLED": "switched on from «🧩 Протоколы» (PROTOCOL_FLAGS)",
    "MTPROTO_MODE": _PROTOCOL,
    "MTPROTO_HOST": _ADDRESS,
    "MTPROTO_PORT": _ADDRESS,
    "MTPROTO_SECRET": _SECRET,
    "MTPROTO_PUBLIC_NAME": _TEXT,
    "MTPROTO_NOTE": _TEXT,
    "MTPROTO_SERVICE_NAME": _UNIT,
    "MTPROTO_BINARY_PATH": _PATH,
    "MTPROTO_RUN_USER": _UNIT,
    "MTPROTO_RUN_GROUP": _UNIT,
    "MTPROTO_CONFIG_DIR": _PATH,
    "MTPROTO_PROXY_SECRET_PATH": _PATH,
    "MTPROTO_PROXY_MULTI_CONF_PATH": _PATH,
    "MTPROTO_MANAGED_DIR": _PATH,
    "MTPROTO_MANAGED_SECRETS_PATH": _PATH,
    "MTPROTO_MANAGED_ENV_PATH": _PATH,
    "MTPROTO_MANAGED_WRAPPER_PATH": _PATH,
    "MTPROTO_BACKUP_DIR": _PATH,
    "MTPROTO_INTERNAL_STATS_PORT": _ADDRESS,
    "MTPROTO_WORKERS": _PROTOCOL,
    "MTPROTO_APPLY_TIMEOUT_SECONDS": _PROTOCOL,
    "MTPROTO_ROLLBACK_ON_APPLY_FAILURE": _PROTOCOL,
    "MTPROTO_STATS_URL": _ADDRESS,
    "HYSTERIA2_ENABLED": "switched on from «🧩 Протоколы» (PROTOCOL_FLAGS)",
    "HYSTERIA2_HOST": _ADDRESS,
    "HYSTERIA2_PORT": _ADDRESS,
    "HYSTERIA2_SNI": _ADDRESS,
    "HYSTERIA2_OBFS_PASSWORD": _OLD,
    "HYSTERIA2_INSECURE": "would switch off the check of the certificate in every link",
    "HYSTERIA2_AUTH_LISTEN": _ADDRESS,
    "HYSTERIA2_STATS_LISTEN": _ADDRESS,
    "HYSTERIA2_STATS_SECRET": _SECRET,
    "HYSTERIA2_SERVICE_NAME": _UNIT,
    "HYSTERIA2_AUTH_SERVICE_NAME": _UNIT,
    "HYSTERIA2_CONFIG_PATH": _PATH,
    "SUBSCRIPTION_ENABLED": "switched in «🔗 All-in-One» with its certificate, port and service (docs/subscription.md)",
    "SUBSCRIPTION_BIND_HOST": _ADDRESS,
    "SUBSCRIPTION_BIND_PORT": _ADDRESS,
    "SUBSCRIPTION_PUBLIC_PORT": _ADDRESS,
    "SUBSCRIPTION_TLS_CERT": _PATH,
    "SUBSCRIPTION_TLS_KEY": _PATH,
    "SUBSCRIPTION_LOCK_PATH": _PATH,
    "SSH_PORT": _ADDRESS,
    "OFFSITE_BACKUP_ENCRYPTION_KEY": _SECRET,
    "OFFSITE_BACKUP_SYSTEM_EXTRA_PATHS": _PATH,
    "ANOMALY_MIN_UNIQUE_IPS": _OLD,
    "IP2ASN_DB_PATH": _PATH,
}
