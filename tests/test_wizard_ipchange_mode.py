"""The wizard's «ipchange» mode (scripts/wizard/vpn-bot-wizard-ipchange) end to end on a fake host.

The launcher's runner drives the contract plan → apply → verify → rollback; `ip`, `awg`,
`ss`, `systemctl` and `systemd-run` are stubs on a state directory (the WARP anti-loop
routes are files), and a thread plays the bot: it reads the run's status file like the
bot's monitor does and answers each `ask` into /run/vpn-bot/wizard/ under the fake root.

VPN_BOT_WIZARD_SELFTEST=1 (tests/test_wizard_helpers.py's Host): nothing here touches the
host the suite runs on.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from test_wizard_helpers import WIZ, Host, finished

pytestmark = pytest.mark.timeout(120)

OLD = "198.51.100.1"
NEW = "203.0.113.50"
OLD_GW = "198.51.100.254"
NEW_GW = "203.0.113.1"
ENDPOINT = "162.159.192.1"
TABLE = 51628  # 0xc9ac
ENV = (
    "BOT_TOKEN=123456789:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA\n"
    "# the main server\n"
    f"XRAY_PUBLIC_HOST={OLD}\n"
    f'HYSTERIA2_HOST="{OLD}"\n'
    "HYSTERIA2_SNI=vpn.example.net\n"
    f"AWG_ENDPOINT_HOST={OLD}  # the AWG endpoint\n"
    f"SOCKS5_HOST={OLD}\n"
    "MTPROTO_HOST=proxy.example.net\n"
    "XRAY_PUBLIC_PORT=443\n"
    f"DEFAULT_PROXY_HOST=192.0.2.80\n"
)
IP_STUB = rf'''
st="$SD/net"
case "$*" in
  "-4 route show default") echo "default via $(cat "$st/gw") dev eth0 proto dhcp metric 100" ;;
  "-4 -o addr show dev eth0 scope global")
    for a in $(cat "$st/addrs"); do echo "2: eth0    inet $a/24 brd 0.0.0.0 scope global dynamic eth0"; done ;;
  "-4 route show {ENDPOINT}/32") cat "$st/route_main" 2>/dev/null || true ;;
  "-4 route show {ENDPOINT}/32 table {TABLE}") cat "$st/route_t" 2>/dev/null || true ;;
  "-4 route replace {ENDPOINT}/32 "*)
    [ -f "$st/fail_replace" ] && {{ rm -f "$st/fail_replace"; echo "RTNETLINK answers: Network is unreachable"; exit 2; }}
    all="$*"; rest="${{all#-4 route replace {ENDPOINT}/32 }}"
    if [[ "$rest" == *" table {TABLE}" ]]; then echo "{ENDPOINT} ${{rest% table {TABLE}}}" > "$st/route_t"
    else echo "{ENDPOINT} $rest" > "$st/route_main"; fi ;;
  "-4 route del {ENDPOINT}/32 table {TABLE}") rm -f "$st/route_t" ;;
  "-4 route del {ENDPOINT}/32") rm -f "$st/route_main" ;;
  *) exit 1 ;;
esac
'''
AWG_STUB = rf'''
[ -f "$SD/net/warp_down" ] && exit 1
case "$*" in
  "show out-warp fwmark") echo 0xc9ac ;;
  "show out-warp endpoints") printf 'PUBKEY=\t{ENDPOINT}:2408\n' ;;
  *) exit 1 ;;
esac
'''
SS_STUB = 'echo "LISTEN 0 4096 0.0.0.0:443 0.0.0.0:*"\n'


class FakeBot(threading.Thread):
    """Answers the run's asks as the bot would (canned answers per `what`)."""

    def __init__(self, host: Host, run_id: int, answers: dict[str, dict[str, Any]]) -> None:
        super().__init__(daemon=True)
        self.host, self.run_id, self.answers = host, run_id, answers
        self.asked: list[dict[str, Any]] = []
        self.done = threading.Event()

    def run(self) -> None:
        seen: set[str] = set()
        status = self.host.root / "var" / "lib" / "vpn-bot-wizard" / f"{self.run_id}.status"
        out = self.host.root / "run" / "vpn-bot" / "wizard"
        while not self.done.is_set():
            try:
                lines = status.read_text(encoding="utf-8").splitlines()
            except OSError:
                lines = []
            for line in lines:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if event.get("event") != "ask" or event["nonce"] in seen:
                    continue
                seen.add(event["nonce"])
                self.asked.append(event)
                answer = self.answers.get(event["what"])
                if answer is None:
                    continue
                out.mkdir(parents=True, exist_ok=True)
                # Atomically, as the bot does (services/ip_change.py _write_answer): the wizard
                # polls for the name, and a file it finds before its bytes is refused as not JSON.
                path = out / f"{self.run_id}.{event['nonce']}.json"
                tmp = out / f".answer.{event['nonce']}.json"
                tmp.write_text(json.dumps({"run": self.run_id, "nonce": event["nonce"], **answer}), encoding="utf-8")
                tmp.chmod(0o600)
                os.replace(tmp, path)
            time.sleep(0.05)

    def __enter__(self) -> FakeBot:
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.done.set()
        self.join(timeout=5)


