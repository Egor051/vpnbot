"""«🌐 DNS-записи» and the reusable DNS API under it (docs/dns.md).

Driven against the in-memory Cloudflare of tests/test_fallback_mode.py (zones and records
listed page by page, HTTP 429 and a dead network on demand) and the real DnsService over
SQLite: the client's rate-limit backoff, what may be written (types, names, contents,
TTL, proxy), plan → apply → verify → rollback, the records the bot owns (refused without
the «это сломает …» acknowledgement, kept in step afterwards), what depends on a record,
the screens and their callback data, and that the token never reaches a text, a log or
the audit.
"""

from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import InlineKeyboardMarkup
from test_admin_fallback_ui import FakeCallback, FakeMessage
from test_fallback_mode import MAIN, TOKEN, ZONE, Fallback
from test_relay import ADMIN
from test_relay_admin import MODERATOR

from adapters.cloudflare_dns import (
    RATE_LIMIT_TRIES,
    CloudflareDns,
    DnsApiError,
    DnsZone,
    HttpReply,
    RecordSpec,
    retry_after_seconds,
)
from bot.cert_views import screen_keyboard
from bot.fsm.states import DnsStates
from bot.handlers import admin_cert, admin_dns
from i18n import t
from services.dns import check_spec, parse_ttl, record_name
from services.errors import AccessDenied, InvalidOperation, NotFound

pytestmark = pytest.mark.timeout(60)
Z = DnsZone(id="z1", name=ZONE)


@pytest.fixture
async def world(tmp_path: Path) -> Any:
    fb = await Fallback(tmp_path).start()
    yield fb
    await fb.close()


@pytest.fixture(autouse=True)
def _private_chat(monkeypatch: pytest.MonkeyPatch) -> None:
    async def yes(*_: Any) -> bool:
        return True

    for module in (admin_dns, admin_cert):
        monkeypatch.setattr(module, "ensure_private_callback", yes)
        monkeypatch.setattr(module, "ensure_private_message", yes)


def _fsm() -> FSMContext:
    return FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=ADMIN, user_id=ADMIN))


def _services(world: Fallback) -> Any:
    return SimpleNamespace(dns=world.dns_service, users=world.service.users, totp=None, settings=world.settings)


def _callbacks(markup: InlineKeyboardMarkup) -> list[str]:
    return [str(button.callback_data) for row in markup.inline_keyboard for button in row]


def _labels(markup: InlineKeyboardMarkup) -> list[str]:
    return [button.text for row in markup.inline_keyboard for button in row]


# ── the client: pages, 429, the network ──────────────────────────────────────


async def test_zones_and_records_are_listed_page_by_page(world: Fallback) -> None:
    for i in range(12):
        world.cf.zones[f"zone{i:02d}.org"] = f"zid{i:02d}"
    for i in range(23):
        world.cf.add(f"h{i:02d}.{ZONE}", f"192.0.2.{i + 1}")
    zones = await world.dns_service.zones(2, 10)
    assert (zones.page, zones.total_pages, zones.total_count) == (2, 2, 13)
    assert [z.name for z in zones.items] == ["zone09.org", "zone10.org", "zone11.org"]
    page = await world.dns_service.list_records("z1", 3, 10)
    assert (page.page, page.total_pages, page.total_count) == (3, 3, 23)
    assert [r.name for r in page.items] == [f"h20.{ZONE}", f"h21.{ZONE}", f"h22.{ZONE}"]


async def test_a_rate_limited_request_waits_out_retry_after_then_succeeds(world: Fallback) -> None:
    world.cf.rate_limited, world.cf.retry_after = 2, 7.0
    assert (await world.dns_service.zones()).total_count == 1
    assert world.sleeps == [7.0, 7.0]


