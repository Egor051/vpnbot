"""The routing rules the subscriptions carry: the only writer of them (docs/routing.md).

Profiles (create, change, delete, the default one), the switch of the whole feature, what a
template gives its subscriptions, and a person's own switch on their subscription. Every method
checks the role itself. What is served, and when «off» is said, is services/routing_profiles.py's
and subscription_server/render.py's; nothing here changes a key or the body of a subscription.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

from adapters.clock import ClockProvider
from models.dto import KeyBundle, VpnKey
from models.enums import AuditEntityType, KeyBundleStatus, VpnKeyStatus, VpnKeyType
from repositories.key_bundles import KeyBundleRepository
from repositories.key_templates import KeyTemplateRepository
from repositories.routing_profiles import RoutingRepository
from services import routing_profiles as rp
from services.audit import AuditService
from services.document_text import Problem
from services.errors import InvalidOperation
from services.geo_admin import GeoService
from services.geo_serving import undressed
from services.key_templates import BundleTemplate
from services.routing_document import parse_profile
from services.routing_profiles import RoutingChoice, RoutingProfile, RoutingSettings
from services.users import UserService

PROFILES_MAX = 20


class StaleRouting(InvalidOperation):
    """The profile was changed by somebody else meanwhile: nothing was written."""

    def __init__(self) -> None:
        super().__init__("the profile was changed meanwhile", key="tpl_doc_err_stale")


@dataclass(frozen=True, slots=True)
class RoutingRow:
    profile: RoutingProfile
    default: bool
    # The templates that chose it by name.
    templates: int


@dataclass(frozen=True, slots=True)
class RoutingOverview:
    settings: RoutingSettings
    rows: tuple[RoutingRow, ...]
    # The active subscriptions whose template gives them rules, and those whose template gives none.
    served: int
    without: int

    @property
    def default(self) -> RoutingProfile | None:
        return next((row.profile for row in self.rows if row.default), None)


@dataclass(frozen=True, slots=True)
class RoutingDraft:
    """A profile as it would be saved. *old* None: a new one. *version*: of *old*, what :meth:`RoutingService.save`
    expects; *stale*: the text was made from another state."""

    data: dict[str, Any]
    problems: tuple[Problem, ...]
    old: RoutingProfile | None = None
    version: str = ""
    stale: bool = False


@dataclass(frozen=True, slots=True)
class PersonRouting:
    """The switch on the card of a subscription. *russia*: the profile sends Russian sites past the VPN."""

    on: bool
    russia: bool


class RoutingService:
    def __init__(
        self, *, repo: RoutingRepository, templates: KeyTemplateRepository, bundles: KeyBundleRepository,
        users: UserService, audit: AuditService, clock: ClockProvider,
        bundle_for: Callable[[int, int], Awaitable[KeyBundle]], key_for: Callable[[int, int], Awaitable[VpnKey]],
        in_bundle: Callable[[int], Awaitable[bool]], geo: GeoService | None = None,
    ) -> None:
        """*bundle_for* / *key_for* (actor, id): the subscription / the key the actor may see, or an error.
        *in_bundle*: whether a key belongs to a subscription, which has rules of its own.
        *geo*: the geo files the rules are looked up in (docs/geo-files.md); it follows every change."""
        self.repo = repo
        self.templates = templates
        self.bundles = bundles
        self.users = users
        self.audit = audit
        self.clock = clock
        self.bundle_for = bundle_for
        self.key_for = key_for
        self.in_bundle = in_bundle
        self.geo = geo
        # From a check to the write that relies on it.
        self._lock = asyncio.Lock()

    def _unix(self) -> int:
        return int(datetime.fromisoformat(self.clock.now()).timestamp())

    # ── reading ──────────────────────────────────────────────────────────────

    async def overview(self, actor_user_id: int) -> RoutingOverview:
        await self.users.require_superadmin(actor_user_id)
        settings, profiles = await self.repo.settings(), await self.repo.list_all()
        templates, usage = await self.templates.list_all(), await self.templates.usage()
        chosen = [tpl.routing.profile for tpl in templates if not tpl.routing.none]
        default = _default_of(settings, profiles)
        return RoutingOverview(
            settings, tuple(RoutingRow(p, p.id == default, chosen.count(p.id)) for p in profiles),
            served=sum(usage.get(tpl.id, 0) for tpl in templates if not tpl.routing.none),
            without=sum(usage.get(tpl.id, 0) for tpl in templates if tpl.routing.none))

    async def profile(self, actor_user_id: int, profile_id: int) -> RoutingRow:
        overview = await self.overview(actor_user_id)
        row = next((row for row in overview.rows if row.profile.id == profile_id), None)
        if row is None:
            raise InvalidOperation("no such routing profile", key="rt_err_missing")
        return row

    async def free_name(self, name: str) -> str:
        """*name*, or it with the first free number: two profiles of one name are one to an app."""
        taken = {profile.name.casefold() for profile in await self.repo.list_all()}
        for n in range(1, len(taken) + 2):
            made = name if n == 1 else f"{name[:rp.NAME_MAX - 4].rstrip()} {n}"
            if made.casefold() not in taken:
                return made
        raise AssertionError("unreachable: more numbers than names")

    # ── profiles ─────────────────────────────────────────────────────────────

    async def _get(self, profile_id: int) -> RoutingProfile:
        profile = await self.repo.get(profile_id)
        if profile is None:
            raise InvalidOperation("no such routing profile", key="rt_err_missing")
        return profile

    async def _problems(self, data: Mapping[str, Any], profile_id: int) -> tuple[Problem, ...]:
        """All that is wrong with saving *data* as profile *profile_id* (0: a new one)."""
        found = [Problem(problem.error) for problem in rp.check(data)]
        others = [profile for profile in await self.repo.list_all() if profile.id != profile_id]
        name = data.get(rp.NAME)
        if isinstance(name, str) and any(profile.name.casefold() == name.casefold() for profile in others):
            found.append(Problem(InvalidOperation("the name is taken", key="rt_err_name_taken", params={"name": name[:rp.NAME_MAX]})))
        if self.geo is not None and not found:
            found += [Problem(error) for error in await self.geo.problems(data)]
        return tuple(found)

    async def _follow(self) -> None:
        """What the profiles in use name changed: the geo files the bot gives follow."""
        if self.geo is not None:
            await self.geo.follow()

    async def link(self, client: str, data: Mapping[str, Any]) -> str:
        """The link that adds the profile to *client*, as the subscription would carry it."""
        return rp.link(client, data if self.geo is None else await self.geo.dress(data))

    async def draft(self, actor_user_id: int, profile_id: int, data: Mapping[str, Any]) -> RoutingDraft:
        """*data* checked as a new state of the profile (0: as a new one). Nothing is written."""
        await self.users.require_superadmin(actor_user_id)
        old = await self._get(profile_id) if profile_id else None
        new = undressed(data)
        if old is not None:
            new = rp.changed(new, **{rp.NAME: old.name})
        return RoutingDraft(new, await self._problems(new, profile_id), old, rp.version(old.data) if old is not None else "")

    async def draft_text(self, actor_user_id: int, profile_id: int, text: str, base: Mapping[str, Any]) -> RoutingDraft:
        """What *text* — written from *base* — makes of the profile."""
        await self.users.require_superadmin(actor_user_id)
        old = await self._get(profile_id) if profile_id else None
        source = old.data if old is not None else base
        doc, problems = parse_profile(text, source, named=old is not None)
        if not problems:
            problems = await self._problems(doc.data, profile_id)
        version = rp.version(source)
        return RoutingDraft(doc.data, problems, old, version if old is not None else "",
                            stale=old is not None and doc.version is not None and doc.version != version)

    async def save(self, actor_user_id: int, profile_id: int, data: Mapping[str, Any], *, expected: str) -> RoutingProfile:
        """Save over the state of version *expected* (:class:`StaleRouting` when it is another by now), or
        make a new profile (*profile_id* 0). The subscriptions carry it from their next fetch on."""
        await self.users.require_superadmin(actor_user_id)
        async with self._lock:
            old = await self._get(profile_id) if profile_id else None
            if old is not None and rp.version(old.data) != expected:
                raise StaleRouting
            new = rp.touched(data, old.data if old is not None else None, self._unix())
            for problem in await self._problems(new, profile_id):
                raise problem.error
            if old is None:
                if len(await self.repo.list_all()) >= PROFILES_MAX:
                    raise InvalidOperation("too many profiles", key="rt_err_profiles", params={"max": PROFILES_MAX})
                saved = await self.repo.create(new, now=self.clock.now(), actor=actor_user_id)
            else:
                if new == old.data:
                    return old
                await self.repo.save(old.id, new, now=self.clock.now())
                saved = await self._get(old.id)
        await self._follow()
        await self._audit(actor_user_id, "routing_profile_updated" if old is not None else "routing_profile_created",
                          {"profile_id": saved.id, "name": saved.name})
        return saved

    async def delete(self, actor_user_id: int, profile_id: int) -> None:
        """The templates that chose it get the default one. The default itself goes only while the
        rules are off, or after another one took its place."""
        await self.users.require_superadmin(actor_user_id)
        async with self._lock:
            profile, settings = await self._get(profile_id), await self.repo.settings()
            if settings.on and _default_of(settings, await self.repo.list_all()) == profile_id:
                raise InvalidOperation("the default profile is in use", key="rt_err_default")
            await self.repo.delete(profile_id)
            if settings.default == profile_id:
                await self.repo.save_settings(replace(settings, default=0))
        await self._follow()
        await self._audit(actor_user_id, "routing_profile_deleted", {"profile_id": profile_id, "name": profile.name})

    async def set_default(self, actor_user_id: int, profile_id: int) -> None:
        await self.users.require_superadmin(actor_user_id)
        async with self._lock:
            profile = await self._get(profile_id)
            for problem in rp.check(profile.data):
                raise problem.error
            await self.repo.save_settings(replace(await self.repo.settings(), default=profile_id))
        await self._follow()
        await self._audit(actor_user_id, "routing_default_changed", {"profile_id": profile_id, "name": profile.name})

    async def save_export(self, actor_user_id: int, profile_id: int, text: str | None) -> None:
        """The admin's own export of v2rayTun for this profile; None: made from the rules again."""
        await self.users.require_superadmin(actor_user_id)
        value = rp.read_v2raytun(text) if text is not None else ""
        async with self._lock:
            profile = await self._get(profile_id)
            await self.repo.save_v2raytun(profile_id, value, now=self.clock.now())
        await self._audit(actor_user_id, "routing_v2raytun_export", {
            "profile_id": profile_id, "name": profile.name, "own": bool(value)})

    # ── the switches ─────────────────────────────────────────────────────────

    async def switch(self, actor_user_id: int, on: bool) -> RoutingSettings:
        """The rules in the subscriptions, on or off. Off: «off» is said for one update period."""
        await self.users.require_superadmin(actor_user_id)
        async with self._lock:
            settings, profiles = await self.repo.settings(), await self.repo.list_all()
            if settings.on == on:
                return settings
            if on:
                default = _default_of(settings, profiles)
                profile = next((p for p in profiles if p.id == default), None)
                if profile is None:
                    raise InvalidOperation("no profile to serve", key="rt_err_no_profiles")
                for problem in rp.check(profile.data):
                    raise problem.error
                new = replace(settings, on=True, default=default, started_at=self._unix())
            else:
                new = replace(settings, on=False, stopped_at=self._unix())
            await self.repo.save_settings(new)
        await self._audit(actor_user_id, "routing_switched", {"on": on})
        return new

    async def switch_v2raytun(self, actor_user_id: int, on: bool) -> None:
        await self.users.require_superadmin(actor_user_id)
        async with self._lock:
            await self.repo.save_settings(replace(await self.repo.settings(), v2raytun=on))
        await self._audit(actor_user_id, "routing_v2raytun_switched", {"on": on})

    async def choose(self, actor_user_id: int, template_id: int, choice: int | None) -> BundleTemplate:
        """What the subscriptions of a template get: profile *choice*, 0 the default one, None no rules."""
        await self.users.require_superadmin(actor_user_id)
        async with self._lock:
            template = await self._template(template_id)
            if choice:
                await self._get(choice)
            new = RoutingChoice(none=choice is None, profile=choice or 0)
            if new.none:
                new = replace(new, stopped_at=template.routing.stopped_at if template.routing.none else await self._stopped_now())
            if new == template.routing:
                return template
            await self.templates.set_routing(template_id, new, now=self.clock.now())
            template = await self._template(template_id)
        await self._follow()
        await self._audit(actor_user_id, "routing_template_choice", {
            "template_id": template_id, "none": new.none, "profile_id": new.profile})
        return template

    async def _template(self, template_id: int) -> BundleTemplate:
        template = await self.templates.get(template_id)
        if template is None:
            raise InvalidOperation("no such template", key="tpl_err_missing")
        return template

    async def _stopped_now(self) -> int:
        """When «no rules» chosen now left its subscriptions without them: now, or when they all
        lost them."""
        settings = await self.repo.settings()
        return self._unix() if settings.on else settings.stopped_at

    # ── a person's own subscription and keys ─────────────────────────────────

    async def _profile_for(self, template_id: int | None) -> RoutingProfile | None:
        settings = await self.repo.settings()
        if not settings.on:
            return None
        template = await self.templates.get(template_id) if template_id is not None else None
        wanted = rp.profile_of(settings, template.routing if template is not None else rp.DEFAULT_ROUTING)
        profile = await self.repo.get(wanted) if wanted else None
        return profile if profile is not None and not rp.check(profile.data) else None

    async def person(self, bundle: KeyBundle) -> PersonRouting | None:
        """The switch of *bundle*'s card; None: its subscription carries no rules anyway."""
        if bundle.status is not KeyBundleStatus.ACTIVE:
            return None
        profile = await self._profile_for(bundle.template_id)
        return PersonRouting(not bundle.routing_none, rp.straight_to_russia(profile.data)) if profile is not None else None

    async def switch_person(self, actor_user_id: int, bundle_id: int, on: bool) -> KeyBundle:
        """The rules in ONE subscription, by its owner (or the superadmin)."""
        async with self._lock:
            bundle = await self.bundle_for(actor_user_id, bundle_id)
            if await self.person(bundle) is None:
                raise InvalidOperation("this subscription has no rules", key="rt_err_not_offered")
            if bundle.routing_none == on:
                await self.bundles.set_routing(bundle_id, none=not on, stopped_at=0 if on else self._unix(), now=self.clock.now())
        await self._audit(actor_user_id, "routing_person_switched", {"on": on}, bundle_id)
        return await self.bundle_for(actor_user_id, bundle_id)

    async def for_key(self, key: VpnKey) -> RoutingProfile | None:
        """The rules offered with a single key: the default profile, while the rules are on. Not with
        AmneziaWG: its own app knows none."""
        if key.status is not VpnKeyStatus.ACTIVE or key.key_type is VpnKeyType.AWG or await self.in_bundle(key.id):
            return None
        return await self._profile_for(None)

    async def key_link(self, actor_user_id: int, key_id: int, client: str) -> str:
        """The link that adds the rules to the app *client*, for the owner of a single key."""
        profile = await self.for_key(await self.key_for(actor_user_id, key_id))
        if profile is None:
            raise InvalidOperation("no rules for this key", key="rt_err_not_offered")
        return await self.link(client, profile.data)

    async def _audit(self, actor: int, action: str, details: dict[str, object], bundle_id: int | None = None) -> None:
        await self.audit.write_best_effort(actor_user_id=actor, action=action, entity_type=AuditEntityType.KEY_BUNDLE,
                                           entity_id=bundle_id, details=details)


def _default_of(settings: RoutingSettings, profiles: list[RoutingProfile]) -> int:
    """The default profile: the chosen one, else the oldest."""
    ids = [profile.id for profile in profiles]
    return settings.default if settings.default in ids else next(iter(ids), 0)