BOT_PLAN = {"ok": True, "changes": 2, "digest": "00000000000000ab",
            "lines": [f"A record (the bot's, fallback_origin): origin.example.net {OLD} → {NEW}",
                      f"switched names: vpn.example.net {OLD} → {NEW}"],
            "warnings": [], "blocking": []}
BOT_OK = {"ok": True, "text": "2 change(s)", "items": [{"level": "green", "key": "dns", "text": f"origin.example.net → {NEW}"}]}
BOT_VERIFY_OK = {"ok": True, "text": f"relay he1 sees {NEW} and reaches 443",
                 "items": [{"level": "green", "key": "outside", "text": f"relay he1 forwards to {NEW} and reaches 443/tcp"}]}
BOT_VERIFY_FAIL = {"ok": False, "text": f"no relay sees {NEW}",
                   "items": [{"level": "red", "key": "outside", "text": f"relay he1: forwards to {OLD}"}]}


class IpHost(Host):
    def __init__(self, tmp: Path) -> None:
        super().__init__(tmp)
        self.net = self.bin.parent / "net"
        self.net.mkdir()
        (self.net / "gw").write_text(NEW_GW, encoding="utf-8")
        (self.net / "addrs").write_text(NEW, encoding="utf-8")
        (self.net / "route_main").write_text(f"{ENDPOINT} via {OLD_GW} dev eth0\n", encoding="utf-8")
        (self.net / "route_t").write_text(f"{ENDPOINT} via {OLD_GW} dev eth0\n", encoding="utf-8")
        self.env_path = self.file("/opt/vpn-service/.env")
        self.env_path.write_text(ENV, encoding="utf-8")
        self.env_path.chmod(0o640)
        self.stub("ip", IP_STUB)
        self.stub("awg", AWG_STUB)
        self.stub("ss", SS_STUB)
        ufw = self.file("/etc/ufw/user.rules")
        ufw.parent.mkdir(parents=True)
        ufw.write_text(f"### tuple ### allow tcp 9100 {OLD} any 0.0.0.0/0 in\n-A ufw-user-input -p tcp -d {OLD} --dport 9100 -j ACCEPT\n",
                       encoding="utf-8")
        danted = self.file("/etc/danted.conf")
        danted.write_text(f"logoutput: syslog\nexternal: {OLD}\n", encoding="utf-8")

    def phase(self, run_id: int, phase: str, old: str = OLD, new: str = NEW, **extra: str) -> Any:
        return self.run([str(WIZ / "vpn-bot-wizard"), "run", "--mode", "ipchange", "--run", str(run_id), "--phase", phase,
                         "--param", f"old={old}", "--param", f"new={new}"], **extra)

    def routes(self) -> tuple[str, str]:
        def read(name: str) -> str:
            path = self.net / name
            return path.read_text(encoding="utf-8").strip() if path.exists() else ""
        return read("route_main"), read("route_t")

    def env_text(self) -> str:
        return self.env_path.read_text(encoding="utf-8")


@pytest.fixture
def host(tmp_path: Path) -> IpHost:
    return IpHost(tmp_path)


def _plan(host: IpHost, run_id: int) -> dict[str, Any]:
    return next(e for e in host.events(run_id) if e["event"] == "plan")


def _steps(host: IpHost, run_id: int) -> dict[str, str]:
    return [e for e in host.events(run_id) if e["event"] == "steps"][-1]["steps"]


