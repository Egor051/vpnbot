"""«⬆️ Xray / Hysteria2» seen from the bot (docs/core-update.md).

The root helper scripts/wizard/vpn-bot-wizard-core does the update (the latest GitHub release,
checked, tested with the live config BEFORE the swap, swapped atomically, verified, rolled back on a
failure). The bot:

* shows the installed version of each core (``<binary> version`` — world-executable, no privilege)
  and the version it PINNED;
* pins the version after a run that succeeded — ``schema_meta`` ``core_versions`` (no schema
  migration: a key of the existing key/value table), from the run's ``core`` event, in an
  after-success hook (idempotent: it runs in whichever process reports the run). The self-check
  reads it read-only and reports a binary that is not the pinned one, and an available update, in
  yellow (scripts/wizard/vpn-bot-wizard-selfcheck, ``core``).
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from adapters.shell_runner import ShellRunner
from models.dto import WizardRun
from models.enums import AuditEntityType
from services.audit import AuditService
from services.errors import InvalidOperation, ServiceError
from services.wizard import WizardService

logger = logging.getLogger(__name__)

MODE = "core"
META_PINS = "core_versions"
BINARIES = {"xray": Path("/usr/local/bin/xray"), "hysteria2": Path("/usr/local/bin/hysteria")}
_VERSION_RE = {
    "xray": re.compile(r"^Xray\s+v?([0-9]+\.[0-9]+\.[0-9]+)\b", re.M),
    "hysteria2": re.compile(r"^Version:\s*v?([0-9]+\.[0-9]+\.[0-9]+)\b", re.M | re.I),
}
_TAG_RE = {"xray": re.compile(r"^v[0-9]+\.[0-9]+\.[0-9]+$"), "hysteria2": re.compile(r"^app/v[0-9]+\.[0-9]+\.[0-9]+$")}


class MetaStore(Protocol):
    async def get_meta(self, key: str) -> str | None: ...

    async def set_meta(self, key: str, value: str) -> None: ...


class _Users(Protocol):
    async def require_superadmin(self, user_id: int) -> object: ...


class CoreUpdateError(InvalidOperation):
    """A refused «⬆️ Xray / Hysteria2»; ``key`` is the i18n message."""


@dataclass(frozen=True, slots=True)
class CoreState:
    component: str
    installed: bool
    version: str
    pinned: str


def version_of(component: str, output: str) -> str:
    """`<binary> version` as the release's tag writes it (the lib's core_version_of)."""
    m = _VERSION_RE[component].search(output)
    if m is None:
        return ""
    return f"v{m.group(1)}" if component == "xray" else f"app/v{m.group(1)}"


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
    ) -> None:
        self.store = store
        self.shell = shell
        self.users = users
        self.audit = audit
        self.wizard = wizard
        self.binaries = binaries or dict(BINARIES)
        if wizard is not None:
            wizard.register_after_success(MODE, self.after_success)

    async def pins(self) -> dict[str, str]:
        raw = await self.store.get_meta(META_PINS)
        try:
            data = json.loads(raw) if raw else {}
        except ValueError:
            return {}
        if not isinstance(data, dict):
            return {}
        return {k: v for k, v in data.items() if k in _TAG_RE and isinstance(v, str) and _TAG_RE[k].match(v)}

    async def states(self, actor_user_id: int) -> list[CoreState]:
        await self.users.require_superadmin(actor_user_id)
        pins = await self.pins()
        out = []
        for component, path in self.binaries.items():
            version = ""
            if path.is_file():
                result = await self.shell.run([str(path), "version"], timeout=15, max_output_chars=2000)
                version = version_of(component, result.stdout or "") if result.returncode == 0 else ""
            out.append(CoreState(component=component, installed=path.is_file(), version=version,
                                 pinned=pins.get(component, "")))
        return out

    async def start(self, actor_user_id: int, component: str, *, chat_id: int | None = None,
                    message_id: int | None = None) -> WizardRun:
        await self.users.require_superadmin(actor_user_id)
        if self.wizard is None:
            raise ServiceError("мастер не подключён", key="wizard_unavailable")
        if component not in self.binaries:
            raise CoreUpdateError("нет такого ядра", key="core_err_component")
        if not self.binaries[component].is_file():
            raise CoreUpdateError("не установлено", key="core_err_not_installed")
        return await self.wizard.start(actor_user_id, MODE, {"component": component}, chat_id=chat_id,
                                       message_id=message_id)

    async def after_success(self, run: WizardRun) -> str | None:
        """The version the run's verify found healthy becomes the pinned one."""
        if self.wizard is None:
            return None
        core = (await self.wizard.snapshot(run.id)).core
        if core is None or core.get("component") not in _TAG_RE or not _TAG_RE[core["component"]].match(core.get("version", "")):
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