async def test_without_retry_after_the_pauses_double_and_cloudflares_text_is_kept(world: Fallback) -> None:
    world.cf.rate_limited, world.cf.retry_after = 99, None
    with pytest.raises(InvalidOperation) as caught:
        await world.dns_service.zones()
    assert world.sleeps == [1.0, 2.0, 4.0]
    assert len(world.cf.calls) == RATE_LIMIT_TRIES
    assert caught.value.key == "dns_err_api"
    assert "HTTP 429" in str(caught.value) and "971: Please wait" in str(caught.value)


async def test_a_huge_retry_after_is_capped() -> None:
    sleeps: list[float] = []
    replies = [HttpReply(429, {"success": False}, retry_after=3000.0),
               HttpReply(200, {"success": True, "result": {"status": "active"}})]

    async def transport(method: str, url: str, **_: Any) -> HttpReply:
        return replies.pop(0)

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    dns = CloudflareDns(lambda: TOKEN, transport=transport, sleep=sleep)  # type: ignore[arg-type]
    assert await dns.verify_token() == "active"
    assert sleeps == [20.0]


@pytest.mark.parametrize(("raw", "seconds"), [
    pytest.param("7", 7.0, id="seconds"), pytest.param(" 0 ", 0.0, id="zero"),
    pytest.param("Wed, 21 Oct 2026 07:28:00 GMT", None, id="http_date"), pytest.param("-1", None, id="negative"),
    pytest.param("inf", None, id="infinite"), pytest.param(None, None, id="absent"),
])
def test_retry_after_is_read_as_seconds_only(raw: str | None, seconds: float | None) -> None:
    assert retry_after_seconds(raw) == seconds


async def test_a_dead_network_is_an_error_on_the_screen_not_a_crash(world: Fallback) -> None:
    world.cf.network_down = True
    cb = FakeCallback("dns:zones")
    await admin_dns.dns_zones(cb, _fsm(), _services(world))  # type: ignore[arg-type]
    text, markup = cb.message.edits[-1]
    assert "Cannot connect to host" in text and "cert:menu" in _callbacks(markup)


def test_the_client_never_sends_a_type_the_bot_does_not_edit() -> None:
    with pytest.raises(DnsApiError):
        RecordSpec(type="SRV", name=f"_sip._tcp.{ZONE}", content="x").body()


# ── what may be written ───────────────────────────────────────────────────────


@pytest.mark.parametrize(("typed", "full"), [
    ("@", ZONE), ("", ZONE), ("www", f"www.{ZONE}"), (f"WWW.{ZONE}.", f"www.{ZONE}"), ("*", f"*.{ZONE}"),
    ("_dmarc", f"_dmarc.{ZONE}"), ("a.b", f"a.b.{ZONE}"),
])
def test_names_are_taken_as_cloudflares_panel_takes_them(typed: str, full: str) -> None:
    assert record_name(Z, typed) == full


@pytest.mark.parametrize("typed", ["bad name", "a..b", "x.*", "-lead", "a" * 64])
def test_a_bad_name_is_refused(typed: str) -> None:
    with pytest.raises(InvalidOperation) as caught:
        record_name(Z, typed)
    assert caught.value.key == "dns_err_bad_name"


@pytest.mark.parametrize(("spec", "content", "priority"), [
    pytest.param(RecordSpec("A", "@", " 192.0.2.1 "), "192.0.2.1", None, id="a"),
    pytest.param(RecordSpec("AAAA", "v6", "2001:0db8:0000::0010"), "2001:db8::10", None, id="aaaa_compressed"),
    pytest.param(RecordSpec("CNAME", "www", "Target.Example.ORG."), "target.example.org", None, id="cname"),
    pytest.param(RecordSpec("MX", "@", "20 mail.example.org"), "mail.example.org", 20, id="mx_with_priority"),
    pytest.param(RecordSpec("MX", "@", "mail.example.org"), "mail.example.org", 10, id="mx_default_priority"),
    pytest.param(RecordSpec("TXT", "@", 'v=spf1 include:_spf.example.org "~all"'),
                 'v=spf1 include:_spf.example.org "~all"', None, id="txt"),
])
def test_contents_are_checked_and_normalised(spec: RecordSpec, content: str, priority: int | None) -> None:
    checked = check_spec(Z, spec)
    assert (checked.content, checked.priority) == (content, priority)


