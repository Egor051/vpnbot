"""«🔑 Ротация REALITY» — scripts/wizard/vpn-bot-wizard-reality (docs/reality-rotation.md) end to end
on a fake host (tests/reality_fakes.py), through the launcher's runner.

* The keys: generated on the host (RFC 7748 — the same code as vpn-bot-protocol-install's, pinned
  against Xray's own pairs and checked with `cryptography`), applied to config.json and .env;
  the private key never reaches the status file, the log or an argv.
* The grace: a new shortId is ADDED (the old one stays) — the probe client passes with both;
  `stage=finish` drops the old one; `grace=0` replaces it at once.
* verify: `xray run -test` on the new file before it replaces the old one, the restart, the
  listener, s_client, a handshake of xray as a client on loopback; a failure rolls back.
"""

from __future__ import annotations

import base64
import importlib.machinery
import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from reality_fakes import CLIENT_UUID, PRIV, PRIV2, PUB, PUB2, SID, CoreHost, items, outcome, run_phase
from test_wizard_helpers import WIZ
from test_wizard_ipchange_mode import FakeBot

pytestmark = pytest.mark.timeout(120)
ROOT = Path(__file__).resolve().parents[1]

BOT_PLAN = {"ok": True, "lines": ["keys storing the shared shortId: 3 (their payload moves to the new one)"],
            "standalone": 2, "owners": 2, "keys": 3, "warnings": [], "blocking": []}
BOT_OK = {"ok": True, "text": "3 key(s) moved to the new shortId"}
BOT_VERIFY = {"ok": True, "text": "no key stores the old shortId"}
ANSWERS = {"plan": BOT_PLAN, "apply": BOT_OK, "verify": BOT_VERIFY}


