"""No personal key, no key-only (docs/relay.md «No personal key, no key-only»).

he3, 2026-12-18: a relay deploy moved SSH 22 -> 54321 and installed
00-vpnrelay-keyonly.conf while root's authorized_keys held only the agent's line and the
hub's jump line (both command=): password off, no key of the operator's, no shell for
anyone. Pinned here, every path that turns key-only on or moves the port:

1. **One rule.** root's PERSONAL keys are the authorized_keys lines without command= in
   their options — scripts/vpn-relay-agent and scripts/vpn-bot-ssh-port count the same
   (the helper's ``personal-keys`` is what deploy.sh, the host check and install.sh ask).
2. **vpn-bot-ssh-port** (relay): without one a ``start`` or a ``finish`` is ``keyless`` —
   ssh stays where it listens; ``begin`` and ``confirm-session`` refuse, ``advance``
   closes nothing; a cancel back to the port that still listens is not held back. Main
   is not affected.
3. **The agent**: ``status`` says ``personal_keys``; ``ssh-port-set`` to a new port and
   ``ssh-port-finish`` are refused (``no_personal_key``) with nothing changed;
   ``sshd_drift`` is empty then.
4. **deploy.sh** (relay): the key-only drop-in (gate=PERSONAL_KEY) is not installed
   without one — a [deploy:warn no_personal_key] instead — and is with one.
5. **The host check**: the drop-in is judged only with a key; ``keyless`` is a WARN.
6. **install.sh --relay**: counts them and says it in a framed block.
7. **The bot**: the status field is kept, the agent's refusal is a clear error, the
   card has the bold warning and the superadmins are told once per pairing.

Every path is under tmp_path; every host command is a stub (the suites run as root on
the production host, CLAUDE.md).
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
AGENT = ROOT / "scripts" / "vpn-relay-agent"
HELPER = ROOT / "scripts" / "vpn-bot-ssh-port"
DEPLOY_SH = ROOT / "scripts" / "deploy.sh"

AGENT_LINE = 'restrict,command="/usr/local/sbin/vpn-relay-agent" ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIBOT vpn-relay-agent\n'
JUMP_LINE = ('restrict,port-forwarding,permitopen="ru1.example.com:22",command="/bin/false" '
             "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIJUMP vpn-bot-relay-jump\n")
OPERATOR_LINE = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOPER operator@laptop\n"

pytestmark = pytest.mark.timeout(90)


def _load_helper() -> ModuleType:
    """The helper as a module (its dataclasses need it in sys.modules while they are made)."""
    name = "vpn_bot_ssh_port_pk"
    loader = SourceFileLoader(name, str(HELPER))
    spec = spec_from_loader(name, loader)
    assert spec is not None
    module = module_from_spec(spec)
    sys.modules[name] = module
    try:
        loader.exec_module(module)
    finally:
        del sys.modules[name]
    return module


from test_vpn_relay_agent import agent  # noqa: E402  (the agent, loaded once for both suites)

helper = _load_helper()


# --------------------------------------------------------------------------- #
# 1. One rule
# --------------------------------------------------------------------------- #
FILES = {
    "agent only": AGENT_LINE,
    "agent and jump": AGENT_LINE + JUMP_LINE,
    "commented key": AGENT_LINE + "# " + OPERATOR_LINE,
    "forced command with spaces": AGENT_LINE + 'from="1.2.3.4",command="echo hi there" ssh-rsa AAAAB3 x\n',
    "operator": AGENT_LINE + JUMP_LINE + OPERATOR_LINE,
    "operator with options": 'no-pty,from="10.0.0.0/8" ssh-ed25519 AAAAC3op me\n' + AGENT_LINE,
    "two operators": OPERATOR_LINE + "ecdsa-sha2-nistp256 AAAAE2Vj me2\n",
    "CRLF": (AGENT_LINE + OPERATOR_LINE).replace("\n", "\r\n"),
    "empty": "",
}
COUNTS = {"agent only": 0, "agent and jump": 0, "commented key": 0, "forced command with spaces": 0,
          "operator": 1, "operator with options": 1, "two operators": 2, "CRLF": 1, "empty": 0}


@pytest.mark.parametrize("name", sorted(FILES))
def test_the_agent_and_the_helper_count_the_same(tmp_path: Path, name: str) -> None:
    path = tmp_path / "authorized_keys"
    path.write_text(FILES[name], encoding="utf-8", newline="")
    assert agent.personal_keys(path) == helper.personal_keys(path) == COUNTS[name]


def test_a_missing_file_counts_none(tmp_path: Path) -> None:
    assert agent.personal_keys(tmp_path / "nope") == helper.personal_keys(tmp_path / "nope") == 0


def test_the_key_type_rule_is_one_regex() -> None:
    assert agent._KEY_TYPE.pattern == helper._KEY_TYPE.pattern
    assert agent.AUTHORIZED_KEYS_MAX == helper.AUTHORIZED_KEYS_MAX


# --------------------------------------------------------------------------- #
# 2. vpn-bot-ssh-port
# --------------------------------------------------------------------------- #
from test_ssh_port import MARKER, OVERRIDE, SOCKET_TPL, Host, _iso, render  # noqa: E402


def _keyless(host: Host) -> None:
    host.put("root/.ssh/authorized_keys", AGENT_LINE + JUMP_LINE)


def test_a_relay_without_a_personal_key_does_not_start_a_migration(tmp_path: Path) -> None:
    host = Host(tmp_path, "relay", listening=(22,))
    assert host.plan()["action"] == "start"
    _keyless(host)
    plan = host.plan()
    assert plan["action"] == "keyless" and plan["keyless_of"] == "start" and plan["listen"] == "22", plan
    assert plan["personal_keys"] == "0" and plan["from"] == "22" and plan["to"] == "54321"
    assert plan["status"].startswith("ssh port: NOT moving 22 -> 54321 — root's authorized_keys has no personal key")
    proc = host.helper("begin", "--listen-wait", "0")
    assert proc.returncode == 3 and "no personal key" in proc.stderr, proc.stdout + proc.stderr
    assert host.state() is None and not host.h(OVERRIDE).exists()
    assert (host.sd / "listening").read_text(encoding="utf-8").split() == ["22"]


def test_a_proven_migration_does_not_close_the_old_port_without_one(tmp_path: Path) -> None:
    host = Host(tmp_path, "relay")
    since = host.phase1()
    host.put(MARKER, f"tcp=22,54321\nconfirmed_at={_iso(since + 5)}\nconfirmed_by=main-probe\n")
    assert host.plan()["action"] == "finish"
    _keyless(host)
    plan = host.plan()
    assert plan["action"] == "keyless" and plan["keyless_of"] == "finish" and plan["listen"] == "22,54321", plan
    before = host.h(OVERRIDE).read_text(encoding="utf-8")
    assert host.helper("advance", "--listen-wait", "0").returncode == 0
    assert host.h(OVERRIDE).read_text(encoding="utf-8") == before == render(SOCKET_TPL, 22, 54321)
    assert host.state()["phase"] == 1  # type: ignore[index]
    proc = host.helper("confirm-session", "--port", "54321", "--since", str(since), "--local-port", "54321",
                       "--addr", "203.0.113.5", "--listen-wait", "0")
    assert proc.returncode == 3 and "no personal key" in proc.stderr, proc.stdout + proc.stderr
    state = host.state()
    assert state is not None and state["phase"] == 1 and not state.get("agent_confirm"), "no proof written"
    # The key comes: the same proof finishes it.
    host.put("root/.ssh/authorized_keys", AGENT_LINE + OPERATOR_LINE)
    assert host.plan()["action"] == "finish"


def test_a_cancel_back_to_the_listening_port_is_not_held_back(tmp_path: Path) -> None:
    host = Host(tmp_path, "relay", env="SSH_PORT=22\n")
    host.phase1()
    _keyless(host)
    assert host.plan()["action"] == "cancel"
    proc = host.helper("begin", "--listen-wait", "0")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (host.sd / "listening").read_text(encoding="utf-8").split() == ["22"]


def test_main_does_not_count_personal_keys(tmp_path: Path) -> None:
    host = Host(tmp_path, "main", listening=(22,))
    plan = host.plan()
    assert plan["action"] == "start" and plan["personal_keys"] == "" and plan["keyless_of"] == ""


def test_personal_keys_follows_install_json_and_an_explicit_path(tmp_path: Path) -> None:
    host = Host(tmp_path, "relay")
    out = host.helper("personal-keys")
    assert out.returncode == 0 and "personal_keys=1" in out.stdout.splitlines(), out.stdout + out.stderr
    host.put("etc/vpn-relay/install.json", json.dumps({"installer": "vpn-relay", "authorized_keys": "/etc/ssh/keys/root"}))
    host.put("etc/ssh/keys/root", AGENT_LINE)
    out = host.helper("personal-keys")
    assert out.stdout.splitlines() == ["personal_keys=0", f"authorized_keys={host.h('/etc/ssh/keys/root')}"]
    out = host.helper("personal-keys", "--authorized-keys", "/root/.ssh/authorized_keys")
    assert "personal_keys=1" in out.stdout.splitlines()


# --------------------------------------------------------------------------- #
# 3. The agent
# --------------------------------------------------------------------------- #
from test_vpn_relay_agent import Host as AgentHost, _ssh_port_host  # noqa: E402


@pytest.fixture
def relay(tmp_path: Path) -> AgentHost:
    return _ssh_port_host(AgentHost(tmp_path))


def _helper_calls(relay: AgentHost) -> list[str]:
    return [c for c in relay.calls() if c.startswith("ssh-port ")]


def test_status_says_the_personal_keys(relay: AgentHost) -> None:
    rc, status = relay.run("status")
    assert rc == 0 and status["personal_keys"] == 1, status
    relay.keys.write_text(AGENT_LINE + JUMP_LINE, encoding="utf-8")
    rc, status = relay.run("status")
    assert rc == 0 and status["personal_keys"] == 0
    assert status["sshd_drift"] == {}, "key-only is not expected without a personal key"


def test_ssh_port_set_to_a_new_port_is_refused_without_one(relay: AgentHost) -> None:
    relay.keys.write_text(AGENT_LINE + JUMP_LINE, encoding="utf-8")
    env_before = relay.env_path.read_text(encoding="utf-8")
    rc, payload = relay.run("ssh-port-set port=54321")
    assert rc == 4 and payload["ssh_port"] == {"refused": "no_personal_key"}, payload
    assert "add your own key first" in payload["error"] and payload["personal_keys"] == 0
    assert relay.env_path.read_text(encoding="utf-8") == env_before
    assert _helper_calls(relay) == []


def test_ssh_port_set_back_to_a_listening_port_still_works(relay: AgentHost) -> None:
    relay.keys.write_text(AGENT_LINE, encoding="utf-8")
    relay.sshd_ports = [22, 54321]
    rc, payload = relay.run("ssh-port-set port=22")
    assert rc == 0, payload
    assert "ssh-port begin" in _helper_calls(relay)


def test_ssh_port_finish_is_refused_without_one(relay: AgentHost) -> None:
    relay.keys.write_text(AGENT_LINE + JUMP_LINE, encoding="utf-8")
    rc, payload = relay.run("ssh-port-finish port=54321 since=1763460000", conn="192.0.2.1 50000 192.0.2.50 54321")
    assert rc == 4 and payload["ssh_port"] == {"refused": "no_personal_key"}, payload
    assert _helper_calls(relay) == [], "no proof written, nothing closed"
    relay.keys.write_text(AGENT_LINE + OPERATOR_LINE, encoding="utf-8")
    rc, payload = relay.run("ssh-port-finish port=54321 since=1763460000", conn="192.0.2.1 50000 192.0.2.50 54321")
    assert rc == 0, payload


# --------------------------------------------------------------------------- #
# 4. deploy.sh
# --------------------------------------------------------------------------- #
from test_ssh_port import PHASE2 as SSH_PHASE2, Deploy  # noqa: E402

KEYONLY_SRC = "deploy/host/ssh/00-vpnrelay-keyonly.conf"
KEYONLY_DST = "/etc/ssh/sshd_config.d/00-vpnrelay-keyonly.conf"
RELAY_PHASE1 = (
    'ssh_port_phase1 "$APP_DIR"; relay_personal_key_phase1 "$APP_DIR"\n'
    'echo "GATE=${PERSONAL_KEY_ON} N=${RELAY_PERSONAL_KEYS}"\n'
    'host_state_phase1 "$APP_DIR"; echo PHASE1-OK\n'
)


class KeyonlyDeploy(Deploy):
    """test_ssh_port's relay, with the real key-only drop-in in the registry."""

    def __init__(self, tmp: Path, keys: str) -> None:
        super().__init__(tmp, "relay", listening=(22,))
        dst = self.repo / KEYONLY_SRC
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes((ROOT / KEYONLY_SRC).read_bytes())
        self.put("root/.ssh/authorized_keys", keys)

    def entries(self) -> list[str]:
        owner = super().entries()[0].split("|")[3]
        return [*super().entries(), f"{KEYONLY_SRC}|{self.h(KEYONLY_DST)}|0644|{owner}|ssh|relay|gate=PERSONAL_KEY"]


