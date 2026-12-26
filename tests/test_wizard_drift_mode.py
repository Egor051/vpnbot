"""The wizard's «drift» mode (scripts/wizard/vpn-bot-wizard-drift, docs/drift.md) on a fake host.

One finding of a stopped update is brought to the version of origin/main. `git` is real, over a
small repository made here: the installed checkout stands on an OLD commit, origin/main has the
new one — what lands on the host must come from the new. The Xray case runs the real
deploy/backend-config-sync.py; the host check, the SSH helper and systemd are stubs on a state
directory, and VPN_BOT_WIZARD_SELFTEST keeps everything under tmp_path.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from test_wizard_helpers import LAUNCHER, Host

pytestmark = pytest.mark.timeout(120)

ROOT = Path(__file__).resolve().parents[1]
SECRET = "Zx9-very-secret-value-of-the-host"
UNIT = "/etc/systemd/system/vpn-bot-ip2asn.service"
WARP_UNIT = "/etc/systemd/system/danted.service.d/vpn-bot-warp.conf"
WARP_OLD = "/etc/systemd/system/danted.service.d/warp.conf"
SSH_FILE = "/etc/ssh/sshd_config.d/00-root-key-only.conf"
FOREIGN_SSH = "/etc/ssh/sshd_config.d/50-cloud-init.conf"
FOREIGN_SYSCTL = "/etc/sysctl.d/99-zz.conf"
MASKED = "/etc/systemd/system/xray@.service"
XRAY = "/usr/local/etc/xray/config.json"
HYSTERIA = "/etc/hysteria/config.yaml"
APP = "/opt/vpn-service"
OUTSIDE = "/etc/passwd"

REGISTRY = """#!/bin/bash
MANAGED_HOST_FILES=(
  # a comment
  "deploy/ssh.conf|/etc/ssh/sshd_config.d/00-root-key-only.conf|0644|root:root|ssh|main"
  "deploy/danted.conf|/etc/systemd/system/danted.service.d/vpn-bot-warp.conf|0644|root:root|unit|main|gate=X;legacy=/etc/systemd/system/danted.service.d/warp.conf"
  "-|/etc/systemd/system/xray@.service|-|-|masked|main"
  "deploy/relay.conf|/etc/relay.conf|0644|root:root|ssh|relay"
)
"""
HOST_CHECK = 'cat "$SD/rows" 2>/dev/null; [ -s "$SD/rows" ] && exit 1; exit 0\n'
SSH_PORT = """import os, sys
print("personal_keys=" + open(os.environ["SD"] + "/personal").read().strip())
"""
SYSTEMCTL = r'''
case "$*" in
  "is-active "*) f="$SD/state-$2"; [ -f "$f" ] && cat "$f" || echo inactive ;;
  "restart "*) [ -f "$SD/falls-$2" ] && { rm -f "$SD/falls-$2"; echo failed > "$SD/state-$2"; exit 0; }
               echo active > "$SD/state-$2" ;;
  "is-enabled "*) cat "$SD/enabled-$2" 2>/dev/null || { echo disabled; exit 1; } ;;
  "enable --now "*) echo enabled > "$SD/enabled-$3"; echo active > "$SD/state-$3" ;;
  "disable "*) rm -f "$SD/enabled-$2" ;;
  "stop "*) echo inactive > "$SD/state-$2" ;;
  "unmask "*) rm "$VPN_BOT_WIZARD_ROOT/etc/systemd/system/$2" ;;
  "start "*) [ -L "$VPN_BOT_WIZARD_ROOT/etc/systemd/system/$2" ] && { echo "Unit $2 is masked."; exit 1; }
             [ -f "$SD/falls-$2" ] && { echo "Unit $2 not found."; exit 5; }; echo active > "$SD/state-$2" ;;
  "mask "*) ln -s /dev/null "$VPN_BOT_WIZARD_ROOT/etc/systemd/system/$2" ;;
  "daemon-reload"|"reload "*|"try-reload"*|"reset-failed "*|"show "*) : ;;
  *) echo "unexpected: $*"; exit 1 ;;
esac
'''


def git(cwd: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@example.net", "-c",
                           "commit.gpgsign=false", *args], capture_output=True, text=True, check=False)
    assert done.returncode == 0, f"git {args}: {done.stdout}{done.stderr}"
    return done.stdout


@pytest.fixture(scope="module")
def origin(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """origin: an OLD commit and, on top, the one the update goes to."""
    tree = tmp_path_factory.mktemp("origin")
    git(tree, "init", "-q", "-b", "main")
    for name in ("deploy/drift-report.py", "deploy/backend-config-sync.py", "deploy/xray/config.skeleton.json",
                 "deploy/hysteria/config.yaml", "utils/redact.py"):
        (tree / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / name, tree / name)
    files = {
        ".gitignore": ".env*\ndata/\nlogs/\n",
        "bot.py": "print('the bot')\n",
        "scripts/deploy.sh": REGISTRY,
        "scripts/vpn-bot-host-check": HOST_CHECK,
        "scripts/vpn-bot-ssh-port": SSH_PORT,
        "deploy/hysteria/install-config.sh": 'echo "install-config $*" >> "$CALLS"; echo "the new hysteria" > "$4"\n',
        "deploy/vpn-bot-ip2asn.service": "[Service]\nExecStart=/old\n",
        "deploy/danted.conf": "[Service]\nMark=old\n",
        "deploy/ssh.conf": "PasswordAuthentication no\n",
    }
    for name, text in files.items():
        (tree / name).parent.mkdir(parents=True, exist_ok=True)
        (tree / name).write_text(text, encoding="utf-8")
    git(tree, "add", "-A")
    git(tree, "commit", "-qm", "old")
    git(tree, "tag", "old")
    (tree / "deploy/vpn-bot-ip2asn.service").write_text("[Service]\nExecStart=/new\n", encoding="utf-8")
    (tree / "deploy/danted.conf").write_text("[Service]\nMark=new\n", encoding="utf-8")
    git(tree, "commit", "-qam", "new")
    return tree


class DriftHost(Host):
    def __init__(self, tmp: Path, origin: Path) -> None:
        super().__init__(tmp)
        self.sd = self.bin.parent
        self.app = self.file(APP)
        shutil.rmtree(self.app / "scripts")
        shutil.rmtree(self.app / "db")
        git(self.app, "init", "-q", "-b", "main")
        git(self.app, "remote", "add", "origin", str(origin))
        git(self.app, "fetch", "-q", "--tags", "origin", "main")
        git(self.app, "reset", "-q", "--hard", "old")
        self.stub("git", 'exec /usr/bin/git "$@"\n')
        self.stub("bash", 'exec /bin/bash "$@"\n')
        self.stub("python3", f'exec {sys.executable} "$@"\n')
        self.stub("systemctl", SYSTEMCTL)
        self.stub("systemd-analyze", 'cat "$SD/verify" 2>/dev/null; [ ! -f "$SD/verify" ]\n')
        # As the real one: a Netid column only when both protocols are asked for.
        self.stub("ss", 'case "$*" in *u*) cat "$SD/ports" ;; *) sed -n "s/^tcp //p" "$SD/ports" ;; esac 2>/dev/null || true\n')
        self.stub("sshd", 'cat "$SD/sshd" 2>/dev/null; [ ! -f "$SD/sshd" ]\n')
        self.stub("ssh-keyscan", 'echo "[127.0.0.1]:22 ssh-ed25519 AAAA"\n')
        self.stub("sysctl", ":\n")
        self.stub("xray", 'cat "$SD/xray" 2>/dev/null; [ ! -f "$SD/xray" ]\n')
        self.put("/etc/systemd/system/vpn-bot-ip2asn.service", "[Service]\nExecStart=/host\nEnvironment=API_TOKEN=" + SECRET + "\n")
        self.say("personal", "1")
        self.say("ports", "tcp LISTEN 0 128 0.0.0.0:22 0.0.0.0:* users:((\"sshd\",pid=1,fd=3))\n")

    def say(self, name: str, text: str) -> None:
        (self.sd / name).write_text(text, encoding="utf-8")

    def put(self, path: str, text: str) -> Path:
        real = self.file(path)
        real.parent.mkdir(parents=True, exist_ok=True)
        real.write_text(text, encoding="utf-8")
        return real

    def text(self, path: str) -> str:
        return self.file(path).read_text(encoding="utf-8")

    def attic(self) -> list[Path]:
        directory = self.file("/root/attic")
        return sorted(directory.iterdir()) if directory.is_dir() else []

    def phase(self, phase: str, code: str, path: str, **extra: str) -> dict[str, Any]:
        self.run([str(LAUNCHER), "run", "--mode", "drift", "--run", "5", "--phase", phase,
                  "--param", f"code={code}", "--param", f"path={path}"], **extra)
        return self.last("finished")

    def plan(self, code: str, path: str) -> str:
        done = self.phase("plan", code, path)
        assert done["outcome"] == "planned", self.events(5)
        return str(self.last("plan")["text"])

    def go(self, code: str, path: str, **extra: str) -> dict[str, Any]:
        self.plan(code, path)
        return self.phase("execute", code, path, **extra)

    def last(self, kind: str) -> dict[str, Any]:
        found = [e for e in self.events(5) if e["event"] == kind]
        assert found, self.events(5)
        return found[-1]

    def said(self) -> str:
        """Everything the run wrote where a person reads it."""
        logs = self.file("/var/log/vpn-bot-wizard")
        return "\n".join([json.dumps(self.events(5), ensure_ascii=False),
                          *(p.read_text(encoding="utf-8") for p in logs.glob("*.log"))])


@pytest.fixture
def host(tmp_path: Path, origin: Path) -> DriftHost:
    return DriftHost(tmp_path, origin)


def texts(events: list[dict[str, Any]]) -> str:
    return "\n".join(str(e.get("text") or "") for e in events)


# --------------------------------------------------------------------------- #
# A unit
# --------------------------------------------------------------------------- #
def test_a_unit_comes_from_the_target_commit_not_from_the_checkout(host: DriftHost) -> None:
    host.say("state-vpn-bot-ip2asn.service", "active")
    shown = host.plan("unit_drift", UNIT)
    assert "ExecStart=/host" in shown and "ExecStart=/new" in shown and SECRET not in shown
    assert "ExecStart=/host" in host.text(UNIT), "a plan changes nothing"
    done = host.phase("execute", "unit_drift", UNIT)
    assert done["outcome"] == "succeeded", host.events(5)
    assert host.text(UNIT) == "[Service]\nExecStart=/new\n"
    assert "ExecStart=/old" in (host.app / "deploy/vpn-bot-ip2asn.service").read_text(encoding="utf-8")
    calls = host.calls_of("systemctl")
    assert calls.index("systemctl daemon-reload") < calls.index("systemctl restart vpn-bot-ip2asn.service")
    assert set(host.last("steps")["steps"].values()) == {"ok"}
    assert host.calls_of("systemd-run") and "--deadman" in host.calls_of("systemd-run")[0]
    assert not list(host.file("/var/lib/vpn-bot-wizard").glob(".drift*")), "the exported tree is gone"


def test_a_stopped_unit_is_installed_and_not_started(host: DriftHost) -> None:
    assert host.go("unit_drift", UNIT)["outcome"] == "succeeded"
    assert not [c for c in host.calls_of("systemctl") if " restart " in c]


def test_a_unit_that_does_not_come_up_is_put_back(host: DriftHost) -> None:
    before = host.text(UNIT)
    host.say("state-vpn-bot-ip2asn.service", "active")
    host.say("falls-vpn-bot-ip2asn.service", "")
    done = host.go("unit_drift", UNIT)
    assert done["outcome"] == "rolled_back", host.events(5)
    assert host.text(UNIT) == before
    assert len([c for c in host.calls_of("systemctl") if c.endswith("restart vpn-bot-ip2asn.service")]) == 2
    assert host.text("/../state-vpn-bot-ip2asn.service").strip() == "active"


def test_a_linked_unit_is_a_link_again_after_a_failure(host: DriftHost) -> None:
    host.put("/root/my.service", "[Service]\nExecStart=/mine\n")
    host.file(UNIT).unlink()
    host.file(UNIT).symlink_to("/root/my.service")
    host.say("state-vpn-bot-ip2asn.service", "active")
    host.say("falls-vpn-bot-ip2asn.service", "")
    assert host.go("unit_drift", UNIT)["outcome"] == "rolled_back", host.events(5)
    assert os.readlink(host.file(UNIT)) == "/root/my.service"
    assert host.text("/root/my.service") == "[Service]\nExecStart=/mine\n"


def test_what_changed_after_the_plan_is_not_touched(host: DriftHost) -> None:
    host.plan("unit_drift", UNIT)
    host.put(UNIT, "[Service]\nExecStart=/edited-since\n")
    assert host.phase("execute", "unit_drift", UNIT)["outcome"] != "succeeded"
    assert host.text(UNIT) == "[Service]\nExecStart=/edited-since\n"
    assert "nothing was changed" in texts(host.events(5))


def test_a_unit_systemd_refuses_is_refused_in_the_plan(host: DriftHost) -> None:
    host.say("verify", "Unknown lvalue 'X' in section 'Service'")
    assert host.phase("plan", "unit_drift", UNIT)["outcome"] == "failed"
    assert "Unknown lvalue" in texts(host.events(5))


def test_no_secret_of_the_host_is_shown_or_logged(host: DriftHost) -> None:
    assert host.go("unit_drift", UNIT)["outcome"] == "succeeded"
    artifact = host.file("/var/lib/vpn-bot-wizard/5.differences.txt")
    assert "ExecStart=/host" in artifact.read_text(encoding="utf-8")
    assert SECRET not in host.said() + artifact.read_text(encoding="utf-8")
    assert stat.S_IMODE(artifact.stat().st_mode) & 0o007 == 0


# --------------------------------------------------------------------------- #
# Only what the target's registries name
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("code", "path"),
    [
        ("unit_drift", OUTSIDE), ("unit_drift", "/etc/systemd/system/vpn-bot.service"),
        ("unit_drift", "/etc/systemd/system/sshd.service"), ("host_file_legacy", OUTSIDE), ("host_mask", UNIT),
        ("hy2_auth_unit", UNIT), ("ssh_config", "/etc/relay.conf"), ("ssh_config", FOREIGN_SSH),
        ("host_beaten", OUTSIDE), ("host_beaten", SSH_FILE), ("host_mismatch", OUTSIDE), ("dirty_tree", "/etc"),
        ("branch_held", "/etc"), ("config_xray", OUTSIDE), ("config_hysteria", XRAY),
    ],
)
def test_a_path_out_of_the_list_is_refused(host: DriftHost, code: str, path: str) -> None:
    for name in (OUTSIDE, "/etc/relay.conf", FOREIGN_SSH, SSH_FILE, XRAY, "/etc/systemd/system/sshd.service"):
        host.put(name, "{}")
    assert host.phase("plan", code, path)["outcome"] == "failed", host.events(5)
    assert "Nothing was changed" in texts(host.events(5)), host.events(5)
    assert host.text(OUTSIDE) == "{}" and not host.attic()


def test_the_launcher_refuses_another_code_or_a_relative_path(host: DriftHost) -> None:
    for params in (["code=rm", "path=/x"], ["code=unit_drift", "path=../x"], ["code=unit_drift", "path=/a/../b"]):
        proc = host.launcher("run", "--mode", "drift", "--run", "6", "--phase", "plan",
                             *(x for p in params for x in ("--param", p)))
        assert proc.returncode == 2, proc.stdout + proc.stderr


# --------------------------------------------------------------------------- #
# Files that are in the way: to /root/attic
# --------------------------------------------------------------------------- #
def test_a_file_with_the_old_name_gives_way(host: DriftHost) -> None:
    host.put(WARP_OLD, "[Service]\nMark=host\n")
    host.say("state-danted.service", "active")
    assert host.go("host_file_legacy", WARP_OLD)["outcome"] == "succeeded", host.events(5)
    assert not host.file(WARP_OLD).exists() and host.text(WARP_UNIT) == "[Service]\nMark=new\n"
    [kept] = host.attic()
    assert kept.read_text(encoding="utf-8") == "[Service]\nMark=host\n"
    assert kept.name in str(host.last("result")["text"])


def test_the_old_name_comes_back_when_the_service_does_not(host: DriftHost) -> None:
    host.put(WARP_OLD, "[Service]\nMark=host\n")
    host.say("state-danted.service", "active")
    host.say("falls-danted.service", "")
    assert host.go("host_file_legacy", WARP_OLD)["outcome"] == "rolled_back", host.events(5)
    assert host.text(WARP_OLD) == "[Service]\nMark=host\n" and not host.file(WARP_UNIT).exists() and not host.attic()


def test_a_file_where_the_switch_goes_moves_away(host: DriftHost) -> None:
    host.put(MASKED, "[Service]\n")
    assert host.go("host_mask", MASKED)["outcome"] == "succeeded", host.events(5)
    assert not host.file(MASKED).exists() and len(host.attic()) == 1


HY2_AUTH = "/etc/systemd/system/vpnbot-hy2-auth.service"


def test_the_linked_hy2_auth_unit_becomes_a_file(host: DriftHost) -> None:
    host.put("/etc/systemd/system/real.unit", "[Service]\nExecStart=/hy2\n")
    link = host.file(HY2_AUTH)
    link.symlink_to("real.unit")
    assert host.go("hy2_auth_unit", HY2_AUTH)["outcome"] == "succeeded", host.events(5)
    assert not link.is_symlink() and "ExecStart=/hy2" in link.read_text(encoding="utf-8")


def test_the_masked_hy2_auth_unit_is_unmasked(host: DriftHost) -> None:
    host.file(HY2_AUTH).symlink_to("/dev/null")
    assert host.go("hy2_auth_unit", HY2_AUTH)["outcome"] == "succeeded", host.events(5)
    assert not os.path.lexists(host.file(HY2_AUTH))
    assert os.readlink(host.attic()[0]) == "/dev/null"


BEATEN = f"BEATEN|sysctl|vm.swappiness|{FOREIGN_SYSCTL}|{FOREIGN_SYSCTL}:1 = 60 wins over the repo value 10 of /etc/sysctl.d/99-swap-tuning.conf (last)\n"


def test_a_foreign_file_that_wins_goes_to_the_attic(host: DriftHost) -> None:
    host.put(FOREIGN_SYSCTL, "vm.swappiness=60\n")
    host.say("rows", BEATEN)
    host.stub("sysctl", 'case "$*" in *99-swap-tuning.conf) : > "$SD/rows" ;; esac\n')
    shown = host.plan("host_beaten", FOREIGN_SYSCTL)
    assert "vm.swappiness" in shown and "/root/attic" in shown
    assert host.phase("execute", "host_beaten", FOREIGN_SYSCTL)["outcome"] == "succeeded", host.events(5)
    assert not host.file(FOREIGN_SYSCTL).exists() and len(host.attic()) == 1
    assert host.calls_of("sysctl")[0].endswith("/etc/sysctl.d/99-swap-tuning.conf")


def test_the_file_whose_values_take_effect_is_part_of_the_plan(host: DriftHost) -> None:
    ours = "/etc/sysctl.d/99-swap-tuning.conf"
    host.put(FOREIGN_SYSCTL, "vm.swappiness=60\n")
    host.put(ours, "vm.swappiness=10\n")
    host.say("rows", BEATEN)
    host.plan("host_beaten", FOREIGN_SYSCTL)
    host.put(ours, "vm.swappiness=20\n")
    assert host.phase("execute", "host_beaten", FOREIGN_SYSCTL)["outcome"] == "rolled_back"
    assert "the server changed since the plan was shown" in texts(host.events(5))
    assert host.file(FOREIGN_SYSCTL).exists() and not host.calls_of("sysctl")


def test_a_value_still_beaten_puts_the_file_back(host: DriftHost) -> None:
    host.put(FOREIGN_SYSCTL, "vm.swappiness=60\n")
    host.say("rows", BEATEN)
    assert host.go("host_beaten", FOREIGN_SYSCTL)["outcome"] == "rolled_back", host.events(5)
    assert host.text(FOREIGN_SYSCTL) == "vm.swappiness=60\n" and not host.attic()
    assert host.calls_of("sysctl")[-1].endswith(FOREIGN_SYSCTL), "the old value applies again"


def test_a_new_finding_after_the_move_puts_the_file_back(host: DriftHost) -> None:
    host.put(FOREIGN_SYSCTL, "vm.swappiness=60\n")
    host.say("rows", BEATEN)
    host.stub("sysctl", 'echo "MISMATCH|sysctl|net.x|/etc/sysctl.d/99-bbr.conf|live 0, repo 1" > "$SD/rows"\n')
    assert host.go("host_beaten", FOREIGN_SYSCTL)["outcome"] == "rolled_back", host.events(5)
    assert "net.x" in texts(host.events(5))


def test_a_repair_that_fails_gives_the_kernel_its_values_back(host: DriftHost) -> None:
    ours = "/etc/sysctl.d/99-bbr.conf"
    host.put(ours, "# bbr\nnet.core.default_qdisc=fq\nnet.ipv4.tcp_rmem = 1 2 3\n")
    host.say("rows", f"MISMATCH|sysctl|net.core.default_qdisc|{ours}|live pfifo_fast, repo fq\n")  # and it stays
    host.stub("sysctl", 'case "$*" in "-n net.core.default_qdisc") echo pfifo_fast ;; "-n net.ipv4.tcp_rmem") echo "4 5 6" ;; esac\n')
    assert host.go("host_mismatch", ours)["outcome"] == "rolled_back", host.events(5)
    calls = host.calls_of("sysctl")
    applied = next(i for i, call in enumerate(calls) if call.endswith(f"-p {host.file(ours)}"))
    assert calls.index("sysctl -n net.core.default_qdisc") < applied
    assert calls[-2:] == ["sysctl -w net.core.default_qdisc=pfifo_fast", "sysctl -w net.ipv4.tcp_rmem=4 5 6"]


def test_a_file_too_large_for_a_setting_is_refused(host: DriftHost) -> None:
    with host.put(FOREIGN_SYSCTL, "vm.swappiness=60\n").open("r+b") as fh:
        fh.truncate(16 * 1024 * 1024 + 1)  # sparse
    host.say("rows", BEATEN)
    assert host.phase("plan", "host_beaten", FOREIGN_SYSCTL)["outcome"] == "failed"
    assert "larger than 16 MiB" in texts(host.events(5))


def test_a_setting_that_does_not_apply_is_applied_again(host: DriftHost) -> None:
    ours = "/etc/sysctl.d/99-bbr.conf"
    host.put(ours, "net.core.default_qdisc=fq\n")
    host.say("rows", f"MISMATCH|sysctl|net.core.default_qdisc|{ours}|live pfifo_fast, repo fq\n")
    host.stub("sysctl", ': > "$SD/rows"\n')
    assert host.go("host_mismatch", ours)["outcome"] == "succeeded", host.events(5)
    assert host.text(ours) == "net.core.default_qdisc=fq\n"


@pytest.mark.parametrize("enabled", [pytest.param(True, id="enabled"), pytest.param(False, id="not_enabled")])
@pytest.mark.parametrize("runs", [pytest.param(True, id="runs"), pytest.param(False, id="stopped")])
def test_a_timer_gets_its_own_state_back(host: DriftHost, enabled: bool, runs: bool) -> None:
    """The row stays (the stub never clears it), so the repair is rolled back."""
    timer, path = "vpn-bot-ip2asn.timer", "/etc/systemd/system/vpn-bot-ip2asn.timer"
    host.put(path, "[Timer]\n")
    host.say("rows", f"MISMATCH|unit|{timer}|{path}|NeedDaemonReload=yes\n")
    if enabled:
        host.say(f"enabled-{timer}", "enabled\n")
    host.say(f"state-{timer}", "active\n" if runs else "inactive\n")
    assert host.go("host_mismatch", path)["outcome"] == "rolled_back", host.events(5)
    assert (host.sd / f"enabled-{timer}").exists() is enabled
    assert (host.sd / f"state-{timer}").read_text(encoding="utf-8").strip() == ("active" if runs else "inactive")


def _masked(host: DriftHost, *, runs: bool = True) -> tuple[str, Path]:
    unit = MASKED.rsplit("/", 1)[1]
    host.say("rows", f"MISMATCH|masked|{unit}|{MASKED}|{unit} is masked but still active\n")
    host.say(f"state-{unit}", "active\n" if runs else "inactive\n")
    real = host.file(MASKED)
    real.parent.mkdir(parents=True, exist_ok=True)
    return f"state-{unit}", real


@pytest.mark.parametrize("runs", [pytest.param(True, id="ran"), pytest.param(False, id="did_not_run")])
def test_a_switched_off_unit_gets_its_own_state_back(host: DriftHost, runs: bool) -> None:
    """The row stays, so the repair is rolled back: the unit runs again under its mask, as before."""
    state, real = _masked(host, runs=runs)
    real.symlink_to("/dev/null")
    assert host.go("host_mismatch", MASKED)["outcome"] == "rolled_back", host.events(5)
    assert (host.sd / state).read_text(encoding="utf-8").strip() == ("active" if runs else "inactive")
    assert real.readlink() == Path("/dev/null")


def test_a_switched_off_unit_that_cannot_start_again_is_said(host: DriftHost) -> None:
    state, real = _masked(host)
    real.symlink_to("/dev/null")
    host.say("falls-" + state.removeprefix("state-"), "")
    assert host.go("host_mismatch", MASKED)["outcome"] == "failed", host.events(5)
    assert "not found" in texts(host.events(5))
    assert real.readlink() == Path("/dev/null"), "the mask is back in any case"


def test_a_unit_without_its_switch_is_not_stopped(host: DriftHost) -> None:
    state, real = _masked(host)
    assert host.phase("plan", "host_mismatch", MASKED)["outcome"] == "failed"
    assert "the next update does it" in texts(host.events(5))
    real.write_text("[Service]\n", encoding="utf-8")   # a unit file of its own stands there
    assert host.go("host_mismatch", MASKED)["outcome"] == "succeeded", host.events(5)
    assert not os.path.lexists(real) and len(host.attic()) == 1
    assert (host.sd / state).read_text(encoding="utf-8").strip() == "active"


# --------------------------------------------------------------------------- #
# SSH: the owner's key, the owner's word
# --------------------------------------------------------------------------- #
def test_without_a_key_of_your_own_ssh_is_not_touched(host: DriftHost) -> None:
    host.put(SSH_FILE, "PasswordAuthentication yes\n")
    host.say("personal", "0")
    assert host.phase("plan", "ssh_config", SSH_FILE)["outcome"] == "failed"
    assert "no key of your own" in texts(host.events(5))


def test_ssh_that_nobody_confirmed_goes_back(host: DriftHost) -> None:
    host.put(SSH_FILE, "PasswordAuthentication yes\n")
    host.say("state-ssh.service", "active")
    done = host.go("ssh_config", SSH_FILE, VPN_BOT_WIZARD_SELFTEST_ASK_TIMEOUT="0.3")
    assert done["outcome"] == "rolled_back", host.events(5)
    assert host.text(SSH_FILE) == "PasswordAuthentication yes\n"
    assert host.calls_of("systemctl").count("systemctl reload ssh.service") == 2
    assert "nobody confirmed" in texts(host.events(5))


@pytest.mark.parametrize(("ok", "outcome"), [(True, "succeeded"), (False, "rolled_back")])
def test_the_owners_answer_decides(host: DriftHost, ok: bool, outcome: str) -> None:
    host.put(SSH_FILE, "PasswordAuthentication yes\n")
    shown = host.plan("ssh_config", SSH_FILE)
    assert "10 minutes" in shown

    def answer() -> None:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            asks = [e for e in host.events(5) if e["event"] == "ask"]
            if asks:
                path = host.file(f"/run/vpn-bot/wizard/5.{asks[0]['nonce']}.json")
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_suffix(".tmp")
                tmp.write_text(json.dumps({"run": 5, "nonce": asks[0]["nonce"], "ok": ok}), encoding="utf-8")
                tmp.chmod(0o600)
                tmp.replace(path)
                return
            time.sleep(0.05)

    bot = threading.Thread(target=answer)
    bot.start()
    done = host.phase("execute", "ssh_config", SSH_FILE, VPN_BOT_WIZARD_SELFTEST_ASK_TIMEOUT="20")
    bot.join()
    assert done["outcome"] == outcome, host.events(5)
    assert host.text(SSH_FILE) == f"PasswordAuthentication {'no' if ok else 'yes'}\n"


def test_settings_sshd_refuses_never_load(host: DriftHost) -> None:
    host.put(SSH_FILE, "PasswordAuthentication yes\n")
    host.say("state-ssh.service", "active")
    host.plan("ssh_config", SSH_FILE)
    # Only the first `sshd -t` refuses: the previous settings are fine.
    host.stub("sshd", 'if [ ! -f "$SD/once" ]; then : > "$SD/once"; echo "Bad configuration option"; exit 255; fi\n')
    assert host.phase("execute", "ssh_config", SSH_FILE)["outcome"] == "rolled_back", host.events(5)
    assert host.text(SSH_FILE) == "PasswordAuthentication yes\n"


# --------------------------------------------------------------------------- #
# The checkout
# --------------------------------------------------------------------------- #
def test_local_changes_are_saved_and_the_tree_is_clean(host: DriftHost) -> None:
    (host.app / "bot.py").write_text("print('patched')\n", encoding="utf-8")
    host.put(f"{APP}/extra/new.txt", "mine\n")
    host.put(f"{APP}/data/keep", "x")
    shown = host.plan("dirty_tree", APP)
    assert "bot.py" in shown and "extra/new.txt" in shown
    assert host.phase("execute", "dirty_tree", APP)["outcome"] == "succeeded", host.events(5)
    assert git(host.app, "status", "--porcelain") == ""
    assert (host.app / "bot.py").read_text(encoding="utf-8") == "print('the bot')\n"
    assert not (host.app / "extra").exists()
    assert (host.app / ".env").is_file() and (host.app / "data/keep").is_file()
    archive, patch = sorted(host.attic(), key=lambda p: ".patch" in p.name)
    assert "print('patched')" in patch.read_text(encoding="utf-8") and archive.name.startswith("vpn-service-new-files.tar.gz")
    assert {stat.S_IMODE(p.stat().st_mode) for p in (archive, patch)} == {0o600}


def test_a_rollback_brings_the_local_changes_back(host: DriftHost) -> None:
    (host.app / "bot.py").write_text("print('patched')\n", encoding="utf-8")
    host.put(f"{APP}/extra/new.txt", "mine\n")
    host.plan("dirty_tree", APP)
    for phase in ("apply", "rollback"):
        proc = host.helper("vpn-bot-wizard-drift", phase, "--run", "5", "--param", "code=dirty_tree", "--param", f"path={APP}")
        assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (host.app / "bot.py").read_text(encoding="utf-8") == "print('patched')\n"
    assert host.text(f"{APP}/extra/new.txt") == "mine\n"


def test_what_only_the_index_has_is_saved_and_comes_back(host: DriftHost) -> None:
    original = (host.app / "bot.py").read_text(encoding="utf-8")
    (host.app / "bot.py").write_text("print('staged')\n", encoding="utf-8")
    git(host.app, "add", "bot.py")
    (host.app / "bot.py").write_text(original, encoding="utf-8")
    host.plan("dirty_tree", APP)
    assert "print('staged')" in host.file("/var/lib/vpn-bot-wizard/5.differences.txt").read_text(encoding="utf-8")
    for phase, text in (("apply", "the bot"), ("rollback", "staged")):
        proc = host.helper("vpn-bot-wizard-drift", phase, "--run", "5", "--param", "code=dirty_tree", "--param", f"path={APP}")
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert git(host.app, "show", ":bot.py") == f"print('{text}')\n"
    assert (host.app / "bot.py").read_text(encoding="utf-8") == original
    assert ["print('staged')" in p.read_text(encoding="utf-8") for p in host.attic() if "staged" in p.name] == [True]


def test_a_file_taken_out_of_the_index_only(host: DriftHost) -> None:
    """Deleted in the index and untracked at once: the tree is clean WITH the file, the way back has its text."""
    git(host.app, "rm", "-q", "--cached", "bot.py")
    (host.app / "bot.py").write_text("print('mine')\n", encoding="utf-8")
    host.plan("dirty_tree", APP)
    for phase, text in (("apply", "the bot"), ("rollback", "mine")):
        proc = host.helper("vpn-bot-wizard-drift", phase, "--run", "5", "--param", "code=dirty_tree", "--param", f"path={APP}")
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert (host.app / "bot.py").read_text(encoding="utf-8") == f"print('{text}')\n"
        assert phase == "rollback" or git(host.app, "status", "--porcelain") == ""


@pytest.mark.parametrize("name", [".env", "data/vpn.db", ".env.bak", "logs/bot.log"])
def test_the_bots_own_data_in_the_index_is_never_cleaned(host: DriftHost, name: str) -> None:
    """`git add -f` lists what git ignores; the way to a clean tree would delete it."""
    host.put(f"{APP}/{name}", "KEY=value\n")
    git(host.app, "add", "-f", name)
    assert host.phase("plan", "dirty_tree", APP)["outcome"] != "planned"
    assert "the bot's own data" in texts(host.events(5))
    assert host.text(f"{APP}/{name}") == "KEY=value\n" and not host.attic()


@pytest.mark.parametrize("name", [pytest.param("bot.py", id="tracked"), pytest.param("new.txt", id="untracked")])
def test_a_file_edited_again_since_stops_the_cleaning(host: DriftHost, name: str) -> None:
    """The list of files is the same, what is in one of them is not what the plan showed."""
    host.put(f"{APP}/{name}", "print('patched')\n")
    host.plan("dirty_tree", APP)
    host.put(f"{APP}/{name}", "print('patched twice')\n")
    assert host.phase("execute", "dirty_tree", APP)["outcome"] != "succeeded"
    assert host.text(f"{APP}/{name}") == "print('patched twice')\n" and not host.attic()
    assert "the server changed since the plan was shown" in texts(host.events(5))


def test_a_file_changed_since_stops_the_cleaning(host: DriftHost) -> None:
    (host.app / "bot.py").write_text("print('patched')\n", encoding="utf-8")
    host.plan("dirty_tree", APP)
    host.put(f"{APP}/another.txt", "came later\n")
    assert host.phase("execute", "dirty_tree", APP)["outcome"] != "succeeded"
    assert host.text(f"{APP}/another.txt") == "came later\n" and not host.attic()


def test_the_other_working_copy_lets_main_go(host: DriftHost) -> None:
    git(host.app, "checkout", "-q", "--detach")
    other = host.file("/root/copy")
    other.parent.mkdir(parents=True, exist_ok=True)
    git(host.app, "worktree", "add", "-q", str(other), "main")
    assert host.go("branch_held", "/root/copy")["outcome"] == "succeeded", host.events(5)
    assert git(other, "rev-parse", "--abbrev-ref", "HEAD").strip() == "HEAD" and (other / "bot.py").is_file()


# --------------------------------------------------------------------------- #
# The backends
# --------------------------------------------------------------------------- #
def _live_xray(host: DriftHost) -> list[dict[str, str]]:
    skeleton = (ROOT / "deploy/xray/config.skeleton.json").read_text(encoding="utf-8")
    live = json.loads(re.sub(r"<([A-Z0-9_]+)>", lambda m: "live-" + m.group(1).lower(), skeleton))
    clients = [{"id": f"00000000-0000-4000-8000-00000000000{n}", "email": f"user-{n}"} for n in range(3)]
    ports = []
    for inbound in live["inbounds"]:
        if isinstance(inbound.get("port"), int):
            ports.append(f"tcp LISTEN 0 1 0.0.0.0:{inbound['port']} 0.0.0.0:*\n")
        reality = (inbound.get("streamSettings") or {}).get("realitySettings")
        if reality:
            reality["privateKey"] = SECRET
        if "clients" in (inbound.get("settings") or {}):
            inbound["settings"]["clients"] = [{**c, "flow": "xtls-rprx-vision"} for c in clients]
    live["log"] = {**(live.get("log") or {}), "loglevel": "debug"}
    host.put(XRAY, json.dumps(live)).chmod(0o600)
    host.say("ports", "".join(ports))
    return clients


def test_xray_gets_the_structure_and_keeps_its_clients(host: DriftHost) -> None:
    clients = _live_xray(host)
    shown = host.plan("config_xray", XRAY)
    assert "The clients' keys stay: 3" in shown and '"loglevel": "debug"' in shown and SECRET not in shown
    done = host.phase("execute", "config_xray", XRAY)
    assert done["outcome"] == "succeeded", host.events(5)
    now = json.loads(host.text(XRAY))
    assert now["log"].get("loglevel") != "debug"
    kept = [c["id"] for i in now["inbounds"] for c in (i.get("settings") or {}).get("clients") or []]
    assert set(kept) == {c["id"] for c in clients}
    assert SECRET in host.text(XRAY) and SECRET not in host.said()
    assert not [c for c in clients if c["id"] in host.said()], "no client's id in the log"
    assert "systemctl restart xray.service" in host.calls_of("systemctl")


@pytest.mark.parametrize("what", [pytest.param("client", id="a_client"), pytest.param("rule", id="a_rule")])
def test_xray_changed_since_the_plan(host: DriftHost, what: str) -> None:
    """A key issued in between is the bot's; a rule added in between was in no plan."""
    _live_xray(host)
    host.plan("config_xray", XRAY)
    live = json.loads(host.text(XRAY))
    if what == "client":
        next(i for i in live["inbounds"] if "clients" in (i.get("settings") or {}))["settings"]["clients"].append(
            {"id": "00000000-0000-4000-8000-00000000000a", "email": "user-new"})
    else:
        live.setdefault("routing", {}).setdefault("rules", []).append({"type": "field", "port": "25", "outboundTag": "block"})
    host.put(XRAY, json.dumps(live))
    done = host.phase("execute", "config_xray", XRAY)
    if what == "client":
        assert done["outcome"] == "succeeded" and "00000000000a" in host.text(XRAY), host.events(5)
    else:
        assert done["outcome"] != "succeeded" and json.loads(host.text(XRAY)) == live
        assert "the server changed since the plan was shown" in texts(host.events(5))


