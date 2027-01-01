"""«🧩 Шаблоны»: the admin's subscription templates, the single keys' names and who sees what.

docs/key-templates.md. The logic of a template is services/key_templates.py; the
composition and the apply are services/key_bundles.py (create_bundle with a template,
reconcile_composition with a target template). This is the admin's side: CRUD, the
checks before a save, the preview, «применить к существующим» and the move, the
placeholders, the single keys and the visibility by role.

* A template in use is never changed under its subscriptions: a change of its MEMBERS
  reaches them only through «применить к существующим (N)» (a plan, then each
  subscription atomically through KeyBundleService, a report of the failures). A change
  of NAMES or of the ORDER only reaches them at their next fetch — and the save asks for
  that confirmation first (:class:`NeedsConfirmation`).
* Every template can be changed and deleted. One with subscriptions is deleted together
  with a move of them to another template (the same per-subscription apply, then the
  delete once nothing is left); the default one after another became the default; the
  last one never.
* A template may be empty while nobody can get it: it is offered to no one, cannot be
  the default and takes no subscriptions.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace

from adapters.clock import ClockProvider
from i18n import t
from models.enums import AuditEntityType, UserRole
from repositories.key_templates import KeyTemplateRepository
from services.audit import AuditService
from services.errors import InvalidOperation, NotFound
from services.key_bundles import (
    KeyBundleService,
    ReconcileOutcome,
    ReconcileResult,
    ReconcileSummary,
    child_slot,
    template_order,
)
from services.key_naming import PREFERENCE_MARKS, NameStyle, SingleNames, style_display_name
from services.key_templates import (
    AUTO_MAX,
    AUTO_MEMBERS,
    FACTORY_MEMBERS,
    GROUP_ROUTES,
    KINDS,
    MEMBERS,
    MEMBERS_MAX,
    ORDER_SERVER,
    ORDERS,
    PLACEHOLDERS_MAX,
    RAND_MAX,
    ROUTE_ALL,
    ROUTE_DIRECT,
    ROUTE_RELAY_PREFIX,
    VISIBILITIES,
    BundleTemplate,
    NameContext,
    Placeholder,
    TemplateError,
    TemplateMember,
    canonical_route,
    check_name_template,
    check_placeholder,
    expand,
    member_ok,
    name_problem,
    named_servers,
    placeholders_in,
    render_name,
)
from services.key_titles import member_title
from services.key_types import KeyTypeCatalog, KeyTypes
from services.relay import RelayCatalog, server_protocol
from services.routing_profiles import DEFAULT_ROUTING
from services.template_document import (
    Problem,
    apply_document,
    parse_placeholders_doc,
    parse_singles_doc,
    parse_template,
    placeholders_version,
    route_word,
    singles_version,
    template_version,
)
from services.template_text import LANGUAGES, clean_description, template_title, titles_of
from services.users import UserService

logger = logging.getLogger(__name__)

NAME_MAX = 40
# One Telegram message: the choice screen with every template's description must fit it.
SCREEN_MAX = 4096
# What a new template can start from: nothing, or a factory composition (in the code, so
# it is there whatever became of the two templates once seeded from it).
BASE_EMPTY = "empty"
BASES: tuple[str, ...] = (BASE_EMPTY, *KINDS)
# The single keys a user may be offered (AWG has no link name: its config file keeps its own).
SINGLE_MEMBERS: tuple[str, ...] = MEMBERS
# The kind's naming rule written as a name template: a hint the editor shows for a
# member named «по стилю», and a starting point to type one's own name from.
STYLE_NAME_TEXT: dict[tuple[str, str], str] = {
    ("basic", "hysteria2"): "{label}_{relay}{flag}(alt.)",
    ("basic", "*"): "{label}_{relay}{flag}",
    ("extended", "*"): "{label}_{relay}{mark}",
}
SAMPLE_RAND = "k3x9p2m7q4w8"


class NeedsConfirmation(InvalidOperation):
    """The save changes the names of *count* subscriptions at their next fetch: ask first."""

    def __init__(self, count: int) -> None:
        super().__init__("names change in use", key="tpl_confirm_names", params={"count": count})
        self.count = count


class StaleVersion(InvalidOperation):
    """It was changed since the document was made: the difference is shown again, nothing saved."""

    def __init__(self) -> None:
        super().__init__("changed in the meantime", key="tpl_doc_err_stale")


@dataclass(frozen=True, slots=True)
class SingleType:
    """A single key type of «Создать ключ»: who may issue it to themselves and its name.

    *visibility* ``approved`` — every approved user (today's behaviour); ``admins`` —
    only the staff. *name* None keeps today's name of a single key."""

    member: str
    visibility: str = "approved"
    name: str | None = None


@dataclass(frozen=True, slots=True)
class TemplateRow:
    template: BundleTemplate
    subscriptions: int


@dataclass(frozen=True, slots=True)
class TemplateDraft:
    """A document read and checked, nothing written: what saving it would do."""

    new: BundleTemplate
    problems: tuple[Problem, ...]
    # None: a new template. *version*: of *old*, what :meth:`KeyTemplateService.save_draft` expects.
    old: BundleTemplate | None = None
    version: str = ""
    # The document was made from another state of the template.
    stale: bool = False
    subscriptions: int = 0
    # The keys those subscriptions have get other names or another order at their next fetch.
    renames: bool = False


@dataclass(frozen=True, slots=True)
class PlaceholdersDraft:
    old: tuple[Placeholder, ...]
    new: tuple[Placeholder, ...]
    problems: tuple[Problem, ...]
    version: str
    stale: bool


@dataclass(frozen=True, slots=True)
class SinglesDraft:
    """{member: (who may issue it, its name template)}, before and after."""

    old: dict[str, tuple[str, str | None]]
    new: dict[str, tuple[str, str | None]]
    problems: tuple[Problem, ...]
    version: str
    stale: bool


def visible_to(visibility: str, role: UserRole) -> bool:
    """Whether a user of *role* sees a template / a single type of *visibility*."""
    if role in (UserRole.SUPERADMIN, UserRole.MODERATOR):
        return True
    return visibility == "approved" and role is UserRole.APPROVED_USER


def style_name_text(kind: str, member: str) -> str:
    """*member*: a factory key type."""
    return STYLE_NAME_TEXT.get((kind, member)) or STYLE_NAME_TEXT[kind, "*"]


class KeyTemplateService:
    def __init__(
        self,
        *,
        repo: KeyTemplateRepository,
        bundles: KeyBundleService,
        users: UserService,
        audit: AuditService,
        clock: ClockProvider,
        relays: RelayCatalog,
        single_names: SingleNames,
        flag: str = "",
        types: KeyTypeCatalog | None = None,
    ) -> None:
        self.repo = repo
        self.bundles = bundles
        self.users = users
        self.audit = audit
        self.clock = clock
        self.relays = relays
        self.single_names = single_names
        self.flag = flag
        # The admin's own key types (services/key_types_admin.py keeps it), which a template names.
        self.types = types if types is not None else KeyTypeCatalog()
        # How long the choice screen with these templates is (bot/bundle_choice.py, the
        # longest of the languages); None: nobody shows one. Set by bot/app.py.
        self.choice_length: Callable[[Sequence[BundleTemplate]], Awaitable[int]] | None = None
        # The servers' policies (docs/servers.md), set by bot/app.py; None: there are none.
        # copy_hidden(source, made) hides *made* on the servers *source* is hidden on;
        # servers_changed() publishes that to the links and the screens afterwards.
        self.copy_hidden: Callable[[int, int], Awaitable[None]] | None = None
        self.servers_changed: Callable[[], Awaitable[object]] | None = None
        # Whether the page of the editor can be opened (services/miniapp.py), set by bot/app.py.
        self.editor_ready: Callable[[], Awaitable[bool]] | None = None
        # From the check of a version to the write that relies on it. Held by the saves of the own
        # key types as well: a template's name and a type's name are checked against each other.
        self.saving = asyncio.Lock()

    # ── reading ──────────────────────────────────────────────────────────────

    async def templates(self, actor_user_id: int) -> list[TemplateRow]:
        await self.users.require_superadmin(actor_user_id)
        usage = await self.repo.usage()
        return [TemplateRow(tpl, usage.get(tpl.id, 0)) for tpl in await self.repo.list_all()]

    async def template(self, actor_user_id: int, template_id: int) -> TemplateRow:
        await self.users.require_superadmin(actor_user_id)
        template = await self._get(template_id)
        return TemplateRow(template, (await self.repo.usage()).get(template.id, 0))

    async def offered(self, user_id: int) -> list[BundleTemplate]:
        """The templates «Создать ключ» offers *user_id*: by visibility, none that is empty;
        the default first, then by age."""
        role = (await self.users.get_user(user_id)).role
        shown = [tpl for tpl in await self.repo.list_all() if tpl.members and visible_to(tpl.visibility, role)]
        return sorted(shown, key=lambda tpl: (not tpl.is_default, tpl.id))

    async def single_types(self) -> dict[str, SingleType]:
        raw = await self.repo.single_types_raw()
        try:
            data = json.loads(raw) if raw else {}
        except ValueError:
            data = {}
        out: dict[str, SingleType] = {}
        for member in SINGLE_MEMBERS:
            item = data.get(member) if isinstance(data, dict) else None
            if not isinstance(item, dict):
                out[member] = SingleType(member)
                continue
            visibility = item.get("visibility") if item.get("visibility") in VISIBILITIES else "approved"
            name = item.get("name") if isinstance(item.get("name"), str) and item.get("name") else None
            out[member] = SingleType(member, str(visibility), name)
        return out

    async def single_offered(self, user_id: int) -> set[str]:
        """The single members *user_id* may issue themselves (the staff: all)."""
        role = (await self.users.get_user(user_id)).role
        return {m for m, st in (await self.single_types()).items() if visible_to(st.visibility, role)}

    async def refresh(self) -> None:
        """Load the single keys' names into the holder the link builders read."""
        singles = await self.single_types()
        self.single_names.load({m: st.name or "" for m, st in singles.items()}, await self.repo.placeholders())

    # ── the templates ────────────────────────────────────────────────────────

    async def create(
        self, actor_user_id: int, *, name: str, description: str = "", description_en: str = "",
        kind: str = "extended", visibility: str = "approved", members: Sequence[TemplateMember] = (),
        order: str = ORDER_SERVER, source: BundleTemplate | None = None,
    ) -> BundleTemplate:
        """*source*: the template this one copies."""
        await self.users.require_superadmin(actor_user_id)
        new = await self._checked(BundleTemplate(
            id=0, name=name, kind=kind, members=tuple(members), description=description,
            description_en=description_en, visibility=visibility, order=order), was=source)
        await self._check_screen(None, new)
        made = await self.repo.create(
            name=new.name, description=new.description, description_en=new.description_en, kind=new.kind,
            visibility=new.visibility, members=new.members, order=new.order, now=self.clock.now(), actor=actor_user_id,
            routing=source.routing if source is not None else DEFAULT_ROUTING, auto=source is not None and source.auto)
        if source is not None and self.copy_hidden is not None:
            await self.copy_hidden(source.id, made.id)
        if source is not None and self.servers_changed is not None:
            await self.servers_changed()
        await self._audit(actor_user_id, "key_template_created", made, {})
        return made

    async def create_from(self, actor_user_id: int, base: str) -> BundleTemplate:
        """«Новый шаблон»: an empty one, or a factory composition (:data:`BASES`). Seen by
        the admins only until the admin opens it to everybody: it is not finished yet."""
        await self.users.require_superadmin(actor_user_id)
        if base not in BASES:
            raise InvalidOperation("unknown base", key="tpl_err_missing")
        return await self.create(
            actor_user_id, name=await self._free_name(t("tpl_new_name")), kind=base if base in KINDS else "extended",
            visibility="admins", members=FACTORY_MEMBERS.get(base, ()))

    async def copy(self, actor_user_id: int, template_id: int) -> BundleTemplate:
        """A copy to edit, descriptions and the order included. A member named «по стилю» stays so."""
        await self.users.require_superadmin(actor_user_id)
        source = await self._get(template_id)
        name = await self._free_name(f"{template_title(source)[: NAME_MAX - 8]} (copy)")
        return await self.create(actor_user_id, name=name, description=source.description,
                                 description_en=source.description_en, kind=source.kind,
                                 visibility=source.visibility, members=source.members, order=source.order,
                                 source=source)

    async def update(
        self, actor_user_id: int, template_id: int, *, name: str | None = None, description: str | None = None,
        description_en: str | None = None, kind: str | None = None, visibility: str | None = None,
        members: Sequence[TemplateMember] | None = None, order: str | None = None, confirmed: bool = False,
        expected: str | None = None,
    ) -> BundleTemplate:
        """Save a change. In use and the names or the order of the ISSUED keys change:
        :class:`NeedsConfirmation` unless *confirmed* — those subscriptions show it at their
        next fetch. A change of the members themselves reaches them only through :meth:`apply`.
        *expected*: the version it was made from (:class:`StaleVersion` when it is another now)."""
        await self.users.require_superadmin(actor_user_id)
        async with self.saving:
            return await self._update(
                actor_user_id, template_id, name=name, description=description, description_en=description_en, kind=kind,
                visibility=visibility, members=members, order=order, confirmed=confirmed, expected=expected)

    async def _update(
        self, actor_user_id: int, template_id: int, *, name: str | None, description: str | None,
        description_en: str | None, kind: str | None, visibility: str | None, members: Sequence[TemplateMember] | None,
        order: str | None, confirmed: bool, expected: str | None,
    ) -> BundleTemplate:
        old = await self._get(template_id)
        if expected is not None and template_version(old) != expected:
            raise StaleVersion()
        in_use = (await self.repo.usage()).get(old.id, 0)
        new = await self._checked(replace(
            old, name=name if name is not None else old.name, kind=kind or old.kind,
            members=tuple(members) if members is not None else old.members,
            description=description if description is not None else old.description,
            description_en=description_en if description_en is not None else old.description_en,
            visibility=visibility or old.visibility, order=order or old.order,
        ), was=old, in_use=in_use)
        await self._check_screen(old, new)
        if in_use and not confirmed and await self._presentation_changes(old, new):
            raise NeedsConfirmation(in_use)
        await self.repo.update(old.id, name=new.name, description=new.description, description_en=new.description_en,
                               kind=new.kind, visibility=new.visibility, members=new.members, order=new.order,
                               now=self.clock.now())
        saved = await self._get(old.id)
        await self._audit(actor_user_id, "key_template_updated", saved, {
            "subscriptions": in_use, "members_changed": [m.member + "@" + m.route for m in old.members]
            != [m.member + "@" + m.route for m in new.members],
            "changed": [f for f in ("name", "kind", "visibility", "description", "description_en", "members", "order")
                        if getattr(old, f) != getattr(new, f)],
        })
        return saved

    async def with_description(self, actor_user_id: int, template_id: int, language: str, text: str) -> BundleTemplate:
        """The template as it would be with *text* for a description in *language* — checked
        like a save, nothing written: what the preview shows."""
        await self.users.require_superadmin(actor_user_id)
        if language not in LANGUAGES:
            raise InvalidOperation("unknown language", key="tpl_err_missing")
        old = await self._get(template_id)
        clean = clean_description(text)
        if not clean:
            raise TemplateError("an empty description", key="tpl_err_desc_empty")
        new = replace(old, description=clean) if language == "ru" else replace(old, description_en=clean)
        await self._check_screen(old, new)
        return new

    async def set_description(self, actor_user_id: int, template_id: int, language: str, text: str) -> BundleTemplate:
        """Save the description in *language*; '' — back to the automatic one."""
        if language not in LANGUAGES:
            raise InvalidOperation("unknown language", key="tpl_err_missing")
        if language == "ru":
            return await self.update(actor_user_id, template_id, description=text)
        return await self.update(actor_user_id, template_id, description_en=text)

    async def restore(self, actor_user_id: int, template_id: int) -> BundleTemplate:
        """«↩️ Вернуть заводской вид» of a seeded template: its members, their order, its style
        and its name (unless another template took that one). Its descriptions, who sees it and the
        default stay. The caller asked for the confirmation: subscriptions show the kind's
        own names at their next fetch, their keys change only through :meth:`apply`."""
        await self.users.require_superadmin(actor_user_id)
        old = await self._get(template_id)
        if old.slug not in FACTORY_MEMBERS:
            raise InvalidOperation("not a seeded template", key="tpl_err_not_factory")
        titles = titles_of(replace(old, name=old.slug))
        free = not any(titles & titles_of(tpl) for tpl in await self.repo.list_all() if tpl.id != old.id)
        return await self.update(actor_user_id, old.id, name=old.slug if free else old.name, kind=old.slug,
                                 members=FACTORY_MEMBERS[old.slug], order=ORDER_SERVER, confirmed=True)

    async def set_auto(self, actor_user_id: int, template_id: int, on: bool) -> TemplateRow:
        """«⚡️ Авто» for its subscriptions: Happ and INCY get the other form of the same keys at their next fetch."""
        await self.users.require_superadmin(actor_user_id)
        async with self.saving:
            old = await self._get(template_id)
            in_use = (await self.repo.usage()).get(old.id, 0)
            if old.auto != on:
                await self.repo.set_auto(old.id, on, now=self.clock.now())
                await self._audit(actor_user_id, "key_template_auto", old, {"on": on, "subscriptions": in_use})
        return TemplateRow(replace(old, auto=on), in_use)

    def auto_keys(self, template: BundleTemplate) -> int:
        """How many keys «⚡️ Авто» would have to choose from in its subscriptions, with the servers of now."""
        relays, types = self.relays.snapshot, self.types.snapshot
        members = [(types.base(slot.member) or slot.member, slot.relay) for slot in
                   expand(template.members, [relay.name for relay in relays.for_subscriptions], relays.locations, template.order)]
        return min(AUTO_MAX, sum(member in AUTO_MEMBERS and relays.policy(relay).serves(server_protocol(member), template.id)
                                 for member, relay in members))

    async def set_default(self, actor_user_id: int, template_id: int) -> None:
        await self.users.require_superadmin(actor_user_id)
        template = await self._get(template_id)
        if not template.members:
            raise InvalidOperation("an empty template", key="tpl_err_empty")
        await self.repo.set_default(template.id, now=self.clock.now())
        await self._audit(actor_user_id, "key_template_default", template, {})

    async def delete(self, actor_user_id: int, template_id: int) -> None:
        await self.users.require_superadmin(actor_user_id)
        template = await self._get(template_id)
        if len(await self.repo.list_all()) == 1:
            raise InvalidOperation("the last template", key="tpl_err_last")
        if template.is_default:
            raise InvalidOperation("the default template", key="tpl_err_default")
        count = (await self.repo.usage()).get(template.id, 0)
        if count:
            raise InvalidOperation("in use", key="tpl_err_in_use", params={"count": count})
        if not await self.repo.delete(template.id):
            raise InvalidOperation("in use", key="tpl_err_in_use", params={"count": count})
        await self._audit(actor_user_id, "key_template_deleted", template, {})

    # ── a document (services/template_document.py) ───────────────────────────

    async def draft(self, actor_user_id: int, template_id: int | None, text: str, *, base: str | None = None) -> TemplateDraft:
        """Read *text* as the template *template_id* (None: a new one) and check it whole, like
        a save. Nothing is written. *base*: the version it was made from when it says none."""
        await self.users.require_superadmin(actor_user_id)
        doc, problems = parse_template(text)
        old = await self._get(template_id) if template_id is not None else None
        in_use = (await self.repo.usage()).get(old.id, 0) if old is not None else 0
        found: list[tuple[str | int | None, TemplateError]] = []
        new = await self._problems(apply_document(doc, old), found, was=old, in_use=in_use)
        # A line that could not be read is a member the document does have.
        if problems and not doc.members:
            found = [(place, error) for place, error in found if error.key != "tpl_err_no_members"]
        if not problems and not found:
            try:
                await self._check_screen(old, new)
            except TemplateError as exc:
                place = "description_en" if old is not None and old.description == new.description else "description"
                found.append((place, exc))
        every = [*problems, *(Problem(error, doc.line_of(place)) for place, error in found)]
        version = template_version(old) if old is not None else ""
        return TemplateDraft(
            new=new, problems=by_line(every), old=old, version=version,
            stale=old is not None and _other(doc.version or base, version), subscriptions=in_use,
            renames=bool(not every and in_use and old is not None and await self._presentation_changes(old, new)),
        )

    async def save_draft(self, actor_user_id: int, new: BundleTemplate, *, expected: str) -> BundleTemplate:
        """Save what the admin has seen as a difference: over the version *expected*, or as a
        new template (id 0). The names of a template in use were asked about there."""
        if not new.id:
            return await self.create(
                actor_user_id, name=new.name, description=new.description, description_en=new.description_en,
                kind=new.kind, visibility=new.visibility, members=new.members, order=new.order)
        return await self.update(
            actor_user_id, new.id, name=new.name, description=new.description, description_en=new.description_en,
            kind=new.kind, visibility=new.visibility, members=new.members, order=new.order, confirmed=True,
            expected=expected)

    async def draft_placeholders(self, actor_user_id: int, text: str) -> PlaceholdersDraft:
        await self.users.require_superadmin(actor_user_id)
        doc, problems = parse_placeholders_doc(text)
        old = await self.repo.placeholders()
        found = [Problem(error, doc.lines.get(name)) for name, error in await self._placeholder_problems(old, doc.placeholders)]
        version = placeholders_version(old)
        return PlaceholdersDraft(
            old=old, new=doc.placeholders, problems=by_line([*problems, *found]), version=version,
            stale=_other(doc.version, version))

    async def save_placeholders(self, actor_user_id: int, new: Sequence[Placeholder], *, expected: str) -> None:
        """All the placeholders at once: the ones that are not in *new* are deleted."""
        await self.users.require_superadmin(actor_user_id)
        async with self.saving:
            old = await self.repo.placeholders()
            if placeholders_version(old) != expected:
                raise StaleVersion()
            for _name, error in await self._placeholder_problems(old, new):
                raise error
            await self.repo.save_placeholders(tuple(new))
        await self.refresh()
        names = {p.name: p for p in old}
        await self._audit(actor_user_id, "key_placeholders_replaced", None, {
            "saved": [p.name for p in new if names.get(p.name) != p],
            "deleted": sorted(set(names) - {p.name for p in new})})

    async def draft_singles(self, actor_user_id: int, text: str) -> SinglesDraft:
        """A type that is not in the document stays as it is."""
        await self.users.require_superadmin(actor_user_id)
        doc, problems = parse_singles_doc(text)
        old = singles_table(await self.single_types())
        new = {member: doc.singles.get(member, value) for member, value in old.items()}
        found: list[Problem] = []
        for member, (visibility, name) in doc.singles.items():
            try:
                await self._check_single(SingleType(member, visibility, name))
            except TemplateError as exc:
                found.append(Problem(exc, doc.lines.get(member)))
        version = singles_version(old)
        return SinglesDraft(old=old, new=new, problems=by_line([*problems, *found]), version=version,
                            stale=_other(doc.version, version))

    async def save_singles(self, actor_user_id: int, new: Mapping[str, tuple[str, str | None]], *, expected: str) -> None:
        await self.users.require_superadmin(actor_user_id)
        async with self.saving:
            old = await self.single_types()
            if singles_version(singles_table(old)) != expected:
                raise StaleVersion()
            singles = {**old, **{member: SingleType(member, who, name) for member, (who, name) in new.items()}}
            changed = [st for member, st in singles.items() if st != old.get(member)]
            for st in changed:
                await self._check_single(st)
            await self._store_singles(singles)
        await self.refresh()
        for st in changed:
            await self._audit(actor_user_id, "key_single_type_saved", None, {
                "member": st.member, "visibility": st.visibility, "name": st.name})

    # ── a subscription's own template ────────────────────────────────────────

    async def has_editor(self) -> bool:
        """The page of the editor can be opened (services/miniapp.py): its buttons are shown."""
        return self.editor_ready is not None and await self.editor_ready()

    async def personal(self, actor_user_id: int, bundle_id: int) -> BundleTemplate:
        """«🧩 Сделать личный шаблон из этой подписки»: a template of the keys this subscription
        has now, in the order and under the names it serves them, and only this subscription on
        it. No key is created or revoked, so the link serves what it did. Only the admins see
        the template."""
        await self.users.require_superadmin(actor_user_id)
        async with self.bundles.composition(bundle_id) as (bundle, keys):
            old = await self.repo.get(bundle.template_id) if bundle.template_id is not None else None
            if (old is not None and old.slug is None and not old.is_default and old.visibility == "admins"
                    and (await self.repo.usage()).get(old.id) == 1):
                return old  # it has one already
            relays = self.relays.snapshot
            ordered, names = template_order(old, keys, relays) if old is not None else (keys, {})
            known = {None, *(relay.name for relay in relays.relays)}
            slots = [child_slot(key) for key in ordered]
            members = tuple(
                TemplateMember(member, ROUTE_DIRECT if relay is None else ROUTE_RELAY_PREFIX + relay, names.get((member, relay)))
                for member, relay in dict.fromkeys(slots) if relay in known and self.types.snapshot.base(member) is not None)
            if not members:
                raise InvalidOperation("no keys to make a template of", key="tpl_err_personal_empty")
            new = await self._checked(BundleTemplate(
                id=0, name=await self._free_name(t("tpl_personal_name", id=bundle.display_no or bundle.id)),
                kind=bundle.kind.value, members=members, visibility="admins"))
            async with self.repo.db.transaction():
                made = await self.repo.create(name=new.name, description="", description_en="", kind=new.kind,
                                              visibility=new.visibility, members=new.members, now=self.clock.now(),
                                              actor=actor_user_id,
                                              routing=old.routing if old is not None else DEFAULT_ROUTING,
                                              auto=old is not None and old.auto)
                if old is not None and self.copy_hidden is not None:
                    await self.copy_hidden(old.id, made.id)
                await self.bundles.bundles.set_kind(bundle.id, bundle.kind, now=self.clock.now(), template_id=made.id)
        if self.servers_changed is not None:
            await self.servers_changed()
        await self._audit(actor_user_id, "key_template_created", made, {"from_bundle": bundle_id,
                                                                         "was_template": bundle.template_id})
        return made

    # ── preview ──────────────────────────────────────────────────────────────

    async def preview(self, template: BundleTemplate) -> list[tuple[str, str]]:
        """(slot, the name a sample key of it gets) for every slot of *template* now."""
        relays = self.relays.snapshot
        names = [r.name for r in relays.for_subscriptions]
        placeholders, types = await self.repo.placeholders(), self.types.snapshot
        out: list[tuple[str, str]] = []
        for n, slot in enumerate(expand(template.members, names, relays.locations, template.order), start=1):
            marker = next((r.label for r in relays.for_subscriptions if r.name == slot.relay), slot.relay or "")
            own, base = types.of(slot.member), types.base(slot.member) or slot.member
            label = f"{_label_prefix(base)}_{SAMPLE_RAND[:5]}"
            text = slot.name if slot.name is not None or own is None else own.name_template
            if text is None:
                # The style's name: the very rule such a key is named by.
                name = style_display_name(label, base, marker if slot.relay else None,
                                          NameStyle(template.kind), self.flag)
            else:
                ctx = NameContext(member=base, label=label, rand=SAMPLE_RAND, relay=slot.relay,
                                  relay_marker=marker, flag=self.flag, mark=PREFERENCE_MARKS.get(base, ""), n=n,
                                  type=own.name if own is not None else "")
                name = render_name(text, ctx, placeholders)
            out.append((f"{slot.member}@{slot.relay or 'main'}", name))
        return out

    # ── apply to existing / move ─────────────────────────────────────────────

    async def plan_apply(self, actor_user_id: int, template_id: int, *, target_id: int | None = None,
                         on_progress: Callable[[int, int], Awaitable[None]] | None = None) -> ReconcileSummary:
        """The dry run of :meth:`apply` (nothing written): what each subscription would get."""
        return await self._each(actor_user_id, template_id, target_id, dry_run=True, on_progress=on_progress)

    async def apply(
        self, actor_user_id: int, template_id: int, *, target_id: int | None = None,
        on_progress: Callable[[int, int], Awaitable[None]] | None = None,
        should_stop: Callable[[], bool] | None = None, delete: bool = False,
    ) -> ReconcileSummary:
        """Bring every active subscription of *template_id* to the template's composition —
        or, with *target_id*, move them to that template. Each subscription atomically
        (KeyBundleService.reconcile_composition: a failed create is rolled back and the
        subscription stays as it was); one failure never stops the rest. *should_stop*
        (the bot is shutting down) is asked between subscriptions only. *delete* («Перенести и
        удалить»): the template is deleted once nothing uses it (:meth:`gone` tells) — a
        subscription that could not move keeps it, and a repeat finishes."""
        if delete and target_id is None:
            raise InvalidOperation("where to", key="tpl_err_in_use", params={"count": 0})
        report = await self._each(actor_user_id, template_id, target_id, dry_run=False, on_progress=on_progress,
                                  should_stop=should_stop)
        template = await self._get(template_id)
        await self._audit(actor_user_id, "key_template_applied", template, {
            "target_id": target_id,
            "applied": len(report.with_outcome(ReconcileOutcome.APPLIED, ReconcileOutcome.NOOP)),
            "failed": [r.bundle_id for r in report.with_outcome(ReconcileOutcome.FAILED, ReconcileOutcome.PARTIAL,
                                                                 ReconcileOutcome.SKIPPED)],
        })
        if delete and not report.remaining and not template.is_default and await self.repo.delete(template.id):
            await self._audit(actor_user_id, "key_template_deleted", template, {"moved_to": target_id})
        return report

    async def gone(self, actor_user_id: int, template_id: int) -> bool:
        await self.users.require_superadmin(actor_user_id)
        return await self.repo.get(template_id) is None

    async def _each(
        self, actor_user_id: int, template_id: int, target_id: int | None, *, dry_run: bool,
        on_progress: Callable[[int, int], Awaitable[None]] | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> ReconcileSummary:
        await self.users.require_superadmin(actor_user_id)
        template = await self._get(template_id)
        target = await self._get(target_id) if target_id is not None else template
        if not target.members:
            raise InvalidOperation("an empty template", key="tpl_err_empty")
        bundle_ids = await self.repo.bundles_of(template.id)
        results: list[ReconcileResult] = []
        for i, bundle_id in enumerate(bundle_ids, start=1):
            if should_stop is not None and should_stop():
                return ReconcileSummary(tuple(results), remaining=len(bundle_ids) - i + 1)
            try:
                results.append(await self.bundles.reconcile_composition(
                    bundle_id, actor_user_id=actor_user_id, target_template_id=target.id, dry_run=dry_run))
            except Exception as exc:  # one subscription's error never stops the rest
                logger.warning("template apply: bundle %s failed: %s", bundle_id, type(exc).__name__)
                results.append(ReconcileResult(bundle_id=bundle_id, display_no=bundle_id,
                                               outcome=ReconcileOutcome.FAILED, error=exc))
            if on_progress is not None:
                try:
                    await on_progress(i, len(bundle_ids))
                except Exception:
                    logger.debug("template apply: progress failed", exc_info=True)
        return ReconcileSummary(tuple(results))

    # ── placeholders and single keys ─────────────────────────────────────────

    async def placeholders(self) -> tuple[Placeholder, ...]:
        return await self.repo.placeholders()

    async def save_placeholder(self, actor_user_id: int, ph: Placeholder) -> None:
        await self.users.require_superadmin(actor_user_id)
        async with self.saving:
            old = await self.repo.placeholders()
            # In place, so the list keeps its order on the admin's screen.
            new = (tuple(ph if p.name == ph.name else p for p in old) if any(p.name == ph.name for p in old)
                   else (*old, ph))
            for _name, error in await self._placeholder_problems(old, new):
                raise error
            await self.repo.save_placeholders(new)
        await self.refresh()
        await self._audit(actor_user_id, "key_placeholder_saved", None, {"name": ph.name})

    async def delete_placeholder(self, actor_user_id: int, name: str) -> None:
        """Refused while a template or a single key's name uses it."""
        await self.users.require_superadmin(actor_user_id)
        async with self.saving:
            old = await self.repo.placeholders()
            new = tuple(p for p in old if p.name != name)
            for _name, error in await self._placeholder_problems(old, new):
                raise error
            await self.repo.save_placeholders(new)
        await self.refresh()
        await self._audit(actor_user_id, "key_placeholder_deleted", None, {"name": name})

    async def save_single(self, actor_user_id: int, st: SingleType) -> None:
        await self.users.require_superadmin(actor_user_id)
        await self._check_single(st)
        async with self.saving:
            await self._store_singles({**await self.single_types(), st.member: st})
        await self.refresh()
        await self._audit(actor_user_id, "key_single_type_saved", None, {
            "member": st.member, "visibility": st.visibility, "name": st.name})

    async def _placeholder_problems(
        self, old: Sequence[Placeholder], new: Sequence[Placeholder]
    ) -> list[tuple[str, TemplateError]]:
        """(a placeholder, why *new* cannot replace *old*): its own value or name, one that is
        used and gone, one with which a name in use would no longer fit."""
        found: list[tuple[str, TemplateError]] = []
        if len(new) > PLACEHOLDERS_MAX:
            found.append((new[PLACEHOLDERS_MAX].name, TemplateError(
                "too many placeholders", key="tpl_err_ph_many", params={"max": PLACEHOLDERS_MAX})))
        before = {p.name: p for p in old}
        now = {p.name for p in new}
        bad: set[str] = set()
        for ph in new:
            if before.get(ph.name) != ph:
                try:
                    check_placeholder(ph, existing=ph.name in before)
                except TemplateError as exc:
                    bad.add(ph.name)
                    found.append((ph.name, exc))
        # Every name template there is: (where, its text, its member, its route).
        names = [(template_title(tpl), m.name, m.member, m.route)
                 for tpl in await self.repo.list_all() for m in tpl.members if m.name]
        names += [(member_title(member), st.name, member, ROUTE_ALL)
                  for member, st in (await self.single_types()).items() if st.name]
        names += [(own.name, own.name_template, own.member, ROUTE_ALL)
                  for own in self.types.snapshot.items if own.name_template]
        for name in sorted(set(before) - now):
            where = sorted({title for title, text, *_ in names if name in placeholders_in(text)})
            if where:
                found.append((name, TemplateError("placeholder in use", key="tpl_err_ph_in_use",
                                                  params={"name": name, "where": ", ".join(where[:5])})))
        for ph in new:
            if before.get(ph.name) == ph or ph.name in bad:
                continue
            for _title, text, member, route in names:
                if ph.name in placeholders_in(text):
                    try:
                        self.check_everywhere(text, member, route, new)
                    except TemplateError as exc:
                        found.append((ph.name, exc))
                        break
        return found

    async def _check_single(self, st: SingleType) -> None:
        if st.member not in SINGLE_MEMBERS or st.visibility not in VISIBILITIES:
            raise TemplateError("single type", key="tpl_err_member", params={"member": st.member})
        if st.name is not None:
            placeholders = await self.repo.placeholders()
            check_name_template(st.name, [p.name for p in placeholders], in_subscription=False)
            self.check_everywhere(st.name, st.member, ROUTE_ALL, placeholders)

    async def _store_singles(self, singles: Mapping[str, SingleType]) -> None:
        await self.repo.save_single_types_raw(json.dumps(
            {m: {"visibility": s.visibility, "name": s.name} for m, s in singles.items()},
            ensure_ascii=False, sort_keys=True))

    # ── helpers ──────────────────────────────────────────────────────────────

    async def _get(self, template_id: int | None) -> BundleTemplate:
        template = await self.repo.get(template_id) if template_id is not None else None
        if template is None:
            raise NotFound("template not found", key="tpl_err_missing")
        return template

    async def _free_name(self, base: str) -> str:
        """*base*, or *base* with the first number that makes it free."""
        taken = {title for tpl in await self.repo.list_all() for title in titles_of(tpl)}
        name, i = base[:NAME_MAX], 2
        while name.casefold() in taken:
            name, i = f"{base[: NAME_MAX - 5]} {i}", i + 1
        return name

    async def _check_screen(self, old: BundleTemplate | None, new: BundleTemplate) -> None:
        """The choice screen with *new* (in place of *old*) fits one Telegram message. A screen
        that is too long already may be saved shorter, never longer."""
        if self.choice_length is None:
            return
        others = [tpl for tpl in await self.repo.list_all() if old is None or tpl.id != old.id]
        got = await self.choice_length([*others, new])
        if got > SCREEN_MAX and got > await self.choice_length([*others, old] if old is not None else others):
            raise TemplateError("the choice screen", key="tpl_err_screen", params={"max": SCREEN_MAX, "got": got})

    async def _checked(self, new: BundleTemplate, *, was: BundleTemplate | None = None, in_use: int = 0) -> BundleTemplate:
        """*new* as it is stored; the first of its :meth:`_problems` is raised."""
        problems: list[tuple[str | int | None, TemplateError]] = []
        checked = await self._problems(new, problems, was=was, in_use=in_use)
        if problems:
            raise problems[0][1]
        return checked

    async def _problems(
        self, new: BundleTemplate, found: list[tuple[str | int | None, TemplateError]], *,
        was: BundleTemplate | None = None, in_use: int = 0,
    ) -> BundleTemplate:
        """*new* as it is stored, and into *found* everything that keeps it from being saved:
        (the field, the number of a member, or None for the whole; the error). *was*: the
        template it comes from — a description that did not change is not checked again (an old
        one may break today's rules, and is shown all the same). *in_use*: its active
        subscriptions — with any, or as the default, it cannot be empty."""

        def wrong(place: str | int | None, key: str, **params: object) -> None:
            found.append((place, TemplateError(key, key=key, params=params)))

        def described(place: str, text: str, before: str | None) -> str:
            if text == before:
                return text
            try:
                return clean_description(text)
            except TemplateError as exc:
                found.append((place, exc))
                return text

        name, members = " ".join(new.name.split()), tuple(replace(m, route=canonical_route(m.route) or m.route) for m in new.members)
        if not name or len(name) > NAME_MAX:
            wrong("name", "tpl_err_tname", max=NAME_MAX)
        checked = replace(
            new, name=name, members=members,
            description=described("description", new.description, was.description if was else None),
            description_en=described("description_en", new.description_en, was.description_en if was else None))
        titles = titles_of(checked)
        if name and any(titles & titles_of(tpl) for tpl in await self.repo.list_all() if tpl.id != new.id):
            wrong("name", "tpl_err_tname_taken", name=template_title(checked))
        if new.kind not in KINDS or new.visibility not in VISIBILITIES or new.order not in ORDERS:
            wrong(None, "tpl_err_members")
        if not members and (in_use or new.is_default):
            wrong(None, "tpl_err_no_members")
        # The reader's own limit (parse_members): a longer list could not be read back.
        if len(members) > MEMBERS_MAX:
            wrong(MEMBERS_MAX, "tpl_err_many_members", max=MEMBERS_MAX)
        relays, types = {r.name for r in self.relays.snapshot.relays}, self.types.snapshot
        placeholders = await self.repo.placeholders()
        custom = [p.name for p in placeholders]
        seen: set[tuple[str, str]] = set()
        for i, m in enumerate(members[:MEMBERS_MAX]):
            if (m.member, m.route) in seen:
                wrong(i, "tpl_err_duplicate", member=member_title(m.member), route=route_word(m.route))
                continue
            seen.add((m.member, m.route))
            if not member_ok(m.member):
                wrong(i, "tpl_err_member", member=m.member)
            elif types.base(m.member) is None:
                wrong(i, "tpl_err_own_type", code=m.member)
            elif canonical_route(m.route) is None:
                wrong(i, "tpl_err_route", route=m.route)
            elif gone := [relay for relay in named_servers(m.route) or () if relay is not None and relay not in relays]:
                wrong(i, "tpl_err_route", route=ROUTE_RELAY_PREFIX + gone[0])
            elif m.name is not None:
                try:
                    check_name_template(m.name, custom)
                    self.check_everywhere(m.name, m.member, m.route, placeholders)
                except TemplateError as exc:
                    found.append((i, exc))
        return checked

    def check_everywhere(
        self, text: str, member: str, route: str, placeholders: Sequence[Placeholder], types: KeyTypes | None = None,
    ) -> None:
        """:meth:`_check_rendered` on every server the name can be rendered for: a
        placeholder may have its own value per server, and one of them may be too long. *types*:
        the admin's own key types as they would be after a save, else as they are."""
        relays: list[str | None] = [r.name for r in self.relays.snapshot.relays]
        if route == ROUTE_ALL:
            servers: Sequence[str | None] = [None, *relays]
        elif route in GROUP_ROUTES:  # whatever their roles now: a role can change after the save
            servers = relays or [None]
        else:
            servers = named_servers(route) or ()
        for server in servers:
            self._check_rendered(text, member, server, placeholders, types if types is not None else self.types.snapshot)

    def _check_rendered(
        self, text: str, member: str, relay: str | None, placeholders: Sequence[Placeholder], types: KeyTypes,
    ) -> None:
        """The name a sample key gets — the longest {rand:N} — fits a ``#fragment``."""
        marker = next((r.label for r in self.relays.snapshot.relays if r.name == relay), relay or "")
        own, base = types.of(member), types.base(member) or member
        ctx = NameContext(member=base, label=f"{_label_prefix(base)}_{SAMPLE_RAND[:5]}", rand=SAMPLE_RAND[:RAND_MAX],
                          relay=relay, relay_marker=marker, flag=self.flag, mark=PREFERENCE_MARKS.get(base, ""), n=99,
                          type=own.name if own is not None else "")
        problem = name_problem(render_name(text, ctx, placeholders))
        if problem is not None:
            raise TemplateError("rendered name", key=problem[0], params=problem[1])

    async def _presentation_changes(self, old: BundleTemplate, new: BundleTemplate) -> bool:
        """Whether the keys its subscriptions HAVE are named or ordered differently by *new*.

        That is what they show at their NEXT fetch (the renderer reads the template live). A
        member added or removed gets or loses its key only through «применить», but the key of
        a removed one is served until then: last, and without the template's name."""
        if (old.members, old.kind, old.order) == (new.members, new.kind, new.order):
            return False
        issued = await self.repo.issued_slots(old.id)
        relays = self.relays.snapshot

        def shown(template: BundleTemplate) -> list[tuple[int, str | None]]:
            keys, names = template_order(template, issued, relays)
            return [(key.id, names.get(child_slot(key))) for key in keys]

        return shown(old) != shown(new)

    async def _audit(self, actor: int, action: str, template: BundleTemplate | None, details: dict[str, object]) -> None:
        base: dict[str, object] = {"template_id": template.id, "name": template.name} if template is not None else {}
        await self.audit.write_best_effort(actor_user_id=actor, action=action, entity_type=AuditEntityType.KEY_BUNDLE,
                                           entity_id=template.id if template is not None else None,
                                           details={**base, **details})


def _label_prefix(member: str) -> str:
    return "hy2" if member == "hysteria2" else member


def by_line(problems: Iterable[Problem]) -> tuple[Problem, ...]:
    """In the order of the document, those about the whole of it last."""
    return tuple(sorted(problems, key=lambda p: (p.line is None, p.line or 0)))


def _other(given: str | None, now: str) -> bool:
    """Whether a document names another version than the one there is."""
    return bool(given) and str(given).casefold() != now


def singles_table(singles: Mapping[str, SingleType]) -> dict[str, tuple[str, str | None]]:
    """The single key types as a document holds them."""
    return {member: (st.visibility, st.name) for member, st in singles.items()}
