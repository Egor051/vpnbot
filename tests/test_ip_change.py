"""«🌐 Смена IP» seen from the bot (services/ip_change.py, docs/ip-change.md).

On the real database and services of the fallback mode's tests (SQLite, the in-memory
Cloudflare, the relays' fake agent):

* the drift detector — `ip` and the egress probe are stubs: one alert per (expected, new),
  at once when both signals agree, after a second check on one signal, never while an
  ipchange run is active or owes its report;
* the bot's part of the mode on a production-like configuration: the plan names every
  dependent point, apply writes exactly the plan (each write journaled first), the end of a
  run that did not succeed puts everything back;
* verify from outside through a relay's agent;
* links on a DNS name: exactly the right links change, the notice goes only to the owners
  of standalone direct keys.

The root helper itself is tests/test_wizard_ipchange_mode.py.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from stage_log import StageLog
from test_fallback_mode import SPARE, MAIN, ORIGIN, ZONE, Fallback, _ready
from test_relay import ADMIN
from test_relay_admin import _Users

from adapters.clock import ClockProvider
from adapters.egress_ip import egress_ipv4, parse_trace
from models.dto import WizardRun
from services.ip_change import (
    META_EXPECTED,
    META_JOURNAL,
    META_NOTICE,
    MODE,
    IpChangeService,
    NoticeResult,
    WanFacts,
    judge,
)
from services.errors import InvalidOperation
from services.relay import relay_link_host
from services.relay_ssh import AgentReply
from services.wizard import parse_status
from services.wizard_modes import ipv4_ok

pytestmark = pytest.mark.timeout(60)

NEW = "203.0.113.50"
NEW_GW = "203.0.113.1"
HOST_NAME = "host.example.net"
NOW = "2026-11-29T10:00:00+00:00"


class FakeShell:
    """`ip -4 route show default` and `ip -4 -o addr show dev <it> scope global`."""

    def __init__(self, addresses: tuple[str, ...] = (MAIN,), device: str = "eth0", gateway: str = "198.51.100.254") -> None:
        self.addresses = addresses
        self.device = device
        self.gateway = gateway
        self.fail = False

    async def run(self, args: list[str], *, timeout: float = 15.0, **_: Any) -> Any:
        cmd = " ".join(args)
        if self.fail:
            return SimpleNamespace(returncode=1, stdout="", stderr="boom")
        if cmd == "ip -4 route show default":
            return SimpleNamespace(returncode=0, stdout=f"default via {self.gateway} dev {self.device} proto dhcp metric 100\n",
                                   stderr="")
        if cmd == f"ip -4 -o addr show dev {self.device} scope global":
            out = "".join(f"2: {self.device}    inet {a}/24 brd 0.0.0.0 scope global dynamic {self.device}\n"
                          for a in self.addresses)
            return SimpleNamespace(returncode=0, stdout=out, stderr="")
        return SimpleNamespace(returncode=1, stdout="", stderr=f"unexpected {cmd}")


class Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    def monotonic(self) -> float:
        return self.now


class FakeBot:
    def __init__(self) -> None:
        self.sent: list[tuple[int, str, Any]] = []
        self.fail_for: set[int] = set()

    async def send_message(self, chat_id: int, text: str, reply_markup: Any = None, **_: Any) -> None:
        if chat_id in self.fail_for:
            raise RuntimeError("blocked")
        self.sent.append((chat_id, text, reply_markup))


class FakeWizard:
    """What the service asks of the wizard: the active run, its status, its hooks."""

    def __init__(self) -> None:
        self.run: WizardRun | None = None
        self.status = ""
        self.busy = False
        self.finish_hooks: dict[str, Any] = {}
        self.ticks: list[Any] = []

    def register_after_finish(self, mode: str, hook: Any) -> None:
        self.finish_hooks[mode] = hook

    def add_tick_hook(self, hook: Any) -> None:
        self.ticks.append(hook)

    async def active(self) -> WizardRun | None:
        return self.run

    async def snapshot(self, run_id: int) -> Any:
        return parse_status(self.status)

    async def busy_with(self, mode: str) -> bool:
        return self.busy

    async def start(self, actor: int, mode: str, params: dict[str, object], **_: Any) -> WizardRun:
        self.run = _run(7, params=dict(params))  # type: ignore[arg-type]
        return self.run


def _run(run_id: int = 1, *, state: str = "running", old: str = MAIN, new: str = NEW,
         params: dict[str, str] | None = None) -> WizardRun:
    return WizardRun(
        id=run_id, mode=MODE, state=state, phase="execute", current_step="apply",
        params=params if params is not None else {"old": old, "new": new}, started_by=ADMIN, origin="manual",
        chat_id=ADMIN, message_id=1, log_path="", summary="", plan_ready=False, active=state in ("running", "planned"),
        created_at=NOW, updated_at=NOW, finished_at=None, reported_at=None,
    )


def ip_world(fb: Fallback, *, shell: FakeShell | None = None, egress: list[str | None] | None = None,
             wizard: Any = None, clock: Clock | None = None) -> IpChangeService:
    probe = egress if egress is not None else [MAIN]

    async def egress_probe() -> str | None:
        return probe[0]

    clock = clock or Clock()
    service = IpChangeService(
        store=fb.db, settings=fb.settings, shell=shell or FakeShell(), egress=egress_probe, failover=fb.repo,
        records=fb.records_repo, relays_repo=fb.relays_repo, users=_Users(), audit=fb.audit,  # type: ignore[arg-type]
        clock=ClockProvider(), doh=fb.service._doh, answer_dir=fb.tmp / "answers", fallback=fb.service,
        dns=fb.dns_service, relays=fb.relay_service, wizard=wizard, sleep=clock.sleep, monotonic=clock.monotonic,
        relay_wait=300.0, relay_interval=30.0, doh_wait=20.0, doh_interval=10.0,
    )
    service.egress_box = probe  # type: ignore[attr-defined]
    return service


@pytest.fixture
async def fb(tmp_path: Path) -> Any:
    world = await Fallback(tmp_path).start()
    yield world
    await world.close()


# ── the detector ──────────────────────────────────────────────────────────────


def test_judge_reads_both_signals() -> None:
    moved = WanFacts("eth0", NEW_GW, (NEW,))
    obs = judge(MAIN, moved, NEW)
    assert (obs.drift, obs.observed, obs.agree) == (True, NEW, True)
    # The interface moved, the probe did not answer: a drift on one signal.
    obs = judge(MAIN, moved, None)
    assert (obs.drift, obs.observed, obs.agree) == (True, NEW, False)
    # A second address on the host: the expected one is still there — no drift.
    assert judge(MAIN, WanFacts("eth0", NEW_GW, (MAIN, NEW)), NEW).drift is False
    assert judge(MAIN, WanFacts("eth0", NEW_GW, (MAIN,)), MAIN).drift is False
    # Behind a NAT the egress is the only signal.
    nat = WanFacts("ens3", "10.0.0.1", ("10.0.0.5",))
    obs = judge(MAIN, nat, NEW)
    assert (obs.drift, obs.observed, obs.agree) == (True, NEW, False)
    assert judge(MAIN, nat, MAIN).drift is False
    assert judge(MAIN, nat, None).note == "no_signal"
    assert judge(None, moved, NEW).note == "no_expected"


def test_the_egress_probe_reads_the_trace() -> None:
    assert parse_trace("fl=1\nh=cloudflare.com\nip=203.0.113.50\nts=1\n") == NEW
    assert parse_trace("ip=2001:db8::1\n") is None
    assert parse_trace("nothing") is None


async def test_the_egress_probe_tries_the_next_endpoint() -> None:
    asked: list[str] = []

    async def fetch(url: str, timeout: float) -> str:
        asked.append(url)
        if len(asked) == 1:
            raise OSError("HTTP 503")
        return f"ip={NEW}\n"

    assert await egress_ipv4(fetch=fetch) == NEW
    assert len(asked) == 2


async def test_the_first_check_stores_the_expected_address_and_a_drift_alerts_once(fb: Fallback) -> None:
    shell = FakeShell(addresses=(MAIN,))
    alerts: list[tuple[str, Any]] = []
    service = ip_world(fb, shell=shell, egress=[MAIN])

    async def notify(text: str, markup: Any) -> None:
        alerts.append((text, markup))

    service.notify = notify
    obs = await service.check()
    assert obs is not None and obs.drift is False
    assert await service.expected() == MAIN and await fb.db.get_meta("ip_expected_source") == "env"
    # The hoster moved the server: both signals agree — at once.
    shell.addresses = (NEW,)
    service.egress_box[0] = NEW  # type: ignore[attr-defined]
    obs = await service.check()
    assert obs is not None and obs.drift and obs.agree
    assert len(alerts) == 1
    text, markup = alerts[0]
    assert MAIN in text and NEW in text
    callbacks = [b.callback_data for row in markup.inline_keyboard for b in row]
    assert callbacks == [f"ipc:plan:{NEW}", "ipc:menu"]
    await service.check()
    # A restart (a new service on the same database) does not alert again.
    again = ip_world(fb, shell=shell, egress=[NEW])
    again.notify = notify
    await again.check()
    assert len(alerts) == 1
    assert "ip_drift_detected" in fb.audit.actions()


async def test_one_signal_alerts_only_on_the_second_check(fb: Fallback) -> None:
    shell = FakeShell(addresses=("10.0.0.5",), device="ens3", gateway="10.0.0.1")
    alerts: list[str] = []
    service = ip_world(fb, shell=shell, egress=[MAIN])

    async def notify(text: str, markup: Any) -> None:
        alerts.append(text)

    service.notify = notify
    await service.check()
    service.egress_box[0] = NEW  # type: ignore[attr-defined]
    await service.check()
    assert alerts == [], "one odd answer is no move"
    await service.check()
    assert len(alerts) == 1


async def test_the_detector_waits_while_an_ipchange_run_owes_its_report(fb: Fallback) -> None:
    wizard = FakeWizard()
    wizard.busy = True
    shell = FakeShell(addresses=(NEW,))
    alerts: list[str] = []
    service = ip_world(fb, shell=shell, egress=[NEW], wizard=wizard)

    async def notify(text: str, markup: Any) -> None:
        alerts.append(text)

    service.notify = notify
    await fb.db.set_meta(META_EXPECTED, MAIN)
    assert await service.check() is None
    assert alerts == []
    wizard.busy = False
    await service.check()
    assert len(alerts) == 1


async def test_without_any_ipv4_in_settings_the_host_seeds_the_expected_address(tmp_path: Path) -> None:
    world = await Fallback(tmp_path).start(xray_public_host="vpn.example.net", hysteria2_host="vpn.example.net")
    try:
        service = ip_world(world, shell=FakeShell(addresses=(NEW,)), egress=[NEW])
        await service.check()
        assert await service.expected() == NEW
        assert await world.db.get_meta("ip_expected_source") == "observed"
    finally:
        await world.close()


# ── main's public IPv4 for the first setup's A record (audit Z05-006) ────────────


async def test_the_public_ipv4_is_the_configured_one_and_asks_nobody(fb: Fallback) -> None:
    asked: list[str] = []
    service = ip_world(fb, shell=FakeShell(addresses=("10.0.0.5",)))

    async def _egress() -> str | None:
        asked.append("egress")
        return NEW

    service.egress = _egress
    assert await service.public_ipv4() == MAIN  # XRAY_PUBLIC_HOST of the world
    assert asked == []


async def test_behind_a_nat_the_public_ipv4_is_what_the_internet_sees(tmp_path: Path) -> None:
    world = await Fallback(tmp_path).start(xray_public_host="vpn.example.net", hysteria2_host="vpn.example.net")
    try:
        service = ip_world(world, shell=FakeShell(addresses=("10.0.0.5",)), egress=[NEW])
        assert await service.public_ipv4() == NEW
    finally:
        await world.close()


async def test_an_egress_the_public_interface_does_not_hold_loses_to_the_interface(tmp_path: Path) -> None:
    """The same rule as the first check: an egress through a tunnel is not main's address."""
    world = await Fallback(tmp_path).start(xray_public_host="vpn.example.net", hysteria2_host="vpn.example.net")
    try:
        service = ip_world(world, shell=FakeShell(addresses=(NEW,)), egress=["192.0.2.99"])
        assert await service.public_ipv4() == NEW
    finally:
        await world.close()


