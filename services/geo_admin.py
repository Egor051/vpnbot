"""The geo files the bot gives to the people's apps: the only writer of them (docs/geo-files.md).

* The originals come from GitHub (adapters/geo_source.py) and stay on the disk of main, the present
  one and the one before it.
* What the apps download is made of them: the categories the profiles in use name, and the admin's
  own ones. It is built again whenever the rules, the own categories or the originals change; what
  stands is replaced only by a build that succeeded (services/geo_serving.py).
* Off until the admin switches it on. Without it, or while a file is not there, the profiles name
  GitHub's files as before.

Everything on the disk is done in a thread, block by block. One change at a time.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import re
import secrets
import shutil
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Protocol

from adapters.geo_source import TAG_RE, GeoSource, GeoSourceError
from adapters.https_probe import Fetched, fetch
from config.settings import Settings
from models.enums import AuditEntityType
from repositories.key_templates import KeyTemplateRepository
from repositories.routing_profiles import RoutingRepository
from services import routing_profiles as rp
from services.audit import AuditService
from services.document_text import Problem, Reader, digest, lines_of
from services.errors import InvalidOperation, ServiceError
from services.geo_files import (
    FILE_NAMES,
    GEO_KINDS,
    GEOIP,
    GEOSITE,
    GeoFormatError,
    Span,
    build,
    categories,
)
from services.geo_lookup import Geo, Taken, Verdict, by_address, by_name, categories_with
from services.geo_serving import (
    GEO_ROOT,
    ORIGINALS,
    SERVED,
    ServedFile,
    Serving,
    base_url,
    categories_of,
    dressed,
    read_serving,
    write_serving,
)
from services.relay import RelaySnapshot
from services.routing_profiles import RoutingError, RoutingProfile
from services.users import UserService
from utils.dns_names import covers, is_dns_name
from utils.geo_downloads import GEO_DOWNLOADS_FILE, last_day, read_downloads
from utils.stages import OnStage, nobody

logger = logging.getLogger(__name__)

META_STATE = "geo"
META_OWN = "geo_own"
OFF, DAY, WEEK = EVERY = ("off", "day", "week")
# A category an app may still ask for: it was in the rules this long ago. An app that did not update
# its subscription since then keeps the old rules, takes the new files — and a rule whose category
# is not in them stops its core.
RECENT_SECONDS = 30 * 86400
# In both files whatever the rules say: an app does not take an empty file.
ALWAYS = "private"
OWN_MAX = 10
OWN_ENTRIES_MAX = 1000
_OWN_RE = re.compile(rf"^{rp.OWN_PREFIX}[a-z0-9](?:[a-z0-9-]{{0,28}}[a-z0-9])?$")
# Both originals twice, and the small ones.
FREE_MIN = 200 * 1024 * 1024
# A scheduled update that failed: again after an hour, at most this many times, then at the next moment.
RETRY_SECONDS = 3600
REST_SECONDS = 20 * 3600
TRIES = 3
RESOLVE_SECONDS = 5.0
CHECK_SECONDS = 60.0
CHECK_USER_AGENT = "vpnbot-geo-check"

# (step, state of bot/progress.py, percent)
OnProgress = Callable[[str, str, int | None], Awaitable[None]]
STEPS = ("find", "download", "build")


class MetaStore(Protocol):
    async def get_meta(self, key: str) -> str | None: ...

    async def set_meta(self, key: str, value: str) -> None: ...


class GeoError(InvalidOperation):
    """The geo files cannot be changed: the key and its arguments say why."""


def _bad(key: str, **params: object) -> GeoError:
    return GeoError(key, key=key, params=params)


# ── the setting ──────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class GeoState:
    """``schema_meta`` ``geo``. *hour*, *weekday* (0 — Monday): UTC, as every schedule is kept."""

    on: bool = False
    secret: str = ""
    every: str = WEEK
    hour: int = 2
    weekday: int = 2
    # The releases on the disk; *skipped*: left by the admin for the one before it, not taken again.
    current: str = ""
    previous: str = ""
    skipped: str = ""
    # The last answer of GitHub, the scheduled moment that is done with, and a failure in between.
    found_at: int = 0
    moment: int = 0
    failures: int = 0
    retry_at: int = 0
    error: str = ""
    # ``geosite:category-ru`` → when the rules named it last.
    recent: Mapping[str, int] = field(default_factory=dict)

    def as_json(self) -> str:
        return json.dumps({name: getattr(self, name) if name != "recent" else dict(self.recent)
                           for name in self.__dataclass_fields__}, sort_keys=True)


def read_state(raw: str | None) -> GeoState:
    """The stored setting; a damaged value of a field reads as its default."""
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        return GeoState()
    plain = GeoState()

    def number(name: str, most: int = 1 << 40) -> int:
        value = data.get(name)
        return value if type(value) is int and 0 <= value <= most else int(getattr(plain, name))

    def tag(name: str) -> str:
        value = str(data.get(name) or "")
        return value if TAG_RE.match(value) else ""

    recent = data.get("recent")
    return GeoState(
        on=data.get("on") is True, secret=str(data.get("secret") or ""), every=str(data["every"]) if data.get("every") in EVERY else plain.every,
        hour=number("hour", 23), weekday=number("weekday", 6), current=tag("current"), previous=tag("previous"), skipped=tag("skipped"),
        found_at=number("found_at"), moment=number("moment"), failures=number("failures"), retry_at=number("retry_at"),
        error=str(data.get("error") or "")[:64],
        recent={str(k): v for k, v in recent.items() if type(v) is int} if isinstance(recent, dict) else {})


def last_moment(state: GeoState, now: int) -> int:
    """The latest scheduled moment that is not in the future (unix time)."""
    moment = now // 86400 * 86400 + state.hour * 3600
    if moment > now:
        moment -= 86400
    if state.every == WEEK:
        weekday = (moment // 86400 + 3) % 7  # 1970-01-01 was a Thursday
        moment -= (weekday - state.weekday) % 7 * 86400
    return moment


def next_moment(state: GeoState, now: int) -> int:
    return last_moment(state, now) + (7 if state.every == WEEK else 1) * 86400


# ── the admin's own categories ───────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class OwnCategory:
    name: str
    sites: tuple[str, ...] = ()
    ips: tuple[str, ...] = ()

    @property
    def entries(self) -> tuple[str, ...]:
        return (*self.sites, *self.ips)

    @property
    def rules(self) -> tuple[str, ...]:
        """What a profile calls it: ``geosite:my-direct``, ``geoip:my-direct``."""
        return tuple(f"{kind}:{self.name}" for kind, items in ((GEOSITE, self.sites), (GEOIP, self.ips)) if items)

    @property
    def version(self) -> str:
        return digest(self.name, *self.sites, "|", *self.ips)


def read_own_name(text: str) -> str:
    """``direct``, ``my-direct`` or ``geosite:my-direct`` → ``my-direct``."""
    name = text.strip().lower().removeprefix("geosite:").removeprefix("geoip:")
    name = name if name.startswith(rp.OWN_PREFIX) else rp.OWN_PREFIX + name
    if not _OWN_RE.match(name):
        raise _bad("geo_err_own_name")
    return name


def parse_own(name: str, text: str) -> tuple[OwnCategory, tuple[Problem, ...]]:
    """The entries of a category, one in a line; ``#`` begins a comment."""
    reader = Reader()
    found: dict[str, dict[str, None]] = {rp.SITES: {}, rp.IPS: {}}
    for number, raw in enumerate(lines_of(text), start=1):
        line = raw.partition(" #")[0].strip()
        if not line or line.startswith("#"):
            continue
        try:
            kind, entry = rp.read_entry(line)
            if entry.startswith(("geosite:", "geoip:")):
                raise _bad("geo_err_own_nested")
            found[kind][entry] = None
        except ServiceError as exc:
            reader.failed(number, exc)
    own = OwnCategory(name, tuple(found[rp.SITES]), tuple(found[rp.IPS]))
    if not own.entries and not reader.problems:
        reader.wrong(None, "geo_err_own_empty")
    if len(own.entries) > OWN_ENTRIES_MAX:
        reader.wrong(None, "geo_err_own_many", max=OWN_ENTRIES_MAX)
    return own, tuple(reader.problems)