def test_the_plan_shows_every_point_that_depends_on_the_address(host: IpHost) -> None:
    with FakeBot(host, 1, {"plan": BOT_PLAN}) as bot:
        proc = host.phase(1, "plan")
    assert proc.returncode == 0, proc.stderr
    assert finished(host.events(1))["outcome"] == "planned"
    assert [a["what"] for a in bot.asked] == ["plan"] and bot.asked[0]["new"] == NEW
    text = _plan(host, 1)["text"]
    for line in (
        f"Change of the main server's address: {OLD} → {NEW}",
        f"WAN eth0: {NEW}, gateway {NEW_GW}",
        ".env (backed up first): 4 key(s)",
        f"XRAY_PUBLIC_HOST: {OLD} → {NEW}",
        f"HYSTERIA2_HOST: {OLD} → {NEW}",
        f"AWG_ENDPOINT_HOST: {OLD} → {NEW}",
        f"SOCKS5_HOST: {OLD} → {NEW}",
        "not touched (DNS names — their A records are the bot's): MTPROTO_HOST",
        f"WARP anti-loop {ENDPOINT}/32 (out-warp, main + table {TABLE}):",
        f"main: via {OLD_GW} dev eth0 → via {NEW_GW} dev eth0",
        f"table {TABLE}: via {OLD_GW} dev eth0 → via {NEW_GW} dev eth0",
        "a dead-man rolls the host back",
        f"UFW: 2 rule line(s) carry {OLD} — not the bot's",
        f"/etc/danted.conf:2: external: {OLD}",
        f"origin.example.net {OLD} → {NEW}",
        f"switched names: vpn.example.net {OLD} → {NEW}",
        "Verify: the new address on the WAN",
    ):
        assert line in text, line
    assert "DEFAULT_PROXY_HOST" not in text, "a key that holds another address is not the main server's"
    assert host.env_text() == ENV and host.routes() == (f"{ENDPOINT} via {OLD_GW} dev eth0",) * 2, "the plan changes nothing"
    assert set(_steps(host, 1).values()) == {"wait"}


def test_execute_changes_the_host_verifies_from_outside_and_restarts(host: IpHost) -> None:
    with FakeBot(host, 2, {"plan": BOT_PLAN, "apply": BOT_OK, "verify": BOT_VERIFY_OK}) as bot:
        assert host.phase(2, "plan").returncode == 0
        proc = host.phase(2, "execute")
    assert proc.returncode == 0, proc.stderr
    assert host.events(2)[-1]["outcome"] == "succeeded"
    assert [a["what"] for a in bot.asked] == ["plan", "apply", "verify"]
    assert bot.asked[1]["digest"] == BOT_PLAN["digest"], "apply carries the plan the bot made"
    env = host.env_text()
    for key in ("XRAY_PUBLIC_HOST", "AWG_ENDPOINT_HOST", "SOCKS5_HOST"):
        assert f"{key}={NEW}" in env
    assert f'HYSTERIA2_HOST="{NEW}"' in env and "# the AWG endpoint" in env and "# the main server" in env
    assert "DEFAULT_PROXY_HOST=192.0.2.80" in env and "MTPROTO_HOST=proxy.example.net" in env
    assert (host.env_path.stat().st_mode & 0o777) == 0o640
    assert host.routes() == (f"{ENDPOINT} via {NEW_GW} dev eth0",) * 2
    assert _steps(host, 2) == {"ipc_env": "ok", "ipc_netplan": "skip", "ipc_warp": "ok", "ipc_dns": "ok", "ipc_check": "ok",
                               "ipc_external": "ok", "ipc_restart": "ok"}
    deadman = [e["state"] for e in host.events(2) if e["event"] == "deadman"]
    assert deadman == ["armed", "disarmed"]
    assert any("--on-active=1900" in c for c in host.calls_of("systemd-run"))
    assert "systemctl try-restart vpn-bot-subscription.service" in host.calls_of("systemctl")
    assert "systemctl try-restart --no-block vpn-bot.service" in host.calls_of("systemctl")
    items = {e["key"]: e for e in host.events(2) if e["event"] == "item"}
    assert items["outside"]["level"] == "green" and items["listen"]["level"] == "green"
    result = [e for e in host.events(2) if e["event"] == "result"][-1]
    assert result["verdict"] == "ok" and f"{OLD} → {NEW}" in result["text"]


def test_the_subscription_endpoint_starts_with_the_new_address(host: IpHost) -> None:
    """The endpoint reads /etc/vpn-bot/env/subscription.env, never .env: a restart without that
    file cut again would hand clients the old address until the next deploy."""
    sub_env = host.subscription_env()
    assert OLD in sub_env.read_text(encoding="utf-8")
    with FakeBot(host, 7, {"plan": BOT_PLAN, "apply": BOT_OK, "verify": BOT_VERIFY_OK}):
        assert host.phase(7, "plan").returncode == 0
        assert host.phase(7, "execute").returncode == 0
    text = sub_env.read_text(encoding="utf-8")
    assert NEW in text and OLD not in text
    assert (sub_env.stat().st_mode & 0o777) == 0o640
    calls = host.calls.read_text(encoding="utf-8").splitlines()
    rendered = next(i for i, c in enumerate(calls) if c.startswith("python3 ") and " render subscription " in c)
    assert rendered < calls.index("systemctl try-restart vpn-bot-subscription.service")


