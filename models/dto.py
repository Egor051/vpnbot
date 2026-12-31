
import ipaddress
import json
from collections.abc import Iterable
from dataclasses import dataclass, field, fields

from models.enums import (
    AccessRequestStatus,
    KeyBundleKind,
    KeyBundleStatus,
    ProxyAccessStatus,
    ProxyAccessType,
    ProxyStatus,
    QuotaPeriod,
    UserRole,
    VpnKeyStatus,
    VpnKeyType,
)


def _redacted_repr(obj: object, redacted: frozenset[str]) -> str:
    """Build a dataclass-style repr with the named fields masked.

    Defence-in-depth so secret-bearing fields (e.g. AWG private_key/preshared_key
    inside ``payload``, or a proxy ``password``) can never leak through logs,
    tracebacks, or f-strings that interpolate the whole DTO.
    """
    parts = [
        f"{f.name}=" + ("'<redacted>'" if f.name in redacted else repr(getattr(obj, f.name)))
        for f in fields(obj)  # type: ignore[arg-type]
    ]
    return f"{type(obj).__name__}({', '.join(parts)})"


@dataclass(frozen=True, slots=True)
class TelegramUserProfile:
    telegram_user_id: int
    username: str | None
    first_name: str | None


@dataclass(frozen=True, slots=True)
class User:
    telegram_user_id: int
    username: str | None
    first_name: str | None
    role: UserRole
    created_at: str
    updated_at: str
    blocked_at: str | None
    note: str | None = None
    # Per-user language override; None follows the global BOT_LANGUAGE default.
    language: str | None = None
    # Opt-out toggle for "key expires in N days" reminders.
    expiry_notifications_enabled: bool = True


# Roles that may be targeted by a segmented announcement. BLOCKED_USER is always
# excluded (blocked users never receive announcements); an empty role filter means
# "every role in this tuple".
TARGETABLE_ROLES: tuple[str, ...] = (
    UserRole.SUPERADMIN.value,
    UserRole.MODERATOR.value,
    UserRole.APPROVED_USER.value,
    UserRole.PENDING_USER.value,
)
# Protocols available for segmentation: VPN key types plus proxy access types.
SEGMENT_PROTOCOLS: tuple[str, ...] = (
    VpnKeyType.XRAY.value,
    VpnKeyType.AWG.value,
    VpnKeyType.HYSTERIA2.value,
    ProxyAccessType.SOCKS5.value,
    ProxyAccessType.MTPROTO.value,
)
# VLESS (xray) transports; only meaningful when xray is among the chosen protocols.
SEGMENT_TRANSPORTS: tuple[str, ...] = ("tcp", "http")


@dataclass(frozen=True, slots=True)
class RecipientFilter:
    """Audience selector for a segmented announcement.

    An empty tuple in any dimension means "no constraint on this dimension":
    empty ``roles`` targets every role in :data:`TARGETABLE_ROLES`, empty
    ``protocols`` places no protocol requirement, and empty ``transports`` places
    no transport requirement. ``transports`` only narrows the xray subset and is
    forced empty when xray is not among ``protocols``.
    """

    roles: tuple[str, ...] = ()
    protocols: tuple[str, ...] = ()
    transports: tuple[str, ...] = ()

    @staticmethod
    def _clean(values: Iterable[str], allowed: tuple[str, ...]) -> tuple[str, ...]:
        chosen = {value for value in values if value in allowed}
        return tuple(value for value in allowed if value in chosen)

    @classmethod
    def create(
        cls,
        *,
        roles: Iterable[str] = (),
        protocols: Iterable[str] = (),
        transports: Iterable[str] = (),
    ) -> "RecipientFilter":
        """Build a normalized filter, dropping unknown values and ordering canonically."""
        roles_t = cls._clean(roles, TARGETABLE_ROLES)
        protocols_t = cls._clean(protocols, SEGMENT_PROTOCOLS)
        transports_t = cls._clean(transports, SEGMENT_TRANSPORTS)
        if VpnKeyType.XRAY.value not in protocols_t:
            transports_t = ()
        return cls(roles=roles_t, protocols=protocols_t, transports=transports_t)

    def is_unfiltered(self) -> bool:
        """Return whether the filter constrains nothing (all targetable roles)."""
        return not self.roles and not self.protocols and not self.transports

    def to_json(self) -> str:
        """Serialize the filter to a compact JSON string for storage."""
        return json.dumps(
            {"roles": list(self.roles), "protocols": list(self.protocols), "transports": list(self.transports)},
            separators=(",", ":"),
        )

    @classmethod
    def from_json(cls, raw: str | None) -> "RecipientFilter | None":
        """Parse a stored filter, returning None for empty/invalid input."""
        if not raw:
            return None
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            return None
        if not isinstance(data, dict):
            return None
        return cls.create(
            roles=tuple(data.get("roles") or ()),
            protocols=tuple(data.get("protocols") or ()),
            transports=tuple(data.get("transports") or ()),
        )


