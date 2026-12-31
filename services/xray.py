
import asyncio
import contextlib
import dataclasses
import hashlib
import json
import logging
import re
import time
from collections.abc import Callable, Collection
from pathlib import Path
from urllib.parse import quote, urlencode

from adapters.clock import ClockProvider
from adapters.errors import XrayClientAlreadyExistsError
from adapters.id_generator import IdGenerator
from adapters.xray_config import XrayClient, XrayConfigAdapter
from bot.formatters import (
    create_type_label,
    key_config_card,
    key_note_for_viewer,
    key_type_label,
    relay_unavailable_config_text,
)
from config.settings import Settings
from models.dto import TelegramUserProfile, VpnKey, VpnKeyCreateResult
from models.enums import ISSUED_KEY_STATUSES, AuditEntityType, UserRole, VpnKeyStatus, VpnKeyType
from repositories.vpn_keys import VpnKeyRepository
from services.access_state import AccessGate
from services.audit import AuditService
from services.backend_health import (
    CREATE_NOT_UNDONE,
    DRIFT_FAILED,
    UNKNOWN_XRAY_CLIENT,
    BackendHealth,
    UnknownEntry,
    entry_tag,
    unknown_entry,
)
from services.devices import DeviceService
from services.errors import AccessDenied, InvalidOperation, NotFound
from services.key_naming import XHTTP_DEFAULT_PROFILE as XHTTP_DEFAULT_PROFILE
from services.key_naming import XHTTP_PROFILES as XHTTP_PROFILES
from services.key_naming import (
    NameStyle,
    SingleNames,
    key_display_name,
    key_profile,
    key_transport,
    normalize_profile,
    normalize_transport,
)
from services.key_types import (
    FINGERPRINT,
    MODE,
    SERVER_POST_BYTES,
    SETTINGS,
    SPIDER_X,
    XMUX,
    KeyTypeCatalog,
    Value,
    canonical,
    link_extra,
    require_type_for_issue,
)
from services.notes import normalize_note
from services.protocol_availability import ModuleToggles
from services.relay import (
    RelayCatalog,
    RelayUnavailable,
    relay_link_host,
    require_relay_for_issue,
    require_server_for_issue,
)
from services.user_locks import UserLockManager
from services.users import UserService
from utils.fingerprints import link_fingerprint
from utils.redact import redact_value
from utils.spider_x import pick_spider_x, rotating_spider_x

logger = logging.getLogger(__name__)

XRAY_ACCESS_MAY_EXIST_STATUSES = {
    VpnKeyStatus.ACTIVE,
    VpnKeyStatus.SUSPENDED,
    VpnKeyStatus.PENDING_APPLY,
    VpnKeyStatus.APPLY_FAILED,
    VpnKeyStatus.PENDING_REVOKE,
    VpnKeyStatus.PENDING_DELETE,
    VpnKeyStatus.DELETE_FAILED,
}

XRAY_STARTUP_RECONCILE_STATUSES = {
    VpnKeyStatus.PENDING_APPLY,
    VpnKeyStatus.APPLY_FAILED,
    VpnKeyStatus.PENDING_REVOKE,
    VpnKeyStatus.PENDING_DELETE,
    VpnKeyStatus.DELETE_FAILED,
}

XRAY_ACTIVE_STATUSES: set[VpnKeyStatus] = {VpnKeyStatus.ACTIVE}
XRAY_ALL_STATUSES: set[VpnKeyStatus] = set(VpnKeyStatus)
# Recognises bot-managed email labels — both the legacy scheme (``xray_<rnd>``)
# and the transport/profile scheme (``xray_tcp_<rnd>`` /
# ``xray_http_{base,multi,antisib}_<rnd>``). Used by startup orphan cleanup to
# tell "a client we issued" from an ambiguous hand-added one, so it must keep
# matching every scheme the bot has ever written.
XRAY_MANAGED_LABEL_RE = re.compile(
    r"^xray_(?:tcp_|http_(?:base|multi|antisib)_)?[A-Za-z0-9]{5}$"
)

# XHTTP client transport profiles. All three are clients on the SAME server
# inbound (:8001, mode auto); they differ ONLY in the client-side xhttpSettings
# (mode + optional ``extra`` tuning) carried in the VLESS XHTTP link. ``extra``
# is emitted as a single percent-encoded JSON value (``extra=``), which
# v2rayN/v2rayNG/Nekobox/Happ decode back into xhttpSettings. Ranges are
# preferred (anti-cadence); single ints (e.g. cMaxReuseTimes: 96,
# hMaxReusableSecs: 45) are the documented fallback if a client/Xray version
# rejects a range. xmux time-based rotation uses ``hMaxReusableSecs`` (SECONDS);
# this replaced the removed ``cMaxLifetimeMs`` (MILLISECONDS) in Xray-core
# v25.3.6 (March 2025), so VLESS XHTTP clients must be v25.3.6+ — on older or
# misnamed fields the key would silently drop the rotation tuning. No profile may
# carry ``maxConcurrency`` — it is mutually exclusive with maxConnections and
# makes Xray refuse to start. XHTTP_PROFILES / XHTTP_DEFAULT_PROFILE are defined
# in services.key_naming (which the display-name rules need too) and re-exported
# from here.
# Per-profile client ``mode``. None => use settings.xray_xhttp_mode, keeping the
# ``base`` link byte-for-byte identical to the pre-profile output.
_XHTTP_PROFILE_MODE: dict[str, str | None] = {
    "base": None,
    "multi": "packet-up",
    "antisib": "stream-one",
}
# Per-profile ``extra`` block. None => no ``extra=`` in the link.
#
# The ``multi`` profile's xmux rotation is deliberately tuned for a 3-5 minute
# window (``hMaxReusableSecs`` "180-300"): the sole purpose of rotation here is
# to keep any single connection from surviving long enough to hit the
# long-lived-session shaping threshold — NOT to reshuffle every minute. The
# reuse counter (``cMaxReuseTimes`` "64-128") is intentionally raised high so
# that DURATION, not the number of multiplexed streams, is the dominant rotation
# trigger; each rotation is a fresh REALITY handshake (extra RTT, mobile
# micro-freezes) and a high rate of short-lived TLS sessions to one IP is itself
# a statistical fingerprint, so we rotate as rarely as the shaping window allows.
_XHTTP_PROFILE_EXTRA: dict[str, dict[str, object] | None] = {
    "base": None,
    "multi": {
        "scMaxEachPostBytes": "800000-1000000",
        "scMinPostsIntervalMs": "30-50",
        "xmux": {"maxConnections": 2, "cMaxReuseTimes": "64-128", "hMaxReusableSecs": "180-300"},
    },
    "antisib": {
        "xmux": {"maxConnections": 1, "cMaxReuseTimes": "64-128"},
    },
}
# Mirrors xhttpSettings.extra.scMaxEachPostBytes of the server inbound
# (XRAY_XHTTP_INBOUND_TAG) in the hand-maintained /usr/local/etc/xray/config.json,
# which is NOT part of this repository. No client profile may advertise an upper
# bound above this value — the server would reject oversized POSTs. Bump BOTH
# sides together if this ever changes.
_XHTTP_SERVER_MAX_EACH_POST_BYTES: int = SERVER_POST_BYTES


def profile_settings(profile: str) -> dict[str, Value]:
    """What an XHTTP profile says in a link, as the settings of a key type of the admin's own
    (services/key_types.py): what a new type on it starts with."""
    said: dict[str, object] = {MODE: _XHTTP_PROFILE_MODE.get(profile), **(_XHTTP_PROFILE_EXTRA.get(profile) or {})}
    xmux = said.pop("xmux", None)
    if isinstance(xmux, dict):
        said |= {XMUX + name: value for name, value in xmux.items()}
    values = {name: canonical(name, said[name]) for name in SETTINGS if name in said}
    return {name: value for name, value in values.items() if value is not None}