def test_xray_with_an_env_changed_since_the_plan(host: DriftHost) -> None:
    """The merge takes the name and the path from .env: another one was in no plan."""
    _live_xray(host)
    env = host.file(APP + "/.env")
    env.write_text((env.read_text(encoding="utf-8") if env.exists() else "") + "XRAY_XHTTP_PATH=/planned\n", encoding="utf-8")
    host.plan("config_xray", XRAY)
    before = host.text(XRAY)
    env.write_text(env.read_text(encoding="utf-8").replace("/planned", "/another"), encoding="utf-8")
    assert host.phase("execute", "config_xray", XRAY)["outcome"] != "succeeded"
    assert "the server changed since the plan was shown" in texts(host.events(5)) and host.text(XRAY) == before


def test_the_merge_waits_for_the_bot_that_is_writing(host: DriftHost) -> None:
    """The bot in the helper model holds the lock of its staging directory while it prepares its
    candidate: the merge does not go in between, the configuration stays as it was."""
    _live_xray(host)
    before = host.text(XRAY)
    host.plan("config_xray", XRAY)
    lock = host.put("/run/vpn-bot/xray/.config.json.lock", "")
    with lock.open("r+") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        proc = host.helper("vpn-bot-wizard-drift", "apply", "--run", "5", "--param", "code=config_xray", "--param", f"path={XRAY}")
    assert proc.returncode != 0 and "is held" in texts(host.events(5)) and host.text(XRAY) == before
    assert host.phase("execute", "config_xray", XRAY)["outcome"] == "succeeded", host.events(5)