def test_a_failed_outside_check_rolls_the_host_back(host: IpHost) -> None:
    with FakeBot(host, 3, {"plan": BOT_PLAN, "apply": BOT_OK, "verify": BOT_VERIFY_FAIL}):
        assert host.phase(3, "plan").returncode == 0
        host.phase(3, "execute")
    assert host.events(3)[-1]["outcome"] == "rolled_back"
    assert host.env_text() == ENV
    assert host.routes() == (f"{ENDPOINT} via {OLD_GW} dev eth0",) * 2
    assert [e["state"] for e in host.events(3) if e["event"] == "deadman"] == ["armed", "disarmed"]
    assert not any("try-restart" in c for c in host.calls_of("systemctl")), "nothing restarts after a rollback"
    result = [e for e in host.events(3) if e["event"] == "result"][-1]
    assert "rolled back" in result["text"] and "the bot puts its DNS records back itself" in result["text"]


def test_a_failed_bot_step_rolls_the_host_back(host: IpHost) -> None:
    with FakeBot(host, 4, {"plan": BOT_PLAN, "apply": {"ok": False, "text": "dns_err_record_foreign",
                                                      "items": [{"level": "red", "key": "dns", "text": "x"}]}}):
        assert host.phase(4, "plan").returncode == 0
        host.phase(4, "execute")
    assert host.events(4)[-1]["outcome"] == "rolled_back"
    assert host.env_text() == ENV and host.routes() == (f"{ENDPOINT} via {OLD_GW} dev eth0",) * 2
    assert _steps(host, 4)["ipc_dns"] == "fail"


def test_a_route_that_cannot_be_replaced_rolls_back(host: IpHost) -> None:
    with FakeBot(host, 5, {"plan": BOT_PLAN, "apply": BOT_OK}):
        assert host.phase(5, "plan").returncode == 0
        (host.net / "fail_replace").write_text("", encoding="utf-8")  # the first replace fails, once
        host.phase(5, "execute")
    assert host.events(5)[-1]["outcome"] == "rolled_back"
    assert _steps(host, 5)["ipc_warp"] == "fail"
    assert host.env_text() == ENV
    assert host.routes() == (f"{ENDPOINT} via {OLD_GW} dev eth0",) * 2


def test_the_deadman_rolls_back_a_run_whose_unit_died(host: IpHost) -> None:
    with FakeBot(host, 6, {"plan": BOT_PLAN, "apply": BOT_OK}):
        assert host.phase(6, "plan").returncode == 0
        apply = host.helper("vpn-bot-wizard-ipchange", "apply", "--run", "6", "--param", f"old={OLD}", "--param", f"new={NEW}")
    assert apply.returncode == 0, apply.stderr
    assert f"XRAY_PUBLIC_HOST={NEW}" in host.env_text()  # …and the unit died here: no verify
    rollback = host.helper("vpn-bot-wizard-ipchange", "rollback", "--run", "6", "--deadman", "--param", f"old={OLD}",
                           "--param", f"new={NEW}")
    assert rollback.returncode == 0, rollback.stderr
    assert host.env_text() == ENV and host.routes() == (f"{ENDPOINT} via {OLD_GW} dev eth0",) * 2
    result = [e for e in host.events(6) if e["event"] == "result"][-1]
    assert "by the dead-man" in result["text"]
    again = host.helper("vpn-bot-wizard-ipchange", "rollback", "--run", "6", "--param", f"old={OLD}", "--param", f"new={NEW}")
    assert again.returncode == 0 and "already rolled back" in [e for e in host.events(6) if e["event"] == "result"][-1]["text"]


def test_the_new_address_must_be_on_the_wan(host: IpHost) -> None:
    (host.net / "addrs").write_text(OLD, encoding="utf-8")
    with FakeBot(host, 7, {"plan": BOT_PLAN}):
        host.phase(7, "plan")
    assert finished(host.events(7))["outcome"] == "failed"
    text = _plan(host, 7)["text"]
    assert f"⛔ {NEW} is not on eth0 ({OLD})" in text and "in the hoster's panel" in text
    assert f"{OLD} is still on eth0" in text


