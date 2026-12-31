"""What the internal relays did and whether Russia still gets in — told to the superadmins
(docs/failover.md «In the bot», «Subscriptions for Russia»).

Two monitors, both in the form of the relay-network alert (services/relay_net.py): ONE
message per event, ONE when it is over, and what was told lives in ``schema_meta``, so a
restart neither repeats an alert nor loses a recovery. Told = at least one admin received it:
what nobody did is told again on a later pass.

:class:`RelayFailoverMonitor`

* a relay switched its upstream by itself (or returned to main by itself); it finds no live
  upstream; it could not switch — from its report, a listener of the kept statuses. «No live
  upstream» is told only when it lasts: :data:`CONFIRM_SECONDS` under the eyes of THIS process and
  in :data:`CONFIRM_REPORTS` different reports. A bot that starts together with main reads what
  the relay saw while main was down, and that is over within the next pass of the relay. Until it
  is told, and until a told trouble is over, the relay is asked every :data:`WATCH_SECONDS` in the
  background, not once a health pass;
* an internal relay is DEAD: neither its agent (directly, then through an external relay) nor its
  traffic port answered :data:`DEAD_PASSES` passes in a row, and no other internal relay
  reaches it — from Russia it may be fine while main's own way to it is cut. Then its names
  move to another internal relay that forwards traffic; with none there is nothing to move to,
  and the message says so. Back by a button only. With every switch of the section off the bot does
  none of this: the relay is the health loop's alone, as before the roles.

:class:`RuChecks` — every :data:`CHECK_SECONDS`, FROM an internal relay (its agent's
``probe``), never from main: both update URLs of the subscription, and at least two
independent ways to the keys — two different first hops — for every subscription, by the
keys it HAS: a relay added to a template is a way only once «применить» issued its keys.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field, replace
from typing import Any

from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from config.settings import Settings
from i18n import t
from models.dto import Relay
from repositories.key_templates import KeyTemplateRepository
from services.service_text import say
from services.errors import ServiceError
from services.relay import RelaySnapshot, relay_available, relay_ipv4
from services.relay_failover import MAIN, FailoverState, RelayFailoverService, failover_report, failover_state, forwarded
from services.relay_health import AdminsUnreachable, ProbeResult, deliver_to_admins, stage_text, tls_probe
from services.relay_net import MetaStore, since_text
from services.relay_pairing import valid_dns_name
from services.template_text import template_title
from services.relays import AGENT_FAILOVER, RelayService, agent_older_than
from utils.formatting import h

logger = logging.getLogger(__name__)

META_ALERTS = "relay_failover_alerts"
META_RU = "relay_ru_checks"
# What the relay's own status says is wrong with its way (scripts/vpn-relay-failover).
TROUBLES = ("dead", "switch_failed")
MAX_TRACKED = 64
# The texts about one dead relay's names that wait for an admin to be reachable.
MAX_UNTOLD = 4
# Health passes in a row (RELAY_HEALTH_INTERVAL apart, 5 min by default) an internal relay
# answers nothing before it counts as dead; passes in a row it answers before it is back.
DEAD_PASSES = 5
BACK_PASSES = 2
# «Neither main nor a spare server answers»: how long it lasts, as this process sees it, and in how
# many reports of different passes of the relay, before it is told.
CONFIRM_SECONDS = 120.0
CONFIRM_REPORTS = 2
# How often a relay in trouble is asked for its report, whatever RELAY_HEALTH_INTERVAL is, and how
# many of them at once: the main server has one CPU. Relays past MAX_TRACKED wait for the health pass.
WATCH_SECONDS = 60.0
WATCH_AT_ONCE = 2
# The names of a dead relay that Cloudflare did not take: asked again after this, twice as
# long each time, up to the limit — for as long as the relay is dead.
RETRY_SECONDS = 300
RETRY_MAX_SECONDS = 3600
# A switch older than this, seen for the first time, is history, not news.
FRESH_SECONDS = 86400
# The checks from Russia: how often, and how many in a row before a word is said. Between
# «всё в порядке» and an alert (and back) they run on every pass.
CHECK_SECONDS = 1800
FAILS_TO_ALERT = 3
OKS_TO_RECOVER = 2
MAX_TARGETS = 8

Sender = Callable[[str, InlineKeyboardMarkup | None], Awaitable[None]]
# (host, port, SNI) → a verified TLS handshake went through (services/relay_health.tls_probe).
Probe = Callable[[str, int, str], Awaitable[bool]]


def _row(key: str, data: str) -> list[InlineKeyboardButton]:
    return [InlineKeyboardButton(text=t(key), callback_data=data)]


def section_keyboard(*first: tuple[str, str]) -> InlineKeyboardMarkup:
    """*first* ((i18n key, callback) buttons), then «🛡 Отказоустойчивость»."""
    return InlineKeyboardMarkup(inline_keyboard=[*(_row(key, data) for key, data in first), _row("btn_ft_open", "admin:ft")])


def upstream_text(name: str) -> str:
    return t("rf_upstream_main") if name == MAIN else h(name)


def upstreams_text(state: FailoverState) -> str:
    """«main — обрыв передачи · he2 — отвечает»."""
    return " · ".join(
        f"{upstream_text(name)} — "
        + (t("rf_probe_ok") if ok else t("rf_probe_none") if ok is None else stage_text(stage))
        for name, ok, stage in state.upstreams
    ) or "—"


def dead_text(relay: Relay, state: FailoverState, subscription_port: int) -> str:
    """No upstream lives. The external relays forward to main, so all of them dead is most likely
    main itself; and since a probe asks the VPN port before any other (scripts/vpn-relay-failover),
    «the subscription's port is closed» everywhere means that the VPN port answered everywhere."""
    common = {"label": h(relay.label), "name": h(relay.name), "upstreams": upstreams_text(state)}
    stages = {stage if ok is False else "" for _, ok, stage in state.upstreams}
    if subscription_port and stages == {f"port:{subscription_port}"}:
        text = t("rf_alert_dead_subscription", port=subscription_port, **common)
    else:
        text = t("rf_alert_dead", **common)
    return text + "\n\n" + t("rf_alert_dead_main") if len(state.upstreams) > 1 and "" not in stages else text


