"""A relay's network as its agent's check sees it (docs/relay.md «When the relay's network is broken»).

WHAT. Agent 13 runs THE network check (scripts/vpn-relay-netcheck) with every ``status`` and
hands its report as ``net``: ``ok``, ``dns`` (the relay resolves no names) or ``egress``
(it reaches too few independent networks — its hoster's network is down), with ``since``
(when the current failure began, the relay's clock) and the targets it could not reach.
The same check refuses an update or a rollback before any change.

THIS MODULE reads that report (:func:`net_status_of`), gives the relay's card its line
(:func:`net_card_line`) and tells the superadmins (``ADMIN_IDS``) — a listener of
RelayService's kept statuses (the health loop asks every ``RELAY_HEALTH_INTERVAL``):

* ONE alert when the check failed :data:`FAILS_TO_ALERT` statuses in a row — since when,
  what is unreachable, that updates are refused meanwhile, and the button that hides the
  relay from BASIC subscriptions (never done by itself: an admin decides);
* ONE alert when it passed :data:`OKS_TO_RECOVER` statuses in a row after that.

What was told lives in ``schema_meta`` (:data:`META_KEY`, keyed by the relay id and its
pairing), so a restart — every deploy is one — neither repeats an alert nor loses a
recovery. A status that says nothing usable (an agent before 13, a check that did not
answer) changes nothing.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Protocol

from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from i18n import t
from models.dto import Relay
from services.service_text import say
from services.relays import agent_uninstalled
from utils.formatting import h

logger = logging.getLogger(__name__)

META_KEY = "relay_net_alerts"
# Statuses in a row (RELAY_HEALTH_INTERVAL apart, 5 min by default): a failed check alerts
# after the third, a passing one tells the recovery after the second.
FAILS_TO_ALERT = 3
OKS_TO_RECOVER = 2
MAX_TRACKED = 64
FAILED = ("dns", "egress")
RESULTS = ("ok", *FAILED)
MAX_SHOWN_TARGETS = 8


class MetaStore(Protocol):
    async def get_meta(self, key: str) -> str | None: ...

    async def set_meta(self, key: str, value: str) -> None: ...


Sender = Callable[[str, InlineKeyboardMarkup | None], Awaitable[None]]


@dataclass(frozen=True)
class NetStatus:
    """The agent's ``net`` report, validated (it comes from another host)."""

    result: str  # ok | dns | egress | unknown
    name: str = ""
    dns_error: str = ""
    unreachable: tuple[str, ...] = ()
    total: int = 0
    since: int | None = None

    @property
    def failed(self) -> bool:
        return self.result in FAILED


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def net_status_of(status: Mapping[str, Any] | None) -> NetStatus | None:
    """The ``net`` of a status answer; None when there is none (an agent before 13)."""
    raw = (status or {}).get("net")
    if not isinstance(raw, Mapping):
        return None
    result = raw.get("result")
    if result not in RESULTS:
        return NetStatus(result="unknown")
    tcp = raw.get("tcp")
    items = [item for item in tcp[:MAX_SHOWN_TARGETS] if isinstance(item, Mapping)] if isinstance(tcp, list) else []
    unreachable = tuple(str(item.get("target", ""))[:64] for item in items if item.get("ok") is not True)
    dns = raw.get("dns")
    error = dns.get("error") if isinstance(dns, Mapping) else ""
    return NetStatus(
        result=str(result),
        name=str(raw.get("name") or "")[:253],
        dns_error=str(error or "")[:160],
        unreachable=unreachable,
        total=len(items),
        since=_int(raw.get("since")),
    )


