"""«⚙️ Параметры» seen from the bot (docs/parameters.md).

What may be changed is config/settings_catalog.py; the VALUES live in ``.env`` alone. This service
reads them there every time a screen is drawn, keeps what the owner picked but has not applied yet
(the DRAFT, one per superadmin) and the last changes with what each parameter said before, and
starts the one run that applies a draft: the wizard's ``settings`` mode
(scripts/wizard/vpn-bot-wizard-settings) — it checks the new ``.env`` with the real load_settings,
replaces it, restarts what reads it and puts it back when the bot does not come up.

``schema_meta`` holds only the draft (``settings_draft:<admin>``: {KEY: value or null}) and the
history (``settings_history``: at most :data:`HISTORY_MAX` runs) — never a copy of a value in force.

A run starts CONFIRMED: «✅ Применить» under «было → стало» is its one confirmation. The tag of
that screen travels with the button, so what is applied is what was shown: another ``.env`` or
another draft gives another tag, and the screen is shown again.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from io import StringIO
from pathlib import Path
from typing import Protocol

from dotenv import dotenv_values

from adapters.clock import ClockProvider
from config.settings_catalog import BOOL, CATALOG, CHOICE, DAYS, GROUPS, INT, PARAMETERS, PROTOCOL_FLAGS, Parameter
from models.dto import WizardRun
from models.enums import AuditEntityType
from services.audit import AuditService
from services.errors import InvalidOperation, ServiceError
from services.settings_param import FLAGS, SettingsChange, allowed, encode
from services.wizard import WizardService

logger = logging.getLogger(__name__)

MODE = "settings"
META_DRAFT = "settings_draft:"
META_HISTORY = "settings_history"
HISTORY_MAX = 10
ENV_MAX_BYTES = 1024 * 1024
# load_settings reads this one's factory value from the deprecated variable when it is set.
_INHERITS = {"ANOMALY_UNIQUE_NETS": "ANOMALY_MIN_UNIQUE_IPS"}


class SettingsParamsError(InvalidOperation):
    """A refusal the admin must see (``key`` is the i18n message)."""


class MetaStore(Protocol):
    async def get_meta(self, key: str) -> str | None: ...

    async def set_meta(self, key: str, value: str) -> None: ...


class _Users(Protocol):
    async def require_superadmin(self, user_id: int) -> object: ...


def spell(value: int | bool | str | tuple[int, ...]) -> str:
    """A catalogue value as .env spells it."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, tuple):
        return ",".join(map(str, value))
    return str(value)


def _number(text: str) -> int | None:
    """A whole number as load_settings reads it (``+900`` is one); None: not one, or below zero."""
    try:
        number = int(text)
    except ValueError:
        return None
    return number if number >= 0 else None


def canonical(param: Parameter, raw: str | None, factory: str) -> str | None:
    """*raw* of .env as load_settings reads it, spelled one way; None: the bot would refuse it, or
    it is a choice that is gone (:func:`in_force`)."""
    text = (raw or "").strip()
    if raw is None or (not text and param.kind in (INT, BOOL, DAYS)):
        return factory
    if param.kind == INT:
        number = _number(text)
        if number is None:
            return None
        text = str(max(number, param.floor) if number else 0)
    elif param.kind == BOOL:
        word = text.lower()
        text = "true" if word in ("1", "true", "yes", "y", "on") else "false" if word in ("0", "false", "no", "n", "off") else word
    elif param.kind == CHOICE:
        text = text.lower()
    elif param.kind == DAYS:
        days = [_number(day) for day in text.split(",") if day.strip()]
        if None in days:
            return None
        text = ",".join(map(str, sorted({day for day in days if day is not None}, reverse=True)))
    return text if allowed(param, text) else None


def in_force(param: Parameter, raw: str | None, factory: str) -> str | None:
    """What the bot runs with while .env says *raw*: the factory value in place of a choice that is gone."""
    return factory if (raw or "").strip().lower() in param.gone else canonical(param, raw, factory)


@dataclass(frozen=True, slots=True)
class ParamState:
    """One parameter as .env has it now. *value* None: .env says what the bot would refuse
    (edited by hand and not started with since)."""

    param: Parameter
    raw: str | None
    value: str | None
    factory: str
    # In the draft: the new value, or — *resetting* — back to the factory one.
    drafted: bool = False
    draft: str = ""
    resetting: bool = False

    @property
    def changed(self) -> bool:
        return self.value != self.factory


@dataclass(frozen=True, slots=True)
class HistoryEntry:
    run_id: int
    at: str
    by: int | None
    changes: tuple[SettingsChange, ...]


@dataclass(frozen=True, slots=True)
class ParamsView:
    states: Mapping[str, ParamState]
    # The screen's tag: this .env and this draft (:func:`_tag`).
    tag: str
    history: tuple[HistoryEntry, ...] = ()
    active: WizardRun | None = None
    base: str = field(default="", repr=False)

    def group(self, name: str) -> list[ParamState]:
        return [self.states[param.name] for param in CATALOG if param.group == name]

    @property
    def drafted(self) -> list[ParamState]:
        return [state for state in self.states.values() if state.drafted]


