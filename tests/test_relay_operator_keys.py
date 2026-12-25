"""«🔑 Добавить мой SSH-ключ» (docs/relay.md «Adding your SSH key»).

1. **One rule, two sides.** services/relay_operator_keys.py (the bot, first) and the
   agent's ``parse_operator_key`` (the relay, again) accept and refuse the same lines for
   the same reason; their constants are the same.
2. **The agent** (``authorized-key-add``, v10): the key on stdin, ssh-keygen's fingerprint,
   appended once (atomic, 0600, ~/.ssh 0700), every other line byte-identical; refused —
   and nothing written — for options, a short RSA, a key behind command=, two lines, a
   key ssh-keygen does not accept, an unpaired relay.
3. **The service**: the request with the key on stdin, the key kept in the bot's settings
   (bounded, no duplicates), the agent's refusals mapped, an older agent named; «на все
   relay»; the kept keys pushed at the pairing before the first status is told.
4. **The panel**: the card's button, the prompt, the result with «📤 Применить ко всем
   relay», a private key taken off the chat.

Keys are made with ``cryptography`` (a dependency of the bot already) — ed25519 and
ECDSA generated, RSA built from numbers (no prime search: cheap on one CPU). The relay's
``ssh-keygen`` is a stub that prints what OpenSSH prints.
"""

from __future__ import annotations

import asyncio
import base64
import functools
import hashlib
import json
import random
import re
import stat
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from i18n import t
from services.errors import InvalidOperation
from services.relay_operator_keys import (
    KEY_REASONS,
    MAX_KEY_COMMENT,
    MAX_KEY_LINE,
    OPERATOR_KEY_TYPES,
    PRIVATE_KEY_MARKERS,
    OPERATOR_KEYS_MAX,
    RSA_MAX_BITS,
    RSA_MIN_BITS,
    OperatorKey,
    kept_keys,
    parse_operator_key,
    refusal_reason,
    with_key,
)
from test_vpn_relay_agent import AGENT, KEY_LINE, OPERATOR_LINE, Host, agent

pytestmark = pytest.mark.timeout(90)


# --------------------------------------------------------------------------- #
# Keys
# --------------------------------------------------------------------------- #
def _openssh(public: Any) -> str:
    return str(public.public_bytes(Encoding.OpenSSH, PublicFormat.OpenSSH).decode("ascii"))


@functools.cache
def ed25519_key() -> str:
    return _openssh(ed25519.Ed25519PrivateKey.generate().public_key())


@functools.cache
def other_ed25519_key() -> str:
    return _openssh(ed25519.Ed25519PrivateKey.generate().public_key())


@functools.cache
def ecdsa_key(bits: int) -> str:
    curve = {256: ec.SECP256R1(), 384: ec.SECP384R1(), 521: ec.SECP521R1()}[bits]
    return _openssh(ec.generate_private_key(curve).public_key())


@functools.cache
def rsa_key(bits: int) -> str:
    """An RSA public key of exactly *bits* bits, from numbers (a format check only)."""
    rng = random.Random(bits)  # noqa: S311 - not a secret, a fixed test modulus
    modulus = rng.getrandbits(bits) | (1 << (bits - 1)) | 1
    return _openssh(rsa.RSAPublicNumbers(65537, modulus).public_key())


def _blob(line: str) -> str:
    return line.split()[1]


def _with_extra_bytes(line: str) -> str:
    kind, blob = line.split()[:2]
    return f"{kind} {base64.b64encode(base64.b64decode(blob) + b'xx').decode()}"


def _ssh_dss() -> str:
    body = b"".join(len(p).to_bytes(4, "big") + p for p in (b"ssh-dss", b"\x01", b"\x02", b"\x03", b"\x04"))
    return f"ssh-dss {base64.b64encode(body).decode()}"


# --------------------------------------------------------------------------- #
# 1. One rule, two sides
# --------------------------------------------------------------------------- #
def _pem(kind: str, body: str) -> str:
    """A private key as pasted from a file: header, body lines, footer (put together here,
    so no whole key block stands in the source)."""
    dashes = "-" * 5
    return f"{dashes}BEGIN {kind}PRIVATE KEY{dashes}\n{body}{dashes}END {kind}PRIVATE KEY{dashes}\n"


# Not a key: the shape of one (the base64 is filler).
_PRIVATE_WHOLE = _pem("OPENSSH ", "b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAABAAAAMwAAAAtzc2gtZW\n" * 5)