def since_text(since: int | None) -> str:
    """A relay's unix time as «2026-12-19 10:05 UTC»; «?» when unknown."""
    if since is None:
        return "?"
    try:
        return datetime.fromtimestamp(since, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    except (OverflowError, OSError, ValueError):
        return "?"


def net_card_line(status: Mapping[str, Any] | None) -> str | None:
    """The card's line on the relay's network (agent 13+; none from an older agent)."""
    net = net_status_of(status)
    if net is None:
        return None
    if net.result == "ok":
        return t("relay_net_card_ok")
    if net.result == "dns":
        return t("relay_net_card_dns", name=h(net.name or "github.com"), since=since_text(net.since))
    if net.result == "egress":
        return t("relay_net_card_egress", since=since_text(net.since), reached=net.total - len(net.unreachable),
                 total=net.total, unreachable=h(", ".join(net.unreachable) or "—"))
    return t("relay_net_card_unknown")


def render_alert(relay: Relay, net: NetStatus, since: int | None) -> str:
    common = {"label": h(relay.label), "name": h(relay.name), "since": since_text(since)}
    if net.result == "dns":
        return t("relay_net_alert_dns", host_name=h(net.name or "github.com"), error=h(say(net.dns_error or "—")), **common)
    return t("relay_net_alert_egress", reached=net.total - len(net.unreachable), total=net.total,
             unreachable=h(", ".join(net.unreachable) or "—"), **common)


def render_recovered(relay: Relay, since: int | None) -> str:
    return t("relay_net_alert_recovered", label=h(relay.label), name=h(relay.name), since=since_text(since))


def alert_keyboard(relay: Relay) -> InlineKeyboardMarkup:
    """«🙈 Скрыть из базовых подписок» (while it is shown there) and the relay's card."""
    rows: list[list[InlineKeyboardButton]] = []
    if relay.basic_visible:
        rows.append([InlineKeyboardButton(text=t("btn_relay_net_hide_basic"),
                                          callback_data=f"admin:relay:{relay.id}:basic:off")])
    rows.append([InlineKeyboardButton(text=t("btn_relay_harden_to_card"), callback_data=f"admin:relay:{relay.id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def card_keyboard(relay: Relay) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=t("btn_relay_harden_to_card"), callback_data=f"admin:relay:{relay.id}")],
    ])


class RelayNetMonitor:
    """One alert per breakage of a relay's network, one per recovery (module docstring)."""

    def __init__(
        self,
        *,
        store: MetaStore,
        admin_ids: AbstractSet[int],
        bot: Bot | None = None,
        send: Sender | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._store = store
        self._admin_ids = admin_ids
        self.bot = bot
        self._send_override = send
        self._clock = clock
        self._lock = asyncio.Lock()

    async def _send(self, text: str, markup: InlineKeyboardMarkup | None) -> None:
        if self._send_override is not None:
            await self._send_override(text, markup)
            return
        if self.bot is None:
            return
        for admin_id in self._admin_ids:
            try:
                await self.bot.send_message(admin_id, text, reply_markup=markup)
            except Exception:
                logger.warning("Failed to send the relay network alert to admin %d", admin_id, exc_info=True)

    async def _load(self) -> dict[str, dict[str, Any]]:
        raw = await self._store.get_meta(META_KEY)
        try:
            data = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            return {}
        if not isinstance(data, dict):
            return {}
        return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, dict)}

    async def _save(self, data: dict[str, dict[str, Any]]) -> None:
        if len(data) > MAX_TRACKED:
            # Bounded: the told ones stay first (their recovery is owed), then the newest.
            ordered = sorted(data.items(), key=lambda kv: (not kv[1].get("alerted"), -int(kv[1].get("seen", 0))))
            data = dict(ordered[:MAX_TRACKED])
        await self._store.set_meta(META_KEY, json.dumps(data, sort_keys=True))

    async def relay_status(self, relay: Relay, payload: Mapping[str, Any]) -> None:
        """A kept status (a listener of services/relays.py)."""
        agent = relay.agent
        if agent is None or agent_uninstalled(agent):
            return
        net = net_status_of(payload)
        if net is None or net.result == "unknown":
            return
        if self.bot is None and self._send_override is None:
            return
        async with self._lock:
            await self._observe(relay, net, mark=agent.paired_at or "")

    async def _observe(self, relay: Relay, net: NetStatus, *, mark: str) -> None:
        data = await self._load()
        key = str(relay.id)
        now = int(self._clock())
        entry = data.get(key)
        if entry is None or entry.get("paired") != mark:
            entry = {"paired": mark, "fails": 0, "oks": 0, "alerted": False}
        before = dict(entry)
        entry["seen"] = now
        if net.failed:
            entry["fails"] = int(entry.get("fails", 0)) + 1
            entry["oks"] = 0
            if entry.get("since") is None:
                entry["since"] = net.since if net.since is not None else now
            if not entry.get("alerted") and entry["fails"] >= FAILS_TO_ALERT:
                await self._send(render_alert(relay, net, entry["since"]), alert_keyboard(relay))
                entry["alerted"] = True
                logger.warning("Relay %s: its network check fails (%s) since %s — told", relay.name, net.result,
                               since_text(entry["since"]))
        else:
            entry["oks"] = int(entry.get("oks", 0)) + 1
            entry["fails"] = 0
            if not entry.get("alerted"):
                if key in data:
                    del data[key]
                    await self._save(data)
                return
            if entry["oks"] >= OKS_TO_RECOVER:
                await self._send(render_recovered(relay, entry.get("since")), card_keyboard(relay))
                logger.info("Relay %s: its network check passes again — told", relay.name)
                del data[key]
                await self._save(data)
                return
        if {k: v for k, v in entry.items() if k != "seen"} != {k: v for k, v in before.items() if k != "seen"}:
            data[key] = entry
            await self._save(data)