def test_deploy_neither_turns_key_only_on_nor_moves_the_port_without_a_personal_key(tmp_path: Path) -> None:
    host = KeyonlyDeploy(tmp_path, AGENT_LINE + JUMP_LINE)
    proc = host.deploy(RELAY_PHASE1 + SSH_PHASE2)
    out = proc.stdout
    assert proc.returncode == 0, out
    assert "GATE=no N=0" in out
    assert "[deploy:warn no_personal_key] no personal key in root's authorized_keys" in out
    assert "PHASE2-OK" in out
    assert not host.h(KEYONLY_DST).exists(), "key-only is not installed"
    assert "root's authorized_keys has no personal key" in out, "the scan says why the drop-in waits"
    assert (host.sd / "listening").read_text(encoding="utf-8").split() == ["22"], "the port does not move"
    assert host.state() is None
    assert "NOT moving 22 -> 54321" in out


def test_deploy_turns_key_only_on_and_starts_the_migration_with_one(tmp_path: Path) -> None:
    host = KeyonlyDeploy(tmp_path, AGENT_LINE + OPERATOR_LINE)
    proc = host.deploy(RELAY_PHASE1 + SSH_PHASE2)
    assert proc.returncode == 0, proc.stdout
    assert "GATE=yes N=1" in proc.stdout and "no_personal_key" not in proc.stdout
    assert host.h(KEYONLY_DST).read_bytes() == (ROOT / KEYONLY_SRC).read_bytes()
    assert (host.sd / "listening").read_text(encoding="utf-8").split() == ["22", "54321"]