async def test_nothing_public_known_is_none(tmp_path: Path) -> None:
    world = await Fallback(tmp_path).start(xray_public_host="vpn.example.net", hysteria2_host="vpn.example.net")
    try:
        shell = FakeShell(addresses=("10.0.0.5",))
        service = ip_world(world, shell=shell, egress=[None])
        assert await service.public_ipv4() is None

        async def _boom() -> str | None:
            raise OSError("network closed")

        service.egress = _boom
        shell.fail = True
        assert await service.public_ipv4() is None
    finally:
        await world.close()


# ── the mode: the bot's part on a production-like configuration ───────────────


async def prod_world(fb: Fallback) -> None:
    """What the live main server has: a hub with its origin (owned), two names of the
    failover set on main, an RU relay forwarding to one, the first setup's domain (owned),
    the main IPv4 override, a hand-made relay without an agent; .env with the IPv4."""
    await _ready(fb)
    await fb.dns_service.upsert_a(ADMIN, HOST_NAME, MAIN, purpose="host")
    await fb.repo.set_setting("failover_main_ipv4", MAIN)
    await fb.relay("manual", target=None, source="192.0.2.77/32")
    for name in (ZONE, "relay.example.net"):
        for n in await fb.repo.list_names():
            if n.name == name:
                await fb.repo.record_applied(n.id, applied="normal", ipv4=MAIN, now=NOW)


