"""«🛡 Отказоустойчивость» switches itself on (docs/failover.md «It switches itself on»).

Nobody presses a button: as soon as there is something to switch on — by the very condition of the
admin's own «▶️ Включить» (:attr:`services.relay_failover.FailoverPlan.problem` is None) — the bot
does it through the same :meth:`~services.relay_failover.RelayFailoverService.enable`, as itself (a
None actor, a row in the audit). One half is ready: that half; the other one follows when the DNS
token, the origin or a relay appears.

WHAT STOPS IT. «⏹ Выключить» is the admin's decision and is kept as one (``FailoverSettings.off``):
nothing is switched on, asked or said until «▶️ Включить». A switch of the names, names that are at a
spare, a drill, a domain change, a task of the server or a relay that is being updated: it waits. So
it does while an external relay forwards somewhere else than to main: switching on would move that
relay's traffic, and switching on by itself moves nothing.

WHEN IT LOOKS. After every change (:meth:`FailoverStart.kick`: a relay, its place, the token, the
origin, the names, a finished run of the wizard) once things have been quiet for
:data:`SETTLE_SECONDS`, at startup, and on every pass of the health loop. After a failure — not
before :data:`~services.relay_failover.SYNC_BACKOFF_SECONDS`, and one reason is told once.

WHAT IT REMEMBERS (one JSON in ``schema_meta``, read tolerantly): ``owed`` — switching on has begun
and was not reported, so a bot restarted half-way goes on; ``told`` — the halves the admins know
about; ``why`` — the reasons already told; ``asked`` — the relays whose place was asked; ``unsent``
— messages nobody received yet.

THE SUBSCRIPTION'S SECOND ADDRESS is not switched on with the rest: whoever has root on the relay can
get at the subscriptions through it, so the message offers it with a button and says that first.

A relay without a place: the bot never guesses. It asks once, with two buttons and the country of
the relay's address as a hint.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Protocol

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from i18n import t
from models.dto import Relay, WizardRun
from models.failover_settings import FailoverSettings
from repositories.failover import META_DOMAIN_JOURNAL
from services.errors import ServiceError
from services.packages import TRACK_KIND
from services.relay_drill import OP_KIND
from services.relay_failover import SYNC_BACKOFF_SECONDS, FailoverPlan, RelayFailoverService, RelayOutcome
from services.relay_failover_monitor import section_keyboard
from services.relay_topology import live_address
from services.service_text import error_said, say
from services.tracked_ops import TrackedOp
from utils.formatting import code, h

logger = logging.getLogger(__name__)

META_START = "failover_start"
# A relay is added in steps (its row, its agent, its place): nothing begins between them.
SETTLE_SECONDS = 60.0
# Something else is running, or Telegram did not take a message: looked at again after this.
AGAIN_SECONDS = 300.0
MAX_ASKED = 64
MAX_WHY = 16
MAX_UNSENT = 4
# The watched operations that change a relay (services/tracked_ops.py): its deploy
# (bot/handlers/admin_relays.py DEPLOY_OP_KIND) and its OS packages.
RELAY_OPS = frozenset({"relay_deploy", TRACK_KIND})
MOVES_MAIN = frozenset({"domain", "ipchange"})

SETUP, ADD_RELAY = "admin:ft:setup", "admin:relay:add"
# «✅ Добавить резервный адрес»: behind the TOTP gate, and only ever switches it on.
BACKUP = ("btn_rf_backup_turn_on", "admin:ft:bk:ok")

# Raises when nobody received the message.
Notify = Callable[[str, InlineKeyboardMarkup | None], Awaitable[None]]


class Runs(Protocol):
    async def active(self) -> WizardRun | None: ...


class Ops(Protocol):
    async def all(self) -> Sequence[TrackedOp]: ...


class Drills(Protocol):
    @property
    def running(self) -> bool: ...


@dataclass(frozen=True, slots=True)
class Need:
    """What the failover waits for: «… когда {text}», and the button that leads there."""

    key: str
    params: Mapping[str, object] = field(default_factory=dict, hash=False)
    # (the text's key, the callback); its text gets the params too.
    button: tuple[str, str] | None = None

    @property
    def text(self) -> str:
        return t(self.key, **{name: h(str(value)) for name, value in self.params.items()})


# Why a relay in Russia is not ready (services/relay_failover.py _blocked) → what it waits for.
_BLOCKS = {
    "rf_block_no_agent": "ft_need_agent", "rf_block_old_agent": "ft_need_update", "rf_block_ssh_port": "ft_need_ssh_port",
}


def _card(relay: Relay) -> tuple[str, str]:
    return "btn_ft_relay", f"admin:relay:{relay.id}"


def moves(plan: FailoverPlan, main_ipv4: str | None) -> list[Relay]:
    """The external relays whose traffic switching on would move: they forward to main's own name
    from then on, and now they do not end on main."""
    return [
        p.relay for p in plan.external
        if p.block is None and p.target is not None and (live := live_address(p.relay)) is not None and live != main_ipv4
    ]


def backup_line(config: FailoverSettings, *, host: str | None, uncovered: str | None, cert_known: bool) -> str:
    """The subscription's second address: whether clients get it, and why not."""
    if not config.backup:
        return t("rf_line_backup_off")
    if host is not None:
        return t("rf_line_backup_on", host=code(host))
    if uncovered is not None:
        return t("rf_line_backup_uncovered" if cert_known else "rf_line_backup_unread", host=code(uncovered))
    return t("rf_line_backup_none")