def test_deploy_treats_an_unanswered_count_as_none(tmp_path: Path) -> None:
    host = KeyonlyDeploy(tmp_path, AGENT_LINE + OPERATOR_LINE)
    proc = host.deploy('NODE_ROLE=relay; SSH_PORT_HELPER="/nonexistent"\nrelay_personal_key_phase1 "$APP_DIR"\n'
                       'echo "GATE=${PERSONAL_KEY_ON} N=${RELAY_PERSONAL_KEYS}"\n')
    assert "GATE=no N=0" in proc.stdout and "could not count root's personal keys" in proc.stdout
    assert "[deploy:warn no_personal_key]" in proc.stdout


def test_the_real_registry_gates_the_relays_key_only_drop_in() -> None:
    text = DEPLOY_SH.read_text(encoding="utf-8")
    assert f'"{KEYONLY_SRC}|{KEYONLY_DST}|0644|root:root|ssh|relay|gate=PERSONAL_KEY"' in text
    # The count runs after the plan (which copies the helper) and before the scan reads the gate.
    body = text[text.index("relay_phase1() {"):]
    assert body.index('ssh_port_phase1 "$WT"') < body.index('relay_personal_key_phase1 "$WT"') \
        < body.index('host_state_phase1 "$WT"')


# --------------------------------------------------------------------------- #
# 5. The host check
# --------------------------------------------------------------------------- #
def test_the_host_check_warns_about_a_held_back_migration(tmp_path: Path) -> None:
    from test_ssh_port import _hc_lab, _ssh_rows
    lab = _hc_lab(tmp_path, "relay", listen=(22,), sshd_ports=(22,))
    lab.host("root/.ssh/authorized_keys", AGENT_LINE)
    res = lab.run(role="relay")
    rows = _ssh_rows(res)
    assert [r[0] for r in rows] == ["WARN"], res.out
    assert "NOT moving 22 -> 54321" in rows[0][4]


