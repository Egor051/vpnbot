"""All-in-one subscription bundles — service layer.

A bundle is a parent row in ``key_bundles`` that owns several ordinary VPN keys
(its *children*), so one subscription URL can hand a client every protocol at
once. The bundle has NO backend of its own: every child is provisioned, revoked
and deleted through **the same per-protocol service path a standalone key uses**
(:class:`services.xray.XrayService`, :class:`services.hysteria.HysteriaService`).
That is deliberate — the children keep the existing ``xray_tcp_*`` /
``xray_http_*`` / ``hy2_*`` email-label scheme, so ``reconcile_email_labels``,
startup drift reconciliation and anomaly detection keep working with no changes.
The bundle's own ``bundle_*`` label is display-only.

This module only orchestrates those paths and keeps the parent row consistent
with them. ``SUBSCRIPTION_ENABLED`` gates every mutation so the flag has teeth
from the moment it exists.
"""

import asyncio
import logging
import sqlite3
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Iterable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from enum import StrEnum

from adapters.clock import ClockProvider
from adapters.id_generator import IdGenerator
from config.settings import Settings
from models.dto import KeyBundle, TelegramUserProfile, VpnKey
from models.enums import (
    ISSUED_KEY_STATUSES,
    AuditEntityType,
    KeyBundleKind,
    KeyBundleStatus,
    SuspendReason,
    UserRole,
    VpnKeyStatus,
    VpnKeyType,
)
from repositories.key_bundles import KeyBundleRepository
from repositories.key_templates import KeyTemplateRepository
from services.access_state import AccessGate
from services.audit import AuditService
from services.backend_health import BackendHealth
from services.errors import AccessDenied, InvalidOperation, NotFound
from services.hysteria import HysteriaService
from services.key_naming import XHTTP_PROFILES, key_member_name, key_slot_name
from services.key_templates import BundleTemplate, expand, own_code, own_member
from services.key_types import NO_TYPES, KeyTypeCatalog, KeyTypes
from services.notes import normalize_note
from services.protocol_availability import Protocol
from services.protocol_modules import ProtocolModulesService
from services.relay import MAIN_TITLE, RelayCatalog, RelaySnapshot, relay_available, server_protocol, server_title
from services.users import UserService
from services.xray import XrayService
from utils.fingerprints import usable
from utils.stages import OnStage, nobody

logger = logging.getLogger(__name__)

# Bundle statuses a revoke may start from. PENDING_REVOKE is included so a revoke
# that failed partway (bundle left pending) can simply be retried.
BUNDLE_REVOCABLE_STATUSES: tuple[KeyBundleStatus, ...] = (
    KeyBundleStatus.ACTIVE,
    KeyBundleStatus.PENDING_REVOKE,
)
# Bundle statuses a delete may start from — everything except DELETED (whose row
# is already gone). DELETE_FAILED is included so a failed delete is retryable.
BUNDLE_DELETABLE_STATUSES: tuple[KeyBundleStatus, ...] = (
    KeyBundleStatus.ACTIVE,
    KeyBundleStatus.PENDING_REVOKE,
    KeyBundleStatus.REVOKED,
    KeyBundleStatus.PENDING_DELETE,
    KeyBundleStatus.DELETE_FAILED,
)


@dataclass(frozen=True, slots=True)
class BundleMember:
    """One child key an all-in-one bundle provisions.

    ``transport``/``xhttp_profile`` are meaningful only for :attr:`VpnKeyType.XRAY`
    and are passed straight through to the existing Xray create path, which
    derives the email-label prefix from them.

    ``relay`` names the L4 relay a member's link points at (``None`` = direct).
    A relay member is the same protocol member as its direct twin — same create
    path, same label prefix, same preference circle — provisioned with the
    relay attribute set.

    ``own_type`` is the code of the admin's own key type (services/key_types.py) on this very
    protocol, transport and profile; ``None`` = a factory key.
    """

    key_type: VpnKeyType
    transport: str = "tcp"
    xhttp_profile: str = "base"
    relay: str | None = None
    own_type: str | None = None

    @property
    def protocol_module(self) -> str:
        """Name of this member's protocol module in ``protocol_modules``."""
        return self.key_type.value


def _direct_members(kind: KeyBundleKind) -> tuple[BundleMember, ...]:
    """The direct members of a bundle of *kind*, in serving order."""
    if kind is KeyBundleKind.BASIC:
        return (
            BundleMember(VpnKeyType.XRAY, transport="tcp", xhttp_profile="base"),
            BundleMember(VpnKeyType.HYSTERIA2),
        )
    return (
        BundleMember(VpnKeyType.XRAY, transport="tcp", xhttp_profile="base"),
        BundleMember(VpnKeyType.HYSTERIA2),
        *(
            BundleMember(VpnKeyType.XRAY, transport="http", xhttp_profile=profile)
            for profile in XHTTP_PROFILES
        ),
    )


def bundle_composition(
    kind: KeyBundleKind = KeyBundleKind.EXTENDED, *, relays: Sequence[str] = ()
) -> tuple[BundleMember, ...]:
    """THE seam: every child key an all-in-one bundle may contain, in order.

    This is the single point where the bundle's composition — and the order the
    subscription presents it in — is decided:

    * **extended** — VLESS TCP and Hysteria2 first, then the VLESS XHTTP
      profiles from the fastest (``base``) to the slowest (``antisib``): sorted by
      how good a connection the member usually gives;
    * **basic** — VLESS TCP, then Hysteria2.

    *relays* names the relays new bundles get members through, in relay order
    (``relays.id``) — the caller passes the relays that are enabled AND marked
    «в подписках». For each of them the same members follow once more as relay
    members, in groups: every direct member first, then every member through
    relay #1, then through relay #2, and so on, each group in the order above
    (basic: 2 per group, extended: 5). Availability (a backend switched off in
    ``.env`` or via the protocol-module toggle) is filtered on top of it by
    :meth:`KeyBundleService._resolve_composition`. Any future divergence belongs
    HERE and nowhere else — never as scattered ``if``s along the provisioning path.

    Deliberately excluded:

    * **AWG** — WireGuard configs do not ride a base64 v2ray subscription at all.
    * **SOCKS5 / MTProto** — a different entity (``ProxyAccess``), and MTProto is
      not even a v2ray link format.
    """
    direct = _direct_members(kind)
    return (
        *direct,
        *(
            BundleMember(member.key_type, member.transport, member.xhttp_profile, relay=relay)
            for relay in relays
            for member in direct
        ),
    )


def member_of(name: str, relay: str | None = None) -> BundleMember:
    """The composition member of a template's member name (services/key_templates.MEMBERS)."""
    if name == "xray_tcp":
        return BundleMember(VpnKeyType.XRAY, transport="tcp", xhttp_profile="base", relay=relay)
    if name.startswith("xray_http_") and name.removeprefix("xray_http_") in XHTTP_PROFILES:
        return BundleMember(VpnKeyType.XRAY, transport="http", xhttp_profile=name.removeprefix("xray_http_"), relay=relay)
    if name == "hysteria2":
        return BundleMember(VpnKeyType.HYSTERIA2, relay=relay)
    raise ValueError(f"not a bundle member: {name!r}")


def template_composition(
    template: BundleTemplate, relays: Sequence[str], locations: Mapping[str, str | None] | None = None,
    types: KeyTypes = NO_TYPES,
) -> tuple[BundleMember, ...]:
    """The members an admin's template asks for, in its order (services/key_templates.expand):
    *relays* are the relays enabled and «в подписках», *types* the admin's own key types. A factory
    template expands to exactly :func:`bundle_composition` of its kind (tests/test_key_templates.py).
    A type that is gone gives no key: there is nothing to issue one with."""
    found = []
    for slot in expand(template.members, relays, locations, template.order):
        base = types.base(slot.member)
        if base is None:
            logger.warning("template_id=%s asks for a key type that is not there: %s", template.id, slot.member)
            continue
        found.append(replace(member_of(base, slot.relay), own_type=own_code(slot.member)))
    return tuple(found)


def member_protocol(member: BundleMember) -> Protocol:
    """The availability switch a composition member depends on.

    The same mapping :meth:`KeyBundleService._member_enabled` applies on the
    provisioning path (a VLESS XHTTP member needs XHTTP on top of Xray), stated as
    a :class:`~services.protocol_availability.Protocol` so the texts describing a
    bundle can filter the composition exactly the way creating one does.
    """
    if member.key_type is VpnKeyType.XRAY:
        return Protocol.XHTTP if member.transport == "http" else Protocol.XRAY
    if member.key_type is VpnKeyType.HYSTERIA2:
        return Protocol.HYSTERIA2
    raise ValueError(f"not a bundle member type: {member.key_type}")


def available_composition(
    kind: KeyBundleKind, available: Collection[Protocol]
) -> tuple[BundleMember, ...]:
    """The direct members of a *kind* bundle whose protocol is available right now.

    :func:`bundle_composition` filtered by availability — what describing a bundle
    (the kind screen, the help text, whether to offer All-in-One at all) is built
    from, so no text keeps a hard-coded member list of its own. Relay members are
    left out: they repeat the direct ones and add no protocol.
    """
    return tuple(member for member in bundle_composition(kind) if member_protocol(member) in available)


def member_name(member: BundleMember) -> str:
    """Stable, human-readable identifier of one composition member.

    The same vocabulary the audit trail records (``xray_tcp`` / ``xray_http_base``
    / ``hysteria2``), and the join key between the composition seam above and the
    per-member presentation the subscription renderer applies.

    This is the BASE of a member of the admin's own type; what a subscription tells its
    keys from each other by is :func:`member_slot_name`.
    """
    if member.key_type is VpnKeyType.XRAY:
        if member.transport == "http":
            return f"xray_http_{member.xhttp_profile}"
        return "xray_tcp"
    return member.key_type.value


