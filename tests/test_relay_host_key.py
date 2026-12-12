"""The relay's SSH host key is confirmed by the operator before it is pinned
(services/relays.py probe_host_key / complete / reject_host_key, docs/relay.md).

* Step 1 (the address) learns the key with a request that carries no secret and
  writes nothing: no relay, no agent, no key; the token is not sent.
* «❌ Нет» (a fingerprint that does not match the installer's): the pairing is
  cancelled and NO key is pinned — a later «Совпадает» cannot complete it.
* «✅ Совпадает» only for the fingerprint that was shown: a button of another key (a
  stale probe) completes nothing.
* A host that shows another key at the hello than at the probe is refused (the hello
  is pinned to the confirmed key).
* The screen: the fingerprint and the two buttons; «Нет» cancels and pins nothing.
"""

from __future__ import annotations

import logging
from typing import Any

import pytest

from relay_fakes import pair
from test_relay import ADMIN
from test_relay_agents import HOST_KEY, PUBLIC_HOST, RELAY_IP, TARGET, World
from test_relay_unified import Callback, Env, Msg, _buttons, _patch, _services, fsm  # noqa: F401 - _patch: the autouse fixture

from bot.handlers import admin_relays as ui
from i18n import t
from services.errors import InvalidOperation, NotFound
from services.relay_ssh import AgentReply, RelayHostKeyMismatch, host_key_fingerprint
from services.relays import AGENT_HELLO_STDIN, HOST_KEY_PROBE_REQUEST, hello_request

pytestmark = pytest.mark.timeout(60)

# The key an impostor at the relay's address shows (well-formed, another key).
OTHER_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEFCQ0RFRkdISUpLTE1OT1BRUlNUVVZXWFlaW1xdXl8g"


@pytest.fixture
async def world(tmp_path: Any) -> Any:
    w = await World(tmp_path).start()
    w.client.strict_keys = True  # a pinned call to another key is refused, as ssh does
    yield w
    await w.close()


@pytest.fixture
async def screen(tmp_path: Any) -> Any:
    """The relay screen's world (tests/test_relay_unified.py)."""
    w = await Env(tmp_path).start()
    yield w
    await w.close()


async def _issued(world: World) -> Any:
    return (await world.service.issue_new(ADMIN, name="ru2", host=PUBLIC_HOST, target_host=TARGET)).pairing


def _requests(world: World) -> list[str]:
    return [str(call["request"]).split()[0] for call in world.client.calls]


async def test_the_probe_learns_the_key_and_writes_nothing(world: World) -> None:
    pairing = await _issued(world)
    probe = await world.service.probe_host_key(ADMIN, pairing.id, f"{RELAY_IP}:2222")
    assert (probe.ssh_host, probe.ssh_port, probe.host_key) == (RELAY_IP, 2222, HOST_KEY)
    assert probe.fingerprint == host_key_fingerprint(HOST_KEY) and probe.fingerprint.endswith(" (ED25519)")
    [call] = world.client.calls
    assert call["request"] == HOST_KEY_PROBE_REQUEST and call["host_key"] is None, "TOFU, and no token in it"
    assert pairing.token not in call["request"]
    assert await world.relay_repo.count() == 0
    still = await world.repo.get_pairing(pairing.id)
    assert still is not None and still.state == "pending"
    assert "relay_pairing_host_key_seen" in world.audit.actions()


