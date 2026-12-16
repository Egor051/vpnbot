
import base64
import binascii
import logging
import os
import ipaddress
import re
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import find_dotenv, load_dotenv

from utils.mtproto_secret import DD as MTPROTO_SECRET_DD
from utils.mtproto_secret import INVALID as MTPROTO_SECRET_INVALID
from utils.mtproto_secret import MtprotoSecret
from utils.mtproto_secret import classify as classify_mtproto_secret
from utils.spider_x import parse_spider_x_pool

logger = logging.getLogger(__name__)


class SettingsError(RuntimeError):
    pass


# The legacy relay variables. Relays live in the ``relays`` table and are managed
# from the admin panel (services/relays.py); these are NOT read any more — not even
# parsed, so a stale or malformed value can never stop the bot. Their presence in
# .env only draws one WARNING at startup ("устаревшие, удалите") and a yellow item
# in the wizard's self-check. RELAY_HEALTH_INTERVAL is NOT one of them: it stays an
# ordinary setting.
LEGACY_RELAY_ENV_VARS: tuple[str, ...] = ("RELAY_ENABLED", "RELAY_NAME", "RELAY_HOST", "RELAY_SOURCE_IPS")


# The largest value an SQLite INTEGER column holds (users.telegram_user_id).
_SQLITE_MAX_INTEGER = 2**63 - 1

# KEY_EXPIRY_NOTIFY_DAYS: a reminder further ahead than KEY_MAX_TRIAL_DAYS' own
# ceiling means nothing, and a huge value overflowed timedelta in the expiry loop.
KEY_EXPIRY_NOTIFY_DAYS_MAX = 3650


# SERVER_FLAG_EMOJI is a display decoration, not data: a short cap keeps a typo
# (a whole sentence pasted into it) from bloating every link name.
SERVER_FLAG_EMOJI_MAX_CHARS = 16


def _required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise SettingsError(f"Не задана обязательная переменная окружения {name}")
    if value.startswith("<") and value.endswith(">"):
        raise SettingsError(
            f"Переменная {name} содержит незаполненный плейсхолдер из .env.example — задайте реальное значение"
        )
    return value


def _optional(name: str, default: str = "") -> str:
    # NOTE: an explicitly empty value (``VAR=``) intentionally yields "" rather
    # than *default* — several call sites rely on that to fail closed (e.g. the
    # managed MTProto paths reject a blanked value via _non_empty()). Values that
    # must keep a safe fallback when blanked apply ``or default`` at the call site.
    return os.getenv(name, default).strip()


def _int(name: str, default: int | None = None) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        if default is None:
            raise SettingsError(f"Не задана обязательная переменная окружения {name}")
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise SettingsError(f"Переменная {name} должна быть целым числом") from exc


def _int_range(name: str, default: int | None, min_value: int, max_value: int) -> int:
    value = _int(name, default)
    if not min_value <= value <= max_value:
        raise SettingsError(f"Переменная {name} должна быть в диапазоне {min_value}–{max_value}")
    return value


def _optional_int_range(name: str, min_value: int, max_value: int) -> int | None:
    raw = _optional(name)
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError as exc:
        raise SettingsError(f"Переменная {name} должна быть целым числом") from exc
    if not min_value <= value <= max_value:
        raise SettingsError(f"Переменная {name} должна быть в диапазоне {min_value}–{max_value}")
    return value


def _bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    value = raw.strip().lower()
    if value in {"1", "true", "yes", "y", "on"}:
        return True
    if value in {"0", "false", "no", "n", "off"}:
        return False
    raise SettingsError(f"Переменная {name} должна быть явным boolean: true/false, yes/no, on/off или 1/0")


def _choice(name: str, default: str, allowed: set[str]) -> str:
    value = _optional(name, default).lower()
    if value not in allowed:
        allowed_values = ", ".join(sorted(allowed))
        raise SettingsError(f"Переменная {name} должна быть одним из значений: {allowed_values}")
    return value


def _non_empty(name: str, value: str) -> str:
    if not value:
        raise SettingsError(f"Не задана обязательная переменная окружения {name}")
    return value


def _no_control_chars(name: str, value: str) -> str:
    """Reject control characters in values that flow into generated configs/links.

    A newline injected into e.g. XRAY_SNI or AWG_ENDPOINT_HOST could break the
    Xray config.json / WireGuard config or the generated client URI.
    """
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise SettingsError(f"{name} содержит недопустимые управляющие символы")
    return value


# The MTU an AWG interface or client config may carry: AWG_MTU here, a key's own MTU
# in services/awg.py and the bot's MTU prompts — one source. Below 576 an IPv4 tunnel
# is broken, and Linux refuses an interface MTU under 68 outright.
AWG_MTU_MIN = 576
AWG_MTU_MAX = 1500

IP2ASN_DB_PATH_DEFAULT = Path("/opt/vpn-service/data/ip2asn-v4.tsv")


def _ip2asn_db_path() -> Path:
    """IP2ASN_DB_PATH, or the default path.

    Never fatal: the anomaly detector already degrades to /24 networks without the
    database, so a value that cannot be a path (control characters) falls back to
    the default with a WARNING instead of stopping a bot that ran with it before.
    """
    value = _optional("IP2ASN_DB_PATH")
    if not value:
        return IP2ASN_DB_PATH_DEFAULT
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        logger.warning(
            "IP2ASN_DB_PATH contains control characters — using the default %s",
            IP2ASN_DB_PATH_DEFAULT,
        )
        return IP2ASN_DB_PATH_DEFAULT
    return Path(value)


IP_DRIFT_CHECK_INTERVAL_MIN = 60


def _ip_drift_check_interval() -> int:
    """IP_DRIFT_CHECK_INTERVAL: 0 (off) or 60 to 86400 seconds.

    Every check asks Cloudflare's /cdn-cgi/trace for the egress address, so a few
    seconds would hammer it on a 1-vCPU host. Never fatal: 1 to 59 is raised to 60
    with a WARNING — a bot that ran with it before still starts.
    """
    value = _int_range("IP_DRIFT_CHECK_INTERVAL", 600, 0, 86400)
    if 0 < value < IP_DRIFT_CHECK_INTERVAL_MIN:
        logger.warning(
            "IP_DRIFT_CHECK_INTERVAL=%d is below the minimum: using %d s (0 turns the check off)",
            value,
            IP_DRIFT_CHECK_INTERVAL_MIN,
        )
        return IP_DRIFT_CHECK_INTERVAL_MIN
    return value


def _mtproto_secret(value: str) -> MtprotoSecret:
    """MTPROTO_SECRET in its normal form (audit Z04-039).

    Never fatal: a ``dd``-prefixed or base64 secret is normalised, and one in no
    known format turns MTProto's static links off with a WARNING — the bot starts,
    the admin panel shows the class, and an issue answers "not configured". The
    WARNING names the class only, never the value.
    """
    info = classify_mtproto_secret(value)
    if info.kind == MTPROTO_SECRET_INVALID:
        logger.warning(
            "MTPROTO_SECRET is in no known format (32 hex digits, dd + 32 hex, ee fake-TLS, "
            "or their base64): static MTProto links are off until it is fixed"
        )
    elif info.kind == MTPROTO_SECRET_DD:
        logger.info("MTPROTO_SECRET has the dd prefix: links use the key without it (option 2 adds it back)")
    return info


def _hysteria2_obfs_password_deprecated() -> str:
    """DEPRECATED: salamander obfuscation was dropped (plain QUIC on UDP/443).

    The value is still parsed (so a live .env that pins HYSTERIA2_OBFS_PASSWORD
    does not fail startup) but is otherwise unused — logs once instead of
    raising, per the fail-closed-only-where-it-matters policy for this var.
    """
    value = _no_control_chars("HYSTERIA2_OBFS_PASSWORD", _optional("HYSTERIA2_OBFS_PASSWORD"))
    if value:
        logger.warning(
            "HYSTERIA2_OBFS_PASSWORD is set but deprecated (salamander obfuscation was "
            "dropped, Hysteria2 now runs plain QUIC on UDP/443) — the value is ignored"
        )
    return value


# The dedicated system account the MTProto proxy drops to (mtproto-proxy -u). The
# deploy creates it where MTProxy is enabled (scripts/deploy.sh
# ensure_mtproxy_run_user); deploy/run-mtproxy-managed falls back to it too.
MTPROTO_DEFAULT_RUN_ACCOUNT = "mtproxy"


def _mtproto_run_account(name: str, value: str, *, group: bool) -> str:
    """MTPROTO_RUN_USER / MTPROTO_RUN_GROUP: never root, never empty.

    The proxy is internet-facing and must drop its privileges, so root — by name or
    as uid/gid 0 under any name — is replaced by the dedicated account, and so is an
    empty value, with a WARNING instead of a refusal: a .env that carries either has
    been starting the bot until now and must keep doing so (the root helper refuses
    root in the env it installs; the wrapper refuses to start the proxy as root).
    """
    raw = value.strip()
    if raw and raw != "root" and not _names_id_zero(raw, group=group):
        return raw
    logger.warning(
        "%s=%r would run the MTProto proxy %s; using the dedicated %r account instead",
        name,
        raw,
        "as root" if raw else "with no account",
        MTPROTO_DEFAULT_RUN_ACCOUNT,
    )
    return MTPROTO_DEFAULT_RUN_ACCOUNT


def _names_id_zero(account: str, *, group: bool) -> bool:
    """Is *account* a numeric 0 or a local user/group whose id is 0?"""
    if account.isascii() and account.isdigit():
        return int(account) == 0
    try:
        if group:
            import grp

            return grp.getgrnam(account).gr_gid == 0
        import pwd

        return pwd.getpwnam(account).pw_uid == 0
    except (KeyError, ImportError):
        return False


_SOCKS5_FORBIDDEN_PREFIXES = frozenset({"", "root", "admin", "user", "test", "ubuntu", "www", "daemon"})


def _socks5_login_prefix(value: str) -> str:
    if not value:
        raise SettingsError("SOCKS5_LOGIN_PREFIX не должен быть пустым")
    if re.fullmatch(r"[A-Za-z0-9_]+", value) is None:
        raise SettingsError("SOCKS5_LOGIN_PREFIX должен содержать только A-Z, a-z, 0-9 и _")
    if value[0].isdigit():
        raise SettingsError("SOCKS5_LOGIN_PREFIX должен начинаться с буквы или _")
    normalized = value.strip("_").lower()
    if normalized in _SOCKS5_FORBIDDEN_PREFIXES:
        raise SettingsError("SOCKS5_LOGIN_PREFIX слишком общий или опасный")
    return value


def _path_list(name: str, default: tuple[Path, ...] = ()) -> tuple[Path, ...]:
    """Parse a comma-separated list of absolute filesystem paths.

    An unset variable yields *default*; an explicitly blank one (``VAR=``) yields an
    empty tuple, which is how the system bundle's path set is emptied without also
    switching the bundle off. Relative paths are rejected — these name locations on
    the host, and a relative one would silently resolve against the bot's working
    directory instead.
    """
    if os.getenv(name) is None:
        return default
    raw = _no_control_chars(name, _optional(name))
    result: list[Path] = []
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        path = Path(item)
        if not path.is_absolute():
            raise SettingsError(f"Переменная {name}: путь {item} должен быть абсолютным")
        result.append(path)
    return tuple(result)


