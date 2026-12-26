"""The bot moves the DNS names itself: to a spare relay, to the next one, back to main
(docs/failover.md «The DNS names»). A pass listener of the health loop
(services/relay_health.py): every pass, :meth:`FallbackAutoSwitch.observe`.

TO A SPARE. When the TSPU cuts main at the border, every relay in Russia looks the same: its
own ``vpn-relay-apply check`` says main does not answer (exit 13/14), or main reaches neither
its traffic port nor its agent, or its report says it left main and still finds it dead. When
that holds for EVERY one of them :data:`PASSES` passes in a row and at least
:data:`MIN_SECONDS`, while main itself sees a spare relay alive, the names go to that spare.

TO THE NEXT SPARE. The spare in use does not answer main, cannot reach main, or no relay in
Russia gets through to it: :data:`DEAD_PASSES` passes in a row and :data:`DEAD_SECONDS`, and
the pause of the settings since the last switch. With no other spare alive the names stay
where they are, and an admin hears it.

BACK TO MAIN. Only the relays in Russia can tell, so they are asked on every pass (agent 17+):
TLS and 32 KB of data from main by its origin name. One «no» starts the wait anew; one that
does not answer, or none that can be asked, is not a «yes» and nothing is counted; the wait
is ``back`` of the settings (0: by hand only) without a gap. The relays' own 30-second probes
count as well: a main that blinks between two passes is not stable. ONE exception to the long
wait: no spare is alive at all — then main, once it answers from Russia for
:data:`DEAD_SECONDS`, is the only way in.

PAUSES. Between main and a spare, in both directions: an hour or the settings' pause,
whichever is longer, counted from the last switch by anybody and kept over a restart.

A SWITCH CUT SHORT (the bot restarted, Cloudflare down) is finished here, every
:data:`RETRY_SECONDS`.

WHAT THE ADMINS GET. One message per event. A switch never waits for Telegram: a message that
reached nobody is kept and sent on a later pass. With the failover switched off by the admin the
bot only suggests; one that is not on yet the bot switches on itself (services/failover_start.py).
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from typing import Any

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from i18n import t
from models.dto import Relay
from models.failover_settings import FailoverView
from services.errors import ServiceError
from services.fallback import FAILOVER, NORMAL, FallbackService, SwitchReport
from services.relay import spare_order
from services.relay_failover import failover_report, failover_state, main_dead_for, target_of, upstream_id
from services.relay_health import ProbeResult
from services.relays import AGENT_PIN, agent_older_than, agent_uninstalled
from services.service_text import error_said, say
from utils.display_time import moment
from utils.formatting import h

logger = logging.getLogger(__name__)

PASSES = 3
MIN_SECONDS = 600.0
COOLDOWN_SECONDS = 3600
DEAD_PASSES = 2
DEAD_SECONDS = 240
# A relay's report about the others is worth something for this long.
REPORT_SECONDS = 900
# The checks of main from Russia count as one run while they are no further apart.
GAP_SECONDS = 900
RETRY_SECONDS = 600.0
# `vpn-relay-apply check`: the upstream (main) does not answer on TCP / TLS.
UPSTREAM_CODES = frozenset({13, 14})
# schema_meta, one JSON: {"ok_since", "ok_at": main as seen from Russia, "told": {event: why},
# "unsent": [{"text", "offer"}]}.
META_AUTO = "failover_auto"
MAX_UNSENT = 8

Notify = Callable[[str, InlineKeyboardMarkup | None], Awaitable[None]]


def relay_cut(probe: ProbeResult | None) -> bool:
    """This relay and the main server do not reach each other in this pass: its
    own check says the upstream does not answer, or the main server reaches neither
    its traffic nor its agent."""
    if probe is None:
        return False
    agent = probe.agent
    # Exit 13/14 is judged "ok" for the health verdict (services.relay_health:
    # AGENT_CHECK_OK_CODES — the hairpin probe decides the relay's level), so the
    # code alone says the relay cannot reach the upstream, whatever ``ok`` reads.
    if agent is not None and agent.rc in UPSTREAM_CODES:
        return True
    return not probe.tcp and agent is not None and not agent.ok and bool(agent.error_key)


def relay_serves(relay: Relay, relays: Sequence[Relay], probe: ProbeResult | None, *, now: float) -> bool | None:
    """Whether *relay* can be the spare server now: alive for main in its last pass, reaches
    main — and is not dead for every relay in Russia that looked at it lately. None: not
    probed yet."""
    if probe is None:
        return None
    if not probe.tcp or (probe.agent is not None and probe.agent.rc in UPSTREAM_CODES):
        return False
    seen: list[bool] = []
    for other in relays:
        state = failover_state(failover_report(other)) if other.internal else None
        if state is None or state.at is None or now - state.at > REPORT_SECONDS:
            continue
        alive = state.alive(upstream_id(relay, relays))
        if alive is not None:
            seen.append(alive)
    return not seen or any(seen)


def offer_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=t("btn_fb_auto_enable"), callback_data="admin:ft:go")
    ]])


def span(seconds: int) -> str:
    if seconds >= 3600:
        return t("rf_hours", n=seconds // 3600)
    return t("rf_minutes", n=seconds // 60)


class FallbackAutoSwitch:
    def __init__(
        self,
        fallback: FallbackService,
        *,
        notify: Notify | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
        gap_seconds: float = GAP_SECONDS,
    ) -> None:
        self.fallback = fallback
        # Raises when nobody received the message (it is kept and sent later).
        self.notify = notify
        self._clock = clock
        self._wall = wall
        self._gap = gap_seconds
        # Main cut off from Russia: passes in a row and since when.
        self._streak = 0
        self._since: float | None = None
        # The spare in use looks dead: which, passes in a row, since when.
        self._dead: tuple[int | None, int, float] | None = None
        # No spare is alive: the short wait for main (module docstring).
        self._stranded = False
        self._retry_at: dict[str, float] = {}
        self._resume_at = float("-inf")
        self._edits = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None

    async def observe(self, relays: Sequence[Relay], last: Mapping[int, ProbeResult]) -> None:
        """One health pass; *relays*: the enabled ones."""
        await self._deliver()
        if self.fallback.busy:
            return  # an admin is switching right now
        if await self.fallback.repo.switching():
            await self._finish()
        view = await self.fallback.view()
        if view.mode_on:
            self._streak, self._since = 0, None
            await self._at_spare(view, relays, last)
        else:
            self._dead, self._stranded = None, False
            await self._at_main(view, relays, last)

    async def shutdown(self) -> None:
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    # ── the names are at main ─────────────────────────────────────────────────

    async def _at_main(self, view: FailoverView, relays: Sequence[Relay], last: Mapping[int, ProbeResult]) -> None:
        now = self._clock()
        # An external relay stands abroad: it reaches main whatever Russia does, so it says
        # nothing about the cut.
        edges = [r for r in relays if r.enabled and not r.external and r.agent is not None and not agent_uninstalled(r.agent)]
        serving = [r for r in spare_order(relays, view) if self._serves(r, relays, last)]
        # An internal relay that already moved to a backup passes its own check (it asks the
        # upstream in use) — its report still says main is dead.
        cut = bool(edges) and all(relay_cut(last.get(r.id)) or main_dead_for(r) for r in edges)
        if not cut or not serving:
            self._streak, self._since = 0, None
            await self._forget("cut")
            return
        self._streak += 1
        if self._since is None:
            self._since = now
        if self._streak < PASSES or now - self._since < MIN_SECONDS or not self._rested(view, await self._switched_at(), COOLDOWN_SECONDS):
            return
        if not await self.fallback.configured():
            return
        names, minutes = h(", ".join(r.name for r in edges)), int((now - self._since) // 60)
        if not view.settings.dns:
            if view.settings.off:
                await self._tell_once("cut", "off", t("fb_auto_suggest", relays=names, passes=self._streak, minutes=minutes,
                                                      spare=h(serving[0].name)), offer=True)
            return
        report = await self._switch("cut", FAILOVER, view, avoid=self._not_serving(relays, view, serving))
        if report is None or report.spare is None:
            return
        await self._edit(lambda state: _drop(state, "ok_since", "ok_at"))
        back = view.settings.back
        text = t("fb_auto_switched", spare=h(report.spare.name), relays=names, passes=self._streak, minutes=minutes)
        await self._tell("\n".join([
            text, t("fb_auto_back_after", time=span(back)) if back else t("fb_auto_back_by_hand"), *self._partial(report)]))

    # ── the names are at a spare ──────────────────────────────────────────────

    async def _at_spare(self, view: FailoverView, relays: Sequence[Relay], last: Mapping[int, ProbeResult]) -> None:
        now = self._clock()
        acting = next((r for r in relays if r.id == view.acting), None)
        if acting is not None and acting in spare_order(relays, view) and self._serves(acting, relays, last):
            self._dead, self._stranded = None, False
            if await self._forget("spare") == "alone":
                await self._tell(t("fb_auto_spare_back", spare=h(acting.name)))
        else:
            passes, since = (self._dead[1], self._dead[2]) if self._dead is not None and self._dead[0] == view.acting else (0, now)
            self._dead = (view.acting, passes + 1, since)
            if passes + 1 >= DEAD_PASSES and now - since >= DEAD_SECONDS:
                await self._spare_died(view, relays, last)
        if view.settings.dns:
            self._ask_russia(relays)

    async def _spare_died(self, view: FailoverView, relays: Sequence[Relay], last: Mapping[int, ProbeResult]) -> None:
        old = await self.fallback.acting()
        name = h(old.name if old is not None else "?")
        serving = [r for r in spare_order(relays, view) if r.id != view.acting and self._serves(r, relays, last)]
        self._stranded = not serving
        if not serving:
            # Nobody hears it when main itself is offline: then it is no news either, and it is
            # judged again when the network is back.
            await self._tell_once("spare", "alone", t("fb_auto_no_spare", spare=name), keep=False)
        elif not view.settings.dns:
            await self._tell_once("spare", "off", t("fb_auto_spare_dead", spare=name, next=h(serving[0].name)), offer=True)
        elif self._rested(view, await self._switched_at(), 0):
            report = await self._switch("spare", FAILOVER, view, avoid=self._not_serving(relays, view, serving))
            if report is not None and report.spare is not None:
                self._dead = None
                await self._tell("\n".join([t("fb_auto_next_spare", old=name, spare=h(report.spare.name)), *self._partial(report)]))

    def _serves(self, relay: Relay, relays: Sequence[Relay], last: Mapping[int, ProbeResult]) -> bool:
        return relay_serves(relay, relays, last.get(relay.id), now=self._wall()) is True

    @staticmethod
    def _not_serving(relays: Sequence[Relay], view: FailoverView, serving: Sequence[Relay]) -> set[int]:
        return {r.id for r in spare_order(relays, view)} - {r.id for r in serving}

    # ── back to main ──────────────────────────────────────────────────────────

    def _ask_russia(self, relays: Sequence[Relay]) -> None:
        """In the background: a relay may take a minute to answer, and the pass decides on the
        spare meanwhile. One at a time."""
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._return(list(relays)), name="failover-return")

    async def _return(self, relays: Sequence[Relay]) -> None:
        try:
            seen = await self._main_from_russia(relays)
            now = int(self._wall())
            if seen is None:
                return  # nobody could tell: neither for nor against
            if seen < 0:
                await self._edit(lambda state: _drop(state, "ok_since", "ok_at"))
                return
            state = await self._load()
            since, at = state.get("ok_since"), state.get("ok_at")
            if type(since) is not int or type(at) is not int or not 0 <= now - at <= self._gap:
                since = now
            await self._edit(lambda state: state.update(ok_since=since, ok_at=now))
            stable = now - max(since, min(seen, now))
            view = await self.fallback.view()
            if not view.mode_on or not view.settings.dns or self.fallback.busy:
                return
            switched, back = await self._switched_at(), view.settings.back
            alone = self._stranded
            if alone:
                ready = stable >= DEAD_SECONDS and self._rested(view, switched, 0)
            else:
                ready = back > 0 and stable >= back and self._rested(view, switched, COOLDOWN_SECONDS)
            if not ready:
                return
            report = await self._switch("return", NORMAL, view)
            if report is not None:
                key = "fb_auto_returned_alone" if alone else "fb_auto_returned"
                await self._tell("\n".join([t(key, time=span(stable)), *self._partial(report)]))
        except Exception:
            logger.warning("Failover: the check of main from Russia failed", exc_info=True)

    async def _main_from_russia(self, relays: Sequence[Relay]) -> int | None:
        """Main by its origin name, as every relay in Russia sees it now: -1 — one of them does
        not get through (or the name is not main's); None — not every one could tell, or there
        is nobody to ask; else since when their own probes find it good (0: not known)."""
        origin, main = await self.fallback.origin(), await self.fallback.main_ipv4()
        asked = [r for r in relays if r.enabled and r.internal and r.agent is not None and not agent_uninstalled(r.agent)]
        if origin is None or main is None or not asked:
            return None
        settings = self.fallback.settings
        target = f"{origin}:{settings.xray_public_port}/{settings.xray_sni}"
        since, unknown = 0, False
        for relay in asked:
            assert relay.agent is not None
            if agent_older_than(relay.agent, AGENT_PIN):
                unknown = True
                continue
            try:
                found = await self.fallback.relays.probe_from(relay.id, [target], deep=True) or {}
            except ServiceError as exc:
                logger.info("Failover: relay %s could not be asked about main: %s", relay.name, exc)
                found = {}
            rows = found.get("targets")
            row = rows.get(target) if isinstance(rows, Mapping) else None
            if not isinstance(row, Mapping) or found.get("net") != "ok":
                unknown = True  # no answer, or the relay's own network is down
            elif row.get("ok") is not True or row.get("ip") != main:
                return -1
            else:
                state = failover_state(failover_report(relay))
                if state is not None and target_of(relay) == origin and state.main_ok_since is not None:
                    since = max(since, state.main_ok_since)
        return None if unknown else since

    # ── switching ─────────────────────────────────────────────────────────────

    async def _switched_at(self) -> int | None:
        at = moment(await self.fallback.repo.mode_changed_at())
        return int(at.timestamp()) if at is not None else None

    def _rested(self, view: FailoverView, switched_at: int | None, least: int) -> bool:
        """The pause since the last switch, by anybody, is over (a clock that moved back does
        not make it endless)."""
        if switched_at is None:
            return True
        passed = self._wall() - switched_at
        return passed < 0 or passed >= max(least, view.settings.interval)

    async def _switch(
        self, event: str, target: str, view: FailoverView, *, avoid: Collection[int] = (),
    ) -> SwitchReport | None:
        """The switch on what *view* said; None — not made. Why goes to the admins once per
        event and reason; the next try is in :data:`RETRY_SECONDS`."""
        if self._clock() < self._retry_at.get(event, float("-inf")):
            return None
        try:
            report = await self.fallback._switch(target, None, avoid=avoid, expect=(view.mode_on, view.acting))
        except ServiceError as exc:
            if exc.key == "fb_err_state_changed":
                return None  # somebody was faster
            self._retry_at[event] = self._clock() + RETRY_SECONDS
            await self._tell_once(f"{event}_failed", str(exc.key or "error"), t("fb_auto_failed", error=h(say(error_said(exc)))), offer=False)
            return None
        if not report.started:
            self._retry_at[event] = self._clock() + RETRY_SECONDS
            reasons = ",".join(sorted(item.key for item in report.preflight.failures)) if report.preflight is not None else ""
            await self._tell_once(f"{event}_failed", reasons, t("fb_auto_blocked"), offer=False)
            return None
        self._retry_at.clear()
        self._resume_at = self._clock() + RETRY_SECONDS
        self._streak, self._since = 0, None
        await self._edit(lambda state: _drop(state, "told"))
        return report

    async def _finish(self) -> None:
        if self._clock() < self._resume_at:
            return
        self._resume_at = self._clock() + RETRY_SECONDS
        try:
            report = await self.fallback.resume()
        except ServiceError as exc:
            await self._tell_once("resume", str(exc.key or "error"), t("fb_auto_resume_failed", error=h(say(error_said(exc)))), offer=False)
            return
        if report is None:
            return
        if not report.complete:
            await self._tell_once("resume", "names", t("fb_auto_resume_failed", error=h(", ".join(report.failed_names))), offer=False)
            return
        await self._forget("resume")
        where = h(report.spare.name) if report.spare is not None else "main"
        await self._tell(t("fb_auto_resumed", where=where))

    @staticmethod
    def _partial(report: SwitchReport) -> list[str]:
        return [] if report.complete else [t("fb_auto_partial", names=h(", ".join(report.failed_names)))]

    # ── the memory and the messages ───────────────────────────────────────────

    async def _load(self) -> dict[str, Any]:
        try:
            state = json.loads(await self.fallback.repo.get_setting(META_AUTO) or "{}")
        except ValueError:
            return {}
        return state if isinstance(state, dict) else {}

    async def _edit(self, change: Callable[[dict[str, Any]], object]) -> None:
        async with self._edits:
            state = await self._load()
            before = json.dumps(state, sort_keys=True)
            change(state)
            after = json.dumps(state, sort_keys=True)
            if after != before:
                await self.fallback.repo.set_setting(META_AUTO, after)

    async def _forget(self, event: str) -> str | None:
        """The event is over: the next one is news again. What was told about it."""
        told = _told(await self._load())
        if event not in told and f"{event}_failed" not in told:
            return None
        await self._edit(lambda state: state.update(told={k: v for k, v in _told(state).items() if k not in (event, f"{event}_failed")}))
        return told.get(event)

    async def _tell_once(self, event: str, why: str, text: str, *, offer: bool = True, keep: bool = True) -> None:
        """*text* once per event and reason. *keep* False: not told when nobody received it."""
        if _told(await self._load()).get(event) == why:
            return
        if await self._tell(text, offer=offer, keep=keep):
            await self._edit(lambda state: state.update(told={**_told(state), event: why}))

    async def _tell(self, text: str, *, offer: bool = False, keep: bool = True) -> bool:
        """Sent, or kept for a later pass. False: neither."""
        if await self._send(text, offer):
            return True
        if keep:
            await self._edit(lambda state: state.update(unsent=[*_unsent(state), {"text": text, "offer": offer}][-MAX_UNSENT:]))
        return keep

    async def _send(self, text: str, offer: bool) -> bool:
        if self.notify is None:
            return False
        try:
            await self.notify(text, offer_keyboard() if offer else None)
        except Exception as exc:
            logger.warning("Failover: a message to the admins was not sent: %s: %s", type(exc).__name__, exc)
            return False
        return True

    async def _deliver(self) -> None:
        """What nobody received before, oldest first."""
        for row in _unsent(await self._load()):
            if not await self._send(str(row.get("text") or ""), row.get("offer") is True):
                return
            await self._edit(lambda state: state.update(unsent=_unsent(state)[1:]))


def _drop(state: dict[str, Any], *keys: str) -> None:
    for key in keys:
        state.pop(key, None)


def _told(state: Mapping[str, Any]) -> dict[str, str]:
    told = state.get("told")
    return {str(k): str(v) for k, v in told.items()} if isinstance(told, dict) else {}


def _unsent(state: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows = state.get("unsent")
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
