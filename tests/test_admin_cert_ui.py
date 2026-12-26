"""«🔐 Сертификат и DNS» (bot/handlers/admin_cert.py, services/cert.py).

Driven against the real DnsService of tests/test_fallback_mode.py (SQLite, the in-memory
Cloudflare), a fake privileged runner that answers ``vpn-bot-cert status --json`` with a
production-shaped report, and the fake wizard of tests/test_admin_wizard_handlers.py:
what the screen shows, which runs the buttons start (with which parameters), and that
the token typed into the chat is deleted at once, checked BEFORE it is stored and never
echoed back.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import InlineKeyboardMarkup
from test_admin_fallback_ui import FakeCallback, FakeMessage
from test_admin_wizard_handlers import FakeWizard
from test_fallback_mode import TOKEN, ZONE, Fallback
from test_relay import ADMIN

from bot.fsm.states import CertStates
from bot.handlers import admin_cert, admin_wizard
from bot.wizard_views import menu_keyboard
from models.dto import ShellResult
from services.cert import CertService
from utils.redact import forget_secret

pytestmark = pytest.mark.timeout(60)
NEW = "cfNEW_0123456789abcdefghijklmnopqrstuvw"


def report(*, adopted: bool = False, in_sync: bool = True) -> dict[str, Any]:
    """What vpn-bot-cert status says on the production host before / after adoption."""
    return {
        "version": 1, "reload_cmd": "/usr/local/sbin/vpn-bot-cert deploy",
        "acme": {"installed": True, "version": "3.1.1", "cron": True, "home": "/root/.acme.sh"},
        "domain": ZONE if adopted else None, "adopted": adopted, "candidate": None if adopted else ZONE, "ambiguous": [],
        "domains": [{
            "name": ZONE, "ecc": True, "names": [ZONE, f"www.{ZONE}"], "san": [ZONE, f"www.{ZONE}"],
            "keylength": "ec-256", "not_after": "2027-01-23T00:00:00Z", "days_left": 60.0, "key_ok": True,
            "reloadcmd": "/usr/local/sbin/vpn-bot-cert deploy" if adopted else "systemctl restart hysteria-server",
            "reloadcmd_kind": "ours" if adopted else "other", "real_paths": {},
            "token": {"source": "account", "fp": "deadbeef", "zone": None},
        }],
        "consumers": [
            {"name": "hysteria", "unit": "hysteria-server", "action": "restart", "installed": True, "why": "installed",
             "files": [], "in_sync": in_sync, "took_current": True, "reads_ok": True, "reads": ""},
            {"name": "nginx", "unit": "nginx", "action": "reload", "installed": True, "why": "installed",
             "files": [], "in_sync": True, "took_current": True, "reads_ok": None, "reads": ""},
            {"name": "subscription", "unit": "vpn-bot-subscription", "action": "try-restart", "installed": False,
             "why": "vpn-bot-subscription is not installed", "files": [], "in_sync": None, "took_current": None},
        ],
        "token": {"present": True, "fp": "abcd1234", "error": None},
        "problems": [] if adopted else [
            {"level": "red", "key": "reloadcmd", "text": f"{ZONE}: acme.sh's reloadcmd is 'systemctl restart hysteria-server'"},
        ],
        "verdict": "ok" if adopted else "fail",
    }


class Runner:
    def __init__(self, data: dict[str, Any]) -> None:
        self.data = data
        self.calls: list[tuple[str, list[str]]] = []

    async def run(self, helper: Path, args: list[str], **_: Any) -> ShellResult:
        self.calls.append((str(helper), list(args)))
        return ShellResult(args=tuple(args), returncode=0, stdout=json.dumps(self.data) + "\n", stderr="")


def _fsm() -> FSMContext:
    return FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=ADMIN, user_id=ADMIN))


def _callbacks(markup: InlineKeyboardMarkup) -> list[str]:
    return [str(button.callback_data) for row in markup.inline_keyboard for button in row]


@pytest.fixture(autouse=True)
def _private_chat(monkeypatch: pytest.MonkeyPatch) -> None:
    async def yes(*_: Any) -> bool:
        return True

    monkeypatch.setattr(admin_cert, "ensure_private_callback", yes)
    monkeypatch.setattr(admin_cert, "ensure_private_message", yes)
    monkeypatch.setattr(admin_wizard, "ensure_private_callback", yes)


class World:
    def __init__(self, fb: Fallback, tmp: Path, data: dict[str, Any]) -> None:
        self.fb = fb
        helper = tmp / "vpn-bot-cert"
        helper.write_text("#!/bin/sh\n", encoding="utf-8")
        self.runner = Runner(data)
        self.wizard = FakeWizard()
        self.cert = CertService(runner=self.runner, wizard=self.wizard, dns=fb.dns_service,  # type: ignore[arg-type]
                                users=fb.service.users, settings=fb.settings, helper=helper)
        self.services = SimpleNamespace(cert=self.cert, dns=fb.dns_service, wizard=self.wizard,
                                        users=fb.service.users, totp=None, settings=fb.settings)


@pytest.fixture
async def world(tmp_path: Path) -> Any:
    fb = await Fallback(tmp_path).start()
    yield World(fb, tmp_path, report())
    forget_secret(NEW)
    await fb.close()


async def test_the_screen_shows_the_certificate_its_readers_and_offers_adoption(world: World) -> None:
    cb = FakeCallback("cert:menu")
    await admin_cert.cert_menu(cb, _fsm(), world.services)  # type: ignore[arg-type]
    text, markup = cb.message.edits[-1]
    assert ZONE in text and "23.01.2027" in text and "ec-256" in text
    assert "hysteria" in text and "vpn-bot-subscription не установлен" in text and "is not installed" not in text
    assert "systemctl restart hysteria-server" in text  # the reloadcmd that reaches only a part
    data = _callbacks(markup)
    assert "cert:go:adopt" in data and "cert:go:renew" not in data and "cert:token" in data
    assert world.runner.calls == [(str(world.cert.helper), ["status", "--json"])]


async def test_an_adopted_certificate_offers_the_renewal_and_a_lay_out_when_a_copy_differs(world: World) -> None:
    world.runner.data = report(adopted=True, in_sync=False)
    cb = FakeCallback("cert:menu")
    await admin_cert.cert_menu(cb, _fsm(), world.services)  # type: ignore[arg-type]
    data = _callbacks(cb.message.edits[-1][1])
    assert "cert:go:adopt" not in data and "cert:go:renew" in data and "cert:go:deploy" in data


async def test_adopt_starts_a_cert_run_with_its_plan_on_this_message(world: World) -> None:
    cb = FakeCallback("cert:go:adopt")
    await admin_cert.cert_go(cb, _fsm(), world.services)  # type: ignore[arg-type]
    assert world.wizard.started == [("cert", {"chat_id": ADMIN, "message_id": 10})]
    assert cb.message.edits, "the run's screen replaces this one"


async def test_issue_uses_the_typed_names_and_the_zone_the_token_sees(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, Any]] = []
    original = world.wizard.start

    async def start(actor: int, mode: str, raw: Any = None, **kw: Any) -> Any:
        seen.append(dict(raw or {}))
        return await original(actor, mode, raw, **kw)

    monkeypatch.setattr(world.wizard, "start", start)
    state = _fsm()
    await state.set_state(CertStates.names)
    await admin_cert.cert_names_input(FakeMessage(f"{ZONE}, API.{ZONE}"), state, world.services)  # type: ignore[arg-type]
    await admin_cert.cert_go(FakeCallback("cert:go:issue"), _fsm(), world.services)  # type: ignore[arg-type]
    assert seen == [{"action": "issue", "names": f"{ZONE},api.{ZONE}", "zone": ZONE, "hosts": ""}]
    # The defaults again afterwards: no status here, so HYSTERIA2_SNI.
    assert world.cert.chosen_names(ADMIN, None) == [ZONE, f"*.{ZONE}"]


async def test_bad_names_are_refused_and_asked_again(world: World) -> None:
    state = _fsm()
    await state.set_state(CertStates.names)
    msg = FakeMessage("not a name!, x")
    await admin_cert.cert_names_input(msg, state, world.services)  # type: ignore[arg-type]
    assert await state.get_state() == CertStates.names.state
    assert world.cert.chosen_names(ADMIN, None) == [ZONE, f"*.{ZONE}"]  # unchanged: the defaults


async def test_a_run_is_not_started_while_another_is_active(world: World) -> None:
    from test_admin_wizard_handlers import wizard_run

    world.wizard.running = wizard_run(mode="update")
    cb = FakeCallback("cert:go:renew")
    await admin_cert.cert_go(cb, _fsm(), world.services)  # type: ignore[arg-type]
    assert world.wizard.started == [] and cb.alerts and cb.alerts[-1][1] is True


async def test_the_token_is_deleted_first_checked_before_it_is_stored_and_never_echoed(world: World) -> None:
    world.fb.token_file.delete()
    world.fb.cf.no_edit = True  # a token that can read the zone but not edit it
    state = _fsm()
    await state.set_state(CertStates.token)
    msg = FakeMessage(NEW)
    await admin_cert.cert_token_input(msg, state, world.services)  # type: ignore[arg-type]
    assert msg.deleted and not world.fb.token_file.exists()
    assert "Zone · DNS · Edit" in msg.everything() or "DNS · Edit" in msg.everything()
    world.fb.cf.no_edit = False
    msg2 = FakeMessage(NEW)
    await admin_cert.cert_token_input(msg2, state, world.services)  # type: ignore[arg-type]
    assert msg2.deleted and world.fb.token_file.load() == NEW
    assert await state.get_state() is None
    for m in (msg, msg2):
        assert NEW not in m.everything() and TOKEN not in m.everything()
    assert world.fb.dns_service.token_fingerprint() in msg2.everything()


async def test_the_wizard_menu_opens_the_certificate_screen_not_a_bare_run(world: World) -> None:
    data = _callbacks(menu_keyboard(active=None, daily=False))
    assert "cert:menu" in data and "wiz:start:cert" not in data
    cb = FakeCallback("wiz:start:cert")
    services = SimpleNamespace(wizard=world.wizard, users=world.fb.service.users, totp=None)
    await admin_wizard.wizard_start(cb, _fsm(), services)  # type: ignore[arg-type]
    assert world.wizard.started == [] and cb.alerts[-1][1] is True


async def test_a_name_in_no_zone_of_the_token_is_refused_before_a_plan(world: World) -> None:
    """vpn-bot-cert validates each name in a zone of the bot's token: a name the token sees
    no zone of is refused while the run is being built — never after the confirmation."""
    from services.errors import InvalidOperation

    for action in ("renew", "issue"):
        with pytest.raises(InvalidOperation) as caught:
            await world.cert.start(ADMIN, action, names=[ZONE, "api.example.org"])
        assert caught.value.key == "cert_err_other_zone" and "api.example.org" in str(caught.value.params["names"])
        assert caught.value.params["zone"] == ZONE
    assert world.wizard.started == []


async def test_names_in_two_zones_of_the_token_are_one_run_with_both_zones(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A certificate of a domain change between zones (its grace): issue and renew carry
    every zone of the names, in their order — vpn-bot-cert pins each zone's id."""
    seen: list[dict[str, Any]] = []
    original = world.wizard.start

    async def start(actor: int, mode: str, raw: Any = None, **kw: Any) -> Any:
        seen.append(dict(raw or {}))
        return await original(actor, mode, raw, **kw)

    monkeypatch.setattr(world.wizard, "start", start)
    world.fb.cf.zones["example.org"] = "z2"
    await world.cert.start(ADMIN, "renew", names=[ZONE, f"www.{ZONE}", "vpn.example.org"])
    await world.cert.start(ADMIN, "issue", names=["vpn.example.org", ZONE])
    assert seen == [{"action": "renew", "zone": f"{ZONE},example.org", "hosts": ""},
                    {"action": "issue", "names": f"vpn.example.org,{ZONE}", "zone": f"example.org,{ZONE}", "hosts": ""}]