def _glob_list(name: str, default: tuple[str, ...] = ()) -> tuple[str, ...]:
    """Parse a comma-separated list of fnmatch globs matched against a full path.

    Unlike :func:`_path_list`, a blank value (unset or ``VAR=``) yields *default*: an
    operator who copies an empty line from .env.example must not silently drop the
    shipped exclusions. Each glob must be non-empty and either absolute (``/…``) or
    start with ``*`` — the globs are matched against absolute paths, so a relative
    one such as ``config.json.bak`` could never match anything, and that typo is
    better refused at startup than discovered in a bundle that is larger than
    expected.
    """
    raw = _no_control_chars(name, _optional(name))
    if not raw:
        return default
    result: list[str] = []
    for item in raw.split(","):
        item = item.strip()
        if not item:
            raise SettingsError(
                f"Переменная {name}: пустой шаблон в списке — уберите лишнюю запятую"
            )
        if not item.startswith(("/", "*")):
            raise SettingsError(
                f"Переменная {name}: шаблон {item} сравнивается с полным абсолютным путём "
                f"и потому ничего не исключит — укажите абсолютный путь (/…) или начните "
                f"шаблон с * (например */{item})"
            )
        result.append(item)
    return tuple(result)


def _int_list_positive(name: str, default: tuple[int, ...], max_value: int | None = None) -> tuple[int, ...]:
    raw = _optional(name)
    if not raw:
        return default
    result: list[int] = []
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        try:
            v = int(item)
        except ValueError as exc:
            raise SettingsError(f"Переменная {name} должна быть списком целых чисел через запятую") from exc
        if v <= 0:
            raise SettingsError(f"Переменная {name}: все значения должны быть положительными числами")
        if max_value is not None and v > max_value:
            raise SettingsError(f"Переменная {name}: значения должны быть не больше {max_value}")
        result.append(v)
    return tuple(sorted(set(result), reverse=True))


def _fernet_key(name: str) -> str:
    value = _optional(name)
    if not value:
        return ""
    error = SettingsError(
        f"{name} должен быть корректным Fernet-ключом "
        "(44-символьный URL-safe base64, сгенерируйте командой: "
        'python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())")'
    )
    if len(value) != 44 or re.fullmatch(r"[A-Za-z0-9_\-=]+", value) is None:
        raise error
    # A real Fernet key is 32 raw bytes encoded as URL-safe base64; verify the
    # bytes decode and have the right length instead of trusting the charset only.
    try:
        if len(base64.urlsafe_b64decode(value)) != 32:
            raise error
    except (ValueError, binascii.Error) as exc:
        raise error from exc
    return value


def _loopback_host_port(name: str, value: str) -> str:
    """Validate a ``host:port`` whose host must be loopback.

    The hy2_auth endpoint must never be reachable off the box, so the bind host
    is constrained to a loopback address here (defence-in-depth alongside the
    hy2_auth process enforcing the same invariant).
    """
    value = _no_control_chars(name, value).strip()
    host, sep, port_raw = value.rpartition(":")
    if not sep or not host:
        raise SettingsError(f"{name} должен быть в формате host:port")
    host = host.strip("[]")  # tolerate bracketed IPv6 loopback ([::1]:8444)
    try:
        port = int(port_raw)
    except ValueError as exc:
        raise SettingsError(f"{name}: порт должен быть целым числом") from exc
    if not 1 <= port <= 65535:
        raise SettingsError(f"{name}: порт должен быть в диапазоне 1–65535")
    try:
        address = ipaddress.ip_address(host)
    except ValueError as exc:
        if host == "localhost":
            return value
        raise SettingsError(f"{name}: host должен быть loopback (127.0.0.1, ::1 или localhost)") from exc
    if not address.is_loopback:
        raise SettingsError(f"{name}: host должен быть loopback (127.0.0.1, ::1 или localhost)")
    return value


def _loopback_host(name: str, value: str) -> str:
    """Validate a bare bind HOST that must be loopback (no port component).

    Sibling of :func:`_loopback_host_port` for settings that carry host and port
    separately (SUBSCRIPTION_BIND_HOST/PORT). The subscription endpoint speaks
    plain HTTP, so binding it off-loopback would put every client link of a bundle
    on a cleartext socket — refused here rather than silently bound.
    """
    host = _no_control_chars(name, value).strip().strip("[]")
    if host == "localhost":
        return host
    try:
        address = ipaddress.ip_address(host)
    except ValueError as exc:
        raise SettingsError(f"{name}: host должен быть loopback (127.0.0.1, ::1 или localhost)") from exc
    if not address.is_loopback:
        raise SettingsError(f"{name}: host должен быть loopback (127.0.0.1, ::1 или localhost)")
    return host


def _telegram_api_base(name: str, value: str) -> str:
    """Validate the Bot API base URL. Empty keeps the production api.telegram.org.

    The bot token travels in the path of every request to this URL, so plain http
    is accepted only towards a loopback host (a local Bot API server, the CI mock).
    """
    value = _no_control_chars(name, value).strip()
    if not value:
        return ""
    parts = urlsplit(value)
    host = parts.hostname or ""
    if parts.scheme not in {"https", "http"} or not host:
        raise SettingsError(f"{name} должен быть URL вида https://host[:port]")
    if parts.query or parts.fragment or parts.username or parts.password:
        raise SettingsError(f"{name} не должен содержать query, fragment или учётные данные")
    if parts.scheme == "http":
        try:
            loopback = host == "localhost" or ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = False
        if not loopback:
            raise SettingsError(f"{name}: http допустим только для loopback-хоста, иначе https")
    return value.rstrip("/")


def _optional_path(name: str) -> Path | None:
    """Return an optional filesystem path setting, or None when unset/blank."""
    value = _no_control_chars(name, _optional(name))
    return Path(value) if value else None


def _admin_ids(raw: str) -> frozenset[int]:
    """Parse ADMIN_IDS. Empty is allowed: a fresh install has no superadmin yet.

    The first superadmin then claims the bot with the one-time deep link
    scripts/install.sh prints (services/superadmin_claim.py). The placeholder
    from .env.example is still refused — it means the file was never edited.
    """
    raw = raw.strip()
    if raw.startswith("<") and raw.endswith(">"):
        raise SettingsError(
            "Переменная ADMIN_IDS содержит незаполненный плейсхолдер из .env.example — "
            "задайте Telegram ID или оставьте значение пустым"
        )
    values: set[int] = set()
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        try:
            parsed = int(item)
        except ValueError as exc:
            raise SettingsError("ADMIN_IDS должен быть списком Telegram ID через запятую") from exc
        if parsed <= 0:
            raise SettingsError("ADMIN_IDS: все Telegram ID должны быть положительными числами")
        if parsed > _SQLITE_MAX_INTEGER:
            # Stored in users.telegram_user_id: a larger value would fail at startup
            # with an OverflowError from the SQLite binding instead of this message.
            raise SettingsError("ADMIN_IDS: Telegram ID слишком велик")
        values.add(parsed)
    return frozenset(values)


def _xray_short_id(value: str, *, required: bool) -> str:
    if not value:
        if required:
            raise SettingsError("XRAY_SHORT_ID должен быть задан, если XRAY_MANAGE_SHORT_IDS=false")
        return ""
    if len(value) > 16 or len(value) % 2 != 0 or re.fullmatch(r"[0-9a-fA-F]+", value) is None:
        raise SettingsError("XRAY_SHORT_ID должен быть hex-строкой чётной длины до 16 символов")
    return value.lower()


def _server_flag_emoji(name: str, value: str) -> str:
    """The flag appended to standalone / basic-subscription link names."""
    value = _no_control_chars(name, value).strip()
    if not value:
        raise SettingsError(f"{name} не должен быть пустым")
    if len(value) > SERVER_FLAG_EMOJI_MAX_CHARS:
        raise SettingsError(f"{name} должен быть не длиннее {SERVER_FLAG_EMOJI_MAX_CHARS} символов")
    return value


def _ipv4_network(name: str, value: str) -> str:
    try:
        network = ipaddress.ip_network(value, strict=False)
    except ValueError as exc:
        raise SettingsError(f"{name} должен быть корректной IPv4-сетью") from exc
    if network.version != 4:
        raise SettingsError(f"{name} сейчас поддерживает только IPv4")
    return value


def _ipv4_address_in_network(name: str, value: str, network_value: str) -> str:
    try:
        network = ipaddress.ip_network(network_value, strict=False)
        address = ipaddress.ip_address(value.split("/", 1)[0])
    except ValueError as exc:
        raise SettingsError(f"{name} должен быть корректным IPv4-адресом внутри AWG_NETWORK") from exc
    if address.version != 4:
        raise SettingsError(f"{name} сейчас поддерживает только IPv4")
    if address not in network:
        raise SettingsError(f"{name} должен входить в AWG_NETWORK")
    if address == network.network_address or address == network.broadcast_address:
        raise SettingsError(f"{name} не должен быть network или broadcast address")
    return str(address)


