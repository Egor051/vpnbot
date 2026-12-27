"""The screens and the buttons of a relay the bot installs (bot/relay_setup_views.py,
bot/handlers/admin_relay_setup.py, bot/relay_setup_notifier.py), over the simulated server of
tests/test_relay_setup.py: the dialog to its end, the message with the password, every stop with its
buttons, the bot's restart."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest

from test_admin_panel_structure import STALE_CATCH_ALLS, _resolve
from test_fleet import FakeBot
from test_relay import ADMIN
from test_relay_jump import HUB_IP, world
from test_relay_setup import HOST, NEW, OTHER, OWNER, PASSWORD, Bench, bench
from test_relay_unified import Callback, FakeTotp, Msg, _buttons, _Users, fsm

from bot import relay_setup_notifier as notifier
from bot import relay_setup_views as views
from bot.fsm.states import AdminRelayStates, TotpStates
from bot.handlers import admin_relay_setup as ui
from bot.handlers import admin_relays
from i18n import t, use_locale
from services import relay_setup as rs
from services.relay_operator_keys import parse_operator_key
from services.relay_setup import Setup
from services.service_text import DETAILS_OPEN

__all__ = ["bench", "world"]   # fixtures

LANGS = ("ru", "en")


class Chat(Msg):
    """A message that can be deleted and answered with a file."""

    def __init__(self, text: str = "", *, stays: bool = False) -> None:
        super().__init__(text)
        self.deleted, self.stays = False, stays
        self.files: list[tuple[Any, str]] = []

    async def delete(self) -> None:
        if self.stays:
            raise RuntimeError("message can't be deleted")
        self.deleted = True

    async def answer_document(self, document: Any, caption: str = "", **_: Any) -> None:
        self.files.append((document, caption))


def press(data: str) -> Callback:
    callback = Callback(data)
    callback.message = Chat()
    return callback


@pytest.fixture(autouse=True)
def _patch(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    async def ok(*_: Any) -> bool:
        return True

    async def edit(message: Any, text: str, reply_markup: Any = None, **_: Any) -> bool:
        message.edits.append(text)
        message.markups.append(reply_markup)
        message.edited.set()
        return True

    for module in (ui, admin_relays):
        for name, value in {"ensure_private_callback": ok, "ensure_private_message": ok, "safe_edit_message_text": edit}.items():
            monkeypatch.setattr(module, name, value)
    with use_locale("ru"):
        yield


def _services(bench: Bench, totp: FakeTotp | None = None) -> Any:
    return SimpleNamespace(users=_Users(), relays=bench.world.service, relay_setup=bench.setup, totp=totp or FakeTotp(),
                           relay_health=SimpleNamespace(last_probe=lambda _: None))


def _last(message: Msg) -> tuple[str, list[str]]:
    """The latest screen under *message*: its text and its buttons' data."""
    at = message.answers[-1] if message.answers else message
    markup = next((m for m in reversed(at.markups) if m is not None), None)
    return message.shown, [b for b in _buttons(markup) if b] if markup is not None else []


async def _now(bench: Bench) -> Setup:
    setup = await bench.setup.setup()
    assert setup is not None
    return setup


# ── the dialog ───────────────────────────────────────────────────────────────
async def _to_the_way(bench: Bench, state: Any, services: Any) -> None:
    await admin_relays.relay_add_start(press("admin:relay:add"), state, services)
    await admin_relays.relay_add_name(Msg("new1"), state, services)
    await admin_relays.relay_add_host(Msg(HOST), state, services)
    target = press("admin:relay:add:tg")
    await admin_relays.relay_add_default_target(target, state, services)
    assert await state.get_state() == AdminRelayStates.add_location.state
    assert _last(target.message)[1] == ["rset:loc:internal", "rset:loc:external", "admin:relays"]
    place = press("rset:loc:external")
    await ui.setup_location(place, state, services)
    assert _last(place.message)[1] == ["rset:way:password", "rset:way:key", "rset:way:console", "admin:relays"]