@dataclass(frozen=True, slots=True)
class AccessRequest:
    id: int
    telegram_user_id: int
    username: str | None
    status: AccessRequestStatus
    requested_at: str
    decided_by: int | None
    decided_at: str | None
    decision_note: str | None


@dataclass(frozen=True, slots=True)
class AccessRequestResult:
    user: User
    request: AccessRequest | None
    created: bool
    # Seconds until a new request may be filed, while the last one was rejected
    # less than ACCESS_REQUEST_COOLDOWN ago (Z02-022); None otherwise.
    retry_after_seconds: int | None = None


@dataclass(frozen=True, slots=True)
class VpnKey:
    id: int
    owner_user_id: int
    username: str | None
    key_type: VpnKeyType
    status: VpnKeyStatus
    note: str | None
    uuid: str | None
    email_label: str | None
    public_key: str | None
    client_ip: str | None
    payload: dict[str, object]
    public_payload: dict[str, object]
    created_at: str
    updated_at: str
    revoked_at: str | None
    deleted_at: str | None
    created_by: int
    revoked_by: int | None
    deleted_by: int | None
    expires_at: str | None = None
    # VLESS transport selector: "tcp" (vless-in, flow=xtls-rprx-vision) or "http"
    # (vless-xhttp-reality, no flow). Always "tcp" for AWG keys and legacy rows.
    transport: str = "tcp"
    # XHTTP client transport profile: "base" | "multi" | "antisib". Meaningful only
    # for http keys; always "base" for tcp/AWG keys and legacy rows. Immutable per
    # key (changing it means creating a new key) and encoded in the email label.
    xhttp_profile: str = "base"
    # Per-key REALITY spiderX (spx) value emitted into the VLESS client link. None
    # (the default, and every pre-v31 / non-xray row) means spx is not emitted.
    # Purely client-side: never written to the server inbound.
    spider_x: str | None = None
    # Relay the key's client link points at: None = direct key (the default and
    # every pre-v37 row), otherwise ``relays.name`` of that relay. Changes only the
    # host in the link and the display name; the key uses the same inbounds and
    # email-label prefix as a direct key.
    relay: str | None = None
    # The {rand} of the key's display name (services/key_templates.py): drawn once when
    # the key is created and stored (v49), so a name never changes between two fetches.
    # "" only on a row read before v49.
    name_rand: str = ""
    # The code of the admin's own key type the key was issued with (services/key_types.py);
    # None: a factory one. Its settings are the link's only and are never copied here.
    own_type: str | None = None
    # The reversible stop (docs/access-limits.md): why the key is suspended (models.enums.SuspendReason;
    # as stored, a newer version may know more reasons), when its backend confirmed that it is closed
    # (None on a suspended key: not yet), and the pause of this very key.
    suspend_reason: str | None = None
    suspended_at: str | None = None
    paused_at: str | None = None
    paused_until: str | None = None

    def __repr__(self) -> str:
        # payload carries AWG private_key/preshared_key; uuid IS the VLESS credential;
        # public_payload holds the client link, which embeds the uuid / the Hysteria2
        # secret — none of them may surface in a repr.
        return _redacted_repr(self, frozenset({"payload", "public_payload", "uuid"}))