@dataclass(frozen=True, slots=True)
class Settings:
    bot_token: str = field(repr=False)
    # The EFFECTIVE superadmins. load_settings() fills it with ADMIN_IDS; bot
    # startup replaces it with services.superadmins.SuperadminSet — ADMIN_IDS + the
    # users who claimed the bot (claimed_superadmins), a live view a successful
    # claim extends without a restart. Every consumer (roles, alerts, the command
    # menu, the maintenance gate) reads this one field.
    admin_ids: AbstractSet[int]

    db_path: Path
    log_dir: Path
    bot_lock_path: Path
    bot_drop_pending_updates: bool

    xray_config_path: Path
    xray_service_name: str
    xray_apply_mode: str
    xray_inbound_tag: str
    xray_public_host: str
    xray_public_port: int
    xray_reality_public_key: str
    xray_sni: str
    xray_flow: str
    xray_fingerprint: str
    xray_network_type: str
    xray_short_id: str
    xray_manage_short_ids: bool
    xray_allow_restart_on_rollback: bool
    xray_stats_server: str

    awg_config_path: Path
    awg_interface: str
    awg_network: str
    awg_server_address: str
    awg_endpoint_host: str
    awg_endpoint_port: int
    awg_server_public_key: str
    awg_client_dns: str
    awg_mtu: int | None
    awg_allowed_ips: str
    awg_persistent_keepalive: int
    awg_use_preshared_key: bool

    default_proxy_type: str
    default_proxy_host: str
    default_proxy_port: int | None
    default_proxy_login: str
    default_proxy_password: str = field(repr=False)
    default_proxy_note: str
    audit_retention_days: int
    config_backup_keep_last: int
    sqlite_synchronous: str = "FULL"
    awg_stats_interval: int = 60
    xray_stats_interval: int = 60
    socks5_enabled: bool = False
    socks5_host: str = ""
    socks5_port: int | None = None
    socks5_login_prefix: str = "vpn_socks_"
    socks5_system_user_shell: str = "/usr/sbin/nologin"
    socks5_service_name: str = "danted"
    socks5_public_name: str = "SOCKS5 Proxy"
    socks5_note: str = "SOCKS5 Dante proxy on server"
    mtproto_enabled: bool = False
    mtproto_mode: str = "static"
    mtproto_host: str = ""
    mtproto_port: int = 8443
    mtproto_secret: str = field(default="", repr=False)
    # The format MTPROTO_SECRET was given in (utils/mtproto_secret.py: plain, dd, ee,
    # invalid, or "" when unset). mtproto_secret holds its normal form; an invalid
    # one leaves it empty, which turns the static links off (audit Z04-039).
    mtproto_secret_class: str = ""
    mtproto_public_name: str = "Telegram MTProto Proxy"
    mtproto_note: str = "MTProto proxy for Telegram"
    mtproto_stats_url: str = ""
    mtproto_service_name: str = "mtproxy"
    mtproto_binary_path: Path = Path("/usr/local/bin/mtproto-proxy")
    mtproto_run_user: str = "mtproxy"
    mtproto_run_group: str = "mtproxy"
    mtproto_config_dir: Path = Path("/etc/mtproxy")
    mtproto_proxy_secret_path: Path = Path("/etc/mtproxy/proxy-secret")
    mtproto_proxy_multi_conf_path: Path = Path("/etc/mtproxy/proxy-multi.conf")
    mtproto_managed_dir: Path = Path("/etc/mtproxy/vpn-bot")
    mtproto_managed_secrets_path: Path = Path("/etc/mtproxy/vpn-bot/managed-secrets.json")
    mtproto_managed_env_path: Path = Path("/etc/mtproxy/vpn-bot/mtproxy.env")
    mtproto_managed_wrapper_path: Path = Path("/opt/vpn-service/scripts/run-mtproxy-managed")
    mtproto_backup_dir: Path = Path("/etc/mtproxy/vpn-bot/backups")
    mtproto_internal_stats_port: int | None = 8888
    mtproto_workers: int = 1
    mtproto_apply_timeout_seconds: int = 10
    mtproto_rollback_on_apply_failure: bool = True
    mtproto_keep_last_backups: int = 10
    # Xray config.json backups XrayConfigAdapter keeps (its own exact name template only),
    # pruned after each successful mutation. CONFIG_BACKUP_KEEP_LAST no longer applies to Xray.
    xray_config_backup_keep: int = 10
    privilege_helpers_enabled: bool = False
    helper_staging_root: Path = Path("/run/vpn-bot")
    socks5_user_helper_path: Path = Path("/usr/local/sbin/vpn-bot-socks5-user")
    xray_apply_helper_path: Path = Path("/usr/local/sbin/vpn-bot-xray-apply")
    awg_apply_helper_path: Path = Path("/usr/local/sbin/vpn-bot-awg-apply")
    mtproto_apply_helper_path: Path = Path("/usr/local/sbin/vpn-bot-mtproxy-apply")
    # Cascade removal of a protocol from the host (deploy/helpers/vpn-bot-protocol-
    # uninstall). None = the default of the privilege model: the checkout's own copy
    # in the root model, the sudoers-granted /usr/local/sbin copy in helper mode.
    protocol_uninstall_helper_path: Path | None = None
    # Where that helper writes its markers (/etc/vpn-bot/uninstalled/<proto>); the
    # helper has the path compiled in, the bot only reads it. None — the default of
    # every Settings a test builds by hand — reads no marker at all; load_settings
    # sets the real directory (PROTOCOL_UNINSTALL_MARKER_DIR below, not .env).
    protocol_uninstall_marker_dir: Path | None = None
    xray_helper_staging_dir: Path = Path("/run/vpn-bot/xray")
    awg_helper_staging_dir: Path = Path("/run/vpn-bot/awg")
    mtproto_helper_staging_dir: Path = Path("/run/vpn-bot/mtproxy")
    warp_config_path: Path = Path("/etc/amnezia/out-warp.conf")
    warp_interface: str = "out-warp"
    warp_ping_target: str = "162.159.140.245"
    warp_install_helper_path: Path = Path("/usr/local/sbin/vpn-bot-warp-install")
    warp_iface_helper_path: Path = Path("/usr/local/sbin/vpn-bot-warp-iface")
    warp_routes_helper_path: Path = Path("/usr/local/sbin/vpn-bot-warp-routes")
    warp_status_helper_path: Path = Path("/usr/local/sbin/vpn-bot-warp-status")
    warp_helper_staging_dir: Path = Path("/run/vpn-bot/warp")
    # Observer mode (default): the bot's health monitor only watches the tunnel
    # (probes, DB state, admin notifications) and NEVER touches the interface or
    # routes — those are owned by systemd (``awg-quick@out-warp`` +
    # ``warp-routes.service``). Set to False only to restore the legacy model where
    # the bot itself brings the interface up/down and adds/removes the routes.
    warp_monitor_observer_mode: bool = True
    # Time-based switch windows: the monitor declares the tunnel down only after
    # ``fail_window`` seconds of continuous no-response, and back up only after
    # ``recover_window`` seconds of continuous success — so a single dropped (or single
    # recovered) probe never flaps the routing. The probe cadence is adaptive:
    # ``interval`` seconds while the last probe answered, dropping to ``fast_interval``
    # the moment a probe gets no response.
    warp_monitor_fail_window_seconds: int = 60
    warp_monitor_recover_window_seconds: int = 60
    warp_monitor_interval_seconds: int = 10
    warp_monitor_fast_interval_seconds: int = 3
    # Selective-split list and its privileged apply helper.
    # The bot reads the list file directly (0644); writes go exclusively through
    # the helper which validates, writes atomically, and restarts the service.
    warp_split_list_path: Path = Path("/etc/vpn-bot/warp-split.list")
    warp_split_apply_helper_path: Path = Path("/usr/local/sbin/vpn-bot-warp-split-apply")
    # Privileged on/off/restart/status helper for split ROUTING (table T) plus the
    # root-owned intent marker it manages. Toggling these buttons operates on the
    # selective-split routes only — never the awg-quick@out-warp interface/process.
    # The bot reads the marker directly (root:root 0644) but mutates routing solely
    # through this helper.
    warp_split_state_helper_path: Path = Path("/usr/local/sbin/vpn-bot-warp-split-state")
    warp_split_disabled_marker_path: Path = Path("/etc/vpn-bot/warp-split.disabled")
    # Split-list prefix feeds. The scheduler is OFF by default (0): a background
    # job that rewrites the routing policy for every client must be switched on
    # deliberately, not inherited from an upgrade. Manual "refresh now" from the
    # panel works regardless, and always previews the delta and asks first.
    warp_split_feeds_interval_sec: int = 0
    warp_split_feed_timeout_sec: int = 20
    warp_split_feed_max_bytes: int = 2_000_000
    warp_split_feed_cache_dir: Path = Path("/var/lib/vpn-bot/warp-feeds")
    # What a scheduled run may DO, as opposed to how often it runs: 'off' applies
    # nothing, 'review' sends every change for approval, 'auto' applies what clears
    # the guards below and queues everything else. Default 'review' so that turning
    # the scheduler on is not also a decision to let it write unattended — two
    # separate acts, and only one of them is undone by reading a message.
    warp_split_feeds_mode: str = "review"
    # Ratchet thresholds, measured in ADDRESSES against the last state actually
    # applied — never against the previous run's candidate, or a feed that shrinks
    # a little on every run would walk away unnoticed. Shrink applies to add and
    # subtract sources alike: a subtrahend that shrinks routes MORE foreign address
    # space, which is the direction that is easy to forget.
    warp_split_max_shrink_pct: int = 20
    warp_split_max_growth_pct: int = 50
    # Auto mode applies a non-trivial change only after seeing the same candidate
    # this many runs in a row, so a single broken publication that is corrected an
    # hour later never reaches the routing table.
    warp_split_confirm_streak: int = 2
    # A source whose last successful fetch is older than this makes the merged
    # state "incomplete": the candidate is held for approval rather than applied
    # from a copy nobody has been able to confirm for days.
    warp_split_feed_stale_after_sec: int = 259_200
    # Per-message alert de-duplication window. Held in memory, so a restart may
    # repeat one message; approval cards are never suppressed by it.
    warp_split_alert_cooldown_sec: int = 3600
    # Consecutive failed fetches of one source before the admins hear about it.
    # One timeout is noise; three runs in a row is a feed that has stopped.
    warp_split_feed_fail_streak: int = 3
    # Hard ceiling and shortest accepted mask for the routed list. Both are
    # whole-operation guards: exceeding either refuses the update entirely rather
    # than trimming it, because a half-applied routing policy is harder to notice
    # than a refused one.
    warp_split_max_prefixes: int = 1500
    warp_split_min_prefixlen: int = 8
    # Route LOCAL proxy egress (Dante/Xray/MTProto) through the WARP tunnel too.
    # When true the Xray config writer binds the freedom outbound's egress source to
    # the tunnel IP (``sendThrough``) so its traffic is diverted into the tunnel by
    # ``vpn-bot-warp-routes``. Off by default; flipped on as part of the manual WARP
    # proxy-egress activation runbook. Independent of the tunnel-up monitor above.
    warp_proxy_egress_enabled: bool = False
    health_port: int | None = None
    health_host: str = "127.0.0.1"
    key_expiry_check_interval: int = 1800
    key_expiry_notify_days: tuple[int, ...] = ()
    key_max_trial_days: int = 365
    offsite_backup_encryption_key: str = field(default="", repr=False)
    offsite_backup_interval: int = 604800
    # When enabled, each offsite backup run also sends a second encrypted archive
    # (the "recovery bundle") with .env + service configs needed to rebuild the
    # service on a clean server. The DB backup itself is unchanged.
    offsite_backup_include_configs: bool = True
    # Path to the .env file included in the recovery bundle. None disables only the
    # .env entry (configs are still bundled). Resolved at load time.
    offsite_backup_env_path: Path | None = None
    # When enabled, each offsite backup run also sends a THIRD encrypted archive
    # (the "system bundle") with the host-level state in offsite_backup_system_paths:
    # ACME account + certs, the REALITY decoy site, nginx/sysctl/ufw/fail2ban, the
    # systemd units and their enablement symlinks, and the passwd/group UID map.
    # Same Fernet key and same 30-day decrypt TTL as the other two artifacts; the DB
    # backup and the recovery bundle are unchanged by it.
    offsite_backup_include_system: bool = True
    # Files and directories bundled into the system archive. Directories are walked;
    # missing entries are skipped best-effort. Resolved at load time.
    offsite_backup_system_paths: tuple[Path, ...] = ()
    # fnmatch globs (matched against the full path) for walked entries left out of the
    # system archive and listed in its manifest as excluded_by_policy. Resolved at
    # load time from DEFAULT_OFFSITE_SYSTEM_EXCLUDE and the two EXCLUDE variables.
    offsite_backup_system_exclude: tuple[str, ...] = ()
    # The FULL snapshot (docs/backup-restore.md): every OFFSITE_BACKUP_INTERVAL the setup
    # wizard's read-only «backup» run takes it (root reads the whole registry), the bot
    # encrypts it with the same key and sends it to the superadmins — the one artifact
    # «♻️ Восстановление» restores from. Needs the key; off without it.
    offsite_backup_include_full: bool = True
    anomaly_check_interval: int = 300
    anomaly_window_seconds: int = 3600
    # DEPRECATED: retained only as the default for anomaly_unique_nets. The
    # detector now thresholds on distinct networks, not raw IPs.
    anomaly_min_unique_ips: int = 3
    # Alert threshold in distinct networks (ASN or /24) per key within the
    # window. Replaces the raw-IP count so carrier IP rotation / mobile↔Wi-Fi
    # switching for one user no longer trips a false positive.
    anomaly_unique_nets: int = 3
    # The local iptoasn IPv4 table the detector groups source IPs by
    # (adapters/ip_asn.py); kept fresh by deploy/vpn-bot-ip2asn.timer.
    ip2asn_db_path: Path = Path("/opt/vpn-service/data/ip2asn-v4.tsv")
    anomaly_auto_revoke: bool = False
    anomaly_cooldown_seconds: int = 7200
    anomaly_concurrent_window_seconds: int = 600
    # Hysteria2 key-sharing threshold: alert when a key has >= this many concurrent
    # connections (via the Traffic Stats API /online). 0 disables the hy2 check.
    anomaly_hysteria2_max_conn: int = 0
    # How often (seconds) the background loop sends due scheduled announcements.
    # 0 disables the loop (announcements can still be scheduled; they just wait for a restart).
    scheduled_announcements_interval: int = 60
    xray_access_log_path: str = ""
    bot_language: str = "ru"
    # Second VLESS transport (XHTTP+REALITY) as a separate inbound. Inert while
    # disabled: when xray_xhttp_enabled is False the bot behaves exactly as before
    # and never touches the vless-xhttp-reality inbound. Defaulted so existing
    # Settings(...) call sites keep working unchanged.
    xray_xhttp_enabled: bool = False
    xray_xhttp_inbound_tag: str = "vless-xhttp-reality"
    # xray_xhttp_port is retained for back-compat but no longer used to build VLESS
    # (HTTP) links: in the fallback topology http rides vless-in's public :443
    # (xray_public_port), and the XHTTP inbound listens only on loopback.
    xray_xhttp_port: int = 8443
    xray_xhttp_path: str = "/v1/messages/stream"
    # Client-side XHTTP mode written into VLESS (HTTP) links. Default stream-one: a single
    # full-duplex HTTP/2 session, the cleanest fit for direct REALITY and confirmed working
    # through the catch-all fallback. packet-up is a switchable option for request
    # throttling on long sessions or CDN passthrough (xmux rotates connections there);
    # stream-up (two-request) is only for environments without single-request full-duplex
    # and is not needed on direct REALITY.
    xray_xhttp_mode: str = "stream-one"
    # Per-key REALITY spiderX (spx) pool. Empty tuple = never emit spx (default,
    # bot behaviour unchanged). When populated, each VLESS link gets a value
    # picked deterministically from this pool by hashing the key UUID. Purely
    # client-side: the server inbound / xray config are never touched.
    xray_spider_x_pool: tuple[str, ...] = ()
    # Rotation period (hours, 0-720) of spiderX for the VLESS children of an
    # all-in-one bundle. 0 = off: every link carries the key's stored spider_x,
    # byte-for-byte as before. >0 = a bundle child's link walks the pool, one entry
    # per period, computed at render time (utils.spider_x.rotating_spider_x) and
    # never written back. Inert while the pool is empty; standalone keys always
    # keep their stored value.
    xray_spider_x_rotation_hours: int = 0
    # Hysteria2 (apernet v2) integration. The data plane (a standalone hysteria
    # server + the hy2_auth endpoint) runs independently of the bot; these settings
    # only let the bot build client links and gate issuance. HOST/PORT/SNI are
    # global (one server, shared by every issued key). Salamander obfuscation was
    # dropped (plain QUIC on UDP/443, see deploy/hysteria/config.yaml) — OBFS_PASSWORD
    # is deprecated, ignored at issuance and no longer required to match the server
    # config. AUTH_LISTEN is the loopback host:port the separate hy2_auth process
    # binds (used by the operator to point hysteria's auth url at it); the bot
    # never binds it.
    hysteria2_enabled: bool = False
    hysteria2_host: str = ""
    hysteria2_port: int = 443
    hysteria2_sni: str = ""
    # DEPRECATED: salamander obfuscation was dropped (UDP/443 plain QUIC). Retained
    # only so an existing HYSTERIA2_OBFS_PASSWORD in a live .env does not fail
    # startup; the value is parsed but never used.
    hysteria2_obfs_password: str = field(default="", repr=False)
    hysteria2_insecure: bool = False
    hysteria2_auth_listen: str = "127.0.0.1:8444"
    # Hysteria2 Traffic Stats API (config.yaml `trafficStats: {listen, secret}`).
    # A loopback HTTP server exposed by hysteria-server itself that powers per-key
    # traffic, the online-clients counter and revoke-kick. The bot only *reads*
    # it (and POSTs /kick); it never binds it. SECRET must equal the config.yaml
    # value. Without a secret the whole hy2 stats/online/kick surface stays inert.
    hysteria2_stats_listen: str = "127.0.0.1:9999"
    hysteria2_stats_secret: str = field(default="", repr=False)
    hysteria2_stats_interval: int = 60
    # systemd unit names for the Hysteria2 data plane. Used ONLY by the on-demand
    # health diagnostics (systemctl is-active), so a down hy2 data plane surfaces
    # in the panel exactly like Xray/AWG. The bot never manages these units.
    hysteria2_service_name: str = "hysteria-server"
    hysteria2_auth_service_name: str = "vpnbot-hy2-auth"
    # /etc/hysteria/config.yaml — the hysteria-server config (obfs password, TLS,
    # trafficStats). Bundled into the offsite recovery archive so a rebuilt box can
    # restore the data plane, mirroring the Xray config.json / AWG .conf backup.
    hysteria2_config_path: Path = Path("/etc/hysteria/config.yaml")
    # Background hy2_auth /healthz probe interval in seconds (0-3600; 0 disables the
    # loop, leaving Hysteria2 backend-health unmonitored). Powers the dashboard /
    # health "Hysteria2: OK/DEGRADED" entry, at parity with Xray/AWG reconciliation.
    hysteria2_health_interval: int = 60
    # All-in-one subscription bundles: one parent row owning several VPN keys so a
    # single subscription URL hands a client every protocol at once. Off by default
    # and gated at the SERVICE layer (KeyBundleService refuses every mutation while
    # this is false) AND at the endpoint (subscription_server answers 404 on every
    # route while this is false), so the flag has teeth before the UI exists.
    subscription_enabled: bool = False
    # Loopback bind of the standalone subscription endpoint (`python -m
    # subscription_server`). PLAIN HTTP, loopback only — a subscription body is a
    # bundle's every client link, so it must never travel a cleartext socket that
    # leaves the box. The default port is 8445 and NOT 8443: 8443 is already taken
    # twice on this host (XRAY_XHTTP_PORT on loopback, MTPROTO_PORT publicly).
    subscription_bind_host: str = "127.0.0.1"
    subscription_bind_port: int = 8445
    # Public HTTPS listener of the same process (aiohttp terminates TLS itself —
    # there is no reverse proxy in this stack). 0 disables it, leaving the endpoint
    # reachable on loopback only. Requires BOTH cert and key: see
    # validate_subscription_ready(), which the sub-server calls at startup.
    subscription_public_port: int = 0
    subscription_tls_cert: Path | None = None
    subscription_tls_key: Path | None = None
    # `Profile-Update-Interval` header (hours): how often a client should re-fetch
    # the subscription. Not a data value — a refresh policy the endpoint advertises.
    subscription_update_interval_hours: int = 12
    # Per-client cooldown (seconds) on GET /sub/{token}; 0 disables throttling.
    subscription_rate_limit_seconds: int = 5
    # How many requests one client may make inside that window before it is
    # refused. The key is the peer address, so a household behind one NAT is a
    # single client: with a burst of 1 two devices refreshing at once throttle
    # each other, which is what this exists to prevent.
    subscription_rate_limit_burst: int = 5
    # Requests through a hub (the fallback mode) are limited per token, so tokens that
    # resolve to nothing were not limited at all (audit Z10-013). This many such misses
    # per minute through all hubs together; beyond it a token the endpoint has not
    # served yet gets 429 before it is looked up. Tokens it served keep working.
    # 0 disables the budget. Applies only while subscription_rate_limit_seconds > 0.
    subscription_hub_miss_per_minute: int = 60
    # Single-instance lock of the endpoint process (mirrors BOT_LOCK_PATH). Its
    # own file, never the bot's: the two are independent processes and either
    # must be able to run while the other is down.
    subscription_lock_path: Path = Path("/run/vpn-bot-subscription/subscription.lock")
    # L4 relays (see docs/relay.md) are managed from the admin panel and stored
    # in the ``relays`` table — NOT here. Of the old RELAY_* block only the names
    # that are still set remain (never their values): the bot warns once at
    # startup that they are obsolete and should be removed.
    relay_env_vars: tuple[str, ...] = ()
    # Seconds between relay health probes; 0 disables the monitor.
    relay_health_interval: int = 300
    # Seconds between reads of the host check state file
    # (/var/lib/vpn-bot-host-check/last.json); 0 disables the alerts.
    host_check_interval: int = 300
    # Seconds between the checks of the main server's address (services/ip_change.py,
    # docs/ip-change.md): the WAN interface's IPv4 and the egress against the address
    # stored in the database; a drift alerts the superadmins once. 0 disables it.
    ip_drift_check_interval: int = 600
    # The port ssh listens on (both roles; docs/host-state.md#the-ssh-port). The deploy
    # and scripts/vpn-bot-ssh-port move ssh there in two proven phases; the bot only
    # reports the migration and offers «Подтвердить». Default 54321.
    ssh_port: int = 54321
    # Appended to the display name of standalone keys and basic-subscription
    # members (``<label>_🇫🇮``). Display only — never part of email_label.
    server_flag_emoji: str = "🇫🇮"
    # Bot API server base URL (TELEGRAM_API_BASE). Empty = api.telegram.org. Only
    # for a local Bot API server or the installer's CI mock; https, or http on a
    # loopback host, since every request carries the bot token in its path.
    telegram_api_base: str = ""
    # Cloudflare API base URL (CLOUDFLARE_API_BASE). Empty = api.cloudflare.com. Only for
    # the first setup's CI mock (tests/e2e/): https, or http on a loopback host, since
    # every request carries the token in its Authorization header.
    cloudflare_api_base: str = ""

    def validate_xray_ready(self) -> None:
        if self.xray_apply_mode == "api":
            if not self.xray_inbound_tag:
                raise SettingsError("XRAY_APPLY_MODE=api требует XRAY_INBOUND_TAG")
            if not self.xray_stats_server:
                raise SettingsError("XRAY_APPLY_MODE=api требует XRAY_STATS_SERVER")
        if self.xray_xhttp_enabled:
            if not self.xray_xhttp_inbound_tag:
                raise SettingsError("XRAY_XHTTP_ENABLED=true требует XRAY_XHTTP_INBOUND_TAG")
            if self.xray_xhttp_inbound_tag == self.xray_inbound_tag:
                raise SettingsError("XRAY_XHTTP_INBOUND_TAG не должен совпадать с XRAY_INBOUND_TAG")
            if not self.xray_xhttp_path.startswith("/"):
                raise SettingsError("XRAY_XHTTP_PATH должен начинаться с '/'")
        required = {
            "XRAY_PUBLIC_HOST/XRAY_SERVER_ADDRESS": self.xray_public_host,
            "XRAY_REALITY_PUBLIC_KEY/XRAY_PUBLIC_KEY": self.xray_reality_public_key,
            "XRAY_SNI/XRAY_SERVER_NAME": self.xray_sni,
        }
        if not self.xray_manage_short_ids:
            required["XRAY_SHORT_ID"] = self.xray_short_id
        missing = [name for name, value in required.items() if not value]
        if missing:
            raise SettingsError("Для создания Xray-ключа не заданы: " + ", ".join(missing))
        _xray_short_id(self.xray_short_id, required=not self.xray_manage_short_ids)
        if self.xray_network_type not in {"tcp", "raw"}:
            raise SettingsError("XRAY_NETWORK_TYPE должен быть tcp или raw")
        if self.xray_fingerprint not in {
            "chrome",
            "firefox",
            "safari",
            "ios",
            "android",
            "edge",
            "360",
            "qq",
            "random",
            "randomized",
            "randomizedalpn",
            "randomizednoalpn",
        }:
            raise SettingsError("XRAY_FINGERPRINT содержит неподдерживаемое значение")
        if re.fullmatch(r"[A-Za-z0-9_-]+", self.xray_reality_public_key) is None:
            raise SettingsError("XRAY_REALITY_PUBLIC_KEY должен быть base64url-совместимой строкой")

    def validate_hysteria2_ready(self) -> None:
        missing = [
            name
            for name, value in {
                "HYSTERIA2_HOST": self.hysteria2_host,
                "HYSTERIA2_SNI": self.hysteria2_sni,
            }.items()
            if not value
        ]
        if missing:
            raise SettingsError("Для создания Hysteria2-ключа не заданы: " + ", ".join(missing))
        if not 1 <= self.hysteria2_port <= 65535:
            raise SettingsError("Для создания Hysteria2-ключа HYSTERIA2_PORT должен быть в диапазоне 1–65535")

    def is_hysteria2_ready(self) -> bool:
        """Non-raising form of validate_hysteria2_ready() for gating UI affordances.

        Used to hide the Hysteria2 create button when HOST/SNI are not yet
        configured, so the user never sees an option that would fail on issuance.
        Reuses validate_hysteria2_ready() so the two cannot drift.
        """
        try:
            self.validate_hysteria2_ready()
        except SettingsError:
            return False
        return True

    def is_hysteria2_stats_ready(self) -> bool:
        """Whether the Hysteria2 Traffic Stats API is configured (listen + secret).

        Gates construction of the HysteriaStatsAdapter: without both, hy2 traffic
        stats, the online-clients counter and revoke-kick stay inert exactly as
        they were before this feature.
        """
        return bool(self.hysteria2_stats_listen and self.hysteria2_stats_secret)

    def validate_subscription_ready(self) -> None:
        """Fail closed on an unsafe subscription-endpoint configuration.

        Called by the STANDALONE ``subscription_server`` process at startup, never
        by the bot: a misconfigured subscription endpoint must stop that endpoint,
        not take the bot down with it. The one invariant worth refusing to start
        over is a public listener without TLS material — the response body is every
        client link of a bundle, so serving it in cleartext off-loopback would leak
        the whole subscription to any on-path observer. The other: a public port
        that is the loopback site's own, which could only fail to bind.
        """
        if self.subscription_public_port == 0:
            return
        if self.subscription_enabled and self.subscription_public_port == self.subscription_bind_port:
            # The public site binds every interface, loopback included: on the
            # loopback site's port it could only fail with EADDRINUSE (Z10-008).
            # Phase 1 of the deploy refuses the same .env (settings_env_phase1).
            raise SettingsError(
                "SUBSCRIPTION_PUBLIC_PORT совпадает с SUBSCRIPTION_BIND_PORT "
                f"({self.subscription_bind_port}): публичный порт должен быть другим"
            )
        missing = [
            name
            for name, value in {
                "SUBSCRIPTION_TLS_CERT": self.subscription_tls_cert,
                "SUBSCRIPTION_TLS_KEY": self.subscription_tls_key,
            }.items()
            if value is None
        ]
        if missing:
            raise SettingsError(
                "SUBSCRIPTION_PUBLIC_PORT требует TLS: не заданы " + ", ".join(missing)
            )

    def validate_awg_ready(self) -> None:
        missing = [
            name
            for name, value in {
                "AWG_ENDPOINT_HOST": self.awg_endpoint_host,
                "AWG_SERVER_PUBLIC_KEY": self.awg_server_public_key,
            }.items()
            if not value
        ]
        if missing:
            raise SettingsError("Для создания AWG-ключа не заданы: " + ", ".join(missing))
        if not 1 <= self.awg_endpoint_port <= 65535:
            raise SettingsError("Для создания AWG-ключа AWG_ENDPOINT_PORT должен быть в диапазоне 1–65535")