async def test_from_the_first_question_to_a_relay(bench: Bench) -> None:
    state, services = fsm(), _services(bench)
    await _to_the_way(bench, state, services)
    way = press("rset:way:password")
    await ui.setup_way(way, state, services)
    assert await state.get_state() == AdminRelayStates.setup_address.state
    address = Chat(NEW)
    await ui.setup_address(address, state, services)
    assert await state.get_state() == AdminRelayStates.setup_key.state   # the owner's key before the installation
    key = Chat(OWNER)
    await ui.setup_operator_key(key, state, services)
    setup = await _now(bench)
    text, buttons = _last(key)
    assert setup.fingerprint in text and buttons == [f"rset:1:ok:{setup.tag}", "rset:1:end"]
    trust = press(buttons[0])
    await ui.setup_trust(trust, state, services)
    assert await state.get_state() == AdminRelayStates.setup_password.state
    secret = Chat(PASSWORD)
    await ui.setup_password(secret, state, services)
    assert secret.deleted and PASSWORD not in json.dumps(await state.get_data()) and await state.get_state() is None
    plan, buttons = _last(secret)
    owner = parse_operator_key(OWNER)
    assert owner.fingerprint in plan and f"</code>, {owner.comment}" in plan and t("rsetup_plan_keys", count=1) in plan
    assert setup.fingerprint in plan and setup.fingerprint != owner.fingerprint, "where the password goes"
    assert buttons == [f"rset:1:go:{setup.plan_tag([OWNER])}", "rset:1:end"]
    go = press(buttons[0])
    await ui.setup_run(go, state, services)
    setup = await bench.over()
    assert setup.stage == rs.DONE and (setup.chat_id, setup.message_id) == (ADMIN, 10)
    data = _buttons(views.run_keyboard(setup))
    assert data[0] == f"srv:subs:{setup.relay_id}:on" and "rset:1:dns" in data and f"admin:relay:{setup.relay_id}" in data


async def test_the_consoles_line_is_what_it_was(bench: Bench) -> None:
    state, services = fsm(), _services(bench)
    await _to_the_way(bench, state, services)
    way = press("rset:way:console")
    await ui.setup_way(way, state, services)
    assert "install.sh --relay" in way.message.edits[-1] and await state.get_state() is None
    pairing, = await bench.world.repo.list_pending()
    assert await bench.setup.setup() is None and await bench.setup._places() == {str(pairing.id): "external"}


async def test_the_bots_key_is_shown_with_a_button_that_copies_it(bench: Bench) -> None:
    state, services = fsm(), _services(bench)
    await _to_the_way(bench, state, services)
    way = press("rset:way:key")
    await ui.setup_way(way, state, services)
    copy = way.message.markups[-1].inline_keyboard[0][0].copy_text
    assert copy.text == bench.setup.public_key() and copy.text in way.message.edits[-1]


async def test_an_address_nobody_reaches_is_the_same_question_with_its_buttons(bench: Bench) -> None:
    state, services = fsm(), _services(bench)
    setup = await bench.setup.begin(ADMIN, name="new1", host=HOST, target="vpn.example.com", location="external", way=rs.PASSWORD)
    await state.set_state(AdminRelayStates.setup_address)
    await state.update_data(relay_setup=setup.id)
    bench.way = None
    address = Chat(NEW)
    await ui.setup_address(address, state, services)
    assert _last(address)[1] == ["rset:1:again", "rset:1:addr", "rset:1:end"]
    known = Chat(HUB_IP)
    await ui.setup_address(known, state, services)
    assert "he1" in known.shown and setup.stage == rs.ADDRESS
    bench.way = 0
    again = press("rset:1:port:2222")
    await ui.setup_address_again(again, state, services)
    assert setup.ssh_port == 2222 and setup.stage == rs.OPERATOR


async def test_a_private_key_is_taken_off_the_chat(bench: Bench) -> None:
    state, services = fsm(), _services(bench)
    setup = await bench.setup.begin(ADMIN, name="new1", host=HOST, target="vpn.example.com", location="external", way=rs.KEY)
    await bench.setup.address(ADMIN, setup.id, NEW)
    await state.set_state(AdminRelayStates.setup_key)
    await state.update_data(relay_setup=setup.id)
    message = Chat("-----BEGIN OPENSSH PRIVATE KEY-----\nAAAA\n-----END OPENSSH PRIVATE KEY-----")
    await ui.setup_operator_key(message, state, services)
    assert message.deleted and setup.stage == rs.OPERATOR and await state.get_state() == AdminRelayStates.setup_key.state


