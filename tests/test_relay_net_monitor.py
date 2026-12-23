"""The bot's side of a relay's network check (docs/relay.md «When the relay's network is broken»).

* **The report** (agent 13's ``net`` in ``status``) is validated — it comes from another
  host — and kept with the status (services/relays.py _slim).
* **The card** says ok / dns / egress / unknown (none from an older agent).
* **The alerts** (services/relay_net.py): ONE after FAILS_TO_ALERT failed statuses in a
  row — since when, what is unreachable, that updates are refused meanwhile, the button
  that hides the relay from BASIC subscriptions (never done by itself) — and ONE after
  OKS_TO_RECOVER passing ones. Neither is repeated nor lost across a bot restart (the
  state lives in schema_meta); a status that says nothing usable changes nothing.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from typing import Any

import pytest

from i18n import t
from models.dto import Relay, RelayAgent
from services import relay_net
from services.relay_net import FAILS_TO_ALERT, OKS_TO_RECOVER, RelayNetMonitor, net_card_line, net_status_of

SINCE = 1797670000  # 2026-12-19 ... UTC


def _net(result: str, *, since: int | None = SINCE, unreachable: tuple[str, ...] = ()) -> dict[str, Any]:
    targets = ("1.1.1.1:443", "8.8.8.8:443", "9.9.9.9:443")
    return {"net": {"result": result, "name": "github.com",
                    "dns": {"ok": result == "ok", "error": "" if result != "dns" else "Temporary failure"},
                    "tcp": [{"target": x, "ok": x not in unreachable, "ms": 3, "error": ""} for x in targets],
                    "unreachable": list(unreachable), "since": since if result != "ok" else None, "fails": 1}}


EGRESS = _net("egress", unreachable=("1.1.1.1:443", "8.8.8.8:443"))
DNS = _net("dns")
OK = _net("ok")


def _relay(*, status: dict[str, Any] | None = None, paired_at: str = "2026-12-18T10:00:00",
           basic_visible: bool = True, agent: bool = True) -> Relay:
    agent_ = RelayAgent(
        ssh_host="198.51.100.7", ssh_port=22, host_key="ssh-ed25519 AAAA", target_host="vpn.example.com",
        tcp_ports=(443,), udp_ports=(443,), agent_version="13", paired_at=paired_at, last_status=status or {},
        last_status_at="2026-12-19T10:00:00",
    )
    return Relay(id=7, name="he3", label="HE3", host="he3.example.com", source_ips=(), enabled=True,
                 in_subscriptions=True, note=None, created_at="2026-12-01T00:00:00", updated_at="2026-12-01T00:00:00",
                 created_by=None, updated_by=None, agent=agent_ if agent else None, basic_visible=basic_visible)


class _Meta:
    def __init__(self) -> None:
        self.data: dict[str, str] = {}

    async def get_meta(self, key: str) -> str | None:
        return self.data.get(key)

    async def set_meta(self, key: str, value: str) -> None:
        self.data[key] = value


class _Bot:
    def __init__(self, store: _Meta) -> None:
        self.sent: list[tuple[str, Any]] = []
        self.store = store

    def monitor(self) -> RelayNetMonitor:
        """A monitor as a (re)started bot builds it: the same schema_meta."""
        async def send(text: str, markup: Any) -> None:
            self.sent.append((text, markup))

        return RelayNetMonitor(store=self.store, admin_ids={1}, send=send, clock=lambda: SINCE + 900)


def _feed(monitor: RelayNetMonitor, relay: Relay, *payloads: dict[str, Any]) -> None:
    async def go() -> None:
        for payload in payloads:
            await monitor.relay_status(relay, payload)

    asyncio.run(go())


def _buttons(markup: Any) -> list[str]:
    return [b.callback_data for row in markup.inline_keyboard for b in row]


# --------------------------------------------------------------------------- #
# The report and the card
# --------------------------------------------------------------------------- #
def test_the_report_is_validated() -> None:
    assert net_status_of({}) is None, "an agent before 13: nothing"
    assert net_status_of({"net": "junk"}) is None
    assert net_status_of({"net": {"result": "maybe"}}).result == "unknown"  # type: ignore[union-attr]
    net = net_status_of(EGRESS)
    assert net is not None and net.failed and net.unreachable == ("1.1.1.1:443", "8.8.8.8:443") and net.total == 3
    assert net.since == SINCE
    junk = net_status_of({"net": {"result": "dns", "since": True, "tcp": "x", "dns": None}})
    assert junk is not None and junk.since is None and junk.total == 0 and junk.dns_error == ""


def test_the_status_keeps_the_report() -> None:
    from services.relays import _slim

    assert _slim({**EGRESS, "junk": 1}) == EGRESS


@pytest.mark.parametrize(
    ("payload", "key"),
    [
        pytest.param(OK, "relay_net_card_ok", id="ok"),
        pytest.param(DNS, "relay_net_card_dns", id="dns"),
        pytest.param(EGRESS, "relay_net_card_egress", id="egress"),
        pytest.param({"net": {"result": "unknown"}}, "relay_net_card_unknown", id="unknown"),
    ],
)
def test_the_card_says_the_relays_network(payload: dict[str, Any], key: str) -> None:
    from bot.relays import relay_card_text

    line = net_card_line(payload)
    assert line is not None and line.startswith(t(key, name="", since="", reached=0, total=0, unreachable="")[:12])
    assert line in relay_card_text(_relay(status=payload), active_keys=0, probe=None)
    if key == "relay_net_card_egress":
        assert "1.1.1.1:443, 8.8.8.8:443" in line and "2026-12-19" in line


def test_an_older_agent_has_no_network_line() -> None:
    from bot.relays import relay_card_text

    assert net_card_line({"agent": "12"}) is None
    text = relay_card_text(_relay(status={"agent": "12", "units": {}}), active_keys=0, probe=None)
    assert "🌐" not in text and t("relay_net_card_unknown") not in text


# --------------------------------------------------------------------------- #
# The alerts
# --------------------------------------------------------------------------- #
def test_one_alert_after_three_failures_and_one_after_the_recovery() -> None:
    bot = _Bot(_Meta())
    monitor = bot.monitor()
    relay = _relay()
    _feed(monitor, relay, *[EGRESS] * (FAILS_TO_ALERT - 1))
    assert bot.sent == [], "one or two failed checks are not told"
    _feed(monitor, relay, EGRESS)
    assert len(bot.sent) == 1
    text, markup = bot.sent[0]
    assert "HE3" in text and "he3" in text and "2026-12-19" in text and "1.1.1.1:443, 8.8.8.8:443" in text
    assert "1 из 3" in text or "1 of 3" in text
    assert _buttons(markup) == ["admin:relay:7:basic:off", "admin:relay:7"]
    _feed(monitor, relay, EGRESS, DNS, EGRESS)
    assert len(bot.sent) == 1, "the same breakage, dns or egress: told once"
    _feed(monitor, relay, *[OK] * (OKS_TO_RECOVER - 1))
    assert len(bot.sent) == 1, "one passing check is not yet a recovery"
    _feed(monitor, relay, OK)
    assert len(bot.sent) == 2 and "2026-12-19" in bot.sent[1][0]
    assert _buttons(bot.sent[1][1]) == ["admin:relay:7"]
    _feed(monitor, relay, OK, OK)
    assert len(bot.sent) == 2
    assert json.loads(bot.store.data[relay_net.META_KEY]) == {}


def test_a_dns_alert_names_the_name_and_the_error() -> None:
    bot = _Bot(_Meta())
    _feed(bot.monitor(), _relay(), *[DNS] * FAILS_TO_ALERT)
    assert len(bot.sent) == 1
    assert "github.com" in bot.sent[0][0] and "Temporary failure" in bot.sent[0][0]


def test_a_short_failure_is_never_told() -> None:
    bot = _Bot(_Meta())
    monitor = bot.monitor()
    relay = _relay()
    _feed(monitor, relay, EGRESS, EGRESS, OK, EGRESS, EGRESS, OK)
    assert bot.sent == []
    assert json.loads(bot.store.data[relay_net.META_KEY]) == {}


def test_a_restart_neither_repeats_the_alert_nor_loses_the_recovery() -> None:
    bot = _Bot(_Meta())
    relay = _relay()
    _feed(bot.monitor(), relay, EGRESS, EGRESS)
    _feed(bot.monitor(), relay, EGRESS)  # a restart in between: the count carries over
    assert len(bot.sent) == 1
    _feed(bot.monitor(), relay, EGRESS, EGRESS)  # and another one
    assert len(bot.sent) == 1, "not told again after the restart"
    _feed(bot.monitor(), relay, OK)
    _feed(bot.monitor(), relay, OK)
    assert len(bot.sent) == 2, "the recovery is told after the restart"


def test_a_status_that_says_nothing_changes_nothing() -> None:
    bot = _Bot(_Meta())
    monitor = bot.monitor()
    relay = _relay()
    _feed(monitor, relay, EGRESS, EGRESS, {"agent": "12"}, {"net": {"result": "unknown"}}, EGRESS)
    assert len(bot.sent) == 1, "the unknown ones neither count nor reset"


def test_a_new_pairing_starts_over_and_a_relay_without_agent_is_ignored() -> None:
    bot = _Bot(_Meta())
    monitor = bot.monitor()
    _feed(monitor, _relay(), EGRESS, EGRESS)
    _feed(monitor, _relay(paired_at="2026-12-19T09:00:00"), EGRESS, EGRESS)
    assert bot.sent == []
    _feed(monitor, _relay(agent=False), *[EGRESS] * 5)
    assert bot.sent == []


def test_a_relay_already_hidden_gets_no_hide_button() -> None:
    bot = _Bot(_Meta())
    _feed(bot.monitor(), _relay(basic_visible=False), *[EGRESS] * FAILS_TO_ALERT)
    assert _buttons(bot.sent[0][1]) == ["admin:relay:7"]


def test_the_kept_state_is_bounded() -> None:
    bot = _Bot(_Meta())
    monitor = bot.monitor()
    for relay_id in range(relay_net.MAX_TRACKED + 20):
        _feed(monitor, replace(_relay(), id=relay_id + 1), EGRESS)
    assert len(json.loads(bot.store.data[relay_net.META_KEY])) == relay_net.MAX_TRACKED


def test_a_damaged_state_starts_over() -> None:
    store = _Meta()
    store.data[relay_net.META_KEY] = "{not json"
    bot = _Bot(store)
    _feed(bot.monitor(), _relay(), *[EGRESS] * FAILS_TO_ALERT)
    assert len(bot.sent) == 1


def test_every_text_exists_in_both_languages() -> None:
    from i18n import _CATALOGS

    keys = ("relay_net_card_ok", "relay_net_card_dns", "relay_net_card_egress", "relay_net_card_unknown",
            "relay_net_alert_dns", "relay_net_alert_egress", "relay_net_alert_recovered", "btn_relay_net_hide_basic",
            "deploy_reason_dns", "deploy_reason_egress")
    for catalog in _CATALOGS.values():
        assert [k for k in keys if k not in catalog] == []