# The uninstall helper's marker directory. Deliberately NOT a .env variable: the
# root helper has it compiled in, and a bot reading another directory would think a
# removed protocol is still there. tests/conftest.py points it at a temp dir, so
# load_settings() in a test never reads the production host's markers.
PROTOCOL_UNINSTALL_MARKER_DIR = Path("/etc/vpn-bot/uninstalled")

# The pending first-superadmin claim scripts/install.sh writes (sha256 of the code
# and its expiry, never the code). Not a .env variable for the same reason as the
# marker dir: the installer has the path compiled in. tests/conftest.py points it
# at a path that does not exist, so a test never sees the host's claim.
SUPERADMIN_CLAIM_PATH = Path("/etc/vpn-bot/claim.json")

# Host-level state bundled into the third offsite artifact (the "system bundle").
# Every entry here is something the DB snapshot and the recovery bundle never
# covered, so before this list existed a rebuilt server had no off-box copy of it.
# Entries may be files or directories; directories are walked. Missing entries are
# skipped best-effort, so the same list is safe on a host that runs only some of
# these services. Override with OFFSITE_BACKUP_SYSTEM_PATHS, or append host-specific
# paths with OFFSITE_BACKUP_SYSTEM_EXTRA_PATHS — e.g. a decoy DECOY_ROOT that lives
# outside /var/www (the usual /var/www/<site> is already covered below). What the walk
# leaves out is DEFAULT_OFFSITE_SYSTEM_EXCLUDE further down.
DEFAULT_OFFSITE_SYSTEM_PATHS: tuple[Path, ...] = (
    # ACME account + issued certificates. account.conf carries the DNS-API token —
    # lose it and no certificate on this host can ever be renewed again.
    Path("/root/.acme.sh"),
    # TLS material the services actually read, plus warp-split.list / its kill flag.
    Path("/etc/vpn-bot"),
    # cert.pem/key.pem and masq/ — the latter is the Hysteria2 mirror of the REALITY
    # decoy site, so it doubles as a copy of the decoy content on a host where
    # masquerade.type is file.
    Path("/etc/hysteria"),
    # This repo ships no nginx template at all: the loopback server blocks that
    # serve REALITY's selfsteal target exist only on the host.
    Path("/etc/nginx/conf.d"),
    Path("/etc/nginx/nginx.conf"),
    # Dante's egress binding (external:) is what puts SOCKS5 traffic in the tunnel;
    # the repo's two danted templates are examples, not the live file.
    Path("/etc/danted.conf"),
    # rp_filter=2 lives here, and source-based policy routing into the WARP table
    # does not work without it. Forwarding, BBR and the socket buffers too.
    Path("/etc/sysctl.d"),
    # sysctl.d/99-sysctl.conf is a symlink to this file on Debian/Ubuntu, and a
    # symlink is stored as its target, not its content — without this entry the
    # base sysctl set would be named in the manifest but never captured.
    Path("/etc/sysctl.conf"),
    # ufw's user-added rules and the routed-traffic policy.
    Path("/etc/ufw/user.rules"),
    Path("/etc/ufw/user6.rules"),
    Path("/etc/default/ufw"),
    Path("/etc/fail2ban/jail.local"),
    # The whole directory is walked so sshd_config, sshd_config.d/, moduli and the
    # host PUBLIC keys are covered — and so the host PRIVATE keys show up in
    # MANIFEST.json as excluded_by_policy rather than never being mentioned. See
    # _SYSTEM_EXCLUDE_GLOBS in services.offsite_backup for why they stay out.
    Path("/etc/ssh"),
    Path("/root/.ssh/authorized_keys"),
    # The whole directory, not just system/: unit files AND the enablement symlinks
    # in */.wants (what records "this unit starts at boot"; several units here exist
    # on no other host copy), journald.conf, and every *.conf.d drop-in directory —
    # journald.conf.d/, networkd.conf.d/ — plus network/. Those drop-ins are part of
    # the managed host state (docs/host-state.md, PR #313), and naming the parent
    # means a drop-in directory added later is covered without touching this list.
    Path("/etc/systemd"),
    # Every user's crontab, not only root's. On the reference host only root's holds
    # a line today — acme.sh --cron (certificate renewal); the old decoy-freshen
    # cron job has been removed there.
    Path("/var/spool/cron/crontabs"),
    # System cron jobs and log-rotation rules — the latter include the repo-managed
    # /etc/logrotate.d/xray (copytruncate) next to whatever packages dropped there.
    Path("/etc/cron.d"),
    Path("/etc/logrotate.d"),
    # The sudo rules non-root helper mode depends on (vpn-bot -> the privileged
    # helpers). No secrets: this is the rule set, not /etc/shadow.
    Path("/etc/sudoers.d"),
    # The UID/GID map. Firewall rules match service traffic by NUMERIC uid
    # (--uid-owner), so a rebuilt host that hands out different UIDs silently routes
    # that traffic the wrong way. /etc/shadow is deliberately NOT included: these
    # are system accounts with no usable password, and password hashes do not
    # belong in a chat message.
    Path("/etc/passwd"),
    Path("/etc/group"),
    # Interface naming/addressing, kept as a reference for the rebuild rather than
    # something to restore verbatim onto different hardware.
    Path("/etc/netplan"),
    # out-warp-routes.list (the split-tunnel prefix set) next to the AWG/WARP confs.
    Path("/etc/amnezia"),
    # The privileged helpers. Most are tracked in scripts/, but the live copies are
    # what actually run and some have drifted from their repo templates.
    Path("/usr/local/sbin"),
    # Third-party apt sources — the amneziawg PPA the DKMS module is built from.
    Path("/etc/apt/sources.list.d"),
    # The REALITY decoy site root (DECOY_ROOT, normally /var/www/<site>). A decoy
    # rebuilt even one byte off breaks selfsteal, and a decoy kept only through
    # OFFSITE_BACKUP_SYSTEM_EXTRA_PATHS is one forgotten variable away from a silent
    # gap. Hence the parent here by default; _EXTRA_PATHS stays for a decoy kept
    # outside /var/www.
    Path("/var/www"),
)

