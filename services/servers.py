"""«🖥 Серверы»: what the bot hands out through the main server and each relay (docs/servers.md).

One :class:`models.dto.ServerPolicy` per server is the only source of that; this service is
its only writer. Who asks it: the single keys (services/xray.py, hysteria.py, awg.py — under
the lock a key is written under), the subscriptions and their synchronisation
(services/key_bundles.py), the choice screen and the subscription endpoint.

* The switches (:meth:`ServerService.set_subs`, ``set_hidden``, ``set_singles``,
  ``set_protocol``) touch no key: switched back, everything is as it was. One that would
  leave the subscriptions of a template with nothing to serve is refused.
* Closing (:meth:`ServerService.close`) first stops handing out and waits for the keys that
  are being issued at that very moment, then :meth:`ServerService.run_close` revokes what
  there is through the paths a single key and a subscription are revoked through. What it
  covers is the policy itself, so a run repeated — by the admin or by a bot that restarted —
  does what is left. A subscription keeps its link and is never left empty.
* :meth:`ServerService.reopen` hands out again; the keys come back with
  :meth:`services.key_bundles.KeyBundleService.reconcile_server_members`.
* :meth:`ServerService.begin_notice`: the owners of the revoked single keys are told once.

The ports of the main server stay open: a key «через relay» goes on working directly for
somebody who puts the main server's address into it by hand.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace

from adapters.clock import ClockProvider
from models.dto import (
    CLOSED_ALL,
    CLOSED_SINGLES,
    CLOSED_SUBS,
    SERVER_CLOSED,
    SERVER_PROTOCOLS,
    SERVER_SINGLES,
    SUBS_OFF,
    SUBS_ON,
    ServerPolicy,
    User,
    VpnKey,
)
from models.enums import AuditEntityType, UserRole, VpnKeyType
from repositories.key_templates import KeyTemplateRepository
from repositories.relays import MAIN_SERVER_ID, RelayRepository, ServerUsage, SingleKeyRef
from repositories.users import UserRepository
from services.audit import AuditService
from services.errors import InvalidOperation
from services.key_bundles import KeyBundleService, ReconcileSummary, ServerMembersAction
from services.key_templates import BundleTemplate
from services.key_templates_admin import SINGLE_MEMBERS
from services.relay import RelaySnapshot, relay_available, server_title, single_routes
from services.relays import RelayService
from services.template_text import template_title
from services.users import UserService

Revoker = Callable[[int, int], Awaitable[VpnKey]]
Progress = Callable[[int, int], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class Server:
    """One server of the section: the main one (id 0, ``name`` None) or a relay."""

    id: int
    name: str | None
    title: str
    policy: ServerPolicy
    enabled: bool = True


@dataclass(frozen=True, slots=True)
class ServerView:
    """What a server's page says."""

    server: Server
    usage: ServerUsage
    # The titles of the templates it is hidden in.
    hidden: tuple[str, ...]
    # Through how many servers subscriptions get keys, this one included or not.
    paths: int
    servers: int
    # People whose single keys the closing revoked and nobody told yet.
    to_notify: int = 0


@dataclass(frozen=True, slots=True)
class ClosePlan:
    server: Server
    scope: str
    # What happens to the subscriptions; None: the closing leaves them alone.
    bundles: ReconcileSummary | None
    singles: int
    people: int
    # Who is left without any working key.
    cut_off: tuple[User, ...]
    # Servers subscriptions get keys through afterwards.
    paths: int
    # Templates that give nothing afterwards (no new subscription from them).
    empty: tuple[str, ...]

    @property
    def nothing(self) -> bool:
        return not self.singles and not (self.bundles is not None and self.bundles.keys_to_delete)


@dataclass(frozen=True, slots=True)
class CloseReport:
    bundles: ReconcileSummary | None
    revoked: int
    # (key id, why) of the single keys that are still there.
    failed: tuple[tuple[int, Exception], ...] = ()
    # Bundles and single keys not reached (the bot is stopping).
    remaining: int = 0


