"""scripts/vpn-relay-setup: what the bot runs on a server that becomes a relay (docs/relay.md «The bot
installs a relay»), on a fake host — and scripts/install.sh's own part of it: the codes and the steps.

The two files share rules (the free space, the tools, whether sshd lets the bot's key in): both are run
on the same input here.
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import io
import json
import re
import stat
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from bot.relay_setup_views import CODES, INSTALL_STEPS
from test_install_relay import UBUNTU_SSHD_T, _ok, _run

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "vpn-relay-setup"
INSTALL = (ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")
BLOB = "AAAAC3NzaC1lZDI1NTE5AAAAI" + "B" * 43
OWNER = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI" + "C" * 43 + " owner@laptop"
HOSTERS = f"ssh-ed25519 {BLOB} from-the-panel"
CODE = "x" * 200
WANT = {"blob": BLOB, "target": "vpn.example.net", "tcp": [443], "udp": [443], "commit": "a" * 40, "sha256": "",
        "installer_url": "https://raw.example.net/o/r/install.sh", "repo_url": "https://github.example.net/o/r.git"}


class Server:
    """A clean Ubuntu 24.04 as its tools show it; every call of a tool is a line of ``calls``."""

    def __init__(self, tmp: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root, self.bin, self.monkeypatch = tmp / "root", tmp / "bin", monkeypatch
        self.bin.mkdir()
        self.log = tmp / "calls"
        for path, text in {"/etc/os-release": 'ID=ubuntu\nVERSION_ID="24.04"\nPRETTY_NAME="Ubuntu 24.04.5 LTS"\n'}.items():
            self.write(path, text)
        for path in ("/run/systemd/system", "/opt", "/root/.ssh", "/etc/systemd/system", "/var/log"):
            (self.root / path[1:]).mkdir(parents=True, exist_ok=True)
        self.sshd = tmp / "sshd-T"
        self.sshd.write_text(UBUNTU_SSHD_T, encoding="utf-8")
        for name in ("sha256sum", "flock", "install", "mktemp", "tac", "cmp", "sed", "ip", "curl", "fuser", "connect", "getent", "ufw", "ss",
                     "systemd-run", "dpkg", "apt-get", "bash"):
            self.tool(name)
        self.tool("sshd", f'cat "{self.sshd}"')
        self.tool("id", "echo root")
        self.tool("systemctl", 'case "$1" in is-active|cat) exit 3;; esac')
        self.tool("ss", 'echo \'LISTEN 0 128 0.0.0.0:22 0.0.0.0:* users:(("sshd",pid=1,fd=3))\'')
        for name, value in {"SELFTEST": "1", "ROOT": str(self.root), "BIN": str(self.bin)}.items():
            monkeypatch.setenv(f"VPN_RELAY_SETUP_{name}", value)
        monkeypatch.delenv("SSH_CONNECTION", raising=False)
        monkeypatch.delenv("SSH_ORIGINAL_COMMAND", raising=False)
        loader = importlib.machinery.SourceFileLoader("vpn_relay_setup", str(SCRIPT))
        spec = importlib.util.spec_from_loader("vpn_relay_setup", loader)
        assert spec is not None
        self.module: ModuleType = importlib.util.module_from_spec(spec)
        loader.exec_module(self.module)
        self.source = SCRIPT.read_text(encoding="utf-8")

    def write(self, path: str, text: str) -> Path:
        at = self.root / path[1:]
        at.parent.mkdir(parents=True, exist_ok=True)
        at.write_text(text, encoding="utf-8")
        return at

    def tool(self, name: str, body: str = "") -> None:
        at = self.bin / name
        at.write_text(f'#!/bin/sh\necho "{name} $*" >> "{self.log}"\n{body}\n', encoding="utf-8")
        at.chmod(0o755)

    @property
    def calls(self) -> list[str]:
        return self.log.read_text(encoding="utf-8").splitlines() if self.log.exists() else []

    @property
    def keys(self) -> Path:
        return self.root / "root/.ssh/authorized_keys"

    def ask(self, *argv: str, request: str | None = None, stdin: str = "") -> tuple[int, dict[str, Any]]:
        """One call as the bot makes it: an action over the login, or a request of its key."""
        self.module.SOURCE = self.source if argv else ""
        self.monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(stdin.encode())))
        if request is not None:
            self.monkeypatch.setenv("SSH_ORIGINAL_COMMAND", request)
        out = io.StringIO()
        self.monkeypatch.setattr(sys, "stdout", out)
        try:
            rc = self.module.main(list(argv))
        finally:
            self.monkeypatch.setattr(sys, "stdout", sys.__stdout__)
            self.monkeypatch.delenv("SSH_ORIGINAL_COMMAND", raising=False)
        return rc, json.loads(out.getvalue())

    def act(self, action: str, **more: object) -> tuple[int, dict[str, Any]]:
        return self.ask(action, stdin=json.dumps({**WANT, "sha256": "b" * 64, **more}))

    def problems(self) -> list[str]:
        rc, said = self.act("preflight")
        assert rc == 0, said
        return [one["code"] for one in said["problems"]]


@pytest.fixture
def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Server:
    return Server(tmp_path, monkeypatch)


# ── preflight ────────────────────────────────────────────────────────────────
def test_a_clean_server_has_nothing_in_the_way_and_is_not_touched(server: Server) -> None:
    before = sorted(str(p) for p in server.root.rglob("*"))
    rc, said = server.act("preflight")
    assert rc == 0 and said["problems"] == []
    assert said["facts"]["ssh_ports"] == [22] and said["facts"]["relay"] is False
    assert sorted(str(p) for p in server.root.rglob("*")) == before
    assert not [c for c in server.calls if re.search(r"disable|enable|mask|systemd-run|apt-get|dpkg", c)]


def test_everything_in_the_way_comes_in_one_list(server: Server) -> None:
    server.write("/etc/os-release", 'ID=debian\nVERSION_ID="12"\nPRETTY_NAME="Debian GNU/Linux 12"\n')
    server.write("/etc/ufw/ufw.conf", "ENABLED=yes\n")
    server.tool("ufw", "echo 'Added user rules:'; echo 'ufw allow 22/tcp'")
    server.tool("ss", '[ "$1" = -Hltnp ] && echo \'LISTEN 0 511 0.0.0.0:443 0.0.0.0:* users:(("nginx",pid=7,fd=6))\'; exit 0')
    server.sshd.write_text(UBUNTU_SSHD_T.replace("without-password", "no"), encoding="utf-8")
    server.tool("connect", "exit 1")
    rc, said = server.act("preflight")
    found = {one["code"]: one["args"] for one in said["problems"]}
    assert rc == 0 and list(found) == ["os", "sshd_key_login", "port_busy", "ufw", "no_route"]
    assert found["os"] == {"found": "Debian GNU/Linux 12"}
    assert found["port_busy"] == {"port": "443/tcp", "program": "nginx"}
    assert found["ufw"] == {"rules": "ufw allow 22/tcp"}


@pytest.mark.parametrize(("arrange", "code"), [
    (lambda s: s.tool("getent", "exit 2"), "no_dns"),
    (lambda s: s.tool("connect", 'case "$1" in *github*) exit 1;; esac'), "no_github"),
    (lambda s: s.tool("getent", 'case "$2" in vpn.*) exit 2;; esac'), "target_dns"),
    (lambda s: (s.write("/etc/ufw/ufw.conf", "ENABLED=yes\n"), s.tool("ufw", "echo 'ufw deny from 192.0.2.0/24'")), "ufw_rules"),
    (lambda s: s.write("/etc/systemd/system/vpn-bot.service", "[Service]\n"), "main_server"),
    (lambda s: s.write("/opt/vpn-service/README", "someone else's"), "foreign"),
    (lambda s: (s.write("/opt/vpn-service/.env", "NODE_ROLE=relay\n"), (s.root / "opt/vpn-service/.git").mkdir(),
                s.keys.write_text('restrict,command="/usr/local/sbin/vpn-relay-agent" ' + OWNER + "\n")), "foreign_relay"),
    (lambda s: s.sshd.write_text(""), "sshd_key_login"),
], ids=["no-dns", "only-github", "main-name", "own-ufw-rules", "main", "foreign", "foreign-relay", "sshd"])
def test_what_stands_in_the_way_has_its_own_code(server: Server, arrange: Callable[[Server], object], code: str) -> None:
    arrange(server)
    assert server.problems() == [code]


@pytest.mark.parametrize("cut", [pytest.param(False, id="after_the_shown_ones"), pytest.param(True, id="beyond_what_is_read")])
def test_a_rule_of_its_own_behind_many_usual_ones_is_seen(server: Server, cut: bool) -> None:
    server.write("/etc/ufw/ufw.conf", "ENABLED=yes\n")
    many = "i=0; while [ $i -lt 30 ]; do echo 'ufw allow 22/tcp'; i=$((i+1)); done; "
    server.tool("ufw", many + ("" if cut else "echo 'ufw deny from 192.0.2.0/24'"))
    server.module.MAX_SAID = 500 if cut else 1 << 20
    if cut:
        assert server.problems() == ["ufw_rules"]
    else:
        found, = server.act("preflight")[1]["problems"]
        assert found["code"] == "ufw_rules" and found["args"]["rules"].startswith("ufw deny from 192.0.2.0/24")
    rc, said = server.act("prepare", ufw_off=True)
    assert rc != 0 or not said.get("ok", True)
    assert not [c for c in server.calls if "disable" in c]


def test_this_bots_own_relay_may_be_installed_again(server: Server) -> None:
    server.write("/opt/vpn-service/.env", "NODE_ROLE=relay\n")
    (server.root / "opt/vpn-service/.git").mkdir()
    server.keys.write_text(f'restrict,command="/usr/local/sbin/vpn-relay-agent" ssh-ed25519 {BLOB} vpn-relay-agent\n')
    assert server.problems() == []


# ── the rules it shares with the installer ───────────────────────────────────
def test_the_space_and_the_tools_are_the_installers(server: Server) -> None:
    space = re.search(r"RELAY_MIN_FREE_MB=(\d+)", INSTALL)
    tools = re.search(r"for tool in (curl python3 .+?); do", INSTALL)
    assert space is not None and tools is not None
    assert server.module.MIN_FREE_MB == int(space[1])
    # curl is installed by the setup itself, python3 runs it.
    assert set(tools[1].split()) - {"curl", "python3"} <= set(server.module.TOOLS)


@pytest.mark.parametrize("sshd_t", [
    UBUNTU_SSHD_T,
    UBUNTU_SSHD_T.replace("pubkeyauthentication yes", "pubkeyauthentication no"),
    UBUNTU_SSHD_T.replace("without-password", "no"),
    UBUNTU_SSHD_T + "denyusers ro*\n",
    UBUNTU_SSHD_T + "allowusers alice bob\n",
    UBUNTU_SSHD_T + "allowusers root@192.0.2.1\n",
    UBUNTU_SSHD_T + "allowgroups admins\n",
    UBUNTU_SSHD_T.replace(".ssh/authorized_keys .ssh/authorized_keys2", "none"),
    UBUNTU_SSHD_T.replace(".ssh/authorized_keys .ssh/authorized_keys2", "%h/../keys"),
    UBUNTU_SSHD_T.replace(".ssh/authorized_keys .ssh/authorized_keys2", "/etc/ssh/keys/%u"),
], ids=["ubuntu", "no-pubkey", "no-root", "denyusers", "allowusers", "root-at", "allowgroups", "none", "dots", "own-path"])
def test_sshd_is_judged_as_the_installer_judges_it(server: Server, tmp_path: Path, sshd_t: str) -> None:
    server.sshd.write_text(sshd_t, encoding="utf-8")
    path, refused = server.module.key_login("vpn.example.net")
    verdict = _run(tmp_path, "ssh_login_verdict root", stdin=sshd_t)
    assert (refused is None) == (verdict.returncode == 0)
    if refused is None:
        assert str(path) == f"{server.root}{verdict.stdout.strip()}"
    else:
        assert refused["args"]["option"] in verdict.stdout


# ── prepare: the hoster's line is a root shell, the bot's one is not ─────────
def test_prepare_leaves_the_bots_key_one_restricted_line(server: Server) -> None:
    server.keys.write_text(f"{OWNER}\n{HOSTERS}\n", encoding="utf-8")
    server.keys.chmod(0o600)
    rc, said = server.act("prepare")
    assert rc == 0, said
    lines = server.keys.read_text(encoding="utf-8").splitlines()
    assert lines == [OWNER, f'restrict,command="/usr/bin/python3 -I /var/lib/vpn-relay-setup/runner" ssh-ed25519 {BLOB} vpn-relay-setup']
    work = server.root / "var/lib/vpn-relay-setup"
    assert stat.S_IMODE(work.stat().st_mode) == 0o700
    assert {p.name: stat.S_IMODE(p.stat().st_mode) for p in work.iterdir()} == {"runner": 0o600, "config.json": 0o600}
    assert (work / "runner").read_text(encoding="utf-8") == server.source
    # Again (the first answer was lost): what the first one took away is not forgotten.
    assert server.act("prepare")[0] == 0
    assert server.keys.read_text(encoding="utf-8").splitlines() == lines
    rc, said = server.ask(request="setup-clean")
    assert rc == 0, said
    assert server.keys.read_text(encoding="utf-8").splitlines() == [OWNER, HOSTERS]
    assert not work.exists()


@pytest.mark.parametrize("bad", [{"commit": "main"}, {"sha256": "x"}, {"installer_url": "https://x/$(id)"}, {"repo_url": "ssh://x"},
                                 {"blob": "x"}, {"target": "a b"}, {"tcp": []}], ids=lambda bad: next(iter(bad)))
def test_prepare_takes_no_request_it_does_not_understand(server: Server, bad: dict[str, object]) -> None:
    rc, said = server.act("prepare", **bad)
    assert rc == 2 and said["code"] == "refused" and not server.keys.exists()


UFW = "[ \"$1\" = show ] && echo 'ufw allow OpenSSH'; [ \"$2\" != {} ]"


def test_a_ufw_that_does_not_come_back_keeps_the_way_to_try_again(server: Server) -> None:
    server.write("/etc/ufw/ufw.conf", "ENABLED=yes\n")
    server.tool("ufw", UFW.format("enable"))
    assert server.act("prepare", ufw_off=True)[0] == 0
    line = server.keys.read_text(encoding="utf-8")
    rc, said = server.ask(request="setup-clean")
    assert rc == server.module.E_FAILED and said["code"] == "ufw_back" and "exit 1" in said["error"]
    assert server.keys.read_text(encoding="utf-8") == line and server.ask(request="setup-status")[0] == 0
    server.tool("ufw", UFW.format("nothing"))
    assert server.ask(request="setup-clean") == (0, {"ok": True, "cmd": "setup-clean", "setup": server.module.VERSION})
    assert server.keys.read_text(encoding="utf-8") == ""


def test_a_ufw_the_admin_gave_up_is_named(server: Server) -> None:
    server.write("/etc/ufw/ufw.conf", "ENABLED=yes\n")
    server.tool("ufw", UFW.format("enable"))
    assert server.act("prepare", ufw_off=True)[0] == 0
    rc, said = server.ask(request="setup-clean-anyway")
    assert rc == 0 and said["ufw"] == "off" and server.keys.read_text(encoding="utf-8") == ""


def test_a_ufw_that_went_half_way_off_is_still_owed(server: Server) -> None:
    """`disable` passes, `mask` does not, and `enable` neither: the next `prepare` still knows of it."""
    server.write("/etc/ufw/ufw.conf", "ENABLED=yes\n")
    server.tool("ufw", UFW.format("enable"))
    server.tool("systemctl", 'case "$1" in is-active|cat) exit 3;; mask) exit 1;; esac')
    rc, said = server.act("prepare", ufw_off=True)
    assert rc == server.module.E_FAILED and said["code"] == "ufw_back"
    assert "vpn-relay-setup/runner" in server.keys.read_text(encoding="utf-8"), "the bot's way back to it"
    assert server.ask(request="setup-clean")[1]["code"] == "ufw_back"
    server.write("/etc/ufw/ufw.conf", "ENABLED=no\n")
    assert server.act("prepare", ufw_off=True)[0] == 0
    assert server.ask(request="setup-clean")[1]["code"] == "ufw_back"
    server.tool("ufw", "exit 0")
    assert server.ask(request="setup-clean")[0] == 0 and server.keys.read_text(encoding="utf-8") == ""


def test_a_ufw_that_came_back_leaves_the_keys_alone(server: Server) -> None:
    server.write("/etc/ufw/ufw.conf", "ENABLED=yes\n")
    server.tool("ufw", "exit 0")
    server.tool("systemctl", 'case "$1" in is-active|cat) exit 3;; mask) exit 1;; esac')
    rc, said = server.act("prepare", ufw_off=True)
    assert rc == server.module.E_FAILED and said["code"] == "ufw_off" and not server.keys.exists()


def test_ufw_goes_off_only_with_leave_and_standard_rules_and_comes_back(server: Server) -> None:
    server.write("/etc/ufw/ufw.conf", "ENABLED=yes\n")
    server.tool("ufw", "[ \"$1\" = show ] && echo 'ufw allow OpenSSH'; exit 0")
    assert server.act("prepare")[0] == 0
    assert not [c for c in server.calls if "disable" in c]
    assert server.act("prepare", ufw_off=True)[0] == 0
    assert [c for c in server.calls if "disable" in c or "mask" in c] == ["ufw --force disable", "systemctl mask ufw.service"]
    assert server.ask(request="setup-clean")[0] == 0
    assert server.calls[-2:] == ["systemctl unmask ufw.service", "ufw --force enable"]
    assert not (server.root / "var/lib/vpn-relay-setup").exists()
    server.tool("ufw", "echo 'ufw deny from 192.0.2.0/24'")
    rc, said = server.act("prepare", ufw_off=True)
    assert rc == 2 and said["code"] == "refused"


# ── the requests of the key ──────────────────────────────────────────────────
@pytest.mark.parametrize("asked", ["", "id", "preflight", "prepare", "run", "status", "setup-status;id", "setup-start x"])
def test_the_key_can_ask_nothing_else(server: Server, asked: str) -> None:
    rc, said = server.ask(request=asked)
    assert rc == 2 and said["code"] == "refused"


def test_the_code_is_in_no_argv_and_no_log(server: Server) -> None:
    assert server.act("prepare")[0] == 0
    rc, said = server.ask(request="setup-start", stdin=CODE + "\n")
    assert rc == 0 and said["state"] == "running"
    started = next(c for c in server.calls if c.startswith("systemd-run"))
    assert "--unit=vpn-relay-setup" in started and "vpn-relay-setup/runner run" in started
    assert not any(CODE in call for call in server.calls)
    kept = server.root / "run/vpn-relay-setup.code"
    assert kept.read_text() == CODE + "\n" and stat.S_IMODE(kept.stat().st_mode) == 0o600


def test_a_start_that_did_not_start_leaves_nothing_running(server: Server) -> None:
    assert server.ask(request="setup-start", stdin=CODE)[1]["code"] == "refused"   # nothing prepared
    assert server.act("prepare")[0] == 0
    server.tool("systemd-run", "echo no >&2; exit 1")
    rc, said = server.ask(request="setup-start", stdin=CODE)
    assert rc == 4 and said["code"] == "unit"
    assert server.ask(request="setup-status")[1]["state"] == "none"
    assert not (server.root / "run/vpn-relay-setup.code").exists()


def test_a_unit_that_has_said_its_verdict_is_waited_for(server: Server, monkeypatch: pytest.MonkeyPatch) -> None:
    """The verdict is on the disk a moment before the unit is gone: «Закончить» right after it works."""
    assert server.act("prepare")[0] == 0
    server.tool("systemctl", f'[ "$1" = is-active ] || exit 0; [ -e "{server.log}.gone" ] && exit 3; exit 0')
    waits: list[float] = []

    def sleep(seconds: float) -> None:
        waits.append(seconds)
        if len(waits) == 2:
            Path(f"{server.log}.gone").touch()

    monkeypatch.setattr(server.module, "time", SimpleNamespace(sleep=sleep, time=time.time, monotonic=time.monotonic))
    server.module.tell("running", "install")
    assert server.ask(request="setup-clean")[1]["code"] == "refused" and not waits
    server.module.tell("failed", "install")
    assert server.ask(request="setup-clean")[0] == 0 and len(waits) == 2


# ── what a tool says ─────────────────────────────────────────────────────────
def test_a_tool_that_talks_too_much_is_read_to_its_end_and_kept_to_the_limit(server: Server, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server.module, "MAX_SAID", 1000)
    # More than a pipe holds, in both streams: nobody waits for the other.
    server.tool("id", "head -c 200000 /dev/zero | tr '\\0' e >&2; head -c 200000 /dev/zero | tr '\\0' o; exit 3")
    said = server.module.run(["id"], timeout=20)
    assert (said.returncode, said.stdout, said.stderr) == (3, "o" * 1000, "e" * 1000)


def test_a_tool_that_hangs_or_is_not_there_has_its_code(server: Server) -> None:
    server.tool("id", "echo begun; exec sleep 30")
    began = time.monotonic()
    hung = server.module.run(["id"], timeout=0.3)
    assert (hung.returncode, hung.stdout) == (124, "") and time.monotonic() - began < 10
    assert server.module.run(["no-such-tool"]).returncode == 127


# ── the unit ─────────────────────────────────────────────────────────────────
def _prepared(server: Server, installer: str = "", *, sha: str | None = None) -> None:
    """Everything up to the unit; the installer is this shell text."""
    server.tool("sha256sum", f"echo '{'b' * 64}  x'" if sha is None else f"echo '{sha}  x'")
    server.tool("bash", f'code=$(cat); echo "code:$code" >> "{server.log}.stdin"\n[ -e "{server.root}/run/vpn-relay-setup.code" ] && exit 9\n{installer or "exit 0"}')
    assert server.act("prepare")[0] == 0
    assert server.ask(request="setup-start", stdin=CODE)[0] == 0


def _state(server: Server) -> dict[str, Any]:
    return server.ask(request="setup-status")[1]


def test_the_unit_installs_and_says_so(server: Server) -> None:
    _prepared(server, 'env | grep ^INSTALL_ | sort >> "' + str(server.log) + '.env"')
    assert server.module.cmd_run() == 0
    assert _state(server)["state"] == "ok"
    assert Path(f"{server.log}.stdin").read_text() == f"code:{CODE}\n"   # on stdin, its file gone by then
    env = dict(line.split("=", 1) for line in Path(f"{server.log}.env").read_text().splitlines())
    assert env["INSTALL_REF"] == "a" * 40 and env["INSTALL_BY_BOT"] == "1" and env["INSTALL_REPO"] == WANT["repo_url"]
    assert next(c for c in server.calls if c.startswith("bash")).endswith("install.sh --relay")
    assert CODE not in server.ask(request="setup-log")[1]["log"]


@pytest.mark.parametrize(("told", "code", "args", "back"), [
    ("step=check\\ncode=port_busy\\narg.port=443/tcp\\ntext=занят\\n", "port_busy", {"port": "443/tcp"}, "nothing"),
    ("log=/var/log/x\\nstep=start\\ncode=step_start\\ntext=код 1\\nrolled_back=1\\n", "step_start", {}, "yes"),
    ("log=/var/log/x\\nstep=files\\ncode=step_files\\ntext=код 1\\n", "step_files", {}, "no"),
    ("", "installer", {}, "nothing"),
], ids=["before-changes", "rolled-back", "rollback-unsaid", "silent"])
def test_a_failed_installer_says_where_and_what_is_left(server: Server, told: str, code: str, args: dict[str, str], back: str) -> None:
    _prepared(server, f"printf '{told}' >> \"$INSTALL_STATE_FILE\"; exit 1")
    assert server.module.cmd_run() == 1
    state = _state(server)
    assert (state["state"], state["code"], state["args"], state["rolled_back"]) == ("failed", code, args, back)
    # The bot tries again without a password: the line and the wish are still there.
    server.tool("bash", "cat >/dev/null")
    assert server.ask(request="setup-start", stdin=CODE)[0] == 0
    assert server.module.cmd_run() == 0 and _state(server)["state"] == "ok"


def test_an_installer_that_is_not_the_bots_is_not_run(server: Server) -> None:
    _prepared(server, sha="c" * 64)
    assert server.module.cmd_run() == 1
    assert _state(server)["code"] == "checksum" and not [c for c in server.calls if c.startswith("bash")]


def test_apt_is_waited_for_and_an_interrupted_dpkg_finished(server: Server, monkeypatch: pytest.MonkeyPatch) -> None:
    _prepared(server)
    holders = ["unattended-upgr", "unattended-upgr", ""]
    slept: list[float] = []
    monkeypatch.setattr(server.module, "apt_holder", lambda: holders.pop(0))
    monkeypatch.setattr(server.module, "time", SimpleNamespace(**{**vars(time), "sleep": slept.append}))
    server.tool("dpkg", '[ "$1" = --audit ] && echo "half-installed: x"; exit 0')
    assert server.module.cmd_run() == 0
    assert len(slept) == 2 and any("--configure -a" in c for c in server.calls)


def test_apt_that_is_never_free_stops_before_anything(server: Server, monkeypatch: pytest.MonkeyPatch) -> None:
    _prepared(server)
    clock = iter(range(0, 10_000, 100))
    monkeypatch.setattr(server.module, "apt_holder", lambda: "apt-get")
    monkeypatch.setattr(server.module, "time", SimpleNamespace(**{**vars(time), "monotonic": lambda: next(clock), "sleep": lambda _: None}))
    assert server.module.cmd_run() == 1
    state = _state(server)
    assert (state["code"], state["args"], state["rolled_back"]) == ("apt_busy", {"program": "apt-get", "minutes": "10"}, "nothing")


def test_the_status_of_a_unit_that_runs_and_of_one_that_vanished(server: Server) -> None:
    assert _state(server)["state"] == "none"
    _prepared(server)
    server.tool("systemctl", "exit 0")
    assert (_state(server)["state"], _state(server)["step"]) == ("running", "apt")
    server.module.tell("running", "install")
    server.module.STAGES.write_text("step=check\nstep=packages\n")
    assert _state(server)["step"] == "packages"
    assert server.ask(request="setup-clean")[1]["code"] == "refused"   # not under a running one
    server.tool("systemctl", "exit 3")
    assert _state(server)["state"] == "gone"   # the server rebooted


# ── install.sh: a code for every stop of a relay install, a text for every code ─────
def _functions() -> dict[str, str]:
    return dict(re.findall(r"^([a-z_0-9]+)\(\) \{\n(.*?)^\}", INSTALL, re.M | re.S))


def test_every_stop_of_a_relay_install_has_a_code_the_bot_has_words_for() -> None:
    bodies = _functions()
    seen, todo = set(), ["relay_install"]
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        todo += [other for other in bodies if re.search(rf"(?<![\w-]){other}(?![\w-])", bodies[name])]
    seen -= {"die"}
    assert {"preflight_relay", "relay_check_ssh", "relay_detect_state", "install_file", "acquire_lock"} <= seen
    stops = {name: re.findall(r"\bdie (\S+)", bodies[name]) for name in seen}
    bare = {name: [code for code in codes if not re.match(r'"?@[a-z_]+', code)] for name, codes in stops.items()}
    assert not {name: codes for name, codes in bare.items() if codes}
    named = {re.sub(r'^"?@([a-z_]+).*', r"\1", code) for codes in stops.values() for code in codes}
    assert named <= set(CODES)


def test_every_code_of_the_setup_has_words() -> None:
    source = SCRIPT.read_text(encoding="utf-8")
    codes = set(re.findall(r'(?:problem|Failed)\(\s*"([a-z_]+)"', source)) | {"ufw", "ufw_rules", "installer", "interrupted"}
    assert len(codes) > 20 and codes <= set(CODES)
    assert set(re.findall(r"^  step ([a-z]+)$", INSTALL, re.M)) == set(INSTALL_STEPS)


def test_the_installer_tells_the_bot_and_the_console(tmp_path: Path) -> None:
    told = tmp_path / "told"
    stopped = _run(tmp_path, f'INSTALL_STATE_FILE="{told}"; step files; die "@space:free=12" "мало места: 12 МБ"')
    assert stopped.returncode != 0 and "ОШИБКА: мало места: 12 МБ" in stopped.stdout + stopped.stderr
    assert "@space" not in stopped.stdout + stopped.stderr
    assert told.read_text(encoding="utf-8").splitlines() == ["step=files", "code=space", "arg.free=12", "text=мало места: 12 МБ"]
    # Nobody asked: nothing is written.
    _ok(_run(tmp_path, "step files; tell code=x"))


@pytest.mark.parametrize("by_bot", ["1", ""], ids=["bot", "console"])
def test_only_a_code_the_bot_brought_does_not_expire(tmp_path: Path, by_bot: str) -> None:
    state = tmp_path / "vpn-relay"
    body = (f'RELAY_STATE_DIR="{state}"; mkdir -p "$RELAY_STATE_DIR"; MANIFEST="{tmp_path}/manifest"; INSTALL_LOG=/dev/null; INSTALL_BY_BOT="{by_bot}"\n'
            f"PAIR_TOKEN_SHA256={'d' * 64} PAIR_EXP=1 PAIR_KEY_BLOB={BLOB} PAIR_TARGET=vpn.example.net\nchown() {{ :; }}\nrelay_write_pairing")
    _ok(_run(tmp_path, body))
    assert json.loads((state / "pairing.json").read_text())["by_bot"] is bool(by_bot)


def test_the_script_is_a_program_of_the_system_python() -> None:
    done = subprocess.run([sys.executable, "-I", str(SCRIPT), "preflight"], capture_output=True, text=True, timeout=30, check=False,
                          input="{}", env={"PATH": "/usr/bin:/bin", "SSH_CONNECTION": "192.0.2.1 1 192.0.2.2 22"})
    # Without its source (it did not come over the bot's login) it does nothing at all.
    assert done.returncode == 2 and json.loads(done.stdout)["code"] == "refused"