# fnmatch globs for entries the system-bundle walk leaves OUT. Each is matched
# against the entry's FULL path (``*`` also crosses ``/``), files and symlinks alike;
# a match is still listed in MANIFEST.json with reason "excluded_by_policy". Replace
# the set with OFFSITE_BACKUP_SYSTEM_EXCLUDE, add to it with _EXCLUDE_EXTRA. The SSH
# host private keys are NOT here: that exclusion is a hard policy in
# services.offsite_backup that no setting can switch off.
DEFAULT_OFFSITE_SYSTEM_EXCLUDE: tuple[str, ...] = (
    # Hand-made and tool-made config copies: config.json.<token>.bak, config.yaml.bak443,
    # cert.pem.selfsigned.bak, config.json.bak-20260731T095519Z. The live config they
    # copy is already in the bundle (or in the recovery bundle), and in /etc/amnezia
    # each copy is one more copy of the AWG private keys — twenty of them on the
    # reference host.
    "*.bak",
    "*.bak.*",
    "*.bak-*",
    "*.bak[0-9]*",
    # acme.sh's own code — ~276 hook scripts. A reinstall of acme.sh brings them
    # back; what is not reinstallable (account.conf, the issued certs) stays in.
    "/root/.acme.sh/dnsapi/*",
    "/root/.acme.sh/deploy/*",
    "/root/.acme.sh/notify/*",
)