@pytest.mark.parametrize(("spec", "key"), [
    pytest.param(RecordSpec("A", "@", "2001:db8::1"), "dns_err_bad_ipv4", id="a_with_v6"),
    pytest.param(RecordSpec("A", "@", "192.0.2.010"), "dns_err_bad_ipv4", id="a_leading_zero"),
    pytest.param(RecordSpec("AAAA", "@", "192.0.2.1"), "dns_err_bad_ipv6", id="aaaa_with_v4"),
    pytest.param(RecordSpec("CNAME", "www", f"www.{ZONE}"), "dns_err_cname_loop", id="cname_loop"),
    pytest.param(RecordSpec("CNAME", "www", "not a host"), "dns_err_bad_content", id="cname_junk"),
    pytest.param(RecordSpec("MX", "@", "70000 mail.example.org"), "dns_err_bad_content", id="mx_priority"),
    pytest.param(RecordSpec("TXT", "@", "a\nb"), "dns_err_bad_txt", id="txt_newline"),
    pytest.param(RecordSpec("TXT", "@", "x" * 2049), "dns_err_bad_txt", id="txt_too_long"),
    pytest.param(RecordSpec("TXT", "@", ""), "dns_err_bad_content", id="empty"),
    pytest.param(RecordSpec("SRV", "@", "x"), "dns_err_type_read_only", id="srv"),
    pytest.param(RecordSpec("TXT", "@", "x", proxied=True), "dns_err_not_proxiable", id="txt_proxied"),
    pytest.param(RecordSpec("A", "@", "192.0.2.1", ttl=30), "dns_err_bad_ttl", id="ttl_short"),
    pytest.param(RecordSpec("A", "@", "192.0.2.1", ttl=86401), "dns_err_bad_ttl", id="ttl_long"),
])
def test_a_bad_record_is_refused_with_what_is_wrong(spec: RecordSpec, key: str) -> None:
    with pytest.raises(InvalidOperation) as caught:
        check_spec(Z, spec)
    assert caught.value.key == key
    t(key, **caught.value.params)  # every refusal renders


def test_a_proxied_record_gets_cloudflares_auto_ttl() -> None:
    assert check_spec(Z, RecordSpec("A", "@", "192.0.2.1", ttl=300, proxied=True)).ttl == 1


@pytest.mark.parametrize(("typed", "ttl"), [("auto", 1), ("300", 300), ("5m", 300), ("1h", 3600), ("1d", 86400)])
def test_a_ttl_is_typed_in_seconds_or_with_a_unit(typed: str, ttl: int) -> None:
    assert parse_ttl(typed) == ttl


# ── plan → apply → verify → rollback ──────────────────────────────────────────


async def test_a_record_is_created_verified_and_audited(world: Fallback) -> None:
    dns = world.dns_service
    plan = await dns.plan_create(ADMIN, Z, RecordSpec("MX", "@", "20 mail.example.org", ttl=300))
    assert plan.impact.empty
    change = await dns.apply(ADMIN, plan)
    assert change.verified and change.record is not None and change.record.priority == 20
    [stored] = [r for r in world.cf.records.values() if r["type"] == "MX"]
    assert (stored["name"], stored["content"], stored["priority"], stored["ttl"]) == (ZONE, "mail.example.org", 20, 300)
    row = world.audit.rows[-1]
    assert row["action"] == "dns_record_admin_create" and row["details"]["after"]["content"] == "mail.example.org"
    assert row["details"]["verified"] is True