def test_the_host_check_judges_key_only_only_with_a_personal_key(tmp_path: Path) -> None:
    from test_host_check import HostLab
    lab = HostLab(tmp_path)
    lab.host("etc/ssh/sshd_config", "Include /etc/ssh/sshd_config.d/*.conf\n")
    lab.host("root/.ssh/authorized_keys", AGENT_LINE)
    res = lab.run(role="relay", registry=False, repo=ROOT)
    assert [r for r in res.rows if r[3].endswith("00-vpnrelay-keyonly.conf")] == [], res.out
    lab.host("root/.ssh/authorized_keys", AGENT_LINE + OPERATOR_LINE)
    res = lab.run(role="relay", registry=False, repo=ROOT)
    assert [r for r in res.rows if r[3].endswith("00-vpnrelay-keyonly.conf")], res.out


# --------------------------------------------------------------------------- #
# 6. install.sh --relay
# --------------------------------------------------------------------------- #
def _install_run(tmp_path: Path, keys: str) -> subprocess.CompletedProcess[str]:
    from test_install_relay import _run
    app = tmp_path / "opt/vpn-service/scripts"
    app.mkdir(parents=True, exist_ok=True)
    (app / "vpn-bot-ssh-port").write_bytes(HELPER.read_bytes())
    auth = tmp_path / "root/.ssh/authorized_keys"
    auth.parent.mkdir(parents=True, exist_ok=True)
    auth.write_text(keys, encoding="utf-8")
    return _run(tmp_path, f'AUTH_KEYS="{auth}"\nINSTALL_LOG="$T/install.log"\n'
                          'relay_count_personal_keys\necho "N=${RELAY_PERSONAL_KEYS}"\nrelay_personal_key_warning\n')