def test_a_silent_bot_blocks_the_plan(host: IpHost) -> None:
    host.phase(8, "plan", VPN_BOT_WIZARD_SELFTEST_ASK_TIMEOUT="1")
    assert finished(host.events(8))["outcome"] == "failed"
    assert "the bot did not answer" in _plan(host, 8)["text"]
    answered = [e for e in host.events(8) if e["event"] == "answered"]
    assert answered and answered[-1]["timeout"] is True


def test_a_host_without_warp_and_an_env_on_names_changes_only_the_bots_part(host: IpHost) -> None:
    (host.net / "warp_down").write_text("", encoding="utf-8")
    host.env_path.write_text("XRAY_PUBLIC_HOST=vpn.example.net\nHYSTERIA2_HOST=vpn.example.net\n", encoding="utf-8")
    with FakeBot(host, 9, {"plan": BOT_PLAN, "apply": BOT_OK, "verify": BOT_VERIFY_OK}):
        assert host.phase(9, "plan").returncode == 0
        text = _plan(host, 9)["text"]
        assert "WARP: not up here" in text and f".env: no key holds {OLD}" in text
        assert host.phase(9, "execute").returncode == 0
    assert host.events(9)[-1]["outcome"] == "succeeded"
    assert _steps(host, 9) == {"ipc_env": "skip", "ipc_netplan": "skip", "ipc_warp": "skip", "ipc_dns": "ok", "ipc_check": "ok",
                               "ipc_external": "ok", "ipc_restart": "skip"}
    assert not host.calls_of("systemd-run"), "nothing on the host changes: no dead-man"
    assert not any("try-restart" in c for c in host.calls_of("systemctl")), ".env unchanged: no restart"


def test_nothing_to_do_is_a_noop_plan(host: IpHost) -> None:
    (host.net / "warp_down").write_text("", encoding="utf-8")
    host.env_path.write_text("XRAY_PUBLIC_HOST=vpn.example.net\n", encoding="utf-8")
    with FakeBot(host, 10, {"plan": {**BOT_PLAN, "changes": 0, "lines": []}}):
        assert host.phase(10, "plan").returncode == 0
    plan = _plan(host, 10)
    assert plan["noop"] is True and "Nothing to change" in plan["text"]


def test_the_bots_answer_is_read_only_as_the_bots_plain_file(host: IpHost, tmp_path: Path) -> None:
    import importlib.machinery
    import importlib.util
    import sys

    env = host.env()
    old = {k: os.environ.get(k) for k in env}
    os.environ.update(env)
    try:
        loader = importlib.machinery.SourceFileLoader("vpn_bot_wizard_lib_answers", str(WIZ / "vpn-bot-wizard-lib"))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        assert spec is not None
        lib = importlib.util.module_from_spec(spec)
        sys.modules[loader.name] = lib
        loader.exec_module(lib)
        out = host.root / "run" / "vpn-bot" / "wizard"
        out.mkdir(parents=True)
        nonce = "00000000000000cd"
        assert lib.read_bot_answer(11, nonce) is None
        target = tmp_path / "elsewhere.json"
        target.write_text(json.dumps({"run": 11, "nonce": nonce, "ok": True}), encoding="utf-8")
        (out / f"11.{nonce}.json").symlink_to(target)
        with pytest.raises(lib.WizardError):
            lib.read_bot_answer(11, nonce)
        (out / f"11.{nonce}.json").unlink()
        (out / f"11.{nonce}.json").write_text(json.dumps({"run": 12, "nonce": nonce, "ok": True}), encoding="utf-8")
        with pytest.raises(lib.WizardError):
            lib.read_bot_answer(11, nonce)
        (out / f"11.{nonce}.json").write_text(json.dumps({"run": 11, "nonce": nonce, "ok": True}), encoding="utf-8")
        assert lib.read_bot_answer(11, nonce) == {"run": 11, "nonce": nonce, "ok": True}
        assert not (out / f"11.{nonce}.json").exists(), "read once, then removed"
        with pytest.raises(lib.WizardError):
            lib.answer_path(11, "../../etc/passwd")
    finally:
        for key, value in old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def test_the_helper_speaks_the_contract(host: IpHost) -> None:
    helper = "vpn-bot-wizard-ipchange"
    assert host.helper(helper, "shell", "--run", "1").returncode == 2
    assert host.helper(helper, "plan").returncode == 2
    assert host.helper(helper, "plan", "--run", "1", "--param", "old=1.2.3").returncode == 2
    assert host.helper(helper, "apply", "--run", "1", "--deadman").returncode == 2
    # apply without a plan changes nothing
    assert host.helper(helper, "apply", "--run", "99", "--param", f"old={OLD}", "--param", f"new={NEW}").returncode != 0
    assert host.env_text() == ENV


