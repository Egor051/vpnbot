"""«🌐 Смена домена» seen from the bot (services/domain_change.py, docs/domain-change.md).

On the real database and services of the fallback mode's tests (SQLite, the in-memory
Cloudflare, the relays' fake agent):

* stage=add: the plan names every point of the bot (the new names' A records, the failover
  set's twins, a relay's forward to an old name, its RELAY_CHECK_SNI), the dns and apply steps
  write exactly the plan — each write journaled first —, verify asks a relay's agent; a run
  that does not succeed is put back by the after-finish hook, a successful one starts the grace;
* stage=finish: only the old names go (an owned record, the failover set's old name), the new
  ones stay; a failed finish is put back;
* the migration counter: Xray's realName counts and the subscription endpoint's hosts.json,
  merged across reads, per day and per domain.

The root helper itself is tests/test_wizard_domain_mode.py.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_fallback_mode import SPARE, MAIN, ZONE, Fallback
from test_ip_change import NOW, Clock, FakeWizard
from test_relay import ADMIN
from test_relay_admin import _Users

import i18n
from adapters.clock import ClockProvider
from models.dto import WizardRun
from services.cert import CertStatus
from services.domain_change import (
    META_JOURNAL,
    META_STATE,
    META_SNI_COUNTS,
    META_SUB_HOSTS,
    MODE,
    DomainChangeError,
    DomainChangeService,
    day_counts,
    mapped,
    merge_sni_counts,
    merge_sub_hosts,
    under,
)
from services.errors import InvalidOperation
from services.relay_ssh import AgentReply

pytestmark = pytest.mark.timeout(60)

OLD = f"vpn.{ZONE}"
NEW = f"edge.{ZONE}"


class FakeCert:
    def __init__(self, names: list[str]) -> None:
        self.names = names

    async def status(self, actor_user_id: int) -> CertStatus:
        return CertStatus({"adopted": True, "domain": self.names[0], "consumers": [],
                           "domains": [{"name": self.names[0], "names": self.names, "dir": "/root/.acme.sh/x"}]})


class FakeRunner:
    """`vpn-bot-domain-stats --json` through the privileged runner."""

    def __init__(self, days: dict[str, dict[str, int]], loglevel: str = "info") -> None:
        self.days = days
        self.loglevel = loglevel
        self.calls: list[list[str]] = []

    async def run(self, helper: Path, args: list[str], **_: Any) -> Any:
        self.calls.append([str(helper), *args])
        out = json.dumps({"version": 1, "loglevel": self.loglevel, "files": ["/var/log/xray/error.log"], "days": self.days})
        return SimpleNamespace(returncode=0, stdout=out + "\n", stderr="")


def _run(run_id: int = 1, *, stage: str = "add", state: str = "running", params: dict[str, str] | None = None) -> WizardRun:
    return WizardRun(
        id=run_id, mode=MODE, state=state, phase="execute", current_step="apply",
        params=params or {"stage": stage, "old": OLD, "new": NEW, "zone": ZONE}, started_by=ADMIN, origin="manual",
        chat_id=ADMIN, message_id=1, log_path="", summary="", plan_ready=False, active=state in ("running", "planned"),
        created_at=NOW, updated_at=NOW, finished_at=None, reported_at=None,
    )


def world(fb: Fallback, *, wizard: Any = None, runner: Any = None, hosts_file: Path | None = None) -> DomainChangeService:
    clock = Clock()
    stats = fb.tmp / "vpn-bot-domain-stats"
    stats.write_text("#!/bin/sh\n", encoding="utf-8")
    return DomainChangeService(
        store=fb.db, settings=fb.settings, failover=fb.repo, records=fb.records_repo, relays_repo=fb.relays_repo,
        users=_Users(), audit=fb.audit, clock=ClockProvider(), doh=fb.service._doh,  # type: ignore[arg-type]
        answer_dir=fb.tmp / "answers", runner=runner, cert=FakeCert([OLD, f"www.{OLD}"]),  # type: ignore[arg-type]
        fallback=fb.service, dns=fb.dns_service, relays=fb.relay_service, wizard=wizard, stats_helper=stats,
        sub_hosts_file=hosts_file or fb.tmp / "hosts.json", sleep=clock.sleep, monotonic=clock.monotonic,
        doh_wait=20.0, doh_interval=10.0,
    )


@pytest.fixture
async def fb(tmp_path: Path) -> Any:
    world_ = await Fallback(tmp_path).start(hysteria2_sni=OLD, xray_sni=OLD)
    yield world_
    await world_.close()


async def _relay(fb: Fallback, name: str, *, target: str, check_sni: str | None, version: str = "6") -> Any:
    relay = await fb.relay(name, target=target, ssh="198.51.100.7", source="198.51.100.7/32")
    status: dict[str, Any] = {"agent": version, "target_host": target}
    if check_sni is not None:
        status["check_sni"] = check_sni
    await fb.relays_repo.record_agent_status(relay.id, status, now=NOW, agent_version=version)
    return await fb.relays_repo.get_by_id(relay.id)


async def _old_world(fb: Fallback) -> Any:
    """The old domain in use: its name in the failover set, an owned A record of a host name,
    a relay with an agent forwarding to it and checking it."""
    fb.cf.add(OLD, MAIN, ttl=60)
    await fb.service.add_name(ADMIN, OLD)
    await fb.dns_service.upsert_a(ADMIN, f"panel.{OLD}", MAIN, purpose="host")
    ru1 = await _relay(fb, "ru1", target=OLD, check_sni=OLD)
    fb.client.replies["apply"] = AgentReply(0, {"ok": True, "live_target": MAIN, "resolved": [MAIN]})
    fb.client.replies["check-sni"] = AgentReply(0, {"ok": True, "check_sni": NEW, "tls": "ok", "agent": "6"})
    fb.client.replies["status"] = AgentReply(0, {"ok": True, "agent": "6", "check_sni": NEW, "target_host": NEW,
                                                 "check": {"rc": 0, "lines": ["vpn-relay-apply: check OK"]}})
    fb.client.calls.clear()
    return ru1


# ── names ─────────────────────────────────────────────────────────────────────


def test_names_map_the_domain_suffix_only() -> None:
    assert mapped(OLD, OLD, NEW) == NEW
    assert mapped(f"www.{OLD}", OLD, NEW) == f"www.{NEW}"
    assert mapped(f"*.{OLD}", OLD, NEW) == f"*.{NEW}"
    assert mapped(f"x{OLD}", OLD, NEW) is None, "a name that merely ends with the text is not under it"
    assert mapped(f"origin.{ZONE}", OLD, NEW) is None
    assert under(f"a.b.{OLD}", OLD) and not under(NEW, OLD) and not under("anything", "")


# ── stage=add ─────────────────────────────────────────────────────────────────


async def test_the_add_plan_names_every_point_of_the_bot(fb: Fallback) -> None:
    await _old_world(fb)
    await _relay(fb, "old1", target=f"origin.{ZONE}", check_sni=None, version="5")
    service = world(fb)
    answer = await service.plan_part(_run())
    assert answer["ok"] and answer["blocking"] == []
    lines = "\n".join(answer["lines"])
    for line in (
        f"A record (the bot's, host): www.{NEW} → {MAIN} (created",
        f"A record (the bot's, host): panel.{NEW} → {MAIN} (created",
        f"switched names: + {NEW} (its A record → {MAIN})",
        f"relay ru1: forwards to {OLD} → {NEW}",
        f"relay ru1: RELAY_CHECK_SNI {OLD} → {NEW}",
        f"the subscription URL's host stays {OLD}",
    ):
        assert line in lines, line
    assert any("old1: its agent is older than check-sni" in w for w in answer["warnings"])
    assert answer["dns"] == 3 and answer["changes"] == 2
    assert fb.cf.a(NEW) == [] and fb.client.calls == [], "the plan writes nothing"


async def test_the_add_plan_refuses_a_name_that_points_elsewhere_and_the_fallback_mode(fb: Fallback) -> None:
    await _old_world(fb)
    fb.cf.add(f"www.{NEW}", "192.0.2.77")
    service = world(fb)
    answer = await service.plan_part(_run())
    assert any(f"www.{NEW} → 192.0.2.77: not the main server's address" in b for b in answer["blocking"])
    await fb.repo.begin_switch(1, now=NOW)
    answer = await service.plan_part(_run())
    assert any("the DNS names point at the spare server" in b for b in answer["blocking"])


async def test_add_writes_the_plan_verifies_from_outside_and_starts_the_grace(fb: Fallback) -> None:
    ru1 = await _old_world(fb)
    wizard = FakeWizard()
    service = world(fb, wizard=wizard)
    plan = await service.plan_part(_run())
    dns = await service.dns_part(_run(), plan["digest"])
    assert dns["ok"], dns
    for name in (NEW, f"www.{NEW}", f"panel.{NEW}"):
        [record] = fb.cf.a(name)
        assert (record["content"], record["proxied"], record["ttl"]) == (MAIN, False, 60), name
    assert NEW in {n.name for n in await fb.repo.list_names()}
    assert (await fb.records_repo.get(f"www.{NEW}")) is not None and (await fb.records_repo.get(NEW)) is None, \
        "a failover twin is not owned (the set is not ownership)"
    applied = await service.apply_part(_run(), plan["digest"])
    assert applied["ok"], applied
    assert [c["request"] for c in fb.client.calls] == [f"apply target={NEW} tcp=443 udp=443", f"check-sni sni={NEW}"]
    relay = await fb.relays_repo.get_by_id(ru1.id)
    assert relay.agent.target_host == NEW and relay.agent.last_status["check_sni"] == NEW
    verified = await service.verify_part(_run())
    assert verified["ok"] and "verify edge.example.net from outside" in verified["text"]
    journal = json.loads(await fb.db.get_meta(META_JOURNAL))
    assert {e["name"] for e in journal["created"]} == {f"www.{NEW}", f"panel.{NEW}"}
    note = await wizard.finish_hooks[MODE](_run(state="succeeded"))
    assert note and NEW in note
    state = json.loads(await fb.db.get_meta(META_STATE))
    assert (state["state"], state["old"], state["new"], state["zone"]) == ("grace", OLD, NEW, ZONE)
    assert await fb.db.get_meta(META_JOURNAL) == "", "the journal of a finished run is cleared"
    # The old names are untouched: both work.
    assert fb.cf.a(OLD)[0]["content"] == MAIN and OLD in {n.name for n in await fb.repo.list_names()}


async def test_a_failed_add_is_put_back_by_the_bot(fb: Fallback) -> None:
    ru1 = await _old_world(fb)
    wizard = FakeWizard()
    service = world(fb, wizard=wizard)
    plan = await service.plan_part(_run())
    await service.dns_part(_run(), plan["digest"])
    await service.apply_part(_run(), plan["digest"])
    fb.client.calls.clear()
    note = await wizard.finish_hooks[MODE](_run(state="rolled_back"))
    assert note == i18n.t("dom_note_undone", n=5), "2 relay steps, the failover twin, 2 owned records"
    for name in (NEW, f"www.{NEW}", f"panel.{NEW}"):
        assert fb.cf.a(name) == [], f"{name}: the record the run created is deleted"
    assert NEW not in {n.name for n in await fb.repo.list_names()}
    assert (await fb.records_repo.get(f"www.{NEW}")) is None
    assert f"apply target={OLD} tcp=443 udp=443" in [c["request"] for c in fb.client.calls]
    assert f"check-sni sni={OLD}" in [c["request"] for c in fb.client.calls]
    assert (await fb.relays_repo.get_by_id(ru1.id)).agent.target_host == OLD
    assert await fb.db.get_meta(META_STATE) in (None, ""), "no grace after a failed add"
    assert "domain_rolled_back" in fb.audit.actions()


async def test_a_relay_that_refuses_the_new_sni_fails_the_apply(fb: Fallback) -> None:
    await _old_world(fb)
    fb.client.replies["check-sni"] = AgentReply(4, {"ok": False, "error": "the check with sni=edge did not pass"})
    service = world(fb)
    plan = await service.plan_part(_run())
    await service.dns_part(_run(), plan["digest"])
    applied = await service.apply_part(_run(), plan["digest"])
    assert not applied["ok"] and "relay ru1 (sni" in applied["text"]


async def test_apply_refuses_another_plan_than_the_confirmed_one(fb: Fallback) -> None:
    await _old_world(fb)
    service = world(fb)
    await service.plan_part(_run())
    assert not (await service.dns_part(_run(), "ffffffffffffffff"))["ok"]
    assert fb.cf.a(NEW) == []


# ── stage=finish ──────────────────────────────────────────────────────────────


async def _grace(fb: Fallback, service: DomainChangeService, wizard: FakeWizard) -> None:
    plan = await service.plan_part(_run())
    await service.dns_part(_run(), plan["digest"])
    await service.apply_part(_run(), plan["digest"])
    await wizard.finish_hooks[MODE](_run(state="succeeded"))
    fb.client.calls.clear()


async def test_finish_removes_only_the_old_names(fb: Fallback) -> None:
    await _old_world(fb)
    wizard = FakeWizard()
    service = world(fb, wizard=wizard)
    await _grace(fb, service, wizard)
    plan = await service.plan_part(_run(2, stage="finish"))
    assert plan["blocking"] == [], plan
    lines = "\n".join(plan["lines"])
    assert f"A record (the bot's, host): panel.{OLD} — deleted at Cloudflare" in lines
    assert f"switched names: − {OLD}" in lines
    applied = await service.apply_part(_run(2, stage="finish"), plan["digest"])
    assert applied["ok"], applied
    assert fb.cf.a(f"panel.{OLD}") == [] and (await fb.records_repo.get(f"panel.{OLD}")) is None
    assert OLD not in {n.name for n in await fb.repo.list_names()}
    assert fb.cf.a(OLD)[0]["content"] == MAIN, "a failover name was never the bot's: its record stays"
    # Nothing of the new domain is touched.
    for name in (NEW, f"www.{NEW}", f"panel.{NEW}"):
        assert fb.cf.a(name)[0]["content"] == MAIN, name
    assert NEW in {n.name for n in await fb.repo.list_names()}
    verified = await service.verify_part(_run(2, stage="finish"))
    assert verified["ok"] and fb.client.calls[-1]["request"] == "status"
    await wizard.finish_hooks[MODE](_run(2, stage="finish", state="succeeded"))
    state = json.loads(await fb.db.get_meta(META_STATE))
    assert state["state"] == "done" and await service.state() is None


async def test_a_failed_finish_puts_the_old_names_back(fb: Fallback) -> None:
    await _old_world(fb)
    wizard = FakeWizard()
    service = world(fb, wizard=wizard)
    await _grace(fb, service, wizard)
    plan = await service.plan_part(_run(2, stage="finish"))
    await service.apply_part(_run(2, stage="finish"), plan["digest"])
    await wizard.finish_hooks[MODE](_run(2, stage="finish", state="rolled_back"))
    assert fb.cf.a(f"panel.{OLD}")[0]["content"] == MAIN and (await fb.records_repo.get(f"panel.{OLD}")) is not None
    assert OLD in {n.name for n in await fb.repo.list_names()}
    assert (await service.state()) is not None, "still in the grace"


async def test_finish_refuses_while_a_relay_forwards_to_an_old_name(fb: Fallback) -> None:
    await _old_world(fb)
    wizard = FakeWizard()
    service = world(fb, wizard=wizard)
    await _grace(fb, service, wizard)
    await _relay(fb, "late", target=OLD, check_sni=NEW)
    plan = await service.plan_part(_run(2, stage="finish"))
    assert any("relay late still forwards to" in b for b in plan["blocking"])


# ── starting a run ────────────────────────────────────────────────────────────


async def test_start_works_out_the_old_domain_and_the_zone(fb: Fallback) -> None:
    wizard = FakeWizard()
    service = world(fb, wizard=wizard)
    run = await service.start(ADMIN, "add", NEW)
    assert run.params == {"stage": "add", "old": OLD, "new": NEW, "zone": ZONE}
    with pytest.raises(DomainChangeError) as exc:
        await service.start(ADMIN, "add", OLD)
    assert exc.value.key == "dom_err_same"
    with pytest.raises(DomainChangeError) as exc:
        await service.start(ADMIN, "add", f"x.{OLD}")
    assert exc.value.key == "dom_err_nested"
    with pytest.raises(DomainChangeError) as exc:
        await service.start(ADMIN, "finish")
    assert exc.value.key == "dom_err_no_grace"


# ── a move into another zone of the bot's token ─────────────────────────────

OTHER_ZONE = "example.org"
FAR = f"vpn.{OTHER_ZONE}"


async def test_a_move_into_another_zone_of_the_token_runs_like_one_inside_its_zone(fb: Fallback) -> None:
    """The new domain in another zone of the same token: start() names both zones (and
    proves the token edits each: a TXT probe created and deleted in both), the bot's plan,
    DNS, apply and verify work per name in its own zone, the grace keeps the old zone, and
    the finish is started with both."""
    fb.cf.zones[OTHER_ZONE] = "z2"
    ru1 = await _old_world(fb)
    fb.client.replies["check-sni"] = AgentReply(0, {"ok": True, "check_sni": FAR, "tls": "ok", "agent": "6"})
    fb.client.replies["status"] = AgentReply(0, {"ok": True, "agent": "6", "check_sni": FAR, "target_host": FAR,
                                                 "check": {"rc": 0, "lines": ["vpn-relay-apply: check OK"]}})
    wizard = FakeWizard()
    service = world(fb, wizard=wizard)
    started = await service.start(ADMIN, "add", FAR)
    params = {"stage": "add", "old": OLD, "new": FAR, "zone": OTHER_ZONE, "old_zone": ZONE}
    assert started.params == params
    probes = [c[2]["name"] for c in fb.cf.calls if c[0] == "POST" and c[2] and c[2].get("type") == "TXT"]
    assert sorted(probes) == [f"_vpn-bot-token-check.{ZONE}", f"_vpn-bot-token-check.{OTHER_ZONE}"]
    assert not [r for r in fb.cf.records.values() if r["type"] == "TXT"], "every probe deleted"
    run = _run(params=params)
    plan = await service.plan_part(run)
    assert plan["ok"] and plan["blocking"] == [], plan
    dns = await service.dns_part(run, plan["digest"])
    assert dns["ok"], dns
    for name in (FAR, f"www.{FAR}", f"panel.{FAR}"):
        [record] = fb.cf.a(name)
        assert (record["content"], record["proxied"], record["ttl"]) == (MAIN, False, 60), name
    assert (await fb.records_repo.get(f"www.{FAR}")).zone_id == "z2", "written in the new zone"
    applied = await service.apply_part(run, plan["digest"])
    assert applied["ok"], applied
    relay = await fb.relays_repo.get_by_id(ru1.id)
    assert relay.agent.target_host == FAR and relay.agent.last_status["check_sni"] == FAR
    verified = await service.verify_part(run)
    assert verified["ok"], verified
    await wizard.finish_hooks[MODE](_run(state="succeeded", params=params))
    state = json.loads(await fb.db.get_meta(META_STATE))
    assert (state["state"], state["zone"], state["old_zone"]) == ("grace", OTHER_ZONE, ZONE)
    finish = await service.start(ADMIN, "finish")
    assert finish.params == {**params, "stage": "finish"}


async def test_a_move_into_another_zone_needs_the_token_to_edit_it_and_to_see_the_old_one(fb: Fallback) -> None:
    fb.cf.zones[OTHER_ZONE] = "z2"
    fb.cf.no_edit_zones.add("z2")
    wizard = FakeWizard()
    service = world(fb, wizard=wizard)
    with pytest.raises(InvalidOperation) as exc:
        await service.start(ADMIN, "add", FAR)
    assert exc.value.key == "dns_err_token_no_edit" and exc.value.params["zone"] == OTHER_ZONE
    assert wizard.run is None, "refused before a plan"
    # The old domain at another DNS provider: its names cannot be validated with this token.
    service.cert = FakeCert(["vpn.dyndns.example"])  # type: ignore[assignment]
    with pytest.raises(DomainChangeError) as dexc:
        await service.start(ADMIN, "add", NEW)
    assert dexc.value.key == "dom_err_other_zone" and dexc.value.params["old"] == "vpn.dyndns.example"
    assert wizard.run is None
    # A name in no zone of the token at all is still refused by the zone lookup.
    with pytest.raises(InvalidOperation) as nexc:
        await service.start(ADMIN, "add", "vpn.example.com")
    assert nexc.value.key == "dns_err_no_zone"


# ── the counter ───────────────────────────────────────────────────────────────


def test_counts_are_merged_by_the_largest_and_the_union() -> None:
    stored = {"2026-11-28": {OLD: 5}, "2026-11-29": {OLD: 3, NEW: 1}}
    fresh = {"2026-11-29": {OLD: 2, NEW: 4}, "2026-11-30": {NEW: 7}}
    assert merge_sni_counts(stored, fresh) == {
        "2026-11-28": {OLD: 5}, "2026-11-29": {OLD: 3, NEW: 4}, "2026-11-30": {NEW: 7}}
    subs = merge_sub_hosts({"2026-11-30": {OLD: ["a", "b"]}}, {"2026-11-30": {OLD: ["b", "c"], NEW: ["d"]}})
    assert subs == {"2026-11-30": {NEW: ["d"], OLD: ["a", "b", "c"]}}
    days = day_counts(merge_sni_counts(stored, fresh), subs, OLD, NEW, since="2026-11-29T10:00:00+00:00")
    assert [(d.day, d.xhttp_old, d.xhttp_new, d.subs_old, d.subs_new) for d in days] == [
        ("2026-11-29", 3, 4, 0, 0), ("2026-11-30", 0, 7, 3, 1)], "from the grace's first day"


async def test_refresh_reads_the_helper_and_the_endpoint_and_keeps_what_it_saw(fb: Fallback) -> None:
    await _old_world(fb)
    wizard = FakeWizard()
    hosts = fb.tmp / "hosts.json"
    runner = FakeRunner({"2026-11-30": {OLD: 4, f"www.{OLD}": 1, NEW: 9}})
    service = world(fb, wizard=wizard, runner=runner, hosts_file=hosts)
    await _grace(fb, service, wizard)
    hosts.write_text(json.dumps({"version": 1, "days": {"2026-11-30": {OLD: ["f1", "f2"], NEW: ["f3"]}}}), encoding="utf-8")
    await service.refresh_counts(force=True)
    assert runner.calls[-1][1:] == ["--json"]
    # The log rotated, the endpoint restarted: the next read sees less — the bot keeps it.
    runner.days = {"2026-11-30": {OLD: 1}}
    hosts.write_text(json.dumps({"version": 1, "days": {"2026-11-30": {NEW: ["f4"]}}}), encoding="utf-8")
    await service.refresh_counts(force=True)
    assert json.loads(await fb.db.get_meta(META_SNI_COUNTS))["2026-11-30"] == {OLD: 4, f"www.{OLD}": 1, NEW: 9}
    assert json.loads(await fb.db.get_meta(META_SUB_HOSTS))["2026-11-30"] == {NEW: ["f3", "f4"], OLD: ["f1", "f2"]}
    state = await service.state()
    assert state is not None
    counter = await service.counter({**state, "since": "2026-11-30T00:00:00+00:00"})
    [today] = counter.days
    assert (today.xhttp_old, today.xhttp_new, today.subs_old, today.subs_new) == (5, 9, 2, 2)
    assert counter.totals(3).subs_old == 2 and counter.loglevel == "info"


async def test_the_notice_counts_standalone_keys_issued_before_the_grace_relay_keys_too(fb: Fallback) -> None:
    """A relay key carries the relay's host but main's SNI: it is told too (not by «Смена IP»)."""
    from test_ip_change import _bundle, _key

    for owner in (11, 12, 13):
        await fb.db.conn.execute(
            "INSERT INTO users (telegram_user_id, username, first_name, role, created_at, updated_at) "
            "VALUES (?, 'u', 'U', 'APPROVED_USER', 'now', 'now')", (owner,))
    await fb.db.commit()
    direct = await _key(fb, 11, "xray")
    relayed = await _key(fb, 12, "hysteria2", relay="ru1")
    await _key(fb, 13, "xray", bundle=await _bundle(fb, 13))  # a subscription child follows by itself
    await _key(fb, 11, "awg")  # no SNI
    await _key(fb, 12, "xray", created="2026-12-31T00:00:00+00:00")  # issued after the switch
    service = world(fb, wizard=FakeWizard())
    await fb.db.set_meta(META_STATE, json.dumps({"state": "grace", "old": OLD, "new": NEW, "zone": ZONE,
                                                 "since": "2026-12-01T00:00:00+00:00", "run": 1}))
    state = await service.state()
    assert state is not None
    counter = await service.counter(state)
    assert (counter.keys_old, counter.owners_old) == (2, 2)
    spec = await service.notice_spec(ADMIN)
    assert spec is not None and spec["with_relays"] and spec["issued_before"] == "2026-12-01T00:00:00+00:00"
    assert sorted(k for _o, k, _t in await fb.repo.standalone_keys(["xray", "hysteria2"], issued_before=spec["issued_before"],
                                                                  with_relays=True)) == sorted([direct, relayed])
    without = [k for _o, k, _t in await fb.repo.standalone_keys(["xray", "hysteria2"])]
    assert direct in without and relayed not in without, "without relays: as before («Смена IP»)"


async def test_an_answer_too_large_is_a_refusal_the_helper_can_read(fb: Fallback) -> None:
    """Z06-001: the bytes were cut at the limit — invalid JSON, maybe half a character."""
    service = world(fb, wizard=FakeWizard())
    service._write_answer(4, "00000000000000aa", {"ok": True, "text": "big", "items": ["я" * 100] * 400})
    answer = json.loads((fb.tmp / "answers" / "4.00000000000000aa.json").read_text(encoding="utf-8"))
    assert answer["ok"] is False and "over 60000" in answer["text"]
    assert (answer["run"], answer["nonce"]) == (4, "00000000000000aa")


async def test_the_tick_hook_remembers_only_the_pending_ask(fb: Fallback) -> None:
    """Z06-002: every nonce ever answered stayed in memory for the life of the bot."""
    wizard = FakeWizard()
    service = world(fb, wizard=wizard)
    answered: list[str] = []

    async def answer(run: WizardRun, ask: Any) -> None:
        answered.append(ask.nonce)

    service._answer = answer  # type: ignore[method-assign]
    wizard.run = _run(4)
    for nonce in ("00000000000000aa", "00000000000000bb"):
        wizard.status = "\n".join(json.dumps(r) for r in (
            {"event": "launched", "phase": "plan"}, {"event": "ask", "what": "plan", "nonce": nonce}))
        assert await service.tick() is True
        await service.wait_answers()
        assert service._answering == {nonce}
    assert answered == ["00000000000000aa", "00000000000000bb"]
    wizard.run = None
    assert await service.tick() is False
    assert service._answering == set()