# What a server's policy says about single keys: who may issue one (the first two are the
# templates' visibilities, services/key_templates.VISIBILITIES).
SINGLES_ALL = "approved"
SINGLES_ADMINS = "admins"
SINGLES_NOBODY = "nobody"
SERVER_SINGLES: tuple[str, ...] = (SINGLES_ALL, SINGLES_ADMINS, SINGLES_NOBODY)
# …about subscriptions: 'on' — they get its keys and serve them; 'kept' — no new ones, the
# keys they already have are served (only the migration of v52 writes it: a relay that was
# not «в подписках» while some still had its keys); 'off' — nothing of it is served.
SUBS_ON = "on"
SUBS_KEPT = "kept"
SUBS_OFF = "off"
SERVER_SUBS: tuple[str, ...] = (SUBS_ON, SUBS_KEPT, SUBS_OFF)
# …about a closed server: what its closing covers ('' — it is open).
CLOSED_ALL = "all"
CLOSED_SUBS = "subs"
CLOSED_SINGLES = "singles"
SERVER_CLOSED: tuple[str, ...] = (CLOSED_ALL, CLOSED_SUBS, CLOSED_SINGLES)
SERVER_PROTOCOLS: tuple[str, ...] = ("vless", "xhttp", "hysteria2")


@dataclass(frozen=True, slots=True)
class ServerPolicy:
    """What the bot hands out through one server — the main one or a relay
    (``server_policies``, docs/servers.md). The one place this is decided: creating keys
    and subscriptions, the templates, the synchronisation and the subscription endpoint
    all ask it. Nothing here touches a key: every switch is undone by switching it back."""

    subs: str = SUBS_ON
    # Templates whose subscriptions have its keys but do not serve them.
    hidden: frozenset[int] = frozenset()
    singles: str = SINGLES_ALL
    # Of SERVER_PROTOCOLS: not issued and not served through this server.
    protocols_off: frozenset[str] = frozenset()
    closed: str = ""
    closed_at: str | None = None
    # When the owners of the single keys revoked by the closing were told, if they were.
    notified_at: str | None = None

    @property
    def closed_for_subs(self) -> bool:
        return self.closed in (CLOSED_ALL, CLOSED_SUBS)

    @property
    def closed_for_singles(self) -> bool:
        return self.closed in (CLOSED_ALL, CLOSED_SINGLES)

    @property
    def in_subscriptions(self) -> bool:
        """Subscriptions get keys through it."""
        return self.subs == SUBS_ON and not self.closed_for_subs

    @property
    def singles_for(self) -> str:
        """Who may issue a single key through it now (:data:`SERVER_SINGLES`)."""
        return SINGLES_NOBODY if self.closed_for_singles else self.singles

    def issues(self, protocol: str) -> bool:
        return protocol not in self.protocols_off

    def serves_any(self, template_id: int | None) -> bool:
        """…its keys of some protocol."""
        return any(self.serves(protocol, template_id) for protocol in SERVER_PROTOCOLS)

    def serves(self, protocol: str, template_id: int | None) -> bool:
        """A subscription of *template_id* serves its keys of *protocol*."""
        return (
            self.subs != SUBS_OFF and not self.closed_for_subs and template_id not in self.hidden and self.issues(protocol)
        )


@dataclass(frozen=True, slots=True)
class Relay:
    """One L4 relay, as stored in the ``relays`` table (admin panel → «🛰 Relay»).

    ``name`` is the value keys carry in ``vpn_keys.relay`` and never changes once
    the row exists; everything else is editable and takes effect on the very next
    rendered link, because links are built from this row on the fly.
    """

    id: int
    # Immutable slug (^[a-z0-9][a-z0-9-]{0,31}$) — the join key with vpn_keys.relay.
    name: str
    # The relay's marker in a key's display name: <label>_<relay label><flag>
    # (free text, emoji allowed — config.validators.relay_label).
    label: str
    # Public DNS name or IPv4 the relay's links point at.
    host: str
    # Egress addresses/networks of the relay as the main server sees them —
    # excluded from anomaly-detection IP accounting. Never empty.
    source_ips: tuple[ipaddress.IPv4Network, ...]
    # Off: links of its keys are refused (RelayUnavailable), it is not offered in
    # the create wizard and new bundles get no members through it.
    enabled: bool
    note: str | None
    created_at: str
    updated_at: str
    created_by: int | None
    updated_by: int | None
    # How the relay is managed: its agent (vpn-relay-agent) when the bot manages
    # it over SSH, None for a relay set up by hand. A property of the relay, not a
    # separate entity — the agent columns of the same ``relays`` row.
    agent: "RelayAgent | None" = None
    # What is handed out through it («🖥 Серверы»). A new relay starts out of subscriptions.
    policy: ServerPolicy = ServerPolicy()
    # The bot always reaches this relay's agent through an external relay («через hub» — the
    # jump host; while the DNS names point at a spare, every relay that is not external does).
    via_hub: bool = False
    # Where it stands, the one thing said about it: 'internal' (in Russia: clients connect to
    # it, it chooses its own upstream) or 'external' (abroad: goes straight to main, a spare
    # way in for everybody else); None — the admin has not said yet (docs/failover.md).
    location: str | None = None

    @property
    def in_subscriptions(self) -> bool:
        """Subscriptions get keys through it (while it is enabled)."""
        return self.policy.in_subscriptions

    @property
    def managed(self) -> bool:
        """The bot manages this relay through its agent."""
        return self.agent is not None

    @property
    def internal(self) -> bool:
        return self.location == RELAY_INTERNAL

    @property
    def external(self) -> bool:
        return self.location == RELAY_EXTERNAL