# ── what the screens show ────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class GeoOverview:
    state: GeoState
    serving: Serving | None
    # Bytes of each original on the disk.
    originals: Mapping[str, int]
    # What is wrong with the profiles in use: (its name, the error).
    problems: tuple[tuple[str, ServiceError], ...]
    # Whole copies sent in the last 24 hours.
    downloads: Mapping[str, int]
    own: tuple[OwnCategory, ...]
    busy: bool
    # The release before is still on the disk.
    can_go_back: bool = False


@dataclass(frozen=True, slots=True)
class UpdateReport:
    """*new*: another release was taken. *serving*: what stands now."""

    new: bool
    tag: str
    serving: Serving


@dataclass(frozen=True, slots=True)
class PathCheck:
    """One way to the files: straight (*relay* None) or through a relay."""

    relay: str | None
    host: str
    files: Mapping[str, Fetched]
    # The bytes that came are the ones that stand.
    same: bool


class GeoService:
    def __init__(
        self, *, store: MetaStore, routing: RoutingRepository, templates: KeyTemplateRepository, users: UserService,
        audit: AuditService, settings: Settings, source: GeoSource | None = None, root: Path = GEO_ROOT,
        relays: Callable[[], RelaySnapshot] = RelaySnapshot, cert_names: Callable[[], Sequence[str] | None] = lambda: None,
        clock: Callable[[], float] = time.time, downloads_file: Path = GEO_DOWNLOADS_FILE,
    ) -> None:
        self.store = store
        self.routing = routing
        self.templates = templates
        self.users = users
        self.audit = audit
        self.settings = settings
        self.source = source or GeoSource()
        self.root = root
        self.relays = relays
        self.cert_names = cert_names
        self.clock = clock
        self.downloads_file = downloads_file
        # Tells the superadmins about a scheduled update that failed; runs a scheduled one in the
        # background (bot/app.py).
        self.notify: Callable[[ServiceError], Awaitable[None]] | None = None
        self.spawn: Callable[[Awaitable[None]], object] | None = None
        self._followed = False
        self._work = asyncio.Lock()
        self._again = False
        # The names of the present original's categories: (its tag, kind → names).
        self._names: tuple[str, dict[str, frozenset[str]]] = ("", {})

    @property
    def busy(self) -> bool:
        """An update or another change is going on."""
        return self._work.locked()

    def _now(self) -> int:
        return int(self.clock())

    # ── reading ──────────────────────────────────────────────────────────────

    async def state(self) -> GeoState:
        return read_state(await self.store.get_meta(META_STATE))

    async def _save(self, state: GeoState) -> None:
        await self.store.set_meta(META_STATE, state.as_json())

    async def own(self) -> dict[str, OwnCategory]:
        raw = await self.store.get_meta(META_OWN)
        try:
            data = json.loads(raw) if raw else {}
            return {name: OwnCategory(name, tuple(map(str, item["sites"])), tuple(map(str, item["ip"])))
                    for name, item in sorted(data.items()) if _OWN_RE.match(name)}
        except (ValueError, TypeError, KeyError, AttributeError):
            logger.warning("schema_meta %s cannot be read: no categories of the admin's own", META_OWN)
            return {}

    async def serving(self) -> Serving | None:
        return await asyncio.to_thread(read_serving, self.root)

    async def _active(self) -> list[RoutingProfile]:
        """The profiles subscriptions get, or would get once the rules are switched on."""
        settings, profiles = await self.routing.settings(), await self.routing.list_all()
        default = settings.default if any(p.id == settings.default for p in profiles) else next((p.id for p in profiles), 0)
        used = {default, *(tpl.routing.profile for tpl in await self.templates.list_all() if not tpl.routing.none)}
        return [profile for profile in profiles if profile.id in used]

    async def overview(self, actor_user_id: int) -> GeoOverview:
        await self.users.require_superadmin(actor_user_id)
        state = await self.state()
        problems = [(profile.name, error) for profile in await self._active() for error in await self.problems(profile.data)]
        hours = await asyncio.to_thread(read_downloads, self.downloads_file)
        return GeoOverview(state, await self.serving(), await asyncio.to_thread(self._sizes, state.current), tuple(problems),
                           last_day(hours, self.clock()), tuple((await self.own()).values()), self._work.locked(),
                           can_go_back=await self._there(state.previous))

    def _original(self, tag: str) -> Path:
        return self.root / ORIGINALS / tag

    def _sizes(self, tag: str) -> dict[str, int]:
        try:
            return {kind: (self._original(tag) / name).stat().st_size for kind, name in FILE_NAMES.items()} if tag else {}
        except OSError:
            return {}

    async def _there(self, tag: str) -> bool:
        return bool(await asyncio.to_thread(self._sizes, tag))

    def _index(self, tag: str) -> dict[str, dict[str, Span]]:
        """The categories of an original; :class:`GeoError` when it cannot be read."""
        try:
            return {kind: categories(self._original(tag) / name) for kind, name in FILE_NAMES.items()}
        except (OSError, GeoFormatError) as exc:
            logger.warning("geo files: the original %s cannot be read: %s", tag, exc)
            raise _bad("geo_err_original") from None

    async def _known(self) -> dict[str, frozenset[str]]:
        """The names of the present original's categories; {} — there is none to look at."""
        tag = (await self.state()).current
        if tag and self._names[0] != tag:
            try:
                index = await asyncio.to_thread(self._index, tag)
            except GeoError:
                return {}
            self._names = (tag, {kind: frozenset(spans) for kind, spans in index.items()})
        return self._names[1] if tag else {}

    # ── a profile ────────────────────────────────────────────────────────────

    async def problems(self, data: Mapping[str, Any]) -> list[ServiceError]:
        """What an app could not do with the profile: a category that is nowhere stops its core, so it
        is an error here, before the save."""
        state, known, own = await self.state(), await self._known(), await self.own()
        out: list[ServiceError] = []
        for kind, code in categories_of(data):
            entry = f"{kind}:{code}"
            if rp.is_own(code):
                if code not in own or entry not in own[code].rules:
                    out.append(_bad("geo_err_own_missing", name=entry))
                elif not state.on:
                    out.append(_bad("geo_err_own_off", name=entry))
            elif known and code not in known[kind]:
                out.append(_bad("geo_err_category", name=entry, version=state.current))
        if state.on and not out:
            longest = max((len(host) for host in self._hosts()), default=0)
            url = base_url("x" * longest, self.settings.subscription_public_port, state.secret or "x" * 22)
            ours = rp.changed(data, **{rp.GEO_IP: f"{url}/{FILE_NAMES[GEOIP]}", rp.GEO_SITE: f"{url}/{FILE_NAMES[GEOSITE]}"})
            if (size := len(rp.happ_value(ours))) > rp.HEADER_MAX and len(rp.happ_value(data)) <= rp.HEADER_MAX:
                out.append(RoutingError("rt_err_size", key="rt_err_size", params={"size": size, "max": rp.HEADER_MAX}))
        return out

    async def dress(self, data: Mapping[str, Any]) -> Mapping[str, Any]:
        """The profile for a link the bot itself gives (a single key, the admin's export)."""
        serving, host = await self.serving(), self.host
        base = base_url(host, self.settings.subscription_public_port, serving.secret) if serving is not None and self._public() else None
        return dressed(data, serving, base)

    @property
    def host(self) -> str:
        """The subscription's own host."""
        return (self.settings.hysteria2_sni or self.settings.hysteria2_host).strip()

    def _public(self) -> bool:
        return bool(self.host) and self.settings.subscription_public_port > 0

    def _hosts(self) -> list[str]:
        return [self.host, *(relay.host for relay in self.relays().enabled)]

    # ── building ─────────────────────────────────────────────────────────────

    async def follow(self) -> None:
        """The rules or the own categories changed: what stands follows. Best effort — the profiles
        name GitHub's files until ours have all they need."""
        self._again = True
        if not self._work.locked():  # whoever holds it builds again at its end
            async with self._work:
                await self._catch_up()

    async def _catch_up(self) -> None:
        while self._again:
            self._again = False
            try:
                state = await self.state()
                if await self._there(state.current):
                    await self._assemble(state)
            except Exception:
                logger.exception("geo files: not built again after a change of the rules")

    @asynccontextmanager
    async def _change(self) -> AsyncIterator[None]:
        """One change at a time; a second one is refused, not queued."""
        if self._work.locked():
            raise _bad("geo_err_busy")
        async with self._work:
            try:
                yield
            finally:
                await self._catch_up()

    async def _assemble(self, state: GeoState) -> Serving:
        """Build what the profiles in use need of ``state.current``, put it in place and save *state*."""
        now = self._now()
        named = {entry for profile in await self._active() for entry in categories_of(profile.data)}
        recent = {name: seen for name, seen in state.recent.items() if now - seen < RECENT_SECONDS}
        recent |= {f"{kind}:{code}": now for kind, code in named}
        wanted: dict[str, set[str]] = {kind: {ALWAYS} for kind in GEO_KINDS}
        for name in recent:
            kind, _, code = name.partition(":")
            if kind in wanted:
                wanted[kind].add(code)
        state = replace(state, recent=recent, secret=state.secret or secrets.token_urlsafe(16))
        try:
            files = await asyncio.to_thread(self._build, state.current, wanted, await self.own())
        except (OSError, GeoFormatError) as exc:
            logger.warning("geo files: not built: %s", exc)
            raise _bad("geo_err_build") from None
        old = await self.serving()
        changed_at = old.changed_at if old is not None else 0
        served = old is not None and old.on
        same = old is not None and old.secret == state.secret and all(old.files[kind].sha256 == files[kind].sha256 for kind in GEO_KINDS)
        if state.on != served or (state.on and not same):
            changed_at = max(now, changed_at + 1)
        new = Serving(state.on, state.secret, changed_at, state.current, now, files)
        await asyncio.to_thread(write_serving, self.root, new)
        await self._save(state)
        await asyncio.to_thread(self._clean, new, state)
        return new

    def _build(self, tag: str, wanted: Mapping[str, set[str]], own: Mapping[str, OwnCategory]) -> dict[str, ServedFile]:
        index, folder = self._index(tag), self.root / SERVED
        files = {}
        for kind, name in FILE_NAMES.items():
            spans = [span for code, span in index[kind].items() if code in wanted[kind]]
            ours = {code: item.sites if kind == GEOSITE else item.ips for code, item in own.items() if code in wanted[kind]}
            made = build(folder, kind, self._original(tag) / name, spans, {code: items for code, items in ours.items() if items})
            files[kind] = ServedFile(made.name, made.size, made.sha256, made.categories)
        return files

    def _clean(self, serving: Serving, state: GeoState) -> None:
        """Only what is in use stays on the disk. (A download that is going on has its file open.)"""
        kept = {file.name for file in serving.files.values()}
        for path in (self.root / SERVED).iterdir():
            if path.name not in kept:
                path.unlink(missing_ok=True)
        for path in (self.root / ORIGINALS).iterdir():
            if path.name not in (state.current, state.previous):
                shutil.rmtree(path, ignore_errors=True)

    def _room(self) -> None:
        """The folders are there, and there is room for another pair of originals."""
        try:
            for path in (self.root, self.root / ORIGINALS, self.root / SERVED):
                path.mkdir(exist_ok=True)
                path.chmod(0o755)
            free = shutil.disk_usage(self.root).free
        except OSError as exc:
            logger.warning("geo files: %s cannot be written: %s", self.root, exc)
            raise _bad("geo_err_root", path=str(self.root)) from None
        if free < FREE_MIN:
            raise _bad("geo_err_space", free=free // (1024 * 1024), need=FREE_MIN // (1024 * 1024))

    # ── a new original ───────────────────────────────────────────────────────

    async def update(
        self, actor_user_id: int | None, *, switch_on: bool = False, on_progress: OnProgress | None = None,
    ) -> UpdateReport:
        """Take the latest release, unless it is here already, and build from it. *actor_user_id* None:
        by the schedule, which leaves alone the release the admin went back from. *switch_on*: the
        profiles name our files from now on. Whatever fails, what stood stays."""
        if actor_user_id is not None:
            await self.users.require_superadmin(actor_user_id)
        if switch_on:
            self._require_public()

        async def said(step: str, state: str, percent: int | None = None) -> None:
            if on_progress is not None:
                await on_progress(step, state, percent)

        async with self._change():
            await said("find", "run")
            state = await self.state()
            try:
                tag = await self.source.latest()
                await said("find", "ok")
                fetched = False
                here = await self._there(state.current)
                new = tag != state.current and not (actor_user_id is None and tag == state.skipped)
                if new or not here:
                    await asyncio.to_thread(self._room)
                    tag = tag if new else state.current
                    if not await self._there(tag):
                        await said("download", "run", 0)
                        await self._fetch(tag, said)
                        fetched = True
                    await self._require_same_categories(state, tag)
                    state = replace(state, current=tag, previous=state.current if new and here else state.previous, skipped="")
                await said("download", "ok" if fetched else "skip")
            except GeoSourceError as exc:
                logger.warning("geo files: no new original: %s", exc)
                raise _bad(f"geo_err_source_{exc.code}") from None
            await said("build", "run")
            now = self._now()
            on = state.on or switch_on
            started = replace(state, moment=last_moment(state, now)) if on and not state.on else state
            serving = await self._assemble(replace(started, on=on, found_at=now, error=""))
            await said("build", "ok")
        if new or on != state.on:
            await self._audit(actor_user_id, "geo_updated", {"release": serving.original, "new": new, "on": on})
        return UpdateReport(new, serving.original, serving)

    async def _fetch(self, tag: str, said: Callable[[str, str, int | None], Awaitable[None]]) -> None:
        """Both files of the release into a folder of its own, which gets its name when they are whole."""
        folder = self.root / ORIGINALS / f".{tag}"
        await asyncio.to_thread(shutil.rmtree, folder, True)
        await asyncio.to_thread(folder.mkdir, 0o700)
        last = 0
        for number, name in enumerate(FILE_NAMES.values()):
            sha256 = await self.source.digest(tag, name)

            async def progress(done: int, total: int, number: int = number) -> None:
                nonlocal last
                percent = (number * 100 + (done * 100 // total if total else 0)) // len(FILE_NAMES)
                if percent > last:
                    last = percent
                    await said("download", "run", min(percent, 99))

            await self.source.download(tag, name, folder / name, sha256=sha256, on_progress=progress)
        await asyncio.to_thread(folder.rename, self._original(tag))

    async def _require_same_categories(self, state: GeoState, tag: str) -> None:
        """The release *tag* can be read, and has every category the apps use now."""
        index = await asyncio.to_thread(self._index, tag)
        serving = await self.serving()
        if serving is None or tag == state.current:
            return
        gone = [f"{kind}:{code}" for kind in GEO_KINDS for code in serving.files[kind].categories
                if code not in index[kind] and not rp.is_own(code)]
        active = {f"{kind}:{code}" for profile in await self._active() for kind, code in categories_of(profile.data)}
        gone = [name for name in gone if name in active]
        if gone:
            raise _bad("geo_err_vanished", names=", ".join(gone[:5]), version=tag)

    async def rollback(self, actor_user_id: int, expected: str) -> UpdateReport:
        """Back to the release before (*expected*: the one the button named). The schedule does not take
        the present one again."""
        await self.users.require_superadmin(actor_user_id)
        async with self._change():
            state = await self.state()
            if not state.previous or state.previous != expected:
                raise _bad("geo_err_no_previous")
            await self._require_same_categories(state, state.previous)
            serving = await self._assemble(replace(
                state, current=state.previous, previous=state.current, skipped=state.current if state.current > state.previous else ""))
        await self._audit(actor_user_id, "geo_rolled_back", {"release": serving.original})
        return UpdateReport(True, serving.original, serving)

    # ── the switch and the schedule ──────────────────────────────────────────

    def _require_public(self) -> None:
        if not self._public():
            raise _bad("geo_err_port")

    async def switch_off(self, actor_user_id: int) -> None:
        """The profiles name GitHub's files again. Ours stay where they are for the apps that still have
        the address, and follow the rules."""
        await self.users.require_superadmin(actor_user_id)
        async with self._change():
            state = await self.state()
            if not state.on:
                return
            used = [profile.name for profile in await self._active() if any(rp.is_own(code) for _, code in categories_of(profile.data))]
            if used:
                raise _bad("geo_err_own_used", names=", ".join(used[:5]))
            await self._assemble(replace(state, on=False))
        await self._audit(actor_user_id, "geo_switched", {"on": False})

    async def set_schedule(self, actor_user_id: int, every: str, hour: int, weekday: int) -> GeoState:
        """*hour* and *weekday*: UTC. The next update is at the next such moment."""
        await self.users.require_superadmin(actor_user_id)
        if every not in EVERY or not 0 <= hour <= 23 or not 0 <= weekday <= 6:
            raise _bad("invalid_callback_btn")
        async with self._change():
            state = replace(await self.state(), every=every, hour=hour, weekday=weekday, failures=0, retry_at=0)
            state = replace(state, moment=last_moment(state, self._now()))
            await self._save(state)
        await self._audit(actor_user_id, "geo_schedule", {"every": every, "hour_utc": hour, "weekday_utc": weekday})
        return state

    async def due(self) -> bool:
        """The scheduled moment has come (a bot that was off at that time takes it up later), or the
        originals are not on the disk: the database came from another server."""
        state, now = await self.state(), self._now()
        if not state.on or now < state.retry_at or self._work.locked():
            return False
        return (state.every != OFF and last_moment(state, now) > state.moment) or not await self._there(state.current)

    async def tick(self) -> bool:
        """A tick hook of the wizard's monitor; it never asks for the short interval. The first one
        builds anew: a category not named for long leaves, a file that went missing is back."""
        if not self._followed:
            self._followed = True
            await self.follow()
        elif self.spawn is not None and await self.due():
            self.spawn(self.run_scheduled())
        return False

    async def run_scheduled(self) -> None:
        """One try of the scheduled update. The superadmins are told only when it fails for good."""
        try:
            await self.update(None)
        except ServiceError as exc:
            if exc.key == "geo_err_busy":
                return
            await self._failed(exc)
            return
        state = await self.state()
        await self._save(replace(state, moment=last_moment(state, self._now()), failures=0, retry_at=0))

    async def _failed(self, error: ServiceError) -> None:
        state, now = await self.state(), self._now()
        failures = state.failures + 1
        over = failures >= TRIES or error.key == "geo_err_vanished"
        await self._save(replace(
            state, failures=0 if over else failures, retry_at=now + (REST_SECONDS if over else RETRY_SECONDS), error=str(error.key or "")[:64],
            moment=last_moment(state, now) if over else state.moment))
        if over and self.notify is not None:
            await self.notify(error)

    # ── the own categories ───────────────────────────────────────────────────

    async def draft_own(self, actor_user_id: int, name: str, text: str) -> tuple[OwnCategory, OwnCategory | None, tuple[Problem, ...]]:
        """What *text* makes of the category: (the new one, the present one or None, what is wrong)."""
        await self.users.require_superadmin(actor_user_id)
        new, problems = parse_own(name, text)
        own = await self.own()
        if not problems:
            problems = tuple(Problem(error) for error in await self._own_problems(own, name, new))
        return new, own.get(name), problems

    async def _own_problems(self, own: Mapping[str, OwnCategory], name: str, new: OwnCategory | None) -> list[ServiceError]:
        """Why *new* cannot take the place of the category (None: be deleted)."""
        if new is not None and name not in own and len(own) >= OWN_MAX:
            return [_bad("geo_err_own_count", max=OWN_MAX)]
        gone = set(own[name].rules if name in own else ()) - set(new.rules if new is not None else ())
        used = [profile.name for profile in await self.routing.list_all()
                if gone & {f"{kind}:{code}" for kind, code in categories_of(profile.data)}]
        return [_bad("geo_err_own_in_rules", name=", ".join(sorted(gone)), profiles=", ".join(used[:5]))] if used else []

    async def save_own(self, actor_user_id: int, new: OwnCategory, *, expected: str) -> None:
        """*expected*: the version it was made from ("" — a new one)."""
        await self._put_own(actor_user_id, new.name, new, expected)

    async def delete_own(self, actor_user_id: int, name: str, *, expected: str) -> None:
        await self._put_own(actor_user_id, name, None, expected)

    async def _put_own(self, actor_user_id: int, name: str, new: OwnCategory | None, expected: str) -> None:
        await self.users.require_superadmin(actor_user_id)
        async with self._change():
            own = await self.own()
            old = own.pop(name, None)
            if (old.version if old is not None else "") != expected:
                raise _bad("geo_err_own_stale")
            before = own if old is None else {**own, name: old}
            for error in await self._own_problems(before, name, new):
                raise error
            if new is not None:
                own[name] = new
            await self.store.set_meta(META_OWN, json.dumps(
                {item.name: {"sites": item.sites, "ip": item.ips} for item in own.values()}, sort_keys=True))
        await self._audit(actor_user_id, "geo_own_saved" if new is not None else "geo_own_deleted",
                          {"name": name, "entries": len(new.entries) if new is not None else 0})
        await self.follow()

    # ── looking and checking ─────────────────────────────────────────────────

    async def lookup(self, actor_user_id: int, text: str) -> tuple[RoutingProfile, Verdict]:
        """Where the default profile sends a site or an address."""
        await self.users.require_superadmin(actor_user_id)
        target = _target(text)
        settings, profiles = await self.routing.settings(), await self.routing.list_all()
        profile = next((p for p in profiles if p.id == settings.default), profiles[0] if profiles else None)
        if profile is None:
            raise InvalidOperation("no profile", key="rt_err_no_profiles")
        state, own = await self.state(), await self.own()
        try:
            index = await asyncio.to_thread(self._index, state.current) if state.current else {}
        except GeoError:
            index = {}
        geo = Geo({kind: (self._original(state.current) / FILE_NAMES[kind], spans) for kind, spans in index.items()},
                  {GEOSITE: {c.name: c.sites for c in own.values()}, GEOIP: {c.name: c.ips for c in own.values()}})
        found = await asyncio.to_thread(categories_with, target, geo)
        rest = Taken(rp.everything_else(profile.data))
        if not isinstance(target, str):
            taken = await asyncio.to_thread(by_address, profile.data, target, geo)
            return profile, Verdict(str(target), taken or rest, categories=found)
        taken = await asyncio.to_thread(by_name, profile.data, target, geo)
        if taken is not None or rp.strategy_of(profile.data) == "AsIs":
            return profile, Verdict(target, taken or rest, categories=found)
        addresses = await _resolve(target)
        for address in addresses:
            taken = await asyncio.to_thread(by_address, profile.data, address, geo)
            if taken is not None:
                return profile, Verdict(target, taken, str(address), tuple(map(str, addresses)), found)
        return profile, Verdict(target, rest, addresses=tuple(map(str, addresses)), categories=found)

    async def check(self, actor_user_id: int, *, on_stage: OnStage = nobody) -> list[PathCheck]:
        """Fetch both files at the public address as an app would: straight, and through every relay.
        *on_stage*: ``fetch``, the ways counted as they end."""
        await self.users.require_superadmin(actor_user_id)
        self._require_public()
        serving = await self.serving()
        if serving is None:
            raise _bad("geo_err_nothing")
        names = self.cert_names() or ()
        ways: list[tuple[str | None, str, str | None]] = [(None, self.host, None)]
        for relay in self.relays().enabled:
            named = is_dns_name(relay.host) and covers(names, relay.host)
            ways.append((relay.name, relay.host if named else self.host, None if named else relay.host))

        ended = 0
        on_stage("fetch", ended, len(ways))

        async def one(relay: str | None, host: str, via: str | None) -> PathCheck:
            nonlocal ended
            base = base_url(host, self.settings.subscription_public_port, serving.secret)
            got = {kind: await fetch(f"{base}/{name}", via=via, seconds=CHECK_SECONDS, user_agent=CHECK_USER_AGENT,
                                     max_bytes=serving.files[kind].size + 1) for kind, name in FILE_NAMES.items()}
            ended += 1
            on_stage("fetch", ended, len(ways))
            return PathCheck(relay, host, got, all(got[kind].sha256 == serving.files[kind].sha256 for kind in GEO_KINDS))

        return list(await asyncio.gather(*(one(*way) for way in ways)))

    async def _audit(self, actor: int | None, action: str, details: dict[str, object]) -> None:
        await self.audit.write_best_effort(actor_user_id=actor, action=action, entity_type=AuditEntityType.KEY_BUNDLE,
                                           entity_id=None, details=details)


def _target(text: str) -> str | ipaddress.IPv4Address | ipaddress.IPv6Address:
    """A site or an address out of what was typed: a link will do."""
    word = re.sub(r"^[a-z][a-z0-9+.-]*://", "", text.strip(), flags=re.IGNORECASE)
    word = re.split(r"[/?#\s]", word, maxsplit=1)[0].rpartition("@")[2]
    try:
        return ipaddress.ip_address(word.strip("[]"))
    except ValueError:
        pass
    try:
        kind, entry = rp.read_entry(word.partition(":")[0])
    except RoutingError:
        kind, entry = "", ""
    if kind != rp.SITES or not entry.startswith("domain:"):
        raise _bad("geo_err_target")
    return entry.removeprefix("domain:")


async def _resolve(name: str) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    try:
        async with asyncio.timeout(RESOLVE_SECONDS):
            found = await asyncio.get_running_loop().getaddrinfo(name, None)
    except (OSError, TimeoutError, UnicodeError):
        return []
    return [ipaddress.ip_address(address) for address in dict.fromkeys(str(item[4][0]).partition("%")[0] for item in found)]