CASES: dict[str, tuple[Any, str | None]] = {
    "ed25519": (lambda: ed25519_key() + " me@laptop", None),
    "ed25519 bare": (ed25519_key, None),
    "ed25519 line end": (lambda: ed25519_key() + " me\n", None),
    "ed25519 CRLF": (lambda: ed25519_key() + " me\r\n", None),
    "ed25519 spaces around": (lambda: "  " + ed25519_key() + "   me  ", None),
    "ed25519 unicode comment": (lambda: ed25519_key() + " админ@ноутбук", None),
    "ecdsa 256": (lambda: ecdsa_key(256) + " e", None),
    "ecdsa 384": (lambda: ecdsa_key(384), None),
    "ecdsa 521": (lambda: ecdsa_key(521), None),
    "rsa 3072": (lambda: rsa_key(3072) + " old", None),
    "rsa 4096": (lambda: rsa_key(4096), None),
    "rsa 2048": (lambda: rsa_key(2048), "rsa_short"),
    "rsa 1024": (lambda: rsa_key(1024), "rsa_short"),
    "command option": (lambda: 'command="/bin/sh" ' + ed25519_key(), "options"),
    "restrict": (lambda: "restrict " + ed25519_key(), "options"),
    "from with spaces": (lambda: 'no-pty,from="10.0.0.1, 10.0.0.2" ' + ed25519_key(), "options"),
    "ssh-dss": (_ssh_dss, "type"),
    "sk key": (lambda: "sk-ssh-ed25519@openssh.com AAAAGnNrLXNzaC1lZDI1NTE5QG9wZW5zc2guY29t", "type"),
    "certificate": (lambda: "ssh-ed25519-cert-v01@openssh.com AAAA", "type"),
    "words": (lambda: "hello world", "format"),
    "type only": (lambda: "ssh-ed25519", "format"),
    "not base64": (lambda: "ssh-ed25519 !!!!", "format"),
    "base64 of nothing": (lambda: "ssh-ed25519 AAAA", "format"),
    "wrong type inside": (lambda: "ssh-ed25519 " + _blob(ecdsa_key(256)), "format"),
    "wrong curve inside": (lambda: "ecdsa-sha2-nistp384 " + _blob(ecdsa_key(256)), "format"),
    "extra bytes": (lambda: _with_extra_bytes(ed25519_key()), "format"),
    "control in comment": (lambda: ed25519_key() + " a\x07b", "format"),
    "long comment": (lambda: ed25519_key() + " " + "c" * (MAX_KEY_COMMENT + 1), "format"),
    "two lines": (lambda: ed25519_key() + "\n" + other_ed25519_key(), "one_line"),
    "empty": (lambda: "", "one_line"),
    "blank": (lambda: "   \n", "one_line"),
    "nul": (lambda: ed25519_key() + " a\x00", "one_line"),
    "private key": (lambda: "-----BEGIN OPENSSH PRIVATE KEY-----", "private"),
    # A whole private key is many lines: still «private» (the bot deletes only those).
    "private key, whole": (lambda: _PRIVATE_WHOLE, "private"),
    "PEM private key, whole": (lambda: _pem("RSA ", "MIIEowIBAAKCAQEA\n" * 3), "private"),
    "PuTTY key": (lambda: "PuTTY-User-Key-File-3: ssh-ed25519\nEncryption: none\nPrivate-Lines: 1\nAAAA\n",
                  "private"),
}


def _bot_reason(line: str) -> str | None:
    try:
        parse_operator_key(line)
    except InvalidOperation as exc:
        reason = refusal_reason(exc)
        assert reason is not None, exc.key
        return reason
    return None


def _agent_reason(line: str) -> str | None:
    try:
        agent.parse_operator_key(line)
    except agent.Refused as exc:
        return str(exc.extra["authorized_key"]["refused"])
    return None


@pytest.mark.parametrize("name", sorted(CASES))
def test_the_bot_and_the_agent_decide_the_same(name: str) -> None:
    make, want = CASES[name]
    line = make()
    assert _bot_reason(line) == want
    assert _agent_reason(line) == want