async def test_the_plan_names_every_point_that_depends_on_the_address(fb: Fallback) -> None:
    await prod_world(fb)
    service = ip_world(fb, shell=FakeShell(addresses=(NEW,)), egress=[NEW])
    plan = await service.plan_part(_run())
    text = "\n".join(plan["lines"])
    assert f"A record (the bot's, fallback_origin): {ORIGIN} {MAIN} → {NEW}" in text
    assert f"A record (the bot's, host): {HOST_NAME} {MAIN} → {NEW}" in text
    assert f"switched names: {ZONE} {MAIN} → {NEW}" in text
    assert f"switched names: relay.example.net {MAIN} → {NEW}" in text
    assert f"main's IPv4 set by hand: {MAIN} → {NEW}" in text
    assert "direct links carry the address" in text
    assert "relays: 2 with an agent forward to names" in text
    assert "anomaly detection: excludes only the relays' source IPs" in text
    assert f"the bot sees: WAN {NEW}, egress {NEW}" in text
    assert any("relay manual has no agent" in w for w in plan["warnings"])
    assert plan["blocking"] == [] and plan["changes"] == 5 and len(plan["digest"]) == 16
    stored = json.loads(await fb.db.get_meta("ipchange_plan") or "{}")
    assert stored["run"] == 1 and stored["notice"]["types"] == ["xray", "hysteria2"]
    assert fb.cf.a(ORIGIN)[0]["content"] == MAIN, "the plan writes nothing"