async def test_the_owners_key_is_kept_only_after_a_fresh_code(bench: Bench) -> None:
    """It gets into root's authorized_keys on every relay paired later: a session without the code must not leave one."""
    totp = FakeTotp(enabled=True)
    state, services = fsm(), _services(bench, totp)
    setup = await bench.setup.begin(ADMIN, name="new1", host=HOST, target="vpn.example.com", location="external", way=rs.KEY)
    await bench.setup.address(ADMIN, setup.id, NEW)
    opened = press("rset:open")
    await ui.setup_open(opened, state, services)
    assert await state.get_state() == TotpStates.gate_code.state and "SSH" in opened.message.shown
    # The question was open already when the five minutes ran out.
    await state.set_state(AdminRelayStates.setup_key)
    await state.update_data(relay_setup=setup.id)
    typed = Chat(OWNER)
    await ui.setup_operator_key(typed, state, services)
    assert _last(typed) == (t("relay_reauth"), ["rset:open"]) and await state.get_state() is None
    assert setup.stage == rs.OPERATOR and await bench.world.service.operator_keys(ADMIN) == []
    totp.elevated = True
    await ui.setup_open(press("rset:open"), state, services)
    assert await state.get_state() == AdminRelayStates.setup_key.state
    await ui.setup_operator_key(Chat(OWNER), state, services)
    assert len(await bench.world.service.operator_keys(ADMIN)) == 1 and (await _now(bench)).stage != rs.OPERATOR


# ── the message with the password ────────────────────────────────────────────
@pytest.mark.parametrize("trouble", ["not-an-admin", "stale", "empty"])
async def test_it_is_deleted_whatever_comes_of_it(bench: Bench, trouble: str, caplog: pytest.LogCaptureFixture) -> None:
    state, services = fsm(), _services(bench)
    await state.set_state(AdminRelayStates.setup_password)
    await state.update_data(relay_setup=7)
    message = Chat("" if trouble == "empty" else PASSWORD)
    if trouble == "not-an-admin":
        message.from_user = SimpleNamespace(id=ADMIN + 1)
    await ui.setup_password(message, state, services)
    assert message.deleted and message.answers and PASSWORD not in caplog.text
    assert all(PASSWORD not in answer.body for answer in message.answers)


async def test_one_that_cannot_be_deleted_is_said(bench: Bench) -> None:
    setup = await bench.ready(password="another")
    setup.stage = rs.SECRET
    state = fsm()
    await state.set_state(AdminRelayStates.setup_password)
    await state.update_data(relay_setup=setup.id)
    message = Chat(PASSWORD, stays=True)
    await ui.setup_password(message, state, _services(bench))
    assert message.answers[0].body == t("rsetup_password_by_hand") and setup.stage == rs.PLAN


async def test_with_a_stale_code_another_password_waits_for_the_plan(bench: Bench) -> None:
    bench.server.password = "another"
    setup = await bench.installed()
    totp = FakeTotp(enabled=True)
    services, state = _services(bench, totp), fsm()
    await bench.setup.another_password(ADMIN, setup.id)
    await state.set_state(AdminRelayStates.setup_password)
    await state.update_data(relay_setup=setup.id)
    message = Chat("another")
    await ui.setup_password(message, state, services)
    plan, (button, _) = _last(message)
    assert setup.stage == rs.PLAN and button == f"rset:1:go:{setup.plan_tag([OWNER])}" and bench.server.did("preflight") == 1
    assert t("rsetup_plan_keys_changed") not in plan
    go = press(button)
    await ui.setup_run(go, state, services)   # asks for the code first
    assert (await state.get_state() or "").startswith("TotpStates:") and setup.stage == rs.PLAN
    totp.elevated = True
    await ui.setup_run(go, state, services)
    assert (await bench.over()).stage == rs.DONE


async def test_a_plan_with_other_keys_is_shown_anew(bench: Bench) -> None:
    services, state = _services(bench), fsm()
    setup = await bench.ready()
    stale = press(f"rset:1:go:{setup.plan_tag([OWNER])}")
    await bench.world.service.keep_operator_key(ADMIN, parse_operator_key(OTHER.replace("stranger", "<b>stranger")))
    await ui.setup_run(stale, state, services)
    setup, (plan, buttons) = await _now(bench), _last(stale.message)
    assert (setup.stage, bench.server.did("preflight")) == (rs.PLAN, 0)
    assert "&lt;b&gt;stranger" in plan and parse_operator_key(OTHER).fingerprint in plan and buttons[0] != stale.data
    # Confirmed, and changed once more before the bot could go on.
    setup.confirmed, setup.keys, setup.agreed = True, [OWNER], setup.server
    now = views.question(setup, "", await bench.setup.plan_keys(ADMIN))[0]
    assert t("rsetup_plan_keys_changed") in now and t("rsetup_plan_server_changed") not in now
    setup.agreed = "192.0.2.77:22 another"
    assert t("rsetup_plan_server_changed") in views.question(setup, "", await bench.setup.plan_keys(ADMIN))[0]