@pytest.mark.parametrize("name", sorted(n for n, (_, want) in CASES.items() if want is None))
def test_both_sides_write_the_same_line_and_count_the_same(name: str) -> None:
    line = CASES[name][0]()
    bot = parse_operator_key(line)
    relay = agent.parse_operator_key(line)
    assert bot.line == relay["line"] and bot.bits == relay["bits"] and bot.comment == relay["comment"]
    assert bot.fingerprint == agent.key_sha256(bot.blob)
    assert "\n" not in bot.line and "\r" not in bot.line


def test_the_point_of_an_ecdsa_key_is_checked() -> None:
    """Not on the curve: the bot refuses it at once; the agent leaves that to ssh-keygen."""
    kind, blob = ecdsa_key(256).split()
    raw = bytearray(base64.b64decode(blob))
    raw[-1] ^= 0x01
    line = f"{kind} {base64.b64encode(bytes(raw)).decode()}"
    assert _bot_reason(line) == "format"


def test_the_constants_are_the_agents() -> None:
    assert agent.OPERATOR_KEY_TYPES == OPERATOR_KEY_TYPES
    assert (agent.RSA_MIN_BITS, agent.RSA_MAX_BITS, agent.MAX_KEY_COMMENT) == (RSA_MIN_BITS, RSA_MAX_BITS, MAX_KEY_COMMENT)
    assert agent.MAX_KEY_STDIN == MAX_KEY_LINE
    assert agent.PRIVATE_KEY_MARKERS == PRIVATE_KEY_MARKERS
    said = set(re.findall(r'_key_refused\("([a-z_]+)"', AGENT.read_text(encoding="utf-8")))
    assert said == set(KEY_REASONS)


@pytest.mark.parametrize("reason", KEY_REASONS)
def test_every_reason_has_a_message(reason: str) -> None:
    from i18n import _CATALOGS
    for catalog in _CATALOGS.values():
        assert f"relay_ssh_key_{reason}" in catalog


def test_kept_keys_are_bounded_and_without_duplicates() -> None:
    keys: list[OperatorKey] = []
    first = parse_operator_key(ed25519_key())
    keys = with_key(keys, first)
    keys = with_key(keys, parse_operator_key(ed25519_key() + " renamed"))
    assert len(keys) == 1 and keys[0].comment == "renamed"
    for bits in (256, 384, 521):
        keys = with_key(keys, parse_operator_key(ecdsa_key(bits)))
    for bits in (3072, 3080, 3088, 3096, 3104, 3112):
        keys = with_key(keys, parse_operator_key(rsa_key(bits)))
    assert len(keys) == OPERATOR_KEYS_MAX and keys[0].type == "ecdsa-sha2-nistp384", "the two oldest went"
    assert kept_keys([k.line for k in keys] + ["garbage", "restrict " + ed25519_key()]) == keys
    assert kept_keys(["garbage", keys[0].line, keys[0].line]) == [keys[0]]


def test_a_tag_names_one_key() -> None:
    a, b = parse_operator_key(ed25519_key()), parse_operator_key(other_ed25519_key())
    assert re.fullmatch(r"[0-9a-f]{10}", a.tag) and a.tag != b.tag


# --------------------------------------------------------------------------- #
# 2. The agent
# --------------------------------------------------------------------------- #
KEYGEN = r'''
import base64, hashlib, os, sys
if os.path.exists(@REFUSE@):
    sys.stderr.write("{} is not a public key file.\n".format(sys.argv[-1]))
    sys.exit(255)
kind, blob, *rest = open(sys.argv[-1], encoding="utf-8").read().strip().split(None, 2)
raw = base64.b64decode(blob)
parts, at = [], 0
while at < len(raw):
    size = int.from_bytes(raw[at:at + 4], "big")
    parts.append(raw[at + 4:at + 4 + size])
    at += 4 + size
if kind == "ssh-ed25519":
    bits, label = 256, "ED25519"
elif kind == "ssh-rsa":
    bits, label = int.from_bytes(parts[2], "big").bit_length(), "RSA"
else:
    bits, label = int(kind[-3:]), "ECDSA"
fp = base64.b64encode(hashlib.sha256(raw).digest()).decode().rstrip("=")
print("{} SHA256:{} {} ({})".format(bits, fp, rest[0] if rest else "no comment", label))
'''


@pytest.fixture
def relay(tmp_path: Path) -> Host:
    host = Host(tmp_path)
    host.pair(paired=True)
    script = tmp_path / "keygen.py"
    script.write_text(KEYGEN.replace("@REFUSE@", repr(str(tmp_path / "keygen-refuse"))), encoding="utf-8")
    original = host.stubs

    def stubs() -> None:
        original()
        host.stub("ssh-keygen", f'exec "{sys.executable}" -I "{script}" "$@"\n')

    host.stubs = stubs  # type: ignore[method-assign]
    return host