def _tag(base: str, draft: Mapping[str, str | None]) -> str:
    return hashlib.sha256(f"{base}|{encode(dict(sorted(draft.items())))}".encode()).hexdigest()[:16]


class SettingsParamsService:
    def __init__(
        self,
        *,
        env_path: Path,
        store: MetaStore,
        users: _Users,
        wizard: WizardService | None,
        audit: AuditService,
        clock: ClockProvider,
        protocol_on: Callable[[str, int | None], Awaitable[str | None]] | None = None,
    ) -> None:
        self.env_path = env_path
        self.store = store
        self.users = users
        self.wizard = wizard
        self.audit = audit
        self.clock = clock
        # What a protocol switched on in .env still needs: its module and the firewall
        # (services/protocol_install.py).
        self.protocol_on = protocol_on
        if wizard is not None:
            wizard.register_after_success(MODE, self.after_success)

    # ---------------------------------------------------------------- reading
    def _env(self) -> tuple[dict[str, str | None], str]:
        """(.env's values, the digest its plan is checked against)."""
        try:
            with self.env_path.open("rb") as fh:
                data = fh.read(ENV_MAX_BYTES + 1)
        except OSError as exc:
            logger.warning("Parameters: .env could not be read (%s)", type(exc).__name__)
            raise SettingsParamsError(".env не читается", key="param_env_unreadable") from None
        if len(data) > ENV_MAX_BYTES:
            raise SettingsParamsError(".env слишком большой", key="param_env_unreadable")
        values = dotenv_values(stream=StringIO(data.decode("utf-8", errors="replace")))
        return dict(values), hashlib.sha256(data).hexdigest()[:16]

    async def _draft(self, actor: int) -> dict[str, str | None]:
        """The draft, without what the catalogue no longer has or allows."""
        try:
            raw = json.loads(await self.store.get_meta(f"{META_DRAFT}{actor}") or "{}")
        except ValueError:
            return {}
        if not isinstance(raw, dict):
            return {}
        return {
            key: value for key, value in raw.items()
            if key in PARAMETERS and (value is None or (isinstance(value, str) and allowed(PARAMETERS[key], value)))
        }

    async def _save_draft(self, actor: int, draft: Mapping[str, str | None]) -> None:
        await self.store.set_meta(f"{META_DRAFT}{actor}", json.dumps(dict(draft), ensure_ascii=False, sort_keys=True))

    async def view(self, actor: int) -> ParamsView:
        await self.users.require_superadmin(actor)
        env, base = self._env()
        draft = await self._draft(actor)
        states: dict[str, ParamState] = {}
        live: dict[str, str | None] = {}
        for param in CATALOG:
            factory = spell(param.default)
            if (older := _INHERITS.get(param.name)) is not None:
                factory = canonical(param, env.get(older), factory) or factory
            raw = env.get(param.name)
            value = in_force(param, raw, factory)
            state = ParamState(param, raw, value, factory)
            if param.name in draft:
                wanted = draft[param.name]
                # What .env says already is no change (applied meanwhile, or by hand).
                if (param.name in env) if wanted is None else wanted != value:
                    live[param.name] = wanted
                    state = ParamState(param, raw, value, factory, drafted=True, draft=wanted if wanted is not None else factory,
                                       resetting=wanted is None)
            states[param.name] = state
        return ParamsView(states=states, tag=_tag(base, live), base=base, history=await self.history(),
                          active=await self.wizard.active() if self.wizard is not None else None)

    # ------------------------------------------------------------------ draft
    async def pick(self, actor: int, name: str, value: str | None) -> ParamsView:
        """*value* (None: the factory one) into the draft; what .env says already takes the
        parameter out of it."""
        await self.users.require_superadmin(actor)
        param = PARAMETERS.get(name)
        if param is None or (value is not None and not allowed(param, value)):
            raise SettingsParamsError("нет такого параметра или значения", key="param_err_value")
        draft = await self._draft(actor)
        draft[name] = value
        await self._save_draft(actor, draft)
        return await self._tidy(actor)

    async def _tidy(self, actor: int) -> ParamsView:
        """The view, and the draft without what changes nothing."""
        view = await self.view(actor)
        await self._save_draft(actor, {s.param.name: None if s.resetting else s.draft for s in view.drafted})
        return view

    async def reset_group(self, actor: int, group: str) -> ParamsView:
        await self.users.require_superadmin(actor)
        if group not in GROUPS:
            raise SettingsParamsError("нет такой группы", key="param_err_value")
        draft = await self._draft(actor)
        draft.update({param.name: None for param in CATALOG if param.group == group})
        await self._save_draft(actor, draft)
        return await self._tidy(actor)

    async def drop(self, actor: int) -> None:
        await self.users.require_superadmin(actor)
        await self._save_draft(actor, {})

    # ---------------------------------------------------------------- history
    async def history(self) -> tuple[HistoryEntry, ...]:
        """The last changes, the newest first."""
        try:
            raw = json.loads(await self.store.get_meta(META_HISTORY) or "[]")
        except ValueError:
            return ()
        entries: list[HistoryEntry] = []
        for item in raw if isinstance(raw, list) else []:
            try:
                changes = tuple(SettingsChange(key=str(c["key"]), before=c["before"], after=c["after"], value=str(c.get("value") or ""))
                                for c in item["changes"])
                entries.append(HistoryEntry(int(item["run"]), str(item["at"]), item.get("by"), changes))
            except (KeyError, TypeError, ValueError):
                continue
        return tuple(entries[:HISTORY_MAX])

    async def undo(self, actor: int, run_id: int) -> tuple[ParamsView, tuple[str, ...]]:
        """What the change *run_id* replaced, back into the draft (it is applied like any other),
        and the parameters it could not bring back: load_settings took what .env said, the catalogue
        has no such value (written by hand). They stay as they are now — never the factory value
        instead."""
        await self.users.require_superadmin(actor)
        entry = next((e for e in await self.history() if e.run_id == run_id), None)
        if entry is None:
            raise SettingsParamsError("нет такого изменения", key="param_err_history_gone")
        draft = await self._draft(actor)
        left: list[str] = []
        for change in entry.changes:
            param = PARAMETERS.get(change.key)
            if param is None:
                continue  # a protocol's switch: it goes off through its module, not here
            before = None if change.before is None else canonical(param, change.before, spell(param.default))
            if before is None and change.before is not None:
                left.append(change.key)
                continue
            draft[change.key] = before
        await self._save_draft(actor, draft)
        return await self._tidy(actor), tuple(left)

    # -------------------------------------------------------------------- run
    def _wizard(self) -> WizardService:
        if self.wizard is None:
            raise ServiceError("мастер не подключён", key="wizard_unavailable")
        return self.wizard

    async def apply(self, actor: int, tag: str, *, chat_id: int | None, message_id: int | None) -> WizardRun:
        """The run of the draft shown under *tag*. SUPERADMIN; TOTP is the handler's."""
        view = await self.view(actor)
        if not view.drafted:
            raise SettingsParamsError("черновик пуст", key="param_err_draft_empty")
        if view.tag != tag:
            raise SettingsParamsError("черновик или .env изменились", key="param_err_draft_changed")
        changes = {s.param.name: None if s.resetting else s.draft for s in view.drafted}
        return await self._wizard().start(actor, MODE, {"changes": encode(changes), "base": view.base},
                                          chat_id=chat_id, message_id=message_id, confirmed=True)

    async def switch_on(self, actor: int, protocol: str, *, chat_id: int | None, message_id: int | None) -> WizardRun:
        """``<PROTOCOL>_ENABLED=true`` through the same mode («🧩 Протоколы»)."""
        await self.users.require_superadmin(actor)
        flag = PROTOCOL_FLAGS.get(protocol)
        if flag is None:
            raise SettingsParamsError("нет такого протокола", key="param_err_value")
        _env, base = self._env()
        return await self._wizard().start(actor, MODE, {"changes": encode({flag: "true"}), "base": base},
                                          chat_id=chat_id, message_id=message_id, confirmed=True)

    async def after_success(self, run: WizardRun) -> str | None:
        """The run's changes into the history, its draft done; a protocol switched on: its module
        and the firewall. Runs in whichever process reports the run — more than once is the same."""
        snap = await self._wizard().snapshot(run.id)
        if snap.settings is None or not snap.settings.changes:
            return None
        changes = snap.settings.changes
        done = await self.history()
        if all(entry.run_id != run.id for entry in done):
            entry = HistoryEntry(run.id, self.clock.now(), run.started_by, changes)
            await self.store.set_meta(META_HISTORY, json.dumps([
                {"run": e.run_id, "at": e.at, "by": e.by,
                 "changes": [{"key": c.key, "before": c.before, "after": c.after, "value": c.value} for c in e.changes]}
                for e in (entry, *done)[:HISTORY_MAX]
            ], ensure_ascii=False))
            await self.audit.write_best_effort(
                actor_user_id=run.started_by, action="settings_changed", entity_type=AuditEntityType.SYSTEM, entity_id=run.id,
                details={"changes": {c.key: f"{'—' if c.before is None else c.before} → {'—' if c.after is None else c.after}" for c in changes}},
            )
        if run.started_by is not None:
            draft = await self._draft(run.started_by)
            # A value drafted for the same parameter while the run worked is another choice: it stays.
            applied = {c.key: c.after for c in changes}
            left = {key: value for key, value in draft.items() if key not in applied or applied[key] != value}
            if left != draft:
                await self._save_draft(run.started_by, left)
        notes = []
        for change in changes:
            if change.key in FLAGS and self.protocol_on is not None:
                notes.append(await self.protocol_on(FLAGS[change.key], run.started_by))
        return "\n".join(note for note in notes if note) or None
