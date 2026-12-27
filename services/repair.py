"""«🔧 Починить» — the bot's side of a repair from a self-check's report (docs/repair.md).

An item of the report that is not green says what repairs it (``fix``: scripts/wizard/
vpn-bot-wizard-selfcheck). :func:`offers` turns a report into the buttons that may stand under it;
a press is honoured only for what that report offers. The work is a run of the wizard's ``repair``
mode — a plan first, one confirmation, then the item's own check — and its message shows the report
again with that item replaced (services/wizard.py ``report``).

Two parts of a repair are the bot's own managers' (the helper asks for them, nothing is written
twice): ``warp_restart``/``warp_off`` — a tunnel the bot runs itself — and ``warp_split``.

Lines of .env the bot no longer reads go through the ``settings`` mode, as every change of .env.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from config.settings import LEGACY_RELAY_ENV_VARS
from models.dto import WizardRun
from services.errors import InvalidOperation, ServiceError
from services.settings_param import encode
from services.service_text import ServiceText
from services.wizard import Ask, FailedUnit, Item, StatusSnapshot, WizardService
from services.wizard_asks import AskResponder
from services.wizard_modes import REPAIR_ACTIONS, ipv4_ok
from warp.split_manager import SplitStatus

logger = logging.getLogger(__name__)

MODE = "repair"
SETTINGS_MODE = "settings"
# What an item may name besides an action: a screen of the bot, and the lines of .env.
SCREENS = ("cert", "reboot", "core")
LEGACY_ENV = "legacy_env"
# The old address that netplan would bring back: a run of «🌐 Смена IP» (docs/ip-change.md).
NETPLAN = "netplan"
IP_CHANGE_MODE = "ipchange"
OPTIMIZE_ENV = "PYTHONOPTIMIZE"
_BY_ITEM = tuple(action for action in REPAIR_ACTIONS if not action.startswith("unit_") and action != "safe")
_SAFE = ("perms", "helpers")


class RepairError(InvalidOperation):
    """A refusal the admin must see (``key`` is the i18n message)."""


class _Users(Protocol):
    async def require_superadmin(self, telegram_user_id: int) -> object: ...


class _Warp(Protocol):
    async def restart(self) -> None: ...

    async def disable(self) -> None: ...


class _Split(Protocol):
    async def status(self) -> SplitStatus: ...

    async def restart_routes(self) -> None: ...

    async def disable(self) -> None: ...


@dataclass(frozen=True, slots=True)
class Offer:
    """One button under a report: an action of the repair mode, a screen (SCREENS), the lines of
    .env (LEGACY_ENV), netplan (NETPLAN) or a failed unit (``unit``, its number in the report ``index``)."""

    what: str
    unit: FailedUnit | None = None
    index: int = 0


def failed_units(items: Sequence[Item]) -> list[FailedUnit]:
    return [unit for item in items for unit in item.units]


def offers(items: Sequence[Item]) -> list[Offer]:
    """What the items of a report that are not green can be repaired with, the red ones first."""
    out: list[Offer] = []
    names = [name for item in sorted(items, key=lambda i: i.level != "red") if item.level in ("red", "yellow") for name in item.fix]
    units = failed_units(items)
    if any(unit.cls == "warp" for unit in units):
        names.append("warp_routes")
    # The two that only put things as they should be go together.
    if all(name in names for name in _SAFE):
        names = ["safe" if name == _SAFE[0] else name for name in names if name != _SAFE[1]]
    out += [Offer("unit", unit, i) for i, unit in enumerate(units) if unit.cls != "warp"]
    out += [Offer(name) for name in dict.fromkeys(names) if name in (*_BY_ITEM, "safe", *SCREENS, LEGACY_ENV, NETPLAN)]
    return out


class RepairService:
    def __init__(self, *, users: _Users, wizard: WizardService | None, warp: _Warp | None, split: _Split | None, answer_dir: Path) -> None:
        self.users = users
        self.wizard = wizard
        self.warp = warp
        self.split = split
        self.asks = AskResponder(MODE, wizard, answer_dir)
        self.asks.on("warp_restart", self._warp_restart)
        self.asks.on("warp_off", self._warp_off)
        self.asks.on("warp_split", self._warp_split)

    def _wizard(self) -> WizardService:
        if self.wizard is None:
            raise ServiceError("мастер не подключён", key="wizard_unavailable")
        return self.wizard

    async def report(self, run_id: int) -> tuple[WizardRun, StatusSnapshot]:
        """The run whose report the button stood under."""
        wizard = self._wizard()
        run = await wizard.get(run_id)
        snap = await wizard.snapshot(run_id)
        if run.active or not snap.report:
            raise RepairError("отчёта больше нет", key="repair_gone")
        return run, snap

    async def unit(self, run_id: int, index: int) -> FailedUnit:
        units = failed_units((await self.report(run_id))[1].report)
        if not 0 <= index < len(units):
            raise RepairError("отчёта больше нет", key="repair_gone")
        return units[index]

    async def _start(self, actor: int, run_id: int, action: str, unit: str, chat_id: int, message_id: int) -> WizardRun:
        return await self._wizard().start(actor, MODE, {"action": action, "unit": unit, "origin": run_id},
                                          chat_id=chat_id, message_id=message_id)

    async def fix(self, actor: int, run_id: int, action: str, *, chat_id: int, message_id: int) -> WizardRun:
        """The plan of one action the report *run_id* offers; nothing changes yet."""
        await self.users.require_superadmin(actor)
        _, snap = await self.report(run_id)
        if action not in {offer.what for offer in offers(snap.report)} & set(REPAIR_ACTIONS):
            raise RepairError("отчёт этого не предлагает", key="repair_gone")
        return await self._start(actor, run_id, action, "", chat_id, message_id)

    async def fix_unit(self, actor: int, run_id: int, index: int, *, chat_id: int, message_id: int) -> WizardRun:
        """A unit of ours starts again; of somebody else's only the failed mark goes."""
        await self.users.require_superadmin(actor)
        unit = await self.unit(run_id, index)
        action = {"managed": "unit_start", "foreign": "unit_reset"}.get(unit.cls)
        if action is None:
            raise RepairError("этот юнит отсюда не запускают", key="repair_unit_protected")
        return await self._start(actor, run_id, action, unit.name, chat_id, message_id)

    async def remove_env(self, actor: int, names: Sequence[str], *, chat_id: int, message_id: int) -> WizardRun:
        """Lines of .env the bot does not read: a run of «⚙️ Параметры»."""
        await self.users.require_superadmin(actor)
        return await self._wizard().start(actor, SETTINGS_MODE, {"changes": encode(dict.fromkeys(names))},
                                          chat_id=chat_id, message_id=message_id)

    async def fix_netplan(self, actor: int, run_id: int, *, chat_id: int, message_id: int) -> WizardRun:
        """The address netplan holds → the one the server works with, both as the report said them."""
        await self.users.require_superadmin(actor)
        _, snap = await self.report(run_id)
        for item in snap.report:
            if NETPLAN in item.fix and isinstance(item.text, ServiceText):
                old, new = (str(item.text.args.get(name) or "") for name in ("old", "new"))
                if ipv4_ok(old) and ipv4_ok(new) and old != new:
                    return await self._wizard().start(actor, IP_CHANGE_MODE, {"old": old, "new": new}, chat_id=chat_id, message_id=message_id)
        raise RepairError("отчёт этого не предлагает", key="repair_gone")

    async def remove_legacy_env(self, actor: int, *, chat_id: int, message_id: int) -> WizardRun:
        return await self.remove_env(actor, LEGACY_RELAY_ENV_VARS, chat_id=chat_id, message_id=message_id)

    # ---------------------------------------------------------------- what the helper asks for
    async def _warp_restart(self, run: WizardRun, ask: Ask) -> dict[str, Any]:
        if self.warp is None:
            return {"ok": False, "text": "WARP is not wired in this bot"}
        await self.warp.restart()
        logger.info("repair run %d: WARP restarted", run.id)
        return {"ok": True}

    async def _warp_off(self, run: WizardRun, ask: Ask) -> dict[str, Any]:
        """The tunnel took the server's own traffic: off, and off after a restart too."""
        if self.warp is None:
            return {"ok": False, "text": "WARP is not wired in this bot"}
        await self.warp.disable()
        logger.warning("repair run %d: WARP switched off, it took the server's own traffic", run.id)
        return {"ok": True}

    async def _warp_split(self, run: WizardRun, ask: Ask) -> dict[str, Any]:
        if self.split is None:
            return {"ok": False, "text": "the split is not wired in this bot"}
        # Switched off: the routes that are left go. Else the table is filled from the list again.
        if (await self.split.status()).intended_state == "off":
            await self.split.disable()
        else:
            await self.split.restart_routes()
        logger.info("repair run %d: the split routes were set again", run.id)
        return {"ok": True}