def _keygen_calls(host: Host) -> list[str]:
    return [c for c in host.calls() if c.startswith("ssh-keygen ")]


def test_the_agent_adds_the_key_once(relay: Host) -> None:
    before = relay.keys.read_bytes()
    line = ed25519_key() + " me@laptop"
    rc, payload = relay.run("authorized-key-add", stdin=line + "\n")
    assert rc == 0, payload
    key = parse_operator_key(line)
    assert payload["authorized_key"] == {"added": True, "fingerprint": key.fingerprint, "type": "ED25519",
                                         "bits": 256, "comment": "me@laptop"}
    assert payload["personal_keys"] == 2 and payload["agent"] == agent.AGENT_VERSION
    assert relay.keys.read_bytes() == before + (line + "\n").encode()
    assert stat.S_IMODE(relay.keys.stat().st_mode) == 0o600
    assert _keygen_calls(relay) and "-E sha256 -f" in _keygen_calls(relay)[0]
    assert not [p.name for p in relay.keys.parent.iterdir() if p.name.startswith(".")], "no temp file left"
    rc, payload = relay.run("authorized-key-add", stdin=line + "\n")
    assert rc == 0 and payload["authorized_key"]["added"] is False and payload["personal_keys"] == 2
    assert relay.keys.read_bytes() == before + (line + "\n").encode(), "not twice"


@pytest.mark.parametrize("bits", [256, 384, 521])
def test_the_agent_takes_ecdsa(relay: Host, bits: int) -> None:
    rc, payload = relay.run("authorized-key-add", stdin=ecdsa_key(bits) + "\n")
    assert rc == 0 and payload["authorized_key"]["bits"] == bits and payload["authorized_key"]["type"] == "ECDSA"


def test_the_agent_takes_a_long_rsa(relay: Host) -> None:
    rc, payload = relay.run("authorized-key-add", stdin=rsa_key(4096) + "\n")
    assert rc == 0 and payload["authorized_key"]["bits"] == 4096


def test_a_file_without_a_last_line_end_gets_one(relay: Host) -> None:
    relay.keys.write_text(KEY_LINE + "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOPER no-newline", encoding="utf-8")
    rc, payload = relay.run("authorized-key-add", stdin=ed25519_key())
    assert rc == 0, payload
    assert relay.keys.read_text(encoding="utf-8").endswith("no-newline\n" + ed25519_key() + "\n")