async def test_the_end_without_a_firewall_is_the_admins_own_word(bench: Bench) -> None:
    services, state = _services(bench), fsm()
    bench.server.runs, bench.server.ufw_returns = [{"state": "failed", "code": "step_files", "rolled_back": "yes"}], False
    await bench.installed()
    for data, stage, offered in (("rset:1:end", rs.STOPPED, ["rset:1:end", "rset:1:end:any"]), ("rset:1:con", rs.STOPPED, ["rset:1:end", "rset:1:end:any"]),
                                 ("rset:1:end:any", rs.ENDED, ["admin:relays", "notice:ok"])):
        button = press(data)
        await (ui.setup_console if data.endswith("con") else ui.setup_end)(button, state, services)
        text, buttons = _last(button.message)
        assert (await _now(bench)).stage == stage and buttons == offered
        assert t("rsetup_ended_no_ufw" if stage == rs.ENDED else "rsetup_left_no_ufw") in text


async def test_the_end_without_a_firewall_needs_the_code(bench: Bench) -> None:
    """The plain end puts the firewall back and asks for none; without it the server stays open."""
    totp = FakeTotp(enabled=True)
    services, state = _services(bench, totp), fsm()
    bench.server.runs, bench.server.ufw_returns = [{"state": "failed", "code": "step_files", "rolled_back": "yes"}], False
    await bench.installed()
    await ui.setup_end(press("rset:1:end"), state, services)
    assert (await _now(bench)).stage == rs.STOPPED and await state.get_state() is None
    asked = bench.server.did("setup-clean-anyway")
    anyway = press("rset:1:end:any")
    await ui.setup_end(anyway, state, services)
    assert (await state.get_state() or "").startswith("TotpStates:")
    assert (await _now(bench)).stage == rs.STOPPED and bench.server.did("setup-clean-anyway") == asked == 0
    totp.elevated = True
    await ui.setup_end(anyway, state, services)
    assert (await _now(bench)).stage == rs.ENDED and bench.server.did("setup-clean-anyway") == 1


# ── after a stop ─────────────────────────────────────────────────────────────
async def test_the_buttons_of_a_stop(bench: Bench) -> None:
    bench.server.runs = [{"state": "failed", "code": "step_files", "text": "код 1", "rolled_back": "yes"}]
    setup = await bench.installed()
    services, state = _services(bench), fsm()
    assert _buttons(views.run_keyboard(setup)) == ["rset:1:on", "rset:1:log", "rset:1:end"]
    log = press("rset:1:log")
    await ui.setup_log(log, services)
    document, caption = log.message.files[0]
    assert document.data == b"the end of the log" and document.filename == "relay-new1-install.log" and "new1" in caption
    bench.server.runs = [{"state": "ok"}]
    await ui.setup_run(press("rset:1:on"), state, services)
    assert (await bench.over()).stage == rs.DONE


async def test_the_console_instead_ends_this_one(bench: Bench) -> None:
    bench.server.password = "another"
    await bench.installed()
    console = press("rset:1:con")
    await ui.setup_console(console, fsm(), _services(bench))
    assert "install.sh --relay" in console.message.edits[-1]
    assert await bench.setup.current() is None and len(await bench.world.repo.list_pending()) == 1


async def test_the_list_leads_back_to_it(bench: Bench) -> None:
    services, state = _services(bench), fsm()
    setup = await bench.ready()
    await bench.go(setup)
    await bench.over()
    bench.setup._setup.stage = rs.STOPPED   # type: ignore[union-attr]
    _, markup = await admin_relays._list_screen(services, ADMIN)
    assert "rset:open" in _buttons(markup) and not any(b.startswith("admin:rpair:") for b in _buttons(markup))
    await ui.setup_open(press("rset:open"), state, services)
    assert (setup.chat_id, setup.message_id) == (ADMIN, 10)   # the run moved into this message
    ended = press("rset:1:end")
    await ui.setup_end(ended, state, services)
    _, markup = await admin_relays._list_screen(services, ADMIN)
    assert "rset:open" not in _buttons(markup)