@pytest.mark.parametrize("there", ["/run/vpn-bot", "/run/vpn-bot/xray"])
def test_the_bots_first_write_waits_for_the_merge_too(host: DriftHost, there: str) -> None:
    """There is no lock before the bot's first write: the merge makes it, or that write would put the
    old structure back after it."""
    _live_xray(host)
    host.plan("config_xray", XRAY)
    host.file(there).mkdir(parents=True)
    lock = host.file("/run/vpn-bot/xray/.config.json.lock")
    # `xray run -test` of the merge happens under the locks: what the bot would find there then.
    host.stub("xray", f'if flock -n "{lock}" true; then echo free; else echo held; fi >> "$SD/lock"\n')
    assert host.phase("execute", "config_xray", XRAY)["outcome"] == "succeeded", host.events(5)
    assert set((host.sd / "lock").read_text(encoding="utf-8").split()) == {"held"}
    owner, made = host.file("/run/vpn-bot").stat(), lock.stat()
    assert (made.st_uid, made.st_gid, made.st_mode & 0o777) == (owner.st_uid, owner.st_gid, 0o600)
    assert lock.parent.stat().st_uid == owner.st_uid


def test_a_bot_of_root_gets_no_staging_directory(host: DriftHost) -> None:
    _live_xray(host)
    assert host.go("config_xray", XRAY)["outcome"] == "succeeded", host.events(5)
    assert not host.file("/run/vpn-bot/xray").exists()