class XrayService:
    # The single keys' name templates (key templates); None: today's names.
    single_names: SingleNames | None = None

    def __init__(
        self,
        *,
        vpn_keys: VpnKeyRepository,
        users: UserService,
        adapter: XrayConfigAdapter,
        settings: Settings,
        clock: ClockProvider,
        ids: IdGenerator,
        audit: AuditService,
        user_locks: UserLockManager | None = None,
        backend_health: BackendHealth | None = None,
        xhttp_adapter: XrayConfigAdapter | None = None,
        unix_clock: Callable[[], float] = time.time,
        relays: RelayCatalog | None = None,
        modules: ModuleToggles | None = None,
        types: KeyTypeCatalog | None = None,
    ) -> None:
        self.vpn_keys = vpn_keys
        # The admin's own key types (docs/key-types.md): their settings are put into a link when
        # it is built (_build_vless_link), never into a key. Empty by default.
        self.types = types if types is not None else KeyTypeCatalog()
        # The runtime module toggle. Issuing a key is refused while the «Xray»
        # module is switched off — the same rule hysteria.issue() applies — so no
        # caller (user wizard, admin wizard, trial, a stale button) can create a
        # key on a disabled module. None (tests, tools) skips the check.
        self.modules = modules
        # The relays a key's link may point at (see services.relay). Empty by
        # default, which refuses every relay key and leaves direct keys unchanged.
        self.relays = relays if relays is not None else RelayCatalog()
        # Wall clock (unix seconds) for the spiderX rotation of bundle children —
        # the only link parameter that depends on time. Injectable so a test can
        # freeze it; ``clock`` above yields ISO strings for the DB, not this.
        self.unix_clock = unix_clock
        self.users = users
        # `adapter` is the primary VLESS TCP inbound (vless-in). The optional
        # xhttp_adapter targets the separate VLESS XHTTP inbound. Both wrap the
        # same config.json and share one ConfigFileLock (keyed by config_path), so
        # they mutate only their own inbound by tag and reload only their own tag.
        self.adapter = adapter
        self.xhttp_adapter = xhttp_adapter
        self._adapters: dict[str, XrayConfigAdapter] = {"tcp": adapter}
        if xhttp_adapter is not None:
            self._adapters["http"] = xhttp_adapter
        self.settings = settings
        self.clock = clock
        self.ids = ids
        self.audit = audit
        self.user_locks: UserLockManager = user_locks if user_locks is not None else getattr(users, "user_locks", UserLockManager())
        self.backend_health = backend_health or BackendHealth()
        self._lock = asyncio.Lock()
        # services/access_state.py: whether the person is stopped, asked before anything new is issued,
        # and the last traffic of a key that is taken away.
        self.access: AccessGate | None = None
        # services/devices.py: a single key takes a place of the person's device limit.
        self.devices: DeviceService | None = None

    async def _ensure_module_enabled(self) -> None:
        if self.modules is not None and not await self.modules.is_enabled("xray"):
            raise InvalidOperation("Протокол сейчас отключён", key="protocol_unavailable")

    @staticmethod
    def _normalize_transport(value: object) -> str:
        """Map any stored/requested transport to the canonical 'tcp' or 'http'."""
        return normalize_transport(value)

    def _key_transport(self, key: VpnKey) -> str:
        """Resolve a key's transport from the DB column, falling back to payload."""
        return key_transport(key)

    @staticmethod
    def _normalize_profile(value: object) -> str:
        """Map any stored/requested XHTTP profile to a known one (default base)."""
        return normalize_profile(value)

    def _email_prefix(self, transport: str, profile: str) -> str:
        """Email prefix encoding transport+profile: the naming scheme's source of truth."""
        if self._normalize_transport(transport) == "http":
            return f"xray_http_{self._normalize_profile(profile)}"
        return "xray_tcp"

    def _key_profile(self, key: VpnKey) -> str:
        """Resolve a key's XHTTP profile from the column, payload, then email prefix."""
        return key_profile(key)

    @staticmethod
    def _key_spider_x(key: VpnKey) -> str | None:
        """Resolve a key's per-key spiderX from the DB column, falling back to payload.

        None (the default for pre-v31 / non-pool keys) means spx is not emitted.
        """
        value = getattr(key, "spider_x", None) or key.payload.get("spider_x")
        text = str(value).strip() if value else ""
        return text or None

    def _spider_x_rotation_seconds(self) -> int:
        """Rotation period for bundle children in seconds; 0 while rotation is off.

        Off when XRAY_SPIDER_X_ROTATION_HOURS is 0 OR the pool is empty — there is
        nothing to rotate through, so the stored value (None, i.e. no spx) stands.
        """
        hours = self.settings.xray_spider_x_rotation_hours
        if hours <= 0 or not self.settings.xray_spider_x_pool:
            return 0
        return hours * 3600

    def link_instant(self) -> int:
        """The current unix second, as every link render that rotates reads it."""
        return int(self.unix_clock())

    def link_spider_x(self, key: VpnKey, *, bundle_member: bool, now_unix: int | None = None) -> str | None:
        """The spiderX a link for *key* carries — the one place rotation is decided.

        *bundle_member* is the CALLER's statement of what it is rendering: the
        subscription renderer passes True for every child it serves; the bot asks
        the repository (:meth:`is_rotating_bundle_member`). It is never inferred
        here from the key's own fields — a NULL bundle_id cannot tell a standalone
        key from a child whose attach never ran.

        Anything but a bundle member with rotation on gets the stored per-key
        value, so with XRAY_SPIDER_X_ROTATION_HOURS=0 every link is byte-for-byte
        what it was. *now_unix* pins the instant (one per rendered screen or
        response); when omitted the injected clock is read, and only if the value
        actually rotates.
        """
        stored = self._key_spider_x(key)
        period = self._spider_x_rotation_seconds()
        if not bundle_member or period == 0:
            return stored
        uuid_value = str(key.payload.get("uuid") or key.uuid or "")
        if not uuid_value:
            return stored
        instant = self.link_instant() if now_unix is None else now_unix
        return rotating_spider_x(uuid_value, self.settings.xray_spider_x_pool, period, instant)

    async def is_rotating_bundle_member(self, key: VpnKey) -> bool:
        """Whether the bot must render *key* with the rotating spiderX.

        True only for a key an all-in-one bundle owns, asked of the database (the
        same predicate the key list filters bundle children with) — and only while
        rotation is on: with it off this returns False without a query, so the
        default configuration costs nothing and renders exactly as before.
        """
        if self._spider_x_rotation_seconds() == 0:
            return False
        return await self.vpn_keys.is_bundle_member(key.id)

    async def delivery_link(self, key: VpnKey, *, now_unix: int | None = None) -> str:
        """The bot's link for *key*: :meth:`connection_link` with bundle membership
        resolved, so a bundle child shown on its own matches the subscription."""
        return self.connection_link(
            key, bundle_member=await self.is_rotating_bundle_member(key), now_unix=now_unix
        )

    def _flow_for_transport(self, transport: str) -> str:
        """XHTTP clients must never carry a flow; TCP keeps xtls-rprx-vision."""
        return "" if self._normalize_transport(transport) == "http" else self.settings.xray_flow

    def _adapter_optional(self, transport: str) -> XrayConfigAdapter | None:
        return self._adapters.get(self._normalize_transport(transport))

    def _adapter_for(self, transport: str) -> XrayConfigAdapter:
        """Return the adapter for *transport* or raise a clear, user-facing error."""
        adapter = self._adapter_optional(transport)
        if adapter is None:
            raise InvalidOperation("Транспорт VLESS XHTTP недоступен: XHTTP-inbound не настроен", key="err_xhttp_not_configured")
        return adapter

    def _iter_adapters(self) -> list[tuple[str, XrayConfigAdapter]]:
        return list(self._adapters.items())

    async def create_key(self, actor_user_id: int, owner: TelegramUserProfile, note: str | None) -> VpnKeyCreateResult:
        """Create a new Xray key for the owner."""
        return await self.create_xray_key(actor_user_id, owner, note)

    async def create_xray_key(
        self,
        actor_user_id: int,
        owner: TelegramUserProfile,
        note: str | None,
        expires_at: str | None = None,
        allow_pending_owner: bool = False,
        fingerprint: str | None = None,
        transport: str = "tcp",
        xhttp_profile: str = XHTTP_DEFAULT_PROFILE,
        relay: str | None = None,
        in_bundle: bool = False,
        own_type: str | None = None,
    ) -> VpnKeyCreateResult:
        """Provision a new Xray client, persist the key, and return its config.

        *relay* names the L4 relay the key's link points at (``None`` = direct
        key). It is an attribute of the key only: the client is added to the very
        same inbound with the very same ``xray_tcp_*`` / ``xray_http_*`` email
        prefix, so reconciliation and XRAY_MANAGED_LABEL_RE are unaffected.
        *in_bundle*: a subscription's key — the server's policy is asked about those.
        *own_type*: the code of the admin's own key type (services/key_types.py) on this
        *transport* and *xhttp_profile*. An attribute of the key only, like *relay*: what the
        server is given is the same.
        """
        self.backend_health.require_mutation_allowed(VpnKeyType.XRAY)
        await self._ensure_module_enabled()
        self.settings.validate_xray_ready()
        # Before any DB write or apply: a relay switched off mid-wizard must not
        # leave behind a key whose link can never be rendered.
        relay = require_relay_for_issue(self.relays.snapshot, relay)
        transport = self._normalize_transport(transport)
        # Profile is meaningful only for http; tcp keys are always "base". The
        # profile is immutable for a key (changing it means creating a new key),
        # and is encoded into both the email label and the xhttp_profile column.
        profile = self._normalize_profile(xhttp_profile) if transport == "http" else XHTTP_DEFAULT_PROFILE
        # Gate the issuance of NEW http keys on the feature flag, before any DB
        # write or partial apply. Management of already-issued http keys
        # (revoke/delete/reconcile) is intentionally NOT gated by the flag — it
        # depends only on the inbound's adapter being present (see app.py).
        if transport == "http" and not self.settings.xray_xhttp_enabled:
            raise InvalidOperation("VLESS XHTTP сейчас отключён", key="err_vless_http_disabled")
        # Fail closed with a clear message if VLESS XHTTP was requested but the
        # XHTTP inbound is not configured — no DB row, no partial apply. Create
        # stays strict.
        adapter = self._adapter_for(transport)
        flow = self._flow_for_transport(transport)
        clean_note = normalize_note(note)

        async with self.user_locks.lock(owner.telegram_user_id):
            await self._ensure_can_create(actor_user_id, owner.telegram_user_id, allow_pending_owner=allow_pending_owner)
            if self.devices is not None and not in_bundle:
                await self.devices.require_place(owner.telegram_user_id)
            async with self._lock:
                # Re-check under the serialization lock: the backend may have been
                # marked degraded (by reconcile or a failed compensation) while we
                # waited to acquire _lock, after the pre-lock check above passed.
                self.backend_health.require_mutation_allowed(VpnKeyType.XRAY)
                await self._ensure_can_create(actor_user_id, owner.telegram_user_id, allow_pending_owner=allow_pending_owner)
                member = f"xray_http_{profile}" if transport == "http" else "xray_tcp"
                await self._ensure_server_issues(actor_user_id, relay, member, in_bundle=in_bundle, own_type=own_type)
                uuid_value, email_label = await self._unique_identity(self._email_prefix(transport, profile))
                # http keys ride vless-in's REALITY via the XHTTP fallback dest,
                # which has no realitySettings of its own: never manage shortIds on
                # it. The link's sid is vless-in's configured shortId (the same one
                # the TCP link uses), read from settings.
                short_id_managed = self.settings.xray_manage_short_ids and transport != "http"
                short_id = self.ids.xray_short_id() if short_id_managed else self.settings.xray_short_id
                # Per-key spiderX: deterministic pick from the configured pool by
                # UUID hash. None when the pool is empty (spx never emitted).
                spider_x = pick_spider_x(uuid_value, self.settings.xray_spider_x_pool)
                payload = {
                    "uuid": uuid_value,
                    "email_label": email_label,
                    "short_id": short_id,
                    "short_id_managed": short_id_managed,
                    "flow": flow,
                    "fingerprint": fingerprint,
                    "transport": transport,
                    "xhttp_profile": profile,
                    "spider_x": spider_x,
                }
                public_payload: dict[str, object] = {
                    "email_label": email_label,
                    "short_id": short_id,
                    "display_name": (
                        f"{create_type_label(VpnKeyType.XRAY.value, transport, profile, relay=relay)} #{email_label}"
                    ),
                }
                key = await self.vpn_keys.create_pending(
                    owner_user_id=owner.telegram_user_id,
                    username=owner.username,
                    key_type=VpnKeyType.XRAY,
                    note=clean_note,
                    payload=payload,
                    public_payload=public_payload,
                    created_by=actor_user_id,
                    now=self.clock.now(),
                    uuid=uuid_value,
                    email_label=email_label,
                    expires_at=expires_at,
                    transport=transport,
                    xhttp_profile=profile,
                    spider_x=spider_x,
                    relay=relay,
                    own_type=own_type,
                )
                # The cached link comes from connection_link — the one place a
                # key's link is derived — rendered off the row just written, so it
                # carries the same host and display name the config screen shows.
                # A relay switched off in the panel since the row was written makes
                # it unrenderable: the key is still a valid key of that relay, so
                # creation carries on without a cached link (links are always
                # rebuilt from the payload) rather than leaving a pending row with
                # no Xray client behind.
                self._cache_link(public_payload, key)
                xray_apply_result = None
                try:
                    await self._ensure_can_create(actor_user_id, owner.telegram_user_id, allow_pending_owner=allow_pending_owner)
                    xray_apply_result = await adapter.add_client(
                        uuid_value=uuid_value,
                        email_label=email_label,
                        short_id=short_id,
                        flow=flow,
                        manage_short_id=short_id_managed,
                    )
                except Exception as exc:
                    await self.vpn_keys.set_status(key.id, VpnKeyStatus.APPLY_FAILED, self.clock.now())
                    await self._write_audit_best_effort(
                        actor_user_id=actor_user_id,
                        action="xray_create_failed",
                        entity_type=AuditEntityType.VPN_KEY,
                        entity_id=key.id,
                        details={"owner_user_id": owner.telegram_user_id, "error": redact_value(str(exc))},
                    )
                    raise

                try:
                    await self.vpn_keys.mark_active(key.id, self.clock.now(), payload=payload, public_payload=public_payload)
                except Exception as exc:
                    await self._compensate_failed_create_after_apply(
                        actor_user_id=actor_user_id,
                        key_id=key.id,
                        owner_user_id=owner.telegram_user_id,
                        uuid_value=uuid_value,
                        email_label=email_label,
                        short_id=short_id,
                        short_id_managed=short_id_managed,
                        short_id_inserted=self._short_id_inserted_from_apply_result(xray_apply_result),
                        original_error=exc,
                        transport=transport,
                    )
                    raise
                await self._write_audit_best_effort(
                    actor_user_id=actor_user_id,
                    action="xray_key_created",
                    entity_type=AuditEntityType.VPN_KEY,
                    entity_id=key.id,
                    details={
                        "owner_user_id": owner.telegram_user_id,
                        "owner_username": owner.username,
                        "label": email_label,
                        "expires_at": expires_at,
                        **({"own_type": own_type} if own_type is not None else {}),
                    },
                )
                active_key = await self._get_key(key.id)
                return VpnKeyCreateResult(key=active_key, config_text=self._created_config_text(active_key, actor_user_id))

    def _created_config_text(self, key: VpnKey, viewer_user_id: int) -> str:
        """The config shown right after a key was created and activated.

        The key is live by now. A relay switched off in the admin panel in the
        meantime makes its link unrenderable, and that must not turn a finished
        creation into an error: the caller has to get the key back — a bundle
        owns it (or rolls it back with the rest), the wizard shows it. The text
        says why there is no link instead.
        """
        try:
            return self._format_config(key, viewer_user_id=viewer_user_id)
        except RelayUnavailable as exc:
            return relay_unavailable_config_text(f"{key_type_label(key)} #{key.id}", exc)

    async def settle(self) -> None:
        """Wait until a key that is being issued now, if any, is written: whatever starts after
        it sees the servers' policies as they are now (services/servers.py)."""
        async with self._lock:
            pass

    async def revoke_key(self, actor_user_id: int, key_id: int) -> VpnKey:
        """Revoke an Xray key."""
        return await self.revoke_xray_key(actor_user_id, key_id)

    async def revoke_xray_key(self, actor_user_id: int, key_id: int) -> VpnKey:
        """Revoke an Xray key and remove its client from the running config."""
        self.backend_health.require_mutation_allowed(VpnKeyType.XRAY)
        async with self._lock:
            # Re-check under the lock (degraded may have been set while we waited).
            self.backend_health.require_mutation_allowed(VpnKeyType.XRAY)
            key = await self._get_xray_key_for_manage(actor_user_id, key_id)
            if key.status == VpnKeyStatus.REVOKED:
                return key
            if key.status == VpnKeyStatus.DELETED:
                return key
            if key.status not in XRAY_ACCESS_MAY_EXIST_STATUSES:
                raise InvalidOperation("Отозвать можно только активный Xray-ключ", key="err_revoke_active_xray_only")
            previous_status = key.status
            await self.vpn_keys.set_status(key_id, VpnKeyStatus.PENDING_REVOKE, self.clock.now())
            try:
                await self._remove_xray_access(key)
            except Exception:
                await self.vpn_keys.set_status(key_id, previous_status, self.clock.now())
                await self._write_audit_best_effort(
                    actor_user_id=actor_user_id,
                    action="xray_revoke_failed",
                    entity_type=AuditEntityType.VPN_KEY,
                    entity_id=key_id,
                    details={},
                )
                raise
            await self.vpn_keys.mark_revoked(key_id, actor_user_id, self.clock.now())
            await self._write_audit_best_effort(
                actor_user_id=actor_user_id,
                action="xray_key_revoked",
                entity_type=AuditEntityType.VPN_KEY,
                entity_id=key_id,
                details={},
            )
            return await self._get_key(key_id)

    async def revoke_xray_key_system(
        self,
        key_id: int,
        *,
        actor_user_id: int | None = None,
        action: str = "xray_key_expired",
        owed: bool = False,
    ) -> VpnKey:
        """Revoke without an interactive role check — for trusted callers.

        Used by the expiry job, anomaly auto-revoke and the block-user flow, all
        of which authorise the operation themselves. When *actor_user_id* is given
        it is recorded as the revoker and used for audit attribution; otherwise
        the key's creator is recorded (system-initiated expiry).

        *owed* (the owner is blocked): a key that cannot be taken off now is
        PENDING_REVOKE from here on, and the backend's next reconcile takes it off
        instead of bringing it back as an ACTIVE one.
        """
        if not owed:
            self.backend_health.require_mutation_allowed(VpnKeyType.XRAY)
        async with self._lock:
            # Re-check under the lock (degraded may have been set while we waited).
            try:
                self.backend_health.require_mutation_allowed(VpnKeyType.XRAY)
            except InvalidOperation:
                if owed:
                    late = await self._get_key(key_id)
                    if late.key_type == VpnKeyType.XRAY and late.status in {
                        VpnKeyStatus.ACTIVE, VpnKeyStatus.SUSPENDED, VpnKeyStatus.PENDING_APPLY, VpnKeyStatus.APPLY_FAILED,
                    }:
                        await self.vpn_keys.set_status(key_id, VpnKeyStatus.PENDING_REVOKE, self.clock.now())
                raise
            key = await self._get_key(key_id)
            if key.key_type != VpnKeyType.XRAY:
                raise InvalidOperation("Это не Xray-ключ", key="err_not_xray_key")
            if key.status in {VpnKeyStatus.REVOKED, VpnKeyStatus.DELETED}:
                return key
            if key.status not in XRAY_ACCESS_MAY_EXIST_STATUSES:
                raise InvalidOperation("Отозвать можно только активный Xray-ключ", key="err_revoke_active_xray_only")
            previous_status = key.status
            await self.vpn_keys.set_status(key_id, VpnKeyStatus.PENDING_REVOKE, self.clock.now())
            try:
                await self._remove_xray_access(key)
            except Exception:
                if not owed:
                    await self.vpn_keys.set_status(key_id, previous_status, self.clock.now())
                raise
            revoked_by = actor_user_id if actor_user_id is not None else key.created_by
            await self.vpn_keys.mark_revoked(key_id, revoked_by, self.clock.now())
            await self._write_audit_best_effort(
                actor_user_id=actor_user_id,
                action=action,
                entity_type=AuditEntityType.VPN_KEY,
                entity_id=key_id,
                details={"owner_user_id": key.owner_user_id, "expires_at": key.expires_at},
            )
            return await self._get_key(key_id)

    async def close_suspended(self, key_ids: Collection[int]) -> dict[int, Exception]:
        """Take the suspended keys of *key_ids* out of Xray, one write of the config an inbound, and note
        which are closed. What did not go through, by key id (services/access_state.py). Their shortIds
        stay on the inbound: the keys are going to return with them."""
        self.backend_health.require_mutation_allowed(VpnKeyType.XRAY)
        async with self._lock:
            # Re-check under the lock (degraded may have been set while we waited).
            self.backend_health.require_mutation_allowed(VpnKeyType.XRAY)
            closed: list[int] = []
            failed: dict[int, Exception] = {}
            for transport, keys in (await self._suspended_by_transport(key_ids)).items():
                try:
                    adapter = self._adapter_optional(transport)
                    if adapter is not None:  # no inbound, no client: as in _remove_xray_access
                        await adapter.change_clients(remove=[self._key_uuid(key) for key in keys], add=[])
                    for key in keys:
                        if not self._key_uuid(key):
                            await self._remove_xray_access(key)  # a damaged row: by its label
                except Exception as exc:
                    failed.update((key.id, exc) for key in keys)
                    continue
                closed += [key.id for key in keys]
            await self.vpn_keys.confirm_suspended(closed, self.clock.now())
            return failed

    async def reopen(self, key_ids: Collection[int]) -> dict[int, Exception]:
        """Put the suspended keys of *key_ids* back into Xray as they were — UUID, label, flow and
        shortId — with one write an inbound, and only then make them active. What did not go through,
        by key id."""
        self.backend_health.require_mutation_allowed(VpnKeyType.XRAY)
        async with self._lock:
            # Re-check under the lock (degraded may have been set while we waited).
            self.backend_health.require_mutation_allowed(VpnKeyType.XRAY)
            opened: list[int] = []
            failed: dict[int, Exception] = {}
            for transport, keys in (await self._suspended_by_transport(key_ids)).items():
                clients: dict[int, XrayClient] = {}
                for key in keys:
                    try:
                        uuid_value, label, short_id, flow, managed, _transport = self._xray_restore_values(key)
                    except InvalidOperation as exc:
                        failed[key.id] = exc
                        continue
                    # A shortId that is not the bot's own is the operator's to keep on the inbound.
                    clients[key.id] = XrayClient(uuid_value, label, flow, short_id if managed else "")
                refused: Collection[str] = ()
                adapter = self._adapter_optional(transport)
                try:
                    if adapter is not None:  # no inbound: active without a client, as it was before the pause
                        refused = (await adapter.change_clients(remove=[], add=list(clients.values()))).refused
                except Exception as exc:
                    failed.update((key_id, exc) for key_id in clients)
                    continue
                for key_id, client in clients.items():
                    if client.uuid_value in refused:
                        failed[key_id] = XrayClientAlreadyExistsError("another client has the label of the key")
                    else:
                        opened.append(key_id)
            await self.vpn_keys.mark_resumed(opened, self.clock.now())
            return failed

    async def _suspended_by_transport(self, key_ids: Collection[int]) -> dict[str, list[VpnKey]]:
        groups: dict[str, list[VpnKey]] = {}
        for key in await self.vpn_keys.list_suspended(VpnKeyType.XRAY, key_ids):
            groups.setdefault(self._key_transport(key), []).append(key)
        return groups

    @staticmethod
    def _key_uuid(key: VpnKey) -> str:
        return str(key.uuid or key.payload.get("uuid") or "").strip()

    async def delete_key(self, actor_user_id: int, key_id: int) -> None:
        """Delete an Xray key."""
        await self.delete_xray_key(actor_user_id, key_id)

    async def delete_xray_key(self, actor_user_id: int, key_id: int) -> None:
        """Remove the Xray client and hard-delete the key record."""
        self.backend_health.require_mutation_allowed(VpnKeyType.XRAY)
        async with self._lock:
            # Re-check under the lock (degraded may have been set while we waited).
            self.backend_health.require_mutation_allowed(VpnKeyType.XRAY)
            key = await self._get_xray_key_for_manage(actor_user_id, key_id)
            previous_status = key.status
            await self.vpn_keys.set_status(key_id, VpnKeyStatus.PENDING_DELETE, self.clock.now())
            try:
                if previous_status in XRAY_ACCESS_MAY_EXIST_STATUSES:
                    await self._remove_xray_access(key)
            except Exception as exc:
                await self.vpn_keys.set_status(key_id, VpnKeyStatus.DELETE_FAILED, self.clock.now())
                await self._write_audit_best_effort(
                    actor_user_id=actor_user_id,
                    action="xray_delete_failed",
                    entity_type=AuditEntityType.VPN_KEY,
                    entity_id=key_id,
                    details={"previous_status": previous_status.value, "error": str(exc)},
                )
                raise
            await self.vpn_keys.hard_delete_with_stats(key_id, self.clock.now())
            await self._write_audit_best_effort(
                actor_user_id=actor_user_id,
                action="xray_key_hard_deleted",
                entity_type=AuditEntityType.VPN_KEY,
                entity_id=key_id,
                details={"owner_user_id": key.owner_user_id, "previous_status": previous_status.value},
            )

    async def startup_reconcile(self) -> dict[str, int]:
        """Reconcile pending/failed Xray keys against the live config on startup."""
        summary = {"checked": 0, "recovered": 0, "failed": 0}
        async with self._lock:
            last_id = 0
            while True:
                keys = await self.vpn_keys.list_by_type_statuses(
                    VpnKeyType.XRAY,
                    XRAY_STARTUP_RECONCILE_STATUSES,
                    limit=500,
                    after_id=last_id,
                )
                if not keys:
                    break
                for key in keys:
                    last_id = key.id
                    summary["checked"] += 1
                    try:
                        changed = await self._startup_reconcile_key(key)
                        if changed:
                            summary["recovered"] += 1
                    except Exception as exc:
                        summary["failed"] += 1
                        logger.warning("Не удалось восстановить Xray-ключ key_id=%s: %s", key.id, exc, exc_info=True)
                        await self._write_startup_reconcile_failure_audit(key, exc)

            if summary["failed"] == 0:
                drift_summary = await self._startup_reconcile_drift()
                for drift_key, drift_val in drift_summary.items():
                    summary[drift_key] += drift_val
        # Read-only diagnostic, run after reconcile so it observes the settled
        # state (and never the lock).
        await self._warn_if_unmanaged_http_keys()
        return summary

    async def reconcile_email_labels(self) -> dict[str, int]:
        """Sync live Xray client emails to the DB labels (post-v28 rename, by UUID).

        After the v28 relabel the DB carries the new transport/profile email
        labels, but the running config still holds the old client ``email``
        values. This renames each live client — matched by its immutable UUID —
        to the DB's current email_label, one inbound at a time, through the
        standard apply path (backup + ``xray -test`` + helper/restart). It is
        idempotent: once every client already matches it writes nothing and
        restarts nothing, so it is safe to run on every startup. Renaming resets
        Xray's per-email stats (accepted trade-off).
        """
        summary = {"checked": 0, "renamed": 0, "failed": 0}
        async with self._lock:
            # uuid -> desired email, partitioned by transport (one key = one inbound).
            renames: dict[str, dict[str, str]] = {transport: {} for transport, _ in self._iter_adapters()}
            last_id = 0
            while True:
                keys = await self.vpn_keys.list_by_type_statuses(
                    VpnKeyType.XRAY,
                    XRAY_ACCESS_MAY_EXIST_STATUSES,
                    limit=500,
                    after_id=last_id,
                )
                if not keys:
                    break
                for key in keys:
                    last_id = key.id
                    uuid_value = self._key_uuid(key)
                    email_label = str(key.email_label or key.payload.get("email_label") or "").strip()
                    transport = self._key_transport(key)
                    if uuid_value and email_label and transport in renames:
                        renames[transport][uuid_value] = email_label
            for transport, adapter in self._iter_adapters():
                mapping = renames.get(transport) or {}
                summary["checked"] += len(mapping)
                if not mapping:
                    continue
                try:
                    # prefer_restart: this xray unit's `reload` does not rebuild the
                    # runtime client table, so a renamed email would never reach the
                    # live inbound; restart it instead (resets per-email stats — an
                    # accepted trade-off) and verify the runtime via statsquery.
                    summary["renamed"] += await adapter.rename_clients(mapping, prefer_restart=True)
                except Exception as exc:
                    summary["failed"] += 1
                    logger.warning(
                        "Не удалось синхронизировать email-лейблы Xray (%s): %s", transport, exc, exc_info=True
                    )
        return summary

    async def get_config(self, actor_user_id: int, key_id: int) -> str:
        """Return the connection config text for an Xray key."""
        return await self.get_xray_key_config(actor_user_id, key_id)

    async def get_xray_key_config(self, actor_user_id: int, key_id: int, *, now_unix: int | None = None) -> str:
        """Return the connection config for an active Xray key the actor manages.

        *now_unix* pins the instant a rotating bundle-child spiderX is rendered at,
        so the caller can hand the same instant to the QR (:meth:`delivery_link`).
        """
        async with self._lock:  # Prevents returning config for a key being concurrently deleted
            key = await self._get_xray_key_for_manage(actor_user_id, key_id, allow_read=True)
            if key.status != VpnKeyStatus.ACTIVE:
                raise InvalidOperation("Конфигурация доступна только для активного ключа", key="err_config_active_only")
            await self._write_audit_best_effort(
                actor_user_id=actor_user_id,
                action="xray_config_shown",
                entity_type=AuditEntityType.VPN_KEY,
                entity_id=key_id,
                details={},
            )
            return self._format_config(
                key,
                viewer_user_id=actor_user_id,
                bundle_member=await self.is_rotating_bundle_member(key),
                now_unix=now_unix,
            )

    async def get_xray_key_config_for_owner(
        self, owner_user_id: int, key_id: int, *, now_unix: int | None = None
    ) -> str:
        """Return the connection config for an active Xray key owned by the user."""
        async with self._lock:  # Prevents returning config for a key being concurrently deleted
            key = await self._get_key(key_id)
            if key.key_type != VpnKeyType.XRAY:
                raise InvalidOperation("Это не Xray-ключ", key="err_not_xray_key")
            if key.owner_user_id != owner_user_id:
                raise AccessDenied("Нельзя смотреть чужой ключ", key="err_foreign_key_view")
            if key.status != VpnKeyStatus.ACTIVE:
                raise InvalidOperation("Конфигурация доступна только для активного ключа", key="err_config_active_only")
            return self._format_config(
                key,
                viewer_user_id=owner_user_id,
                bundle_member=await self.is_rotating_bundle_member(key),
                now_unix=now_unix,
            )

    async def change_fingerprint(self, actor_user_id: int, key_id: int, fingerprint: str) -> VpnKey:
        """Update the per-key fingerprint and rebuild the stored VLESS link."""
        from bot.keyboards.keys import VALID_FINGERPRINTS
        if fingerprint not in VALID_FINGERPRINTS:
            raise InvalidOperation("Неподдерживаемый fingerprint", key="err_fp_unsupported")
        # Serialise against concurrent revoke/delete so the status check and the
        # payload write cannot straddle a state change for the same key.
        async with self._lock:
            key = await self._get_xray_key_for_manage(actor_user_id, key_id)
            # A suspended key takes it as well: the server knows nothing of the fingerprint.
            if key.status not in ISSUED_KEY_STATUSES:
                raise InvalidOperation("Fingerprint можно изменить только у активного ключа", key="err_fp_active_only")
            new_payload = {**key.payload, "fingerprint": fingerprint}
            # Same derivation as the config screen (stored spiderX, the key's own
            # host and display name), just with the new fingerprint applied.
            new_public_payload = dict(key.public_payload)
            # The fingerprint belongs to the key, not to its link: a relay key
            # must still take it while its relay is switched off, or a bundle's
            # fingerprint change would stop on its first relay child on every
            # retry. Only the cached link is affected — it cannot be rendered
            # now, so the stale one is dropped rather than kept with the old
            # fingerprint; links are always rebuilt from the payload anyway.
            self._cache_link(new_public_payload, dataclasses.replace(key, payload=new_payload))
            await self.vpn_keys.update_payload(key_id, new_payload, new_public_payload, self.clock.now())
            await self._write_audit_best_effort(
                actor_user_id=actor_user_id,
                action="xray_fingerprint_changed",
                entity_type=AuditEntityType.VPN_KEY,
                entity_id=key_id,
                details={"fingerprint": fingerprint},
            )
            return await self._get_key(key_id)

    async def list_user_keys(
        self,
        actor_user_id: int,
        owner_user_id: int | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> list[VpnKey]:
        """Return the Xray keys an actor may view for a given owner."""
        return await self.list_user_xray_keys(actor_user_id, owner_user_id, limit=limit, offset=offset)

    async def list_user_xray_keys(
        self,
        actor_user_id: int,
        owner_user_id: int | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> list[VpnKey]:
        """Return the Xray keys an actor is allowed to view for a given owner."""
        actor = await self.users.require_approved_or_admin(actor_user_id)
        target = owner_user_id or actor_user_id
        if actor.role != UserRole.SUPERADMIN and target != actor_user_id:
            raise AccessDenied("Нельзя смотреть чужие ключи", key="err_foreign_keys_view")
        return await self.vpn_keys.list_by_owner_and_type(target, VpnKeyType.XRAY, limit=limit, offset=offset)

    async def update_xray_note(self, actor_user_id: int, key_id: int, note: str | None) -> VpnKey:
        """Update the note on an Xray key owned by the actor."""
        async with self._lock:  # Prevents note update racing with concurrent key deletion
            key = await self._get_xray_key_for_manage(actor_user_id, key_id, allow_read=True)
            if key.owner_user_id != actor_user_id:
                raise AccessDenied("Можно менять заметку только своих ключей", key="err_note_own_only")
            clean_note = normalize_note(note)
            await self.vpn_keys.update_note(key.id, clean_note, self.clock.now())
            await self._write_audit_best_effort(
                actor_user_id=actor_user_id,
                action="xray_note_updated",
                entity_type=AuditEntityType.VPN_KEY,
                entity_id=key_id,
                details={},
            )
            return await self._get_key(key_id)

    async def reconcile_key_status(self, actor_user_id: int, key_id: int) -> VpnKey:
        """Reconcile a single Xray key's status against the live config."""
        await self.users.require_superadmin(actor_user_id)
        self.backend_health.require_mutation_allowed(VpnKeyType.XRAY)
        # Serialise against concurrent create/revoke/delete for this backend.
        async with self._lock:
            key = await self._get_key(key_id)
            if key.key_type != VpnKeyType.XRAY:
                raise InvalidOperation("Это не Xray-ключ", key="err_not_xray_key")
            # Tolerant of a missing adapter (optional XHTTP inbound not configured):
            # treat an absent inbound as "client not found" instead of raising, so a
            # manual reconcile never hard-fails on a transport whose inbound is gone.
            transport = self._key_transport(key)
            adapter = self._adapter_optional(transport)
            if adapter is None:
                logger.warning(
                    "Xray reconcile skipped server-side for key_id=%s: transport %s inbound not configured",
                    key.id,
                    transport,
                )
            client = adapter.find_client(uuid_value=key.uuid, email_label=key.email_label) if adapter is not None else None
            if client is not None and key.status in {VpnKeyStatus.PENDING_APPLY, VpnKeyStatus.APPLY_FAILED}:
                await self.vpn_keys.mark_active(key.id, self.clock.now())
            elif client is None and key.status == VpnKeyStatus.PENDING_APPLY:
                await self.vpn_keys.set_status(key.id, VpnKeyStatus.APPLY_FAILED, self.clock.now())
            await self.audit.write(
                actor_user_id=actor_user_id,
                action="xray_key_reconciled",
                entity_type=AuditEntityType.VPN_KEY,
                entity_id=key_id,
                details={"client_present": client is not None},
            )
            return await self._get_key(key_id)

    async def _ensure_can_create(
        self, actor_user_id: int, owner_user_id: int, *, allow_pending_owner: bool = False
    ) -> None:
        actor = await self.users.require_approved_or_admin(actor_user_id)
        if actor.role != UserRole.SUPERADMIN and actor_user_id != owner_user_id:
            raise AccessDenied("Нельзя создавать ключи для другого пользователя", key="err_create_for_other")
        if allow_pending_owner:
            if actor.role != UserRole.SUPERADMIN:
                raise AccessDenied("Только администратор может выдавать ключи гостям", key="err_guest_admin_only")
            owner = await self.users.get_user(owner_user_id)
            from models.access import is_blocked_user
            if is_blocked_user(owner):
                raise AccessDenied("Нельзя выдать ключ заблокированному пользователю", key="err_issue_to_blocked")
        else:
            owner = await self.users.require_approved_or_admin(owner_user_id)
            if owner.role not in {UserRole.SUPERADMIN, UserRole.APPROVED_USER}:
                raise AccessDenied("Владелец ключа не имеет доступа", key="err_owner_no_access")
        if self.access is not None:
            await self.access.require_not_stopped(owner_user_id)

    async def _ensure_server_issues(
        self, actor_user_id: int, relay: str | None, member: str, *, in_bundle: bool, own_type: str | None = None,
    ) -> None:
        """The policy of the server (docs/servers.md) and the admin's own key type (docs/key-types.md),
        read under the lock the key is written under."""
        actor = await self.users.require_approved_or_admin(actor_user_id)
        admin = actor.role is not UserRole.APPROVED_USER
        require_server_for_issue(self.relays.snapshot, relay, member, admin=admin, in_bundle=in_bundle)
        require_type_for_issue(self.types.snapshot, own_type, member, admin=admin, in_bundle=in_bundle)

    async def _get_xray_key_for_manage(self, actor_user_id: int, key_id: int, allow_read: bool = False) -> VpnKey:
        actor = await self.users.require_approved_or_admin(actor_user_id)
        key = await self._get_key(key_id)
        if key.key_type != VpnKeyType.XRAY:
            raise InvalidOperation("Это не Xray-ключ", key="err_not_xray_key")
        if actor.role != UserRole.SUPERADMIN and key.owner_user_id != actor_user_id:
            raise AccessDenied("Нельзя управлять чужим ключом", key="err_foreign_key_manage")
        return key

    async def _get_key(self, key_id: int) -> VpnKey:
        key = await self.vpn_keys.get_by_id(key_id)
        if key is None:
            raise NotFound("Ключ не найден", key="err_key_not_found")
        return key

    async def _can_remove_short_id(self, key: VpnKey) -> bool:
        short_id = str(key.payload.get("short_id") or "")
        if not short_id or key.payload.get("short_id_managed") is not True:
            return False
        in_use = await self.vpn_keys.count_active_managed_short_id(short_id, exclude_key_id=key.id)
        return in_use == 0

    async def _remove_xray_access(self, key: VpnKey) -> None:
        transport = self._key_transport(key)
        adapter = self._adapter_optional(transport)
        if adapter is None:
            # The key's transport has no managed inbound (e.g. the optional XHTTP
            # inbound was removed from config.json): there is no live client to
            # remove, so removal is a no-op and revoke/delete can still clear the
            # DB row. Never block revocation on a missing optional inbound.
            logger.warning(
                "Xray client removal skipped for key_id=%s: transport %s inbound not configured; "
                "completing the operation on the DB side only",
                key.id,
                transport,
            )
            return
        if self.access is not None:
            await self.access.count_leaving(key)
        await adapter.remove_client(
            uuid_value=key.uuid,
            email_label=key.email_label,
            short_id=str(key.payload.get("short_id") or ""),
            remove_short_id=await self._can_remove_short_id(key),
        )

    async def _compensate_failed_create_after_apply(
        self,
        *,
        actor_user_id: int,
        key_id: int,
        owner_user_id: int,
        uuid_value: str,
        email_label: str,
        short_id: str,
        short_id_managed: bool,
        short_id_inserted: bool,
        original_error: Exception,
        transport: str = "tcp",
    ) -> None:
        logger.critical(
            "Xray client applied, but DB mark_active failed for key_id=%s; attempting compensation",
            key_id,
            exc_info=True,
        )
        adapter = self._adapter_optional(transport)
        if adapter is None:
            logger.warning(
                "Xray create compensation skipped server-side for key_id=%s: transport %s inbound not configured",
                key_id,
                transport,
            )
        try:
            # The adapter is resolved optionally so compensation never hard-fails
            # with a fail-closed "inbound not configured" error. In practice the
            # adapter is always present here (create obtained it before add_client
            # succeeded); a None adapter means its inbound vanished, leaving
            # nothing to compensate, so we fall through to mark the key apply_failed.
            if adapter is not None:
                await adapter.remove_client(
                    uuid_value=uuid_value,
                    email_label=email_label,
                    short_id=short_id,
                    remove_short_id=short_id_managed and short_id_inserted,
                )
        except Exception as compensation_error:
            self.backend_health.mark_degraded(VpnKeyType.XRAY, CREATE_NOT_UNDONE)
            logger.critical(
                "Xray create compensation failed after DB mark_active failure for key_id=%s",
                key_id,
                exc_info=True,
            )
            await self._write_audit_best_effort(
                actor_user_id=actor_user_id,
                action="xray_create_compensation_failed",
                entity_type=AuditEntityType.VPN_KEY,
                entity_id=key_id,
                details={
                    "owner_user_id": owner_user_id,
                    "original_error_type": type(original_error).__name__,
                    "compensation_error_type": type(compensation_error).__name__,
                    "backend_degraded": True,
                },
            )
            return

        try:
            await self.vpn_keys.set_status(key_id, VpnKeyStatus.APPLY_FAILED, self.clock.now())
        except Exception:
            logger.warning("Xray create compensation succeeded, but failed to mark key apply_failed key_id=%s", key_id, exc_info=True)
        await self._write_audit_best_effort(
            actor_user_id=actor_user_id,
            action="xray_create_compensated_after_db_failure",
            entity_type=AuditEntityType.VPN_KEY,
            entity_id=key_id,
            details={"owner_user_id": owner_user_id, "original_error_type": type(original_error).__name__},
        )

    def _short_id_inserted_from_apply_result(self, result: object) -> bool:
        if isinstance(result, dict):
            return bool(result.get("short_id_inserted"))
        return bool(getattr(result, "short_id_inserted", False))

    async def _startup_reconcile_drift(self) -> dict[str, int]:
        summary = {"checked": 0, "recovered": 0, "failed": 0}
        if not self._xray_drift_reconcile_supported():
            return summary
        try:
            active_keys = await self._list_xray_keys_by_statuses(XRAY_ACTIVE_STATUSES)
            all_keys = await self._list_xray_keys_by_statuses(XRAY_ALL_STATUSES)
            if not all_keys and self._xray_not_installed():
                # A host Xray was never installed on (a fresh scripts/install.sh
                # install): no config.json and not a single Xray key in the DB, in
                # any status. There is nothing that could have drifted, so this is
                # not a degraded backend — reporting it as one put a CRITICAL line
                # and two audit rows into every start of a protocol-less bot.
                # Any key at all, or a config.json, keeps the full reconcile.
                logger.info(
                    "Xray startup drift reconciliation skipped: Xray is not installed "
                    "on this host (%s absent) and no Xray keys exist",
                    self.adapter.config_path,
                )
                return summary
            summary["checked"] = len(active_keys)
            summary["recovered"] += await self._remove_non_live_xray_clients(all_keys)

            # Scan each managed inbound independently: an orphan in vless-in must be
            # removed from vless-in, and one in vless-xhttp-reality from that inbound.
            for _transport, adapter in self._iter_adapters():
                clients = adapter.list_clients()
                summary["checked"] += len(clients)
                orphan_result = await self._remove_or_degrade_xray_orphans(clients, active_keys, adapter)
                summary["recovered"] += orphan_result["recovered"]
                summary["failed"] += orphan_result["failed"]
                if orphan_result["failed"]:
                    return summary

            summary["recovered"] += await self._restore_missing_active_xray_clients(active_keys)
        except Exception as exc:
            summary["failed"] += 1
            await self._mark_xray_degraded(
                DRIFT_FAILED,
                details={"error_type": type(exc).__name__},
            )
        return summary

    def _xray_not_installed(self) -> bool:
        """True only when the adapter names a config.json that does not exist.

        Test doubles without a ``config_path`` are never "not installed": they keep
        the reconcile exactly as before.
        """
        config_path = getattr(self.adapter, "config_path", None)
        return isinstance(config_path, Path) and not config_path.exists()

    def _xray_drift_reconcile_supported(self) -> bool:
        required_adapter = ("list_clients", "find_client", "add_client", "remove_client")
        required_repo = ("list_by_type_statuses", "find_by_uuid", "find_by_email_label")
        return all(hasattr(self.adapter, name) for name in required_adapter) and all(
            hasattr(self.vpn_keys, name) for name in required_repo
        )

    async def _list_xray_keys_by_statuses(self, statuses: set[VpnKeyStatus]) -> list[VpnKey]:
        keys: list[VpnKey] = []
        last_id = 0
        while True:
            batch = await self.vpn_keys.list_by_type_statuses(
                VpnKeyType.XRAY,
                statuses,
                limit=500,
                after_id=last_id,
            )
            if not batch:
                break
            keys.extend(batch)
            last_id = batch[-1].id
        return keys

    async def _warn_if_unmanaged_http_keys(self) -> None:
        """Flag at startup any VLESS XHTTP keys the bot can no longer manage.

        If http keys exist in the DB while the XHTTP inbound (and thus its
        adapter) is absent, the bot cannot revoke/delete them server-side. Log
        loudly so the operator restores the inbound; never abort startup. With no
        such keys this is a silent no-op, preserving pre-feature behaviour.
        """
        if self._adapter_optional("http") is not None:
            return
        unmanaged = 0
        last_id = 0
        while True:
            batch = await self.vpn_keys.list_by_type_statuses(
                VpnKeyType.XRAY,
                XRAY_ACCESS_MAY_EXIST_STATUSES,
                limit=500,
                after_id=last_id,
            )
            if not batch:
                break
            unmanaged += sum(1 for key in batch if self._key_transport(key) == "http")
            new_last = batch[-1].id
            if new_last <= last_id:  # repo not advancing on after_id -> stop, never spin
                break
            last_id = new_last
        if unmanaged:
            logger.critical(
                "%d VLESS XHTTP key(s) exist in the DB but the XHTTP inbound (tag=%r) is not "
                "configured; the bot cannot manage them server-side (revoke/delete) until the "
                "inbound is restored in config.json",
                unmanaged,
                self.settings.xray_xhttp_inbound_tag,
            )

    async def _restore_missing_active_xray_clients(self, active_keys: list[VpnKey]) -> int:
        recovered = 0
        short_ids_by_transport: dict[str, set[str]] = {}

        def _short_ids(transport: str, adapter: XrayConfigAdapter) -> set[str]:
            reader = getattr(adapter, "list_short_ids", None)
            if reader is None:
                return set()
            value: set[str] = reader()
            short_ids_by_transport[transport] = value
            return value

        for key in active_keys:
            uuid_value, email_label, short_id, flow, short_id_managed, transport = self._xray_restore_values(key)
            adapter = self._adapter_optional(transport)
            if adapter is None:
                logger.warning(
                    "Xray startup restore skipped for key_id=%s: transport %s adapter unavailable",
                    key.id,
                    transport,
                )
                continue
            short_ids = short_ids_by_transport.get(transport)
            if short_ids is None:
                short_ids = _short_ids(transport, adapter)
            client = adapter.find_client(uuid_value=uuid_value, email_label=email_label)
            if client is None:
                await adapter.add_client(
                    uuid_value=uuid_value,
                    email_label=email_label,
                    short_id=short_id,
                    flow=flow,
                    manage_short_id=short_id_managed,
                )
                recovered += 1
                await self._write_audit_best_effort(
                    actor_user_id=None,
                    action="xray_startup_active_restored",
                    entity_type=AuditEntityType.VPN_KEY,
                    entity_id=key.id,
                    details={"client_present": False, "short_id_managed": short_id_managed},
                )
                _short_ids(transport, adapter)
                continue

            if short_id_managed and short_id and short_id not in short_ids:
                ensured = await adapter.ensure_short_id(short_id)
                if ensured:
                    recovered += 1
                    _short_ids(transport, adapter)
                    await self._write_audit_best_effort(
                        actor_user_id=None,
                        action="xray_startup_short_id_restored",
                        entity_type=AuditEntityType.VPN_KEY,
                        entity_id=key.id,
                        details={"client_present": True, "short_id_managed": True},
                    )
        return recovered

    async def _remove_non_live_xray_clients(self, keys: list[VpnKey]) -> int:
        recovered = 0
        suspended: dict[str, list[VpnKey]] = {}
        for key in keys:
            if key.status == VpnKeyStatus.ACTIVE:
                continue
            transport = self._key_transport(key)
            adapter = self._adapter_optional(transport)
            if adapter is None:
                continue
            client = adapter.find_client(uuid_value=key.uuid, email_label=key.email_label)
            if client is None:
                continue
            if key.status == VpnKeyStatus.SUSPENDED and key.uuid:
                suspended.setdefault(transport, []).append(key)
                continue
            await self._remove_xray_access(key)
            recovered += 1
            await self._audit_non_live_removed(key)
        # Whoever was stopped while Xray could not be told: one write for all of them, as in
        # close_suspended, and not one a client.
        for transport, group in suspended.items():
            await self._adapter_for(transport).change_clients(remove=[str(key.uuid) for key in group], add=[])
            recovered += len(group)
            for key in group:
                await self._audit_non_live_removed(key)
        return recovered

    async def _audit_non_live_removed(self, key: VpnKey) -> None:
        await self._write_audit_best_effort(
            actor_user_id=None,
            action="xray_startup_non_live_removed",
            entity_type=AuditEntityType.VPN_KEY,
            entity_id=key.id,
            details={"previous_status": key.status.value},
        )

    async def _remove_or_degrade_xray_orphans(
        self,
        clients: list[dict[str, object]],
        active_keys: list[VpnKey],
        adapter: XrayConfigAdapter,
    ) -> dict[str, int]:
        recovered = 0
        active_identities = self._xray_active_identities(active_keys)
        for client in clients:
            uuid_value = str(client.get("id") or "").strip()
            email_label = str(client.get("email") or "").strip()
            if self._xray_client_owned_by_active_key(uuid_value, email_label, active_identities):
                continue

            historical = await self._find_xray_historical_owner(uuid_value, email_label)
            if historical is not None:
                if historical.status == VpnKeyStatus.ACTIVE:
                    continue
                # Routes by the historical key's saved transport (one key = one
                # inbound), preserving managed short-id removal semantics.
                await self._remove_xray_access(historical)
                recovered += 1
                await self._write_audit_best_effort(
                    actor_user_id=None,
                    action="xray_startup_orphan_removed",
                    entity_type=AuditEntityType.VPN_KEY,
                    entity_id=historical.id,
                    details={"historical_status": historical.status.value},
                )
                continue

            if XRAY_MANAGED_LABEL_RE.fullmatch(email_label):
                await adapter.remove_client(
                    uuid_value=uuid_value or None,
                    email_label=email_label or None,
                    short_id=None,
                    remove_short_id=False,
                )
                recovered += 1
                await self._write_audit_best_effort(
                    actor_user_id=None,
                    action="xray_startup_orphan_removed",
                    entity_type=AuditEntityType.SYSTEM,
                    entity_id=None,
                    details={"managed_label": True, "uuid_fingerprint": self._fingerprint(uuid_value)},
                )
                continue

            await self._mark_xray_degraded(
                UNKNOWN_XRAY_CLIENT,
                details={
                    "managed_label": False,
                    "uuid_fingerprint": self._fingerprint(uuid_value),
                    "email_present": bool(email_label),
                },
                unknown=unknown_entry(email_label, uuid_value, email_label),
            )
            return {"recovered": recovered, "failed": 1}
        return {"recovered": recovered, "failed": 0}

    def _xray_restore_values(self, key: VpnKey) -> tuple[str, str, str, str, bool, str]:
        uuid_value = str(key.payload.get("uuid") or key.uuid or "").strip()
        email_label = str(key.payload.get("email_label") or key.email_label or "").strip()
        short_id_managed = key.payload.get("short_id_managed") is True
        short_id = str(key.payload.get("short_id") or key.public_payload.get("short_id") or "").strip()
        if not short_id and not short_id_managed:
            short_id = self.settings.xray_short_id
        transport = self._key_transport(key)
        # XHTTP clients never carry a flow; TCP keeps the flow stored at creation.
        flow = self._key_flow(key)
        if not uuid_value or not email_label:
            raise InvalidOperation("Xray active key cannot be restored: missing UUID or email label in DB", key="err_xray_restore_no_uuid")
        if not short_id:
            raise InvalidOperation(
                "Xray active key cannot be restored: missing short_id in DB/settings",
                key="err_xray_restore_no_short_id",
            )
        return uuid_value, email_label, short_id, flow, short_id_managed, transport

    def _xray_active_identities(self, active_keys: list[VpnKey]) -> tuple[set[str], set[str]]:
        uuids = {str(key.payload.get("uuid") or key.uuid or "").strip() for key in active_keys}
        emails = {str(key.payload.get("email_label") or key.email_label or "").strip() for key in active_keys}
        return {value for value in uuids if value}, {value for value in emails if value}

    def _xray_client_owned_by_active_key(
        self,
        uuid_value: str,
        email_label: str,
        active_identities: tuple[set[str], set[str]],
    ) -> bool:
        active_uuids, active_emails = active_identities
        return bool((uuid_value and uuid_value in active_uuids) or (email_label and email_label in active_emails))

    async def _find_xray_historical_owner(self, uuid_value: str, email_label: str) -> VpnKey | None:
        key = await self.vpn_keys.find_by_uuid(uuid_value) if uuid_value else None
        if key is None and email_label:
            key = await self.vpn_keys.find_by_email_label(email_label)
        if key is None or key.key_type != VpnKeyType.XRAY:
            return None
        return key

    async def remove_unknown_client(self, actor_user_id: int, tag: str) -> str:
        """Take the client of *tag* that no key owns out of the config, through the adapter's usual
        path (backup, ``xray run -test``, apply). Its name. The config is read again under the lock:
        a client a key owns by now is refused, one that is gone is NotFound."""
        async with self._lock:
            for transport, adapter in self._iter_adapters():
                for client in adapter.list_clients():
                    uuid_value = str(client.get("id") or "").strip()
                    email_label = str(client.get("email") or "").strip()
                    if not tag or entry_tag(uuid_value, email_label) != tag:
                        continue
                    if XRAY_MANAGED_LABEL_RE.fullmatch(email_label) or (
                        await self._find_xray_historical_owner(uuid_value, email_label) is not None
                    ):
                        raise InvalidOperation("Xray client belongs to a key of the bot", key="err_backend_unknown_owned")
                    await adapter.remove_client(
                        uuid_value=uuid_value or None, email_label=email_label or None, short_id=None, remove_short_id=False,
                    )
                    await self._write_audit_best_effort(
                        actor_user_id=actor_user_id,
                        action="xray_unknown_client_removed",
                        entity_type=AuditEntityType.SYSTEM,
                        entity_id=None,
                        details={"transport": transport, "label": email_label[:64], "uuid_fingerprint": tag},
                    )
                    return unknown_entry(email_label, tag).name
        raise NotFound("no such client in the Xray config", key="err_backend_unknown_gone")

    async def _mark_xray_degraded(self, reason: str, *, details: dict[str, object], unknown: UnknownEntry | None = None) -> None:
        before = self.backend_health.mark_of(VpnKeyType.XRAY)
        self.backend_health.mark_degraded(VpnKeyType.XRAY, reason, unknown=unknown)
        logger.critical("Xray backend degraded during reconciliation: %s", reason)
        if before is not None and (before.reason, before.unknown) == (reason, unknown):
            return  # the background check found the same again: one audit record per fault
        await self._write_audit_best_effort(
            actor_user_id=None,
            action="xray_startup_drift_degraded",
            entity_type=AuditEntityType.SYSTEM,
            entity_id=None,
            details={**details, "reason": reason, "backend_degraded": True},
        )

    def _fingerprint(self, value: str) -> str | None:
        if not value:
            return None
        return hashlib.sha256(value.encode("utf-8")).hexdigest()[:12]

    async def _startup_reconcile_key(self, key: VpnKey) -> bool:
        transport = self._key_transport(key)
        adapter = self._adapter_optional(transport)
        if adapter is None:
            logger.warning(
                "Xray startup reconcile skipped for key_id=%s: transport %s adapter unavailable",
                key.id,
                transport,
            )
            return False
        if key.status in {VpnKeyStatus.PENDING_APPLY, VpnKeyStatus.APPLY_FAILED}:
            client = adapter.find_client(uuid_value=key.uuid, email_label=key.email_label)
            if client is None:
                if key.status == VpnKeyStatus.PENDING_APPLY:
                    await self.vpn_keys.set_status(key.id, VpnKeyStatus.APPLY_FAILED, self.clock.now())
                    await self._write_audit_best_effort(
                        actor_user_id=None,
                        action="xray_startup_pending_apply_failed",
                        entity_type=AuditEntityType.VPN_KEY,
                        entity_id=key.id,
                        details={"client_present": False},
                    )
                    return True
                return False
            await self.vpn_keys.mark_active(key.id, self.clock.now())
            await self._write_audit_best_effort(
                actor_user_id=None,
                action="xray_startup_apply_recovered",
                entity_type=AuditEntityType.VPN_KEY,
                entity_id=key.id,
                details={"client_present": True, "previous_status": key.status.value},
            )
            return True

        if key.status == VpnKeyStatus.PENDING_REVOKE:
            await self._remove_xray_access(key)
            await self.vpn_keys.mark_revoked(key.id, key.revoked_by or key.deleted_by or key.created_by, self.clock.now())
            await self._write_audit_best_effort(
                actor_user_id=None,
                action="xray_startup_revoke_completed",
                entity_type=AuditEntityType.VPN_KEY,
                entity_id=key.id,
                details={},
            )
            return True

        if key.status in {VpnKeyStatus.PENDING_DELETE, VpnKeyStatus.DELETE_FAILED}:
            try:
                await self._remove_xray_access(key)
            except Exception:
                await self.vpn_keys.set_status(key.id, VpnKeyStatus.DELETE_FAILED, self.clock.now())
                raise
            await self.vpn_keys.hard_delete_with_stats(key.id, self.clock.now())
            await self._write_audit_best_effort(
                actor_user_id=None,
                action="xray_startup_delete_completed",
                entity_type=AuditEntityType.VPN_KEY,
                entity_id=key.id,
                details={"owner_user_id": key.owner_user_id, "previous_status": key.status.value, "hard_delete": True},
            )
            return True

        return False

    async def _write_startup_reconcile_failure_audit(self, key: VpnKey, error: Exception) -> None:
        if self.backend_health.mark_of(VpnKeyType.XRAY) is not None:
            return  # a repeated check of a known fault; the log has every one
        await self._write_audit_best_effort(
            actor_user_id=None,
            action="xray_startup_reconcile_failed",
            entity_type=AuditEntityType.VPN_KEY,
            entity_id=key.id,
            details={"status": key.status.value, "error": str(error)},
        )

    async def _write_audit_best_effort(
        self,
        *,
        actor_user_id: int | None,
        action: str,
        entity_type: AuditEntityType,
        entity_id: str | int | None,
        details: dict[str, object] | None = None,
    ) -> None:
        writer = getattr(self.audit, "write_best_effort", None)
        if writer is not None:
            await writer(
                actor_user_id=actor_user_id,
                action=action,
                entity_type=entity_type,
                entity_id=entity_id,
                details=details,
            )
            return
        try:
            await self.audit.write(
                actor_user_id=actor_user_id,
                action=action,
                entity_type=entity_type,
                entity_id=entity_id,
                details=details,
            )
        except Exception:
            logger.warning("Audit write failed after Xray operation: action=%s entity_id=%s", action, entity_id, exc_info=True)

    async def _unique_identity(self, prefix: str) -> tuple[str, str]:
        """Generate a (uuid, email_label) pair unique across keys, label prefixed.

        *prefix* encodes transport+profile (e.g. ``xray_tcp`` / ``xray_http_multi``)
        so the email itself carries the key's transport and profile.
        """
        for _ in range(5):
            uuid_value = self.ids.uuid4()
            email_label = self.ids.generated_key_name(prefix)
            by_uuid, by_label = await asyncio.gather(
                self.vpn_keys.find_by_uuid(uuid_value),
                self.vpn_keys.find_by_email_label(email_label),
            )
            if by_uuid is None and by_label is None:
                return uuid_value, email_label
        raise InvalidOperation("Не удалось сгенерировать уникальные Xray-идентификаторы", key="err_xray_no_unique_id")

    @staticmethod
    def _spx_suffix(spider_x: str | None) -> str:
        """Client-side spiderX (spx) query fragment, or "" when not set.

        Encoded with ``quote(value, safe="")`` per the XTLS convention so path
        separators become %2F. Emitted as ``&spx=`` and appended AFTER urlencode()
        so it keeps this exact encoding and stays before the ``#fragment``.
        Returns "" when *spider_x* is None so the parameter is omitted entirely
        (never a bare ``&spx=``).
        """
        if not spider_x:
            return ""
        return f"&spx={quote(spider_x, safe='')}"

    def _build_vless_link(
        self,
        uuid_value: str,
        short_id: str,
        name: str,
        fingerprint: str | None = None,
        transport: str = "tcp",
        profile: str = XHTTP_DEFAULT_PROFILE,
        spider_x: str | None = None,
        relay: str | None = None,
        flow: str | None = None,
        own_type: str | None = None,
    ) -> str:
        """Render a ``vless://`` link. *name* becomes the ``#fragment`` verbatim
        (callers pass :func:`services.key_naming.key_display_name`).

        *flow* is the key's own flow (:meth:`_key_flow`) — the value its client was
        written to the inbound with — so the link keeps matching the server after
        ``XRAY_FLOW`` changes. ``None`` falls back to ``XRAY_FLOW`` (a link that is
        not rendered for a stored key). XHTTP links never carry a flow.

        *relay* selects the host and nothing else: ``None`` keeps
        ``XRAY_PUBLIC_HOST``; an enabled relay gives its ``host`` (from the
        relays snapshot, i.e. the admin panel); a switched-off, deleted or unknown
        relay raises :class:`services.relay.RelayUnavailable`. Port, REALITY
        parameters, flow and the XHTTP path/mode/extra are identical either way —
        the relay forwards :443 1:1 into the same inbound.

        *own_type* is the code of the admin's own key type (services/key_types.py). THIS is where
        its settings come in, for the card, the QR and the subscription alike: its fingerprint
        and spiderX go before the key's, its mode and ``extra`` stand in place of the profile's;
        what it leaves «as usual» is what a key without a type gets. A type that is gone or
        damaged changes nothing: the link of its base.

        A fingerprint REALITY refuses never gets into a link, whoever chose it and whenever: the
        next one stands in — of the type, of the key (*fingerprint*), ``XRAY_FINGERPRINT``
        (utils/fingerprints.py). What is stored stays as it is.
        """
        http = self._normalize_transport(transport) == "http"
        base = f"xray_http_{self._normalize_profile(profile)}" if http else "xray_tcp"
        own = self.types.snapshot.serving(own_type, base)
        fp = link_fingerprint(own.text(FINGERPRINT) if own is not None else None, fingerprint, self.settings.xray_fingerprint)
        if own is not None:
            spider_x = own.text(SPIDER_X) or spider_x
        host = self._format_host(
            relay_link_host(self.relays.snapshot, relay, direct_host=self.settings.xray_public_host)
        )
        fragment = quote(name or "xray")
        if http:
            # VLESS XHTTP is a *hybrid* of the TCP link: it shares vless-in's
            # REALITY (pbk/sni/sid/fp) and rides the same public :443, differing
            # only in transport. In the fallback topology vless-in (:443) accepts
            # REALITY/TLS and forwards by path to the internal vless-xhttp-reality
            # inbound, which carries no REALITY of its own — so every REALITY
            # parameter comes from vless-in / settings, never from that inbound.
            # No flow (XHTTP clients must never carry xtls-rprx-vision).
            #
            # The transport profile (base/multi/antisib) sets the client `mode`
            # and the optional `extra` block. `extra` is carried as a single
            # percent-encoded JSON value via `extra=`; urlencode() encodes the
            # whole JSON string for us, and the compact JSON (no spaces) avoids
            # any `+`/space ambiguity. base emits no `extra` (regression-identical
            # to the pre-profile link).
            norm_profile = self._normalize_profile(profile)
            mode = own.text(MODE) if own is not None else _XHTTP_PROFILE_MODE.get(norm_profile)
            params = {
                "type": "xhttp",
                "security": "reality",
                "encryption": "none",
                "pbk": self.settings.xray_reality_public_key,
                "fp": fp,
                "sni": self.settings.xray_sni,
                "sid": short_id,
                "path": self.settings.xray_xhttp_path,
                "mode": mode or self.settings.xray_xhttp_mode,
            }
            extra = link_extra(own.settings) if own is not None else _XHTTP_PROFILE_EXTRA.get(norm_profile)
            if extra is not None:
                params["extra"] = json.dumps(extra, separators=(",", ":"), ensure_ascii=False)
            query = urlencode(params) + self._spx_suffix(spider_x)
            return f"vless://{uuid_value}@{host}:{self.settings.xray_public_port}?{query}#{fragment}"
        params = {
            # Always advertise type=tcp (not raw) for the widest client
            # compatibility; the server accepts both (raw is a synonym of tcp).
            "type": "tcp",
            "security": "reality",
            "encryption": "none",
            "pbk": self.settings.xray_reality_public_key,
            "fp": fp,
            "sni": self.settings.xray_sni,
            "sid": short_id,
        }
        tcp_flow = self.settings.xray_flow if flow is None else flow
        if tcp_flow:
            params["flow"] = tcp_flow
        query = urlencode(params) + self._spx_suffix(spider_x)
        return f"vless://{uuid_value}@{host}:{self.settings.xray_public_port}?{query}#{fragment}"

    def _format_host(self, host: str) -> str:
        if host.startswith("[") and host.endswith("]"):
            return host
        try:
            import ipaddress

            parsed = ipaddress.ip_address(host)
        except ValueError:
            return host
        if parsed.version == 6:
            return f"[{host}]"
        return host

    def connection_link(self, key: VpnKey, *, bundle_member: bool = False, now_unix: int | None = None) -> str:
        """Return the ``vless://`` URI for ``key`` — the string the user connects with.

        The single place that derives a key's link, shared by the config screen
        (which wraps it in ``<code>``) and the QR renderer, so the code a user scans
        and the text they can copy are the same string by construction rather than
        by two call sites agreeing. Rebuilt from the key's payload and the current
        server settings on every call, exactly as the config screen has always done
        — the ``link`` cached in ``public_payload`` can predate a settings change.

        *bundle_member* and *now_unix* go to :meth:`link_spider_x` unchanged; with
        the defaults (or rotation off) the link is the stored-spx link as before.
        A caller rendering the same key twice (text + QR) passes one *now_unix*.
        """
        uuid_value = str(key.payload.get("uuid") or key.uuid or "")
        short_id = str(key.payload.get("short_id") or key.public_payload.get("short_id") or "")
        fingerprint = str(key.payload.get("fingerprint")) if key.payload.get("fingerprint") else None
        return self._build_vless_link(
            uuid_value, short_id, self._single_name(key),
            fingerprint=fingerprint, transport=self._key_transport(key), profile=self._key_profile(key),
            spider_x=self.link_spider_x(key, bundle_member=bundle_member, now_unix=now_unix),
            relay=key.relay,
            flow=self._key_flow(key),
            own_type=key.own_type,
        )

    def _cache_link(self, public_payload: dict[str, object], key: VpnKey) -> None:
        """Put *key*'s link into *public_payload*, or take a stale one out when there is none now. A key
        of the admin's own type has none there: its settings are never written into a key."""
        public_payload.pop("link", None)
        if key.own_type is None:
            with contextlib.suppress(RelayUnavailable):
                public_payload["link"] = self.connection_link(key)

    def _single_name(self, key: VpnKey) -> str:
        """A single key's display name: the admin's template for its member (key templates),
        else :func:`services.key_naming.key_display_name` as before."""
        if self.single_names is None:
            return key_display_name(key, NameStyle.SINGLE, self.settings, self.relays.snapshot)
        return self.single_names.name(key, self.settings, self.relays.snapshot)

    def _key_flow(self, key: VpnKey) -> str:
        """The flow the key's client carries on the inbound — what its link must say.

        The same expression the startup reconcile re-adds a missing client with, so
        the link, the live client and a re-added client agree: the flow stored at
        creation, else today's ``XRAY_FLOW``; never one for an XHTTP key.
        """
        if self._key_transport(key) == "http":
            return ""
        return str(key.payload.get("flow") or self.settings.xray_flow or "")

    def _format_config(
        self,
        key: VpnKey,
        *,
        viewer_user_id: int | None = None,
        bundle_member: bool = False,
        now_unix: int | None = None,
    ) -> str:
        email_label = str(key.payload.get("email_label") or key.email_label or "")
        link = self.connection_link(key, bundle_member=bundle_member, now_unix=now_unix)
        visible_note = key_note_for_viewer(key, viewer_user_id) if viewer_user_id is not None else None
        return key_config_card(f"{key_type_label(key)} #{key.id}", key, link, label=email_label, note=visible_note)