async def test_the_fallback_mode_on_leaves_the_failover_set_alone(fb: Fallback) -> None:
    await prod_world(fb)
    await fb.repo.begin_switch(1, now=NOW)
    plan = await ip_world(fb, shell=FakeShell(addresses=(NEW,)), egress=[NEW]).plan_part(_run())
    text = "\n".join(plan["lines"])
    assert "they point at the spare server, not touched" in text and f"switched names: {ZONE}" not in text
    assert f"{ORIGIN} {MAIN} → {NEW}" in text, "the origin moves either way"


async def test_without_the_token_the_plan_is_blocked(fb: Fallback) -> None:
    await prod_world(fb)
    fb.token_file.delete()
    plan = await ip_world(fb, shell=FakeShell(addresses=(NEW,)), egress=[NEW]).plan_part(_run())
    assert any("no Cloudflare token" in b for b in plan["blocking"])


async def test_apply_writes_the_plan_and_a_rollback_puts_everything_back(fb: Fallback) -> None:
    await prod_world(fb)
    service = ip_world(fb, shell=FakeShell(addresses=(NEW,)), egress=[NEW])
    run = _run()
    plan = await service.plan_part(run)
    applied = await service.apply_part(run, plan["digest"])
    assert applied["ok"], applied
    for name in (ORIGIN, HOST_NAME, ZONE, "relay.example.net"):
        assert [r["content"] for r in fb.cf.a(name)] == [NEW], name
    assert await fb.repo.get_setting("failover_main_ipv4") == NEW
    assert {n.applied_ipv4 for n in await fb.repo.list_names()} == {NEW}
    journal = json.loads(await fb.db.get_meta(META_JOURNAL) or "{}")
    assert len(journal["records"]) == 2 and len(journal["names"]) == 2
    note = await service.after_finish(dataclasses.replace(run, state="rolled_back", active=False))
    assert note is not None and "5" in note, "2 records, 2 names and the override"
    for name in (ORIGIN, HOST_NAME, ZONE, "relay.example.net"):
        assert [r["content"] for r in fb.cf.a(name)] == [MAIN], name
    assert await fb.repo.get_setting("failover_main_ipv4") == MAIN
    assert {n.applied_ipv4 for n in await fb.repo.list_names()} == {MAIN}
    assert await fb.db.get_meta(META_JOURNAL) == "" and await fb.db.get_meta(META_EXPECTED) != NEW
    assert "ipchange_dns_applied" in fb.audit.actions() and "ipchange_dns_rolled_back" in fb.audit.actions()


async def test_apply_refuses_another_plan_and_a_record_that_moved_elsewhere(fb: Fallback) -> None:
    await prod_world(fb)
    service = ip_world(fb, shell=FakeShell(addresses=(NEW,)), egress=[NEW])
    run = _run()
    plan = await service.plan_part(run)
    assert (await service.apply_part(run, "0" * 16))["ok"] is False
    fb.cf.a(ZONE)[0]["content"] = "192.0.2.200"  # changed by hand since the plan
    applied = await service.apply_part(run, plan["digest"])
    assert applied["ok"] is False
    assert any(i["level"] == "red" and ZONE in i["text"] for i in applied["items"])
    assert fb.cf.a(ZONE)[0]["content"] == "192.0.2.200", "a foreign address is never overwritten"