async def test_the_buttons_of_the_report(bench: Bench) -> None:
    await bench.installed()
    services, dns = _services(bench), press("rset:1:dns")
    await ui.setup_finish(dns, fsm(), services)
    assert bench.dns.wrote and t("rsetup_name_fixed", host=HOST, ip=NEW) in dns.message.edits[-1]
    assert "rset:1:dns" not in _buttons(dns.message.markups[-1])


# ── every stage and every stop has a text and buttons that work ──────────────
def _setup(**kw: Any) -> Setup:
    values: dict[str, Any] = {"ssh_host": NEW, "ssh_port": 22, "host_key": "ssh-ed25519 " + OWNER.split()[1], "relay_id": None, **kw}
    return Setup(id=1, actor=ADMIN, name="new<1>", host=HOST, target="vpn.example.com", location="external", way=values.pop("way", rs.PASSWORD), **values)


STOPS = [*views.CODES, *(f"step_{one}" for one in views.INSTALL_STEPS), *views._SSH, "problems", "relay_agent_refused", ""]


@pytest.mark.parametrize("lang", LANGS)
def test_every_stop_says_what_happened_what_the_server_is_like_and_what_to_press(lang: str) -> None:
    with use_locale(lang):
        for way in rs.WAYS:
            for why in STOPS:
                setup = _setup(stage=rs.STOPPED, why=why, way=way, detail="nft: exit 1", left=rs.ROLLED_BACK, args={"found": "Debian <12>"})
                title, steps, footer = views.run_view(setup)
                assert "new&lt;1&gt;" in title and "Debian <12>" not in footer and "{" not in footer, why
                assert t("rsetup_left_rolled_back") in footer
                if why in views._WORDS:
                    assert "nft: exit 1" in footer and DETAILS_OPEN in footer, why
                buttons = _buttons(views.run_keyboard(setup))
                assert len(buttons) >= 2 and buttons[-1] == "rset:1:end", why
                assert steps[0].state == "fail" and len(footer) < 3000


@pytest.mark.parametrize("why", ["relay_ssh_bad_password", "relay_ssh_password_disabled", "relay_ssh_password_expired", "relay_ssh_root_disabled",
                                 "relay_ssh_host_key_changed", "problems", "password", "keys"])
def test_a_stop_offers_what_helps(why: str) -> None:
    offered = {
        "relay_ssh_bad_password": ["pw", "re:key", "con"], "relay_ssh_password_disabled": ["re:key", "con"],
        "relay_ssh_password_expired": ["pw", "re:key", "con"], "relay_ssh_root_disabled": ["on", "re:key", "con"],
        "relay_ssh_host_key_changed": ["re:password"], "problems": ["ufw", "on"], "password": ["pw"], "keys": ["on"]}
    setup = _setup(stage=rs.STOPPED, why=why, problems=[{"code": "ufw", "args": {"rules": "ufw allow 22/tcp"}}])
    assert _buttons(views.run_keyboard(setup)) == [f"rset:1:{one}" for one in [*offered[why], "end"]]
    if why == "relay_ssh_password_expired":   # by the bot's key: another password is no way on
        setup.way = rs.KEY
        assert _buttons(views.run_keyboard(setup)) == [f"rset:1:{one}" for one in ("on", "re:password", "con", "end")]


@pytest.mark.parametrize("lang", LANGS)
def test_every_question_and_every_report_is_drawn(lang: str) -> None:
    with use_locale(lang):
        for way in rs.WAYS:
            for stage in (rs.ADDRESS, rs.OPERATOR, rs.HOST_KEY, rs.SECRET, rs.PLAN):
                text, markup = views.question(_setup(stage=stage, way=way), "ssh-ed25519 AAAA bot")
                assert "{" not in text and _buttons(markup)[-1] == "rset:1:end"
        assert "rset:1:look" in _buttons(views.question(_setup(stage=rs.HOST_KEY, host_key=""), "")[1])
        for tcp, udp, shell, names, failed in (
            (True, True, False, None, {}), (True, False, True, [], {"keyonly": "sshd -t"}), (False, True, None, ["192.0.2.1"], {"harden": "nft"}),
        ):
            setup = _setup(stage=rs.DONE, done=list(rs.STEPS), relay_id=4, tcp=tcp, udp=udp, shell=shell, names=names, failed=failed, ip=NEW,
                           zone=names == [], renewed="lost" if shell is None else "")
            _, steps, footer = views.run_view(setup)
            assert "{" not in footer and [s.key for s in steps if s.state == "fail"] == list(failed)
            assert all(why in footer for why in failed.values())
            buttons = _buttons(views.run_keyboard(setup))
            assert ("rset:1:kl" in buttons) is ("keyonly" in failed) and ("rhard:go:4" in buttons) is ("harden" in failed)
            assert ("rset:1:dns" in buttons) is (names == [])
        for left in (rs.UNTOUCHED, rs.ROLLED_BACK, rs.NOT_ROLLED_BACK, rs.INSTALLED, rs.UNKNOWN, rs.NO_UFW):
            assert "{" not in views.run_view(_setup(stage=rs.ENDED, left=left))[2]


