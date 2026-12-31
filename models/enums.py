
from enum import StrEnum


class UserRole(StrEnum):
    SUPERADMIN = "SUPERADMIN"
    MODERATOR = "MODERATOR"
    APPROVED_USER = "APPROVED_USER"
    PENDING_USER = "PENDING_USER"
    BLOCKED_USER = "BLOCKED_USER"


def parse_user_role(value: str | UserRole) -> UserRole:
    if isinstance(value, UserRole):
        return value
    try:
        return UserRole(value)
    except ValueError:
        raise


class AccessRequestStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class VpnKeyType(StrEnum):
    XRAY = "xray"
    AWG = "awg"
    HYSTERIA2 = "hysteria2"


class VpnKeyStatus(StrEnum):
    PENDING_APPLY = "pending_apply"
    ACTIVE = "active"
    # Closed for a while and to come back as the same key (docs/access-limits.md).
    SUSPENDED = "suspended"
    APPLY_FAILED = "apply_failed"
    PENDING_REVOKE = "pending_revoke"
    REVOKED = "revoked"
    PENDING_DELETE = "pending_delete"
    DELETE_FAILED = "delete_failed"
    DELETED = "deleted"
    FAILED = "failed"


class SuspendReason(StrEnum):
    """Why an access is ``suspended``, in the order services/access_state.verdict asks."""

    USER_PAUSED = "user_paused"
    QUOTA = "quota"
    BUNDLE_PAUSED = "bundle_paused"
    KEY_PAUSED = "key_paused"
    EXPIRED = "expired"


class QuotaPeriod(StrEnum):
    """When the count of a traffic quota starts anew, in the bot's time zone (services/quota_period.py)."""

    NEVER = "never"
    DAY = "day"
    WEEK = "week"
    MONTH = "month"
    DAYS30 = "days30"


# A key that works, or may work again as it is: its suspension ends (docs/access-limits.md).
ISSUED_KEY_STATUSES = frozenset({VpnKeyStatus.ACTIVE, VpnKeyStatus.SUSPENDED})


class KeyBundleStatus(StrEnum):
    """Lifecycle status of an all-in-one subscription bundle.

    Shares the exact string vocabulary of :class:`VpnKeyStatus` (so a bundle and
    its child keys speak the same status language), restricted to the states a
    bundle can occupy. A bundle has no backend of its own to apply, so the
    apply-side states (``pending_apply`` / ``apply_failed`` / ``failed``) are
    intentionally absent. A paused bundle is ``active`` as well: its pause is
    ``paused_at``, and only its keys are ``suspended``.
    """

    ACTIVE = "active"
    PENDING_REVOKE = "pending_revoke"
    REVOKED = "revoked"
    PENDING_DELETE = "pending_delete"
    DELETE_FAILED = "delete_failed"
    DELETED = "deleted"


class KeyBundleKind(StrEnum):
    """Which composition an all-in-one bundle provisions.

    ``basic`` carries VLESS TCP and Hysteria2 only — the two members a plain
    user needs, named like standalone keys (no preference marks). ``extended`` is
    the full set (VLESS TCP, the three XHTTP profiles, Hysteria2) with the
    preference-mark naming. Every bundle created before the kind existed is
    ``extended``, which is exactly what it was.
    """

    BASIC = "basic"
    EXTENDED = "extended"


class ProxyAccessType(StrEnum):
    SOCKS5 = "socks5"
    MTPROTO = "mtproto"


class ProxyAccessStatus(StrEnum):
    PENDING_APPLY = "pending_apply"
    ACTIVE = "active"
    # As in VpnKeyStatus; only SOCKS5 has it (an MTProto secret cannot be closed for one person).
    SUSPENDED = "suspended"
    APPLY_FAILED = "apply_failed"
    PENDING_REVOKE = "pending_revoke"
    REVOKED = "revoked"
    REVOKE_FAILED = "revoke_failed"
    INACTIVE = "inactive"
    PENDING_DELETE = "pending_delete"
    DELETE_FAILED = "delete_failed"
    DELETED = "deleted"


class ProxyStatus(StrEnum):
    ACTIVE = "active"
    DISABLED = "disabled"


class AuditEntityType(StrEnum):
    USER = "user"
    ACCESS_REQUEST = "access_request"
    VPN_KEY = "vpn_key"
    KEY_BUNDLE = "key_bundle"
    RELAY = "relay"
    PROXY = "proxy"
    SYSTEM = "system"
    # The setup wizard's runs (entity_id = wizard_runs.id) and the TOTP second
    # factor (entity_id = the superadmin's Telegram id).
    WIZARD = "wizard"
    SECURITY = "security"
    # The bot's Cloudflare token and the DNS records it owns (services/dns.py;
    # entity_id unused — the record's name is in the details).
    DNS = "dns"