async def test_success_moves_the_expected_address_and_offers_the_notice(fb: Fallback) -> None:
    await prod_world(fb)
    service = ip_world(fb, shell=FakeShell(addresses=(NEW,)), egress=[NEW])
    owner = await _user(fb, 501)
    key = await _key(fb, owner, "xray")
    run = _run()
    plan = await service.plan_part(run)
    await service.apply_part(run, plan["digest"])
    note = await service.after_finish(dataclasses.replace(run, state="succeeded", active=False))
    assert await service.expected() == NEW
    assert note is not None and "1" in note
    spec = json.loads(await fb.db.get_meta(META_NOTICE) or "{}")
    assert spec["reason"] == "ip" and spec["new"] == NEW
    assert await service.notice_keys(spec) == [(owner, key, "xray")]
    assert [r["content"] for r in fb.cf.a(ORIGIN)] == [NEW], "a success keeps the writes"


# ── verify from outside ───────────────────────────────────────────────────────


def _status(fb: Fallback, live: str, *, reaches: bool = True) -> AgentReply:
    line = f"vpn-relay-apply: {'ok' if reaches else 'FAIL'}: TCP connect {live}:443"
    return fb.status_reply(live=live, lines=[line, "vpn-relay-apply: check OK"] if reaches else [line], rc=0 if reaches else 13)


async def test_verify_asks_the_hub_until_it_forwards_to_the_new_address(fb: Fallback) -> None:
    await prod_world(fb)
    clock = Clock()
    service = ip_world(fb, shell=FakeShell(addresses=(NEW,)), egress=[NEW], clock=clock)
    run = _run()
    await service.apply_part(run, (await service.plan_part(run))["digest"])
    calls: list[str] = []

    class Client:
        """Both relays still forward to the old address in the first round."""

        async def call(self, host: str, port: int, request: str, **_: Any) -> AgentReply:
            calls.append(f"{host} {request}")
            return _status(fb, MAIN if len(calls) <= 2 else NEW)

    fb.relay_service.client = Client()  # type: ignore[assignment]
    result = await service.verify_part(run)
    assert result["ok"], result
    assert calls[0].startswith(SPARE), "the hub is asked first"
    assert any(i["level"] == "green" and "relay he1 forwards to" in i["text"] for i in result["items"])
    assert clock.sleeps.count(30.0) == 1, "it waited one interval for the relay to re-resolve"


@pytest.mark.parametrize("sees", [True, False])
async def test_verify_takes_the_word_of_a_relay_that_left_main(fb: Fallback, sees: bool) -> None:
    """docs/failover.md: an internal relay on a backup upstream forwards there, and goes on
    probing main under its new address — that is the check from outside. Main it does not
    reach is a failure however alive the backup is."""
    await prod_world(fb)
    service = ip_world(fb, shell=FakeShell(addresses=(NEW,)), egress=[NEW], clock=Clock())
    run = _run()
    await service.apply_part(run, (await service.plan_part(run))["digest"])
    reply = _status(fb, "203.0.113.200")
    state = {"current": "he2", "ip": "203.0.113.200", "status": "ok", "upstreams": {
        "main": {"ip": NEW, "ok": sees, "stage": "" if sees else "cut"}, "he2": {"ip": "203.0.113.200", "ok": True}}}
    fb.client.replies["status"] = AgentReply(0, {**reply.payload, "failover": {"enabled": True, "state": state}})
    result = await service.verify_part(run)
    assert result["ok"] is sees, result


async def test_verify_fails_when_no_relay_sees_the_new_address(fb: Fallback) -> None:
    await prod_world(fb)
    clock = Clock()
    service = ip_world(fb, shell=FakeShell(addresses=(NEW,)), egress=[NEW], clock=clock)
    run = _run()
    await service.apply_part(run, (await service.plan_part(run))["digest"])
    fb.client.replies["status"] = _status(fb, MAIN)
    result = await service.verify_part(run)
    assert result["ok"] is False and NEW in result["text"]
    assert any(i["level"] == "red" and "relay he1" in i["text"] for i in result["items"])
    assert clock.now >= 300.0


async def test_verify_without_a_relay_says_it_checked_the_host_only(fb: Fallback) -> None:
    await fb.dns_service.upsert_a(ADMIN, HOST_NAME, MAIN, purpose="host")
    service = ip_world(fb, shell=FakeShell(addresses=(NEW,)), egress=[NEW])
    run = _run()
    await service.apply_part(run, (await service.plan_part(run))["digest"])
    result = await service.verify_part(run)
    assert result["ok"] and "no relay" in result["text"]
    assert any(i["level"] == "yellow" and i["key"] == "outside" for i in result["items"])