def test_a_linked_xray_configuration_is_refused(host: DriftHost) -> None:
    _live_xray(host)
    host.put("/root/xray.json", host.text(XRAY))
    host.file(XRAY).unlink()
    host.file(XRAY).symlink_to("/root/xray.json")
    assert host.phase("plan", "config_xray", XRAY)["outcome"] != "planned"
    assert "is a link to /root/xray.json" in texts(host.events(5)) and host.file(XRAY).is_symlink()


def test_xray_that_does_not_listen_gets_its_configuration_back(host: DriftHost) -> None:
    _live_xray(host)
    before = host.text(XRAY)
    host.plan("config_xray", XRAY)
    host.stub("ss", ":\n")
    assert host.phase("execute", "config_xray", XRAY)["outcome"] == "rolled_back", host.events(5)
    assert host.text(XRAY) == before


def test_a_block_that_only_moved_shows_no_client(host: DriftHost) -> None:
    """`settings` after the other members: the merge puts the whole block elsewhere, so the
    difference carries it — with the number of the clients, never a client."""
    clients = _live_xray(host)
    live = json.loads(host.text(XRAY))
    live["inbounds"] = [{**{k: v for k, v in i.items() if k != "settings"}, "settings": i["settings"]} for i in live["inbounds"]]
    host.put(XRAY, json.dumps(live))
    host.plan("config_xray", XRAY)
    shown = host.said() + host.file("/var/lib/vpn-bot-wizard/5.differences.txt").read_text(encoding="utf-8")
    assert '"clients": "(3)"' in shown, "the block is in the difference"
    assert not [c for c in clients if c["id"] in shown or c["email"] in shown]