def _offsite_env_path(env_path: str | Path | None) -> Path | None:
    """Resolve which .env file to bundle into the offsite recovery archive.

    Precedence: explicit OFFSITE_BACKUP_ENV_PATH, then the path passed to
    load_settings(), then dotenv's own discovery (find_dotenv, same search
    load_dotenv(None) uses). Returns None when no .env can be located.
    """
    explicit = _optional("OFFSITE_BACKUP_ENV_PATH")
    if explicit:
        return Path(explicit)
    if env_path:
        return Path(env_path)
    found = find_dotenv(usecwd=True)
    return Path(found) if found else None


# deploy.sh writes this into a per-service environment file (deploy/service-env.py):
# the process got exactly the keys of deploy/service-env/<name>.keys from systemd.
# hy2_auth/config.py mirrors the name (it cannot import this module).
SERVICE_ENV_MARKER = "VPNBOT_SERVICE_ENV"


def service_env_name() -> str:
    """The service a per-service environment file was written for, or "" (a full .env)."""
    return os.environ.get(SERVICE_ENV_MARKER, "").strip()


def load_settings(env_path: str | Path | None = None, *, service_env: bool = False) -> Settings:
    """Settings from the environment (and .env).

    ``service_env=True`` is a sidecar under its per-service environment file: .env is
    not read at all (the file is all this process may know) and BOT_TOKEN is not
    required — a sidecar never talks to Telegram, and the file never carries it.
    """
    if not service_env:
        load_dotenv(env_path)
    helper_staging_root = Path(_optional("HELPER_STAGING_ROOT", "/run/vpn-bot"))
    # OFFSITE_BACKUP_SYSTEM_PATHS replaces the shipped default set; _EXTRA_PATHS
    # appends to whichever of the two is in effect, which is where host-specific
    # locations go (a decoy DECOY_ROOT outside /var/www, for one).
    offsite_backup_system_paths = _path_list(
        "OFFSITE_BACKUP_SYSTEM_PATHS", DEFAULT_OFFSITE_SYSTEM_PATHS
    ) + _path_list("OFFSITE_BACKUP_SYSTEM_EXTRA_PATHS")
    # Same replace/append pair for what the walk leaves out — except that a blank
    # OFFSITE_BACKUP_SYSTEM_EXCLUDE keeps the default rather than emptying it.
    offsite_backup_system_exclude = _glob_list(
        "OFFSITE_BACKUP_SYSTEM_EXCLUDE", DEFAULT_OFFSITE_SYSTEM_EXCLUDE
    ) + _glob_list("OFFSITE_BACKUP_SYSTEM_EXCLUDE_EXTRA")
    awg_dns = _optional("AWG_DNS") or _optional("AWG_CLIENT_DNS", "1.1.1.1")
    xray_manage_short_ids = _bool("XRAY_MANAGE_SHORT_IDS", False)
    xray_short_id = _xray_short_id(_optional("XRAY_SHORT_ID"), required=False)
    xray_port = _optional("XRAY_PUBLIC_PORT") or _optional("XRAY_SERVER_PORT")
    socks5_enabled = _bool("SOCKS5_ENABLED", False)
    socks5_login_prefix = _socks5_login_prefix(_optional("SOCKS5_LOGIN_PREFIX", "vpn_socks_"))
    socks5_host = _required("SOCKS5_HOST") if socks5_enabled else _optional("SOCKS5_HOST")
    socks5_port = (
        _int_range("SOCKS5_PORT", None, 1, 65535)
        if socks5_enabled
        else _optional_int_range("SOCKS5_PORT", 1, 65535)
    )
    mtproto_enabled = _bool("MTPROTO_ENABLED", False)
    mtproto_mode = _choice("MTPROTO_MODE", "static", {"static", "managed"})
    mtproto_host = _required("MTPROTO_HOST") if mtproto_enabled else _optional("MTPROTO_HOST")
    mtproto_secret_info = _mtproto_secret(
        _no_control_chars(
            "MTPROTO_SECRET",
            _required("MTPROTO_SECRET") if mtproto_enabled and mtproto_mode == "static" else _optional("MTPROTO_SECRET"),
        )
    )
    mtproto_service_name = _optional("MTPROTO_SERVICE_NAME", "mtproxy")
    mtproto_binary_path = _optional("MTPROTO_BINARY_PATH", "/usr/local/bin/mtproto-proxy")
    mtproto_run_user = _mtproto_run_account(
        "MTPROTO_RUN_USER", _optional("MTPROTO_RUN_USER", MTPROTO_DEFAULT_RUN_ACCOUNT), group=False
    )
    mtproto_run_group = _mtproto_run_account(
        "MTPROTO_RUN_GROUP", _optional("MTPROTO_RUN_GROUP", MTPROTO_DEFAULT_RUN_ACCOUNT), group=True
    )
    mtproto_config_dir = _optional("MTPROTO_CONFIG_DIR", "/etc/mtproxy")
    # The upstream mtproxy files and the bot's managed subtree default under
    # MTPROTO_CONFIG_DIR so relocating it moves them together (each path can still be
    # overridden individually). Defaults are unchanged when MTPROTO_CONFIG_DIR=/etc/mtproxy.
    mtproto_proxy_secret_path = _optional(
        "MTPROTO_PROXY_SECRET_PATH", str(Path(mtproto_config_dir) / "proxy-secret")
    )
    mtproto_proxy_multi_conf_path = _optional(
        "MTPROTO_PROXY_MULTI_CONF_PATH", str(Path(mtproto_config_dir) / "proxy-multi.conf")
    )
    mtproto_managed_dir = _optional("MTPROTO_MANAGED_DIR", str(Path(mtproto_config_dir) / "vpn-bot"))
    mtproto_managed_secrets_path = _optional(
        "MTPROTO_MANAGED_SECRETS_PATH",
        str(Path(mtproto_managed_dir) / "managed-secrets.json"),
    )
    mtproto_managed_env_path = _optional("MTPROTO_MANAGED_ENV_PATH", str(Path(mtproto_managed_dir) / "mtproxy.env"))
    mtproto_managed_wrapper_path = _optional(
        "MTPROTO_MANAGED_WRAPPER_PATH",
        "/opt/vpn-service/scripts/run-mtproxy-managed",
    )
    mtproto_backup_dir = _optional("MTPROTO_BACKUP_DIR", str(Path(mtproto_managed_dir) / "backups"))
    if mtproto_enabled and mtproto_mode == "managed":
        _non_empty("MTPROTO_SERVICE_NAME", mtproto_service_name)
        _non_empty("MTPROTO_BINARY_PATH", mtproto_binary_path)
        _non_empty("MTPROTO_PROXY_SECRET_PATH", mtproto_proxy_secret_path)
        _non_empty("MTPROTO_PROXY_MULTI_CONF_PATH", mtproto_proxy_multi_conf_path)
        _non_empty("MTPROTO_MANAGED_DIR", mtproto_managed_dir)
        _non_empty("MTPROTO_MANAGED_SECRETS_PATH", mtproto_managed_secrets_path)
        _non_empty("MTPROTO_MANAGED_ENV_PATH", mtproto_managed_env_path)
        _non_empty("MTPROTO_MANAGED_WRAPPER_PATH", mtproto_managed_wrapper_path)
        _non_empty("MTPROTO_BACKUP_DIR", mtproto_backup_dir)
    awg_network = _ipv4_network("AWG_NETWORK", _optional("AWG_NETWORK", "10.0.0.0/24"))
    awg_server_address = _ipv4_address_in_network(
        "AWG_SERVER_ADDRESS",
        _optional("AWG_SERVER_ADDRESS", "10.0.0.1"),
        awg_network,
    )
    xray_apply_mode = _choice("XRAY_APPLY_MODE", "api", {"reload", "restart", "api"})
    privilege_helpers_enabled = _bool("PRIVILEGE_HELPERS_ENABLED", False)
    # api mode drives Xray over its own gRPC API as root and is fundamentally
    # incompatible with the non-root privilege-helper model; reject the contradiction
    # here so startup fails clearly instead of only when XrayConfigAdapter is built.
    if xray_apply_mode == "api" and privilege_helpers_enabled:
        raise SettingsError(
            "XRAY_APPLY_MODE=api несовместим с PRIVILEGE_HELPERS_ENABLED=true. "
            "Отключите PRIVILEGE_HELPERS_ENABLED или выберите другой XRAY_APPLY_MODE."
        )
    xray_xhttp_enabled = _bool("XRAY_XHTTP_ENABLED", False)
    xray_inbound_tag = _optional("XRAY_INBOUND_TAG")
    xray_xhttp_inbound_tag = _optional("XRAY_XHTTP_INBOUND_TAG", "vless-xhttp-reality")
    xray_xhttp_path = _no_control_chars("XRAY_XHTTP_PATH", _optional("XRAY_XHTTP_PATH", "/v1/messages/stream"))
    if xray_xhttp_enabled:
        # Catch XHTTP misconfig at startup rather than lazily on the first key
        # issuance (validate_xray_ready). A blank tag, or one colliding with the
        # primary inbound, would otherwise route both transports into one inbound.
        if not xray_xhttp_inbound_tag:
            raise SettingsError("XRAY_XHTTP_ENABLED=true требует непустой XRAY_XHTTP_INBOUND_TAG")
        if xray_xhttp_inbound_tag == xray_inbound_tag:
            raise SettingsError("XRAY_XHTTP_INBOUND_TAG не должен совпадать с XRAY_INBOUND_TAG")
        if not xray_xhttp_path.startswith("/"):
            raise SettingsError("XRAY_XHTTP_PATH должен начинаться с '/'")
    # Per-key REALITY spiderX pool. Empty/unset => spx never emitted (default).
    # Every entry must be a path starting with '/', mirroring the XTLS spiderX
    # convention; reject control chars so a value can't break the generated link.
    xray_spider_x_pool = parse_spider_x_pool(_optional("XRAY_SPIDER_X_POOL"))
    for spider_x_path in xray_spider_x_pool:
        _no_control_chars("XRAY_SPIDER_X_POOL", spider_x_path)
        if not spider_x_path.startswith("/"):
            raise SettingsError("XRAY_SPIDER_X_POOL: каждый путь должен начинаться с '/'")
    anomaly_hysteria2_max_conn = _int_range("ANOMALY_HYSTERIA2_MAX_CONN", 0, 0, 10000)
    # ANOMALY_UNIQUE_NETS defaults to the (deprecated) ANOMALY_MIN_UNIQUE_IPS so
    # an operator's existing threshold tuning carries over unchanged.
    anomaly_min_unique_ips = _int_range("ANOMALY_MIN_UNIQUE_IPS", 3, 1, 1000)
    hysteria2_stats_secret = _no_control_chars("HYSTERIA2_STATS_SECRET", _optional("HYSTERIA2_STATS_SECRET"))
    # The concurrent-connection check reads the Hysteria2 Traffic Stats API, which is
    # inert without its secret; refuse a threshold that could never fire.
    if anomaly_hysteria2_max_conn > 0 and not hysteria2_stats_secret:
        raise SettingsError(
            "ANOMALY_HYSTERIA2_MAX_CONN>0 требует HYSTERIA2_STATS_SECRET "
            "(проверка одновременных подключений Hysteria2 использует Traffic Stats API)"
        )
    server_flag_emoji = _server_flag_emoji("SERVER_FLAG_EMOJI", _optional("SERVER_FLAG_EMOJI", "🇫🇮"))
    # Legacy RELAY_*: only WHICH are set (never parsed — garbage there must not stop
    # the bot); see LEGACY_RELAY_ENV_VARS.
    relay_env_vars = tuple(name for name in LEGACY_RELAY_ENV_VARS if name in os.environ)
    return Settings(
        bot_token="" if service_env else _required("BOT_TOKEN"),
        admin_ids=_admin_ids(_optional("ADMIN_IDS")),
        db_path=Path(_optional("DB_PATH", "/opt/vpn-service/data/vpn.db")),
        sqlite_synchronous=_choice("SQLITE_SYNCHRONOUS", "FULL", {"full", "normal", "extra"}).upper(),
        log_dir=Path(_optional("LOG_DIR", "/opt/vpn-service/logs")),
        bot_lock_path=Path(_optional("BOT_LOCK_PATH", "/run/vpn-bot/vpn-bot.lock")),
        bot_drop_pending_updates=_bool("BOT_DROP_PENDING_UPDATES", False),
        xray_config_path=Path(_optional("XRAY_CONFIG_PATH", "/usr/local/etc/xray/config.json")),
        xray_service_name=_optional("XRAY_SERVICE_NAME", "xray"),
        xray_apply_mode=xray_apply_mode,
        xray_inbound_tag=xray_inbound_tag,
        xray_public_host=_no_control_chars(
            "XRAY_PUBLIC_HOST", _optional("XRAY_PUBLIC_HOST") or _optional("XRAY_SERVER_ADDRESS")
        ),
        xray_public_port=(
            _int_range("XRAY_PUBLIC_PORT" if _optional("XRAY_PUBLIC_PORT") else "XRAY_SERVER_PORT", 443, 1, 65535)
            if xray_port
            else 443
        ),
        # Lands in every VLESS link (pbk=): no control characters, like XRAY_SNI.
        xray_reality_public_key=_no_control_chars(
            "XRAY_REALITY_PUBLIC_KEY", _optional("XRAY_REALITY_PUBLIC_KEY") or _optional("XRAY_PUBLIC_KEY")
        ),
        xray_sni=_no_control_chars("XRAY_SNI", _optional("XRAY_SNI") or _optional("XRAY_SERVER_NAME")),
        xray_flow=_no_control_chars("XRAY_FLOW", _optional("XRAY_FLOW", "xtls-rprx-vision")),
        xray_fingerprint=_choice(
            "XRAY_FINGERPRINT",
            "chrome",
            {"chrome", "firefox", "safari", "ios", "android", "edge", "360", "qq", "random", "randomized", "randomizedalpn", "randomizednoalpn"},
        ),
        xray_network_type=_choice("XRAY_NETWORK_TYPE", "tcp", {"tcp", "raw"}),
        xray_short_id=xray_short_id,
        xray_manage_short_ids=xray_manage_short_ids,
        xray_allow_restart_on_rollback=_bool("XRAY_ALLOW_RESTART_ON_ROLLBACK", False),
        xray_stats_server=_optional("XRAY_STATS_SERVER"),
        xray_xhttp_enabled=xray_xhttp_enabled,
        xray_xhttp_inbound_tag=xray_xhttp_inbound_tag,
        xray_xhttp_port=_int_range("XRAY_XHTTP_PORT", 8443, 1, 65535),
        xray_xhttp_path=xray_xhttp_path,
        xray_xhttp_mode=_choice(
            "XRAY_XHTTP_MODE",
            "stream-one",
            {"auto", "packet-up", "stream-up", "stream-one"},
        ),
        xray_spider_x_pool=xray_spider_x_pool,
        xray_spider_x_rotation_hours=_int_range("XRAY_SPIDER_X_ROTATION_HOURS", 0, 0, 720),
        awg_config_path=Path(_optional("AWG_CONFIG_PATH", "/etc/amnezia/amneziawg/awg0.conf")),
        awg_interface=_optional("AWG_INTERFACE", "awg0"),
        awg_network=awg_network,
        awg_server_address=awg_server_address,
        awg_endpoint_host=_no_control_chars("AWG_ENDPOINT_HOST", _optional("AWG_ENDPOINT_HOST")),
        awg_endpoint_port=_int_range("AWG_ENDPOINT_PORT", 0, 0, 65535),
        # Written into every AWG client config ("PublicKey = …"): a newline here
        # (python-dotenv expands \n inside double quotes) would add lines to it.
        awg_server_public_key=_no_control_chars("AWG_SERVER_PUBLIC_KEY", _optional("AWG_SERVER_PUBLIC_KEY")),
        awg_client_dns=_no_control_chars("AWG_DNS", awg_dns),
        awg_mtu=_optional_int_range("AWG_MTU", AWG_MTU_MIN, AWG_MTU_MAX),
        awg_allowed_ips=_no_control_chars("AWG_ALLOWED_IPS", _optional("AWG_ALLOWED_IPS", "0.0.0.0/0, ::/0")),
        awg_persistent_keepalive=_int_range("AWG_PERSISTENT_KEEPALIVE", 25, 0, 86400),
        awg_use_preshared_key=_bool("AWG_USE_PRESHARED_KEY", True),
        awg_stats_interval=_int_range("AWG_STATS_INTERVAL", 60, 0, 3600),
        xray_stats_interval=_int_range("XRAY_STATS_INTERVAL", 60, 0, 3600),
        default_proxy_type=_optional("DEFAULT_PROXY_TYPE"),
        default_proxy_host=_optional("DEFAULT_PROXY_HOST"),
        default_proxy_port=_optional_int_range("DEFAULT_PROXY_PORT", 1, 65535),
        default_proxy_login=_optional("DEFAULT_PROXY_LOGIN"),
        default_proxy_password=_optional("DEFAULT_PROXY_PASSWORD"),
        default_proxy_note=_optional("DEFAULT_PROXY_NOTE"),
        audit_retention_days=_int_range("AUDIT_RETENTION_DAYS", 180, 0, 3650),
        config_backup_keep_last=_int_range("CONFIG_BACKUP_KEEP_LAST", 20, 1, 500),
        xray_config_backup_keep=_int_range("XRAY_CONFIG_BACKUP_KEEP", 10, 1, 500),
        socks5_enabled=socks5_enabled,
        socks5_host=_no_control_chars("SOCKS5_HOST", socks5_host),
        socks5_port=socks5_port,
        socks5_login_prefix=socks5_login_prefix,
        socks5_system_user_shell=_optional("SOCKS5_SYSTEM_USER_SHELL", "/usr/sbin/nologin"),
        socks5_service_name=_optional("SOCKS5_SERVICE_NAME", "danted"),
        socks5_public_name=_optional("SOCKS5_PUBLIC_NAME", "SOCKS5 Proxy"),
        socks5_note=_optional("SOCKS5_NOTE", "SOCKS5 Dante proxy on server"),
        mtproto_enabled=mtproto_enabled,
        mtproto_mode=mtproto_mode,
        mtproto_host=_no_control_chars("MTPROTO_HOST", mtproto_host),
        mtproto_port=_int_range("MTPROTO_PORT", 8443, 1, 65535),
        mtproto_secret=mtproto_secret_info.value,
        mtproto_secret_class=mtproto_secret_info.kind,
        mtproto_public_name=_optional("MTPROTO_PUBLIC_NAME", "Telegram MTProto Proxy"),
        mtproto_note=_optional("MTPROTO_NOTE", "MTProto proxy for Telegram"),
        mtproto_stats_url=_optional("MTPROTO_STATS_URL"),
        mtproto_service_name=mtproto_service_name,
        mtproto_binary_path=Path(mtproto_binary_path),
        mtproto_run_user=mtproto_run_user,
        mtproto_run_group=mtproto_run_group,
        mtproto_config_dir=Path(_non_empty("MTPROTO_CONFIG_DIR", mtproto_config_dir))
        if mtproto_enabled and mtproto_mode == "managed"
        else Path(mtproto_config_dir),
        mtproto_proxy_secret_path=Path(mtproto_proxy_secret_path),
        mtproto_proxy_multi_conf_path=Path(mtproto_proxy_multi_conf_path),
        mtproto_managed_dir=Path(mtproto_managed_dir),
        mtproto_managed_secrets_path=Path(mtproto_managed_secrets_path),
        mtproto_managed_env_path=Path(mtproto_managed_env_path),
        mtproto_managed_wrapper_path=Path(mtproto_managed_wrapper_path),
        mtproto_backup_dir=Path(mtproto_backup_dir),
        mtproto_internal_stats_port=_optional_int_range("MTPROTO_INTERNAL_STATS_PORT", 1, 65535) or 8888,
        mtproto_workers=_int_range("MTPROTO_WORKERS", 1, 1, 1024),
        mtproto_apply_timeout_seconds=_int_range("MTPROTO_APPLY_TIMEOUT_SECONDS", 10, 1, 3600),
        mtproto_rollback_on_apply_failure=_bool("MTPROTO_ROLLBACK_ON_APPLY_FAILURE", True),
        mtproto_keep_last_backups=_int_range("MTPROTO_KEEP_LAST_BACKUPS", 10, 0, 1000),
        health_port=_optional_int_range("HEALTH_PORT", 1, 65535),
        health_host=_optional("HEALTH_HOST", "127.0.0.1") or "127.0.0.1",
        key_expiry_check_interval=_int_range("KEY_EXPIRY_CHECK_INTERVAL", 1800, 0, 86400),
        key_expiry_notify_days=_int_list_positive("KEY_EXPIRY_NOTIFY_DAYS", (), KEY_EXPIRY_NOTIFY_DAYS_MAX),
        key_max_trial_days=_int_range("KEY_MAX_TRIAL_DAYS", 365, 1, 3650),
        privilege_helpers_enabled=privilege_helpers_enabled,
        helper_staging_root=helper_staging_root,
        offsite_backup_encryption_key=_fernet_key("OFFSITE_BACKUP_ENCRYPTION_KEY"),
        offsite_backup_interval=_int_range("OFFSITE_BACKUP_INTERVAL", 604800, 0, 365 * 24 * 3600),
        offsite_backup_include_configs=_bool("OFFSITE_BACKUP_INCLUDE_CONFIGS", True),
        offsite_backup_env_path=_offsite_env_path(env_path),
        offsite_backup_include_system=_bool("OFFSITE_BACKUP_INCLUDE_SYSTEM", True),
        offsite_backup_system_paths=offsite_backup_system_paths,
        offsite_backup_system_exclude=offsite_backup_system_exclude,
        offsite_backup_include_full=_bool("OFFSITE_BACKUP_INCLUDE_FULL", True),
        anomaly_check_interval=_int_range("ANOMALY_CHECK_INTERVAL", 300, 0, 86400),
        anomaly_window_seconds=_int_range("ANOMALY_WINDOW_SECONDS", 3600, 60, 86400),
        anomaly_min_unique_ips=anomaly_min_unique_ips,
        anomaly_unique_nets=_int_range("ANOMALY_UNIQUE_NETS", anomaly_min_unique_ips, 1, 1000),
        ip2asn_db_path=_ip2asn_db_path(),
        anomaly_auto_revoke=_bool("ANOMALY_AUTO_REVOKE", False),
        anomaly_cooldown_seconds=_int_range("ANOMALY_COOLDOWN_SECONDS", 7200, 0, 86400),
        anomaly_concurrent_window_seconds=_int_range("ANOMALY_CONCURRENT_WINDOW_SECONDS", 600, 0, 86400),
        anomaly_hysteria2_max_conn=anomaly_hysteria2_max_conn,
        scheduled_announcements_interval=_int_range("SCHEDULED_ANNOUNCEMENTS_INTERVAL", 60, 0, 86400),
        xray_access_log_path=_optional("XRAY_ACCESS_LOG_PATH"),
        socks5_user_helper_path=Path(_optional("SOCKS5_USER_HELPER_PATH", "/usr/local/sbin/vpn-bot-socks5-user")),
        xray_apply_helper_path=Path(_optional("XRAY_APPLY_HELPER_PATH", "/usr/local/sbin/vpn-bot-xray-apply")),
        awg_apply_helper_path=Path(_optional("AWG_APPLY_HELPER_PATH", "/usr/local/sbin/vpn-bot-awg-apply")),
        mtproto_apply_helper_path=Path(_optional("MTPROTO_APPLY_HELPER_PATH", "/usr/local/sbin/vpn-bot-mtproxy-apply")),
        protocol_uninstall_helper_path=_optional_path("PROTOCOL_UNINSTALL_HELPER_PATH"),
        protocol_uninstall_marker_dir=PROTOCOL_UNINSTALL_MARKER_DIR,
        xray_helper_staging_dir=Path(_optional("XRAY_HELPER_STAGING_DIR", str(helper_staging_root / "xray"))),
        awg_helper_staging_dir=Path(_optional("AWG_HELPER_STAGING_DIR", str(helper_staging_root / "awg"))),
        mtproto_helper_staging_dir=Path(_optional("MTPROTO_HELPER_STAGING_DIR", str(helper_staging_root / "mtproxy"))),
        warp_config_path=Path(_optional("WARP_CONFIG_PATH", "/etc/amnezia/out-warp.conf")),
        warp_interface=_optional("WARP_INTERFACE", "out-warp"),
        warp_ping_target=_optional("WARP_PING_TARGET", "162.159.140.245"),
        warp_install_helper_path=Path(_optional("WARP_INSTALL_HELPER_PATH", "/usr/local/sbin/vpn-bot-warp-install")),
        warp_iface_helper_path=Path(_optional("WARP_IFACE_HELPER_PATH", "/usr/local/sbin/vpn-bot-warp-iface")),
        warp_routes_helper_path=Path(_optional("WARP_ROUTES_HELPER_PATH", "/usr/local/sbin/vpn-bot-warp-routes")),
        warp_status_helper_path=Path(_optional("WARP_STATUS_HELPER_PATH", "/usr/local/sbin/vpn-bot-warp-status")),
        warp_helper_staging_dir=Path(_optional("WARP_HELPER_STAGING_DIR", str(helper_staging_root / "warp"))),
        warp_monitor_observer_mode=_bool("WARP_MONITOR_OBSERVER_MODE", True),
        warp_monitor_fail_window_seconds=_int_range("WARP_MONITOR_FAIL_WINDOW_SECONDS", 60, 1, 3600),
        warp_monitor_recover_window_seconds=_int_range("WARP_MONITOR_RECOVER_WINDOW_SECONDS", 60, 1, 3600),
        warp_monitor_interval_seconds=_int_range("WARP_MONITOR_INTERVAL_SECONDS", 10, 1, 3600),
        warp_monitor_fast_interval_seconds=_int_range("WARP_MONITOR_FAST_INTERVAL_SECONDS", 3, 1, 3600),
        warp_split_list_path=Path(
            _optional("WARP_SPLIT_LIST_PATH", "/etc/vpn-bot/warp-split.list")
        ),
        warp_split_apply_helper_path=Path(
            _optional("WARP_SPLIT_APPLY_HELPER_PATH", "/usr/local/sbin/vpn-bot-warp-split-apply")
        ),
        warp_split_state_helper_path=Path(
            _optional("WARP_SPLIT_STATE_HELPER_PATH", "/usr/local/sbin/vpn-bot-warp-split-state")
        ),
        warp_split_disabled_marker_path=Path(
            _optional("WARP_SPLIT_DISABLED_MARKER_PATH", "/etc/vpn-bot/warp-split.disabled")
        ),
        # 0 = scheduler off, same convention as every other interval here.
        warp_split_feeds_interval_sec=_int_range("WARP_SPLIT_FEEDS_INTERVAL_SEC", 0, 0, 604800),
        warp_split_feed_timeout_sec=_int_range("WARP_SPLIT_FEED_TIMEOUT_SEC", 20, 5, 300),
        warp_split_feed_max_bytes=_int_range("WARP_SPLIT_FEED_MAX_BYTES", 2_000_000, 10_000, 50_000_000),
        warp_split_feed_cache_dir=Path(
            _optional("WARP_SPLIT_FEED_CACHE_DIR", "/var/lib/vpn-bot/warp-feeds")
        ),
        warp_split_feeds_mode=_choice(
            "WARP_SPLIT_FEEDS_MODE", "review", {"off", "review", "auto"}
        ),
        warp_split_max_shrink_pct=_int_range("WARP_SPLIT_MAX_SHRINK_PCT", 20, 1, 100),
        # Growth is measured against the applied baseline and can legitimately
        # exceed 100% (enabling a second feed doubles the list), so the ceiling is
        # high enough to express "effectively unlimited" without special-casing 0.
        warp_split_max_growth_pct=_int_range("WARP_SPLIT_MAX_GROWTH_PCT", 50, 1, 100_000),
        warp_split_confirm_streak=_int_range("WARP_SPLIT_CONFIRM_STREAK", 2, 1, 10),
        warp_split_feed_stale_after_sec=_int_range(
            "WARP_SPLIT_FEED_STALE_AFTER_SEC", 259_200, 3600, 2_592_000
        ),
        warp_split_alert_cooldown_sec=_int_range(
            "WARP_SPLIT_ALERT_COOLDOWN_SEC", 3600, 0, 86_400
        ),
        warp_split_feed_fail_streak=_int_range("WARP_SPLIT_FEED_FAIL_STREAK", 3, 1, 100),
        warp_split_max_prefixes=_int_range("WARP_SPLIT_MAX_PREFIXES", 1500, 1, 100_000),
        warp_split_min_prefixlen=_int_range("WARP_SPLIT_MIN_PREFIXLEN", 8, 0, 32),
        warp_proxy_egress_enabled=_bool("WARP_PROXY_EGRESS_ENABLED", _bool("WARP_PROXY_EGRESS", False)),
        bot_language=_choice("BOT_LANGUAGE", "ru", {"ru", "en"}),
        hysteria2_enabled=_bool("HYSTERIA2_ENABLED", False),
        hysteria2_host=_no_control_chars("HYSTERIA2_HOST", _optional("HYSTERIA2_HOST")),
        hysteria2_port=_int_range("HYSTERIA2_PORT", 443, 1, 65535),
        hysteria2_sni=_no_control_chars("HYSTERIA2_SNI", _optional("HYSTERIA2_SNI")),
        hysteria2_obfs_password=_hysteria2_obfs_password_deprecated(),
        hysteria2_insecure=_bool("HYSTERIA2_INSECURE", False),
        hysteria2_auth_listen=_loopback_host_port(
            "HYSTERIA2_AUTH_LISTEN", _optional("HYSTERIA2_AUTH_LISTEN", "127.0.0.1:8444")
        ),
        hysteria2_stats_listen=_loopback_host_port(
            "HYSTERIA2_STATS_LISTEN", _optional("HYSTERIA2_STATS_LISTEN", "127.0.0.1:9999")
        ),
        hysteria2_stats_secret=hysteria2_stats_secret,
        hysteria2_stats_interval=_int_range("HYSTERIA2_STATS_INTERVAL", 60, 0, 3600),
        hysteria2_service_name=_optional("HYSTERIA2_SERVICE_NAME", "hysteria-server"),
        hysteria2_auth_service_name=_optional("HYSTERIA2_AUTH_SERVICE_NAME", "vpnbot-hy2-auth"),
        hysteria2_config_path=Path(_optional("HYSTERIA2_CONFIG_PATH", "/etc/hysteria/config.yaml")),
        hysteria2_health_interval=_int_range("HYSTERIA2_HEALTH_INTERVAL", 60, 0, 3600),
        subscription_enabled=_bool("SUBSCRIPTION_ENABLED", False),
        subscription_bind_host=_loopback_host(
            "SUBSCRIPTION_BIND_HOST", _optional("SUBSCRIPTION_BIND_HOST", "127.0.0.1") or "127.0.0.1"
        ),
        subscription_bind_port=_int_range("SUBSCRIPTION_BIND_PORT", 8445, 1, 65535),
        subscription_public_port=_int_range("SUBSCRIPTION_PUBLIC_PORT", 0, 0, 65535),
        subscription_tls_cert=_optional_path("SUBSCRIPTION_TLS_CERT"),
        subscription_tls_key=_optional_path("SUBSCRIPTION_TLS_KEY"),
        subscription_update_interval_hours=_int_range("SUBSCRIPTION_UPDATE_INTERVAL_HOURS", 12, 1, 168),
        subscription_rate_limit_seconds=_int_range("SUBSCRIPTION_RATE_LIMIT_SECONDS", 5, 0, 3600),
        subscription_rate_limit_burst=_int_range("SUBSCRIPTION_RATE_LIMIT_BURST", 5, 1, 100),
        subscription_hub_miss_per_minute=_int_range("SUBSCRIPTION_HUB_MISS_PER_MINUTE", 60, 0, 6000),
        subscription_lock_path=Path(
            _optional("SUBSCRIPTION_LOCK_PATH", "/run/vpn-bot-subscription/subscription.lock")
        ),
        relay_env_vars=relay_env_vars,
        relay_health_interval=_int_range("RELAY_HEALTH_INTERVAL", 300, 0, 86400),
        host_check_interval=_int_range("HOST_CHECK_INTERVAL", 300, 0, 86400),
        ip_drift_check_interval=_ip_drift_check_interval(),
        ssh_port=_int_range("SSH_PORT", 54321, 1, 65535),
        server_flag_emoji=server_flag_emoji,
        telegram_api_base=_telegram_api_base("TELEGRAM_API_BASE", _optional("TELEGRAM_API_BASE")),
        cloudflare_api_base=_telegram_api_base("CLOUDFLARE_API_BASE", _optional("CLOUDFLARE_API_BASE")),
    )
