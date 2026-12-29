"""«🔧 Свои типы ключей»: the admin's own key types — made, changed, copied, deleted.

docs/key-types.md. What a type is and what its settings may be is services/key_types.py; the names
are checked by services/key_templates_admin.py, whose lock the saves here share: a template's name
may say ``{type}``, so neither side may change under the other's check.

* The only writer of ``key_types``. After every write the bot's :class:`KeyTypeCatalog` is replaced:
  the links of the bot follow at once, those of a subscription at its next fetch (the
  subscription process reads the table itself).
* A change reaches the keys that were issued already — that is the point of a type — so the
  screens show :meth:`KeyTypeService.usage` before they save one.
* A type is deleted only while no template and no live key names it. That is asked of the
  database in the statement that deletes it, and the insert of a key asks it back, so a key issued
  at that very moment either keeps the type or is refused.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, replace
from pathlib import Path

from adapters.clock import ClockProvider
from config.settings import Settings
from i18n import use_locale
from models.enums import AuditEntityType
from repositories.key_types import KeyHolder, KeyTypeRepository
from services.audit import AuditService
from services.errors import InvalidOperation, NotFound
from services.key_templates import (
    MEMBERS,
    ROUTE_ALL,
    VISIBILITIES,
    BundleTemplate,
    TemplateError,
    check_name_template,
    placeholders_in,
)
from services.key_templates_admin import KeyTemplateService, StaleVersion, by_line
from services.key_titles import member_title
from services.key_type_document import apply_type, parse_type
from services.key_types import Settings as TypeSettings
from services.key_types import (
    TYPE_NAME_MAX,
    TYPES_MAX,
    KeyTypes,
    OwnType,
    ServerLimits,
    canonical,
    check_settings,
    code_for,
    limits_of,
    type_version,
)
from services.template_document import MEMBER_WORDS, Problem, member_word
from services.template_text import LANGUAGES
from services.users import UserService
from services.xray import profile_settings

logger = logging.getLogger(__name__)

# The Xray config is read whole to find one inbound in it: a larger one is not read at all.
CONFIG_MAX_BYTES = 4 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class TypeUsage:
    """Who a change of a type reaches: its live *keys*, how many of them are *single* ones (copied
    into a client by hand) and in how many *subscriptions* the others are; the *templates* that ask
    for it."""

    keys: int = 0
    singles: int = 0
    subscriptions: int = 0
    templates: tuple[BundleTemplate, ...] = ()


@dataclass(frozen=True, slots=True)
class TypeDraft:
    """A document read over what is stored (:meth:`KeyTypeService.draft`): *new* as it would be saved
    over *old* (None: a new type), or the *problems* that keep it from that. *version*: of *old*,
    what the save expects. *stale*: the document was made from another state."""

    new: OwnType
    problems: tuple[Problem, ...] = ()
    old: OwnType | None = None
    version: str = ""
    stale: bool = False


class TypeInUse(InvalidOperation):
    """A type that cannot be deleted; *usage* says where it is."""

    def __init__(self, own: OwnType, usage: TypeUsage) -> None:
        super().__init__("the type is in use", key="kt_err_in_use",
                         params={"name": own.name, "templates": len(usage.templates), "keys": usage.keys})
        self.usage = usage


def read_limits(config_path: Path, inbound_tag: str) -> ServerLimits:
    """What the XHTTP inbound takes, from the live config; Xray's defaults when it cannot be read.
    Nothing of the config is logged: it holds the server's private key and everybody's UUID."""
    try:
        with config_path.open("rb") as file:
            raw = file.read(CONFIG_MAX_BYTES + 1)
        config = json.loads(raw) if len(raw) <= CONFIG_MAX_BYTES else None
    except (OSError, ValueError, RecursionError) as exc:
        logger.warning("the limits of the XHTTP inbound cannot be read: %s", type(exc).__name__)
        return ServerLimits()
    found = limits_of(config, inbound_tag) if isinstance(config, dict) else None
    if found is None:
        logger.warning("the limits of the XHTTP inbound cannot be read: no such inbound, or the config is too large")
    return found if found is not None else ServerLimits()


def reserved_names() -> set[str]:
    """What the factory key types are called on the screens and in a document, casefolded."""
    names = {word.casefold() for words in MEMBER_WORDS.values() for word in words}
    for language in LANGUAGES:
        with use_locale(language):
            names |= {member_title(member).casefold() for member in MEMBERS}
    return names


def usual_settings(base: str) -> TypeSettings:
    """What the links of the factory type *base* say now: the settings a new type on it starts from."""
    return profile_settings(base.removeprefix("xray_http_")) if base.startswith("xray_http_") else {}


class KeyTypeService:
    def __init__(
        self, *, repo: KeyTypeRepository, templates: KeyTemplateService, users: UserService, audit: AuditService,
        clock: ClockProvider, settings: Settings,
    ) -> None:
        self.repo = repo
        self.templates = templates
        self.users = users
        self.audit = audit
        self.clock = clock
        self.settings = settings
        self.catalog = templates.types

    # ── reading ──────────────────────────────────────────────────────────────

    async def refresh(self) -> None:
        """Load the types into the holder the link builders read."""
        self.catalog.replace(await self.repo.snapshot())

    async def types(self, actor_user_id: int) -> KeyTypes:
        await self.users.require_superadmin(actor_user_id)
        return await self.repo.snapshot()

    async def get(self, actor_user_id: int, code: str) -> OwnType:
        return self._found(await self.types(actor_user_id), code)

    async def overview(self, actor_user_id: int) -> list[tuple[OwnType, int]]:
        """Every type with the number of its live keys, the oldest first."""
        types, usage = await self.types(actor_user_id), await self.repo.usage()
        return [(own, usage.get(own.code, (0, 0, 0))[0]) for own in types.items]

    async def usage(self, code: str) -> TypeUsage:
        keys, singles, subscriptions = (await self.repo.usage()).get(code, (0, 0, 0))
        member = OwnType(code=code, name="", base="").member
        asking = tuple(tpl for tpl in await self.templates.repo.list_all() if any(m.member == member for m in tpl.members))
        return TypeUsage(keys=keys, singles=singles, subscriptions=subscriptions, templates=asking)

    async def holders(self, code: str, limit: int) -> list[KeyHolder]:
        return await self.repo.holders(code, limit)

    async def shown_to_clients(self, old: OwnType, new: OwnType) -> bool:
        """Whether saving *new* over *old* changes anything a client gets: a name of the type alone does
        only where a name template says ``{type}``."""
        if old.settings != new.settings or old.name_template != new.name_template or old.damaged:
            return True
        if old.name == new.name:
            return False
        said = [old.name_template, *(m.name for tpl in await self.templates.repo.list_all() for m in tpl.members
                                     if m.member == old.member)]
        return any(text is not None and "type" in placeholders_in(text) for text in said)

    async def limits(self) -> ServerLimits:
        """What the server's XHTTP inbound takes now."""
        return await asyncio.to_thread(read_limits, self.settings.xray_config_path, self.settings.xray_xhttp_inbound_tag)

    # ── writing ──────────────────────────────────────────────────────────────

    async def create(
        self, actor_user_id: int, *, name: str, base: str, settings: TypeSettings | None = None,
        name_template: str | None = None, visibility: str = "admins",
    ) -> OwnType:
        """A new type. *settings* None: what the profile of *base* says in its links now — nothing for
        VLESS TCP and «Базовый» —, a copy that lives on by itself."""
        await self.users.require_superadmin(actor_user_id)
        if base not in MEMBERS:
            raise TemplateError("unknown base", key="tpl_err_member", params={"member": base})
        copied = settings is None
        if settings is None:
            settings = usual_settings(base)
        limits = await self.limits()
        async with self.templates.saving:
            types = await self.repo.snapshot()
            if len(types.items) >= TYPES_MAX:
                raise TemplateError("too many key types", key="kt_err_many", params={"max": TYPES_MAX})
            code = code_for(name, await self.repo.codes())
            new = self._clean(OwnType(code=code, name=name, base=base, settings=settings, name_template=name_template,
                                      visibility=visibility))
            # The factory profile's own values are not held against the server: it serves them already.
            for _place, error in await self._problems(new, types, limits, settings_too=not copied):
                raise error
            await self.repo.create(new, now=self.clock.now(), actor=actor_user_id)
            await self.refresh()
        await self._audit(actor_user_id, "key_type_created", new, {"base": new.base, "new": _said(new)})
        return new

    async def copy(self, actor_user_id: int, code: str) -> OwnType:
        """A type with the same settings; only the admins may issue it until they say otherwise."""
        source = await self.get(actor_user_id, code)
        taken = {own.name.casefold() for own in (await self.repo.snapshot()).items}
        name, number = f"{source.name[: TYPE_NAME_MAX - 7]} (copy)", 2
        while name.casefold() in taken:
            tail = f" ({number})"
            name, number = source.name[: TYPE_NAME_MAX - len(tail)] + tail, number + 1
        return await self.create(actor_user_id, name=name, base=source.base, settings=dict(source.settings),
                                 name_template=source.name_template)

    async def problems(self, actor_user_id: int, new: OwnType) -> tuple[OwnType, list[tuple[str, TemplateError]]]:
        """*new* as it would be stored, and (the field or the setting, the error) for everything that
        keeps it from being saved. Nothing is written."""
        types, limits = await self.types(actor_user_id), await self.limits()
        clean = self._clean(new)
        return clean, await self._problems(clean, types, limits)

    async def draft(self, actor_user_id: int, code: str | None, text: str, *, base: str | None = None) -> TypeDraft:
        """Read *text* as the type *code* (None: a new one) and check it whole, like a save. Nothing is
        written. *base*: the version it was made from when it says none."""
        await self.users.require_superadmin(actor_user_id)
        doc, problems = parse_type(text)
        old = await self.get(actor_user_id, code) if code is not None else None
        if old is not None:
            if doc.base is not None and doc.base != old.base:
                problems.append(Problem(TemplateError("the base stays", key="kt_err_base_stays", params={
                    "base": member_word(old.base)}), doc.lines.get("base")))
            start = old
        else:
            if "base" not in doc.lines:
                problems.append(Problem(TemplateError("no base", key="kt_err_no_base", params={
                    "known": ", ".join(member_word(m) for m in MEMBERS)})))
            if len((await self.repo.snapshot()).items) >= TYPES_MAX:
                problems.append(Problem(TemplateError("too many key types", key="kt_err_many", params={"max": TYPES_MAX})))
            start_base = doc.base or MEMBERS[0]
            start = OwnType(code=code_for(doc.name or "", await self.repo.codes()), name="", base=start_base,
                            settings=usual_settings(start_base))
        new = apply_type(doc, start)
        # Without its base nothing can be said about the settings of a new type.
        if old is not None or doc.base is not None:
            new, found = await self.problems(actor_user_id, new)
            problems += [Problem(error, doc.lines.get(place)) for place, error in found if new.name or place != "name"
                         or "name" in doc.lines]  # that the name is not there has been said
        version = type_version(old) if old is not None else ""
        given = doc.version or base
        return TypeDraft(new=new, old=old, version=version, problems=by_line(problems),
                         stale=old is not None and bool(given) and str(given).casefold() != version)

    async def save(self, actor_user_id: int, new: OwnType, *, expected: str) -> OwnType:
        """*new* in place of the type of its code. *expected*: the version it was made from
        (:class:`StaleVersion` when it is another now)."""
        await self.users.require_superadmin(actor_user_id)
        limits = await self.limits()
        async with self.templates.saving:
            types = await self.repo.snapshot()
            old = self._found(types, new.code)
            if type_version(old) != expected:
                raise StaleVersion()
            clean = self._clean(replace(new, base=old.base, damaged=False))
            for _place, error in await self._problems(clean, types, limits):
                raise error
            if not await self.repo.update(clean, now=self.clock.now()):
                raise NotFound("no such key type", key="kt_err_missing")
            await self.refresh()
        was, now = _said(old), _said(clean)
        await self._audit(actor_user_id, "key_type_updated", clean, {
            "old": {name: value for name, value in was.items() if now.get(name) != value},
            "new": {name: value for name, value in now.items() if was.get(name) != value}})
        return clean

    async def delete(self, actor_user_id: int, code: str) -> OwnType:
        """:class:`TypeInUse` while a template or a live key names it."""
        own = await self.get(actor_user_id, code)
        async with self.templates.saving:
            if not await self.templates.repo.delete_type(own.code, now=self.clock.now()):
                usage = await self.usage(own.code)
                if usage == TypeUsage():
                    raise NotFound("no such key type", key="kt_err_missing")
                raise TypeInUse(own, usage)
            await self.refresh()
        await self._audit(actor_user_id, "key_type_deleted", own, {"old": _said(own)})
        return own

    # ── helpers ──────────────────────────────────────────────────────────────

    @staticmethod
    def _found(types: KeyTypes, code: str) -> OwnType:
        own = types.get(code)
        if own is None:
            raise NotFound("no such key type", key="kt_err_missing")
        return own

    @staticmethod
    def _clean(new: OwnType) -> OwnType:
        """*new* as it is stored. A value that cannot be read stays for :meth:`_problems` to name."""
        settings = {}
        for name, value in new.settings.items():
            try:
                read = canonical(name, value)
            except (KeyError, TemplateError):
                read = value
            if read is not None:
                settings[name] = read
        return replace(new, name=" ".join(new.name.split()), settings=settings, name_template=new.name_template or None)

    async def _problems(
        self, new: OwnType, types: KeyTypes, limits: ServerLimits, *, settings_too: bool = True,
    ) -> list[tuple[str, TemplateError]]:
        found: list[tuple[str, TemplateError]] = []

        def wrong(place: str, key: str, **params: object) -> None:
            found.append((place, TemplateError(key, key=key, params=params)))

        others = [own for own in types.items if own.code != new.code]
        if not new.name or len(new.name) > TYPE_NAME_MAX or any(ord(ch) < 32 for ch in new.name):
            wrong("name", "kt_err_name", max=TYPE_NAME_MAX)
        elif new.name.casefold() in reserved_names() | {own.name.casefold() for own in others}:
            wrong("name", "kt_err_name_taken", name=new.name)
        if new.visibility not in VISIBILITIES:
            wrong("visibility", "tpl_err_members")
        found += check_settings(new.base, new.settings, limits) if settings_too else []
        after = KeyTypes((*others, new))
        placeholders = await self.templates.repo.placeholders()
        if new.name_template is not None:
            try:
                # It names single keys as well, which have no number in a list.
                check_name_template(new.name_template, [p.name for p in placeholders], in_subscription=False)
                self.templates.check_everywhere(new.name_template, new.member, ROUTE_ALL, placeholders, after)
            except TemplateError as exc:
                found.append(("name_template", exc))
        # A longer name must still fit the names of the templates that say it.
        old = types.get(new.code)
        if old is not None and old.name != new.name and not found:
            for template in await self.templates.repo.list_all():
                for m in template.members:
                    if m.member != new.member or m.name is None or "type" not in placeholders_in(m.name):
                        continue
                    try:
                        self.templates.check_everywhere(m.name, m.member, m.route, placeholders, after)
                    except TemplateError as exc:
                        found.append(("name", exc))
                        return found
        return found

    async def _audit(self, actor: int, action: str, own: OwnType, details: dict[str, object]) -> None:
        await self.audit.write_best_effort(
            actor_user_id=actor, action=action, entity_type=AuditEntityType.KEY_BUNDLE, entity_id=None,
            details={"code": own.code, "name": own.name, **details})


def _said(own: OwnType) -> dict[str, object]:
    """What a type says, one entry a field, for the audit's «was → now»."""
    return {"name": own.name, "name_template": own.name_template, "visibility": own.visibility, **own.settings}