# ── the self-check's netplan item ─────────────────────────────────────────────

NETPLAN_DHCP = """network:
  version: 2
  ethernets:
    eth0:
      match:
        macaddress: "52:54:00:12:34:56"
      dhcp4: true
      set-name: eth0
"""
NETPLAN_STATIC = f"""# written by the hoster
network:
  version: 2
  ethernets:
    ens3:
      match:
        name: eth0
      addresses:
        - {OLD}/24
      routes:
        - to: default
          via: {OLD_GW}
      dhcp4: no
"""


def _netplan_item(host: IpHost, run_id: int) -> dict[str, Any]:
    proc = host.launcher("run", "--mode", "selfcheck", "--run", str(run_id), "--phase", "execute")
    assert proc.returncode == 0, proc.stderr
    return next(e for e in host.events(run_id) if e["event"] == "item" and e["key"] == "netplan")


@pytest.mark.parametrize(("body", "level", "msg"), [
    (NETPLAN_DHCP, "green", "netplan_dhcp"),
    (NETPLAN_STATIC, "yellow", "netplan_static"),
    ("network:\n  version: 2\n  ethernets:\n    eth1:\n      dhcp4: true\n", "green", "netplan_no_wan"),
])
def test_the_selfcheck_says_how_the_wan_gets_its_address(host: IpHost, body: str, level: str, msg: str) -> None:
    netplan = host.file("/etc/netplan/50-cloud-init.yaml")
    netplan.parent.mkdir(parents=True)
    netplan.write_text(body, encoding="utf-8")
    (host.net / "addrs").write_text(OLD, encoding="utf-8")   # what netplan says is what the server has
    item = _netplan_item(host, 20)
    assert (item["level"], item["msg"]) == (level, msg)
    if msg == "netplan_static":
        assert item["args"]["addresses"] == f"{OLD}/24" and "only the hoster's panel helps then" in item["text"]


def test_the_selfcheck_without_netplan_is_green(host: IpHost) -> None:
    item = _netplan_item(host, 21)
    assert (item["level"], item["msg"]) == ("green", "netplan_absent")


def test_the_selfcheck_sees_the_address_the_next_reboot_would_bring_back(host: IpHost) -> None:
    netplan = host.file("/etc/netplan/50-cloud-init.yaml")
    netplan.parent.mkdir(parents=True)
    netplan.write_text(NETPLAN_STATIC, encoding="utf-8")   # the server works with NEW
    item = _netplan_item(host, 22)
    assert (item["level"], item["msg"], item["fix"]) == ("red", "netplan_stale", ["netplan"])
    assert (item["args"]["old"], item["args"]["new"]) == (OLD, NEW)


# ── netplan: the address for the next boot ────────────────────────────────────