async def test_an_update_is_refused_when_the_record_changed_since_the_plan(world: Fallback) -> None:
    rid = world.cf.add(f"www.{ZONE}", "192.0.2.1")
    dns = world.dns_service
    plan = await dns.plan_update(ADMIN, Z, rid, RecordSpec("A", "www", "192.0.2.2", ttl=300))
    world.cf.records[rid]["content"] = "192.0.2.9"  # changed at Cloudflare meanwhile
    with pytest.raises(InvalidOperation) as caught:
        await dns.apply(ADMIN, plan)
    assert caught.value.key == "dns_err_plan_stale" and world.cf.records[rid]["content"] == "192.0.2.9"


async def test_an_update_that_does_not_hold_is_rolled_back(world: Fallback) -> None:
    rid = world.cf.add(f"www.{ZONE}", "192.0.2.1")
    dns = world.dns_service
    plan = await dns.plan_update(ADMIN, Z, rid, RecordSpec("A", "www", "192.0.2.2", ttl=300))
    world.cf.lie_after_write[rid] = {"content": "192.0.2.77"}  # the read-back says otherwise
    change = await dns.apply(ADMIN, plan)
    assert not change.verified and change.rolled_back
    assert world.cf.records[rid]["content"] == "192.0.2.1"


async def test_a_delete_is_verified_by_cloudflare_no_longer_serving_the_record(world: Fallback) -> None:
    rid = world.cf.add(f"old.{ZONE}", "v=1", rtype="TXT")
    dns = world.dns_service
    change = await dns.apply(ADMIN, await dns.plan_delete(ADMIN, Z, rid))
    assert change.verified and change.record is None and rid not in world.cf.records
    with pytest.raises(NotFound):
        await dns.get("z1", rid)


async def test_a_read_only_type_is_never_planned(world: Fallback) -> None:
    rid = world.cf.add(f"_sip._tcp.{ZONE}", "0 5 5060 sip.example.org", rtype="SRV")
    with pytest.raises(InvalidOperation) as caught:
        await world.dns_service.plan_delete(ADMIN, Z, rid)
    assert caught.value.key == "dns_err_type_read_only" and rid in world.cf.records


async def test_only_the_superadmin_plans_or_applies(world: Fallback) -> None:
    rid = world.cf.add(f"www.{ZONE}", "192.0.2.1")
    dns = world.dns_service
    with pytest.raises(AccessDenied):
        await dns.plan_delete(MODERATOR, Z, rid)
    plan = await dns.plan_delete(ADMIN, Z, rid)
    with pytest.raises(AccessDenied):
        await dns.apply(MODERATOR, plan)
    assert rid in world.cf.records


# ── the bot's own records and what depends on a record ────────────────────────


async def test_an_owned_record_is_changed_only_with_the_acknowledgement_and_its_row_follows(world: Fallback) -> None:
    dns = world.dns_service
    written = await dns.upsert_a(ADMIN, f"vpn.{ZONE}", MAIN, purpose="host")
    assert written.record is not None
    rid = str(written.record.record_id)
    plan = await dns.plan_update(ADMIN, Z, rid, RecordSpec("A", "vpn", "192.0.2.50", ttl=60))
    assert [o.kind for o in plan.impact.owners] == ["host"]
    with pytest.raises(InvalidOperation) as caught:
        await dns.apply(ADMIN, plan)
    assert caught.value.key == "dns_err_owned_needs_ack" and world.cf.records[rid]["content"] == MAIN
    change = await dns.apply(ADMIN, plan, ack_owned=True)
    assert change.verified
    row = await world.records_repo.get(f"vpn.{ZONE}")
    assert row is not None and row.content == "192.0.2.50" and row.purpose == "host"
    # The bot's next write of the name still works: it knows the address the admin set.
    again = await dns.upsert_a(ADMIN, f"vpn.{ZONE}", MAIN, purpose="host")
    assert again.change == "updated"