@dataclass(slots=True)
class _Dead:
    """A «no live upstream» this process watches and has not told yet."""

    since: float  # monotonic
    at: int | None = None  # the relay's pass the last report was made in
    reports: int = 0

    def seen(self, at: int | None) -> None:
        if at is not None and at != self.at:
            self.at, self.reports = at, self.reports + 1

    def confirmed(self, now: float) -> bool:
        return self.reports >= CONFIRM_REPORTS and now - self.since >= CONFIRM_SECONDS


class _Alerts:
    """The delivery and the memory both monitors share."""

    def __init__(self, *, store: MetaStore, admin_ids: AbstractSet[int], bot: Bot | None, send: Sender | None,
                 clock: Callable[[], float]) -> None:
        self._store = store
        self._admin_ids = admin_ids
        self.bot = bot
        self._send_override = send
        self._clock = clock
        self._lock = asyncio.Lock()

    @property
    def _can_tell(self) -> bool:
        return self.bot is not None or self._send_override is not None

    async def _send(self, text: str, markup: InlineKeyboardMarkup | None) -> None:
        """AdminsUnreachable when no admin received it: whoever calls remembers a thing as told
        only after this returned."""
        if self._send_override is not None:
            await self._send_override(text, markup)
        elif self.bot is not None:
            await deliver_to_admins(self.bot, self._admin_ids, text, markup)

    async def _load(self, key: str) -> dict[str, Any]:
        raw = await self._store.get_meta(key)
        try:
            data = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            return {}
        return data if isinstance(data, dict) else {}