ONE_STATIC = f"""network:
  version: 2
  ethernets:
    eth0:
      match:
        macaddress: "52:54:00:12:34:56"
      addresses:
      - "{OLD}/24"
      - "2001:db8::10/64"
      nameservers:
        addresses:
        - 192.0.2.53
      set-name: "eth0"
      routes:
      - metric: 100
        to: "default"
        via: "{OLD_GW}"
      - to: "::/0"
        via: "2001:db8::1"
"""
GATEWAY4 = f"""network:
  version: 2
  ethernets:
    eth0:
      addresses:
      - "{OLD}/24"
      gateway4: {OLD_GW}
"""
# What netplan 1.1 of Ubuntu 24.04 does (tried): a list is added to, null takes a key away, a definition kept
# in two files ends in the last of them and a file left empty goes, a warning about gateway4 comes on stderr.
NETPLAN_STUB = r'''#!%(python)s -I
import importlib.machinery, importlib.util, json, os, sys
from pathlib import Path
base = Path(%(base)r)
with open(base / "calls", "a") as fh:
    fh.write("netplan " + " ".join(sys.argv[1:]) + "\n")
os.environ["VPN_BOT_WIZARD_SELFTEST"] = "1"
loader = importlib.machinery.SourceFileLoader("ipchange", %(helper)r)
helper = importlib.util.module_from_spec(importlib.util.spec_from_loader("ipchange", loader))
loader.exec_module(helper)
verb, _, root, *rest = sys.argv[1:]
if (base / ("fail_" + verb)).exists():
    sys.exit("netplan: " + verb + " says no")
if verb == "generate":
    sys.exit(0)
files = sorted((Path(root) / "etc/netplan").glob("*.yaml"))
merged = {}
for path in files:
    for name, body in ((helper.tree(path.read_text()) or {}).get("network", {}).get("ethernets") or {}).items():
        merged.setdefault(name, {}).update(body)
def dump(value, pad=""):
    if isinstance(value, dict):
        return "".join(f"{pad}{k}: {json.dumps(v)}\n" if not isinstance(v, (dict, list)) else f"{pad}{k}:\n" + dump(v, pad + "  " * isinstance(v, dict))
                       for k, v in value.items())
    return "".join(f"{pad}- {json.dumps(v)}\n" if not isinstance(v, dict) else pad + "- " + dump(v, pad + "  ")[len(pad) + 2:] for v in value)
if verb == "get":
    print(dump(merged.get(rest[0], merged) if rest[0] != "ethernets" else merged), end="")
    if any("gateway4" in body for body in merged.values()):
        print("\n** (process:1): WARNING **: 11:10:24.048: `gateway4` has been deprecated, use default routes instead.", file=sys.stderr)
    sys.exit(0)
key, _, raw = rest[0].partition("=")
_, name, field = key.split(".")
value = None if raw == "null" else json.loads(raw) if raw[0] in "[{" else raw
if value is None:
    merged[name].pop(field, None)
elif isinstance(value, list):
    merged[name][field] = [*merged[name].get(field, []), *(v for v in value if v not in merged[name].get(field, []))]
else:
    merged[name][field] = value
files[-1].write_text("network:\n  version: 2\n  ethernets:\n" + dump(merged, "    "))
for path in files[:-1]:
    path.unlink()
'''
REAL = shutil.which("netplan")


@pytest.fixture(params=["as-tried", pytest.param("real", marks=pytest.mark.skipif(REAL is None, reason="no netplan here"))])
def netplan(request: pytest.FixtureRequest, host: IpHost) -> IpHost:
    """netplan on the fake root: as it was tried, and the real one where there is one (its `generate`
    reloads udev and systemd of the host it runs on: never here)."""
    base = host.bin.parent / "netplan"
    base.mkdir()
    tool = host.bin / "netplan"
    if request.param == "as-tried":
        tool.write_text(NETPLAN_STUB % {"python": sys.executable, "base": str(base), "helper": str(WIZ / "vpn-bot-wizard-ipchange")}, encoding="utf-8")
    else:
        tool.write_text(f'#!/bin/bash\necho "netplan $*" >> "{base}/calls"\n[[ -e "{base}/fail_$1" ]] && {{ echo "says no" >&2; exit 1; }}\n'
                        f'[[ "$1" == generate ]] && exit 0\nexec "{REAL}" "$@"\n', encoding="utf-8")
    tool.chmod(0o755)
    host.file("/etc/netplan/50-cloud-init.yaml").parent.mkdir(parents=True)
    return host


def _config(host: IpHost, body: str, name: str = "50-cloud-init.yaml") -> Path:
    path = host.file(f"/etc/netplan/{name}")
    path.write_text(body, encoding="utf-8")
    path.chmod(0o600)
    return path


def _calls(host: IpHost, verb: str) -> list[str]:
    log = host.bin.parent / "netplan" / "calls"
    return [line for line in log.read_text(encoding="utf-8").splitlines() if line.startswith(f"netplan {verb}")] if log.exists() else []


def _whole(host: IpHost, run_id: int, *, verify: dict[str, Any] = BOT_VERIFY_OK) -> None:
    nothing = {"ok": True, "changes": 0, "digest": "", "lines": [], "warnings": [], "blocking": []}
    with FakeBot(host, run_id, {"plan": nothing, "apply": BOT_OK, "verify": verify}):
        assert host.phase(run_id, "plan").returncode == 0
        host.phase(run_id, "execute")