async def test_editing_another_record_of_an_owned_name_never_hands_it_the_bots_ownership(world: Fallback) -> None:
    """Codex, PR #413: a second A record at an owned name, edited in the DNS editor, took the
    ownership row's record id with adopted=False — a later delete_a (the domain change's
    cleanup) deleted that record, which the bot never created, at Cloudflare."""
    dns = world.dns_service
    written = await dns.upsert_a(ADMIN, f"vpn.{ZONE}", MAIN, purpose="host")
    assert written.record is not None
    mine = str(written.record.record_id)
    theirs = world.cf.add(f"vpn.{ZONE}", "192.0.2.77")
    plan = await dns.plan_update(ADMIN, Z, theirs, RecordSpec("A", "vpn", "192.0.2.78", ttl=60))
    assert (await dns.apply(ADMIN, plan, ack_owned=True)).verified
    row = await world.records_repo.get(f"vpn.{ZONE}")
    assert row is not None and row.record_id == mine and row.content == MAIN and not row.adopted
    assert await dns.delete_a(ADMIN, f"vpn.{ZONE}") is True
    assert mine not in world.cf.records and world.cf.records[theirs]["content"] == "192.0.2.78"


async def test_a_new_record_on_a_failover_name_needs_the_acknowledgement_too(world: Fallback) -> None:
    await world.repo.add_name(f"cdn.{ZONE}", now="now", created_by=ADMIN)
    dns = world.dns_service
    plan = await dns.plan_create(ADMIN, Z, RecordSpec("A", "cdn", "192.0.2.5", ttl=60))
    assert [o.kind for o in plan.impact.owners] == ["failover"]
    with pytest.raises(InvalidOperation):
        await dns.apply(ADMIN, plan)
    # A TXT record of the same name moves no client: not the bot's.
    txt = await dns.plan_create(ADMIN, Z, RecordSpec("TXT", "cdn", "hello"))
    assert txt.impact.empty and (await dns.apply(ADMIN, txt)).verified


async def test_a_deleted_owned_record_leaves_a_note_on_its_row(world: Fallback) -> None:
    dns = world.dns_service
    written = await dns.upsert_a(ADMIN, f"vpn.{ZONE}", MAIN, purpose="host")
    assert written.record is not None
    plan = await dns.plan_delete(ADMIN, Z, str(written.record.record_id))
    assert (await dns.apply(ADMIN, plan, ack_owned=True)).verified
    row = await world.records_repo.get(f"vpn.{ZONE}")
    assert row is not None and row.last_error is not None and "DNS editor" in row.last_error


async def test_what_depends_on_a_record_comes_from_the_settings_and_the_relays(world: Fallback) -> None:
    await world.relay("nl1")  # host nl1.<zone>, its agent forwards to <zone>
    index = await world.dns_service.impact_index()
    apex = index.of(ZONE, "A")
    kinds = {(d.kind, d.detail) for d in apex.dependents}
    assert ("hy2_sni", "HYSTERIA2_SNI") in kinds and ("subscription", "SUBSCRIPTION_PUBLIC_PORT") in kinds
    assert ("relay_upstream", "nl1") in kinds
    assert {(d.kind, d.detail) for d in index.of(f"nl1.{ZONE}", "AAAA").dependents} == {("relay_host", "nl1")}
    assert index.of(ZONE, "TXT").empty  # a TXT record moves no client
    for dep in apex.dependents:
        t(f"dns_dep_{dep.kind}", detail=dep.detail)


# ── the token never leaks ─────────────────────────────────────────────────────


