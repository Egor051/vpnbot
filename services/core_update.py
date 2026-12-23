"""«⬆️ Xray / Hysteria2» seen from the bot (docs/core-update.md).

The root helper scripts/wizard/vpn-bot-wizard-core does every update. It moves a core to any
release (a downgrade or a prerelease included) or to a binary the host kept, or updates Xray's
geodata. Each run is checked, tested with the live config BEFORE the swap, swapped atomically,
verified, and rolled back on a failure. It runs in the wizard's own transient unit, so a restart
of the bot loses nothing: the wizard's monitor (services/wizard.py) carries on and reports. The
bot:

* shows the installed version of each core (``<binary> version`` — world-executable, no privilege)
  and the version it PINNED;
* lists the releases (adapters/github_releases.py — the latest stable and the latest prerelease
  found in the LIST, never from ``/releases/latest``, which skips prereleases), a page at a time,
  cached (:data:`CACHE_SECONDS`, at most :data:`CACHE_MAX` pages: GitHub allows 60 requests an
  hour without a token);
* lists the binaries the host KEPT for a rollback without a download (the helper's 0644 index);
* keeps the settings in ``schema_meta`` ``core_update_settings``: how many binaries are kept
  (``keep``, which the helper reads) and the new-version notice (``notify``, off by default);
* pins the version after a run that succeeded — ``schema_meta`` ``core_versions`` (no schema
  migration), from the run's ``core`` event, in an after-success hook. The self-check reads it
  read-only and reports a binary that is not the pinned one, and an available update, in yellow
  (scripts/wizard/vpn-bot-wizard-selfcheck, ``core``);
* when the notice is on, tells the superadmins ONCE about each new stable release of an installed
  core (checked every :data:`NOTICE_EVERY_SECONDS` from the wizard's loop; ``core_update_notice``).
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from adapters.github_releases import GithubError, GithubReleases, Release, tag_ok, version_tuple
from adapters.shell_runner import ShellRunner
from models.dto import WizardRun
from models.enums import AuditEntityType
from services.audit import AuditService
from services.errors import InvalidOperation, ServiceError
from services.wizard import WizardService

logger = logging.getLogger(__name__)

MODE = "core"
META_PINS = "core_versions"
META_SETTINGS = "core_update_settings"
META_NOTICE = "core_update_notice"
BINARIES = {"xray": Path("/usr/local/bin/xray"), "hysteria2": Path("/usr/local/bin/hysteria")}
GEODATA = "geodata"
ARCHIVE_INDEX = Path("/var/lib/vpn-bot-wizard/core-archive.json")
KEEP_DEFAULT = 3
KEEP_MAX = 10
# What «🗄 Хранить» cycles through.
KEEP_CHOICES = (1, 2, 3, 5)
CACHE_SECONDS = 600
CACHE_MAX = 16
NOTICE_EVERY_SECONDS = 6 * 3600
# Pages of the list searched for the latest stable release (Xray can publish several
# prereleases in a row).
STABLE_SEARCH_PAGES = 2
_VERSION_RE = {
    "xray": re.compile(r"^Xray\s+v?([0-9]+\.[0-9]+\.[0-9]+)\b", re.M),
    "hysteria2": re.compile(r"^Version:\s*v?([0-9]+\.[0-9]+\.[0-9]+)\b", re.M | re.I),
}
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")


class MetaStore(Protocol):
    async def get_meta(self, key: str) -> str | None: ...

    async def set_meta(self, key: str, value: str) -> None: ...


class _Users(Protocol):
    async def require_superadmin(self, user_id: int) -> object: ...


# (component, the new stable tag) → the superadmins are told.
Notify = Callable[[str, str], Awaitable[None]]


class CoreUpdateError(InvalidOperation):
    """A refused «⬆️ Xray / Hysteria2»; ``key`` is the i18n message."""


@dataclass(frozen=True, slots=True)
class CoreState:
    component: str
    installed: bool
    version: str
    pinned: str


@dataclass(frozen=True, slots=True)
class KeptBinary:
    version: str
    sha256: str
    size: int
    saved: str


@dataclass(frozen=True, slots=True)
class CoreSettings:
    keep: int = KEEP_DEFAULT
    notify: bool = False


@dataclass(frozen=True, slots=True)
class ReleasePage:
    component: str
    page: int
    items: list[Release]
    has_next: bool


@dataclass(frozen=True, slots=True)
class CoreOverview:
    state: CoreState
    stable: Release | None
    prerelease: Release | None
    kept: list[KeptBinary] = field(default_factory=list)
    # Why the releases are unknown ("" when they were read).
    error: str = ""


def version_of(component: str, output: str) -> str:
    """`<binary> version` as the release's tag writes it (the lib's core_version_of)."""
    m = _VERSION_RE[component].search(output)
    if m is None:
        return ""
    return f"v{m.group(1)}" if component == "xray" else f"app/v{m.group(1)}"


def latest(releases: list[Release], *, prerelease: bool) -> Release | None:
    """The highest version among the stable releases, or among the prereleases."""
    chosen = [r for r in releases if r.prerelease == prerelease]
    return max(chosen, key=lambda r: version_tuple(r.tag), default=None)


class CoreUpdateService:
    def __init__(
        self,
        *,
        store: MetaStore,
        shell: ShellRunner,
        users: _Users,
        audit: AuditService,
        wizard: WizardService | None = None,
        binaries: dict[str, Path] | None = None,
        releases: GithubReleases | None = None,
        archive_index: Path = ARCHIVE_INDEX,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.store = store
        self.shell = shell
        self.users = users
        self.audit = audit
        self.wizard = wizard
        self.binaries = binaries or dict(BINARIES)
        self.releases = releases or GithubReleases()
        self.archive_index = archive_index
        self._clock = clock
        self._pages: dict[tuple[str, int], tuple[float, list[Release], bool]] = {}
        # Set by bot/app.py: tells the superadmins about a new stable release.
        self.notify: Notify | None = None
        if wizard is not None:
            wizard.register_after_success(MODE, self.after_success)
            wizard.add_tick_hook(self.tick)

    # ── versions ──────────────────────────────────────────────────────────────

    async def pins(self) -> dict[str, str]:
        raw = await self.store.get_meta(META_PINS)
        try:
            data = json.loads(raw) if raw else {}
        except ValueError:
            return {}
        if not isinstance(data, dict):
            return {}
        return {k: v for k, v in data.items() if k in BINARIES and isinstance(v, str) and tag_ok(k, v)}

    async def _state(self, component: str, pins: dict[str, str]) -> CoreState:
        path = self.binaries[component]
        version = ""
        if path.is_file():
            result = await self.shell.run([str(path), "version"], timeout=15, max_output_chars=2000)
            version = version_of(component, result.stdout or "") if result.returncode == 0 else ""
        return CoreState(component=component, installed=path.is_file(), version=version, pinned=pins.get(component, ""))

    async def states(self, actor_user_id: int) -> list[CoreState]:
        await self.users.require_superadmin(actor_user_id)
        pins = await self.pins()
        return [await self._state(component, pins) for component in self.binaries]

    def _component(self, component: str) -> str:
        if component not in self.binaries:
            raise CoreUpdateError("нет такого ядра", key="core_err_component")
        return component

    async def _page(self, component: str, page: int) -> tuple[list[Release], bool]:
        key = (component, page)
        now = self._clock()
        cached = self._pages.get(key)
        if cached is not None and now - cached[0] < CACHE_SECONDS:
            return cached[1], cached[2]
        try:
            items, more = await self.releases.page(component, page)
        except GithubError as exc:
            raise CoreUpdateError(str(exc), key="core_err_github", params={"error": str(exc)[:300]}) from None
        while len(self._pages) >= CACHE_MAX:
            del self._pages[min(self._pages, key=lambda k: self._pages[k][0])]
        self._pages[key] = (now, items, more)
        return items, more

    async def release_page(self, actor_user_id: int, component: str, page: int) -> ReleasePage:
        await self.users.require_superadmin(actor_user_id)
        self._component(component)
        if isinstance(page, bool) or not isinstance(page, int) or page < 1:
            raise CoreUpdateError("нет такой страницы", key="core_err_page")
        items, more = await self._page(component, page)
        return ReleasePage(component=component, page=page, items=items, has_next=more)

    async def _latest(self, component: str) -> tuple[Release | None, Release | None]:
        """(the latest stable release, the latest prerelease when it is newer than that)."""
        seen: list[Release] = []
        for page in range(1, STABLE_SEARCH_PAGES + 1):
            items, more = await self._page(component, page)
            seen += items
            if latest(seen, prerelease=False) is not None or not more:
                break
        stable = latest(seen, prerelease=False)
        pre = latest(seen, prerelease=True)
        if pre is not None and stable is not None and version_tuple(pre.tag) <= version_tuple(stable.tag):
            pre = None
        return stable, pre

    async def overview(self, actor_user_id: int, component: str) -> CoreOverview:
        await self.users.require_superadmin(actor_user_id)
        self._component(component)
        state = await self._state(component, await self.pins())
        kept = [k for k in self.kept(component) if k.version != state.version]
        try:
            stable, pre = await self._latest(component)
        except CoreUpdateError as exc:
            return CoreOverview(state=state, stable=None, prerelease=None, kept=kept, error=str(exc))
        return CoreOverview(state=state, stable=stable, prerelease=pre, kept=kept)

    def kept(self, component: str) -> list[KeptBinary]:
        """The binaries the host kept (the helper's index, 0644), newest first; [] when unknown."""
        try:
            data = json.loads(self.archive_index.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        entries = data.get(component) if isinstance(data, dict) else None
        out = []
        for entry in entries if isinstance(entries, list) else []:
            if (isinstance(entry, dict) and tag_ok(component, str(entry.get("version")))
                    and _SHA_RE.match(str(entry.get("sha256"))) and isinstance(entry.get("size"), int)):
                out.append(KeptBinary(version=str(entry["version"]), sha256=str(entry["sha256"]), size=int(entry["size"]),
                                      saved=str(entry.get("saved") or "")[:16]))
        return out[:KEEP_MAX]

    # ── settings ──────────────────────────────────────────────────────────────

    async def settings(self) -> CoreSettings:
        raw = await self.store.get_meta(META_SETTINGS)
        try:
            data = json.loads(raw) if raw else {}
        except ValueError:
            data = {}
        if not isinstance(data, dict):
            data = {}
        keep = data.get("keep")
        if not isinstance(keep, int) or isinstance(keep, bool) or not 1 <= keep <= KEEP_MAX:
            keep = KEEP_DEFAULT
        return CoreSettings(keep=keep, notify=data.get("notify") is True)

    async def _save_settings(self, actor_user_id: int, new: CoreSettings, old: CoreSettings) -> CoreSettings:
        await self.store.set_meta(META_SETTINGS, json.dumps({"keep": new.keep, "notify": new.notify}, sort_keys=True))
        await self.audit.write_best_effort(
            actor_user_id=actor_user_id, action="core_update_settings", entity_type=AuditEntityType.WIZARD,
            entity_id=None,
            details={"keep": new.keep, "notify": new.notify, "previous": {"keep": old.keep, "notify": old.notify}},
        )
        return new

    async def set_keep(self, actor_user_id: int, keep: int) -> CoreSettings:
        await self.users.require_superadmin(actor_user_id)
        if isinstance(keep, bool) or not isinstance(keep, int) or not 1 <= keep <= KEEP_MAX:
            raise CoreUpdateError("вне диапазона", key="core_err_keep", params={"max": KEEP_MAX})
        old = await self.settings()
        return await self._save_settings(actor_user_id, CoreSettings(keep=keep, notify=old.notify), old)

    async def set_notify(self, actor_user_id: int, notify: bool) -> CoreSettings:
        await self.users.require_superadmin(actor_user_id)
        old = await self.settings()
        return await self._save_settings(actor_user_id, CoreSettings(keep=old.keep, notify=bool(notify)), old)

    # ── a run ─────────────────────────────────────────────────────────────────

    async def start(self, actor_user_id: int, component: str, version: str = "", *, chat_id: int | None = None,
                    message_id: int | None = None) -> WizardRun:
        """A run of the helper: *component* to *version* ("" = the latest stable), or the geodata."""
        await self.users.require_superadmin(actor_user_id)
        if self.wizard is None:
            raise ServiceError("мастер не подключён", key="wizard_unavailable")
        if component == GEODATA:
            if version:
                raise CoreUpdateError("у geodata нет версии", key="core_err_version")
            if not self.binaries["xray"].is_file():
                raise CoreUpdateError("не установлено", key="core_err_not_installed")
        else:
            self._component(component)
            if not self.binaries[component].is_file():
                raise CoreUpdateError("не установлено", key="core_err_not_installed")
            if version and not tag_ok(component, version):
                raise CoreUpdateError("не тег этого ядра", key="core_err_version")
        params: dict[str, Any] = {"component": component}
        if version:
            params["version"] = version
        return await self.wizard.start(actor_user_id, MODE, params, chat_id=chat_id, message_id=message_id)

    async def after_success(self, run: WizardRun) -> str | None:
        """The version the run's verify found healthy becomes the pinned one."""
        if self.wizard is None:
            return None
        core = (await self.wizard.snapshot(run.id)).core
        if core is None or core.get("component") not in BINARIES or not tag_ok(core["component"], core.get("version", "")):
            return None
        pins = await self.pins()
        if pins.get(core["component"]) == core["version"]:
            return None
        pins[core["component"]] = core["version"]
        await self.store.set_meta(META_PINS, json.dumps(pins, sort_keys=True))
        await self.audit.write_best_effort(
            actor_user_id=run.started_by, action="core_version_pinned", entity_type=AuditEntityType.WIZARD,
            entity_id=run.id, details={"component": core["component"], "version": core["version"],
                                       "previous": core.get("previous", "")},
        )
        return f"📌 {core['component']} {core['version']} pinned"

    # ── the new-version notice ────────────────────────────────────────────────

    async def _notice_state(self) -> dict[str, Any]:
        raw = await self.store.get_meta(META_NOTICE)
        try:
            data = json.loads(raw) if raw else {}
        except ValueError:
            data = {}
        return data if isinstance(data, dict) else {}

    async def tick(self) -> bool:
        """The wizard loop's hook: the notice, never a reason to poll faster (False)."""
        await self.check_new_versions()
        return False

    async def check_new_versions(self) -> bool:
        """A tick of the wizard's loop: every NOTICE_EVERY_SECONDS, when the notice is on, tell the
        superadmins once about a new stable release of each installed core. True when it looked."""
        if self.notify is None or not (await self.settings()).notify:
            return False
        state = await self._notice_state()
        checked = state.get("checked")
        now = self._clock()
        if isinstance(checked, (int, float)) and now - float(checked) < NOTICE_EVERY_SECONDS:
            return False
        told_raw = state.get("told")
        told = {k: v for k, v in told_raw.items() if isinstance(k, str) and isinstance(v, str)} if isinstance(told_raw, dict) else {}
        pins = await self.pins()
        for component in self.binaries:
            current = await self._state(component, pins)
            if not current.installed or not current.version:
                continue
            try:
                stable, _pre = await self._latest(component)
            except CoreUpdateError as exc:
                logger.info("New-version check of %s skipped: %s", component, exc)
                continue
            if (stable is None or version_tuple(stable.tag) <= version_tuple(current.version)
                    or told.get(component) == stable.tag):
                continue
            try:
                await self.notify(component, stable.tag)
            except Exception:
                logger.warning("The new-version notice of %s %s could not be sent", component, stable.tag, exc_info=True)
                continue
            told[component] = stable.tag
        await self.store.set_meta(META_NOTICE, json.dumps({"checked": int(now), "told": told}, sort_keys=True))
        return True