@pytest.mark.parametrize("body", [ONE_STATIC, GATEWAY4], ids=["routes", "gateway4"])
def test_the_old_static_address_is_replaced_for_the_next_boot(netplan: IpHost, body: str) -> None:
    path = _config(netplan, body)
    _whole(netplan, 30)
    assert netplan.events(30)[-1]["outcome"] == "succeeded", netplan.events(30)[-3:]
    text = path.read_text(encoding="utf-8")
    assert OLD not in text and OLD_GW not in text and f"{NEW}/24" in text and NEW_GW in text
    if body is ONE_STATIC:
        for kept in ("52:54:00:12:34:56", "2001:db8::10/64", "2001:db8::1", "192.0.2.53", "metric: 100"):
            assert kept in text, kept
        assert text.count(NEW_GW) == 1
    assert _steps(netplan, 30)["ipc_netplan"] == "ok"
    assert f"netplan (backed up first), eth0: {OLD}/24 → {NEW}/24, gateway {NEW_GW}" in _plan(netplan, 30)["text"]
    assert len(_calls(netplan, "generate")) == 1 and not _calls(netplan, "apply") and not _calls(netplan, "try")
    # Nothing is left to do.
    _whole(netplan, 31)
    assert "ipc_netplan" not in {k for k, v in _steps(netplan, 31).items() if v == "ok"}


def test_a_gateway_outside_the_new_network_is_on_link(netplan: IpHost) -> None:
    (netplan.net / "gw").write_text("192.0.2.1", encoding="utf-8")
    path = _config(netplan, ONE_STATIC)
    _whole(netplan, 32)
    assert netplan.events(32)[-1]["outcome"] == "succeeded"
    assert "on-link: true" in path.read_text(encoding="utf-8") and "192.0.2.1" in path.read_text(encoding="utf-8")


@pytest.mark.parametrize("fail", ["generate", "set", "outside"])
def test_a_failure_puts_every_file_back(netplan: IpHost, fail: str) -> None:
    first = _config(netplan, "network:\n  version: 2\n  ethernets:\n    eth0:\n      dhcp6: false\n")
    second = _config(netplan, ONE_STATIC, "90-hoster.yaml")
    before = {p.name: p.read_bytes() for p in (first, second)}
    if fail != "outside":
        (netplan.bin.parent / "netplan" / f"fail_{fail}").write_text("")
    _whole(netplan, 33, verify=BOT_VERIFY_FAIL if fail == "outside" else BOT_VERIFY_OK)
    outcome = netplan.events(33)[-1]["outcome"]
    # `generate` that refuses refuses after the way back too: said, the files are back all the same.
    assert outcome == ("failed" if fail == "generate" else "rolled_back"), outcome
    assert {p.name: p.read_bytes() for p in first.parent.glob("*.yaml")} == before
    assert netplan.env_text() == ENV


UNUSUAL = {
    "two-addresses": (ONE_STATIC.replace('      - "2001:db8::10/64"\n', '      - "192.0.2.77/24"\n'), "several IPv4 addresses"),
    "dhcp-too": (ONE_STATIC.replace("      nameservers:", "      dhcp4: true\n      nameservers:"), "by DHCP next to the static one"),
    "own-route": (ONE_STATIC.replace('      - to: "::/0"\n        via: "2001:db8::1"\n', f'      - to: "192.0.2.0/24"\n        via: "{OLD_GW}"\n'),
                  "routes of its own"),
    "no-gateway": (GATEWAY4.replace(f"      gateway4: {OLD_GW}\n", ""), "routes of its own"),
    "another-card": (ONE_STATIC.replace("    eth0:", "    lan0:").replace('"eth0"', '"lan0"'), "does not describe eth0"),
    "broken": ("network: [\n" + f"# {OLD}\n", ""),
}


@pytest.mark.parametrize("case", sorted(UNUSUAL))
def test_an_unusual_network_is_shown_and_left_alone(netplan: IpHost, case: str) -> None:
    body, why = UNUSUAL[case]
    path = _config(netplan, body)
    with FakeBot(netplan, 34, {"plan": BOT_PLAN}):
        assert netplan.phase(34, "plan").returncode == 0
    text = _plan(netplan, 34)["text"]
    assert f"netplan holds {OLD}" in text and why in text and "/etc/netplan/50-cloud-init.yaml:" in text
    assert path.read_text(encoding="utf-8") == body and not _calls(netplan, "set") and not _calls(netplan, "generate")
    assert netplan.events(34)[-1]["outcome"] == "planned", "the rest of the change goes on"


def test_an_address_the_server_does_not_have_is_the_hosters_to_give(netplan: IpHost) -> None:
    (netplan.net / "addrs").write_text(OLD, encoding="utf-8")
    path = _config(netplan, ONE_STATIC)
    with FakeBot(netplan, 35, {"plan": BOT_PLAN}):
        netplan.phase(35, "plan")
    text = _plan(netplan, 35)["text"]
    assert "the hoster has not given it to the server yet" in text and "netplan holds" not in text
    assert netplan.events(35)[-1]["outcome"] == "failed" and path.read_text(encoding="utf-8") == ONE_STATIC