async def test_a_new_token_is_checked_against_every_zone_of_the_certificate(world: World) -> None:
    """During a grace between zones the certificate's names span both: a token that cannot
    edit one of them is refused — its renewals and the bot's records there would fail."""
    world.fb.cf.zones["example.org"] = "z2"
    data = report(adopted=True)
    data["domains"][0]["names"] = [ZONE, f"www.{ZONE}", "vpn.example.org"]
    world.runner.data = data
    world.fb.cf.no_edit_zones.add("z2")
    state = _fsm()
    await state.set_state(CertStates.token)
    refused = FakeMessage(NEW)
    await admin_cert.cert_token_input(refused, state, world.services)  # type: ignore[arg-type]
    assert world.fb.token_file.load() == TOKEN, "the old token stays"
    assert "example.org" in refused.everything()
    world.fb.cf.no_edit_zones.clear()
    saved = FakeMessage(NEW)
    await admin_cert.cert_token_input(saved, state, world.services)  # type: ignore[arg-type]
    assert world.fb.token_file.load() == NEW
    assert f"{ZONE}, example.org" in saved.everything()


async def test_several_candidates_get_one_adopt_button_each(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    data = report()
    data["candidate"], data["candidates"] = None, [ZONE, f"old.{ZONE}"]
    world.runner.data = data
    cb = FakeCallback("cert:menu")
    await admin_cert.cert_menu(cb, _fsm(), world.services)  # type: ignore[arg-type]
    text, markup = cb.message.edits[-1]
    assert f"old.{ZONE}" in text
    buttons = _callbacks(markup)
    assert "cert:go:adopt" not in buttons and {"cert:adopt:0", "cert:adopt:1"} <= set(buttons)
    seen: list[dict[str, Any]] = []
    original = world.wizard.start

    async def start(actor: int, mode: str, raw: Any = None, **kw: Any) -> Any:
        seen.append(dict(raw or {}))
        return await original(actor, mode, raw, **kw)

    monkeypatch.setattr(world.wizard, "start", start)
    await admin_cert.cert_adopt_pick(FakeCallback("cert:adopt:1"), _fsm(), world.services)  # type: ignore[arg-type]
    assert seen == [{"action": "adopt", "names": f"old.{ZONE}"}]
    stale = FakeCallback("cert:adopt:7")
    await admin_cert.cert_adopt_pick(stale, _fsm(), world.services)  # type: ignore[arg-type]
    assert len(seen) == 1 and stale.alerts[-1][1] is True


async def test_every_candidate_gets_a_button_and_a_wildcard_one_can_be_adopted(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = report()
    names = [f"n{i}.{ZONE}" for i in range(9)] + [f"*.{ZONE}"]
    data["candidate"], data["candidates"] = None, names
    world.runner.data = data
    cb = FakeCallback("cert:menu")
    await admin_cert.cert_menu(cb, _fsm(), world.services)  # type: ignore[arg-type]
    assert {f"cert:adopt:{i}" for i in range(10)} <= set(_callbacks(cb.message.edits[-1][1]))
    seen: list[dict[str, Any]] = []
    original = world.wizard.start

    async def start(actor: int, mode: str, raw: Any = None, **kw: Any) -> Any:
        seen.append(dict(raw or {}))
        return await original(actor, mode, raw, **kw)

    monkeypatch.setattr(world.wizard, "start", start)
    await admin_cert.cert_adopt_pick(FakeCallback("cert:adopt:9"), _fsm(), world.services)  # type: ignore[arg-type]
    assert seen == [{"action": "adopt", "names": f"*.{ZONE}"}]


def test_the_screen_never_shows_a_credential_of_the_hosts_reloadcmd() -> None:
    """vpn-bot-cert redacts the host's own command already; the screen redacts once more
    (utils/redact) — a hand-made reloadcmd may carry a bearer token."""
    from bot.cert_views import screen_text
    from services.cert import CertStatus

    secret = "hcABCDEFGHIJKLMNOPQRSTUV0123456789"
    data = report()
    data["domains"][0]["reloadcmd"] = f"curl -H 'Authorization: Bearer {secret}' https://hc.example/ping"
    data["domains"][0]["reloadcmd_kind"] = "legacy"
    data["problems"] = [{"level": "red", "key": "reloadcmd", "text": f"reloadcmd is 'curl ... Bearer {secret}'"}]
    text = screen_text(CertStatus(raw=data), [], token_fp="abcd1234")
    assert secret not in text and "Bearer ***" in text


def test_a_reader_with_only_wrong_permissions_gets_the_redeploy_button() -> None:
    """The right pair with the wrong owner / mode: deploy repairs it in place, so the screen
    offers «📦 Разложить заново»."""
    from bot.cert_views import screen_keyboard
    from services.cert import CertStatus

    data = report(adopted=True)
    assert "cert:go:deploy" not in _callbacks(screen_keyboard(CertStatus(raw=data)))
    data["consumers"][0]["files"] = [{"path": "/etc/hysteria/key.pem", "exists": True, "same": True,
                                      "perms_ok": False, "owner": "root:root", "mode": "0644"}]
    assert CertStatus(raw=data).out_of_sync is True
    assert "cert:go:deploy" in _callbacks(screen_keyboard(CertStatus(raw=data)))


async def test_on_a_fresh_host_the_token_is_checked_against_the_names_typed_for_the_issue(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No certificate and no HYSTERIA2_SNI: the token cannot be checked against any zone
    until names are typed — then against theirs (else the token could never be set)."""
    data = report()
    data.update(domains=[], domain=None, candidate=None, candidates=[], problems=[])
    world.runner.data = data
    monkeypatch.setattr(world.cert, "settings", SimpleNamespace(hysteria2_sni=""))
    world.fb.token_file.delete()
    state = _fsm()
    await state.set_state(CertStates.token)
    first = FakeMessage(NEW)
    await admin_cert.cert_token_input(first, state, world.services)  # type: ignore[arg-type]
    assert not world.fb.token_file.exists()
    assert "✏️" in first.everything(), "the refusal says how to give a name"
    names_state = _fsm()
    await names_state.set_state(CertStates.names)
    await admin_cert.cert_names_input(FakeMessage(f"vpn.{ZONE}"), names_state, world.services)  # type: ignore[arg-type]
    second = FakeMessage(NEW)
    await admin_cert.cert_token_input(second, state, world.services)  # type: ignore[arg-type]
    assert world.fb.token_file.load() == NEW and ZONE in second.everything()


async def test_a_token_set_on_the_certificate_screen_clears_the_fallbacks_zones(world: World) -> None:
    """One zone cache for the DNS service and the fallback switch: a token rotated here
    never leaves the switch a zone id another token saw."""
    fb = world.fb
    assert fb.service._zones is fb.dns_service.zone_cache
    await fb.service.check_zone(ADMIN, ZONE)
    assert ZONE in fb.service._zones
    state = _fsm()
    await state.set_state(CertStates.token)
    await admin_cert.cert_token_input(FakeMessage(NEW), state, world.services)  # type: ignore[arg-type]
    assert fb.token_file.load() == NEW
    assert ZONE not in fb.service._zones


def test_an_adopted_certificate_another_domain_writes_over_can_be_adopted_again() -> None:
    from bot.cert_views import screen_keyboard
    from services.cert import CertStatus

    data = report(adopted=True)
    assert "cert:go:adopt" not in _callbacks(screen_keyboard(CertStatus(raw=data)))
    data["problems"] = [{"level": "red", "key": "writer", "text": "copies over the bot's"}]
    assert "cert:go:adopt" in _callbacks(screen_keyboard(CertStatus(raw=data)))