# ── the asks ──────────────────────────────────────────────────────────────────


def test_the_status_file_carries_the_pending_ask() -> None:
    lines = [
        {"event": "launched", "phase": "plan"},
        {"event": "ask", "what": "plan", "nonce": "0123456789abcdef", "step": "plan", "old": MAIN, "new": NEW},
    ]
    snap = parse_status("\n".join(json.dumps(line) for line in lines))
    assert snap.pending_ask is not None and snap.pending_ask.what == "plan"
    assert snap.pending_ask.fields["new"] == NEW
    lines.append({"event": "answered", "what": "plan", "nonce": "0123456789abcdef", "ok": True})
    assert parse_status("\n".join(json.dumps(line) for line in lines)).pending_ask is None
    bad = [{"event": "launched"}, {"event": "ask", "what": "rm -rf", "nonce": "x"}]
    assert parse_status("\n".join(json.dumps(line) for line in bad)).pending_ask is None


async def test_the_tick_hook_answers_into_the_bots_runtime_directory(fb: Fallback) -> None:
    await prod_world(fb)
    wizard = FakeWizard()
    service = ip_world(fb, shell=FakeShell(addresses=(NEW,)), egress=[NEW], wizard=wizard)
    assert wizard.finish_hooks == {MODE: service.after_finish} and wizard.ticks == [service.tick]
    assert await service.tick() is False
    wizard.run = _run(4)
    wizard.status = "\n".join(json.dumps(r) for r in (
        {"event": "launched", "phase": "plan"}, {"event": "ask", "what": "plan", "nonce": "00000000000000aa"}))
    assert await service.tick() is True
    await service.tick()  # the same ask is answered once
    await service.wait_answers()
    path = fb.tmp / "answers" / "4.00000000000000aa.json"
    answer = json.loads(path.read_text(encoding="utf-8"))
    assert answer["run"] == 4 and answer["nonce"] == "00000000000000aa" and answer["ok"] is True
    assert (path.stat().st_mode & 0o777) == 0o600 and (path.parent.stat().st_mode & 0o777) == 0o700
    assert answer["changes"] == 5


def _ask_status(nonce: str) -> str:
    return "\n".join(json.dumps(r) for r in (
        {"event": "launched", "phase": "plan"}, {"event": "ask", "what": "plan", "nonce": nonce}))


async def test_an_answer_too_large_is_a_refusal_the_helper_can_read(fb: Fallback) -> None:
    """Z06-001: the bytes were cut at the limit — invalid JSON, maybe half a character."""
    service = ip_world(fb, wizard=FakeWizard())
    service._write_answer(4, "00000000000000aa", {"ok": True, "text": "big", "items": ["я" * 100] * 400})
    answer = json.loads((fb.tmp / "answers" / "4.00000000000000aa.json").read_text(encoding="utf-8"))
    assert answer["ok"] is False and "over 60000" in answer["text"]
    assert (answer["run"], answer["nonce"]) == (4, "00000000000000aa")


async def test_the_tick_hook_remembers_only_the_pending_ask(fb: Fallback) -> None:
    """Z06-002: every nonce ever answered stayed in memory for the life of the bot."""
    wizard = FakeWizard()
    service = ip_world(fb, wizard=wizard)
    answered: list[str] = []

    async def answer(run: WizardRun, ask: Any) -> None:
        answered.append(ask.nonce)

    service._answer = answer  # type: ignore[method-assign]
    wizard.run = _run(4)
    for nonce in ("00000000000000aa", "00000000000000bb"):
        wizard.status = _ask_status(nonce)
        assert await service.tick() is True
        await service.wait_answers()
        assert service._answering == {nonce}
    assert answered == ["00000000000000aa", "00000000000000bb"]
    wizard.run = None
    assert await service.tick() is False
    assert service._answering == set()


# ── links on a DNS name ───────────────────────────────────────────────────────


async def _user(fb: Fallback, user_id: int) -> int:
    await fb.db.conn.execute(
        "INSERT OR IGNORE INTO users (telegram_user_id, username, first_name, role, created_at, updated_at) "
        "VALUES (?, ?, 'U', 'APPROVED_USER', 'now', 'now')", (user_id, f"u{user_id}"),
    )
    await fb.db.commit()
    return user_id