def test_install_says_it_in_a_frame_without_a_personal_key(tmp_path: Path) -> None:
    res = _install_run(tmp_path, AGENT_LINE)
    assert res.returncode == 0, res.stderr
    assert "N=0" in res.stdout
    assert "НЕТ ВАШЕГО ЛИЧНОГО КЛЮЧА" in res.stderr and "НЕ перенесёт SSH-порт" in res.stderr


def test_install_says_nothing_with_one(tmp_path: Path) -> None:
    res = _install_run(tmp_path, AGENT_LINE + OPERATOR_LINE)
    assert res.returncode == 0, res.stderr
    assert "N=1" in res.stdout and "!!!" not in res.stderr


# --------------------------------------------------------------------------- #
# 7. The bot
# --------------------------------------------------------------------------- #
from services.relay_ssh import AgentReply  # noqa: E402
from services.relays import RelayAgentError, RelayService, _slim, no_personal_key, personal_keys_of  # noqa: E402


@pytest.mark.parametrize(
    ("status", "want"),
    [({"personal_keys": 0}, 0), ({"personal_keys": 2}, 2), ({}, None), ({"personal_keys": "0"}, None),
     ({"personal_keys": True}, None), ({"personal_keys": -1}, None), (None, None)],
)
def test_personal_keys_of(status: dict[str, Any] | None, want: int | None) -> None:
    assert personal_keys_of(status) == want


def test_the_status_keeps_the_count() -> None:
    assert _slim({"personal_keys": 0, "junk": "x"}) == {"personal_keys": 0}


