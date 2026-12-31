"""The slots of the relays' scheduled reboots, handed out by the bot itself (docs/relay.md «Scheduled reboot»).

A pairing gives the new relay its slot. The relays paired before that, and those whose slot was
taken out of ``.env``, all run at the default one: together. So on every pass of the health loop, and
once after the bot's start, the bot looks at the slots the agents report
(:func:`services.relay_reboot.plan_slots`) and sets those that are nobody's choice and those that
coincide. The admin's own slots are never moved: two of them on one time are told once, with the
button that gives every relay a slot of its own.

NOT NOW, looked at again on a later pass:

* another change is running, a drill, or the DNS names are at the spare server
  (:meth:`services.failover_start.FailoverStart.busy`);
* a reboot of main or of a relay, by the slots of today or by the new ones, is less than
  :data:`QUIET_BEFORE` away, or some of the day's are over and others are not: a relay must not be
  moved from a slot it has just run to one that is still to come;
* a relay did not take its slot less than :data:`RETRY_SECONDS` ago.

One message tells what became of the slots. A relay that did not answer is named in it and gets its
slot later; nothing is said while no time has changed. A message Telegram did not take is kept
(``schema_meta``, :data:`META_TOLD`) and sent on a later pass.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from i18n import t
from models.dto import Relay
from services.relay_reboot import SlotPlan, next_slot, reboot_clock
from services.relays import RebootPush, RelayService
from services.service_text import error_said, say
from services.tracked_ops import MetaStore
from utils.formatting import h

logger = logging.getLogger(__name__)

META_TOLD = "relay_reboot_slots_told"
# After the bot's start: the first pass of the health loop has new facts by then.
START_SECONDS = 120.0
RETRY_SECONDS = 1800.0
QUIET_BEFORE = timedelta(hours=1)
MAX_UNSENT = 4

# Raises when nobody received the message.
Notify = Callable[[str, InlineKeyboardMarkup | None], Awaitable[None]]


def push_line(push: RebootPush) -> str:
    """One relay's line, under «⚙️ Авто для всех relay» and in the bot's own message."""
    name, clock = h(f"{push.relay.label} · {push.relay.name}"), reboot_clock(push.minutes)
    if push.error is not None:
        return t("relay_reboot_auto_failed", name=name, error=h(say(error_said(push.error))))
    if push.unchanged:
        return t("relay_reboot_auto_unchanged", name=name, time=clock)
    applied = push.outcome is not None and push.outcome.applied
    return t("relay_reboot_auto_set" if applied else "relay_reboot_auto_set_pending", name=name, time=clock, minutes=push.minutes)


def handed_out_text(pushes: Sequence[RebootPush]) -> str:
    lines = [t("relay_reboot_auto_title", main=reboot_clock(0)), *map(push_line, pushes), "", t("relay_reboot_own_why")]
    if any(push.error is not None for push in pushes):
        lines.append(t("relay_reboot_own_later"))
    return "\n".join(lines)


def clash_text(clashes: Mapping[int, Sequence[int]], names: Mapping[int, str]) -> str:
    return "\n".join([t("relay_reboot_clash"), *(
        f"• {reboot_clock(offset)}: {h(', '.join(names.get(i, '?') for i in ids))}" for offset, ids in clashes.items()
    ), "", t("relay_reboot_clash_why")])


def auto_keyboard(relay_id: int) -> InlineKeyboardMarkup:
    """The relay's screen has the same button; any relay's will do, it is for all of them."""
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=t("btn_relay_reboot_auto"), callback_data=f"admin:relay:{relay_id}:ag:rbt:auto")]])


class RelayRebootSlots:
    def __init__(
        self,
        relays: RelayService,
        *,
        store: MetaStore,
        busy: Callable[[], Awaitable[object]],
        notify: Notify | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.relays = relays
        self.store = store
        # What is running and must not be met half-way: anything true.
        self.busy = busy
        self.notify = notify
        self._monotonic, self._sleep, self._now = monotonic, sleep, now
        self._retry_at = float("-inf")
        self._task: asyncio.Task[None] | None = None
        self._timer: asyncio.Task[None] | None = None

    # ── when ──────────────────────────────────────────────────────────────────

    def kick(self) -> None:
        """The bot has started: a look even where the health loop is off."""
        if self._timer is None or self._timer.done():
            self._timer = asyncio.create_task(self._wait(), name="relay-reboot-slots-timer")

    async def observe(self, relays: Sequence[Relay], last: Mapping[int, object]) -> None:
        """A pass of the health loop; it is not held up."""
        self._begin()

    async def _wait(self) -> None:
        await self._sleep(START_SECONDS)
        self._begin()

    def _begin(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="relay-reboot-slots")

    async def _run(self) -> None:
        try:
            await self.look()
        except Exception:
            logger.warning("Relay reboot slots: the look failed", exc_info=True)
            self._retry_at = self._monotonic() + RETRY_SECONDS

    async def shutdown(self) -> None:
        tasks = [task for task in (self._timer, self._task) if task is not None and not task.done()]
        self._timer = self._task = None
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    # ── what ──────────────────────────────────────────────────────────────────

    async def look(self) -> None:
        await self._flush()
        plan = await self.relays.reboot_plan()
        if not plan.clashes:
            await self._remember(clash="")
        if not (plan.moves or plan.clashes) or await self.busy():
            return
        if plan.clashes:
            await self._tell_clash(plan)
        if not plan.moves or self._monotonic() < self._retry_at or self._slot_is_near(plan):
            return
        pushes = await self.relays.give_reboot_slots(plan.moves)
        if any(push.error is not None for push in pushes):
            self._retry_at = self._monotonic() + RETRY_SECONDS
        logger.info("Relay reboot slots: %s", ", ".join(
            f"{push.relay.name}={push.minutes if push.error is None else 'failed'}" for push in pushes))
        if any(push.error is None and not push.unchanged for push in pushes):
            await self._say(handed_out_text(pushes), 0)

    def _slot_is_near(self, plan: SlotPlan) -> bool:
        now = self._now()
        ahead = [next_slot(offset, now) for offset in {0, *plan.offsets.values(), *plan.moves.values()}]
        # Every slot of a day is on one date (UTC): two dates, and the reboots of today are under way.
        return min(ahead) - now < QUIET_BEFORE or min(ahead).date() != max(ahead).date()

    async def _tell_clash(self, plan: SlotPlan) -> None:
        """Once per set of relays and times."""
        key = ";".join(f"{offset}:{','.join(map(str, ids))}" for offset, ids in plan.clashes.items())
        if (await self._load())[0] == key:
            return
        names = {relay.id: relay.name for relay in await self.relays.managed_relays()}
        await self._remember(clash=key)
        await self._say(clash_text(plan.clashes, names), next(iter(plan.clashes.values()))[0])

    # ── what is said, and what of it is remembered ────────────────────────────

    async def _say(self, text: str, button: int) -> None:
        """*button*: the relay whose «⚙️ Авто для всех relay» goes under it; 0: none."""
        await self._remember(unsent=[*(await self._load())[1], (text, button)])
        await self._flush()

    async def _flush(self) -> None:
        """What waits to be sent, the oldest first."""
        while waiting := (await self._load())[1]:
            text, button = waiting[0]
            if self.notify is None:
                return
            try:
                await self.notify(text, auto_keyboard(button) if button else None)
            except Exception as exc:
                logger.warning("Relay reboot slots: a message to the admins was not sent: %s: %s", type(exc).__name__, exc)
                return
            await self._remember(unsent=waiting[1:])

    async def _load(self) -> tuple[str, list[tuple[str, int]]]:
        """(the clash that was told, the messages that wait). Damaged: told twice at worst."""
        try:
            data = json.loads(await self.store.get_meta(META_TOLD) or "{}")
        except ValueError:
            data = {}
        clash, unsent = (data.get("clash"), data.get("unsent")) if isinstance(data, dict) else (None, None)
        waiting = [(m[0], m[1]) for m in unsent if isinstance(m, list) and [type(part) for part in m] == [str, int]] \
            if isinstance(unsent, list) else []
        return clash if isinstance(clash, str) else "", waiting[-MAX_UNSENT:]

    async def _remember(self, *, clash: str | None = None, unsent: Sequence[tuple[str, int]] | None = None) -> None:
        before = await self._load()
        after = (before[0] if clash is None else clash, before[1] if unsent is None else list(unsent)[-MAX_UNSENT:])
        if after != before:
            await self.store.set_meta(META_TOLD, json.dumps({"clash": after[0], "unsent": after[1]}))