def place_keyboard(relays: Sequence[Relay]) -> InlineKeyboardMarkup:
    """«🏠 в РФ» / «🌍 за рубежом» of every relay: the buttons of the section's own screen."""
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=t("btn_rf_internal", name=relay.name), callback_data=f"admin:ft:loc:{relay.id}:i"),
        InlineKeyboardButton(text=t("btn_rf_external", name=relay.name), callback_data=f"admin:ft:loc:{relay.id}:e"),
    ] for relay in relays])


@dataclass(frozen=True, slots=True)
class _State:
    owed: bool = False
    # (a relay in Russia chooses, the bot has names to move); None: nothing was ever told.
    told: tuple[bool, bool] | None = None
    why: tuple[str, ...] = ()
    asked: tuple[int, ...] = ()
    # (the text, whether the subscription's second address is offered under it)
    unsent: tuple[tuple[str, bool], ...] = ()

    @classmethod
    def parse(cls, raw: str | None) -> _State:
        """Tolerant, field by field: a damaged value costs a message told twice, nothing more."""
        try:
            data = json.loads(raw or "{}")
        except ValueError:
            data = {}
        if not isinstance(data, dict):
            data = {}

        def items(key: str, kind: type, limit: int) -> tuple[Any, ...]:
            value = data.get(key)
            return tuple(v for v in value if type(v) is kind)[-limit:] if isinstance(value, list) else ()

        told = items("told", bool, 2)
        unsent = tuple((m[0], m[1]) for m in items("unsent", list, MAX_UNSENT) if [type(part) for part in m] == [str, bool])
        return cls(owed=data.get("owed") is True, told=(told[0], told[1]) if len(told) == 2 else None,
                   why=items("why", str, MAX_WHY), asked=items("asked", int, MAX_ASKED), unsent=unsent)

    def dump(self) -> str:
        return json.dumps({
            "owed": self.owed, "told": None if self.told is None else list(self.told), "why": list(self.why[-MAX_WHY:]),
            "asked": list(self.asked[-MAX_ASKED:]), "unsent": [list(message) for message in self.unsent[-MAX_UNSENT:]],
        }, sort_keys=True)