async def _key(fb: Fallback, owner: int, key_type: str, *, status: str = "active", bundle: int | None = None,
               relay: str | None = None, created: str = "2026-11-01T00:00:00+00:00") -> int:
    cursor = await fb.db.conn.execute(
        "INSERT INTO vpn_keys (owner_user_id, key_type, status, payload_json, public_payload_json, created_at, "
        "updated_at, created_by, bundle_id, relay) VALUES (?, ?, ?, '{}', '{}', ?, ?, ?, ?, ?)",
        (owner, key_type, status, created, created, owner, bundle, relay),
    )
    await fb.db.commit()
    assert cursor.lastrowid is not None
    return int(cursor.lastrowid)


async def _bundle(fb: Fallback, owner: int) -> int:
    cursor = await fb.db.conn.execute(
        "INSERT INTO key_bundles (user_id, label, status, token, created_at, updated_at) "
        "VALUES (?, ?, 'active', ?, 'now', 'now')", (owner, f"b{owner}", f"tok{owner}"),
    )
    await fb.db.commit()
    assert cursor.lastrowid is not None
    return int(cursor.lastrowid)


async def test_links_on_a_name_change_exactly_the_direct_links_and_tell_only_standalone_owners(fb: Fallback) -> None:
    await prod_world(fb)
    a, b, c, d, e, f = [await _user(fb, uid) for uid in (601, 602, 603, 604, 605, 606)]
    standalone_xray = await _key(fb, a, "xray")
    await _key(fb, b, "xray", bundle=await _bundle(fb, b))     # a subscription child: follows by itself
    await _key(fb, c, "xray", relay="ru1")                     # via a relay: carries the relay's host
    await _key(fb, d, "awg")                                   # AWG: not a direct link
    await _key(fb, e, "xray", status="revoked")                # not active
    standalone_hy2 = await _key(fb, f, "hysteria2")
    service = ip_world(fb)
    bot = FakeBot()
    service.bot = bot  # type: ignore[assignment]
    overview = await service.links_overview(ADMIN)
    names = {c.name: c for c in overview.candidates}
    assert set(names) == {ZONE, "relay.example.net", HOST_NAME}, "never the hub's origin"
    assert names[ZONE].ok and names[ZONE].in_set and not names[HOST_NAME].in_set
    assert (overview.standalone_keys, overview.standalone_owners) == (2, 2)
    before = await fb.relay_service.refresh_catalog()
    assert relay_link_host(before, None, direct_host=MAIN) == MAIN
    spec = await service.links_switch(ADMIN, ZONE)
    after = fb.catalog.snapshot
    assert relay_link_host(after, None, direct_host=MAIN) == ZONE, "every direct link (standalone and children)"
    assert relay_link_host(after, "ru1", direct_host=MAIN) == relay_link_host(before, "ru1", direct_host=MAIN) == f"ru1.{ZONE}"
    assert sorted(spec["key_ids"]) == sorted([standalone_xray, standalone_hy2])
    stages = StageLog()
    result = await service.send_notice(ADMIN, spec, on_stage=stages)
    assert stages == [("send", 0, 2), ("send", 1, 2)]
    assert (result.owners, result.keys, result.sent, result.failed) == (2, 2, 2, 0)
    assert sorted(chat for chat, _t, _m in bot.sent) == [a, f]
    _chat, text, markup = next(s for s in bot.sent if s[0] == a)
    assert ZONE in text and f"#{standalone_xray}" in text
    buttons = [btn.callback_data for row in markup.inline_keyboard for btn in row]
    assert buttons == [f"key:open:{standalone_xray}", "keys:list", "notice:ok"]
    assert "links_to_name" in fb.audit.actions() and "ipchange_notice_sent" in fb.audit.actions()


async def test_a_name_the_bot_does_not_rewrite_is_refused(fb: Fallback) -> None:
    await prod_world(fb)
    fb.cf.add("other.example.net", MAIN)
    wizard = FakeWizard()
    service = ip_world(fb, wizard=wizard)
    wizard.busy = True
    with pytest.raises(Exception) as running:
        await service.links_switch(ADMIN, ZONE)
    assert getattr(running.value, "key", "") == "ipc_err_run_active"
    wizard.busy = False
    with pytest.raises(Exception) as caught:
        await service.links_switch(ADMIN, "other.example.net")
    assert getattr(caught.value, "key", "") == "ipc_err_name_unmanaged"
    with pytest.raises(Exception) as origin:
        await service.links_switch(ADMIN, ORIGIN)
    assert getattr(origin.value, "key", "") == "ipc_err_name_unmanaged"
    assert await fb.repo.direct_host() is None