def member_slot_name(member: BundleMember) -> str:
    """The slot a member takes on its server: ``own:<code>`` for one of the admin's own type,
    else :func:`member_name`. Of a provisioned key — services/key_naming.key_slot_name."""
    return own_member(member.own_type) if member.own_type is not None else member_name(member)


def member_audit_name(member: BundleMember) -> str:
    """:func:`member_slot_name` plus ``_relay`` (and the relay's name) for a relay member.

    What the audit trail records in ``included``/``skipped``: with relay members a
    bare member name would list ``xray_tcp`` several times and lose which one was
    which — and with several relays, through which relay.
    """
    name = member_slot_name(member)
    return f"{name}_relay_{member.relay}" if member.relay is not None else name


def subscription_member_order() -> tuple[str, ...]:
    """Member names in the order a subscription must list them (within a group).

    Derived from :func:`bundle_composition` rather than restated, so the order a
    bundle is *provisioned* in and the order its subscription is *served* in cannot
    drift apart. The renderer sorts by this instead of trusting child ``id`` order,
    which would leave bundles created before an order change stuck on the old one.
    The basic composition is a prefix-ordered subset of the extended one, so this
    one list ranks both kinds.
    """
    return tuple(member_name(member) for member in bundle_composition(KeyBundleKind.EXTENDED))


def subscription_sort_key(key: VpnKey, relays: RelaySnapshot) -> tuple[int, int, int]:
    """Sort key placing a provisioned child where the subscription serves it.

    Direct children first, then the children of relay #1, relay #2, … in relay
    order (``relays.id``, via :meth:`RelaySnapshot.group_of`); inside each group
    the composition order (:func:`subscription_member_order`), ties broken by id.
    An unknown member (a protocol a future migration added before this list
    learned about it) sorts to the end of its group instead of being dropped, and
    a child of a relay *relays* does not know sorts after every known relay.
    Shared by the subscription renderer and the bot's «Состав» preview, so the two
    cannot disagree.
    """
    order = subscription_member_order()
    name = key_member_name(key)
    rank = order.index(name) if name in order else len(order)
    return (relays.group_of(key.relay), rank, key.id)


def template_order(
    template: BundleTemplate, keys: Iterable[VpnKey], relays: RelaySnapshot
) -> tuple[tuple[VpnKey, ...], dict[tuple[str, str | None], str | None]]:
    """*keys* in the order *template* serves them, and {:func:`child_slot`: name template}.

    An untouched seeded template (:attr:`BundleTemplate.factory`): the seam's order under the
    kind's names — what its subscriptions served before templates. Any other: the template's
    slot order (services/key_templates.expand, :attr:`BundleTemplate.order`); a child the
    template does not name (its member was removed, its relay left «в подписках») follows, in the seam's
    order, under the kind's name. Shared by the subscription renderer and the question a
    template's save asks (services/key_templates_admin.py), so the two cannot disagree.
    """
    if template.factory is not None:
        return tuple(sorted(keys, key=lambda key: subscription_sort_key(key, relays))), {}
    slots = expand(template.members, [relay.name for relay in relays.for_subscriptions], relays.locations, template.order)
    position = {(slot.member, slot.relay): i for i, slot in enumerate(slots)}
    names = {(slot.member, slot.relay): slot.name for slot in slots}
    ordered = sorted(
        keys, key=lambda key: (position.get(child_slot(key), len(position)), subscription_sort_key(key, relays)))
    return tuple(ordered), names


@dataclass(frozen=True, slots=True)
class ServedChildren:
    """What a subscription serves of its children — see :func:`served_children`."""

    # The children whose links the subscription serves, in its order.
    keys: tuple[VpnKey, ...]
    # Active children left out because their relay is switched off, deleted or unknown.
    relay_off: tuple[VpnKey, ...] = ()
    # The servers' policies leave nothing of it, so it is served in spite of them rather
    # than empty (fail-open).
    fail_open: bool = False


def served_children(template_id: int | None, keys: Iterable[VpnKey], relays: RelaySnapshot) -> ServedChildren:
    """THE answer to «which children does this subscription serve, in which order».

    The subscription endpoint renders exactly these (subscription_server/render.py)
    and the bundle's card lists exactly these under «Состав» (bot/bundles.py) — one
    function, so the card can never show a key the subscription does not hand out,
    or miss one it does.

    * Only ACTIVE children, in the composition seam's order (:func:`subscription_sort_key`).
    * A child whose relay is switched off, deleted or unknown is left out
      (``relay_off``): its link would need a host the bot refuses to invent.
    * A child the policy of its server does not serve (docs/servers.md) is left out: the
      server is not «в подписках», is closed, is hidden in the subscription's template
      (*template_id*) or has the protocol switched off. Fail-open: when that would leave
      nothing, the subscription is served in spite of the policies (``fail_open``), the keys
      of a closed server only when there is nothing else — an empty subscription would 404
      and leave the client with nothing.
    """
    ordered = sorted(
        (key for key in keys if key.status is VpnKeyStatus.ACTIVE),
        key=lambda key: subscription_sort_key(key, relays),
    )
    servable: list[VpnKey] = []
    relay_off: list[VpnKey] = []
    for key in ordered:
        if key.relay is not None and not relay_available(relays, key.relay):
            relay_off.append(key)
        else:
            servable.append(key)
    visible = [key for key in servable if policy_serves(relays, key, template_id)]
    if visible or not servable:
        return ServedChildren(tuple(visible), tuple(relay_off))
    spared = [key for key in servable if not relays.policy(key.relay).closed_for_subs]
    return ServedChildren(tuple(spared or servable), tuple(relay_off), fail_open=True)


def policy_serves(relays: RelaySnapshot, key: VpnKey, template_id: int | None) -> bool:
    """Whether the policy of *key*'s server serves it in a subscription of *template_id*."""
    return relays.policy(key.relay).serves(server_protocol(key_member_name(key)), template_id)


def child_audit_name(key: VpnKey) -> str:
    """:func:`member_audit_name` of a provisioned child — the same vocabulary.

    Lets a reconcile plan name the children it removes exactly as it names the
    members it adds, so «create xray_tcp_relay_ru1 / delete xray_http_base» reads
    as one list.
    """
    name = key_slot_name(key)
    return f"{name}_relay_{key.relay}" if key.relay is not None else name


def _member_slot(member: BundleMember) -> tuple[str, str | None]:
    """The (slot name, relay) pair a composition member occupies."""
    return member_slot_name(member), member.relay


def child_slot(key: VpnKey) -> tuple[str, str | None]:
    """The (slot name, relay) pair a provisioned child occupies: one key of a subscription each.
    A template names, orders and asks for keys by it."""
    return key_slot_name(key), key.relay


# Key types a bundle may hold — the ones _provision_child/_delete_child handle.
_BUNDLE_CHILD_TYPES = frozenset({VpnKeyType.XRAY, VpnKeyType.HYSTERIA2})
# A child in one of these was being removed and the removal did not finish (a
# failed delete, or a failed reconcile rollback): it was meant to go, so a
# reconcile finishes the removal wherever it sits instead of skipping the bundle.
_REMOVAL_STATUSES = frozenset({VpnKeyStatus.PENDING_DELETE, VpnKeyStatus.DELETE_FAILED})


class ReconcileOutcome(StrEnum):
    """What :meth:`KeyBundleService.reconcile_composition` did to one bundle."""

    # Already the target composition and kind; nothing written.
    NOOP = "noop"
    # dry_run: the plan has changes; nothing written.
    PLANNED = "planned"
    # Every create, delete and the kind update went through.
    APPLIED = "applied"
    # Not touched at all; ``skip_reason`` says why.
    SKIPPED = "skipped"
    # A create failed; what this call created was rolled back, the bundle is as
    # it was (``rollback_failed_key_ids`` lists anything the unwind could not
    # remove).
    FAILED = "failed"
    # Every create went through, then a delete failed; the kind was not changed.
    # A re-run finishes the job.
    PARTIAL = "partial"


class ReconcileSkipReason(StrEnum):
    """Why a bundle was left untouched by a reconcile."""

    NOT_ACTIVE = "not_active"
    # The target composition is empty: every member's backend is switched off.
    NO_MEMBERS = "no_members"
    # A child of a protocol a bundle cannot hold (only VLESS / Hysteria2 can).
    UNSUPPORTED_CHILD = "unsupported_child"
    # No active child at all (e.g. every child expired) — nothing to take the
    # expiry and fingerprint from.
    NO_ACTIVE_CHILDREN = "no_active_children"
    # Two active children occupy the same member slot.
    DUPLICATE_MEMBER = "duplicate_member"
    # The active children do not share one expires_at.
    MIXED_EXPIRY = "mixed_expiry"
    # The shared expires_at has already passed.
    EXPIRED = "expired"
    # Some of its keys are suspended (docs/access-limits.md): they are whole and return by
    # themselves, so nothing is added to the bundle or taken from it meanwhile.
    SUSPENDED = "suspended"
    # A child of a target member is not active and not being removed (revoked,
    # failed to apply, …).
    INACTIVE_CHILD = "inactive_child"
    BACKEND_DEGRADED = "backend_degraded"
    # Removing a relay's members would leave the bundle with no active child at
    # all (its other children were revoked one by one): the subscription would
    # start answering 404, so the bundle is left as it is.
    WOULD_EMPTY = "would_empty"


class ServerMembersAction(StrEnum):
    """What :meth:`KeyBundleService.reconcile_server_members` does with one server's members."""

    # Create the server's missing members in every active bundle.
    ADD = "add"
    # Remove every member of the server from every active bundle.
    REMOVE = "remove"