class RelayFailoverMonitor(_Alerts):
    def __init__(
        self,
        *,
        failover: RelayFailoverService,
        relays: RelayService,
        store: MetaStore,
        admin_ids: AbstractSet[int],
        settings: Settings,
        bot: Bot | None = None,
        send: Sender | None = None,
        clock: Callable[[], float] = time.time,
        probe: Probe = tls_probe,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        super().__init__(store=store, admin_ids=admin_ids, bot=bot, send=send, clock=clock)
        self.failover = failover
        self.relays = relays
        self.settings = settings
        self._probe = probe
        self._monotonic = monotonic
        self._sleep = sleep
        # By relay id; both only of relays in trouble, MAX_TRACKED at most. Not stored: a restart begins anew.
        self._dead: dict[int, _Dead] = {}
        self._watches: dict[int, asyncio.Task[None]] = {}
        self._asking = asyncio.Semaphore(WATCH_AT_ONCE)
        self._closed = False

    async def shutdown(self) -> None:
        self._closed = True
        tasks = list(self._watches.values())
        self._watches.clear()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _entries(self) -> dict[str, dict[str, Any]]:
        return {k: v for k, v in (await self._load(META_ALERTS)).items() if isinstance(v, dict)}

    async def _save(self, data: dict[str, dict[str, Any]]) -> None:
        if len(data) > MAX_TRACKED:
            # The ones a recovery is owed for stay, then the newest relays.
            data = dict(sorted(data.items(), key=lambda kv: (not kv[1].get("down"), -int(kv[0]) if kv[0].isdigit() else 0))[:MAX_TRACKED])
        await self._store.set_meta(META_ALERTS, json.dumps(data, sort_keys=True))

    # ── what the relay reports ────────────────────────────────────────────────

    async def relay_status(self, relay: Relay, payload: Mapping[str, Any]) -> None:
        """A kept status (a listener of services/relays.py)."""
        raw = payload.get("failover")
        waiting = await self._report(relay, raw if isinstance(raw, Mapping) else None)
        if not waiting or self._closed or relay.id in self._watches or len(self._watches) >= MAX_TRACKED:
            return
        # Its own context: not the language of the admin whose button asked for this status.
        self._watches[relay.id] = asyncio.create_task(
            self._watch(relay.id), name=f"relay-trouble-{relay.id}", context=contextvars.Context())

    async def _watch(self, relay_id: int) -> None:
        """Asks a relay in trouble again and again, until there is nothing to wait for. The one
        task of this relay; asks without the lock and hears no listener, so a health pass goes on
        beside it."""
        silent = False
        try:
            while True:
                await self._sleep(WATCH_SECONDS)
                try:
                    relay = await self.failover.relays_repo.get_by_id(relay_id)
                    if relay is None or not relay.enabled:
                        return
                    async with self._asking:
                        report = await self.relays.failover_now(relay)
                    if report is not None and not await self._report(relay, report):
                        return
                    silent = False
                except ServiceError as exc:
                    if not silent:
                        logger.info("Relay %s in trouble does not answer: %s — asked on", relay_id, exc)
                    silent = True
                except Exception:
                    logger.warning("Relay %s in trouble: a look at it failed", relay_id, exc_info=True)
        finally:
            # In one step with the last look: a status that comes next starts a new watch.
            if self._watches.get(relay_id) is asyncio.current_task():
                del self._watches[relay_id]

    async def _report(self, relay: Relay, report: Mapping[str, Any] | None) -> bool:
        """One ``failover`` report, judged and told. True: something is to be waited for — a trouble
        that is not confirmed yet, or the end of a told one."""
        state = failover_state(report)
        if state is None or not relay.internal or not self._can_tell:
            self._dead.pop(relay.id, None)
            return False
        async with self._lock:
            data = await self._entries()
            entry = dict(data.get(str(relay.id)) or {})
            before = dict(entry)
            self._look(relay, state, entry)
            try:
                await self._judge_switch(relay, state, entry)
                await self._judge_trouble(relay, state, entry)
            except AdminsUnreachable as exc:
                logger.warning("Relay %s: %s — told again with its next status", relay.name, exc)
            if entry != before:
                data[str(relay.id)] = entry
                await self._save(data)
            return bool(entry.get("trouble")) or state.status in TROUBLES

    def _look(self, relay: Relay, state: FailoverState, entry: Mapping[str, Any]) -> None:
        """What this process saw of a trouble that is not told yet."""
        if state.status == "dead":
            if entry.get("trouble") != "dead" and (relay.id in self._dead or len(self._dead) < MAX_TRACKED):
                # No place now: one is free as soon as another relay's trouble is told or over.
                self._dead.setdefault(relay.id, _Dead(self._monotonic())).seen(state.at)
        elif (dead := self._dead.pop(relay.id, None)) is not None and state.status not in TROUBLES:
            logger.info("Relay %s found no live upstream for %d s, now «%s» — not told", relay.name,
                        self._monotonic() - dead.since, state.status)

    async def _judge_switch(self, relay: Relay, state: FailoverState, entry: dict[str, Any]) -> None:
        if state.switched_at is None or state.switched_at == entry.get("switch"):
            return
        fresh = "switch" in entry or self._clock() - state.switched_at < FRESH_SECONDS
        if not state.switched_auto or not fresh:
            entry["switch"] = state.switched_at
            return  # the admin's own button, or old news
        common = {"label": h(relay.label), "name": h(relay.name), "since": since_text(state.switched_at),
                  "to": upstream_text(state.switched_to), "from": upstream_text(state.switched_from)}
        if state.switched_to == MAIN:
            await self._send(t("rf_alert_returned", **common), section_keyboard())
        else:
            text = t("rf_alert_switched", why=stage_text(state.switched_stage), **common)
            if not state.conntrack:
                text += "\n\n" + t("rf_no_conntrack")
            await self._send(text, section_keyboard(("btn_rf_return", f"admin:ft:ret:{relay.id}")))
        entry["switch"] = state.switched_at
        logger.warning("Relay %s: upstream %s -> %s by itself (%s) — told", relay.name, state.switched_from,
                       state.switched_to, state.switched_reason)

    async def _judge_trouble(self, relay: Relay, state: FailoverState, entry: dict[str, Any]) -> None:
        trouble = state.status if state.status in TROUBLES else ""
        told = str(entry.get("trouble") or "")
        common = {"label": h(relay.label), "name": h(relay.name)}
        if told and not trouble and state.status == "ok":
            if state.at is not None and state.at != entry.get("ok_at"):  # not the same pass read twice
                entry["oks"], entry["ok_at"] = min(int(entry.get("oks") or 0) + 1, BACK_PASSES), state.at
            if int(entry.get("oks") or 0) >= BACK_PASSES:
                await self._send(t("rf_alert_trouble_over", current=upstream_text(state.current), **common), section_keyboard())
                for key in ("trouble", "oks", "ok_at"):
                    entry.pop(key, None)
            return
        if told and entry.get("oks"):
            entry["oks"] = 0
        if not trouble or trouble == told:
            return
        if trouble == "dead":
            dead = self._dead.get(relay.id)
            if dead is None or not dead.confirmed(self._monotonic()):
                return
            text = dead_text(relay, state, self.settings.subscription_public_port)
        else:
            text = t("rf_alert_switch_failed", upstreams=upstreams_text(state), error=h(say(state.error or "—")), **common)
        await self._send(text, section_keyboard())
        self._dead.pop(relay.id, None)
        entry["trouble"], entry["oks"] = trouble, 0
        logger.warning("Relay %s: %s — told", relay.name, trouble)

    # ── an internal relay that died ───────────────────────────────────────────

    async def observe(self, relays: Sequence[Relay], last: Mapping[int, ProbeResult]) -> None:
        """One health pass (a pass listener of the supervisor); *relays*: the enabled ones."""
        await self.failover.cert_renewed()
        await self.failover.keep_names()
        if not self._can_tell:
            return
        internal = [r for r in relays if r.internal]
        for relay_id in self._dead.keys() - {r.id for r in internal}:
            del self._dead[relay_id]
        async with self._lock:
            data = await self._entries()
            known = json.dumps(data, sort_keys=True)
            for gone in [k for k in data if k not in {str(r.id) for r in internal}]:
                del data[gone]  # deleted, switched off, or external now
            away = {n.home_relay_id for n in await self.failover.relays_repo.list_names() if n.kind == "host" and n.moved}
            probes = {r.id: await self._own_probe(r, last.get(r.id), away) for r in internal}
            answers = {r.id: answered(r, probes[r.id]) for r in internal}
            for relay in internal:
                if answers[relay.id] is None:
                    continue
                entry = data.setdefault(str(relay.id), {})
                others = [r for r in internal if r.id != relay.id and answers[r.id]]
                try:
                    if answers[relay.id]:
                        await self._untold(entry)
                        await self._alive(relay, entry)
                    else:
                        if self.failover.config.any_on:
                            await self._silent(relay, entry, others, serving(relay, others, probes))
                        await self._untold(entry)
                except AdminsUnreachable as exc:
                    logger.warning("Relay %s: %s — told again on the next pass", relay.name, exc)
            data = {k: v for k, v in data.items() if v}
            if json.dumps(data, sort_keys=True) != known:
                await self._save(data)

    async def _own_probe(self, relay: Relay, probe: ProbeResult | None, away: AbstractSet[int | None]) -> ProbeResult | None:
        """The relay's result of the pass, about itself. The pass connects to the relay's own name: while that points at
        another relay (*away*), the traffic port that answered is the other one's — this one's
        is asked by its address, and with no address known its agent alone decides."""
        if probe is not None and relay.id in away:
            address = relay_ipv4(relay)
            tcp = address is not None and await self._probe(address, self.settings.xray_public_port, self.settings.xray_sni)
            probe = replace(probe, tcp=tcp)
        return probe

    async def _untold(self, entry: dict[str, Any]) -> None:
        """What was done with a dead relay's names, oldest first. The names have moved, so it
        cannot be worked out anew later: each text is kept until an admin receives it."""
        texts = entry.get("untold")
        while isinstance(texts, list) and texts:
            await self._send(str(texts[0]), section_keyboard())
            del texts[0]
        entry.pop("untold", None)

    async def _alive(self, relay: Relay, entry: dict[str, Any]) -> None:
        entry.pop("gone", None)
        if not entry.get("down"):
            return
        entry["back"] = min(int(entry.get("back") or 0) + 1, BACK_PASSES)
        if entry["back"] < BACK_PASSES:
            return
        names = [n.name for n in await self.failover.relays_repo.list_names() if n.home_relay_id == relay.id and n.moved]
        text = t("rf_alert_relay_back", label=h(relay.label), name=h(relay.name))
        if names:
            text += "\n\n" + t("rf_names_still_away", names=h(", ".join(names)))
        await self._send(text, section_keyboard(*((("btn_rf_names_home", f"admin:ft:home:{relay.id}"),) if names else ())))
        for key in ("down", "back", "moved_to", "tries", "retry_at"):
            entry.pop(key, None)

    async def _silent(self, relay: Relay, entry: dict[str, Any], others: Sequence[Relay], targets: Sequence[Relay]) -> None:
        """*others*: the internal relays that answer; *targets*: those of them that forward."""
        entry.pop("back", None)
        entry["gone"] = min(int(entry.get("gone") or 0) + 1, DEAD_PASSES)
        if entry["gone"] < DEAD_PASSES or (
                entry.get("down") and (entry.get("moved_to") or not targets or self._waits(entry))):
            return
        if not entry.get("down") and others:
            seen = await self._seen_from(others, relay)
            if seen is not False:
                # Another relay in Russia reaches it (or could not say): it is main's own way
                # to the relay that is cut. Asked again on the next pass.
                entry["gone"] = DEAD_PASSES - 1
                return
        common = {"label": h(relay.label), "name": h(relay.name)}
        first = not entry.get("down")
        if not targets:
            await self._send(t("rf_alert_relay_dead_single", **common), section_keyboard())
            entry["down"] = True
            return
        entry["down"] = True
        target = targets[0]
        tries = int(entry.get("tries") or 0)
        moved, failed = await self.failover.move_names(relay, target, again=tries > 0)
        if failed:
            entry["tries"] = tries + 1
            entry["retry_at"] = int(self._clock()) + min(RETRY_SECONDS << min(tries, 8), RETRY_MAX_SECONDS)
        else:
            entry["moved_to"] = target.name
            entry.pop("tries", None)
            entry.pop("retry_at", None)
        if tries and not moved:
            logger.info("Relay %s is dead, its names still not moved: %s", relay.name, ", ".join(n for n, _ in failed) or "none left")
            return
        head = "rf_alert_relay_dead" if first else "rf_alert_names_moved_retry" if tries else "rf_alert_names_moved_late"
        lines = [t(head, target=h(target.name), **common), ""]
        if moved:
            lines.append(t("rf_names_moved", target=h(target.name), names=h(", ".join(moved))))
        lines += [t("rf_name_failed", name=h(name), error=h(say(error))) for name, error in failed]
        if failed:
            lines.append(t("rf_names_retry"))
        if not moved and not failed:
            lines.append(t("rf_names_none"))
        entry["untold"] = [*(entry.get("untold") or []), "\n".join(lines)][-MAX_UNTOLD:]

    def _waits(self, entry: Mapping[str, Any]) -> bool:
        """The next try to move the names left behind is not due yet (a clock set back: due)."""
        at = entry.get("retry_at")
        return isinstance(at, int) and 0 < at - self._clock() <= RETRY_MAX_SECONDS

    async def _seen_from(self, others: Sequence[Relay], relay: Relay) -> bool | None:
        """Whether another internal relay reaches this one's traffic port: one that does is
        enough, so a «no» is asked of the next one too. None: nobody could say."""
        refused = False
        target = f"{relay_ipv4(relay) or relay.host.lower()}:{self.settings.xray_public_port}/{self.settings.xray_sni}"
        for other in others:
            if other.agent is None or agent_older_than(other.agent, AGENT_FAILOVER):
                continue
            try:
                found = await self.relays.probe_from(other.id, [target])
            except ServiceError as exc:
                logger.info("Relay %s could not probe %s: %s", other.name, relay.name, exc)
                continue
            row = ((found or {}).get("targets") or {}).get(target)
            if isinstance(row, Mapping) and (found or {}).get("net") == "ok":
                if row.get("ok") is True:
                    return True
                refused = True
        if refused:
            return False
        # No internal relay with a recent agent to ask: main's own view decides.
        return False if all(o.agent is None or agent_older_than(o.agent, AGENT_FAILOVER) for o in others) else None


def answered(relay: Relay, probe: ProbeResult | None) -> bool | None:
    """Whether the relay answered main in this pass — its traffic port, or its agent
    (directly or through an external relay). None: not known (not probed yet, an agent call running)."""
    if probe is None:
        return None
    if probe.tcp:
        return True
    if probe.agent is None:
        return None if relay.agent is not None else False
    return probe.agent.error_key is None


def serving(dead: Relay, relays: Iterable[Relay], probes: Mapping[int, ProbeResult | None]) -> list[Relay]:
    """Those the names of *dead* may go to: the traffic port answered main, or — main's own way
    to it may be cut — the relay's agent found its forward working. An agent that merely answers
    says nothing about the traffic. The best first: with the most of the ports *dead* forwarded
    (its names lead to the subscription and the proxies too), then the one whose traffic passes."""
    def ports(relay: Relay) -> set[tuple[str, int]]:
        tcp, udp = forwarded(relay) if relay.agent is not None else ({443}, {443})
        return {("tcp", p) for p in tcp} | {("udp", p) for p in udp}

    wanted = ports(dead)
    found = [(probe, r) for r in relays if (probe := probes.get(r.id)) is not None
             and (probe.tcp or (probe.agent is not None and probe.agent.ok))]
    return [r for _, r in sorted(found, key=lambda pair: (len(wanted - ports(pair[1])), not pair[0].traffic_ok))]


# ── the checks from Russia ────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class Check:
    """One address as an internal relay sees it."""

    key: str  # url_main | url_backup | direct | relay:<name>
    host: str
    ok: bool
    stage: str = ""
    # What it resolved to there: two names on one address are one way in.
    ip: str = ""


@dataclass(frozen=True, slots=True)
class Problem:
    key: str  # its identity: the same one is told once
    text_key: str
    params: dict[str, object] = field(default_factory=dict, hash=False, compare=False)
    stage: str = ""

    def text(self) -> str:
        return t(self.text_key, why=stage_text(self.stage), **self.params)


@dataclass(frozen=True, slots=True)
class RuReport:
    by: str
    checks: tuple[Check, ...]
    problems: tuple[Problem, ...]
    # One internal relay: the client's own hop to it is not covered (docs/failover.md).
    limited: bool = False
    # When it was made (unix seconds): what it saw is evidence for a while only.
    at: float = 0.0

    @property
    def cert_refused(self) -> bool:
        """An address of the subscription was refused, or is not given, for its certificate."""
        return any(problem.stage == "cert" for problem in self.problems)


def check_title(check: Check) -> str:
    if check.key.startswith("relay:"):
        return t("rf_ru_check_relay", name=h(check.key[6:]))
    return t(f"rf_ru_check_{check.key}")


def report_text(report: RuReport) -> str:
    lines = [t("rf_ru_title", by=h(report.by)), ""]
    lines += [f"{'✅' if c.ok else '❌'} {check_title(c)}: {h(c.host)}" + ("" if c.ok else f" — {stage_text(c.stage)}")
              for c in report.checks]
    lines += ["", *(["⚠️ " + p.text() for p in report.problems] or [t("rf_ru_all_ok")])]
    if not any(c.key == "url_backup" for c in report.checks) and not any(p.key in ("no_backup", "backup_cert") for p in report.problems):
        lines += ["", t("rf_ru_backup_off")]
    if report.limited:
        lines += ["", t("rf_ru_limited")]
    return "\n".join(lines)


class RuChecks(_Alerts):
    """The subscription as Russia sees it (module docstring)."""

    def __init__(
        self,
        *,
        failover: RelayFailoverService,
        relays: RelayService,
        templates: KeyTemplateRepository,
        store: MetaStore,
        admin_ids: AbstractSet[int],
        settings: Settings,
        subscription_host: str,
        bot: Bot | None = None,
        send: Sender | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        super().__init__(store=store, admin_ids=admin_ids, bot=bot, send=send, clock=clock)
        self.failover = failover
        self.relays = relays
        self.templates = templates
        self.settings = settings
        self.subscription_host = subscription_host.lower()
        self.last: RuReport | None = None
        self._task: asyncio.Task[None] | None = None

    async def observe(self, relays: Sequence[Relay], last: Mapping[int, ProbeResult]) -> None:
        """A pass listener: starts the checks when they are due, in the background."""
        if not self.failover.config.enabled or not self._can_tell or (self._task is not None and not self._task.done()):
            return
        memory = await self._load(META_RU)
        at = memory.get("at")
        changing = 0 < int(memory.get("fails") or 0) < FAILS_TO_ALERT or bool(memory.get("told") and memory.get("oks"))
        if changing or not isinstance(at, int) or not 0 <= self._clock() - at < CHECK_SECONDS:
            self._task = asyncio.create_task(self._run(), name="relay-ru-checks")

    async def shutdown(self) -> None:
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _run(self) -> None:
        try:
            await self.run()
        except Exception:
            logger.warning("The checks from Russia failed", exc_info=True)

    async def run(self) -> RuReport | None:
        """One round now, judged and told. None: no internal relay could check."""
        async with self._lock:
            report = await self._check()
            memory = await self._load(META_RU)
            memory["at"] = int(self._clock())
            if report is not None:
                self.last = report
                try:
                    await self._judge(report, memory)
                except AdminsUnreachable as exc:
                    # Judged again on the next pass, not in half an hour.
                    memory["fails"] = min(int(memory.get("fails") or 0), FAILS_TO_ALERT - 1)
                    logger.warning("The checks from Russia: %s — told again on the next pass", exc)
            await self._store.set_meta(META_RU, json.dumps(memory, sort_keys=True))
            return report

    async def _judge(self, report: RuReport, memory: dict[str, Any]) -> None:
        told = {str(key) for key in memory.get("told") or []}
        problems = {p.key for p in report.problems}
        if problems:
            memory["fails"], memory["oks"] = min(int(memory.get("fails") or 0) + 1, FAILS_TO_ALERT), 0
            if memory["fails"] >= FAILS_TO_ALERT and problems - told and self._can_tell:
                await self._send("\n".join([t("rf_ru_alert"), "", *("• " + p.text() for p in report.problems), "",
                                            t("rf_ru_by", by=h(report.by))]), alert_keyboard(report))
                memory["told"] = sorted(problems)
            return
        memory["fails"] = 0
        if told:
            memory["oks"] = int(memory.get("oks") or 0) + 1
            if memory["oks"] >= OKS_TO_RECOVER and self._can_tell:
                await self._send(t("rf_ru_recovered", by=h(report.by)), section_keyboard())
                memory["told"], memory["oks"] = [], 0

    # ── one round ─────────────────────────────────────────────────────────────

    async def _check(self) -> RuReport | None:
        snapshot = self.relays.snapshot
        # From the database: the snapshot's rows carry the status of the last CHANGE of a relay,
        # not of its last answer.
        probers = [r for r in await self.relays.relays.list_all() if r.enabled and r.internal and r.agent is not None
                   and not agent_older_than(r.agent, AGENT_FAILOVER)]
        ways = await self.templates.issued_ways()
        targets = self._targets(snapshot, {relay for sets in ways.values() for relays in sets for relay in relays})
        at = {n.name: n.relay_id for n in await self.failover.relays_repo.list_names()}
        for prober in probers:
            # Its own ports: by its name, unless that points at another relay now, and by a dead
            # relay's name that points here.
            own = {k for k, (host, _) in targets.items() if (at[host] == prober.id if host in at else host == prober.host.lower())}
            seen = await self._probe(prober, {k: target for k, (_, target) in targets.items() if k not in own})
            if seen is None:
                continue
            limited = False
            for other in probers:
                if own and other.id != prober.id:
                    more = await self._probe(other, {k: targets[k][1] for k in own})
                    if more is not None:
                        seen.update(more)
                        own = set()
            if own:
                limited = True
                seen.update(await self._own(prober, own, targets))
            checks = tuple(
                Check(k, targets[k][0], ok=row.get("ok") is True, stage=str(row.get("stage") or ""), ip=str(row.get("ip") or ""))
                for k in targets if (row := seen.get(k)) is not None
            )
            return RuReport(prober.name, checks, tuple(await self._problems(checks, snapshot, ways)), limited, self._clock())
        return None

    def _targets(self, snapshot: RelaySnapshot, issued: AbstractSet[str | None] = frozenset()) -> dict[str, tuple[str, str]]:
        """check key → (host, the agent's target ``<host>:<port>/<sni>``). *issued*: the relays
        subscriptions have keys through — served also when no longer «в подписках»."""
        s, sni = self.settings, self.settings.xray_sni
        found: dict[str, tuple[str, str]] = {}
        # Switched off («🔗 All-in-One»), nobody answers there: no finding.
        port = s.subscription_public_port if s.subscription_enabled else 0
        if port > 0 and valid_dns_name(self.subscription_host):
            found["url_main"] = (self.subscription_host, f"{self.subscription_host}:{port}/{self.subscription_host}")
        backup = self.failover.backup_host
        if port > 0 and backup:
            found["url_backup"] = (backup, f"{backup}:{port}/{backup}")
        direct = (snapshot.direct_host or s.xray_public_host or "").strip().lower()
        if direct:
            found["direct"] = (direct, f"{direct}:{s.xray_public_port}/{sni}")
        for relay in snapshot.enabled:
            if not relay.in_subscriptions and relay.name not in issued:
                continue
            host = relay.host.lower()
            found[f"relay:{relay.name}"] = (host, f"{host}:{s.xray_public_port}/{sni}")
        return found

    async def _probe(self, relay: Relay, wanted: Mapping[str, str]) -> dict[str, Mapping[str, Any]] | None:
        """key → the relay's row. None: this relay cannot judge (no answer, its own network)."""
        out: dict[str, Mapping[str, Any]] = {}
        items = list(wanted.items())
        for start in range(0, len(items), MAX_TARGETS):
            part = items[start:start + MAX_TARGETS]
            try:
                found = await self.relays.probe_from(relay.id, [target for _, target in part])
            except ServiceError as exc:
                logger.info("Relay %s cannot check for Russia: %s", relay.name, exc)
                return None
            rows = (found or {}).get("targets")
            if not isinstance(rows, Mapping) or (found or {}).get("net") != "ok":
                return None
            out.update({key: row for key, target in part if isinstance(row := rows.get(target), Mapping)})
        return out

    async def _own(
        self, prober: Relay, own: Iterable[str], targets: Mapping[str, tuple[str, str]],
    ) -> dict[str, Mapping[str, Any]]:
        """What a relay cannot connect to is its own forwarded port: the way through it is
        judged by its current upstream — the traffic port by its failover's last probe, the
        subscription's by a probe of that upstream under the backup's name."""
        state = failover_state(failover_report(prober))
        upstream = (state.ip if state is not None else "") or await self.failover.fallback.main_ipv4() or ""
        alive = state is None or state.alive(state.current) is not False
        out: dict[str, Mapping[str, Any]] = {}
        for key in own:
            host = targets[key][0]
            if key in ("url_backup", "url_main") and upstream:
                port = self.settings.subscription_public_port
                row = (await self._probe(prober, {key: f"{upstream}:{port}/{host}"}) or {}).get(key)
                if row is not None:
                    out[key] = {**row, "ip": relay_ipv4(prober) or host}
            else:
                stage = "" if state is None else next((s for n, _, s in state.upstreams if n == state.current), "")
                out[key] = {"ok": alive, "stage": stage, "ip": relay_ipv4(prober) or host}
        return out

    async def _problems(
        self, checks: Sequence[Check], snapshot: RelaySnapshot, issued: Mapping[int, Mapping[frozenset[str | None], int]],
    ) -> list[Problem]:
        by_key = {check.key: check for check in checks}
        found = [
            Problem(key, f"rf_ru_problem_{key}", {"host": h(check.host)}, check.stage)
            for key in ("url_main", "url_backup") if (check := by_key.get(key)) is not None and not check.ok
        ]
        # Off by the admin's own button is a choice; no relay that could serve it is a problem.
        if self.failover.backup_host is None:
            wanted, uncovered = self.failover.config.backup, self.failover.backup_uncovered(snapshot.enabled)
            if wanted and uncovered is not None:
                known = self.failover.coverage.names is not None
                found.append(Problem("backup_cert", "rf_ru_problem_backup_cert" if known else "rf_ru_problem_backup_unread",
                                     {"host": h(uncovered)}, "cert"))
            elif wanted or self.failover.backup_candidate(snapshot.enabled) is None:
                found.append(Problem("no_backup", "rf_ru_problem_no_backup"))
        for template in await self.templates.list_all():
            short, fewest, empty = 0, 2, 0
            bad: dict[str, None] = {}  # an ordered set
            for relays, count in issued.get(template.id, {}).items():
                hops = first_hops(template.id, relays, snapshot)
                if not hops:
                    empty += count  # served nothing at all: every relay of its keys is off
                    continue
                seen = [by_key[hop] for hop in hops if hop in by_key]
                ways = {check.ip or check.host for check in seen if check.ok}
                if len(ways) >= 2 or not seen:
                    continue
                short, fewest = short + count, min(fewest, len(ways))
                bad |= dict.fromkeys(f"{check_title(check)} — {stage_text(check.stage)}" for check in seen if not check.ok)
            title = h(template_title(template))
            if empty:
                found.append(Problem(f"empty:{template.id}", "rf_ru_problem_no_path", {"template": title, "count": empty}))
            if not short:
                continue
            found.append(Problem(
                f"paths:{template.id}", "rf_ru_problem_paths" if bad else "rf_ru_problem_one_path",
                {"template": title, "count": short, "ways": fewest, "bad": "; ".join(bad)},
            ))
        return found


def first_hops(template_id: int | None, relays: Iterable[str | None], snapshot: RelaySnapshot) -> list[str]:
    """The check keys (``direct``, ``relay:<name>``) of the servers a subscription of
    *template_id* with keys through *relays* serves now, as
    services/key_bundles.served_children does: no relay that is switched off, no server whose
    policy leaves it out — unless that would leave nothing."""
    servable = sorted((r for r in relays if r is None or relay_available(snapshot, r)), key=snapshot.group_of)
    servable = (
        [r for r in servable if snapshot.policy(r).serves_any(template_id)]
        or [r for r in servable if not snapshot.policy(r).closed_for_subs] or servable
    )
    return ["direct" if relay is None else f"relay:{relay}" for relay in servable]


def alert_keyboard(report: RuReport) -> InlineKeyboardMarkup:
    """A name the certificate does not cover has its own button: the plan of a reissue."""
    return section_keyboard(*((("btn_rf_cert", "cert:wild"),) if report.cert_refused else ()), ("btn_rf_check", "admin:ft:chk"))