async def test_after_an_ip_change_with_links_on_a_name_only_older_standalone_keys_are_told(fb: Fallback) -> None:
    await prod_world(fb)
    old_owner, new_owner = await _user(fb, 701), await _user(fb, 702)
    old_key = await _key(fb, old_owner, "xray", created="2026-10-01T00:00:00+00:00")
    service = ip_world(fb, shell=FakeShell(addresses=(NEW,)), egress=[NEW])
    await service.links_switch(ADMIN, ZONE)
    await _key(fb, new_owner, "xray", created="2099-01-01T00:00:00+00:00")
    run = _run()
    plan = await service.plan_part(run)
    assert any(f"direct links: {ZONE} — a name the bot rewrites" in line for line in plan["lines"])
    await service.apply_part(run, plan["digest"])
    await service.after_finish(dataclasses.replace(run, state="succeeded", active=False))
    spec = json.loads(await fb.db.get_meta(META_NOTICE) or "{}")
    assert [k for _o, k, _t in await service.notice_keys(spec)] == [old_key]


async def test_the_overview_reads_the_drift_and_the_links(fb: Fallback) -> None:
    await fb.db.set_meta(META_EXPECTED, MAIN)
    overview = await ip_world(fb, shell=FakeShell(addresses=(NEW,)), egress=[NEW]).overview(ADMIN)
    assert overview.expected == MAIN and overview.observation.drift and overview.links == "ip"
    assert SPARE != NEW


def test_both_tables_type_an_ipv4_alike() -> None:
    import importlib.machinery
    import importlib.util
    import sys

    path = Path(__file__).resolve().parents[1] / "scripts" / "wizard" / "vpn-bot-wizard-lib"
    loader = importlib.machinery.SourceFileLoader("vpn_bot_wizard_lib_ipv4", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = module
    loader.exec_module(module)
    for value in ("198.51.100.1", "10.0.0.5", "01.2.3.4", "1.2.3", "256.1.1.1", "127.0.0.1", "0.0.0.0",  # noqa: S104 - a value under test
                  "224.0.0.1", "255.255.255.255", "169.254.1.1", "203.0.113.255", "", " 1.2.3.4"):
        assert ipv4_ok(value) == module.ipv4_ok(value), value


async def test_one_broadcast_at_a_time_and_a_failed_user_lookup_does_not_stop_it(fb: Fallback) -> None:
    """Z06-003: the pending notice was read and cleared without a lock (a double tap sent it
    twice), and a user lookup that raised ended the broadcast with the notice already gone."""
    await prod_world(fb)
    a, f = await _user(fb, 701), await _user(fb, 702)
    keys = [await _key(fb, a, "xray"), await _key(fb, f, "hysteria2")]
    service = ip_world(fb)
    gate, started = asyncio.Event(), asyncio.Event()
    waiting: list[int] = []

    class SlowBot(FakeBot):
        async def send_message(self, chat_id: int, text: str, reply_markup: Any = None, **_: Any) -> None:
            waiting.append(chat_id)
            started.set()
            await gate.wait()
            await super().send_message(chat_id, text, reply_markup)

    async def get_user(user_id: int) -> Any:
        if user_id == a:
            raise RuntimeError("database is locked")
        return None

    bot = SlowBot()
    service.bot = bot  # type: ignore[assignment]
    service.get_user = get_user
    spec = {"reason": "ip", "old": MAIN, "new": NEW, "types": ["xray", "hysteria2"], "key_ids": keys}
    await fb.db.set_meta(META_NOTICE, json.dumps(spec))
    first = asyncio.create_task(service.send_notice(ADMIN))
    await asyncio.wait_for(started.wait(), 10)  # the first broadcast is sending
    with pytest.raises(InvalidOperation) as busy:
        await service.send_notice(ADMIN)
    assert busy.value.key == "ipc_notice_busy"
    gate.set()
    result = await first
    assert (result.owners, result.keys, result.sent, result.failed) == (2, 2, 2, 0)
    assert sorted(chat for chat, _t, _m in bot.sent) == [a, f], "each owner once, the one not read too"
    assert await service.send_notice(ADMIN) == NoticeResult(0, 0, 0, 0), "the notice is spent"


async def test_a_notice_that_could_not_be_sent_stays_pending(fb: Fallback) -> None:
    """Z06-003: cleared before the keys were read — a failure there lost the notice."""
    service = ip_world(fb)
    service.bot = FakeBot()  # type: ignore[assignment]
    raw = json.dumps({"reason": "ip", "old": MAIN, "new": NEW, "types": ["xray"]})
    await fb.db.set_meta(META_NOTICE, raw)

    async def broken(spec: Any) -> list[tuple[int, int, str]]:
        raise RuntimeError("database is locked")

    service.notice_keys = broken  # type: ignore[method-assign]
    with pytest.raises(RuntimeError):
        await service.send_notice(ADMIN)
    assert await fb.db.get_meta(META_NOTICE) == raw