# Set in the agent's status once `uninstall` ran on the relay (services.relays): the
# bot's key is gone there, and an interrupted delete/detach resumes without a second
# uninstall. A status written later never drops it (RelayRepository.record_agent_status).
AGENT_UNINSTALLED_KEY = "uninstalled_at"
RELAY_INTERNAL = "internal"
RELAY_EXTERNAL = "external"
RELAY_LOCATIONS = frozenset({RELAY_INTERNAL, RELAY_EXTERNAL})


@dataclass(frozen=True, slots=True)
class RelayName:
    """A DNS name the bot points at an internal relay (table ``relay_names``)."""

    id: int
    name: str
    kind: str  # 'proxy' | 'host'
    home_relay_id: int | None
    relay_id: int | None
    ipv4: str | None
    applied_at: str | None
    last_error: str | None

    @property
    def moved(self) -> bool:
        """It points at another relay than its own (which died)."""
        return self.home_relay_id is not None and self.relay_id != self.home_relay_id


@dataclass(frozen=True, slots=True)
class RelayAgent:
    """How the bot manages a relay over SSH — the agent columns of its ``relays`` row.

    Set when an agent was connected (a new relay added through the pairing, or an
    existing one the agent was attached to); a relay set up by hand has none.
    ``ssh_host`` is the address the bot manages the relay through and is NOT the
    host its links point at (``Relay.host``).
    """

    # Where the agent answers: root@ssh_host:ssh_port, the bot's key only.
    ssh_host: str
    ssh_port: int
    # The relay's host key pinned at the first contact: "<type> <base64>".
    host_key: str
    # What the relay forwards: the main server's DNS name and the ports.
    target_host: str
    tcp_ports: tuple[int, ...]
    udp_ports: tuple[int, ...]
    agent_version: str
    paired_at: str
    # The last `status` answer (JSON object) and when it came. Not hashed: a dict.
    last_status: dict[str, object] | None = field(default=None, hash=False)
    last_status_at: str | None = None

    @property
    def uninstalled(self) -> bool:
        """``uninstall`` ran on the relay (a delete or a detach that did not finish)."""
        return bool((self.last_status or {}).get(AGENT_UNINSTALLED_KEY))


@dataclass(frozen=True, slots=True)
class RelayPairing:
    """One issued pairing code (table ``relay_pairings``).

    ``token`` is empty once the pairing ended (completed, cancelled, expired).
    ``kind`` 'new' creates the relay ``name`` (links to ``relay_host``); 'attach'
    connects an agent to the existing relay ``relay_id`` and changes nothing else.
    """

    id: int
    name: str
    token: str
    target_host: str
    tcp_ports: tuple[int, ...]
    udp_ports: tuple[int, ...]
    state: str
    expires_at: int
    created_by: int | None
    created_at: str
    relay_id: int | None
    completed_at: str | None
    kind: str = "new"
    # The public host a NEW relay's links will point at; None for 'attach' (and on
    # a pre-v44 'new' row, which falls back to the SSH address as it used to).
    relay_host: str | None = None

    def __repr__(self) -> str:
        # token is the live one-time pairing secret — never expose it in repr.
        return _redacted_repr(self, frozenset({"token"}))


