"""«⚠️ Что разошлось» — the bot's side of an update a check stopped (docs/drift.md).

An update that stopped before any change brings its findings (services/deploy_stops.py). For each
the owner picks: «🔧 Привести к репозиторию» — a run of the wizard's ``drift`` mode, plan first —
or «➡️ Оставить как есть и обновить» — one more update that leaves exactly the shown findings
(``accept``: code and hash) as they are. deploy.sh compares the hash again: what changed since it
was shown, or came anew, stops the update again.

The host check's alert (services/host_check.py) offers the same fix for its rows, and a change of
the SSH settings waits here for «✅ SSH работает» (the helper's ask ``ssh_ok``): only the owner
answers it, never the bot by itself.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from adapters.clock import ClockProvider
from models.dto import WizardRun
from services.deploy_stops import KEPT_KEY, DeployStop, kept_with
from services.errors import InvalidOperation, ServiceError
from services.host_check import HostCheckReport, read_report
from services.wizard import StatusSnapshot, WizardService
from services.wizard_asks import AskResponder

logger = logging.getLogger(__name__)

MODE = "drift"
UPDATE_MODE = "update"
SSH_ASK = "ssh_ok"


class DriftError(InvalidOperation):
    """A refusal the admin must see (``key`` is the i18n message)."""


class MetaStore(Protocol):
    async def get_meta(self, key: str) -> str | None: ...

    async def set_meta(self, key: str, value: str) -> None: ...


class _Users(Protocol):
    async def require_superadmin(self, telegram_user_id: int) -> object: ...


@dataclass(frozen=True, slots=True)
class Stopped:
    """An update that stopped before any change, with what stopped it."""

    run: WizardRun
    stops: tuple[DeployStop, ...]

    @property
    def accept(self) -> str | None:
        """What «Оставить» hands the next update, None when something cannot be left. The
        findings the stopped run already left count too: it stopped on what is new."""
        return accepted(self.run, self.stops)


def accepted(run: WizardRun, stops: tuple[DeployStop, ...]) -> str | None:
    if not stops or not all(stop.keepable for stop in stops):
        return None
    before = [item for item in run.params.get("accept", "").split(",") if item]
    return ",".join(dict.fromkeys([*before, *(stop.accept for stop in stops)]))


class DriftService:
    def __init__(
        self, *, store: MetaStore, users: _Users, wizard: WizardService | None, clock: ClockProvider, answer_dir: Path,
        host_state: Path | None = None,
    ) -> None:
        self.store = store
        self.users = users
        self.wizard = wizard
        self.clock = clock
        self.host_state = host_state
        # The owner answers, not the monitor: no tick hook (wizard=None), only the answer file.
        self._answers = AskResponder(MODE, None, answer_dir)
        if wizard is not None:
            wizard.register_after_success(UPDATE_MODE, self.after_update)

    def _wizard(self) -> WizardService:
        if self.wizard is None:
            raise ServiceError("мастер не подключён", key="wizard_unavailable")
        return self.wizard

    # ---------------------------------------------------------------- the stopped update
    async def stopped(self, run_id: int) -> Stopped:
        wizard = self._wizard()
        run = await wizard.get(run_id)
        failure = (await wizard.snapshot(run_id)).deploy_failure
        if run.mode != UPDATE_MODE or run.active or failure is None or not failure.stops:
            raise DriftError("нет такой остановки", key="drift_gone")
        return Stopped(run, failure.stops)

    async def fix(self, actor: int, run_id: int, digest: str, *, chat_id: int, message_id: int) -> WizardRun:
        """The plan of «🔧 Привести» for one finding of the update *run_id*."""
        await self.users.require_superadmin(actor)
        stop = next((s for s in (await self.stopped(run_id)).stops if s.hash == digest and s.fixable), None)
        if stop is None:
            raise DriftError("нет такого пункта", key="drift_gone")
        return await self._wizard().start(actor, MODE, {"code": stop.code, "path": stop.file, "origin": run_id},
                                          chat_id=chat_id, message_id=message_id)

    async def keep(self, actor: int, run_id: int, *, chat_id: int, message_id: int) -> WizardRun:
        """One more update that leaves the shown findings as they are — started confirmed."""
        await self.users.require_superadmin(actor)
        accept = (await self.stopped(run_id)).accept
        if accept is None:
            raise DriftError("есть пункты, которые нельзя оставить", key="drift_cannot_keep")
        return await self._wizard().start(actor, UPDATE_MODE, {"accept": accept}, chat_id=chat_id, message_id=message_id,
                                          confirmed=True)

    async def after_update(self, run: WizardRun) -> str | None:
        """An update that left findings as they are went through: remember them with the date."""
        accept = run.params.get("accept", "")
        if accept:
            await self.store.set_meta(KEPT_KEY, kept_with(await self.store.get_meta(KEPT_KEY), accept, self.clock.now()))
        return None

    # ---------------------------------------------------------------- the host check's rows
    async def host_report(self) -> HostCheckReport | None:
        return await asyncio.to_thread(read_report, *([self.host_state] if self.host_state is not None else []))

    async def fix_host(self, actor: int, digest: str, *, chat_id: int, message_id: int) -> WizardRun:
        """The plan of «🔧 Привести» for a row of the last host check (its alert's button)."""
        await self.users.require_superadmin(actor)
        report = await self.host_report()
        row = next((f for f in report.findings if f.digest == digest and f.fixable), None) if report is not None else None
        if row is None:
            raise DriftError("нет такого пункта", key="drift_gone")
        return await self._wizard().start(actor, MODE, {"code": row.stop_code, "path": row.path}, chat_id=chat_id, message_id=message_id)

    # ---------------------------------------------------------------- «✅ SSH работает»
    async def answer_ssh(self, actor: int, run_id: int, ok: bool) -> bool:
        """The owner's word on the SSH login; False: the helper no longer waits for it."""
        await self.users.require_superadmin(actor)
        wizard = self._wizard()
        run = await wizard.get(run_id)
        ask = (await wizard.snapshot(run_id)).pending_ask
        if run.mode != MODE or not run.active or ask is None or ask.what != SSH_ASK:
            return False
        await asyncio.to_thread(self._answers.write_answer, run_id, ask.nonce, {"ok": ok})
        logger.info("drift run %d: the owner says SSH %s", run_id, "works" if ok else "does not work")
        return True


def ssh_question(snap: StatusSnapshot | None) -> int | None:
    """The minutes the helper waits for «✅ SSH работает», None when it does not ask."""
    if snap is None or snap.pending_ask is None or snap.pending_ask.what != SSH_ASK:
        return None
    minutes = snap.pending_ask.fields.get("minutes")
    return minutes if isinstance(minutes, int) and not isinstance(minutes, bool) else 10