async def test_a_mismatching_fingerprint_pins_no_key(world: World) -> None:
    """THE requirement: «Нет» → the pairing is cancelled, the key is not pinned."""
    world.client.host_key = OTHER_KEY  # an impostor answers at the relay's address
    pairing = await _issued(world)
    probe = await world.service.probe_host_key(ADMIN, pairing.id, RELAY_IP)
    assert probe.host_key == OTHER_KEY and probe.fingerprint != host_key_fingerprint(HOST_KEY)

    rejected = await world.service.reject_host_key(ADMIN, pairing.id)
    assert rejected == probe
    assert "hello" not in _requests(world), "the token never went to the impostor"
    assert await world.relay_repo.count() == 0, "no relay, no agent, no key"
    closed = await world.repo.get_pairing(pairing.id)
    assert closed is not None and closed.state == "cancelled" and closed.token == ""
    assert world.service.host_key_probe(pairing.id) is None
    row = next(r for r in world.audit.rows if r["action"] == "relay_pairing_host_key_rejected")
    assert row["details"]["fingerprint"] == probe.fingerprint and row["details"]["cancelled"] is True

    # «Совпадает» pressed afterwards (an old button) completes nothing.
    with pytest.raises(NotFound):
        await world.service.complete(ADMIN, pairing.id, confirmed=probe.tag)
    assert await world.relay_repo.count() == 0 and "hello" not in _requests(world)


async def test_a_cancelled_or_expired_code_forgets_its_learned_key(world: World) -> None:
    """The key learned at step 1 lives in the bot's memory only while its pairing is
    pending: «Отменить» drops it, and so does the code's expiry (audit Z09-006)."""
    cancelled = await _issued(world)
    await world.service.probe_host_key(ADMIN, cancelled.id, RELAY_IP)
    await world.service.cancel(ADMIN, cancelled.id)
    assert world.service.host_key_probe(cancelled.id) is None

    expired = (await world.service.issue_new(ADMIN, name="ru3", host=PUBLIC_HOST, target_host=TARGET)).pairing
    await world.service.probe_host_key(ADMIN, expired.id, RELAY_IP)
    assert world.service.host_key_probe(expired.id) is not None
    world.now += 1800 + 900 + 1  # past the expiry and the completion grace
    await world.service.issue_new(ADMIN, name="ru4", host=PUBLIC_HOST, target_host=TARGET)
    assert world.service.host_key_probe(expired.id) is None


async def test_only_the_fingerprint_that_was_shown_confirms(world: World) -> None:
    pairing = await _issued(world)
    first = await world.service.probe_host_key(ADMIN, pairing.id, RELAY_IP)
    world.client.host_key = OTHER_KEY
    second = await world.service.probe_host_key(ADMIN, pairing.id, RELAY_IP)
    assert first.tag != second.tag
    # The button under the FIRST fingerprint is stale: the key waiting now is another one.
    with pytest.raises(InvalidOperation) as caught:
        await world.service.complete(ADMIN, pairing.id, confirmed=first.tag)
    assert caught.value.key == "relay_host_key_unconfirmed"
    assert await world.relay_repo.count() == 0 and "hello" not in _requests(world)
    # Without any probe there is nothing to confirm either.
    other = await world.service.issue_new(ADMIN, name="ru3", host="ru3.example.net", target_host=TARGET)
    with pytest.raises(InvalidOperation):
        await world.service.complete(ADMIN, other.pairing.id, confirmed=first.tag)


async def test_the_hello_is_pinned_to_the_confirmed_key(world: World) -> None:
    pairing = await _issued(world)
    probe = await world.service.probe_host_key(ADMIN, pairing.id, RELAY_IP)
    world.client.host_key = OTHER_KEY  # another host answers between the two steps
    with pytest.raises(RelayHostKeyMismatch):
        await world.service.complete(ADMIN, pairing.id, confirmed=probe.tag)
    hello = next(c for c in world.client.calls if str(c["request"]).startswith("hello"))
    assert hello["host_key"] == HOST_KEY, "strict, against the key the operator confirmed"
    assert await world.relay_repo.count() == 0
    # One confirmation, one attempt: the next try probes (and asks) again.
    assert world.service.host_key_probe(pairing.id) is None


async def test_the_confirmed_key_is_the_pinned_one(world: World) -> None:
    pairing = await _issued(world)
    outcome = await pair(world.service, ADMIN, pairing.id, RELAY_IP)
    relay = await world.relay_repo.get_by_id(outcome.relay.id)
    assert relay is not None and relay.agent is not None and relay.agent.host_key == HOST_KEY
    row = next(r for r in world.audit.rows if r["action"] == "relay_paired")
    assert row["details"]["fingerprint"] == host_key_fingerprint(HOST_KEY)


