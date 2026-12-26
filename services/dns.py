"""The bot's DNS: its ONE Cloudflare token and the A records it owns (docs/certificate.md).

THE TOKEN. One per bot, one file: ``/etc/vpn-bot/dns_failover/cloudflare_token``
(adapters.cloudflare_dns.CloudflareTokenFile) — the failover switches its names
with it, this service writes the bot's records with it, and the root helper
vpn-bot-cert hands it to acme.sh for the certificate's DNS-01. It is typed into the
chat only (the message is deleted the moment it is read) and checked against the API
BEFORE it is stored (:meth:`DnsService.check_token`):

  1. ``GET /user/tokens/verify`` — the token is active;
  2. the zone of the name is visible to it (``GET /zones?name=`` walking up);
  3. its A records can be read (DNS · Read);
  4. a TXT record ``_vpn-bot-token-check.<zone>`` is created and deleted at once —
     the only proof of «Zone · DNS · Edit» Cloudflare offers a token without the
     right to read its own permissions (DNS-01 itself creates and deletes TXT records).

Several names (a certificate whose names span zones — a domain change between two zones of
the token, docs/domain-change.md): steps 2-4 for EVERY zone among them.

A token that fails a step is refused with the step's reason, and nothing is stored.
The audit carries only its fingerprint (8 hex of sha256), never the value.

THE RECORDS. ``dns_records`` (repositories/dns_records.py) is the ONE list of the A
records the bot owns — the failover's origin among them. :meth:`upsert_a` writes
through Cloudflare with ``proxied=false`` and TTL 60, always (a proxied record would
send the VPN into Cloudflare's HTTP proxy), and records the ownership;
:meth:`delete_a` deletes only an owned record, and only one the bot created itself
(an adopted one loses its ownership and stays at Cloudflare). The failover set
is not a row here (services/fallback.py writes those names through
:meth:`write_a`, the same proxied=false path); it is the bot's all the same — the DNS
editor marks and protects both (services/dns_impact.py).

THE REUSABLE API (docs/dns.md). Everything else that reads or writes Cloudflare goes
through this service, never the client directly: :meth:`zones` and :meth:`list_records`
(page by page), :meth:`records` (one name's), :meth:`get`, and the admin's writes as a
plan first — :meth:`plan_create` / :meth:`plan_update` / :meth:`plan_delete` →
:meth:`apply`: the record is read again (a plan that no longer matches Cloudflare is
refused), a record the bot owns needs ``ack_owned`` (the «это сломает …» warning was
shown), the write is read back (verify) and undone when it does not hold (rollback),
and the audit gets the before and after. Types other than A, AAAA, CNAME, TXT, MX are
read-only. Cloudflare's failures arrive as ``dns_err_api`` with Cloudflare's own text;
a network failure is one of them (adapters/cloudflare_dns.py), never a crash.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import re
import secrets
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any, TypeVar

from adapters.clock import ClockProvider
from adapters.cloudflare_dns import (
    AUTO_TTL,
    EDITABLE_TYPES,
    PROXIABLE_TYPES,
    CloudflareDns,
    CloudflareTokenFile,
    DnsApiError,
    DnsRecord,
    DnsTokenMissing,
    DnsZone,
    DnsZoneNotFound,
    Page,
    RecordSpec,
    fingerprint,
    valid_token,
)
from config import validators
from models.dto import OwnedDnsRecord
from models.enums import AuditEntityType
from repositories.dns_records import PURPOSES, DnsRecordsRepository
from services.audit import AuditService
from services.dns_impact import DnsImpact, ImpactIndex, RecordImpact
from services.errors import InvalidOperation, NotFound, ServiceError
from services.relay_pairing import valid_dns_name
from services.users import UserService

logger = logging.getLogger(__name__)

PROBE_LABEL = "_vpn-bot-token-check"
RECORD_TTL = 60
# One screen of the DNS editor (bot/handlers/admin_dns.py).
ZONES_PER_PAGE = 10
RECORDS_PER_PAGE = 10
# A TTL other than Cloudflare's «Auto» (1): 60 s … 1 day.
TTL_MIN = 60
TTL_MAX = 86400
# Cloudflare's limit of a TXT record's content.
TXT_MAX = 2048
# A label of a record's name: letters, digits, hyphens and underscores (_dmarc,
# _acme-challenge); «*» only as the first label (a wildcard).
_RECORD_LABEL = re.compile(r"[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_T = TypeVar("_T")


@dataclass(frozen=True, slots=True)
class TokenCheck:
    """A token that passed every step: its status, the zone it manages (the first name's),
    its fingerprint, and every zone checked (several names: each distinct zone)."""

    status: str
    zone: DnsZone
    fingerprint: str
    zones: tuple[DnsZone, ...] = ()


@dataclass(frozen=True, slots=True)
class RecordWrite:
    """What :meth:`DnsService.upsert_a` did: created / updated / unchanged."""

    name: str
    content: str
    change: str
    record: OwnedDnsRecord | None = None


@dataclass(frozen=True, slots=True)
class RecordPlan:
    """One change of one record, as the admin was shown it: ``create`` (``after``),
    ``update`` (``before`` → ``after``) or ``delete`` (``before``) in ``zone``, with
    whose the record is and who looks at it (both names of a rename)."""

    zone: DnsZone
    action: str
    before: DnsRecord | None
    after: RecordSpec | None
    impact: RecordImpact


@dataclass(frozen=True, slots=True)
class RecordChange:
    """What :meth:`DnsService.apply` did: the record Cloudflare holds now (None after a
    delete — or after a create that was undone), whether the read-back confirmed it,
    and whether a write that did not hold was undone."""

    action: str
    record: DnsRecord | None
    verified: bool
    rolled_back: bool = False


class DnsService:
    def __init__(
        self,
        *,
        repo: DnsRecordsRepository,
        users: UserService,
        audit: AuditService,
        clock: ClockProvider,
        token_file: CloudflareTokenFile,
        dns: CloudflareDns,
        impact: DnsImpact | None = None,
    ) -> None:
        self.repo = repo
        self.users = users
        self.audit = audit
        self.clock = clock
        self.token_file = token_file
        self.dns = dns
        # Whose a record is and who looks at it (services/dns_impact.py); None: nothing
        # is known to depend on any record (tests of the token alone).
        self.impact = impact
        # The zones as the stored token sees them. The fallback mode uses THIS dict as its
        # own cache (services/fallback.py): a token set or deleted on any screen clears it
        # for both — a zone id another token (account) saw is never reused.
        self.zone_cache: dict[str, DnsZone] = {}
        self._zones = self.zone_cache
        # Bumped whenever the token changes (the cache is cleared): a lookup that started
        # with the old token and returns after the change must not fill the cache again.
        self.zone_generation = 0
        # Held while the token file changes. The fallback mode uses THIS lock as its own
        # (services/fallback.py): a switch writes names with the token loaded per call, so
        # a new token (or none) must not land in the middle of it — whichever screen it
        # comes from. Never held across an API call of set_token's check.
        self.lock = asyncio.Lock()
        # The A-record writes, one at a time: two writers of one name (the failover and a
        # wizard run) would both see «no record» and both create one. Not self.lock — a
        # token change holds that one, and a write never waits for it.
        self._write_lock = asyncio.Lock()
        # Told that a token was stored (services/failover_start.py). Never blocks, never raises.
        self.listeners: list[Callable[[], None]] = []

    # ── the token ─────────────────────────────────────────────────────────────

    def token_set(self) -> bool:
        return self.token_file.exists()

    def token_fingerprint(self) -> str | None:
        try:
            return fingerprint(self.token_file.load())
        except DnsTokenMissing:
            return None

    async def check_token(self, token: str, name: str | Sequence[str]) -> TokenCheck:
        """Every step of the module docstring with *token* (not stored): the zone of
        *name* — of several names, every distinct zone among them — must be visible,
        readable and writable. Raises InvalidOperation with the step that failed (and
        its zone)."""
        value = (token or "").strip()
        if not valid_token(value):
            raise InvalidOperation("не похоже на токен", key="dns_err_token_format")
        targets: list[str] = []
        for raw in [name] if isinstance(name, str) else list(name):
            target = (raw or "").strip().lower().rstrip(".").removeprefix("*.")
            if not valid_dns_name(target):
                raise InvalidOperation("нет имени для проверки зоны", key="dns_err_bad_name", params={"value": target})
            if target not in targets:
                targets.append(target)
        if not targets:
            raise InvalidOperation("нет имени для проверки зоны", key="dns_err_bad_name", params={"value": ""})
        probe = self.dns.with_token(value)
        try:
            status = await probe.verify_token()
        except DnsApiError as exc:
            raise InvalidOperation(str(exc), key="dns_err_token_rejected", params={"error": str(exc)}) from None
        if status != "active":
            raise InvalidOperation("токен не активен", key="dns_err_token_inactive", params={"status": status})
        zones: list[DnsZone] = []
        for target in targets:
            try:
                zone = await probe.find_zone(target)
            except DnsApiError as exc:
                raise InvalidOperation(str(exc), key="dns_err_token_no_zone", params={"name": target, "error": str(exc)}) from None
            if any(z.id == zone.id for z in zones):
                continue
            await self._check_zone(probe, zone, target)
            zones.append(zone)
        return TokenCheck(status=status, zone=zones[0], fingerprint=fingerprint(value), zones=tuple(zones))

    @staticmethod
    async def _check_zone(probe: CloudflareDns, zone: DnsZone, target: str) -> None:
        """Steps 3 and 4 in *zone*: its records readable, a TXT probe created and deleted."""
        try:
            await probe.records(zone.id, target, "A")
        except DnsApiError as exc:
            raise InvalidOperation(str(exc), key="dns_err_token_no_read", params={"zone": zone.name, "error": str(exc)}) from None
        probe_name = f"{PROBE_LABEL}.{zone.name}"
        try:
            record = await probe.create_txt(zone.id, probe_name, f"vpn-bot token check {secrets.token_hex(4)}")
        except DnsApiError as exc:
            raise InvalidOperation(str(exc), key="dns_err_token_no_edit", params={"zone": zone.name, "error": str(exc)}) from None
        try:
            await probe.delete_record(zone.id, record.id)
        except DnsApiError as exc:
            raise InvalidOperation(
                str(exc), key="dns_err_token_no_delete", params={"zone": zone.name, "name": probe_name, "error": str(exc)}
            ) from None

    async def check_stored_token(self, names: Sequence[str]) -> TokenCheck:
        """:meth:`check_token` of the STORED token against the zones of *names* — e.g. a
        domain change into another zone proves, before its plan, that the token edits both."""
        return await self.check_token(self._token(), names)

    async def set_token(
        self,
        actor_user_id: int,
        token: str,
        name: str | Sequence[str],
        *,
        audit_action: str = "dns_token_set",
        audit_rejected: str = "dns_token_rejected",
    ) -> TokenCheck:
        """Check *token* against the zone of *name* (several names: each of their zones),
        then store it (0600). SUPERADMIN only."""
        await self.users.require_superadmin(actor_user_id)
        value = (token or "").strip()
        try:
            check = await self.check_token(value, name)
        except InvalidOperation as exc:
            if valid_token(value):
                await self._audit(actor_user_id, audit_rejected, {"token_fp": fingerprint(value), "reason": exc.key})
            raise
        async with self.lock:
            try:
                self.token_file.save(value)
            except DnsTokenMissing as exc:
                raise ServiceError(str(exc), key="dns_err_token_unwritable", params={"path": str(self.token_file.path)}) from None
            self.forget_zones()
        details: dict[str, object] = {"token_fp": check.fingerprint, "zone": check.zone.name}
        if len(check.zones) > 1:
            details["zones"] = [z.name for z in check.zones]
        await self._audit(actor_user_id, audit_action, details)
        for listener in self.listeners:
            listener()
        return check

    async def delete_token(self, actor_user_id: int, *, audit_action: str = "dns_token_deleted") -> bool:
        await self.users.require_superadmin(actor_user_id)
        async with self.lock:
            removed = self.token_file.delete()
            self.forget_zones()
        if removed:
            await self._audit(actor_user_id, audit_action, {})
        return removed

    async def zone(self, name: str) -> DnsZone:
        """The zone of *name* as the stored token sees it (cached until the token changes)."""
        self._token()
        cached = self._zones.get(name)
        if cached is not None:
            return cached
        generation = self.zone_generation
        try:
            zone = await self.dns.find_zone(name)
        except DnsZoneNotFound as exc:
            raise InvalidOperation(str(exc), key="dns_err_no_zone", params={"name": name}) from None
        except DnsApiError as exc:
            raise InvalidOperation(str(exc), key="dns_err_api", params={"error": str(exc)}) from None
        self.remember_zone(name, zone, generation)
        return zone

    def remember_zone(self, name: str, zone: DnsZone, generation: int) -> None:
        """Cache *zone* — unless the token changed since the lookup began (*generation*)."""
        if generation == self.zone_generation:
            self._zones[name] = zone

    def forget_zones(self) -> None:
        self._zones.clear()
        self.zone_generation += 1

    # ── the records ───────────────────────────────────────────────────────────

    async def owned(self) -> list[OwnedDnsRecord]:
        return await self.repo.list_all()

    async def write_a(self, name: str, ipv4: str, *, allowed: set[str] | None = None) -> tuple[DnsRecord, str]:
        """THE write path of every A record the bot touches: the one record of *name*
        holds *ipv4*, proxied=false, TTL 60. Returns (the record, created | updated |
        unchanged). Refused — nothing written — for several A records, or (with
        *allowed*) one that points at an address that is not allowed."""
        async with self._write_lock:
            return await self._write_a(name, ipv4, allowed=allowed)

    async def _write_a(self, name: str, ipv4: str, *, allowed: set[str] | None = None) -> tuple[DnsRecord, str]:
        target = _name(name)
        address = _ipv4(ipv4)
        zone = await self.zone(target)
        try:
            records = await self.dns.records(zone.id, target, "A")
        except DnsApiError as exc:
            raise InvalidOperation(str(exc), key="dns_err_api", params={"error": str(exc)}) from None
        if len(records) > 1:
            raise InvalidOperation(
                f"{target}: {len(records)} A-записи — оставьте одну", key="dns_err_record_count",
                params={"name": target, "count": len(records)},
            )
        if not records:
            return await _write(lambda: self.dns.create_a(zone.id, target, address)), "created"
        record = records[0]
        if allowed is not None and record.content not in allowed:
            raise InvalidOperation(
                f"{target}: A-запись указывает на {record.content} — не перезаписываю", key="dns_err_record_foreign",
                params={"name": target, "value": record.content},
            )
        if record.content == address and not record.proxied and record.ttl == RECORD_TTL:
            return record, "unchanged"
        return await _write(lambda: self.dns.update_a(zone.id, record.id, address)), "updated"

    async def upsert_a(
        self,
        actor_user_id: int | None,
        name: str,
        ipv4: str,
        *,
        purpose: str,
        allowed: set[str] | None = None,
    ) -> RecordWrite:
        """An A record the bot OWNS: written through :meth:`write_a`, then recorded. A
        record that was there before the bot first wrote it is ``adopted``. A name the
        bot already owns for another purpose is refused (ownership never moves)."""
        if purpose not in PURPOSES:
            raise ValueError(f"unknown purpose {purpose!r}")
        async with self._write_lock:
            return await self._upsert_a(actor_user_id, name, ipv4, purpose=purpose, allowed=allowed)

    async def _upsert_a(
        self, actor_user_id: int | None, name: str, ipv4: str, *, purpose: str, allowed: set[str] | None,
    ) -> RecordWrite:
        target = _name(name)
        owned = await self.repo.get(target)
        if owned is not None and owned.purpose != purpose:
            raise InvalidOperation(
                "запись принадлежит другому", key="dns_err_record_other_purpose",
                params={"name": target, "purpose": owned.purpose},
            )
        if owned is not None and owned.content and allowed is not None:
            allowed = {*allowed, owned.content}
        try:
            record, change = await self._write_a(target, ipv4, allowed=allowed)
        except InvalidOperation as exc:
            if owned is not None:
                await self.repo.record_error(target, str(exc), now=self.clock.now())
            raise
        zone = await self.zone(target)
        if owned is None or change == "created":
            # A record that was there before the bot's first write is adopted; one the bot
            # just created is its own.
            adopted = owned is None and change != "created"
        elif owned.record_id and record.id != owned.record_id:
            # The bot's record was replaced out of band: the one written now is someone
            # else's — adopted, so a delete never removes it at Cloudflare.
            adopted = True
        else:
            adopted = owned.adopted
        saved = await self.repo.save(
            target, purpose=purpose, content=record.content, zone_id=zone.id, record_id=record.id,
            adopted=adopted, now=self.clock.now(), actor=actor_user_id,
        )
        if change != "unchanged" or owned is None:
            await self._audit(
                actor_user_id, f"dns_record_{change}" if change != "unchanged" else "dns_record_owned",
                {"name": target, "content": record.content, "purpose": purpose, "adopted": adopted, "proxied": False},
            )
        return RecordWrite(name=target, content=record.content, change=change, record=saved)

    async def delete_a(self, actor_user_id: int, name: str) -> bool:
        """Delete an owned record at Cloudflare — only one the bot created, by its saved id;
        an adopted one only loses its ownership. A name the bot does not own is refused.
        True when Cloudflare's record was deleted."""
        await self.users.require_superadmin(actor_user_id)
        async with self._write_lock:
            return await self._delete_a(actor_user_id, name)

    async def _delete_a(self, actor_user_id: int, name: str) -> bool:
        target = _name(name)
        owned = await self.repo.get(target)
        if owned is None:
            raise NotFound("запись не принадлежит боту", key="dns_err_record_not_owned", params={"name": target})
        deleted = False
        if not owned.adopted:
            zone = await self.zone(target)
            try:
                # Only THE record the bot wrote (its saved id), and only while it still holds
                # what the bot wrote: another A record of the name — even with the same
                # address — is not the bot's.
                records = await self.dns.records(zone.id, target, "A")
                mine = next((r for r in records if owned.record_id and r.id == owned.record_id), None)
                if mine is not None and (owned.content is None or mine.content == owned.content):
                    await self.dns.delete_record(zone.id, mine.id)
                    deleted = True
            except DnsApiError as exc:
                await self.repo.record_error(target, str(exc), now=self.clock.now())
                raise InvalidOperation(str(exc), key="dns_err_api", params={"error": str(exc)}) from None
        await self.repo.delete(target)
        await self._audit(actor_user_id, "dns_record_deleted",
                          {"name": target, "purpose": owned.purpose, "at_cloudflare": deleted})
        return deleted

    # ── the reusable API: zones and records ───────────────────────────────────

    async def token_status(self) -> str:
        """``GET /user/tokens/verify`` of the stored token: "active" when it is usable."""
        self._token()
        return await _api(self.dns.verify_token)

    async def zones(self, page: int = 1, per_page: int = ZONES_PER_PAGE) -> Page[DnsZone]:
        """One page of the zones the stored token sees."""
        self._token()
        return await _api(lambda: self.dns.list_zones(page, per_page))

    async def list_records(self, zone_id: str, page: int = 1, per_page: int = RECORDS_PER_PAGE) -> Page[DnsRecord]:
        """One page of a zone's records, every type."""
        self._token()
        return await _api(lambda: self.dns.list_records(zone_id, page, per_page))

    async def records(self, name: str, rtype: str = "A") -> list[DnsRecord]:
        """The *rtype* records of exactly *name* (its zone found with the stored token)."""
        target = _name(name)
        zone = await self.zone(target)
        return await _api(lambda: self.dns.records(zone.id, target, rtype))

    async def get(self, zone_id: str, record_id: str) -> DnsRecord:
        """The record as Cloudflare holds it now; NotFound when it is gone."""
        self._token()
        try:
            return await self.dns.get_record(zone_id, record_id)
        except DnsApiError as exc:
            if exc.status == 404:
                raise NotFound(str(exc), key="dns_err_record_gone", params={"id": record_id}) from None
            raise InvalidOperation(str(exc), key="dns_err_api", params={"error": str(exc)}) from None

    async def remove_record(self, zone_id: str, record_id: str) -> None:
        """Delete a record by its id — the bot's own journalled writes undoing themselves
        (services/domain_change.py); never the admin's path (:meth:`plan_delete`)."""
        self._token()
        await _api(lambda: self.dns.delete_record(zone_id, record_id))

    async def impact_index(self) -> ImpactIndex:
        """Owners and dependents of every name, read once (a page of the editor)."""
        return await self.impact.index() if self.impact is not None else ImpactIndex()

    async def plan_create(self, actor_user_id: int, zone: DnsZone, spec: RecordSpec) -> RecordPlan:
        await self.users.require_superadmin(actor_user_id)
        after = check_spec(zone, spec)
        return RecordPlan(zone, "create", None, after, await self._impact(None, after))

    async def plan_update(self, actor_user_id: int, zone: DnsZone, record_id: str, spec: RecordSpec) -> RecordPlan:
        await self.users.require_superadmin(actor_user_id)
        before = await self.get(zone.id, record_id)
        _require_editable(before)
        after = check_spec(zone, spec)
        if after.type != before.type:
            raise InvalidOperation("тип записи не меняется", key="dns_err_type_change", params={"type": before.type})
        if after == spec_of(before):
            raise InvalidOperation("ничего не меняется", key="dns_err_no_change", params={"name": before.name})
        return RecordPlan(zone, "update", before, after, await self._impact(before, after))

    async def plan_delete(self, actor_user_id: int, zone: DnsZone, record_id: str) -> RecordPlan:
        await self.users.require_superadmin(actor_user_id)
        before = await self.get(zone.id, record_id)
        _require_editable(before)
        return RecordPlan(zone, "delete", before, None, await self._impact(before, None))

    async def apply(self, actor_user_id: int, plan: RecordPlan, *, ack_owned: bool = False) -> RecordChange:
        """Apply *plan* exactly as it was shown — or refuse: the record changed at
        Cloudflare since (``dns_err_plan_stale``), or it is the bot's own and the
        warning was not acknowledged (``dns_err_owned_needs_ack``). Then verify by
        reading it back, and undo a write that does not hold."""
        await self.users.require_superadmin(actor_user_id)
        if plan.action not in ("create", "update", "delete") or (plan.action != "delete") != (plan.after is not None):
            raise ValueError(f"a malformed DNS plan: {plan.action}")
        if (plan.action == "create") == (plan.before is not None):
            raise ValueError(f"a malformed DNS plan: {plan.action}")
        after = check_spec(plan.zone, plan.after) if plan.after is not None else None
        async with self._write_lock:
            if plan.before is not None:
                try:
                    current = await self.get(plan.zone.id, plan.before.id)
                except NotFound:
                    raise InvalidOperation(
                        "запись уже удалена", key="dns_err_plan_stale", params={"name": plan.before.name},
                    ) from None
                if current != plan.before:
                    raise InvalidOperation("запись изменилась", key="dns_err_plan_stale", params={"name": plan.before.name})
            impact = await self._impact(plan.before, after)
            if impact.owned and not ack_owned:
                raise InvalidOperation(
                    "запись бота", key="dns_err_owned_needs_ack",
                    params={"name": (plan.before.name if plan.before is not None else after.name if after else "")},
                )
            if plan.action == "create":
                assert after is not None
                change = await self._apply_create(plan.zone, after)
            elif plan.action == "update":
                assert after is not None and plan.before is not None
                change = await self._apply_update(plan.zone, plan.before, after)
            else:
                assert plan.before is not None
                change = await self._apply_delete(plan.zone, plan.before)
            await self._note_owned(actor_user_id, plan, change, impact)
        details: dict[str, object] = {
            "zone": plan.zone.name, "verified": change.verified, "rolled_back": change.rolled_back,
        }
        if plan.before is not None:
            details["before"] = _audit_record(spec_of(plan.before))
        if after is not None:
            details["after"] = _audit_record(after)
        if impact.owners:
            details["owned"] = sorted({o.kind for o in impact.owners})
        if impact.dependents:
            details["dependents"] = sorted({f"{d.kind}:{d.detail}" for d in impact.dependents})
        await self._audit(actor_user_id, f"dns_record_admin_{plan.action}", details)
        return change

    async def _apply_create(self, zone: DnsZone, spec: RecordSpec) -> RecordChange:
        written = await _api(lambda: self.dns.create_record(zone.id, spec))
        held = await self._read_back(zone, written.id)
        if held is not None and same(held, spec):
            return RecordChange("create", held, verified=True)
        undone = await self._best_effort(lambda: self.dns.delete_record(zone.id, written.id))
        return RecordChange("create", None if undone else held, verified=False, rolled_back=undone)

    async def _apply_update(self, zone: DnsZone, before: DnsRecord, spec: RecordSpec) -> RecordChange:
        await _api(lambda: self.dns.update_record(zone.id, before.id, spec))
        held = await self._read_back(zone, before.id)
        if held is not None and same(held, spec):
            return RecordChange("update", held, verified=True)
        undone = await self._best_effort(lambda: self.dns.update_record(zone.id, before.id, spec_of(before)))
        return RecordChange("update", await self._read_back(zone, before.id), verified=False, rolled_back=undone)

    async def _apply_delete(self, zone: DnsZone, before: DnsRecord) -> RecordChange:
        await _api(lambda: self.dns.delete_record(zone.id, before.id))
        try:
            held = await self.dns.get_record(zone.id, before.id)
        except DnsApiError as exc:
            # 404: gone, as asked. Any other failure: the read-back says nothing.
            return RecordChange("delete", None, verified=exc.status == 404)
        return RecordChange("delete", held, verified=False)

    async def _read_back(self, zone: DnsZone, record_id: str) -> DnsRecord | None:
        try:
            return await self.dns.get_record(zone.id, record_id)
        except DnsApiError as exc:
            logger.warning("DNS: the record %s could not be read back (%s)", record_id, exc)
            return None

    @staticmethod
    async def _best_effort(call: Callable[[], Awaitable[Any]]) -> bool:
        try:
            await call()
        except DnsApiError as exc:
            logger.warning("DNS: the rollback of a record failed (%s)", exc)
            return False
        return True

    async def _impact(self, before: DnsRecord | None, after: RecordSpec | None) -> RecordImpact:
        index = await self.impact_index()
        impact = RecordImpact()
        for record in (before, after):
            if record is not None:
                impact = impact.merged(index.of(record.name, record.type))
        return impact

    async def _note_owned(self, actor_user_id: int, plan: RecordPlan, change: RecordChange, impact: RecordImpact) -> None:
        """An owned row (``dns_records``) follows the admin's change of its record: the
        new address of a record that keeps its name (the bot's next write keeps it), an
        error note when the record was renamed away or deleted (the bot writes it again
        on its next switch / IP change)."""
        if not impact.owned or plan.before is None or plan.before.type != "A":
            return
        row = await self.repo.get(plan.before.name)
        if row is None:
            return
        if row.record_id and plan.before.id != row.record_id:
            # Another A record of the owned name (or one that replaced the bot's out of band):
            # not the bot's. Its id never goes into the row — delete_a would delete it at
            # Cloudflare as the bot's own (Codex, PR #413).
            return
        now = self.clock.now()
        record = change.record
        if plan.action == "update" and record is not None and record.name == row.name and change.verified:
            await self.repo.save(
                row.name, purpose=row.purpose, content=record.content, zone_id=plan.zone.id, record_id=record.id,
                adopted=row.adopted, now=now, actor=actor_user_id,
            )
        elif plan.action == "delete" or (record is not None and record.name != row.name):
            await self.repo.record_error(row.name, f"{plan.action}d in the DNS editor by {actor_user_id}", now=now)

    # ── misc ──────────────────────────────────────────────────────────────────

    def _token(self) -> str:
        try:
            return self.token_file.load()
        except DnsTokenMissing as exc:
            raise InvalidOperation(str(exc), key="dns_err_no_token") from None

    async def _audit(self, actor_user_id: int | None, action: str, details: dict[str, object]) -> None:
        await self.audit.write_best_effort(
            actor_user_id=actor_user_id, action=action, entity_type=AuditEntityType.DNS, entity_id=None, details=details,
        )


def _name(value: str) -> str:
    name = (value or "").strip().lower().rstrip(".")
    if not valid_dns_name(name):
        raise InvalidOperation("не DNS-имя", key="dns_err_bad_name", params={"value": name})
    return name


def _ipv4(value: str) -> str:
    parsed = validators.ipv4_address(value)
    if parsed is None:
        raise InvalidOperation("не IPv4", key="dns_err_bad_ipv4", params={"value": value})
    return str(parsed)


async def _api(call: Callable[[], Awaitable[_T]]) -> _T:
    """A Cloudflare call; its failure (Cloudflare's text, or the network's) as ``dns_err_api``."""
    try:
        return await call()
    except DnsApiError as exc:
        raise InvalidOperation(str(exc), key="dns_err_api", params={"error": str(exc)}) from None


# ── records: what the admin may write ─────────────────────────────────────────


def record_name(zone: DnsZone, raw: str) -> str:
    """The full name of a record typed as Cloudflare's own panel takes it: «@» (or
    nothing) is the zone itself, a name outside the zone gets the zone appended."""
    value = (raw or "").strip().lower().rstrip(".")
    if value in ("", "@"):
        return zone.name
    if value != zone.name and not value.endswith("." + zone.name):
        value = f"{value}.{zone.name}"
    labels = value.split(".")
    first, rest = labels[0], labels[1:]
    ok = len(value) <= 253 and (first == "*" or bool(_RECORD_LABEL.fullmatch(first)))
    if not ok or not all(_RECORD_LABEL.fullmatch(label) for label in rest):
        raise InvalidOperation("не DNS-имя", key="dns_err_bad_name", params={"value": value})
    return value


def spec_of(record: DnsRecord) -> RecordSpec:
    return RecordSpec(
        type=record.type, name=record.name, content=record.content, ttl=record.ttl,
        proxied=record.proxied if record.type in PROXIABLE_TYPES else False,
        priority=record.priority if record.type == "MX" else None,
    )


def check_spec(zone: DnsZone, spec: RecordSpec) -> RecordSpec:
    """*spec* as it may be sent: an editable type, a name inside *zone*, a content of its
    type (normalised), a TTL of «Auto» or 60 s … 1 day (a proxied record's is «Auto»),
    proxied only where Cloudflare can proxy. InvalidOperation names what is wrong."""
    rtype = (spec.type or "").upper()
    if rtype not in EDITABLE_TYPES:
        raise InvalidOperation("тип только для чтения", key="dns_err_type_read_only", params={"type": rtype or "?"})
    name = record_name(zone, spec.name)
    content, priority = _content(rtype, spec.content, name, spec.priority)
    proxied = bool(spec.proxied)
    if proxied and rtype not in PROXIABLE_TYPES:
        raise InvalidOperation("не проксируется", key="dns_err_not_proxiable", params={"type": rtype})
    ttl = AUTO_TTL if proxied else spec.ttl
    if ttl != AUTO_TTL and not TTL_MIN <= ttl <= TTL_MAX:
        raise InvalidOperation("плохой TTL", key="dns_err_bad_ttl", params={"value": ttl, "min": TTL_MIN, "max": TTL_MAX})
    return RecordSpec(type=rtype, name=name, content=content, ttl=ttl, proxied=proxied, priority=priority)


def parse_ttl(raw: str) -> int:
    """«auto» / «1» → Cloudflare's Auto; else seconds (``300``, ``5m``, ``1h``, ``1d``)."""
    value = (raw or "").strip().lower()
    if value in ("auto", "авто", "1"):
        return AUTO_TTL
    match = re.fullmatch(r"(\d{1,6})\s*([smhdсмчд]?)", value)
    if match is None:
        raise InvalidOperation("плохой TTL", key="dns_err_bad_ttl", params={"value": raw, "min": TTL_MIN, "max": TTL_MAX})
    unit = {"": 1, "s": 1, "с": 1, "m": 60, "м": 60, "h": 3600, "ч": 3600, "d": 86400, "д": 86400}[match.group(2)]
    return int(match.group(1)) * unit


def _content(rtype: str, raw: str, name: str, priority: int | None) -> tuple[str, int | None]:
    value = (raw or "").strip()
    if not value or (rtype != "TXT" and _CONTROL.search(value)):
        raise InvalidOperation("пустое значение", key="dns_err_bad_content", params={"type": rtype, "value": value[:64]})
    if rtype == "A":
        try:
            return str(ipaddress.IPv4Address(value)), None
        except ValueError:
            raise InvalidOperation("не IPv4", key="dns_err_bad_ipv4", params={"value": value[:64]}) from None
    if rtype == "AAAA":
        try:
            return ipaddress.IPv6Address(value).compressed, None
        except ValueError:
            raise InvalidOperation("не IPv6", key="dns_err_bad_ipv6", params={"value": value[:64]}) from None
    if rtype == "TXT":
        if len(value) > TXT_MAX or _CONTROL.search(value):
            raise InvalidOperation("плохой TXT", key="dns_err_bad_txt", params={"max": TXT_MAX})
        return value, None
    if rtype == "MX":
        parts = value.split()
        if len(parts) == 2 and parts[0].isdigit():
            priority, value = int(parts[0]), parts[1]
        elif len(parts) != 1:
            raise InvalidOperation("плохой MX", key="dns_err_bad_content", params={"type": rtype, "value": value[:64]})
        priority = 10 if priority is None else priority
        if not 0 <= priority <= 65535:
            raise InvalidOperation("плохой приоритет", key="dns_err_bad_content", params={"type": rtype, "value": str(priority)})
    target = value.lower().rstrip(".")
    labels = target.split(".")
    if len(target) > 253 or len(labels) < 2 or not all(_RECORD_LABEL.fullmatch(label) for label in labels):
        raise InvalidOperation("не DNS-имя", key="dns_err_bad_content", params={"type": rtype, "value": value[:64]})
    if rtype == "CNAME" and target == name:
        raise InvalidOperation("CNAME на себя", key="dns_err_cname_loop", params={"name": name})
    return target, priority if rtype == "MX" else None


def same(record: DnsRecord, spec: RecordSpec) -> bool:
    """Cloudflare holds *spec* (its content compared as Cloudflare may write it back:
    a TXT in quotes, a host name with a trailing dot or in capitals)."""
    if record.type != spec.type or record.name != spec.name.lower():
        return False
    if record.type in PROXIABLE_TYPES and record.proxied != spec.proxied:
        return False
    if not spec.proxied and record.ttl != spec.ttl:
        return False
    if record.type == "MX" and record.priority != spec.priority:
        return False
    return _norm(record.type, record.content) == _norm(spec.type, spec.content)


def _norm(rtype: str, content: str) -> str:
    value = content.strip()
    if rtype == "TXT":
        return value[1:-1] if len(value) >= 2 and value[0] == value[-1] == '"' else value
    if rtype in ("CNAME", "MX"):
        return value.lower().rstrip(".")
    if rtype == "AAAA":
        try:
            return ipaddress.IPv6Address(value).compressed
        except ValueError:
            return value
    return value


def _require_editable(record: DnsRecord) -> None:
    if record.type not in EDITABLE_TYPES:
        raise InvalidOperation("тип только для чтения", key="dns_err_type_read_only", params={"type": record.type})


def _audit_record(spec: RecordSpec) -> dict[str, object]:
    data: dict[str, object] = {"type": spec.type, "name": spec.name, "content": spec.content[:200], "ttl": spec.ttl}
    if spec.type in PROXIABLE_TYPES:
        data["proxied"] = spec.proxied
    if spec.type == "MX":
        data["priority"] = spec.priority
    return data


def with_field(spec: RecordSpec, **changes: Any) -> RecordSpec:
    """*spec* with some fields replaced (the editor changes one at a time)."""
    return replace(spec, **changes)


async def _write(call: Callable[[], Awaitable[DnsRecord]]) -> DnsRecord:
    try:
        return await call()
    except DnsApiError as exc:
        raise InvalidOperation(str(exc), key="dns_err_api", params={"error": str(exc)}) from None