@dataclass(frozen=True, slots=True)
class ReconcileResult:
    """The plan for — or the outcome of — reconciling one bundle.

    ``to_create`` / ``to_delete`` are :func:`member_audit_name` values: the
    members missing from the bundle and the children outside the target. With
    ``dry_run`` they are the plan; otherwise what was attempted. ``created_key_ids``
    / ``deleted_key_ids`` are what actually happened. ``kind_after`` is the kind
    the bundle has after the call (for a dry run: would have).
    """

    bundle_id: int
    display_no: int
    outcome: ReconcileOutcome
    kind_before: KeyBundleKind | None = None
    kind_after: KeyBundleKind | None = None
    to_create: tuple[str, ...] = ()
    to_delete: tuple[str, ...] = ()
    created_key_ids: tuple[int, ...] = ()
    deleted_key_ids: tuple[int, ...] = ()
    rollback_failed_key_ids: tuple[int, ...] = ()
    skip_reason: ReconcileSkipReason | None = None
    anomalies: tuple[str, ...] = ()
    error: Exception | None = field(default=None, compare=False)

    @property
    def kind_changes(self) -> bool:
        return self.kind_before is not None and self.kind_after is not None and self.kind_before != self.kind_after


@dataclass(frozen=True, slots=True)
class ReconcileSummary:
    """Results of reconciling every active bundle, in bundle id order."""

    results: tuple[ReconcileResult, ...]
    # Active bundles the run did not reach because it was asked to stop.
    remaining: int = 0

    def with_outcome(self, *outcomes: ReconcileOutcome) -> tuple[ReconcileResult, ...]:
        return tuple(result for result in self.results if result.outcome in outcomes)

    @property
    def keys_to_create(self) -> int:
        return sum(len(result.to_create) for result in self.with_outcome(ReconcileOutcome.PLANNED))

    @property
    def keys_to_delete(self) -> int:
        return sum(len(result.to_delete) for result in self.with_outcome(ReconcileOutcome.PLANNED))

    @property
    def kind_changes(self) -> int:
        return sum(1 for result in self.with_outcome(ReconcileOutcome.PLANNED) if result.kind_changes)

    @property
    def keys_created(self) -> int:
        return sum(len(result.created_key_ids) for result in self.results if result.outcome is not ReconcileOutcome.FAILED)

    @property
    def keys_deleted(self) -> int:
        return sum(len(result.deleted_key_ids) for result in self.results)


def _bundle_fingerprint(active: list[VpnKey], relays: RelaySnapshot) -> str | None:
    """The TLS fingerprint a new VLESS child of this bundle should get.

    Taken from the existing VLESS children in serving order (the direct TCP one
    first): :meth:`KeyBundleService.change_fingerprint` stamps them all with one
    value, and creation does too. ``None`` — no VLESS child, or one that never
    had a fingerprint or has one that is gone (utils/fingerprints.py) — keeps the
    global ``XRAY_FINGERPRINT`` default.
    """
    for key in sorted(active, key=lambda key: subscription_sort_key(key, relays)):
        if key.key_type is VpnKeyType.XRAY and (name := usable(key.payload.get("fingerprint"))) is not None:
            return name
    return None


@dataclass(frozen=True, slots=True)
class _ReconcilePlan:
    kind_after: KeyBundleKind
    create: tuple[BundleMember, ...]
    delete: tuple[VpnKey, ...]
    expires_at: str | None
    fingerprint: str | None
    # A scoped reconcile (one relay's members) names its relay and action here;
    # merged into every audit record the apply writes.
    scope: tuple[tuple[str, str], ...] = ()
    # The audit action of a successful apply.
    applied_action: str = "key_bundle_composition_reconciled"
    # The template the bundle points at afterwards (key templates); None: unchanged.
    template_after: int | None = None


def _skipped_result(
    bundle: KeyBundle, reason: ReconcileSkipReason, anomalies: tuple[str, ...] = ()
) -> ReconcileResult:
    """A SKIPPED result: the bundle is left untouched, *reason* says why."""
    return ReconcileResult(
        bundle_id=bundle.id,
        display_no=bundle.display_no,
        outcome=ReconcileOutcome.SKIPPED,
        kind_before=bundle.kind,
        kind_after=bundle.kind,
        skip_reason=reason,
        anomalies=anomalies,
    )


def _suspended_result(bundle: KeyBundle, children: Iterable[VpnKey]) -> ReconcileResult | None:
    """Why *bundle* is left as it is while keys of it are suspended; None: none is."""
    suspended = [key for key in children if key.status is VpnKeyStatus.SUSPENDED]
    if not suspended:
        return None
    over = all(key.suspend_reason == SuspendReason.EXPIRED for key in suspended)
    return _skipped_result(
        bundle, ReconcileSkipReason.EXPIRED if over else ReconcileSkipReason.SUSPENDED,
        tuple(f"{child_audit_name(key)}#{key.id}: {key.suspend_reason}" for key in suspended),
    )


def _noop_result(bundle: KeyBundle) -> ReconcileResult:
    return ReconcileResult(
        bundle_id=bundle.id,
        display_no=bundle.display_no,
        outcome=ReconcileOutcome.NOOP,
        kind_before=bundle.kind,
        kind_after=bundle.kind,
    )


def _planned_result(bundle: KeyBundle, plan: _ReconcilePlan) -> ReconcileResult:
    """The dry-run answer: what applying *plan* would do, nothing written."""
    return ReconcileResult(
        bundle_id=bundle.id,
        display_no=bundle.display_no,
        outcome=ReconcileOutcome.PLANNED,
        kind_before=bundle.kind,
        kind_after=plan.kind_after,
        to_create=tuple(member_audit_name(member) for member in plan.create),
        to_delete=tuple(child_audit_name(key) for key in plan.delete),
    )


@dataclass(frozen=True, slots=True)
class KeyBundleCreateResult:
    """Outcome of a successful bundle creation.

    ``included``/``skipped`` record the composition actually provisioned versus
    the members whose backend was switched off, so the caller (and the audit
    trail) can see exactly what went into the bundle.
    """

    bundle: KeyBundle
    keys: tuple[VpnKey, ...]
    included: tuple[BundleMember, ...]
    skipped: tuple[BundleMember, ...]