def _module(name: str, path: Path, host: CoreHost, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    for key, value in host.env().items():
        monkeypatch.setenv(key, value)
    for mod in ("vpn_bot_wizard_lib",):
        sys.modules.pop(mod, None)
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


@pytest.fixture
def host(tmp_path: Path) -> CoreHost:
    return CoreHost(tmp_path)


@pytest.fixture
def rea(host: CoreHost, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    return _module("vpn_bot_wizard_reality_under_test", WIZ / "vpn-bot-wizard-reality", host, monkeypatch)


def _public_of(private: str) -> str:
    raw = base64.urlsafe_b64decode(private + "=" * (-len(private) % 4))
    pub = X25519PrivateKey.from_private_bytes(raw).public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return base64.urlsafe_b64encode(pub).rstrip(b"=").decode()


def _rotate(host: CoreHost, run_id: int, *params: str, answers: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    with FakeBot(host, run_id, answers or ANSWERS):
        events = run_phase(host, run_id, "reality", "plan", *params)
        assert outcome(events) == "planned", events
        return run_phase(host, run_id, "reality", "execute", *params)


# --------------------------------------------------------------------------- #
# The keys
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(("private", "public"), [(PRIV, PUB), (PRIV2, PUB2)])
def test_x25519_public_is_xrays_and_cryptographys(rea: ModuleType, private: str, public: str) -> None:
    assert rea.x25519_public(private) == public == _public_of(private)


def test_the_x25519_code_is_the_protocol_installers() -> None:
    def body(path: Path) -> list[str]:
        text = path.read_text(encoding="utf-8")
        start = text.index("def x25519_public(")
        code = text[start:text.index("\n\n\n", start)].split('"""', 2)[2]
        # The installer imports base64 inside the function; this helper at the top.
        return [ln for ln in code.splitlines() if ln.strip() and ln.strip() != "import base64"]
    assert body(WIZ / "vpn-bot-wizard-reality") == body(ROOT / "scripts" / "vpn-bot-protocol-install")


def test_a_generated_key_is_a_valid_clamped_x25519_key(rea: ModuleType) -> None:
    for _ in range(20):
        private = rea.new_private_key()
        raw = base64.urlsafe_b64decode(private + "=")
        assert len(raw) == 32 and raw[0] & 7 == 0 and raw[31] & 128 == 0 and raw[31] & 64
        assert rea.x25519_public(private) == _public_of(private)


def test_a_new_short_id_is_new_and_of_the_old_length(rea: ModuleType) -> None:
    for _ in range(20):
        sid = rea.new_short_id(["ab12cd34"], 8)
        assert len(sid) == 8 and sid != "ab12cd34" and int(sid, 16) >= 0


# --------------------------------------------------------------------------- #
# Rotation end to end
# --------------------------------------------------------------------------- #
def test_key_and_short_id_with_a_grace(host: CoreHost) -> None:
    events = _rotate(host, 31, "key=1", "sid=1", "grace=1")
    assert outcome(events) == "succeeded", events
    reality = host.reality()
    new_pub = _public_of(reality["privateKey"])
    assert reality["privateKey"] != PRIV and new_pub != PUB
    assert reality["shortIds"][0] == SID and len(reality["shortIds"]) == 2, "the grace keeps the old shortId"
    new_sid = reality["shortIds"][1]
    env = host.env_text()
    assert f"XRAY_REALITY_PUBLIC_KEY={new_pub}\n" in env
    assert f"XRAY_SHORT_ID={new_sid}   # the shared shortId\n" in env, "the line keeps its comment"
    # xray run -test saw the new file before it replaced the old one, then the restart.
    tested = json.loads((host.bin.parent / "tested.json").read_text())
    assert tested["inbounds"][0]["streamSettings"]["realitySettings"]["privateKey"] == reality["privateKey"]
    calls = host.calls.read_text()
    assert calls.index("xray run -test") < calls.index("systemctl restart xray")
    # The probe client: the new key with the new shortId AND with the old one (the grace).
    probes = host.probes()
    used = [(p["outbounds"][0]["streamSettings"]["realitySettings"]["publicKey"],
             p["outbounds"][0]["streamSettings"]["realitySettings"]["shortId"]) for p in probes]
    assert used == [(new_pub, new_sid), (new_pub, SID)]
    settings = probes[0]["outbounds"][0]["settings"]
    assert settings == {"address": "127.0.0.1", "port": settings["port"], "id": CLIENT_UUID, "encryption": "none",
                        "flow": "xtls-rprx-vision"}
    levels = {(lvl, key) for lvl, key, _t in items(events)}
    assert ("green", "s_client") in levels and ("green", "handshake") in levels and ("green", "listen") in levels
    # The readers of .env restart after a green verify; the dead-man was disarmed.
    assert "systemctl try-restart vpn-bot-subscription.service" in calls
    assert "systemctl try-restart --no-block vpn-bot.service" in calls
    assert "systemctl stop vpn-bot-wizard-31-deadman.timer" in calls


def test_the_private_key_never_reaches_the_status_the_log_or_an_argv(host: CoreHost) -> None:
    _rotate(host, 32, "key=1", "sid=1", "grace=0")
    new_private = host.reality()["privateKey"]
    for text in (host.file("/var/lib/vpn-bot-wizard/32.status").read_text(), host.file("/var/log/vpn-bot-wizard/32.log").read_text(),
                 host.calls.read_text()):
        assert new_private not in text and PRIV not in text
    # The artifacts are scrubbed once the run is over.
    for name in ("reality-plan.json", "reality-journal.json"):
        art = host.file(f"/var/lib/vpn-bot-wizard/32.{name}").read_text()
        assert new_private not in art and PRIV not in art


def test_without_a_grace_the_old_short_id_goes_at_once(host: CoreHost) -> None:
    # Through the launcher's real runner (`vpn-bot-wizard run`): the contract end to end.
    with FakeBot(host, 33, ANSWERS):
        assert outcome(run_phase(host, 33, "reality", "plan", "key=0", "sid=1", "grace=0", launcher=True)) == "planned"
        events = run_phase(host, 33, "reality", "execute", "key=0", "sid=1", "grace=0", launcher=True)
    assert outcome(events) == "succeeded", events
    reality = host.reality()
    assert reality["privateKey"] == PRIV, "the key was not asked for"
    assert len(reality["shortIds"]) == 1 and reality["shortIds"][0] != SID
    assert f"XRAY_REALITY_PUBLIC_KEY={PUB}\n" in host.env_text()


def test_finish_drops_the_old_short_id(host: CoreHost) -> None:
    _rotate(host, 34, "key=0", "sid=1", "grace=1")
    new_sid = host.reality()["shortIds"][1]
    with FakeBot(host, 35, {"plan": {"ok": True, "lines": ["no key stores ab12cd34"], "standalone": 0, "owners": 0}}):
        events = run_phase(host, 35, "reality", "plan", "stage=finish", f"old_sid={SID}")
        assert outcome(events) == "planned", events
        events = run_phase(host, 35, "reality", "execute", "stage=finish", f"old_sid={SID}")
    assert outcome(events) == "succeeded", events
    assert host.reality()["shortIds"] == [new_sid]


def test_finish_refuses_the_current_short_id(host: CoreHost) -> None:
    events = run_phase(host, 36, "reality", "plan", "stage=finish", f"old_sid={SID}")
    assert outcome(events) == "failed"
    plan = next(e for e in events if e["event"] == "plan")
    assert "is the current XRAY_SHORT_ID" in plan["text"]


def test_the_plan_says_what_breaks(host: CoreHost) -> None:
    with FakeBot(host, 37, ANSWERS):
        events = run_phase(host, 37, "reality", "plan", "key=1", "sid=1", "grace=1")
    text = next(e for e in events if e["event"] == "plan")["text"]
    assert "NO grace" in text and "2 standalone key(s)" in text and "until «Завершить переходный период»" in text
    assert f"public {PUB} → " in text


def test_a_new_key_repairs_a_pair_that_does_not_match(host: CoreHost) -> None:
    """.env's public key is not the config's: a shortId alone is refused, a new pair ends it — and a
    failure puts back exactly what was there."""
    broken = host.env_text().replace(PUB, PUB2)
    host.write("/opt/vpn-service/.env", broken, 0o600)
    events = run_phase(host, 38, "reality", "plan", "key=0", "sid=1")
    assert outcome(events) == "failed"
    assert "rotate the key" in next(e for e in events if e["event"] == "plan")["text"]
    host.set("xray-test-rc", "1")
    assert outcome(_rotate(host, 44, "key=1", "sid=0")) == "rolled_back"
    assert host.reality()["privateKey"] == PRIV and host.env_text() == broken
    host.set("xray-test-rc", "0")
    events = _rotate(host, 45, "key=1", "sid=0")
    assert outcome(events) == "succeeded", events
    public = _public_of(host.reality()["privateKey"])
    assert public not in (PUB, PUB2) and f"XRAY_REALITY_PUBLIC_KEY={public}\n" in host.env_text()


# --------------------------------------------------------------------------- #
# Failures roll back
# --------------------------------------------------------------------------- #
def test_xray_test_refuses_the_new_config_nothing_changes(host: CoreHost) -> None:
    host.set("xray-test-rc", "1")
    events = _rotate(host, 40, "key=1", "sid=1", "grace=1")
    assert outcome(events) == "rolled_back", events
    assert host.reality()["privateKey"] == PRIV and host.reality()["shortIds"] == [SID]
    assert f"XRAY_REALITY_PUBLIC_KEY={PUB}\n" in host.env_text()
    assert "systemctl restart xray" not in host.calls.read_text()


def test_a_refused_handshake_rolls_everything_back(host: CoreHost) -> None:
    host.set("core-broken", "1")
    events = _rotate(host, 41, "key=1", "sid=1", "grace=0")
    assert outcome(events) == "rolled_back", events
    assert ("red", "handshake") in {(lvl, key) for lvl, key, _t in items(events)}
    assert host.reality()["privateKey"] == PRIV and host.reality()["shortIds"] == [SID]
    env = host.env_text()
    assert f"XRAY_REALITY_PUBLIC_KEY={PUB}\n" in env and f"XRAY_SHORT_ID={SID}" in env


def test_a_probe_the_servers_rules_close_is_proven_by_the_clients_log(host: CoreHost) -> None:
    """The closed networks (tests/test_closed_networks.py) hold for the probe's tunnel as well."""
    host.set("probe-blocked", "1")
    events = _rotate(host, 44, "key=1", "sid=0")
    assert outcome(events) == "succeeded", events
    [(level, text)] = [(lvl, t) for lvl, key, t in items(events) if key == "handshake"]
    assert level == "green" and "the handshake passed (the server's rules close 127.0.0.1 to the tunnel)" in text


@pytest.mark.parametrize("version", ["25.6.8", "25.9.11", "26.12.22"])
def test_the_probe_speaks_the_form_its_core_knows(host: CoreHost, version: str) -> None:
    host.file("/usr/local/bin/xray").write_text(f"version={version}\ntest=0\n")
    events = _rotate(host, 45, "key=1", "sid=0")
    assert outcome(events) == "succeeded", events
    assert ("green", "handshake") in {(lvl, key) for lvl, key, _t in items(events)}
    assert ["vnext" in p["outbounds"][0]["settings"] for p in host.probes()] == [version == "25.6.8"]


def test_a_probe_that_proves_nothing_is_yellow_not_a_rollback(host: CoreHost) -> None:
    host.set("probe-blocked", "1")
    host.set("probe-silent", "1")
    events = _rotate(host, 42, "key=1", "sid=0")
    assert outcome(events) == "succeeded", events
    assert ("yellow", "handshake") in {(lvl, key) for lvl, key, _t in items(events)}


def test_the_dead_man_puts_it_back_when_the_run_died_after_apply(host: CoreHost) -> None:
    params = ("--param", "key=1", "--param", "sid=1", "--param", "grace=1")
    with FakeBot(host, 43, ANSWERS):
        run_phase(host, 43, "reality", "plan", "key=1", "sid=1", "grace=1")
        assert host.helper("vpn-bot-wizard-reality", "apply", "--run", "43", *params).returncode == 0
    assert host.reality()["privateKey"] != PRIV
    assert any("--on-active=1800" in c for c in host.calls_of("systemd-run")), "apply armed the dead-man"
    # The unit died before verify: the timer's rollback.
    done = host.helper("vpn-bot-wizard-reality", "rollback", "--run", "43", "--deadman", *params)
    assert done.returncode == 0, done.stderr
    assert host.reality()["privateKey"] == PRIV and host.reality()["shortIds"] == [SID]
    assert f"XRAY_REALITY_PUBLIC_KEY={PUB}\n" in host.env_text()
    result = [e for e in host.events(43) if e["event"] == "result"][-1]
    assert "by the dead-man" in result["text"]