@dataclass(frozen=True, slots=True)
class NoticeTo:
    """One person to tell and the single keys of theirs that were revoked."""

    user: User
    key_ids: tuple[int, ...] = field(default=())


class ServerService:
    def __init__(
        self,
        *,
        relays: RelayService,
        bundles: KeyBundleService,
        templates: KeyTemplateRepository,
        users: UserService,
        users_repo: UserRepository,
        audit: AuditService,
        clock: ClockProvider,
        revokers: Mapping[VpnKeyType, Revoker],
        settle: Sequence[Callable[[], Awaitable[None]]] = (),
    ) -> None:
        self.relays = relays
        self.repo: RelayRepository = relays.relays
        self.bundles = bundles
        self.templates = templates
        self.users = users
        self.users_repo = users_repo
        self.audit = audit
        self.clock = clock
        # How a single key of each type is revoked, and what to wait for so that no key
        # whose policy was read before a closing is written after it.
        self.revokers = revokers
        self._settle = tuple(settle)

    # ── reading ──────────────────────────────────────────────────────────────

    async def servers(self, actor_user_id: int) -> list[ServerView]:
        """Every server, the main one first."""
        await self.users.require_superadmin(actor_user_id)
        return await self._views(await self.relays.load_snapshot())

    async def view(self, actor_user_id: int, server_id: int) -> ServerView:
        await self.users.require_superadmin(actor_user_id)
        for view in await self._views(await self.relays.load_snapshot(), only=server_id):
            return view
        raise InvalidOperation("no such server", key="srv_err_gone")

    async def _views(self, snapshot: RelaySnapshot, only: int | None = None) -> list[ServerView]:
        usage = await self.repo.server_usage()
        titles = {tpl.id: template_title(tpl) for tpl in await self.templates.list_all()}
        servers = _servers(snapshot)
        views = []
        for server in servers:
            if only is not None and server.id != only:
                continue
            views.append(ServerView(
                server, usage.get(server.name, ServerUsage()),
                tuple(title for template_id, title in titles.items() if template_id in server.policy.hidden),
                paths=len(snapshot.subscription_servers), servers=len(servers),
                to_notify=len(await self._to_notify(server)) if only is not None else 0,
            ))
        return views

    async def templates_of(self, actor_user_id: int) -> list[BundleTemplate]:
        await self.users.require_superadmin(actor_user_id)
        return await self.templates.list_all()

    # ── the switches ─────────────────────────────────────────────────────────

    async def set_subs(self, actor_user_id: int, server_id: int, on: bool) -> ServerPolicy:
        """Whether subscriptions get and serve its keys («в подписках»)."""

        def change(policy: ServerPolicy) -> ServerPolicy:
            if policy.closed_for_subs:
                raise InvalidOperation("the server is closed", key="srv_err_closed")
            return replace(policy, subs=SUBS_ON if on else SUBS_OFF)

        return await self._switch(actor_user_id, server_id, change)

    async def set_hidden(self, actor_user_id: int, server_id: int, template_id: int, hidden: bool) -> ServerPolicy:
        if await self.templates.get(template_id) is None:
            await self.users.require_superadmin(actor_user_id)
            raise InvalidOperation("template not found", key="tpl_err_missing")
        return await self._switch(actor_user_id, server_id, lambda policy: replace(
            policy, hidden=policy.hidden | {template_id} if hidden else policy.hidden - {template_id}))

    async def set_singles(self, actor_user_id: int, server_id: int, who: str) -> ServerPolicy:
        def change(policy: ServerPolicy) -> ServerPolicy:
            if who not in SERVER_SINGLES:
                raise InvalidOperation("unknown value", key="srv_err_value")
            if policy.closed_for_singles:
                raise InvalidOperation("the server is closed", key="srv_err_closed")
            return replace(policy, singles=who)

        return await self._switch(actor_user_id, server_id, change)

    async def set_protocol(self, actor_user_id: int, server_id: int, protocol: str, on: bool) -> ServerPolicy:
        def change(policy: ServerPolicy) -> ServerPolicy:
            if protocol not in SERVER_PROTOCOLS:
                raise InvalidOperation("unknown value", key="srv_err_value")
            return replace(policy, protocols_off=policy.protocols_off - {protocol} if on
                           else policy.protocols_off | {protocol})

        return await self._switch(actor_user_id, server_id, change)

    async def _switch(
        self, actor_user_id: int, server_id: int, change: Callable[[ServerPolicy], ServerPolicy]
    ) -> ServerPolicy:
        await self.users.require_superadmin(actor_user_id)

        async def checked(snapshot: RelaySnapshot, server: str | None, before: ServerPolicy) -> ServerPolicy:
            after = change(before)
            usage = await self.templates.usage()
            emptied = [name for name, used in await self._emptied(snapshot, snapshot.with_policy(server, after), usage) if used]
            if emptied:
                raise InvalidOperation(
                    "subscriptions would serve nothing", key="srv_err_would_be_empty",
                    params={"templates": ", ".join(f"«{name}»" for name in emptied)},
                )
            return after

        before, after = await self.relays.change_policy(server_id, checked)
        if after != before:
            await self._audit(actor_user_id, "server_policy_changed", server_id, _changes(before, after))
        return after

    async def _emptied(
        self, before: RelaySnapshot, after: RelaySnapshot, usage: Mapping[int, int]
    ) -> list[tuple[str, int]]:
        """The templates that serve something under *before* and nothing under *after*, with
        their number of active subscriptions."""
        return [
            (template_title(tpl), usage.get(tpl.id, 0)) for tpl in await self.templates.list_all()
            if await self.bundles.template_served(tpl, before) and not await self.bundles.template_served(tpl, after)
        ]

    # ── closing ──────────────────────────────────────────────────────────────

    async def close_plan(self, actor_user_id: int, server_id: int, scope: str, *,
                         on_progress: Callable[[int, int], Awaitable[None]] | None = None) -> ClosePlan:
        """What :meth:`close` and :meth:`run_close` would do now. Writes nothing."""
        await self.users.require_superadmin(actor_user_id)
        snapshot = await self.relays.load_snapshot()
        server = _server(snapshot, server_id)
        after = snapshot.with_policy(server.name, self._closed(server.policy, scope))
        covers = after.policy(server.name)
        bundles = None
        people: set[int] = set()
        if covers.closed_for_subs:
            people |= await self.repo.server_owners(server.name, bundled=True)
            if self.bundles.settings.subscription_enabled:
                bundles = await self.bundles.reconcile_server_members(
                    server.name, ServerMembersAction.REMOVE, actor_user_id=actor_user_id, dry_run=True, snapshot=after,
                    on_progress=on_progress)
        singles: list[SingleKeyRef] = []
        cut_off: set[int] = set()
        if covers.closed_for_singles:
            singles = await self.repo.single_keys(server.name)
            owners = {key.owner_user_id for key in singles if not key.expired}
            people |= owners
            # A subscription is never left empty, so whoever has one keeps an access.
            cut_off = owners - {
                owner for owner, relay, bundled in await self.repo.other_keys_of_single_owners(server.name)
                if bundled or relay is None or relay_available(after, relay)
            }
        names = await self.users_repo.list_by_ids(sorted(cut_off))
        return ClosePlan(
            server, scope, bundles, len(singles), len(people),
            tuple(names[user_id] for user_id in sorted(cut_off) if user_id in names),
            paths=len(after.subscription_servers),
            empty=tuple(name for name, _used in await self._emptied(snapshot, after, {})),
        )

    async def close(self, actor_user_id: int, server_id: int, scope: str) -> ServerPolicy:
        """Stop handing out what *scope* covers (on top of what is closed already) and wait
        until everything issued under the old policy is written. Revokes nothing yet."""
        await self.users.require_superadmin(actor_user_id)

        async def closed(_snapshot: RelaySnapshot, _server: str | None, before: ServerPolicy) -> ServerPolicy:
            return self._closed(before, scope)

        before, after = await self.relays.change_policy(server_id, closed)
        if after != before:
            await self._audit(actor_user_id, "server_closed", server_id, {"scope": after.closed})
        for settled in self._settle:
            await settled()
        return after

    def _closed(self, policy: ServerPolicy, scope: str) -> ServerPolicy:
        if scope not in SERVER_CLOSED:
            raise InvalidOperation("unknown value", key="srv_err_value")
        if policy.closed in (scope, CLOSED_ALL):
            return policy
        singles = scope != CLOSED_SUBS
        return replace(
            policy, closed=CLOSED_ALL if policy.closed else scope,
            closed_at=self.clock.now() if singles or not policy.closed else policy.closed_at,
            notified_at=None if singles else policy.notified_at,
        )

    async def run_close(
        self, actor_user_id: int, server_id: int, *, on_progress: Progress | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> CloseReport:
        """Revoke the keys a closed server still has, as its policy says. Repeated, it does
        what is left; one key's error never stops the rest."""
        await self.users.require_superadmin(actor_user_id)
        server = _server(await self.relays.load_snapshot(), server_id)
        policy = server.policy
        if not policy.closed:
            raise InvalidOperation("the server is not closed", key="srv_err_not_closed")
        async with self.bundles.still():
            singles = await self.repo.single_keys(server.name) if policy.closed_for_singles else []
        bundles = None
        done = 0
        if policy.closed_for_subs and self.bundles.settings.subscription_enabled:

            async def bundle_progress(count: int, total: int) -> None:
                nonlocal done
                done = count
                if on_progress is not None:
                    await on_progress(count, total + len(singles))

            bundles = await self.bundles.reconcile_server_members(
                server.name, ServerMembersAction.REMOVE, actor_user_id=actor_user_id, on_progress=bundle_progress,
                should_stop=should_stop)
        revoked, failed = 0, []
        remaining = bundles.remaining if bundles is not None else 0
        for index, key in enumerate(singles):
            if remaining or (should_stop is not None and should_stop()):
                remaining += len(singles) - index
                break
            try:
                await self.revokers[key.key_type](actor_user_id, key.id)
                revoked += 1
            except Exception as exc:
                failed.append((key.id, exc))
            if on_progress is not None:
                await on_progress(done + index + 1, done + len(singles))
        report = CloseReport(bundles, revoked, tuple(failed), remaining)
        await self._audit(actor_user_id, "server_keys_revoked", server_id, {
            "scope": policy.closed, "singles_revoked": revoked, "singles_failed": [key_id for key_id, _ in failed],
            "bundle_keys_deleted": bundles.keys_deleted if bundles is not None else 0, "remaining": remaining,
        })
        return report

    async def reopen(self, actor_user_id: int, server_id: int) -> ServerPolicy:
        """Hand out again what the switches say, as before the closing."""
        await self.users.require_superadmin(actor_user_id)

        async def opened(_snapshot: RelaySnapshot, _server: str | None, before: ServerPolicy) -> ServerPolicy:
            return replace(before, closed="", closed_at=None, notified_at=None)

        before, after = await self.relays.change_policy(server_id, opened)
        if after != before:
            await self._audit(actor_user_id, "server_opened", server_id, {"scope": before.closed})
        return after

    # ── telling the owners of the revoked single keys ────────────────────────

    async def notice(self, actor_user_id: int, server_id: int) -> tuple[Server, list[NoticeTo]]:
        """Who would be told about the closing now; refused when a new key could not be made."""
        await self.users.require_superadmin(actor_user_id)
        snapshot = await self.relays.load_snapshot()
        server = _server(snapshot, server_id)
        people = await self._to_notify(server)
        if not people:
            raise InvalidOperation("nobody to tell", key="srv_err_nobody")
        if not self.replacement(snapshot):
            raise InvalidOperation("no server issues single keys", key="srv_err_no_replacement")
        return server, people

    @staticmethod
    def replacement(snapshot: RelaySnapshot) -> bool:
        """Whether an ordinary user can issue any single key at all."""
        return any(single_routes(snapshot, member, admin=False) for member in SINGLE_MEMBERS)

    async def begin_notice(self, actor_user_id: int, server_id: int) -> list[NoticeTo]:
        """Mark the owners told, so that nobody is told twice, and answer who they are."""
        _server_now, people = await self.notice(actor_user_id, server_id)

        async def told(_snapshot: RelaySnapshot, _server: str | None, before: ServerPolicy) -> ServerPolicy:
            if before.notified_at is not None or not before.closed_for_singles:
                raise InvalidOperation("already told", key="srv_err_nobody")
            return replace(before, notified_at=self.clock.now())

        await self.relays.change_policy(server_id, told)
        await self._audit(actor_user_id, "server_notice_started", server_id, {"people": len(people)})
        return people

    async def continue_notice(self, actor_user_id: int, server_id: int, after_user_id: int) -> list[NoticeTo]:
        """The people of a notice that was cut short whom nobody tried yet: those after
        *after_user_id*, in the order they are told. Cut short before anybody was marked
        told, it begins now."""
        await self.users.require_superadmin(actor_user_id)
        server = _server(await self.relays.load_snapshot(), server_id)
        if server.policy.notified_at is None:
            return await self.begin_notice(actor_user_id, server_id)
        return [to for to in await self._to_notify(server, told=True) if to.user.telegram_user_id > after_user_id]

    async def _to_notify(self, server: Server, *, told: bool = False) -> list[NoticeTo]:
        """The owners of the single keys the closing revoked who may issue a new one, by id."""
        policy = server.policy
        if not policy.closed_for_singles or policy.closed_at is None or (policy.notified_at is not None and not told):
            return []
        keys: dict[int, list[int]] = {}
        for key in await self.repo.revoked_singles(server.name, policy.closed_at):
            keys.setdefault(key.owner_user_id, []).append(key.id)
        users = await self.users_repo.list_by_ids(sorted(keys))
        return [
            NoticeTo(users[user_id], tuple(ids)) for user_id, ids in sorted(keys.items())
            if user_id in users and users[user_id].role in (UserRole.APPROVED_USER, UserRole.SUPERADMIN)
        ]

    async def _audit(self, actor_user_id: int, action: str, server_id: int, details: dict[str, object]) -> None:
        relay = self.relays.snapshot.by_id(server_id)
        await self.audit.write_best_effort(
            actor_user_id=actor_user_id, action=action, entity_type=AuditEntityType.RELAY, entity_id=server_id,
            details={"server": relay.name if relay is not None else "main", **details})


def _servers(snapshot: RelaySnapshot) -> list[Server]:
    return [
        Server(MAIN_SERVER_ID, None, server_title(snapshot, None), snapshot.main),
        *(Server(relay.id, relay.name, relay.label, relay.policy, relay.enabled) for relay in snapshot.relays),
    ]


def _server(snapshot: RelaySnapshot, server_id: int) -> Server:
    for server in _servers(snapshot):
        if server.id == server_id:
            return server
    raise InvalidOperation("no such server", key="srv_err_gone")


def _changes(before: ServerPolicy, after: ServerPolicy) -> dict[str, object]:
    def value(policy: ServerPolicy, name: str) -> object:
        got = getattr(policy, name)
        return sorted(got) if isinstance(got, frozenset) else got

    return {"changes": {
        name: {"before": value(before, name), "after": value(after, name)}
        for name in ("subs", "hidden", "singles", "protocols_off") if getattr(before, name) != getattr(after, name)
    }}


__all__ = ["CLOSED_ALL", "CLOSED_SINGLES", "CLOSED_SUBS", "ClosePlan", "CloseReport", "NoticeTo", "Server",
           "ServerService", "ServerView"]