class FailoverStart:
    def __init__(
        self,
        failover: RelayFailoverService,
        *,
        notify: Notify | None = None,
        ask: Notify | None = None,
        runs: Runs | None = None,
        ops: Ops | None = None,
        drills: Drills | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.failover = failover
        self.fallback = failover.fallback
        # Both raise when no admin received the message. *ask*: a card that waits for an answer.
        self.notify, self.ask = notify, ask
        self.runs, self.ops, self.drills = runs, ops, drills
        # Work of the bot over several servers or steps (services/fleet.py, services/relay_setup.py): it
        # goes on between them too, and a relay it adds gets its place at the end of its step.
        self.held: list[Callable[[], Awaitable[bool]]] = []
        self._monotonic = monotonic
        self._sleep = sleep
        self._retry_at = float("-inf")
        self._timer: asyncio.Task[None] | None = None
        self._task: asyncio.Task[None] | None = None
        # A change came while a look was running: it is looked at again.
        self._again = False

    # ── when ──────────────────────────────────────────────────────────────────

    def kick(self) -> None:
        """Something changed: a look once it has been quiet for :data:`SETTLE_SECONDS`."""
        self._later(SETTLE_SECONDS)

    async def changed(self) -> None:
        """:meth:`kick` as a listener of the relay catalog (services/relays.py)."""
        self.kick()

    async def wizard_finished(self, run: WizardRun) -> None:
        """:meth:`kick` as a finish listener of the wizard: what was waited for may be over."""
        self.kick()

    async def observe(self, relays: Sequence[Relay], last: Mapping[int, object]) -> None:
        """A pass of the health loop; it is not held up."""
        self._begin()

    def _later(self, delay: float) -> None:
        if self._timer is not None and not self._timer.done():
            self._timer.cancel()
        self._timer = asyncio.create_task(self._wait(delay), name="failover-start-timer")

    async def _wait(self, delay: float) -> None:
        await self._sleep(delay)
        self._begin()

    def _begin(self) -> None:
        if self._task is not None and not self._task.done():
            self._again = True
            return
        self._again = False
        self._task = asyncio.create_task(self._run(), name="failover-start")

    async def _run(self) -> None:
        try:
            await self.look()
        except Exception:
            logger.warning("Failover: looking whether it can be switched on failed", exc_info=True)
            self._back_off()
        if self._again:
            self._again = False
            self._later(SETTLE_SECONDS)

    def _back_off(self) -> None:
        self._retry_at = self._monotonic() + SYNC_BACKOFF_SECONDS
        self._later(SYNC_BACKOFF_SECONDS)

    async def shutdown(self) -> None:
        tasks = [task for task in (self._timer, self._task) if task is not None and not task.done()]
        self._timer = self._task = None
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    # ── what ──────────────────────────────────────────────────────────────────

    async def look(self) -> None:
        """One look: what is owed to the admins, then whatever can be switched on now."""
        config = await self.failover.decided()
        if config.off:
            await self._forget()
            return
        if await self._held():
            self._later(AGAIN_SECONDS)
            return
        sent, asked = await self._flush(), await self._ask()
        if not sent or not asked:
            self._later(AGAIN_SECONDS)
        if (rest := self._retry_at - self._monotonic()) > 0:
            self._later(rest)
            return
        plan, state = await self.failover.plan(None), await self._load()
        if plan.problem is not None:
            return
        ready = (any(p.block is None for p in plan.internal), plan.dns and bool(await self._names()))
        begun = config.enabled or config.dns
        whole = config.enabled and (config.dns or not plan.dns)
        if whole and not state.owed:
            if state.told is None:
                # On since before this bot, or by the admin's own button: nothing is news.
                await self._edit(told=ready)
                return
            if not any(now and not then for now, then in zip(ready, state.told, strict=True)):
                return
        if await self._busy() is not None:
            self._later(AGAIN_SECONDS)
            return
        if not begun and (away := moves(plan, await self.fallback.main_ipv4())):
            # The screen says it as well (:meth:`needs`).
            await self._refused([Need("ft_need_elsewhere", _away(away[0]))])
            return
        await self._switch_on(plan)

    async def _switch_on(self, plan: FailoverPlan) -> None:
        """The same path as «▶️ Включить», also for a half that is on and works only now. A relay that
        failed is no reason to stop: the wish is written, and it is tried again."""
        await self._edit(owed=True)
        try:
            outcomes = await self.failover.enable(None)
        except ServiceError as exc:
            self._back_off()
            await self._tell_once([str(exc.key or "error")], t("ft_auto_error", error=h(say(error_said(exc)))))
            return
        config = self.failover.config
        if config.off:
            await self._forget()  # «⏹ Выключить» came in between: it is the last word
            return
        failed = [o for o in outcomes if not o.ok]
        on = (any(o.internal and o.ok for o in outcomes), config.dns and plan.dns and bool(await self._names()))
        before = await self._load()
        gained = before.told is None or any(now and not then for now, then in zip(on, before.told, strict=True))
        why = [f"{o.relay}:{o.error.key if o.error is not None else ''}" for o in failed]
        news = gained or any(reason not in before.why for reason in why)
        if failed:
            self._back_off()
        # Offered once, with the first relay in Russia that works.
        known = before.told is not None and before.told[0]
        offer = on[0] and not known and plan.adds_backup is not None
        told = on if before.told is None else (on[0] or before.told[0], on[1] or before.told[1])
        await self._edit(owed=False, told=told, why=_added(before.why, why) if failed else (),
                         unsent=(*before.unsent, (await self._report(plan, on, outcomes, offer=offer), offer)) if news else before.unsent)
        if not await self._flush():
            self._later(AGAIN_SECONDS)

    async def _refused(self, needs: Sequence[Need]) -> None:
        """It cannot begin, and only the admin can change that."""
        await self._tell_once([f"{n.key}:{n.params.get('name', '')}" for n in needs],
                              "\n".join([t("ft_auto_refused"), "", t("ft_when"), *(f"• {n.text}" for n in needs)]))

    async def _tell_once(self, why: Sequence[str], text: str) -> None:
        """*text*, unless every reason in *why* was already told."""
        state = await self._load()
        if all(reason in state.why for reason in why):
            return
        await self._edit(why=_added(state.why, why), unsent=(*state.unsent, (text, False)))
        if not await self._flush():
            self._later(AGAIN_SECONDS)

    async def _held(self) -> bool:
        for held in self.held:
            if await held():
                return True
        return False

    async def _busy(self) -> str | None:
        """What is running now and must not be met half-way: a text's key, or None."""
        repo = self.fallback.repo
        if self.fallback.busy or await repo.switching():
            return "ft_busy_switch"
        if (await self.fallback.view()).mode_on:
            return "ft_busy_away"
        kinds = {op.kind for op in await self.ops.all()} if self.ops is not None else set()
        if (self.drills is not None and self.drills.running) or OP_KIND in kinds:
            return "ft_busy_drill"
        run = await self.runs.active() if self.runs is not None else None
        if await repo.get_setting(META_DOMAIN_JOURNAL) or (run is not None and run.mode in MOVES_MAIN):
            return "ft_busy_domain"
        if run is not None and run.state != "planned":
            return "ft_busy_task"
        if await self._held():
            return "ft_busy_task"
        if kinds & RELAY_OPS or self.failover.relays.working or self.failover.syncing or self.failover.moving_proxies:
            return "ft_busy_relay"
        return None

    # ── what is missing ───────────────────────────────────────────────────────

    async def needs(self) -> tuple[Need, ...]:
        """What the failover, or the half of it that is off, still waits for. Empty: nothing —
        the next look switches it on. Reads the database only."""
        plan = await self.failover.plan(None)
        if plan.problem is not None and (placeless := await self._placeless()):
            # Its place may be all that is missing; the screen has the two buttons.
            return tuple(Need("ft_need_place", {"name": r.name}) for r in placeless)
        config = self.failover.config
        begun = config.enabled or config.dns
        # Ready to begin with what there is: only then does the other half matter.
        if (begun or plan.problem is not None) and (missing := await self._missing(plan)):
            return tuple(missing)
        if not begun and (away := moves(plan, await self.fallback.main_ipv4())):
            return (Need("ft_need_elsewhere", _away(away[0]), _card(away[0])),)
        busy = await self._busy()
        return (Need(busy),) if busy is not None else ()

    async def _missing(self, plan: FailoverPlan) -> list[Need]:
        """With nothing on yet — only what it takes to begin."""
        if not plan.external:
            return [Need("ft_need_external", button=("btn_relay_add", ADD_RELAY))]
        found = [
            Need(_BLOCKS[p.block.key], p.block.params, _card(p.relay))
            for p in plan.internal if p.block is not None and p.block.key in _BLOCKS
        ]
        if not plan.internal and not plan.dns:
            return [Need("ft_need_internal", button=("btn_fb_setup", SETUP))]
        if plan.problem is not None:
            return found
        if not plan.internal:
            found.append(Need("ft_need_russia", button=("btn_relay_add", ADD_RELAY)))
        if not self.fallback.token_file.exists():
            found.append(Need("ft_need_token", button=("btn_fb_setup", SETUP)))
        if await self.fallback.origin() is None:
            found.append(Need("ft_need_origin", button=("btn_fb_setup", SETUP)))
        if plan.dns and not await self._names():
            found.append(Need("ft_need_names", button=("btn_fb_setup", SETUP)))
        return found

    async def _names(self) -> int:
        return len(await self.fallback.repo.list_names())

    async def _placeless(self) -> list[Relay]:
        return [r for r in await self.failover.relays_repo.list_all() if r.enabled and r.location is None]

    # ── what is said ──────────────────────────────────────────────────────────

    async def _report(self, plan: FailoverPlan, on: tuple[bool, bool], outcomes: Sequence[RelayOutcome], *, offer: bool) -> str:
        """One message: what is on, what is not and why, the subscription's second address."""
        needs = [Need("ft_need_place", {"name": r.name}) for r in await self._placeless()]
        # A relay that is not ready is among the outcomes, with the reason.
        needs += [n for n in await self._missing(plan) if n.key not in _BLOCKS.values()]
        # As the screen says it (bot/resilience.py state_key): without a relay in Russia the names are all of it.
        whole = on[1] and (on[0] or not plan.internal)
        lines = [t("ft_auto_on" if whole else "ft_auto_half" if any(on) else "ft_auto_none"), t("ft_auto_still")]
        if any(on):
            lines.append("")
        spares = " → ".join(h(p.relay.name) for p in plan.external)
        if on[0]:
            lines.append(t("ft_auto_relays", names=h(", ".join(o.relay for o in outcomes if o.internal and o.ok)), spares=spares))
        if on[1]:
            lines.append(t("ft_auto_dns", count=await self._names(), spares=spares))
        if failed := [o for o in outcomes if not o.ok]:
            lines += ["", t("rf_done_partly"), *(
                f"❌ {code(o.relay)}: {h(say(error_said(o.error))) if o.error is not None else '?'}" for o in failed)]
        if needs:
            lines += ["", t("ft_when_rest"), *(f"• {n.text}" for n in needs)]
        return "\n".join([*lines, *await self._backup(plan, offer=offer)])

    async def _backup(self, plan: FailoverPlan, *, offer: bool) -> list[str]:
        """The second address of the subscription: on, offered with its risk, or why there is none."""
        config = self.failover.config
        if self.failover.settings.subscription_public_port <= 0:
            return []
        if offer:
            assert plan.adds_backup is not None
            waits = [t("rf_backup_after_reissue", host=code(plan.uncovered))] if plan.uncovered else []
            return ["", t("ft_auto_backup_offer", host=code(plan.adds_backup)), *waits, t("rf_backup_risk")]
        if not config.backup and plan.adds_backup is None:
            return ["", t("ft_auto_backup_none")]
        relays = await self.failover.relays_repo.list_all()
        return ["", backup_line(config, host=self.failover.backup_host, uncovered=self.failover.backup_uncovered(relays),
                                cert_known=self.failover.coverage.names is not None)]

    async def _ask(self) -> bool:
        """«Где стоит relay?» — once per relay. False: nobody received it."""
        state, placeless = await self._load(), await self._placeless()
        waiting = {r.id for r in placeless}
        kept = tuple(i for i in state.asked if i in waiting)
        new = [r for r in placeless if r.id not in kept][:MAX_ASKED]
        sent = True
        if new:
            text = "\n".join([t("ft_ask_place"), "", *(
                t("rf_unknown_relay", label=h(r.label), name=code(r.name), country=h(self.failover.country_of(r) or "?"))
                for r in new), "", t("rf_unknown_ask")])
            sent = await self._send(self.ask, text, place_keyboard(new))
        await self._edit(asked=(*kept, *(r.id for r in new)) if sent else kept)
        return sent

    async def _flush(self) -> bool:
        """What waits to be sent, the oldest first. False: Telegram took none of the rest."""
        while waiting := (await self._load()).unsent:
            text, offer = waiting[0]
            if not await self._send(self.notify, text, section_keyboard(*([BACKUP] if offer else []))):
                return False
            await self._edit(unsent=waiting[1:])
        return True

    async def _send(self, to: Notify | None, text: str, markup: InlineKeyboardMarkup) -> bool:
        if to is None:
            return False
        try:
            await to(text, markup)
        except Exception as exc:
            logger.warning("Failover: a message to the admins was not sent: %s: %s", type(exc).__name__, exc)
            return False
        return True

    # ── the memory ────────────────────────────────────────────────────────────

    async def _load(self) -> _State:
        return _State.parse(await self.fallback.repo.get_setting(META_START))

    async def _forget(self) -> None:
        """The admin switched it off: nothing is owed, and a later «on» is theirs."""
        await self._edit(owed=False, told=None, why=(), unsent=())

    async def _edit(self, **changes: Any) -> None:
        """Only :meth:`look` writes it, one at a time."""
        before = await self._load()
        after = replace(before, **changes)
        if after != before:
            await self.fallback.repo.set_setting(META_START, after.dump())


def _away(relay: Relay) -> dict[str, object]:
    return {"name": relay.name, "ip": live_address(relay) or "—"}


def _added(why: Sequence[str], new: Sequence[str]) -> tuple[str, ...]:
    return (*why, *(reason for reason in dict.fromkeys(new) if reason not in why))[-MAX_WHY:]


__all__ = ["FailoverStart", "Need", "backup_line", "moves", "place_keyboard"]
