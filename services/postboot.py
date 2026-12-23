"""The report after a boot and the bot's side of «🔁 Безопасный ребут» (docs/reboot.md).

The report is a run of the wizard's read-only ``postboot`` mode (scripts/wizard/
vpn-bot-wizard-postboot: listeners, WARP against the intent, the host's egress, failed units,
what warp-failsafe did, the restarts). This service decides WHEN and for WHOM:

* once per boot: the kernel's boot id (``/proc/sys/kernel/random/boot_id``) against the one
  the last report was made for (``schema_meta`` ``wizard_postboot_boot_id``). The very first
  pass only records it (nothing to compare with). The run starts when the host has been up
  :data:`MIN_UPTIME` — warp-failsafe judges 75 s after the boot (its timer) — and nothing else runs;
* after «🔁 Безопасный ребут» (its run succeeded: ``wizard_reboot_pending``) the report is
  ALWAYS sent; after any other boot — the scheduled ``even-day-reboot.timer``, a crash, the
  hoster — only on a deviation, or always, as «📨 Отчёт после загрузки» says
  (``wizard_postboot_report``: ``deviations`` | ``always``);
* a safe reboot whose timer did not reboot (its job found the gate red: a run, a deploy,
  dpkg, the module — ``reboot.json`` «aborted») is told to the superadmins once.

The run's origin is ``scheduled``: the wizard reports it to every superadmin
(:meth:`services.wizard.WizardService._report`), this service says whether it must.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from aiogram.types import InlineKeyboardMarkup

from i18n import t
from models.dto import WizardRun
from models.enums import AuditEntityType
from services.audit import AuditService
from services.errors import InvalidOperation, ServiceError
from services.service_text import say
from services.wizard import STATE_DIR, MetaStore, WizardService
from utils.formatting import h

logger = logging.getLogger(__name__)

MODE_POSTBOOT = "postboot"
MODE_REBOOT = "reboot"
BOOT_ID_PATH = Path("/proc/sys/kernel/random/boot_id")
UPTIME_PATH = Path("/proc/uptime")
REBOOT_STATE = "reboot.json"
META_BOOT = "wizard_postboot_boot_id"
META_POLICY = "wizard_postboot_report"
META_PENDING = "wizard_reboot_pending"
# The report run of the boot after a safe reboot: "<postboot run id>:<reboot run id>".
META_MANUAL = "wizard_postboot_after_reboot"
POLICIES = ("deviations", "always")
DEFAULT_POLICY = "deviations"
MIN_UPTIME = 150.0

Notify = Callable[[str, InlineKeyboardMarkup | None], Awaitable[None]]


class PostbootService:
    def __init__(
        self,
        *,
        wizard: WizardService | None,
        store: MetaStore,
        audit: AuditService,
        boot_id_path: Path = BOOT_ID_PATH,
        uptime_path: Path = UPTIME_PATH,
        state_dir: Path = STATE_DIR,
        min_uptime: float = MIN_UPTIME,
    ) -> None:
        self.wizard = wizard
        self.store = store
        self.audit = audit
        self.boot_id_path = boot_id_path
        self.uptime_path = uptime_path
        self.state_dir = state_dir
        self.min_uptime = min_uptime
        # Wired by the bot layer (bot/app.py): a message to every superadmin.
        self.notify: Notify | None = None
        if wizard is not None:
            wizard.add_scheduler(self.maybe_start)
            wizard.add_tick_hook(self.tick)
            wizard.register_after_success(MODE_REBOOT, self._after_reboot)
            wizard.register_after_finish(MODE_POSTBOOT, self._after_postboot)
            wizard.register_report_always(MODE_POSTBOOT, self.report_always)

    # ------------------------------------------------------------- the host
    def _read(self, path: Path) -> str:
        try:
            return path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    async def boot_id(self) -> str:
        return (await asyncio.to_thread(self._read, self.boot_id_path)).strip()

    async def uptime(self) -> float | None:
        raw = await asyncio.to_thread(self._read, self.uptime_path)
        try:
            return float(raw.split()[0])
        except (IndexError, ValueError):
            return None

    async def reboot_state(self) -> dict[str, Any]:
        raw = await asyncio.to_thread(self._read, self.state_dir / REBOOT_STATE)
        try:
            data = json.loads(raw) if raw else {}
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    # ------------------------------------------------------------- the setting
    async def policy(self) -> str:
        value = await self.store.get_meta(META_POLICY)
        return value if value in POLICIES else DEFAULT_POLICY

    async def set_policy(self, actor_user_id: int, policy: str) -> None:
        if policy not in POLICIES:
            raise InvalidOperation("нет такой настройки", key="wizard_postboot_policy_invalid")
        await self.store.set_meta(META_POLICY, policy)
        await self.audit.write_best_effort(
            actor_user_id=actor_user_id,
            action="wizard_postboot_policy_changed",
            entity_type=AuditEntityType.WIZARD,
            entity_id=MODE_POSTBOOT,
            details={"policy": policy},
        )

    async def pending_reboot(self) -> int | None:
        raw = await self.store.get_meta(META_PENDING)
        return int(raw) if raw and raw.isdigit() else None

    # ------------------------------------------------------------- the report
    async def maybe_start(self) -> WizardRun | None:
        """The wizard's idle loop asks: the report of this boot, when it is due."""
        if self.wizard is None or not self.wizard.installed():
            return None
        current = await self.boot_id()
        if not current:
            return None
        reported = await self.store.get_meta(META_BOOT)
        if not reported:
            # The first pass on this host: nothing to compare with — this boot is known now.
            await self.store.set_meta(META_BOOT, current)
            return None
        if reported == current:
            return None
        up = await self.uptime()
        if up is None or up < self.min_uptime or await self.wizard.active() is not None:
            return None
        try:
            run = await self.wizard.start(None, MODE_POSTBOOT, origin="scheduled")
        except ServiceError as exc:
            logger.warning("The report after the boot not started: %s", exc)
            if getattr(exc, "key", "") == "wizard_launch_failed":
                # The launch failed: that is a failed scheduled run of its own, already
                # alerted to every superadmin. One attempt per boot — not one failed run and
                # one alert every idle pass until the next boot. (Busy: tried again.)
                await self.store.set_meta(META_BOOT, current)
                await self.store.set_meta(META_PENDING, "")
            return None
        await self.store.set_meta(META_BOOT, current)
        pending = await self.pending_reboot()
        if pending is not None:
            await self.store.set_meta(META_MANUAL, f"{run.id}:{pending}")
            await self.store.set_meta(META_PENDING, "")
        logger.info("The report after the boot: run #%d%s", run.id,
                    f" (after the safe reboot #{pending})" if pending is not None else "")
        return run

    async def _after_reboot(self, run: WizardRun) -> str | None:
        """A safe reboot is armed: its boot's report is always sent."""
        await self.store.set_meta(META_PENDING, str(run.id))
        return t("wizard_reboot_report_note")

    async def _manual_of(self, run: WizardRun) -> int | None:
        raw = await self.store.get_meta(META_MANUAL) or ""
        own, _, reboot = raw.partition(":")
        return int(reboot) if own == str(run.id) and reboot.isdigit() else None

    async def _after_postboot(self, run: WizardRun) -> str | None:
        """The line that says which boot this is."""
        reboot = await self._manual_of(run)
        if reboot is not None:
            return t("wizard_postboot_after_reboot", id=reboot)
        return t("wizard_postboot_after_boot")

    async def report_always(self, run: WizardRun) -> bool:
        """After a safe reboot: always; after any other boot: as the setting says."""
        if await self._manual_of(run) is not None:
            return True
        return await self.policy() == "always"

    # ------------------------------------------------------------- the timer's verdict
    async def tick(self) -> bool:
        """A safe reboot whose timer did not reboot: told once, and forgotten."""
        pending = await self.pending_reboot()
        if pending is None:
            return False
        state = await self.reboot_state()
        if state.get("run") != pending or state.get("state") not in ("aborted", "cancelled"):
            return False
        await self.store.set_meta(META_PENDING, "")
        if state.get("state") == "aborted" and self.notify is not None:
            try:
                await self.notify(t("wizard_reboot_aborted", id=pending, reason=h(say(state.get("reason") or "?"))), None)
            except Exception as exc:
                logger.warning("The aborted reboot #%d not told (%s)", pending, type(exc).__name__)
        return False
