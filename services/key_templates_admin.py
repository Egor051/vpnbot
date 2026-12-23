"""«🧩 Шаблоны»: the admin's subscription templates, the single keys' names and who sees what.

docs/key-templates.md. The logic of a template is services/key_templates.py; the
composition and the apply are services/key_bundles.py (create_bundle with a template,
reconcile_composition with a target template). This is the admin's side: CRUD, the
checks before a save, the preview, «применить к существующим» and the move, the
placeholders, the single keys and the visibility by role.

* A template in use is never changed under its subscriptions: a change of its MEMBERS
  reaches them only through «применить к существующим (N)» (a plan, then each
  subscription atomically through KeyBundleService, a report of the failures). A change
  of NAMES only reaches them at their next fetch — and the save asks for that
  confirmation first (:class:`NeedsConfirmation`).
* Every template can be changed and deleted. One with subscriptions is deleted together
  with a move of them to another template (the same per-subscription apply, then the
  delete once nothing is left); the default one after another became the default; the
  last one never.
* A template may be empty while nobody can get it: it is offered to no one, cannot be
  the default and takes no subscriptions.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable, Sequence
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
    FACTORY_MEMBERS,
    GROUP_ROUTES,
    KINDS,
    MEMBERS,
    MEMBERS_MAX,
    PLACEHOLDERS_MAX,
    RAND_MAX,
    ROUTE_DIRECT,
    ROUTE_RELAY_PREFIX,
    ROUTE_RELAYS,
    VISIBILITIES,
    BundleTemplate,
    NameContext,
    Placeholder,
    TemplateError,
    TemplateMember,
    check_name_template,
    check_placeholder,
    expand,
    name_problem,
    placeholders_in,
    render_name,
)
from services.relay import RelayCatalog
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


def visible_to(visibility: str, role: UserRole) -> bool:
    """Whether a user of *role* sees a template / a single type of *visibility*."""
    if role in (UserRole.SUPERADMIN, UserRole.MODERATOR):
        return True
    return visibility == "approved" and role is UserRole.APPROVED_USER


def style_name_text(kind: str, member: str) -> str:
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
    ) -> None:
        self.repo = repo
        self.bundles = bundles
        self.users = users
        self.audit = audit
        self.clock = clock
        self.relays = relays
        self.single_names = single_names
        self.flag = flag
        # How long the choice screen with these templates is (bot/bundle_choice.py, the
        # longest of the languages); None: nobody shows one. Set by bot/app.py.
        self.choice_length: Callable[[Sequence[BundleTemplate]], Awaitable[int]] | None = None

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
        source: BundleTemplate | None = None,
    ) -> BundleTemplate:
        """*source*: the template this one copies."""
        await self.users.require_superadmin(actor_user_id)
        new = await self._checked(BundleTemplate(
            id=0, name=name, kind=kind, members=tuple(members), description=description,
            description_en=description_en, visibility=visibility), was=source)
        await self._check_screen(None, new)
        made = await self.repo.create(
            name=new.name, description=new.description, description_en=new.description_en, kind=new.kind,
            visibility=new.visibility, members=new.members, now=self.clock.now(), actor=actor_user_id)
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
        """A copy to edit, descriptions included. A member named «по стилю» stays so."""
        await self.users.require_superadmin(actor_user_id)
        source = await self._get(template_id)
        name = await self._free_name(f"{template_title(source)[: NAME_MAX - 8]} (copy)")
        return await self.create(actor_user_id, name=name, description=source.description,
                                 description_en=source.description_en, kind=source.kind,
                                 visibility=source.visibility, members=source.members, source=source)

    async def update(
        self, actor_user_id: int, template_id: int, *, name: str | None = None, description: str | None = None,
        description_en: str | None = None, kind: str | None = None, visibility: str | None = None,
        members: Sequence[TemplateMember] | None = None, confirmed: bool = False,
    ) -> BundleTemplate:
        """Save a change. In use and the names or the order of the ISSUED keys change:
        :class:`NeedsConfirmation` unless *confirmed* — those subscriptions show it at their
        next fetch. A change of the members themselves reaches them only through :meth:`apply`."""
        await self.users.require_superadmin(actor_user_id)
        old = await self._get(template_id)
        in_use = (await self.repo.usage()).get(old.id, 0)
        new = await self._checked(replace(
            old, name=name if name is not None else old.name, kind=kind or old.kind,
            members=tuple(members) if members is not None else old.members,
            description=description if description is not None else old.description,
            description_en=description_en if description_en is not None else old.description_en,
            visibility=visibility or old.visibility,
        ), was=old, in_use=in_use)
        await self._check_screen(old, new)
        if in_use and not confirmed and await self._presentation_changes(old, new):
            raise NeedsConfirmation(in_use)
        await self.repo.update(old.id, name=new.name, description=new.description, description_en=new.description_en,
                               kind=new.kind, visibility=new.visibility, members=new.members, now=self.clock.now())
        saved = await self._get(old.id)
        await self._audit(actor_user_id, "key_template_updated", saved, {
            "subscriptions": in_use, "members_changed": [m.member + "@" + m.route for m in old.members]
            != [m.member + "@" + m.route for m in new.members],
            "changed": [f for f in ("name", "kind", "visibility", "description", "description_en", "members")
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
        """«↩️ Вернуть заводской вид» of a seeded template: its members, its style and its
        name (unless another template took that one). Its descriptions, who sees it and the
        default stay. The caller asked for the confirmation: subscriptions show the kind's
        own names at their next fetch, their keys change only through :meth:`apply`."""
        await self.users.require_superadmin(actor_user_id)
        old = await self._get(template_id)
        if old.slug not in FACTORY_MEMBERS:
            raise InvalidOperation("not a seeded template", key="tpl_err_not_factory")
        titles = titles_of(replace(old, name=old.slug))
        free = not any(titles & titles_of(tpl) for tpl in await self.repo.list_all() if tpl.id != old.id)
        return await self.update(actor_user_id, old.id, name=old.slug if free else old.name, kind=old.slug,
                                 members=FACTORY_MEMBERS[old.slug], confirmed=True)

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

    # ── preview ──────────────────────────────────────────────────────────────

    async def preview(self, template: BundleTemplate) -> list[tuple[str, str]]:
        """(slot, the name a sample key of it gets) for every slot of *template* now."""
        relays = self.relays.snapshot
        names = [r.name for r in relays.for_subscriptions]
        placeholders = await self.repo.placeholders()
        out: list[tuple[str, str]] = []
        for n, slot in enumerate(expand(template.members, names, relays.locations), start=1):
            marker = next((r.label for r in relays.for_subscriptions if r.name == slot.relay), slot.relay or "")
            label = f"{_label_prefix(slot.member)}_{SAMPLE_RAND[:5]}"
            if slot.name is None:
                # The style's name: the very rule such a key is named by.
                name = style_display_name(label, slot.member, marker if slot.relay else None,
                                          NameStyle(template.kind), self.flag)
            else:
                ctx = NameContext(member=slot.member, label=label, rand=SAMPLE_RAND, relay=slot.relay,
                                  relay_marker=marker, flag=self.flag, mark=PREFERENCE_MARKS.get(slot.member, ""), n=n)
                name = render_name(slot.name, ctx, placeholders)
            out.append((f"{slot.member}@{slot.relay or 'main'}", name))
        return out

    # ── apply to existing / move ─────────────────────────────────────────────

    async def plan_apply(self, actor_user_id: int, template_id: int, *, target_id: int | None = None) -> ReconcileSummary:
        """The dry run of :meth:`apply` (nothing written): what each subscription would get."""
        return await self._each(actor_user_id, template_id, target_id, dry_run=True)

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
        check_placeholder(ph)
        old = await self.repo.placeholders()
        items = [p for p in old if p.name != ph.name]
        if len(items) >= PLACEHOLDERS_MAX:
            raise InvalidOperation("too many placeholders", key="tpl_err_ph_many", params={"max": PLACEHOLDERS_MAX})
        # In place, so the list keeps its order on the admin's screen.
        new = tuple(ph if p.name == ph.name else p for p in old) if len(items) < len(old) else (*old, ph)
        for template in await self.repo.list_all():
            for m in template.members:
                if m.name and ph.name in placeholders_in(m.name):
                    self._check_everywhere(m.name, m.member, m.route, new)
        for member, st in (await self.single_types()).items():
            if st.name and ph.name in placeholders_in(st.name):
                self._check_everywhere(st.name, member, ROUTE_RELAYS, new, with_main=True)
        await self.repo.save_placeholders(new)
        await self.refresh()
        await self._audit(actor_user_id, "key_placeholder_saved", None, {"name": ph.name})

    async def delete_placeholder(self, actor_user_id: int, name: str) -> None:
        """Refused while a template or a single key's name uses it."""
        await self.users.require_superadmin(actor_user_id)
        users = [template_title(tpl) for tpl in await self.repo.list_all()
                 for m in tpl.members if m.name and name in placeholders_in(m.name)]
        users += [f"single:{m}" for m, st in (await self.single_types()).items() if st.name and name in placeholders_in(st.name)]
        if users:
            raise InvalidOperation("placeholder in use", key="tpl_err_ph_in_use",
                                   params={"name": name, "where": ", ".join(sorted(set(users))[:5])})
        await self.repo.save_placeholders(tuple(p for p in await self.repo.placeholders() if p.name != name))
        await self.refresh()
        await self._audit(actor_user_id, "key_placeholder_deleted", None, {"name": name})

    async def save_single(self, actor_user_id: int, st: SingleType) -> None:
        await self.users.require_superadmin(actor_user_id)
        if st.member not in SINGLE_MEMBERS or st.visibility not in VISIBILITIES:
            raise InvalidOperation("single type", key="tpl_err_member", params={"member": st.member})
        if st.name is not None:
            placeholders = await self.repo.placeholders()
            check_name_template(st.name, [p.name for p in placeholders], in_subscription=False)
            self._check_everywhere(st.name, st.member, ROUTE_RELAYS, placeholders, with_main=True)
        singles = await self.single_types()
        singles[st.member] = st
        await self.repo.save_single_types_raw(json.dumps(
            {m: {"visibility": s.visibility, "name": s.name} for m, s in singles.items()},
            ensure_ascii=False, sort_keys=True))
        await self.refresh()
        await self._audit(actor_user_id, "key_single_type_saved", None, {
            "member": st.member, "visibility": st.visibility, "name": st.name})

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
        """*new* as it is stored; :class:`TemplateError` when it cannot be saved. *was*: the
        template it comes from — a description that did not change is not checked again (an old
        one may break today's rules, and is shown all the same). *in_use*: its active
        subscriptions — with any, or as the default, it cannot be empty."""
        name, members = " ".join(new.name.split()), new.members
        if not name or len(name) > NAME_MAX:
            raise TemplateError("template name", key="tpl_err_tname", params={"max": NAME_MAX})
        checked = replace(
            new, name=name,
            description=new.description if was is not None and was.description == new.description
            else clean_description(new.description),
            description_en=new.description_en if was is not None and was.description_en == new.description_en
            else clean_description(new.description_en),
        )
        titles = titles_of(checked)
        if any(titles & titles_of(tpl) for tpl in await self.repo.list_all() if tpl.id != new.id):
            raise TemplateError("name taken", key="tpl_err_tname_taken", params={"name": template_title(checked)})
        if new.kind not in KINDS or new.visibility not in VISIBILITIES:
            raise TemplateError("kind or visibility", key="tpl_err_members")
        if not members and (in_use or new.is_default):
            raise TemplateError("no members", key="tpl_err_no_members")
        # The reader's own limit (parse_members): a longer list could not be read back.
        if len(members) > MEMBERS_MAX:
            raise TemplateError("too many members", key="tpl_err_many_members", params={"max": MEMBERS_MAX})
        relays = {r.name for r in self.relays.snapshot.relays}
        placeholders = await self.repo.placeholders()
        custom = [p.name for p in placeholders]
        seen: set[tuple[str, str]] = set()
        for m in members:
            if (m.member, m.route) in seen:
                raise TemplateError("duplicate", key="tpl_err_duplicate", params={"member": m.member, "route": m.route})
            seen.add((m.member, m.route))
            if m.member not in MEMBERS:
                raise TemplateError("member", key="tpl_err_member", params={"member": m.member})
            if m.route != ROUTE_DIRECT and m.route not in GROUP_ROUTES and not (
                    m.route.startswith(ROUTE_RELAY_PREFIX) and m.relay in relays):
                raise TemplateError("route", key="tpl_err_route", params={"route": m.route})
            if m.name is not None:
                check_name_template(m.name, custom)
                self._check_everywhere(m.name, m.member, m.route, placeholders)
        return checked

    def _check_everywhere(
        self, text: str, member: str, route: str, placeholders: Sequence[Placeholder], *, with_main: bool = False
    ) -> None:
        """:meth:`_check_rendered` on every server the name can be rendered for: a
        placeholder may have its own value per server, and one of them may be too long."""
        if route == ROUTE_DIRECT:
            servers: list[str | None] = [None]
        elif route in GROUP_ROUTES:  # whatever their roles now: a role can change after the save
            servers = [r.name for r in self.relays.snapshot.relays] or [None]
            if with_main and None not in servers:
                servers.insert(0, None)
        else:
            servers = [route[len(ROUTE_RELAY_PREFIX):]]
        for server in servers:
            self._check_rendered(text, member, server, placeholders)

    def _check_rendered(self, text: str, member: str, relay: str | None, placeholders: Sequence[Placeholder]) -> None:
        """The name a sample key gets — the longest {rand:N} — fits a ``#fragment``."""
        marker = next((r.label for r in self.relays.snapshot.relays if r.name == relay), relay or "")
        ctx = NameContext(member=member, label=f"{_label_prefix(member)}_{SAMPLE_RAND[:5]}", rand=SAMPLE_RAND[:RAND_MAX],
                          relay=relay, relay_marker=marker, flag=self.flag, mark=PREFERENCE_MARKS.get(member, ""), n=99)
        problem = name_problem(render_name(text, ctx, placeholders))
        if problem is not None:
            raise TemplateError("rendered name", key=problem[0], params=problem[1])

    async def _presentation_changes(self, old: BundleTemplate, new: BundleTemplate) -> bool:
        """Whether the keys its subscriptions HAVE are named or ordered differently by *new*.

        That is what they show at their NEXT fetch (the renderer reads the template live). A
        member added or removed gets or loses its key only through «применить», but the key of
        a removed one is served until then: last, and without the template's name."""
        if old.members == new.members and old.kind == new.kind:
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