async def test_the_token_reaches_no_text_log_or_audit(world: Fallback, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    real = world.cf.__call__

    async def echoing(method: str, url: str, **kw: Any) -> HttpReply:
        if method == "POST":
            # A failure whose text carries the token (an echoed header, a proxy's page).
            return HttpReply(400, {"success": False, "errors": [{"code": 1004, "message": f"bad auth Bearer {TOKEN}"}]})
        return await real(method, url, **kw)

    world.dns_service.dns = CloudflareDns(world.token_file.load, transport=echoing, sleep=world.dns_service.dns._sleep)
    world.cf.rate_limited = 1
    plan = await world.dns_service.plan_create(ADMIN, Z, RecordSpec("A", "x", "192.0.2.1"))
    with pytest.raises(InvalidOperation) as caught:
        await world.dns_service.apply(ADMIN, plan)
    assert "1004" in str(caught.value) and TOKEN not in str(caught.value)
    assert TOKEN not in t(caught.value.key, **caught.value.params)
    assert all(TOKEN not in r.getMessage() for r in caplog.records)
    assert TOKEN not in repr(world.audit.rows)


# ── the screens ───────────────────────────────────────────────────────────────


async def _open_zone(world: Fallback, state: FSMContext) -> FakeCallback:
    services = _services(world)
    await admin_dns.dns_zones(FakeCallback("dns:zones"), state, services)  # type: ignore[arg-type]
    cb = FakeCallback("dns:z:0")
    await admin_dns.dns_zone(cb, state, services)  # type: ignore[arg-type]
    return cb


async def test_the_certificate_screen_leads_to_the_dns_records() -> None:
    assert "dns:zones" in _callbacks(screen_keyboard(None))


async def test_zones_records_and_a_record_are_shown_with_whose_and_who_depends(world: Fallback) -> None:
    await world.dns_service.upsert_a(ADMIN, f"vpn.{ZONE}", MAIN, purpose="host")
    world.cf.add(ZONE, MAIN)
    world.cf.add(f"_sip._tcp.{ZONE}", "0 5 5060 sip.example.org", rtype="SRV")
    for i in range(14):
        world.cf.add(f"h{i:02d}.{ZONE}", f"192.0.2.{i + 1}")
    state = _fsm()
    cb = await _open_zone(world, state)
    text, markup = cb.message.edits[-1]
    assert "17" in text  # every record counted
    labels, data = _labels(markup), _callbacks(markup)
    assert any(label.startswith("🔗 A @") for label in labels)  # the apex: HYSTERIA2_SNI, the subscription
    assert any("🔒 SRV" in label for label in labels)
    assert "dns:rp:2" in data and "dns:add" in data
    # Page 2 holds the bot's record.
    page2 = FakeCallback("dns:rp:2")
    await admin_dns.dns_records_page(page2, state, _services(world))  # type: ignore[arg-type]
    labels2 = _labels(page2.message.edits[-1][1])
    owned = [i for i, label in enumerate(labels2) if label.startswith("🤖")]
    assert owned, labels2
    card = FakeCallback(f"dns:r:{owned[0]}")
    await admin_dns.dns_record(card, state, _services(world))  # type: ignore[arg-type]
    card_text, card_markup = card.message.edits[-1]
    assert "vpn." in card_text and t("dns_owner_host") in card_text
    assert {"dns:e:content", "dns:px", "dns:del"} <= set(_callbacks(card_markup))
    for markup_ in (markup, page2.message.edits[-1][1], card_markup):
        assert all(len(d.encode()) <= 64 for d in _callbacks(markup_))


async def test_an_edit_goes_through_a_plan_and_applies(world: Fallback) -> None:
    rid = world.cf.add(f"www.{ZONE}", "192.0.2.1")
    state = _fsm()
    services = _services(world)
    await _open_zone(world, state)
    recs = (await state.get_data())["dns_recs"]
    await admin_dns.dns_record(FakeCallback(f"dns:r:{recs.index(rid)}"), state, services)  # type: ignore[arg-type]
    ask = FakeCallback("dns:e:content")
    await admin_dns.dns_change(ask, state, services)  # type: ignore[arg-type]
    assert await state.get_state() == DnsStates.value.state and "192.0.2.1" in ask.message.everything()
    typed = FakeMessage("192.0.2.2")
    await admin_dns.dns_value_input(typed, state, services)  # type: ignore[arg-type]
    plan_text_, plan_markup = typed.answers[-1]
    assert "192.0.2.1" in plan_text_ and "192.0.2.2" in plan_text_
    assert world.cf.records[rid]["content"] == "192.0.2.1"  # nothing written before «Применить»
    go = FakeCallback(_go(plan_markup))
    await admin_dns.dns_apply(go, state, services)  # type: ignore[arg-type]
    assert world.cf.records[rid]["content"] == "192.0.2.2"
    assert t("dns_done_update") in go.message.edits[-1][0]


async def test_an_owned_record_shows_the_warning_before_anything_is_asked(world: Fallback) -> None:
    written = await world.dns_service.upsert_a(ADMIN, f"vpn.{ZONE}", MAIN, purpose="host")
    assert written.record is not None
    rid = str(written.record.record_id)
    state = _fsm()
    services = _services(world)
    await _open_zone(world, state)
    recs = (await state.get_data())["dns_recs"]
    await admin_dns.dns_record(FakeCallback(f"dns:r:{recs.index(rid)}"), state, services)  # type: ignore[arg-type]
    delete = FakeCallback("dns:del")
    await admin_dns.dns_change(delete, state, services)  # type: ignore[arg-type]
    warning, markup = delete.message.edits[-1]
    assert t("dns_owner_host") in warning and _callbacks(markup) == ["dns:ack", "dns:card"]
    # A plain «Применить» is refused by the service even if a stale button sends it.
    ack = FakeCallback("dns:ack")
    await admin_dns.dns_ack(ack, state, services)  # type: ignore[arg-type]
    plan_markup = ack.message.edits[-1][1]
    ack_go = _go(plan_markup)
    assert ack_go.startswith("dns:go:ack:")
    # The plain «Применить» of this very plan (a forged or stale button): the service refuses it.
    plain = FakeCallback("dns:go:" + ack_go.rsplit(":", 1)[-1])
    await admin_dns.dns_apply(plain, state, services)  # type: ignore[arg-type]
    assert rid in world.cf.records and t("dns_err_owned_needs_ack", name=f"vpn.{ZONE}") in plain.message.everything()
    go = FakeCallback(ack_go)
    await admin_dns.dns_apply(go, state, services)  # type: ignore[arg-type]
    assert rid not in world.cf.records


async def test_a_new_record_is_added_in_three_steps(world: Fallback) -> None:
    state = _fsm()
    services = _services(world)
    await _open_zone(world, state)
    await admin_dns.dns_add(FakeCallback("dns:add"), state, services)  # type: ignore[arg-type]
    await admin_dns.dns_add_type(FakeCallback("dns:add:CNAME"), state, services)  # type: ignore[arg-type]
    await admin_dns.dns_add_name_input(FakeMessage("bad name"), state, services)  # type: ignore[arg-type]
    assert await state.get_state() == DnsStates.add_name.state  # asked again
    await admin_dns.dns_add_name_input(FakeMessage("www"), state, services)  # type: ignore[arg-type]
    typed = FakeMessage("target.example.org")
    await admin_dns.dns_add_content_input(typed, state, services)  # type: ignore[arg-type]
    assert f"www.{ZONE}" in typed.answers[-1][0]
    await admin_dns.dns_apply(FakeCallback(_go(typed.answers[-1][1])), state, services)  # type: ignore[arg-type]
    assert [(r["type"], r["content"]) for r in world.cf.records.values() if r["name"] == f"www.{ZONE}"] == [
        ("CNAME", "target.example.org")]


async def test_an_expired_screen_says_so(world: Fallback) -> None:
    cb = FakeCallback("dns:r:0")
    await admin_dns.dns_record(cb, _fsm(), _services(world))  # type: ignore[arg-type]
    assert cb.alerts and cb.alerts[-1] == (t("dns_expired"), True)


async def test_the_token_screen_names_every_zone_the_token_sees(world: Fallback) -> None:
    world.cf.zones["second.org"] = "z2"
    services = SimpleNamespace(dns=world.dns_service, cert=None, users=world.service.users, totp=None)
    cb = FakeCallback("cert:token")
    await admin_cert.cert_token(cb, _fsm(), services)  # type: ignore[arg-type]
    text = cb.message.edits[-1][0]
    assert ZONE in text and "second.org" in text and TOKEN not in text


def _go(markup: InlineKeyboardMarkup) -> str:
    """The «✅ Применить» of a plan (its data carries the plan's id)."""
    [go] = [d for d in _callbacks(markup) if d.startswith("dns:go")]
    return go


async def _edit_plan(world: Fallback, state: FSMContext, services: Any, rid: str, value: str) -> FakeMessage:
    recs = (await state.get_data())["dns_recs"]
    await admin_dns.dns_record(FakeCallback(f"dns:r:{recs.index(rid)}"), state, services)  # type: ignore[arg-type]
    await admin_dns.dns_change(FakeCallback("dns:e:content"), state, services)  # type: ignore[arg-type]
    typed = FakeMessage(value)
    await admin_dns.dns_value_input(typed, state, services)  # type: ignore[arg-type]
    return typed


async def test_the_plan_survives_the_totp_code(world: Fallback) -> None:
    """TOTP on and not elevated: «Применить» asks the code; after it «▶️ Продолжить» applies
    THAT plan — the code handler must not drop the plan from the FSM (Codex, PR #413)."""
    from test_totp_gate import FakeBot, FakeTotp

    from bot.handlers import security

    rid = world.cf.add(f"www.{ZONE}", "192.0.2.1")
    state = _fsm()
    totp = FakeTotp()
    services = SimpleNamespace(dns=world.dns_service, users=world.service.users, totp=totp, settings=world.settings)
    await _open_zone(world, state)
    typed = await _edit_plan(world, state, services, rid, "192.0.2.2")
    go = FakeCallback(_go(typed.answers[-1][1]))
    await admin_dns.dns_apply(go, state, services)  # type: ignore[arg-type]
    assert world.cf.records[rid]["content"] == "192.0.2.1", "the code first"
    bot = FakeBot()
    await security.totp_gate_code(FakeMessage("123456"), state, services, bot)  # type: ignore[arg-type]
    [resume] = [b.callback_data for row in bot.edited[-1][1].inline_keyboard for b in row]
    again = FakeCallback(str(resume))
    await admin_dns.dns_apply(again, state, services)  # type: ignore[arg-type]
    assert world.cf.records[rid]["content"] == "192.0.2.2", again.alerts
    assert t("dns_done_update") in again.message.edits[-1][0]


async def test_a_superseded_confirmation_applies_nothing(world: Fallback) -> None:
    """Two confirmations in the chat: the first one's «Применить» never applies the second
    plan (Codex, PR #413) — it says the screen is out of date."""
    rid = world.cf.add(f"www.{ZONE}", "192.0.2.1")
    state = _fsm()
    services = _services(world)
    await _open_zone(world, state)
    first = await _edit_plan(world, state, services, rid, "192.0.2.2")
    second = await _edit_plan(world, state, services, rid, "192.0.2.3")
    old_go, new_go = _go(first.answers[-1][1]), _go(second.answers[-1][1])
    assert old_go != new_go
    stale = FakeCallback(old_go)
    await admin_dns.dns_apply(stale, state, services)  # type: ignore[arg-type]
    assert world.cf.records[rid]["content"] == "192.0.2.1"
    assert stale.alerts and stale.alerts[-1] == (t("dns_expired"), True)
    await admin_dns.dns_apply(FakeCallback(new_go), state, services)  # type: ignore[arg-type]
    assert world.cf.records[rid]["content"] == "192.0.2.3"