def test_every_step_of_the_run_has_its_words() -> None:
    for doing in views._SUB:
        _, steps, footer = views.run_view(_setup(stage=rs.RUN, doing=doing))
        assert steps[0].state == "run" and steps[0].note and footer == t("rsetup_run_note")
    assert views.run_keyboard(_setup(stage=rs.RUN)).inline_keyboard == []


def test_every_button_reaches_its_handler() -> None:
    markups = [views.run_keyboard(_setup(stage=rs.STOPPED, why=why, way=way, keyed=keyed, done=["login", "prepare"] if keyed else [],
                                         problems=[{"code": "ufw", "args": {}}]))
               for why in STOPS for way in rs.WAYS for keyed in (True, False)]
    markups += [views.question(_setup(stage=stage), "k")[1] for stage in (rs.ADDRESS, rs.OPERATOR, rs.HOST_KEY, rs.SECRET, rs.PLAN)]
    markups.append(views.run_keyboard(_setup(stage=rs.DONE, relay_id=4, names=[], zone=True, ip=NEW, failed={"keyonly": "x", "harden": "x"})))
    data = {one for markup in markups for one in _buttons(markup) if one and one.startswith("rset:")} | {"rset:open"}
    assert {re.sub(r"[0-9a-f]{16}|\d+", "N", one) for one in data} >= {
        "rset:N:on", "rset:N:pw", "rset:N:go:N", "rset:N:end", "rset:N:end:any", "rset:N:log", "rset:N:con", "rset:N:ufw", "rset:N:dns", "rset:N:kl"}
    assert not [one for one in data if _resolve(one, None) in STALE_CATCH_ALLS]
    for one, state in (("rset:loc:external", AdminRelayStates.add_location), ("rset:way:key", AdminRelayStates.add_way)):
        assert _resolve(one, state.state) not in STALE_CATCH_ALLS


# ── the notifier and the restart ─────────────────────────────────────────────
class Memory:
    """The dispatcher's part the restart needs."""

    def __init__(self) -> None:
        self.context = fsm()
        self.fsm = self

    def get_context(self, **_: Any) -> Any:
        return self.context


@pytest.mark.parametrize(("stage", "typed"), [(rs.ADDRESS, AdminRelayStates.setup_address), (rs.SECRET, AdminRelayStates.setup_password), (rs.PLAN, None)],
                         ids=["address", "password", "plan"])
async def test_a_question_waits_on_after_the_restart(bench: Bench, monkeypatch: pytest.MonkeyPatch, stage: str, typed: Any) -> None:
    swept: list[bool] = []
    monkeypatch.setattr(notifier, "sweep", lambda: swept.append(True))
    setup = await bench.ready()
    setup.stage = stage
    await bench.setup._save()
    dp = Memory()
    await notifier.restore_setup(dp, object(), bench.boot())  # type: ignore[arg-type]
    assert swept == [True] and await dp.context.get_state() == (typed.state if typed is not None else None)
    if typed is not None:
        assert (await dp.context.get_data())["relay_setup"] == setup.id
    if stage == rs.SECRET:   # a password sent now is deleted like one sent before
        message = Chat(PASSWORD)
        await ui.setup_password(message, dp.context, _services(bench))
        assert message.deleted and (await _now(bench)).stage == rs.PLAN


async def test_the_runs_message_and_the_new_password(bench: Bench) -> None:
    await bench.ready()
    bot = FakeBot()
    screen = notifier.TelegramSetupScreen(bot, bench.setup)  # type: ignore[arg-type]
    setup = await _now(bench)
    setup.stage, setup.chat_id, setup.message_id = rs.STOPPED, ADMIN, 50
    setup.why = "password"
    await screen.show(setup, True)
    assert t("rsetup_password") in bot.edits[-1][2]
    await screen.hand_over(setup, "Fresh<1>")
    assert "Fresh&lt;1&gt;" in bot.texts()[-1]