def test_the_way_back_keeps_the_clients_of_now(host: DriftHost) -> None:
    """One key is revoked and one issued while Xray is being checked; the check fails."""
    _live_xray(host)
    host.plan("config_xray", XRAY)
    new = "00000000-0000-4000-8000-00000000000a"
    (host.sd / "bot-writes.py").write_text(f"""
import json, pathlib
path = pathlib.Path({str(host.file(XRAY))!r})
config = json.loads(path.read_text())
for inbound in config["inbounds"]:
    if "clients" in (inbound.get("settings") or {{}}):
        inbound["settings"]["clients"] = [*inbound["settings"]["clients"][1:], {{"id": "{new}", "email": "user-new"}}]
path.write_text(json.dumps(config))
""", encoding="utf-8")
    host.stub("ss", f'[ -f "$SD/wrote" ] || {{ [ "$(cat "$SD/state-xray.service" 2>/dev/null)" = active ] && {sys.executable} "$SD/bot-writes.py" && : > "$SD/wrote"; }}\n')
    assert host.phase("execute", "config_xray", XRAY)["outcome"] == "rolled_back", host.events(5)
    now = json.loads(host.text(XRAY))
    assert now["log"]["loglevel"] == "debug", "the structure of before"
    for inbound in now["inbounds"]:
        if "clients" in (inbound.get("settings") or {}):
            assert [c["id"][-1] for c in inbound["settings"]["clients"]] == ["1", "2", "a"]
    assert stat.S_IMODE(host.file(XRAY).stat().st_mode) == 0o600


def test_a_configuration_xray_refuses_is_refused_in_the_plan(host: DriftHost) -> None:
    _live_xray(host)
    host.say("xray", "Failed to start: main: bad config")
    assert host.phase("plan", "config_xray", XRAY)["outcome"] == "failed"
    assert "bad config" in texts(host.events(5))


def test_hysteria_is_installed_by_its_own_installer(host: DriftHost) -> None:
    host.put(HYSTERIA, "listen: :443\n")
    host.say("ports", "udp UNCONN 0 0 *:443 *:*\n")
    assert host.go("config_hysteria", HYSTERIA)["outcome"] == "succeeded", host.events(5)
    assert host.text(HYSTERIA) == "the new hysteria\n"


def test_hysteria_that_does_not_listen_gets_its_configuration_back(host: DriftHost) -> None:
    host.put(HYSTERIA, "listen: :443\n")
    assert host.go("config_hysteria", HYSTERIA)["outcome"] == "rolled_back", host.events(5)
    assert host.text(HYSTERIA) == "listen: :443\n"