@dataclass(frozen=True, slots=True)
class FailoverName:
    """One name of the fallback mode's DNS failover set (table ``failover_names``).

    Its A record is switched between the main server's IPv4 ('normal') and a spare
    external relay's ('failover'). ``applied`` is what the bot's last successful write put
    there (None: never written); ``last_error`` the last write's failure, cleared
    by the next success.
    """

    id: int
    name: str
    applied: str | None
    applied_ipv4: str | None
    applied_at: str | None
    last_error: str | None
    created_at: str
    created_by: int | None


@dataclass(frozen=True, slots=True)
class KeyBundle:
    """An all-in-one subscription bundle grouping several VPN keys under one
    sub-URL. ``token`` is the secret embedded in that sub-URL and is stored in
    plain text (consistent with how the child keys' vless uuid / hy2 auth are
    stored) so the config view can re-render the URL later."""

    id: int
    user_id: int
    label: str
    note: str | None
    status: KeyBundleStatus
    token: str
    created_at: str
    updated_at: str
    revoked_at: str | None
    deleted_at: str | None
    # The number the user reads as «All-in-One #N». NOT ``id``: bundles and keys
    # live in two tables with two independent AUTOINCREMENT sequences, so ``id``
    # restarted at 1 and collided with the key numbering. This one is reserved out
    # of the vpn_keys id space (VpnKeyRepository.reserve_display_number), which is
    # what makes the two lists share a single running count. Callback data still
    # addresses a bundle by ``id`` — only the displayed number comes from here.
    display_no: int
    # basic | extended (see KeyBundleKind). Defaulted so a bundle row read before
    # the v37 column existed — and every pre-v37 bundle — is the extended one.
    kind: KeyBundleKind = KeyBundleKind.EXTENDED
    # The subscription template it was made from (bundle_templates, v49): the order and
    # the names of its members. None only on a row read before v49.
    template_id: int | None = None
    # Its owner wants no routing rules (docs/routing.md), and when it was left without them.
    routing_none: bool = False
    routing_stopped_at: int = 0
    # The pause of the whole subscription; the bundle itself stays active.
    paused_at: str | None = None
    paused_until: str | None = None

    def __repr__(self) -> str:
        # token is the secret sub-URL credential — never expose it in repr.
        return _redacted_repr(self, frozenset({"token"}))


@dataclass(frozen=True, slots=True)
class UserLimits:
    """The limits of one person (``user_limits``, docs/access-limits.md). No row: none of them."""

    user_id: int
    # The traffic allowed in one period, both directions together; None: no quota.
    quota_bytes: int | None = None
    quota_period: QuotaPeriod = QuotaPeriod.NEVER
    # In the bot's time zone, offset included (services/quota_period.py).
    period_started_at: str | None = None
    # Counted since period_started_at; a deleted key takes nothing back.
    used_down_bytes: int = 0
    used_up_bytes: int = 0
    warned_percent: int = 0
    paused_at: str | None = None
    paused_until: str | None = None
    # None: the common limit, 0: no limit.
    device_limit: int | None = None
    updated_at: str = ""
    updated_by: int | None = None

    @property
    def used_bytes(self) -> int:
        return self.used_down_bytes + self.used_up_bytes

    @property
    def quota_exhausted(self) -> bool:
        return self.quota_bytes is not None and self.used_bytes >= self.quota_bytes


@dataclass(frozen=True, slots=True)
class TrialKeyRequest:
    id: int
    telegram_user_id: int
    key_type: VpnKeyType
    status: str
    key_id: int | None
    requested_at: str
    decided_by: int | None
    decided_at: str | None


@dataclass(frozen=True, slots=True)
class TrafficStats:
    key_id: int
    downloaded_bytes: int
    uploaded_bytes: int
    last_raw_downloaded_bytes: int | None
    last_raw_uploaded_bytes: int | None
    last_success_at: str | None
    last_attempt_at: str | None
    available: bool
    unavailable_reason: str | None
    source: str | None