class KeyBundleService:
    """Create / revoke / delete all-in-one subscription bundles.

    Partial-provisioning policy (see the PR description):

    * a backend switched **off** (``.env`` flag or protocol-module toggle) is
      skipped silently — a missing protocol is a normal, expected state here;
    * a backend that is **on but degraded** aborts the whole creation. A bundle
      that silently lacks Hysteria2 because of a thirty-second blip is defective
      forever (nobody tops it up later), whereas an aborted creation is something
      the user simply retries.
    """

    def __init__(
        self,
        *,
        bundles: KeyBundleRepository,
        users: UserService,
        xray: XrayService,
        hysteria: HysteriaService,
        modules: ProtocolModulesService,
        settings: Settings,
        clock: ClockProvider,
        ids: IdGenerator,
        audit: AuditService,
        backend_health: BackendHealth | None = None,
        relays: RelayCatalog | None = None,
        templates: KeyTemplateRepository | None = None,
        types: KeyTypeCatalog | None = None,
    ) -> None:
        self.bundles = bundles
        # The admin's own key types a template may ask for (docs/key-types.md).
        self.types = types if types is not None else KeyTypeCatalog()
        # The subscription templates (docs/key-templates.md); None: the two kinds only.
        self.templates = templates
        # Which relays new bundles get members through (enabled + «в подписках»).
        self.relays = relays if relays is not None else RelayCatalog()
        self.users = users
        self.xray = xray
        self.hysteria = hysteria
        self.modules = modules
        self.settings = settings
        self.clock = clock
        self.ids = ids
        self.audit = audit
        self.backend_health = backend_health or BackendHealth()
        # Serialises whole-bundle operations. Always the OUTERMOST lock: the child
        # services take their own per-user and per-backend locks underneath, and
        # whoever else needs it (:meth:`still`) takes it first, so no cycle is possible.
        self._lock = asyncio.Lock()
        # Whether the person is stopped (services/access_state.py): asked before anything new is issued.
        self.access: AccessGate | None = None

    @asynccontextmanager
    async def still(self) -> AsyncIterator[None]:
        """No bundle operation runs until the block ends: no key is on its way into a
        subscription (services/servers.py)."""
        async with self._lock:
            yield

    async def settle(self) -> None:
        """Wait until the bundle operation that is running now, if any, is over: what starts
        after it sees the policies as they are now."""
        async with self.still():
            pass

    @asynccontextmanager
    async def composition(self, bundle_id: int) -> AsyncIterator[tuple[KeyBundle, tuple[VpnKey, ...]]]:
        """An active bundle and its keys, active or suspended, in the seam's order, held still: no
        other operation on a bundle runs until the block ends. For the superadmin's template of one
        subscription (services/key_templates_admin.py), which checks the right itself."""
        self._require_enabled()
        async with self._lock:
            bundle = await self._get_bundle(bundle_id)
            if bundle.status is not KeyBundleStatus.ACTIVE:
                raise InvalidOperation("bundle is not active", key="tpl_err_personal_empty")
            keys = [key for key in await self.bundles.list_keys_of_bundle(bundle.id) if key.status in ISSUED_KEY_STATUSES]
            yield bundle, tuple(sorted(keys, key=lambda key: subscription_sort_key(key, self.relays.snapshot)))

    # ── creation ──────────────────────────────────────────────────────

    async def create_bundle(
        self,
        actor_user_id: int,
        owner: TelegramUserProfile,
        note: str | None = None,
        *,
        expires_at: str | None = None,
        allow_pending_owner: bool = False,
        fingerprint: str | None = None,
        kind: KeyBundleKind = KeyBundleKind.EXTENDED,
        template_id: int | None = None,
        on_stage: OnStage = nobody,
    ) -> KeyBundleCreateResult:
        """Provision one child key per available protocol under a single bundle.

        *kind* picks the composition (:func:`bundle_composition`) and is stored on
        the bundle row, where the subscription renderer reads it to choose the
        naming rule. Only the admin reconcile (:meth:`reconcile_composition`) may
        change it later.

        Atomic from the caller's point of view: either every included child is
        live and attached, or nothing is left behind on the backends or in the DB.
        All children share the same *expires_at* so they expire together and the
        key-expiry job needs no bundle awareness at all.

        *fingerprint* is applied to every Xray child (Hysteria2 has no such
        setting), so one subscription speaks with one TLS fingerprint instead of
        four children silently taking the global ``XRAY_FINGERPRINT`` default.
        ``None`` keeps exactly that old behaviour. The value is validated by the
        caller against ``VALID_FINGERPRINTS``, the same contract the single-key
        create path uses. *on_stage*: ``create``, the keys counted.
        """
        self._require_enabled()
        template = await self._template(template_id)
        if template is None and self.templates is not None:
            # No template asked for: the seeded one of the kind as it is NOW (the row will
            # point at it), or the bare kind once the admin has deleted it.
            template = await self.templates.get_by_slug(KeyBundleKind(kind).value)
        kind = KeyBundleKind(template.kind) if template is not None else KeyBundleKind(kind)
        clean_note = normalize_note(note)
        async with self._lock:
            included, skipped = await self._resolve_composition(kind, template)
            if not included:
                raise InvalidOperation(
                    "Нет включённых протоколов для all-in-one подписки",
                    key="err_bundle_no_backends",
                )
            # Degraded check BEFORE anything is written: an enabled-but-degraded
            # backend aborts the whole creation rather than silently shrinking the
            # bundle. dict.fromkeys keeps the order stable and de-duplicates the
            # four Xray members down to one check.
            for backend in dict.fromkeys(member.key_type for member in included):
                self.backend_health.require_mutation_allowed(backend)
            await self._ensure_can_create(
                actor_user_id, owner.telegram_user_id, allow_pending_owner=allow_pending_owner
            )

            bundle = await self._create_bundle_row(
                owner.telegram_user_id, clean_note, kind, template.id if template is not None else None
            )
            created: list[VpnKey] = []
            try:
                for member in included:
                    on_stage("create", len(created), len(included))
                    key = await self._provision_child(
                        actor_user_id,
                        owner,
                        member,
                        note=clean_note,
                        expires_at=expires_at,
                        allow_pending_owner=allow_pending_owner,
                        fingerprint=fingerprint,
                    )
                    # Recorded before the attach, so a failed attach is unwound too —
                    # the child is already live on its backend at this point.
                    created.append(key)
                    await self.bundles.attach_key_to_bundle(key.id, bundle.id, self.clock.now())
            except BaseException as exc:
                # BaseException: a create cancelled mid-way (bot shutdown) is unwound
                # as well, and shielded so a second cancel cannot cut the unwind short.
                await asyncio.shield(self._rollback_partial_bundle(actor_user_id, bundle, created, exc))
                raise

            await self._write_audit_best_effort(
                actor_user_id=actor_user_id,
                action="key_bundle_created",
                entity_id=bundle.id,
                details={
                    "owner_user_id": owner.telegram_user_id,
                    "label": bundle.label,
                    "kind": kind.value,
                    "template_id": bundle.template_id,
                    "expires_at": expires_at,
                    "fingerprint": fingerprint,
                    "key_ids": [key.id for key in created],
                    "included": [member_audit_name(member) for member in included],
                    "skipped": [member_audit_name(member) for member in skipped],
                },
            )
            return KeyBundleCreateResult(
                bundle=await self._get_bundle(bundle.id),
                keys=tuple(created),
                included=included,
                skipped=skipped,
            )

    # ── revocation ────────────────────────────────────────────────────

    async def revoke_bundle(self, actor_user_id: int, bundle_id: int, *, on_stage: OnStage = nobody) -> KeyBundle:
        """Revoke every child through its normal path, then retire the bundle.

        The subscription token is rotated as well. That is defence in depth: even
        if a later subscription-endpoint change mis-reads the bundle status, the
        sub-URL the user already holds is dead because its token no longer
        resolves. The rotation happens even when a child revoke failed — the URL
        must die regardless. *on_stage*: ``revoke``, the keys counted.
        """
        self._require_enabled()
        async with self._lock:
            bundle = await self._get_bundle_for_manage(actor_user_id, bundle_id)
            if bundle.status in {KeyBundleStatus.REVOKED, KeyBundleStatus.DELETED}:
                return bundle
            if bundle.status not in BUNDLE_REVOCABLE_STATUSES:
                raise InvalidOperation(
                    "Отозвать можно только активную подписку", key="err_bundle_revoke_active_only"
                )
            await self.bundles.set_status(
                bundle_id,
                KeyBundleStatus.PENDING_REVOKE,
                self.clock.now(),
                allowed_from_statuses=BUNDLE_REVOCABLE_STATUSES,
            )

            revoked_ids: list[int] = []
            errors: list[tuple[int, Exception]] = []
            children = await self.bundles.list_keys_of_bundle(bundle_id)
            for number, key in enumerate(children):
                on_stage("revoke", number, len(children))
                try:
                    await self._revoke_child(actor_user_id, key)
                    revoked_ids.append(key.id)
                except Exception as exc:
                    errors.append((key.id, exc))
                    logger.warning(
                        "Не удалось отозвать ключ key_id=%s бандла bundle_id=%s", key.id, bundle_id, exc_info=True
                    )
            rotated = await self._rotate_token_best_effort(bundle_id)

            if errors:
                await self._write_audit_best_effort(
                    actor_user_id=actor_user_id,
                    action="key_bundle_revoke_failed",
                    entity_id=bundle_id,
                    details={
                        "revoked_key_ids": revoked_ids,
                        "failed_key_ids": [key_id for key_id, _ in errors],
                        "token_rotated": rotated,
                    },
                )
                # The bundle stays PENDING_REVOKE so a retry is possible; the token
                # is already dead, so no live sub-URL survives this state.
                raise InvalidOperation(
                    f"Не удалось отозвать все ключи подписки: {len(errors)} из {len(revoked_ids) + len(errors)}",
                    key="err_bundle_revoke_partial",
                ) from errors[0][1]

            await self.bundles.set_status(bundle_id, KeyBundleStatus.REVOKED, self.clock.now())
            await self._write_audit_best_effort(
                actor_user_id=actor_user_id,
                action="key_bundle_revoked",
                entity_id=bundle_id,
                details={"revoked_key_ids": revoked_ids, "token_rotated": rotated},
            )
            return await self._get_bundle(bundle_id)

    # ── fingerprint ───────────────────────────────────────────────────

    async def change_fingerprint(
        self, actor_user_id: int, bundle_id: int, fingerprint: str
    ) -> tuple[KeyBundle, int]:
        """Re-stamp every VLESS child of a bundle with one TLS fingerprint.

        The single-key screen has been able to change a fingerprint since the
        setting existed; a subscription could only choose one at creation time and
        was then stuck with it. This closes that gap through the very same
        per-key path (:meth:`services.xray.XrayService.change_fingerprint`), so a
        child re-stamped here is indistinguishable from one re-stamped on its own
        screen — including the per-key audit entry each one writes.

        Hysteria2 has no TLS fingerprint knob and is skipped, exactly as it is on
        the create path. Returns the refreshed bundle and how many children were
        actually re-stamped.

        Not atomic, and deliberately so: the change is a pure payload/link rewrite
        with nothing applied to a backend, so a failure part-way leaves some
        children on the new fingerprint and the rest on the old — every one of them
        still a working key. Rolling the successful ones back would mean a second
        write that can fail in exactly the same way. The error names how many were
        changed instead, and a retry is idempotent.
        """
        self._require_enabled()
        async with self._lock:
            bundle = await self._get_bundle_for_manage(actor_user_id, bundle_id)
            if bundle.status is not KeyBundleStatus.ACTIVE:
                raise InvalidOperation(
                    "Fingerprint можно изменить только у активной подписки",
                    key="err_bundle_fp_active_only",
                )
            targets = [
                key
                for key in await self.bundles.list_keys_of_bundle(bundle_id)
                if key.key_type is VpnKeyType.XRAY and key.status in ISSUED_KEY_STATUSES
            ]
            if not targets:
                raise InvalidOperation(
                    "В подписке нет активных VLESS-ключей", key="err_bundle_no_vless"
                )

            changed: list[int] = []
            for key in targets:
                try:
                    await self.xray.change_fingerprint(actor_user_id, key.id, fingerprint)
                except Exception as exc:
                    await self._write_audit_best_effort(
                        actor_user_id=actor_user_id,
                        action="key_bundle_fingerprint_failed",
                        entity_id=bundle_id,
                        details={
                            "fingerprint": fingerprint,
                            "changed_key_ids": changed,
                            "failed_key_id": key.id,
                            "error_type": type(exc).__name__,
                        },
                    )
                    raise InvalidOperation(
                        f"Fingerprint изменён только у {len(changed)} из {len(targets)} ключей подписки",
                        key="err_bundle_fp_partial",
                    ) from exc
                changed.append(key.id)

            await self._write_audit_best_effort(
                actor_user_id=actor_user_id,
                action="key_bundle_fingerprint_changed",
                entity_id=bundle_id,
                details={"fingerprint": fingerprint, "key_ids": changed},
            )
            return await self._get_bundle(bundle_id), len(changed)

    # ── deletion ──────────────────────────────────────────────────────

    async def delete_bundle(self, actor_user_id: int, bundle_id: int, *, on_stage: OnStage = nobody) -> None:
        """Remove every child (backend, then DB row) and only then the bundle row.

        ``vpn_keys.bundle_id`` is ON DELETE RESTRICT, so this order is not a
        convention that can be forgotten — the database refuses the other one. The
        RESTRICT is a backstop, never a routine path: it should never actually
        fire here, and if it does the bundle is left DELETE_FAILED with a clear
        error rather than half-removed. *on_stage*: ``delete``, the keys counted.
        """
        self._require_enabled()
        async with self._lock:
            bundle = await self._get_bundle_for_manage(actor_user_id, bundle_id)
            if bundle.status not in BUNDLE_DELETABLE_STATUSES:
                raise InvalidOperation("Эту подписку нельзя удалить", key="err_bundle_delete_forbidden")
            await self.bundles.set_status(
                bundle_id,
                KeyBundleStatus.PENDING_DELETE,
                self.clock.now(),
                allowed_from_statuses=BUNDLE_DELETABLE_STATUSES,
            )

            deleted_ids: list[int] = []
            children = await self.bundles.list_keys_of_bundle(bundle_id)
            for number, key in enumerate(children):
                on_stage("delete", number, len(children))
                try:
                    await self._delete_child(actor_user_id, key)
                except Exception as exc:
                    await self._mark_bundle_failed(bundle_id)
                    await self._write_audit_best_effort(
                        actor_user_id=actor_user_id,
                        action="key_bundle_delete_failed",
                        entity_id=bundle_id,
                        details={
                            "deleted_key_ids": deleted_ids,
                            "failed_key_id": key.id,
                            "error_type": type(exc).__name__,
                        },
                    )
                    raise
                deleted_ids.append(key.id)

            try:
                await self.bundles.delete(bundle_id)
            except sqlite3.IntegrityError as exc:
                # ON DELETE RESTRICT fired: a key still points at the bundle even
                # though we just cleared every child we could see (e.g. one was
                # attached concurrently). Fail loudly instead of orphaning.
                await self._mark_bundle_failed(bundle_id)
                await self._write_audit_best_effort(
                    actor_user_id=actor_user_id,
                    action="key_bundle_delete_restricted",
                    entity_id=bundle_id,
                    details={"deleted_key_ids": deleted_ids},
                )
                raise InvalidOperation(
                    "Нельзя удалить подписку: к ней всё ещё привязаны ключи",
                    key="err_bundle_has_keys",
                ) from exc

            await self._write_audit_best_effort(
                actor_user_id=actor_user_id,
                action="key_bundle_deleted",
                entity_id=bundle_id,
                details={"owner_user_id": bundle.user_id, "deleted_key_ids": deleted_ids},
            )

    # ── composition reconcile (admin) ─────────────────────────────────

    async def reconcile_composition(
        self,
        bundle_id: int,
        *,
        actor_user_id: int,
        dry_run: bool = False,
        target_template_id: int | None = None,
    ) -> ReconcileResult:
        """Bring an existing bundle to the composition a new one would get now.

        *target_template_id*: a subscription template (docs/key-templates.md) — its
        members and its kind become the target, and the bundle points at it afterwards
        («применить к существующим», moving a template's subscriptions to another).

        The target is exactly what :meth:`create_bundle` would provision —
        :meth:`_resolve_composition` of that template, else of the bundle's own one (its
        kind when it has none), relay members included for every relay that is enabled
        and marked «в подписках». Active children are
        matched to it by (member name, relay):

        * a missing member is created through :meth:`_provision_child` for the
          bundle's owner, with the bundle's note, the children's shared
          ``expires_at`` and the existing VLESS fingerprint, and attached;
        * a child outside the target — and any non-active child outside it, such
          as one a previous run failed to delete — is removed through
          :meth:`_delete_child`, the very path :meth:`delete_bundle` uses.

        Order: every create first; if one fails, what this call created is rolled
        back and the bundle is left as it was (``FAILED``). Then the deletes; if
        one fails the call stops (``PARTIAL``) and a re-run finishes the job. Then
        the kind. The subscription token never changes. A bundle already in shape
        is a no-op.

        Anything unusual — two children in one slot, children with different
        expiries, a non-active child holding a target member, a degraded backend
        the plan touches — skips the bundle untouched, with the reason in the
        result. Superadmin only.
        """
        self._require_enabled()
        await self.users.require_superadmin(actor_user_id)
        template = await self._template(target_template_id)
        async with self._lock:
            bundle = await self._get_bundle(bundle_id)
            plan = await self._plan_reconcile(bundle, template)
            if isinstance(plan, ReconcileResult):
                return plan
            if dry_run:
                return _planned_result(bundle, plan)
            return await self._apply_reconcile(actor_user_id, bundle, plan)

    async def reconcile_all(
        self,
        *,
        actor_user_id: int,
        dry_run: bool = False,
        on_progress: Callable[[int, int], Awaitable[None]] | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> ReconcileSummary:
        """:meth:`reconcile_composition` for every active bundle, one at a time.

        One bundle's error never stops the rest: it becomes a ``FAILED`` result.
        *on_progress* gets (done, total) after each bundle; its own errors are
        logged and ignored. The lock is taken per bundle, not for the whole run,
        so ordinary bundle operations keep working while it runs.

        *should_stop* is asked before each bundle — never in the middle of one, so
        a stop (bot shutdown) never leaves a bundle half-provisioned; the bundles
        not reached are counted in ``remaining`` and a re-run picks them up.
        """
        self._require_enabled()
        await self.users.require_superadmin(actor_user_id)

        async def one(bundle_id: int) -> ReconcileResult:
            return await self.reconcile_composition(
                bundle_id, actor_user_id=actor_user_id, dry_run=dry_run
            )

        return await self._reconcile_each(one, on_progress=on_progress, should_stop=should_stop)

    async def reconcile_server_members(
        self,
        server: str | None,
        action: ServerMembersAction,
        *,
        actor_user_id: int,
        dry_run: bool = False,
        snapshot: RelaySnapshot | None = None,
        on_progress: Callable[[int, int], Awaitable[None]] | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> ReconcileSummary:
        """Add or remove the members of ONE server — a relay's name, None: the main server —
        in every active bundle: the scoped twin of :meth:`reconcile_all` behind «🖥 Серверы»
        (services/servers.py), with its guarantees and its progress / stop contract.

        * **add** — the members a new bundle of the bundle's template would get through
          *server* are created where missing, for the bundle's owner, with its note, the
          children's shared ``expires_at`` and the existing VLESS fingerprint. Nothing else is
          touched. Refused up front unless subscriptions get keys through *server*.
        * **remove** — every child of *server* goes through :meth:`_delete_child`, the very
          path a bundle delete uses. A bundle that would be left with nothing to serve first
          gets the members of its template it lacks on the other servers; when there are
          none it is skipped (``WOULD_EMPTY``) and keeps its keys.

        *snapshot*: the policies to plan by (a dry run of what is not saved yet). Superadmin only.
        """
        self._require_enabled()
        action = ServerMembersAction(action)
        await self.users.require_superadmin(actor_user_id)
        relays = snapshot if snapshot is not None else self.relays.snapshot
        if action is ServerMembersAction.ADD and server not in relays.subscription_servers:
            raise InvalidOperation(
                "subscriptions get no keys through this server", key="err_srv_add_off",
                params={"server": server_title(relays, server)},
            )

        async def one(bundle_id: int) -> ReconcileResult:
            async with self._lock:
                bundle = await self._get_bundle(bundle_id)
                plan = await self._plan_server_members(
                    bundle, server, action, snapshot if snapshot is not None else self.relays.snapshot)
                if isinstance(plan, ReconcileResult):
                    return plan
                if dry_run:
                    return _planned_result(bundle, plan)
                return await self._apply_reconcile(actor_user_id, bundle, plan)

        return await self._reconcile_each(one, on_progress=on_progress, should_stop=should_stop)

    async def _reconcile_each(
        self,
        one: Callable[[int], Awaitable[ReconcileResult]],
        *,
        on_progress: Callable[[int, int], Awaitable[None]] | None,
        should_stop: Callable[[], bool] | None,
    ) -> ReconcileSummary:
        """Run *one* over every active bundle in id order (the bulk-run contract).

        One bundle's error never stops the rest: it becomes a ``FAILED`` result.
        *should_stop* is asked between bundles only; *on_progress* errors are
        logged and ignored.
        """
        bundle_ids = await self.bundles.list_ids_by_status(KeyBundleStatus.ACTIVE)
        results: list[ReconcileResult] = []
        for done, bundle_id in enumerate(bundle_ids, start=1):
            if should_stop is not None and should_stop():
                remaining = len(bundle_ids) - done + 1
                logger.warning("Приведение состава бандлов остановлено: не обработано %d", remaining)
                return ReconcileSummary(tuple(results), remaining=remaining)
            try:
                result = await one(bundle_id)
            except Exception as exc:
                logger.warning("Не удалось привести состав бандла bundle_id=%s", bundle_id, exc_info=True)
                result = ReconcileResult(
                    bundle_id=bundle_id,
                    display_no=await self._display_no_best_effort(bundle_id),
                    outcome=ReconcileOutcome.FAILED,
                    error=exc,
                )
            results.append(result)
            if on_progress is not None:
                try:
                    await on_progress(done, len(bundle_ids))
                except Exception:
                    logger.warning("Reconcile progress callback failed", exc_info=True)
        return ReconcileSummary(tuple(results))

    async def _plan_reconcile(
        self, bundle: KeyBundle, template: BundleTemplate | None = None
    ) -> _ReconcilePlan | ReconcileResult:
        """The plan for *bundle*, or a NOOP/SKIPPED result. Reads only. *template*: the
        target is its composition and kind (else the bundle's own template's, or the
        composition of its kind when it has none)."""

        def skip(reason: ReconcileSkipReason, anomalies: tuple[str, ...] = ()) -> ReconcileResult:
            return _skipped_result(bundle, reason, anomalies)

        if bundle.status is not KeyBundleStatus.ACTIVE:
            return skip(ReconcileSkipReason.NOT_ACTIVE, (bundle.status.value,))
        if template is None:
            template = await self._own_template(bundle)
        kind = KeyBundleKind(template.kind) if template is not None else bundle.kind
        # What set_kind stores: also when only the template's KIND changed.
        moved = template is not None and (template.id != bundle.template_id or kind != bundle.kind)
        template_after = template.id if template is not None and moved else None
        included, _skipped = await self._resolve_composition(kind, template)
        if not included:
            return skip(ReconcileSkipReason.NO_MEMBERS)

        children = await self.bundles.list_keys_of_bundle(bundle.id)
        unsupported = [key for key in children if key.key_type not in _BUNDLE_CHILD_TYPES]
        if unsupported:
            return skip(
                ReconcileSkipReason.UNSUPPORTED_CHILD,
                tuple(f"{key.key_type.value}#{key.id}" for key in unsupported),
            )
        suspended = _suspended_result(bundle, children)
        if suspended is not None:
            return suspended
        active = [key for key in children if key.status is VpnKeyStatus.ACTIVE]
        inactive = [key for key in children if key.status is not VpnKeyStatus.ACTIVE]
        if not active:
            return skip(ReconcileSkipReason.NO_ACTIVE_CHILDREN)

        by_slot: dict[tuple[str, str | None], list[VpnKey]] = {}
        for key in active:
            by_slot.setdefault(child_slot(key), []).append(key)
        duplicates = {slot: keys for slot, keys in by_slot.items() if len(keys) > 1}
        if duplicates:
            return skip(
                ReconcileSkipReason.DUPLICATE_MEMBER,
                tuple(
                    f"{child_audit_name(keys[0])}: " + ", ".join(f"#{key.id}" for key in keys)
                    for keys in duplicates.values()
                ),
            )

        expiries = {key.expires_at for key in active}
        if len(expiries) > 1:
            return skip(
                ReconcileSkipReason.MIXED_EXPIRY,
                tuple(sorted(value or "-" for value in expiries)),
            )
        expires_at = next(iter(expiries))
        # The same comparison the key-expiry job revokes by.
        if expires_at is not None and expires_at <= self.clock.now():
            return skip(ReconcileSkipReason.EXPIRED, (expires_at,))

        target_slots = {_member_slot(member) for member in included}
        stale = [
            key for key in inactive if key.status not in _REMOVAL_STATUSES and child_slot(key) in target_slots
        ]
        if stale:
            return skip(
                ReconcileSkipReason.INACTIVE_CHILD,
                tuple(f"{child_audit_name(key)}#{key.id}: {key.status.value}" for key in stale),
            )

        create = tuple(member for member in included if _member_slot(member) not in by_slot)
        # Every inactive child left is either outside the target or one whose
        # removal did not finish (checked above), so all of them go — that is what
        # lets a re-run finish a failed delete or a failed rollback. The slot of
        # the latter counts as empty and is filled by a fresh create first.
        delete = tuple(
            sorted(
                [key for key in active if child_slot(key) not in target_slots] + inactive,
                key=lambda key: key.id,
            )
        )
        if not create and not delete and kind == bundle.kind and template_after is None:
            return _noop_result(bundle)

        degraded = self._degraded_backend(create, delete)
        if degraded is not None:
            return skip(ReconcileSkipReason.BACKEND_DEGRADED, (degraded.value,))

        return _ReconcilePlan(
            kind_after=kind,
            create=create,
            delete=delete,
            expires_at=expires_at,
            fingerprint=_bundle_fingerprint(active, self.relays.snapshot),
            template_after=template_after,
        )

    def _degraded_backend(
        self, create: Sequence[BundleMember], delete: Sequence[VpnKey]
    ) -> VpnKeyType | None:
        """The first backend the plan touches that refuses mutations right now."""
        affected = dict.fromkeys([member.key_type for member in create] + [key.key_type for key in delete])
        for backend in affected:
            try:
                self.backend_health.require_mutation_allowed(backend)
            except InvalidOperation:
                return backend
        return None

    async def _plan_server_members(
        self, bundle: KeyBundle, server: str | None, action: ServerMembersAction, relays: RelaySnapshot
    ) -> _ReconcilePlan | ReconcileResult:
        """The scoped plan for *server*'s members of *bundle*, or a NOOP/SKIPPED result. Reads
        only. Children of the other servers are read to decide whether the bundle is sound
        enough to touch, never changed."""
        if bundle.status is not KeyBundleStatus.ACTIVE:
            return _skipped_result(bundle, ReconcileSkipReason.NOT_ACTIVE, (bundle.status.value,))
        scope = (("server", server or MAIN_TITLE), ("server_action", action.value))
        children = await self.bundles.list_keys_of_bundle(bundle.id)
        own = [key for key in children if key.relay == server]
        if action is ServerMembersAction.REMOVE:
            return await self._plan_server_removal(bundle, children, own, scope, relays)

        # The bundle's own template (docs/key-templates.md) says which members go through
        # a server; a template with none through this one has nothing to add here.
        included, off = await self._resolve_composition(bundle.kind, await self._own_template(bundle), relays)
        target = [member for member in included if member.relay == server]
        if not target:
            if any(member.relay == server for member in off):
                return _skipped_result(bundle, ReconcileSkipReason.NO_MEMBERS)
            return _noop_result(bundle)
        sound = self._sound_to_add(bundle, children)
        if isinstance(sound, ReconcileResult):
            return sound
        slots, expires_at, fingerprint = sound
        target_slots = {_member_slot(member) for member in target}
        inactive_own = [key for key in own if key.status is not VpnKeyStatus.ACTIVE]
        stale = [
            key for key in inactive_own if key.status not in _REMOVAL_STATUSES and child_slot(key) in target_slots
        ]
        if stale:
            return _skipped_result(
                bundle,
                ReconcileSkipReason.INACTIVE_CHILD,
                tuple(f"{child_audit_name(key)}#{key.id}: {key.status.value}" for key in stale),
            )
        create = tuple(member for member in target if _member_slot(member) not in slots)
        # A child of this server whose removal did not finish (a failed rollback or
        # delete) was meant to go: finish it; its slot counts as empty above and is
        # filled by a fresh create first. Any other child — active or not, inside
        # the target or outside it — is left exactly as it is.
        delete = tuple(sorted((key for key in inactive_own if key.status in _REMOVAL_STATUSES), key=lambda key: key.id))
        if not create and not delete:
            return _noop_result(bundle)
        return self._scoped_plan(bundle, create, delete, expires_at, fingerprint, scope, "key_bundle_server_members_added")

    def _sound_to_add(
        self, bundle: KeyBundle, children: Sequence[VpnKey]
    ) -> tuple[set[tuple[str, str | None]], str | None, str | None] | ReconcileResult:
        """The slots taken by *bundle*'s active children, their shared expiry and VLESS
        fingerprint — or why nothing can be added to it."""
        unsupported = [key for key in children if key.key_type not in _BUNDLE_CHILD_TYPES]
        if unsupported:
            return _skipped_result(
                bundle,
                ReconcileSkipReason.UNSUPPORTED_CHILD,
                tuple(f"{key.key_type.value}#{key.id}" for key in unsupported),
            )
        suspended = _suspended_result(bundle, children)
        if suspended is not None:
            return suspended
        active = [key for key in children if key.status is VpnKeyStatus.ACTIVE]
        if not active:
            return _skipped_result(bundle, ReconcileSkipReason.NO_ACTIVE_CHILDREN)
        by_slot: dict[tuple[str, str | None], list[VpnKey]] = {}
        for key in active:
            by_slot.setdefault(child_slot(key), []).append(key)
        duplicates = [keys for keys in by_slot.values() if len(keys) > 1]
        if duplicates:
            return _skipped_result(
                bundle,
                ReconcileSkipReason.DUPLICATE_MEMBER,
                tuple(f"{child_audit_name(keys[0])}: " + ", ".join(f"#{key.id}" for key in keys) for keys in duplicates),
            )
        expiries = {key.expires_at for key in active}
        if len(expiries) > 1:
            return _skipped_result(bundle, ReconcileSkipReason.MIXED_EXPIRY, tuple(sorted(value or "-" for value in expiries)))
        expires_at = next(iter(expiries))
        if expires_at is not None and expires_at <= self.clock.now():
            return _skipped_result(bundle, ReconcileSkipReason.EXPIRED, (expires_at,))
        return set(by_slot), expires_at, _bundle_fingerprint(active, self.relays.snapshot)

    async def _plan_server_removal(
        self,
        bundle: KeyBundle,
        children: list[VpnKey],
        own: list[VpnKey],
        scope: tuple[tuple[str, str], ...],
        relays: RelaySnapshot,
    ) -> _ReconcilePlan | ReconcileResult:
        """Remove every child of the server — the rest is read only to see whether the
        subscription would be left serving nothing."""
        if not own:
            return _noop_result(bundle)
        unsupported = [key for key in own if key.key_type not in _BUNDLE_CHILD_TYPES]
        if unsupported:
            return _skipped_result(
                bundle,
                ReconcileSkipReason.UNSUPPORTED_CHILD,
                tuple(f"{key.key_type.value}#{key.id}" for key in unsupported),
            )

        # «Would empty» counts what the endpoint would really SERVE (served_children): an
        # active child of the main server or of a relay available right now, whatever its
        # policy hides — but not of a server that is closed too. An active child of a relay
        # switched off keeps nothing alive, and removing such children loses nothing either.
        # When none of the keys to remove works now, the suspended ones count as well: a
        # subscription must have something to serve once its pause is over.
        works = any(key.status is VpnKeyStatus.ACTIVE for key in own)
        served = {VpnKeyStatus.ACTIVE} if works else ISSUED_KEY_STATUSES

        def rendered(key: VpnKey) -> bool:
            return key.status in served and (key.relay is None or relay_available(relays, key.relay))

        delete = tuple(sorted(own, key=lambda key: key.id))
        own_ids = {key.id for key in own}
        survives = any(key.id not in own_ids and rendered(key) and not relays.policy(key.relay).closed_for_subs
                       for key in children)
        if survives or not any(rendered(key) for key in own):
            return self._scoped_plan(bundle, (), delete, None, None, scope, "key_bundle_server_members_removed")
        nothing_left = _skipped_result(
            bundle,
            ReconcileSkipReason.WOULD_EMPTY,
            tuple(f"{child_audit_name(key)}#{key.id}" for key in own if rendered(key)),
        )
        included, _off = await self._resolve_composition(bundle.kind, await self._own_template(bundle), relays)
        if not included:
            return nothing_left
        sound = self._sound_to_add(bundle, children)
        if isinstance(sound, ReconcileResult):
            return sound
        slots, expires_at, fingerprint = sound
        # A key that was revoked by itself is not issued anew behind the admin's back.
        slots |= {child_slot(key) for key in children
                  if key.status is not VpnKeyStatus.ACTIVE and key.status not in _REMOVAL_STATUSES}
        create = tuple(member for member in included if _member_slot(member) not in slots)
        if not create:
            return nothing_left
        return self._scoped_plan(bundle, create, delete, expires_at, fingerprint, scope, "key_bundle_server_members_removed")

    def _scoped_plan(
        self, bundle: KeyBundle, create: tuple[BundleMember, ...], delete: tuple[VpnKey, ...],
        expires_at: str | None, fingerprint: str | None, scope: tuple[tuple[str, str], ...], action: str,
    ) -> _ReconcilePlan | ReconcileResult:
        degraded = self._degraded_backend(create, delete)
        if degraded is not None:
            return _skipped_result(bundle, ReconcileSkipReason.BACKEND_DEGRADED, (degraded.value,))
        return _ReconcilePlan(
            kind_after=bundle.kind, create=create, delete=delete, expires_at=expires_at,
            fingerprint=fingerprint, scope=scope, applied_action=action,
        )

    async def _apply_reconcile(
        self, actor_user_id: int, bundle: KeyBundle, plan: _ReconcilePlan
    ) -> ReconcileResult:
        to_create = tuple(member_audit_name(member) for member in plan.create)
        to_delete = tuple(child_audit_name(key) for key in plan.delete)

        base = ReconcileResult(
            bundle_id=bundle.id,
            display_no=bundle.display_no,
            outcome=ReconcileOutcome.FAILED,
            kind_before=bundle.kind,
            kind_after=bundle.kind,
            to_create=to_create,
            to_delete=to_delete,
        )

        created: list[VpnKey] = []
        if plan.create:
            try:
                owner, allow_pending_owner = await self._bundle_owner(bundle.user_id)
                for member in plan.create:
                    key = await self._provision_child(
                        actor_user_id,
                        owner,
                        member,
                        note=bundle.note,
                        expires_at=plan.expires_at,
                        allow_pending_owner=allow_pending_owner,
                        fingerprint=plan.fingerprint,
                    )
                    # Recorded before the attach, so a failed attach is unwound too.
                    created.append(key)
                    await self.bundles.attach_key_to_bundle(key.id, bundle.id, self.clock.now())
            except Exception as exc:
                rollback_failed = await self._rollback_reconcile_creates(actor_user_id, bundle, created)
                await self._write_audit_best_effort(
                    actor_user_id=actor_user_id,
                    action="key_bundle_reconcile_rolled_back"
                    if not rollback_failed
                    else "key_bundle_reconcile_rollback_failed",
                    entity_id=bundle.id,
                    details={
                        **dict(plan.scope),
                        "kind_before": bundle.kind.value,
                        "kind_after": bundle.kind.value,
                        "created_key_ids": [key.id for key in created],
                        "rollback_failed_key_ids": rollback_failed,
                        "deleted_key_ids": [],
                        "planned_create": list(to_create),
                        "planned_delete": list(to_delete),
                        "error_type": type(exc).__name__,
                    },
                )
                return replace(
                    base,
                    created_key_ids=tuple(key.id for key in created),
                    rollback_failed_key_ids=tuple(rollback_failed),
                    error=exc,
                )

        created_ids = tuple(key.id for key in created)
        deleted: list[int] = []
        try:
            for key in plan.delete:
                await self._delete_child(actor_user_id, key)
                deleted.append(key.id)
            if plan.kind_after != bundle.kind or plan.template_after is not None:
                await self.bundles.set_kind(
                    bundle.id, plan.kind_after, now=self.clock.now(), template_id=plan.template_after
                )
        except Exception as exc:
            logger.warning(
                "Приведение состава бандла bundle_id=%s остановилось: удалено %d из %d",
                bundle.id,
                len(deleted),
                len(plan.delete),
                exc_info=True,
            )
            await self._write_audit_best_effort(
                actor_user_id=actor_user_id,
                action="key_bundle_reconcile_partial",
                entity_id=bundle.id,
                details={
                    **dict(plan.scope),
                    "kind_before": bundle.kind.value,
                    "kind_after": bundle.kind.value,
                    "created_key_ids": list(created_ids),
                    "deleted_key_ids": deleted,
                    "planned_delete": list(to_delete),
                    "error_type": type(exc).__name__,
                },
            )
            return replace(
                base,
                outcome=ReconcileOutcome.PARTIAL,
                created_key_ids=created_ids,
                deleted_key_ids=tuple(deleted),
                error=exc,
            )

        await self._write_audit_best_effort(
            actor_user_id=actor_user_id,
            action=plan.applied_action,
            entity_id=bundle.id,
            details={
                **dict(plan.scope),
                "kind_before": bundle.kind.value,
                "kind_after": plan.kind_after.value,
                "created_key_ids": list(created_ids),
                "deleted_key_ids": deleted,
                "created": list(to_create),
                "deleted": list(to_delete),
            },
        )
        return replace(
            base,
            outcome=ReconcileOutcome.APPLIED,
            kind_after=plan.kind_after,
            created_key_ids=created_ids,
            deleted_key_ids=tuple(deleted),
        )

    async def _rollback_reconcile_creates(
        self, actor_user_id: int, bundle: KeyBundle, created: list[VpnKey]
    ) -> list[int]:
        """Remove what a failed reconcile created, newest first; return what stuck.

        Unlike :meth:`_rollback_partial_bundle` the bundle itself stays: it was a
        working subscription before this call and still is. A child the unwind
        cannot remove stays attached: still ``active`` (the delete never started —
        a re-run counts it as present) or ``delete_failed`` (a re-run finishes its
        removal and fills the slot afresh).
        """
        failed: list[int] = []
        for key in reversed(created):
            try:
                await self._delete_child(actor_user_id, key)
            except Exception:
                failed.append(key.id)
                logger.critical(
                    "Откат приведения бандла bundle_id=%s не смог снять ключ key_id=%s",
                    bundle.id,
                    key.id,
                    exc_info=True,
                )
        return failed

    async def _display_no_best_effort(self, bundle_id: int) -> int:
        """The «All-in-One #N» of a bundle for an error line; its id if unreadable."""
        try:
            bundle = await self.bundles.get_by_id(bundle_id)
        except Exception:
            return bundle_id
        return bundle.display_no if bundle is not None else bundle_id

    async def _bundle_owner(self, user_id: int) -> tuple[TelegramUserProfile, bool]:
        """The owner's profile and whether they are a guest (pending) user.

        A guest's bundle was issued by an admin with ``allow_pending_owner``;
        topping it up needs the same allowance, or every create would be refused.
        The per-protocol path still refuses a blocked owner either way.
        """
        user = await self.users.get_user(user_id)
        profile = TelegramUserProfile(user.telegram_user_id, user.username, user.first_name)
        return profile, user.role is UserRole.PENDING_USER

    # ── composition / availability ────────────────────────────────────

    async def _own_template(self, bundle: KeyBundle) -> BundleTemplate | None:
        """*bundle*'s template; None without one (its kind is its composition) or without the
        template store."""
        if bundle.template_id is None or self.templates is None:
            return None
        return await self.templates.get(bundle.template_id)

    async def _template(self, template_id: int | None) -> BundleTemplate | None:
        """The subscription template *template_id* (None: none asked for)."""
        if template_id is None:
            return None
        if self.templates is None:
            raise InvalidOperation("templates are not available", key="tpl_err_missing")
        template = await self.templates.get(template_id)
        if template is None:
            raise NotFound("template not found", key="tpl_err_missing")
        return template

    async def _resolve_composition(
        self, kind: KeyBundleKind = KeyBundleKind.EXTENDED, template: BundleTemplate | None = None,
        snapshot: RelaySnapshot | None = None,
    ) -> tuple[tuple[BundleMember, ...], tuple[BundleMember, ...]]:
        """Split the composition seam into (included, skipped-because-disabled).

        Members are asked for only for the servers subscriptions get keys through
        (``RelaySnapshot.subscription_servers``): any other one, the main server included, is
        not part of the composition at all (rather than "skipped"), so a deployment without a
        relay — or with one kept out of subscriptions — never sees it named here.
        """
        relays = snapshot if snapshot is not None else self.relays.snapshot
        servers = relays.subscription_servers
        names = tuple(server for server in servers if server is not None)
        included: list[BundleMember] = []
        skipped: list[BundleMember] = []
        composition = (
            template_composition(template, names, relays.locations, self.types.snapshot)
            if template is not None
            else bundle_composition(kind, relays=names)
        )
        for member in composition:
            if member.relay not in servers:
                continue
            if await self._member_enabled(member, relays):
                included.append(member)
            else:
                skipped.append(member)
        return tuple(included), tuple(skipped)

    async def template_served(self, template: BundleTemplate, relays: RelaySnapshot) -> bool:
        """Whether a subscription made from *template* under the policies of *relays* would
        serve any key as they mean it (not failing open)."""
        included, _off = await self._resolve_composition(KeyBundleKind(template.kind), template, relays)
        return any(relays.policy(member.relay).serves(server_protocol(member_name(member)), template.id)
                   for member in included)

    async def _member_enabled(self, member: BundleMember, relays: RelaySnapshot) -> bool:
        """Whether *member*'s backend is switched on right now.

        Mirrors exactly what gates the single-key create path for that protocol:
        the protocol-module toggle plus the protocol's own ``.env`` flags. A
        disabled backend is a normal state, never an error. The protocol must be on
        for the member's server too, and a relay enabled right now.
        """
        if member.relay is not None and not relay_available(relays, member.relay):
            return False
        if not relays.policy(member.relay).issues(server_protocol(member_name(member))):
            return False
        # Removed from the host (uninstall marker): off whatever the toggle says. The
        # real modules service already folds this into is_enabled; asked here too so
        # a modules double without it cannot put a removed backend in a bundle.
        is_uninstalled = getattr(self.modules, "is_uninstalled", None)
        if is_uninstalled is not None and is_uninstalled(member.protocol_module):
            return False
        if not await self.modules.is_enabled(member.protocol_module):
            return False
        if member.key_type is VpnKeyType.XRAY:
            if member.transport == "http":
                return self.settings.xray_xhttp_enabled
            return True
        if member.key_type is VpnKeyType.HYSTERIA2:
            return self.settings.hysteria2_enabled and self.settings.is_hysteria2_ready()
        # Unreachable while bundle_composition() is the only producer of members.
        return False

    # ── child provisioning through the existing per-protocol paths ────

    async def _provision_child(
        self,
        actor_user_id: int,
        owner: TelegramUserProfile,
        member: BundleMember,
        *,
        note: str | None,
        expires_at: str | None,
        allow_pending_owner: bool,
        fingerprint: str | None = None,
    ) -> VpnKey:
        if member.key_type is VpnKeyType.XRAY:
            result = await self.xray.create_xray_key(
                actor_user_id,
                owner,
                note,
                expires_at=expires_at,
                allow_pending_owner=allow_pending_owner,
                fingerprint=fingerprint,
                transport=member.transport,
                xhttp_profile=member.xhttp_profile,
                relay=member.relay,
                in_bundle=True,
                own_type=member.own_type,
            )
            return result.key
        # Hysteria2 has no TLS fingerprint knob, so *fingerprint* is ignored here
        # rather than threaded through and dropped further down.
        if member.key_type is VpnKeyType.HYSTERIA2:
            result = await self.hysteria.issue(
                actor_user_id,
                owner,
                note,
                expires_at,
                allow_pending_owner,
                relay=member.relay,
                in_bundle=True,
                own_type=member.own_type,
            )
            return result.key
        raise InvalidOperation(
            f"Протокол {member.key_type.value} не входит в all-in-one подписку",
            key="err_protocol_not_in_bundle", params={"value": member.key_type.value},
        )

    async def _revoke_child(self, actor_user_id: int, key: VpnKey) -> None:
        if key.key_type is VpnKeyType.XRAY:
            await self.xray.revoke_xray_key(actor_user_id, key.id)
            return
        if key.key_type is VpnKeyType.HYSTERIA2:
            await self.hysteria.revoke(actor_user_id, key.id)
            return
        raise InvalidOperation(
            f"Протокол {key.key_type.value} не входит в all-in-one подписку",
            key="err_protocol_not_in_bundle", params={"value": key.key_type.value},
        )

    async def _delete_child(self, actor_user_id: int, key: VpnKey) -> None:
        if key.key_type is VpnKeyType.XRAY:
            await self.xray.delete_xray_key(actor_user_id, key.id)
            return
        if key.key_type is VpnKeyType.HYSTERIA2:
            await self.hysteria.delete_hysteria2_key(actor_user_id, key.id)
            return
        raise InvalidOperation(
            f"Протокол {key.key_type.value} не входит в all-in-one подписку",
            key="err_protocol_not_in_bundle", params={"value": key.key_type.value},
        )

    # ── rollback ──────────────────────────────────────────────────────

    async def _rollback_partial_bundle(
        self,
        actor_user_id: int,
        bundle: KeyBundle,
        created: list[VpnKey],
        original_error: BaseException,
    ) -> None:
        """Unwind a half-built bundle on both the backends and in the DB.

        Children are removed newest-first through their normal delete path, so
        each one clears its own backend artefact before its row goes. If ANY part
        of the unwind fails the bundle is marked ``delete_failed`` and kept — it
        must never be left looking like a success — and the original error is
        re-raised by the caller.
        """
        logger.warning(
            "Откат частично созданного бандла bundle_id=%s: %d дочерних ключей (%s)",
            bundle.id,
            len(created),
            type(original_error).__name__,
        )
        failed_ids: list[int] = []
        for key in reversed(created):
            try:
                await self._delete_child(actor_user_id, key)
            except Exception:
                failed_ids.append(key.id)
                logger.critical(
                    "Откат бандла bundle_id=%s не смог снять дочерний ключ key_id=%s",
                    bundle.id,
                    key.id,
                    exc_info=True,
                )

        if not failed_ids:
            try:
                await self.bundles.delete(bundle.id)
            except Exception:
                failed_ids.append(0)
                logger.critical(
                    "Откат бандла bundle_id=%s снял всех детей, но не смог удалить строку бандла",
                    bundle.id,
                    exc_info=True,
                )

        if failed_ids:
            await self._mark_bundle_failed(bundle.id)
        await self._write_audit_best_effort(
            actor_user_id=actor_user_id,
            action="key_bundle_create_rolled_back" if not failed_ids else "key_bundle_rollback_failed",
            entity_id=bundle.id,
            details={
                "owner_user_id": bundle.user_id,
                "created_key_ids": [key.id for key in created],
                "rollback_failed_key_ids": [key_id for key_id in failed_ids if key_id],
                "original_error_type": type(original_error).__name__,
            },
        )

    # ── helpers ───────────────────────────────────────────────────────

    def _require_enabled(self) -> None:
        if not self.settings.subscription_enabled:
            raise InvalidOperation("All-in-one подписка сейчас отключена", key="err_subscription_disabled")

    async def _create_bundle_row(
        self, user_id: int, note: str | None, kind: KeyBundleKind = KeyBundleKind.EXTENDED,
        template_id: int | None = None,
    ) -> KeyBundle:
        """Insert the parent row with a unique ``bundle_*`` display label.

        The label is UNIQUE, so uniqueness is settled by the database rather than
        by a read-then-write check that could race. The secret subscription token
        is generated inside the repository with ``secrets.token_urlsafe`` (256
        bits, URL-safe).
        """
        for _ in range(5):
            label = self.ids.generated_key_name("bundle")
            try:
                return await self.bundles.create(
                    user_id=user_id, label=label, now=self.clock.now(), note=note, kind=kind,
                    template_id=template_id,
                )
            except sqlite3.IntegrityError:
                logger.warning("Коллизия метки бандла %s, повтор", label)
        raise InvalidOperation("Не удалось сгенерировать уникальную метку подписки", key="err_bundle_no_unique_label")

    async def _rotate_token_best_effort(self, bundle_id: int) -> bool:
        try:
            await self.bundles.rotate_token(bundle_id, self.clock.now())
        except Exception:
            logger.warning("Не удалось прокрутить токен бандла bundle_id=%s", bundle_id, exc_info=True)
            return False
        return True

    async def _mark_bundle_failed(self, bundle_id: int) -> None:
        """Best-effort flip to ``delete_failed`` — never let a bundle look successful."""
        try:
            await self.bundles.set_status(bundle_id, KeyBundleStatus.DELETE_FAILED, self.clock.now())
        except Exception:
            logger.critical(
                "Не удалось пометить бандл bundle_id=%s как delete_failed", bundle_id, exc_info=True
            )

    async def _ensure_can_create(
        self, actor_user_id: int, owner_user_id: int, *, allow_pending_owner: bool = False
    ) -> None:
        """Thin pre-check so no bundle row is written for an unauthorised actor.

        The full owner-side checks (approved/blocked/guest) stay where they always
        were — inside each per-protocol create path, which every child goes
        through anyway.
        """
        actor = await self.users.require_approved_or_admin(actor_user_id)
        if actor.role != UserRole.SUPERADMIN and actor_user_id != owner_user_id:
            raise AccessDenied("Нельзя создавать ключи для другого пользователя", key="err_create_for_other")
        if allow_pending_owner and actor.role != UserRole.SUPERADMIN:
            raise AccessDenied("Только администратор может выдавать ключи гостям", key="err_guest_admin_only")
        if self.access is not None:
            await self.access.require_not_stopped(owner_user_id)

    async def _get_bundle(self, bundle_id: int) -> KeyBundle:
        bundle = await self.bundles.get_by_id(bundle_id)
        if bundle is None:
            raise NotFound("Подписка не найдена", key="err_bundle_not_found")
        return bundle

    async def _get_bundle_for_manage(self, actor_user_id: int, bundle_id: int) -> KeyBundle:
        actor = await self.users.require_approved_or_admin(actor_user_id)
        bundle = await self._get_bundle(bundle_id)
        if actor.role != UserRole.SUPERADMIN and bundle.user_id != actor_user_id:
            raise AccessDenied("Нельзя управлять чужой подпиской", key="err_foreign_bundle_manage")
        return bundle

    async def _write_audit_best_effort(
        self,
        *,
        actor_user_id: int | None,
        action: str,
        entity_id: str | int | None,
        details: dict[str, object] | None = None,
    ) -> None:
        writer = getattr(self.audit, "write_best_effort", None)
        if writer is not None:
            await writer(
                actor_user_id=actor_user_id,
                action=action,
                entity_type=AuditEntityType.KEY_BUNDLE,
                entity_id=entity_id,
                details=details,
            )
            return
        try:
            await self.audit.write(
                actor_user_id=actor_user_id,
                action=action,
                entity_type=AuditEntityType.KEY_BUNDLE,
                entity_id=entity_id,
                details=details,
            )
        except Exception:
            logger.warning(
                "Audit write failed after key bundle operation: action=%s entity_id=%s",
                action,
                entity_id,
                exc_info=True,
            )