def test_the_agents_refusal_is_a_clear_error() -> None:
    reply = AgentReply(4, {"ok": False, "error": "no key", "ssh_port": {"refused": "no_personal_key"}})
    assert no_personal_key(reply)
    relay = SimpleNamespace(name="he3")
    with pytest.raises(RelayAgentError) as err:
        RelayService._require_ok(reply, relay)  # type: ignore[arg-type]
    assert err.value.key == "relay_no_personal_key" and err.value.params == {"name": "he3"}
    assert not no_personal_key(AgentReply(4, {"ok": False, "error": "x"}))


def _relay(personal: int | None, *, paired_at: str = "2026-12-18T10:00:00") -> Any:
    from models.dto import Relay, RelayAgent
    status: dict[str, object] = {} if personal is None else {"personal_keys": personal}
    agent_ = RelayAgent(
        ssh_host="163.5.153.95", ssh_port=22, host_key="ssh-ed25519 AAAA", target_host="vpn.example.com",
        tcp_ports=(443,), udp_ports=(443,), agent_version="9", paired_at=paired_at, last_status=status,
        last_status_at="2026-12-18T10:00:00",
    )
    return Relay(id=7, name="he3", label="HE3", host="he3.example.com", source_ips=(), enabled=True,
                 in_subscriptions=True, note=None, created_at="2026-12-01T00:00:00", updated_at="2026-12-01T00:00:00",
                 created_by=None, updated_by=None, agent=agent_)


def test_the_card_says_it_in_bold() -> None:
    from bot.relays import relay_card_text
    from i18n import t
    text = relay_card_text(_relay(0), active_keys=0, probe=None)
    assert t("relay_personal_key_card_warning") in text and "<b>" in t("relay_personal_key_card_warning")
    assert t("relay_personal_key_card_warning") not in relay_card_text(_relay(1), active_keys=0, probe=None)
    assert t("relay_personal_key_card_warning") not in relay_card_text(_relay(None), active_keys=0, probe=None)


@pytest.mark.parametrize(("personal", "shown"), [(0, True), (2, True), (None, False)])
def test_the_card_says_the_count(personal: int | None, shown: bool) -> None:
    from bot.relays import relay_card_text
    from i18n import t
    text = relay_card_text(_relay(personal), active_keys=0, probe=None)
    line = t("relay_agent_status_personal_keys", count=personal)
    assert (line in text) is shown, text


class _Meta:
    def __init__(self) -> None:
        self.data: dict[str, str] = {}

    async def get_meta(self, key: str) -> str | None:
        return self.data.get(key)

    async def set_meta(self, key: str, value: str) -> None:
        self.data[key] = value


def test_the_superadmins_are_told_once_per_pairing_and_again_after_a_key_went() -> None:
    from services.relay_personal_key import PersonalKeyMonitor

    sent: list[tuple[str, Any]] = []

    async def send(text: str, markup: Any) -> None:
        sent.append((text, markup))

    monitor = PersonalKeyMonitor(store=_Meta(), admin_ids={1}, send=send)

    async def go() -> None:
        relay = _relay(0)
        await monitor.relay_status(relay, {"personal_keys": 0})
        await monitor.relay_status(relay, {"personal_keys": 0})
        assert len(sent) == 1 and "he3" in sent[0][0] and "<b>" in sent[0][0]
        await monitor.relay_status(relay, {})          # an older agent: says nothing
        await monitor.relay_status(relay, {"personal_keys": 1})
        await monitor.relay_status(relay, {"personal_keys": 0})
        assert len(sent) == 2, "lost again: told again"
        await monitor.relay_status(_relay(0, paired_at="2026-12-19T00:00:00"), {"personal_keys": 0})
        assert len(sent) == 3, "a new pairing is told"

    asyncio.run(go())


def test_the_deploy_warning_has_a_message() -> None:
    from i18n import _CATALOGS
    for catalog in _CATALOGS.values():
        assert "deploy_warn_no_personal_key" in catalog


def test_the_helpers_are_python_without_a_venv() -> None:
    # The relay has no venv: the rule runs under the system python with -I, stdlib only.
    proc = subprocess.run([sys.executable, "-I", str(HELPER), "--help"], capture_output=True, text=True,
                          check=False, timeout=30)
    assert proc.returncode == 0 and "personal-keys" in proc.stdout