def test_the_ssh_dir_is_closed_to_others(relay: Host) -> None:
    relay.keys.parent.chmod(0o755)
    relay.keys.chmod(0o644)
    rc, _ = relay.run("authorized-key-add", stdin=ed25519_key())
    assert rc == 0
    assert stat.S_IMODE(relay.keys.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(relay.keys.stat().st_mode) == 0o600


@pytest.mark.parametrize(
    ("stdin", "reason"),
    [
        pytest.param(lambda: 'command="/bin/sh" ' + ed25519_key(), "options", id="options"),
        pytest.param(lambda: rsa_key(2048), "rsa_short", id="rsa_2048"),
        pytest.param(lambda: ed25519_key() + "\n" + other_ed25519_key() + "\n", "one_line", id="two_lines"),
        pytest.param(lambda: "x" * 20000, "one_line", id="too_long"),
        pytest.param(lambda: "", "one_line", id="nothing"),
        pytest.param(lambda: "-----BEGIN OPENSSH PRIVATE KEY-----\nb3Bl\n", "private", id="private_multiline"),
        pytest.param(lambda: "-----BEGIN OPENSSH PRIVATE KEY-----", "private", id="private"),
        pytest.param(_ssh_dss, "type", id="dss"),
    ],
)
def test_the_agent_refuses_and_writes_nothing(relay: Host, stdin: Any, reason: str) -> None:
    before = relay.keys.read_bytes()
    rc, payload = relay.run("authorized-key-add", stdin=stdin())
    assert rc == 2 and payload["authorized_key"] == {"refused": reason}, payload
    assert relay.keys.read_bytes() == before
    assert _keygen_calls(relay) == [], "refused before ssh-keygen"


def test_a_key_behind_command_never_becomes_a_shell_key(relay: Host) -> None:
    line = ed25519_key()
    relay.keys.write_text(f'restrict,command="/bin/false" {line} vpn-bot-relay-jump\n' + OPERATOR_LINE, encoding="utf-8")
    before = relay.keys.read_bytes()
    rc, payload = relay.run("authorized-key-add", stdin=line + "\n")
    assert rc == 2 and payload["authorized_key"] == {"refused": "bot_key"}, payload
    assert relay.keys.read_bytes() == before


def test_a_commented_out_copy_does_not_count(relay: Host) -> None:
    line = ed25519_key()
    relay.keys.write_text(KEY_LINE + f"# {line}\n", encoding="utf-8")
    rc, payload = relay.run("authorized-key-add", stdin=line + "\n")
    assert rc == 0 and payload["authorized_key"]["added"] is True and payload["personal_keys"] == 1


def test_a_key_ssh_keygen_refuses_is_refused(relay: Host) -> None:
    (relay.tmp / "keygen-refuse").touch()
    before = relay.keys.read_bytes()
    rc, payload = relay.run("authorized-key-add", stdin=ed25519_key())
    assert rc == 2 and payload["authorized_key"] == {"refused": "keygen"}, payload
    assert "is not a public key file" in payload["error"]
    assert relay.keys.read_bytes() == before


def test_an_unpaired_relay_adds_nothing(tmp_path: Path) -> None:
    host = Host(tmp_path)
    host.pair(paired=False)
    before = host.keys.read_bytes()
    rc, _ = host.run("authorized-key-add", stdin=ed25519_key())
    assert rc == 3 and host.keys.read_bytes() == before


def test_a_relay_without_authorized_keys_fails(relay: Host) -> None:
    relay.keys.unlink()
    rc, payload = relay.run("authorized-key-add", stdin=ed25519_key())
    assert rc == 4 and "does not exist" in payload["error"] and not relay.keys.exists()


def test_the_key_never_goes_in_the_request() -> None:
    assert agent.parse_request("authorized-key-add") == ("authorized-key-add", {})
    for raw in ("authorized-key-add " + ed25519_key(), "authorized-key-add key=AAAA"):
        with pytest.raises(agent.Refused):
            agent.parse_request(raw)


# --------------------------------------------------------------------------- #
# 3. The service
# --------------------------------------------------------------------------- #
from relay_fakes import pair  # noqa: E402
from stage_log import StageLog
from services.relay_ssh import AgentReply  # noqa: E402
from services.relays import AGENT_AUTHORIZED_KEY, RelayAgentError, personal_keys_of  # noqa: E402
from test_relay import ADMIN  # noqa: E402
from test_relay_agents import PUBLIC_HOST, RELAY_IP, TARGET, World, _hello  # noqa: E402


def _ok_add(added: bool = True, personal: int = 1, fingerprint: str = "SHA256:x") -> AgentReply:
    return AgentReply(0, {"ok": True, "cmd": "authorized-key-add", "agent": "10", "personal_keys": personal,
                          "authorized_key": {"added": added, "fingerprint": fingerprint, "type": "ED25519",
                                             "bits": 256, "comment": ""}})


@pytest.fixture
async def world(tmp_path: Path) -> Any:
    w = await World(tmp_path).start()
    w.client.replies["hello"] = _hello(agent=str(AGENT_AUTHORIZED_KEY), personal_keys=0)
    w.sent = []
    original = w.client.call

    async def call(host: str, port: int, request: str, **kw: Any) -> AgentReply:
        w.sent.append((request, kw.get("stdin")))
        return await original(host, port, request, **kw)

    w.client.call = call
    yield w
    await w.close()


async def _paired(world: Any, name: str = "ru2") -> Any:
    issued = await world.service.issue_new(ADMIN, name=name, host=PUBLIC_HOST, target_host=TARGET)
    outcome = await pair(world.service, ADMIN, issued.pairing.id, f"{RELAY_IP}:22")
    world.sent.clear()
    return outcome.relay


async def test_the_key_goes_on_stdin_and_is_kept(world: Any) -> None:
    relay = await _paired(world)
    key = parse_operator_key(ed25519_key() + " me")
    world.client.replies["authorized-key-add"] = _ok_add(fingerprint=key.fingerprint)
    outcome = await world.service.add_authorized_key(ADMIN, relay.id, key)
    assert world.sent[0] == ("authorized-key-add", key.line + "\n")
    assert outcome.added and outcome.fingerprint == key.fingerprint and outcome.personal_keys == 1
    assert [k.line for k in await world.service.operator_keys(ADMIN)] == [key.line]
    assert await world.service.operator_key(ADMIN, key.tag) == key
    rows = [r for r in world.audit.rows if r["action"] == "relay_authorized_key_add"]
    assert rows and rows[-1]["details"]["fingerprint"] == key.fingerprint and rows[-1]["details"]["added"] is True
    # Twice: kept once.
    await world.service.add_authorized_key(ADMIN, relay.id, key)
    assert len(await world.service.operator_keys(ADMIN)) == 1


async def test_two_keys_added_at_once_are_both_kept(world: Any) -> None:
    first, second = await _paired(world, "ru2"), await _paired(world, "ru3")
    one, two = parse_operator_key(ed25519_key() + " one"), parse_operator_key(other_ed25519_key() + " two")
    world.client.replies["authorized-key-add"] = _ok_add()
    read = world.relay_repo.operator_ssh_keys

    async def slow_read() -> list[str]:
        # The other superadmin's call runs between this read and the write that follows.
        lines = await read()
        await asyncio.sleep(0.01)
        return lines

    world.relay_repo.operator_ssh_keys = slow_read  # type: ignore[method-assign]
    await asyncio.gather(world.service.add_authorized_key(ADMIN, first.id, one),
                         world.service.add_authorized_key(ADMIN, second.id, two))
    world.relay_repo.operator_ssh_keys = read  # type: ignore[method-assign]
    assert sorted(k.line for k in await world.service.operator_keys(ADMIN)) == sorted([one.line, two.line])


@pytest.mark.parametrize("reason", ["options", "rsa_short", "bot_key", "keygen"])
async def test_a_refusal_is_the_reasons_message_and_nothing_is_kept(world: Any, reason: str) -> None:
    relay = await _paired(world)
    world.client.replies["authorized-key-add"] = AgentReply(2, {"ok": False, "error": "refused: no",
                                                                 "authorized_key": {"refused": reason}})
    with pytest.raises(RelayAgentError) as caught:
        await world.service.add_authorized_key(ADMIN, relay.id, parse_operator_key(ed25519_key()))
    assert caught.value.key == f"relay_ssh_key_{reason}"
    assert await world.service.operator_keys(ADMIN) == []


async def test_an_older_agent_is_named_and_not_called(world: Any) -> None:
    world.client.replies["hello"] = _hello(agent="9")
    relay = await _paired(world)
    with pytest.raises(RelayAgentError) as caught:
        await world.service.add_authorized_key(ADMIN, relay.id, parse_operator_key(ed25519_key()))
    assert caught.value.key == "relay_ssh_key_agent_old" and world.sent == []


async def test_an_agent_that_does_not_know_the_request_is_named(world: Any) -> None:
    relay = await _paired(world)
    world.client.replies["authorized-key-add"] = AgentReply(2, {"ok": False, "error": "refused: not an agent command"})
    with pytest.raises(RelayAgentError) as caught:
        await world.service.add_authorized_key(ADMIN, relay.id, parse_operator_key(ed25519_key()))
    assert caught.value.key == "relay_ssh_key_agent_old"


async def test_everywhere_skips_the_relay_it_came_from(world: Any) -> None:
    relay = await _paired(world)
    key = parse_operator_key(ed25519_key())
    assert await world.service.add_authorized_key_everywhere(ADMIN, key, skip_relay_id=relay.id) == []
    world.client.replies["authorized-key-add"] = _ok_add(added=False)
    stages = StageLog()
    pushes = await world.service.add_authorized_key_everywhere(ADMIN, key, on_stage=stages)
    assert stages == [("relays", 0, 1)]
    assert [(p.relay.id, p.outcome.added if p.outcome else None, p.error) for p in pushes] == [(relay.id, False, None)]
    world.client.replies["authorized-key-add"] = AgentReply(4, {"ok": False, "error": "disk full"})
    pushes = await world.service.add_authorized_key_everywhere(ADMIN, key)
    assert pushes[0].outcome is None and pushes[0].error is not None


async def test_the_pairing_pushes_the_kept_keys_before_the_first_status_is_told(world: Any) -> None:
    key = parse_operator_key(ed25519_key() + " op")
    await world.relay_repo.set_operator_ssh_keys([key.line])
    told: list[dict[str, Any]] = []

    async def listener(relay: Any, payload: Any) -> None:
        told.append(dict(payload))

    world.service.status_listeners.append(listener)
    world.client.replies["authorized-key-add"] = _ok_add(personal=1)
    issued = await world.service.issue_new(ADMIN, name="ru3", host=PUBLIC_HOST, target_host=TARGET)
    outcome = await pair(world.service, ADMIN, issued.pairing.id, f"{RELAY_IP}:22")
    assert ("authorized-key-add", key.line + "\n") in world.sent
    assert told and told[-1]["personal_keys"] == 1, "told with the key already there"
    stored = await world.relay_repo.get_by_id(outcome.relay.id)
    assert personal_keys_of(stored.agent.last_status) == 1
    rows = [r for r in world.audit.rows if r["action"] == "relay_operator_keys_pushed"]
    assert rows and rows[-1]["details"]["pushed"] == [key.fingerprint]


async def test_a_pairing_without_kept_keys_sends_none(world: Any) -> None:
    issued = await world.service.issue_new(ADMIN, name="ru4", host=PUBLIC_HOST, target_host=TARGET)
    await pair(world.service, ADMIN, issued.pairing.id, f"{RELAY_IP}:22")
    assert not [r for r, _ in world.sent if r == "authorized-key-add"]


async def test_a_failed_push_does_not_undo_the_pairing(world: Any) -> None:
    await world.relay_repo.set_operator_ssh_keys([ed25519_key()])
    world.client.replies["authorized-key-add"] = AgentReply(4, {"ok": False, "error": "boom"})
    issued = await world.service.issue_new(ADMIN, name="ru5", host=PUBLIC_HOST, target_host=TARGET)
    outcome = await pair(world.service, ADMIN, issued.pairing.id, f"{RELAY_IP}:22")
    assert outcome.relay.agent is not None
    rows = [r for r in world.audit.rows if r["action"] == "relay_operator_keys_pushed"]
    assert rows and rows[-1]["details"]["failed"]


async def test_the_kept_keys_survive_garbage(world: Any) -> None:
    await world.db.set_meta("relay_operator_ssh_keys", "not json")
    assert await world.relay_repo.operator_ssh_keys() == []
    await world.db.set_meta("relay_operator_ssh_keys", json.dumps({"a": 1}))
    assert await world.relay_repo.operator_ssh_keys() == []
    await world.db.set_meta("relay_operator_ssh_keys", json.dumps([1, ed25519_key(), "bad"]))
    assert [k.line for k in await world.service.operator_keys(ADMIN)] == [ed25519_key()]


# --------------------------------------------------------------------------- #
# 4. The panel
# --------------------------------------------------------------------------- #
import bot.handlers.admin_relays as panel  # noqa: E402
from bot.fsm.states import AdminRelayStates  # noqa: E402
from bot.keyboards.admin_relays import relay_card_keyboard  # noqa: E402
from services.relay_personal_key import alert_keyboard  # noqa: E402
from test_relay_admin import _Callback, _Message, _State, _Users  # noqa: E402


class _Chat(_Message):
    """A message whose answers are messages too (the progress line is edited)."""

    def __init__(self, text: str | None = None) -> None:
        super().__init__(text)
        self.replies: list[_Message] = []
        self.deleted = False

    async def answer(self, text: str, reply_markup: Any = None, **kwargs: object) -> _Message:  # type: ignore[override]
        reply = _Message()
        reply.sent.append((text, reply_markup))
        self.replies.append(reply)
        return reply

    async def delete(self) -> None:
        self.deleted = True


def _buttons(markup: Any) -> list[str]:
    return [b.callback_data for row in markup.inline_keyboard for b in row]


@pytest.fixture
def panel_services(world: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    async def allow(*args: object, **kwargs: object) -> bool:
        return True

    monkeypatch.setattr(panel, "ensure_private_callback", allow)
    monkeypatch.setattr(panel, "ensure_private_message", allow)
    return SimpleNamespace(users=_Users(), relays=world.service)


async def test_the_card_and_the_alert_carry_the_button(world: Any) -> None:
    relay = await _paired(world)
    assert f"admin:relay:{relay.id}:ag:key" in _buttons(relay_card_keyboard(relay))
    assert _buttons(alert_keyboard(relay.id))[0] == f"admin:relay:{relay.id}:ag:key"


async def test_the_whole_flow(world: Any, panel_services: Any) -> None:
    relay = await _paired(world)
    state = _State()
    callback = _Callback(f"admin:relay:{relay.id}:ag:key")
    await panel.relay_ssh_key(callback, state, panel_services)  # type: ignore[arg-type]
    assert state.state == AdminRelayStates.ssh_key and state.data["relay_id"] == relay.id
    assert "ru2" in callback.message.last_text and "ssh-ed25519" in callback.message.last_text

    key = parse_operator_key(ed25519_key() + " me")
    world.client.replies["authorized-key-add"] = _ok_add(fingerprint=key.fingerprint, personal=1)
    chat = _Chat(key.line)
    await panel.relay_ssh_key_input(chat, state, panel_services)  # type: ignore[arg-type]
    assert state.state is None
    text, markup = chat.replies[-1].sent[-1]
    assert key.fingerprint in text and t("relay_ssh_key_kept") in text
    assert t("relay_agent_status_personal_keys", count=1) in text
    # The only relay: nothing else to apply it to.
    assert _buttons(markup) == [f"admin:relay:{relay.id}"]


async def test_a_bad_line_asks_again_and_a_private_key_is_deleted(world: Any, panel_services: Any) -> None:
    relay = await _paired(world)
    state = _State()
    await state.set_state(AdminRelayStates.ssh_key)
    await state.update_data(relay_id=relay.id)
    chat = _Chat("restrict " + ed25519_key())
    await panel.relay_ssh_key_input(chat, state, panel_services)  # type: ignore[arg-type]
    assert t("relay_ssh_key_options") in chat.replies[-1].sent[-1][0]
    assert state.state == AdminRelayStates.ssh_key and not chat.deleted
    secret = _Chat("-----BEGIN OPENSSH PRIVATE KEY-----")
    await panel.relay_ssh_key_input(secret, state, panel_services)  # type: ignore[arg-type]
    assert secret.deleted and t("relay_ssh_key_private") in secret.replies[-1].sent[-1][0]
    # A whole private key pasted (many lines) goes too, not «one line, please».
    whole = _Chat(_PRIVATE_WHOLE)
    await panel.relay_ssh_key_input(whole, state, panel_services)  # type: ignore[arg-type]
    assert whole.deleted and t("relay_ssh_key_private") in whole.replies[-1].sent[-1][0]
    assert not [r for r, _ in world.sent if r == "authorized-key-add"]


async def test_an_older_agent_is_told_on_the_button(world: Any, panel_services: Any) -> None:
    world.client.replies["hello"] = _hello(agent="9")
    relay = await _paired(world)
    state = _State()
    callback = _Callback(f"admin:relay:{relay.id}:ag:key")
    await panel.relay_ssh_key(callback, state, panel_services)  # type: ignore[arg-type]
    assert callback.alerts and "«⬆️" in callback.alerts[0] and state.state is None


async def test_apply_to_all(world: Any, panel_services: Any) -> None:
    first = await _paired(world, "ru2")
    world.client.replies["hello"] = _hello(agent="10", personal_keys=0)
    second = await _paired(world, "ru3")
    key = parse_operator_key(ed25519_key())
    await world.relay_repo.set_operator_ssh_keys([key.line])
    world.client.replies["authorized-key-add"] = _ok_add(added=True)
    callback = _Callback(f"admin:relay:{first.id}:ag:keyall:{key.tag}")
    await panel.relay_ssh_key_all(callback, _State(), panel_services)  # type: ignore[arg-type]
    text = callback.message.last_text
    assert t("relay_ssh_key_all_added", name=f"{second.label} · {second.name}") in text
    assert first.name not in text.split("\n", 1)[1]

    async def broken(*_: Any, **__: Any) -> None:
        raise RuntimeError("the database is locked")

    world.service.add_authorized_key_everywhere = broken
    failed = _Callback(f"admin:relay:{first.id}:ag:keyall:{key.tag}")
    await panel.relay_ssh_key_all(failed, _State(), panel_services)  # type: ignore[arg-type]
    assert failed.message.last_text.startswith("❌ "), "«работаю…» never stays hanging"
    stale = _Callback(f"admin:relay:{first.id}:ag:keyall:0000000000")
    await panel.relay_ssh_key_all(stale, _State(), panel_services)  # type: ignore[arg-type]
    assert stale.alerts == [t("relay_ssh_key_stale")]