@dataclass(frozen=True, slots=True)
class OwnerTrafficTotals:
    """The traffic of an account: its ↓/↑ bytes of all time, deleted keys included.

    One figure for every screen and for the client apps (:mod:`repositories.traffic_scope`).
    """

    downloaded_bytes: int
    uploaded_bytes: int
    # How many keys contributed a row. Separates "measured, and the answer is
    # zero" from "nothing has ever been measured" — a zero is worth printing,
    # an absence is not something to claim a counter for.
    measured_keys: int = 0

    @property
    def total_bytes(self) -> int:
        return self.downloaded_bytes + self.uploaded_bytes

    @property
    def measured(self) -> bool:
        return self.measured_keys > 0


@dataclass(frozen=True, slots=True)
class KeyTrafficStatsView:
    key: VpnKey
    owner: User | None
    stats: TrafficStats | None


@dataclass(frozen=True, slots=True)
class VpnKeyCreateResult:
    key: VpnKey
    config_text: str


@dataclass(frozen=True, slots=True)
class KeyOperationError:
    key_id: int
    key_type: VpnKeyType | ProxyAccessType
    error: str


@dataclass(frozen=True, slots=True)
class BlockUserResult:
    user: User
    revoked_key_ids: tuple[int, ...]
    errors: tuple[KeyOperationError, ...]
    revoked_proxy_ids: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class UnblockUserWarning:
    user: User
    has_warning: bool
    active_or_problem_key_count: int
    previous_revoke_error_count: int
    last_block_error_at: str | None
    reasons: tuple[str, ...]
    # «🔁 Снять оставшийся доступ» has something to do: a key or an access that can be revoked
    # (a shared MTProto secret cannot), or a block that ended with errors.
    can_finish_block: bool = False


@dataclass(frozen=True, slots=True)
class ProxyEntry:
    id: int
    proxy_type: str
    host: str
    port: int
    login: str | None
    password: str | None
    note: str | None
    status: ProxyStatus
    created_at: str
    updated_at: str

    def __repr__(self) -> str:
        # password is the upstream proxy credential — never expose it in repr.
        return _redacted_repr(self, frozenset({"password"}))


@dataclass(frozen=True, slots=True)
class ProxyAccess:
    id: int
    owner_user_id: int
    username: str | None
    access_type: ProxyAccessType
    status: ProxyAccessStatus
    payload: dict[str, object]
    public_payload: dict[str, object]
    created_at: str
    updated_at: str
    last_shown_at: str | None
    revoked_at: str | None
    deleted_at: str | None
    created_by: int
    revoked_by: int | None
    deleted_by: int | None
    reason: str | None
    error: str | None
    secret_fingerprint: str | None = None
    apply_generation: int = 0
    activated_at: str | None = None
    last_apply_at: str | None = None
    # As in VpnKey.
    suspend_reason: str | None = None
    suspended_at: str | None = None

    def __repr__(self) -> str:
        # payload may carry proxy secrets/credentials — never expose it in repr.
        return _redacted_repr(self, frozenset({"payload"}))


@dataclass(frozen=True, slots=True)
class ProxyAccessStatsItem:
    id: int
    owner_user_id: int
    username: str | None
    access_type: ProxyAccessType
    status: ProxyAccessStatus
    created_at: str
    updated_at: str
    activated_at: str | None
    last_shown_at: str | None
    revoked_at: str | None
    deleted_at: str | None
    host: str | None = None
    port: int | None = None
    login: str | None = None
    mtproto_mode: str | None = None
    mtproto_source: str | None = None
    secret_fingerprint: str | None = None


@dataclass(frozen=True, slots=True)
class ProxyUserStats:
    owner_user_id: int
    accesses: tuple[ProxyAccessStatsItem, ...]


@dataclass(frozen=True, slots=True)
class ProxyActiveAccessRef:
    id: int
    access_type: ProxyAccessType


@dataclass(frozen=True, slots=True)
class ProxyAdminUserStats:
    telegram_user_id: int
    username: str | None
    active_socks5_count: int
    active_mtproto_count: int
    failed_count: int
    last_proxy_issued_at: str | None
    active_accesses: tuple[ProxyActiveAccessRef, ...] = ()