# ── the screen ────────────────────────────────────────────────────────────────


async def test_the_screen_shows_the_fingerprint_and_no_cancels(screen: Any) -> None:
    env = screen
    services = _services(env)
    pairing = (await env.service.issue_new(ADMIN, name="ru2", host="relay2.example.net", target_host=TARGET)).pairing
    state = fsm()
    await ui.relay_connect(Callback(f"admin:rpair:{pairing.id}:go"), state, services)  # type: ignore[arg-type]
    msg = Msg("203.0.113.50")
    await ui.relay_connect_address(msg, state, services)  # type: ignore[arg-type]
    assert host_key_fingerprint(HOST_KEY) in msg.shown and "203.0.113.50:22" in msg.shown
    confirm, reject = _buttons(msg.answers[-1].markups[-1])
    assert reject == f"admin:rpair:{pairing.id}:hk:no"

    no = Callback(reject)
    await ui.relay_host_key_reject(no, fsm(), services)  # type: ignore[arg-type]
    assert no.message.edits[-1].startswith(t("relay_host_key_rejected", fingerprint="X").split("X")[0])
    assert await env.repo.list_all() == []
    closed = await env.repo.get_pairing(pairing.id)
    assert closed is not None and closed.state == "cancelled"

    # The «Совпадает» of that screen now only says it is stale.
    late = Callback(confirm)
    await ui.relay_host_key_confirm(late, fsm(), services)  # type: ignore[arg-type]
    assert late.alerts[-1] == (t("relay_host_key_stale"), True)
    assert await env.repo.list_all() == []


# ── the token of the hello: on stdin for agent 8, in argv before (audit Z09-008) ──

TOKEN = "T" * 43


@pytest.mark.parametrize(
    ("version", "on_stdin"),
    [("8", True), ("9", True), ("12", True), (" 8 ", True), ("7", False), ("1", False), ("", False),
     ("8a", False), ("v8", False), ("9" * 7, False)],
)
def test_hello_request_puts_the_token_on_stdin_from_agent_8(version: str, on_stdin: bool) -> None:
    assert AGENT_HELLO_STDIN == 8
    request, stdin = hello_request(TOKEN, version)
    if on_stdin:
        assert (request, stdin) == ("hello", TOKEN + "\n")
    else:
        assert (request, stdin) == (f"hello {TOKEN}", None)


async def test_an_agent_8_gets_the_token_on_stdin(world: World) -> None:
    """The probe (no secret) learns the version; the hello's request has no token."""
    world.client.replies["status"] = AgentReply(3, {"ok": False, "error": "not paired yet: hello first", "agent": "8"})
    pairing = await _issued(world)
    probe = await world.service.probe_host_key(ADMIN, pairing.id, RELAY_IP)
    assert probe.agent_version == "8"
    await world.service.complete(ADMIN, pairing.id, confirmed=probe.tag)
    hello = next(c for c in world.client.calls if str(c["request"]).startswith("hello"))
    assert hello["request"] == "hello" and hello["stdin"] == pairing.token + "\n"
    assert all(pairing.token not in str(call["request"]) for call in world.client.calls)
    assert pairing.token in hello["sensitive"], "redacted from whatever the runner logs"


async def test_an_older_agent_gets_the_token_in_the_request_with_a_warning(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    """DEPRECATED path (agents before 8): their refusal carries no version."""
    pairing = await _issued(world)
    probe = await world.service.probe_host_key(ADMIN, pairing.id, RELAY_IP)
    assert probe.agent_version == ""
    with caplog.at_level(logging.WARNING, logger="services.relays"):
        await world.service.complete(ADMIN, pairing.id, confirmed=probe.tag)
    hello = next(c for c in world.client.calls if str(c["request"]).startswith("hello"))
    assert hello["request"] == f"hello {pairing.token}" and hello["stdin"] is None
    assert "не читает токен из stdin" in caplog.text and pairing.token not in caplog.text