@dataclass(frozen=True, slots=True)
class ProxyRuntimeStats:
    socks5_enabled: bool = False
    socks5_host: str = ""
    socks5_port: int | None = None
    socks5_service_name: str = ""
    socks5_systemd_active: bool | None = None
    socks5_port_listening: bool | None = None
    mtproto_enabled: bool = False
    mtproto_host: str = ""
    mtproto_port: int | None = None
    mtproto_mode: str = "static"
    mtproto_service_name: str = "mtproxy"
    mtproto_systemd_active: bool | None = None
    mtproto_port_listening: bool | None = None
    mtproto_runtime_secret_count: int | None = None
    # The format of MTPROTO_SECRET (utils/mtproto_secret.py); "" when unset.
    mtproto_secret_class: str = ""


@dataclass(frozen=True, slots=True)
class ProxyAdminStats:
    total_accesses: int
    active_total: int
    active_socks5: int
    active_mtproto: int
    apply_failed: int
    revoked: int
    deleted: int
    pending: int
    users_with_active_proxies: int
    last_issued_at: str | None
    last_failed_at: str | None
    type_status_counts: dict[ProxyAccessType, dict[ProxyAccessStatus, int]]
    mtproto_mode_counts: dict[str, int]
    users: tuple[ProxyAdminUserStats, ...]
    total_users: int
    hidden_users: int = 0
    runtime: ProxyRuntimeStats | None = None


@dataclass(frozen=True, slots=True)
class ProxyLifecycleStats:
    socks5_issued: int
    socks5_active: int
    socks5_revoked: int
    mtproto_issued: int
    mtproto_active: int
    mtproto_deactivated: int
    mtproto_managed_issued: int = 0
    mtproto_managed_active: int = 0
    mtproto_managed_revoked: int = 0
    mtproto_legacy_static: int = 0
    mtproto_apply_failed: int = 0
    mtproto_revoke_failed: int = 0


@dataclass(frozen=True, slots=True)
class ProxyServiceStatus:
    socks5_enabled: bool
    socks5_host: str
    socks5_port: int | None
    socks5_public_name: str
    socks5_service_name: str
    mtproto_enabled: bool
    mtproto_host: str
    mtproto_port: int
    mtproto_public_name: str
    mtproto_stats_url_configured: bool
    mtproto_mode: str = "static"
    mtproto_service_name: str = "mtproxy"
    mtproto_systemd_active: bool | None = None
    mtproto_port_listening: bool | None = None


@dataclass(frozen=True, slots=True)
class ShellResult:
    args: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        return self.returncode == 0


@dataclass(frozen=True, slots=True)
class TotpCredential:
    """A superadmin's TOTP second factor (table ``totp_credentials``).

    ``secret_enc`` is the Fernet token of the secret, never the secret itself, and is
    still masked in the repr: a ciphertext next to a leaked key file is a secret.
    """

    telegram_user_id: int
    secret_enc: str
    enabled: bool
    created_at: str
    enabled_at: str | None
    last_used_step: int
    failed_attempts: int
    locked_until: int

    def __repr__(self) -> str:
        return _redacted_repr(self, frozenset({"secret_enc"}))


@dataclass(frozen=True, slots=True)
class TotpBackupCode:
    id: int
    telegram_user_id: int
    salt_hex: str
    hash_hex: str
    used_at: str | None

    def __repr__(self) -> str:
        return _redacted_repr(self, frozenset({"salt_hex", "hash_hex"}))


@dataclass(frozen=True, slots=True)
class WizardRun:
    """One run of a setup-wizard mode (table ``wizard_runs``, docs/wizard.md)."""

    id: int
    mode: str
    state: str
    phase: str
    current_step: str
    params: dict[str, str]
    started_by: int | None
    origin: str
    chat_id: int | None
    message_id: int | None
    log_path: str
    summary: str
    plan_ready: bool
    active: bool
    created_at: str
    updated_at: str
    finished_at: str | None
    reported_at: str | None


@dataclass(frozen=True, slots=True)
class OwnedDnsRecord:
    """A DNS record the bot owns (dns_records, services/dns.py)."""

    id: int
    name: str
    type: str
    purpose: str
    content: str | None
    zone_id: str | None
    record_id: str | None
    adopted: bool
    last_error: str | None
    created_at: str
    updated_at: str
    created_by: int | None
