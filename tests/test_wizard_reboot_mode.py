"""«🔁 Безопасный ребут» and the report after a boot — scripts/wizard/vpn-bot-wizard-reboot and
scripts/wizard/vpn-bot-wizard-postboot (docs/reboot.md), on a fake root with stubs.

* The gate: amneziawg must be "installed" by dkms for the kernel GRUB boots next (GRUB_DEFAULT,
  grubenv's saved_entry, a submenu path, /boot/vmlinuz without a grub.cfg); another wizard
  run, a deploy, the deploy lock, dpkg block; reboot-required only informs.
* apply arms a transient timer (systemd-run --on-active) whose job — `fire` — checks the
  gate once more and the wizard's lock before `systemctl reboot`.
* The report after the boot, from fixtures: the self-check's listeners and WARP items, the
  host's egress, failed units, what warp-failsafe logged this boot, the restarts.
"""

from __future__ import annotations

import fcntl
import importlib.machinery
import importlib.util
import json
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from reality_fakes import shown_steps
from test_wizard_helpers import WIZ, Host

pytestmark = pytest.mark.timeout(120)

NEW = "6.8.0-50-generic"
OLD = "6.8.0-49-generic"

GRUB_CFG = f"""
### BEGIN /etc/grub.d/10_linux ###
function gfxmode {{
\tset gfxpayload="${{1}}"
}}
menuentry 'Ubuntu' --class ubuntu $menuentry_id_option 'gnulinux-simple-1234' {{
\trecordfail
\tlinux\t/boot/vmlinuz-{NEW} root=UUID=1234 ro
\tinitrd\t/boot/initrd.img-{NEW}
}}
submenu 'Advanced options for Ubuntu' $menuentry_id_option 'gnulinux-advanced-1234' {{
\tmenuentry 'Ubuntu, with Linux {NEW}' --class ubuntu $menuentry_id_option 'gnulinux-{NEW}-advanced-1234' {{
\t\tlinux\t/boot/vmlinuz-{NEW} root=UUID=1234 ro
\t}}
\tmenuentry 'Ubuntu, with Linux {NEW} (recovery mode)' $menuentry_id_option 'gnulinux-{NEW}-recovery-1234' {{
\t\tlinux\t/boot/vmlinuz-{NEW} root=UUID=1234 ro recovery nomodeset
\t}}
\tmenuentry 'Ubuntu, with Linux {OLD}' --class ubuntu $menuentry_id_option 'gnulinux-{OLD}-advanced-1234' {{
\t\tlinux\t/boot/vmlinuz-{OLD} root=UUID=1234 ro
\t}}
}}
### END /etc/grub.d/10_linux ###
"""

DKMS_BOTH = f"amneziawg/1.0.20240213, {OLD}, x86_64: installed\namneziawg/1.0.20240213, {NEW}, x86_64: installed\n"
DKMS_OLD_ONLY = f"amneziawg/1.0.20240213, {OLD}, x86_64: installed\n"


class RebootHost(Host):
    def __init__(self, tmp: Path) -> None:
        super().__init__(tmp)
        sd = self.bin.parent
        (sd / "units").write_text("", encoding="utf-8")
        (sd / "busy").write_text("inactive\ninactive\n", encoding="utf-8")
        (sd / "dkms").write_text(DKMS_BOTH, encoding="utf-8")
        (sd / "uname").write_text(OLD + "\n", encoding="utf-8")
        self.write("/boot/grub/grub.cfg", GRUB_CFG)
        self.write("/etc/default/grub", 'GRUB_DEFAULT=0\nGRUB_TIMEOUT=0\n')
        self.write("/etc/amnezia/amneziawg/awg0.conf", "[Interface]\n")
        self.write("/proc/sys/kernel/random/boot_id", "0a1b2c3d-0000-4000-8000-000000000001\n")
        self.write("/proc/uptime", "600.00 1000.00\n")
        self.stub("uname", 'cat "$SD/uname"\n')
        self.stub("dkms", '[ -f "$SD/no-dkms" ] && exit 127; cat "$SD/dkms"\n')
        self.stub("systemctl", r'''
case "$*" in
  "list-units"*) cat "$SD/units" ;;
  "is-active vpn-bot-deploy.service vpn-relay-update.service") cat "$SD/busy" ;;
  "is-active vpn-bot-wizard-"*"-reboot.timer") cat "$SD/timer" 2>/dev/null || echo inactive ;;
  "is-active vpn-bot.service") echo active ;;
  "is-enabled warp-routes.service") echo disabled; exit 1 ;;
  "is-enabled warp-failsafe.timer") cat "$SD/failsafe-timer-enabled" 2>/dev/null || echo disabled ;;
  "is-enabled warp-failsafe.service") cat "$SD/failsafe-enabled" 2>/dev/null || echo disabled ;;
  "--failed"*) cat "$SD/failed" 2>/dev/null || true ;;
  "show -p ActiveState -p ActiveEnterTimestampMonotonic xray.service") cat "$SD/xray-active" ;;
  "show -p LoadState -p NRestarts "*) unit="${@: -1}"; cat "$SD/nrestarts.$unit" 2>/dev/null || printf 'LoadState=not-found\nNRestarts=0\n' ;;
  *) : ;;
esac
''')

    def write(self, rel: str, text: str) -> Path:
        path = self.file(rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def set(self, name: str, text: str) -> None:
        (self.bin.parent / name).write_text(text, encoding="utf-8")


@pytest.fixture
def host(tmp_path: Path) -> RebootHost:
    return RebootHost(tmp_path)


def _items(events: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {e["key"]: e for e in events if e["event"] == "item"}


def _outcome(events: list[dict[str, Any]]) -> str:
    done = [e for e in events if e["event"] == "finished"]
    assert done, events
    return str(done[-1]["outcome"])


def _run(host: RebootHost, run_id: int, phase: str, mode: str = "reboot", *params: str) -> list[dict[str, Any]]:
    args = ["run", "--mode", mode, "--run", str(run_id), "--phase", phase]
    for p in params:
        args += ["--param", p]
    host.launcher(*args)
    return host.events(run_id)


# --------------------------------------------------------------------------- #
# The gate
# --------------------------------------------------------------------------- #
def test_a_green_gate_plans_the_reboot(host: RebootHost) -> None:
    events = _run(host, 1, "plan")
    assert _outcome(events) == "planned"
    items = _items(events)
    assert {k: v["level"] for k, v in items.items()} == {
        "reboot_required": "green", "kernel": "green", "dkms": "green", "busy": "green", "dpkg": "green"}
    assert f"GRUB boots {NEW} (running {OLD}; GRUB_DEFAULT=0 → Ubuntu)" in items["kernel"]["text"]
    assert f"amneziawg is installed by dkms for {NEW}" == items["dkms"]["text"]
    plan = [e for e in events if e["event"] == "plan"][-1]
    assert plan["blocked"] is False and "the reboot in 60 s" in plan["text"]
    assert host.calls_of("systemd-run") == [], "the plan arms nothing"
    assert shown_steps(events) == ["reboot_gate wait", "reboot_timer wait"]


def test_the_gate_blocks_when_dkms_has_no_module_for_the_kernel_grub_boots(host: RebootHost) -> None:
    host.set("dkms", DKMS_OLD_ONLY)
    events = _run(host, 2, "plan")
    assert _outcome(events) == "failed"
    dkms = _items(events)["dkms"]
    assert dkms["level"] == "red"
    assert f"NOT installed for {NEW}" in dkms["text"] and f"{OLD}: installed" in dkms["text"]
    assert NEW in dkms["text"] and "«🔧 Build the AmneziaWG module»" in dkms["text"]
    assert "BLOCKED" in [e for e in events if e["event"] == "plan"][-1]["text"]


def test_dkms_missing_while_amneziawg_is_used_blocks(host: RebootHost) -> None:
    host.set("no-dkms", "1")
    assert _items(_run(host, 3, "plan"))["dkms"]["level"] == "red"


def test_a_host_without_amneziawg_needs_no_module(host: RebootHost) -> None:
    host.file("/etc/amnezia/amneziawg/awg0.conf").unlink()
    host.set("dkms", "")
    host.set("no-dkms", "1")
    items = _items(_run(host, 4, "plan"))
    assert items["dkms"]["level"] == "green" and "not used" in items["dkms"]["text"]


@pytest.mark.parametrize(("grub_default", "grubenv", "kernel"), [
    ("GRUB_DEFAULT=0", "", NEW),
    ('GRUB_DEFAULT="1>2"', "", OLD),
    ("GRUB_DEFAULT=saved", f"saved_entry=gnulinux-{OLD}-advanced-1234\n", OLD),
    ("GRUB_DEFAULT=saved", f"saved_entry=Advanced options for Ubuntu>Ubuntu, with Linux {OLD}\n", OLD),
    ("GRUB_DEFAULT=saved", "", NEW),
    ("GRUB_DEFAULT='gnulinux-advanced-1234>gnulinux-" + NEW + "-advanced-1234'", "", NEW),
])
def test_the_kernel_grub_boots_is_resolved_like_grub(host: RebootHost, grub_default: str, grubenv: str, kernel: str) -> None:
    host.write("/etc/default/grub", grub_default + "\n")
    if grubenv:
        host.write("/boot/grub/grubenv", "# GRUB Environment Block\n" + grubenv)
    host.set("dkms", f"amneziawg/1.0, {kernel}, x86_64: installed\n")
    items = _items(_run(host, 5, "plan"))
    assert f"GRUB boots {kernel}" in items["kernel"]["text"]
    assert items["dkms"]["level"] == "green"


def test_an_unresolvable_grub_default_blocks_while_amneziawg_is_used(host: RebootHost) -> None:
    host.write("/etc/default/grub", 'GRUB_DEFAULT="7"\n')
    items = _items(_run(host, 6, "plan"))
    assert items["kernel"]["level"] == "yellow" and "does not resolve" in items["kernel"]["text"]
    assert items["dkms"]["level"] == "red"


def test_without_grub_cfg_the_vmlinuz_link_names_the_kernel(host: RebootHost) -> None:
    host.file("/boot/grub/grub.cfg").unlink()
    link = host.file("/boot/vmlinuz")
    link.symlink_to(f"vmlinuz-{NEW}")
    assert f"GRUB boots {NEW}" in _items(_run(host, 7, "plan"))["kernel"]["text"]


@pytest.mark.parametrize("line", [
    "vpn-bot-wizard-9.service loaded active running vpn-bot setup wizard",
    "vpn-bot-wizard-9-deadman.timer loaded active waiting vpn-bot wizard run 9: dead-man rollback",
])
def test_an_active_wizard_run_blocks(host: RebootHost, line: str) -> None:
    host.set("units", line + "\n")
    events = _run(host, 8, "plan")
    assert _outcome(events) == "failed"
    busy = _items(events)["busy"]
    assert busy["level"] == "red" and "vpn-bot-wizard-9" in busy["text"]


def test_the_runs_own_unit_is_not_busy(host: RebootHost) -> None:
    host.set("units", "vpn-bot-wizard-10.service loaded active running vpn-bot setup wizard: run 10\n")
    assert _items(_run(host, 10, "plan"))["busy"]["level"] == "green"


def test_a_running_deploy_blocks(host: RebootHost) -> None:
    host.set("busy", "active\ninactive\n")
    busy = _items(_run(host, 11, "plan"))["busy"]
    assert busy["level"] == "red" and "vpn-bot-deploy.service" in busy["text"]


def test_the_deploy_lock_blocks(host: RebootHost) -> None:
    lock = host.file("/run/vpn-bot-deploy.lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        busy = _items(_run(host, 12, "plan"))["busy"]
    assert busy["level"] == "red" and "deploy lock" in busy["text"]


def test_a_running_package_manager_blocks(host: RebootHost) -> None:
    lock = host.file("/var/lib/dpkg/lock-frontend")
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("w") as fh:
        fcntl.lockf(fh, fcntl.LOCK_EX)
        # A POSIX lock is per process: the helper (another process) sees it held.
        dpkg = _items(_run(host, 13, "plan"))["dpkg"]
    assert dpkg["level"] == "red"


def test_reboot_required_informs_and_never_blocks(host: RebootHost) -> None:
    host.write("/var/run/reboot-required", "*** System restart required ***\n")
    host.write("/var/run/reboot-required.pkgs", "linux-image-generic\nlibc6\n")
    events = _run(host, 14, "plan")
    assert _outcome(events) == "planned"
    item = _items(events)["reboot_required"]
    assert item["level"] == "yellow" and "libc6, linux-image-generic" in item["text"]


# --------------------------------------------------------------------------- #
# apply / verify / rollback / fire
# --------------------------------------------------------------------------- #
def test_apply_arms_a_transient_timer_whose_job_is_fire(host: RebootHost) -> None:
    host.set("timer", "active\n")
    events = _run(host, 20, "execute", "reboot", "delay=90")
    assert _outcome(events) == "succeeded"
    (call,) = host.calls_of("systemd-run")
    argv = call.split(" ")
    assert argv[1:5] == ["--unit=vpn-bot-wizard-20-reboot", "--on-active=90", "--collect", "--quiet"]
    assert argv[-4:] == [str(WIZ / "vpn-bot-wizard-reboot"), "fire", "--run", "20"]
    state = json.loads(host.file("/var/lib/vpn-bot-wizard/reboot.json").read_text())
    assert state["state"] == "armed" and state["run"] == 20 and state["kernel"] == NEW
    assert state["boot_id"] == "0a1b2c3d-0000-4000-8000-000000000001"
    result = [e for e in events if e["event"] == "result"][-1]
    assert result["verdict"] == "reboot_armed" and "the report comes after the boot" in result["text"]
    assert host.calls_of("systemctl").count("systemctl reboot") == 0, "the reboot is the timer's, never apply's"
    assert shown_steps(events) == ["reboot_gate run", "reboot_timer wait", "reboot_gate ok", "reboot_timer run"]


def test_apply_checks_the_gate_again(host: RebootHost) -> None:
    host.set("dkms", DKMS_OLD_ONLY)
    events = _run(host, 21, "execute")
    assert _outcome(events) == "failed"
    assert host.calls_of("systemd-run") == []
    assert [e for e in events if e["event"] == "result"][0]["verdict"] == "blocked"


def test_a_timer_that_does_not_wait_fails_verify_and_is_stopped(host: RebootHost) -> None:
    events = _run(host, 22, "execute")
    assert _outcome(events) == "rolled_back"
    assert "systemctl stop vpn-bot-wizard-22-reboot.timer" in host.calls_of("systemctl")
    assert json.loads(host.file("/var/lib/vpn-bot-wizard/reboot.json").read_text())["state"] == "cancelled"


def _fire(host: RebootHost, run_id: int) -> int:
    return host.helper("vpn-bot-wizard-reboot", "fire", "--run", str(run_id)).returncode


def _arm(host: RebootHost, run_id: int) -> None:
    host.write("/var/lib/vpn-bot-wizard/reboot.json", json.dumps({"run": run_id, "state": "armed", "kernel": NEW}))


def test_fire_reboots_when_the_gate_is_still_green(host: RebootHost) -> None:
    _arm(host, 30)
    host.set("units", "vpn-bot-wizard-30-reboot.service loaded active running vpn-bot wizard run 30: safe reboot\n")
    assert _fire(host, 30) == 0
    assert "systemctl reboot" in host.calls_of("systemctl")
    assert json.loads(host.file("/var/lib/vpn-bot-wizard/reboot.json").read_text())["state"] == "fired"


def test_fire_aborts_when_a_run_started_in_between(host: RebootHost) -> None:
    _arm(host, 31)
    host.set("units", "vpn-bot-wizard-32.service loaded active running vpn-bot setup wizard\n")
    assert _fire(host, 31) == 0
    assert "systemctl reboot" not in host.calls_of("systemctl")
    state = json.loads(host.file("/var/lib/vpn-bot-wizard/reboot.json").read_text())
    assert state["state"] == "aborted" and "vpn-bot-wizard-32" in state["reason"]


def test_fire_aborts_while_the_wizard_lock_is_held(host: RebootHost) -> None:
    _arm(host, 33)
    lock = host.file("/run/vpn-bot-wizard.lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        assert _fire(host, 33) == 0
    assert "systemctl reboot" not in host.calls_of("systemctl")
    assert json.loads(host.file("/var/lib/vpn-bot-wizard/reboot.json").read_text())["state"] == "aborted"


def test_fire_of_a_cancelled_reboot_does_nothing(host: RebootHost) -> None:
    host.write("/var/lib/vpn-bot-wizard/reboot.json", json.dumps({"run": 34, "state": "cancelled"}))
    assert _fire(host, 34) == 0
    assert "systemctl reboot" not in host.calls_of("systemctl")


@pytest.mark.parametrize("delay", ["29", "601", "x"])
def test_the_delay_is_typed(host: RebootHost, delay: str) -> None:
    result = host.launcher("launch", "--mode", "reboot", "--run", "35", "--phase", "plan", "--param", f"delay={delay}")
    assert result.returncode == 2


# --------------------------------------------------------------------------- #
# The library pieces, in process
# --------------------------------------------------------------------------- #
@pytest.fixture
def reboot(host: RebootHost, monkeypatch: pytest.MonkeyPatch) -> Iterator[ModuleType]:
    for key, value in host.env().items():
        monkeypatch.setenv(key, value)
    loader = importlib.machinery.SourceFileLoader("vpn_bot_wizard_reboot_under_test", str(WIZ / "vpn-bot-wizard-reboot"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = module
    try:
        loader.exec_module(module)
        yield module
    finally:
        sys.modules.pop(loader.name, None)


@pytest.mark.parametrize(("text", "states"), [
    (DKMS_BOTH, {OLD: "installed", NEW: "installed"}),
    (f"amneziawg, 1.0.0, {NEW}, x86_64: installed\n", {NEW: "installed"}),
    (f"amneziawg/1.0.0, {NEW}, x86_64: installed (WARNING! Diff between built and installed module!)\n", {NEW: "installed"}),
    (f"amneziawg/1.0.0, {NEW}, x86_64: built\nwireguard/1.0, {NEW}, x86_64: installed\n", {NEW: "built"}),
    ("amneziawg/1.0.0: added\n", {}),
])
def test_dkms_status_is_read_in_both_formats(reboot: ModuleType, text: str, states: dict[str, str]) -> None:
    assert reboot.dkms_states(text) == states


# --------------------------------------------------------------------------- #
# The report after the boot (fixtures)
# --------------------------------------------------------------------------- #
def _postboot(host: RebootHost, run_id: int) -> dict[str, dict[str, Any]]:
    events = _run(host, run_id, "execute", "postboot")
    assert _outcome(events) == "succeeded"
    return _items(events)


LOOPBACK = "2026-12-20 01:01:20,000 INFO subscription_server subscription endpoint listening on 127.0.0.1:8445 (db=x, read-only, enabled=True)"
PUBLIC = "2026-12-20 01:01:20,200 INFO subscription_server subscription endpoint listening on :2096 (HTTPS, cert=/etc/x.pem)"


def _journal(*lines: tuple[float, str]) -> str:
    """journalctl -o json: one object per entry, the monotonic time in microseconds."""
    return "".join(json.dumps({"__MONOTONIC_TIMESTAMP": str(int(at * 1e6)), "MESSAGE": text}) + "\n" for at, text in lines)


def _healthy(host: RebootHost) -> None:
    host.file("/sys/module/amneziawg").mkdir(parents=True, exist_ok=True)
    host.stub("ip", 'case "$*" in "-4 route get 1.1.1.1") echo "1.1.1.1 via 203.0.113.1 dev eth0 src 203.0.113.10 uid 0";; esac\n')
    host.stub("journalctl", 'case "$*" in *"-u vpn-bot-subscription.service"*) cat "$SD/subscription-log" ;; '
                            '*) cat "$SD/failsafe-log" 2>/dev/null || true ;; esac\n')
    host.stub("ss", 'cat "$SD/ss"\n')
    host.set("ss", "LISTEN 0 4096 0.0.0.0:443 0.0.0.0:*\nLISTEN 0 128 127.0.0.1:8445 0.0.0.0:*\nLISTEN 0 128 *:2096 *:*\n")
    host.write("/opt/vpn-service/.env", "SUBSCRIPTION_ENABLED=true\nSUBSCRIPTION_PUBLIC_PORT=2096\n")
    host.set("xray-active", "ActiveState=active\nActiveEnterTimestampMonotonic=41200000\n")
    host.set("subscription-log", _journal((40.9, "Started vpn-bot-subscription.service"), (43.4, LOOPBACK), (43.6, PUBLIC)))
    for unit in ("vpn-bot.service", "xray.service", "awg-quick@awg0.service"):
        host.set(f"nrestarts.{unit}", "NRestarts=0\nLoadState=loaded\n")


def test_a_healthy_boot_is_all_green(host: RebootHost) -> None:
    _healthy(host)
    items = _postboot(host, 40)
    assert {k: v["level"] for k, v in items.items()} == {
        "boot": "green", "ports": "green", "module": "green", "listeners": "green", "warp": "green", "egress": "green",
        "failed_units": "green", "failsafe": "green", "restarts": "green"}
    assert items["boot"]["text"].startswith(f"boot 0a1b2c3d, kernel {OLD}, up 10 min")
    assert items["egress"]["text"].startswith("the host leaves via eth0")
    assert items["restarts"]["text"] == "no restart since the boot (3 unit(s): NRestarts=0)"
    summary = [e for e in host.events(40) if e["event"] == "summary"][-1]
    assert (summary["green"], summary["yellow"], summary["red"]) == (9, 0, 0)


def test_the_report_flags_every_deviation(host: RebootHost) -> None:
    _healthy(host)
    # WARP deployed, the failsafe tore it down, the host leaves through out-warp.
    host.write("/etc/amnezia/out-warp.conf", "[Interface]\nAddress = 172.16.0.2/32\n")
    host.stub("awg", "exit 1\n")
    host.stub("ip", 'case "$*" in "-4 route get 1.1.1.1") echo "1.1.1.1 dev out-warp table 51820 src 172.16.0.2";; *) : ;; esac\n')
    host.set("failsafe-enabled", "enabled\n")
    host.set("failsafe-log", "host egress via out-warp (1.1.1.1 dev out-warp) — reverting to restore SSH\n"
                             "revert complete — host should be reachable on eth0\n")
    host.set("failed", "hysteria-server.service loaded failed failed Hysteria\n")
    host.set("nrestarts.vpn-bot.service", "NRestarts=4\nLoadState=loaded\n")
    host.set("nrestarts.xray.service", "NRestarts=1\nLoadState=loaded\n")
    host.file("/sys/module/amneziawg").rmdir()
    host.stub("vpn-bot-ufw-apply", 'echo "listener=FAIL|tcp=8443|tcp|0.0.0.0|nginx: not allowed"; echo "listeners=fail"\n')
    items = _postboot(host, 41)
    assert items["module"]["level"] == "red"
    assert items["egress"]["level"] == "red" and "through out-warp" in items["egress"]["text"]
    assert items["failsafe"]["level"] == "red" and "revert complete" in items["failsafe"]["text"]
    assert items["failed_units"]["level"] == "red" and "hysteria-server.service" in items["failed_units"]["text"]
    assert items["restarts"]["level"] == "red"
    assert items["restarts"]["text"] == "restarted since the boot: vpn-bot.service ×4, xray.service ×1"
    assert items["listeners"]["level"] == "red"
    assert items["warp"]["level"] == "red", "WARP turned on (no warp_settings) without its interface"


def test_the_ports_are_timed_from_the_kernels_start(host: RebootHost) -> None:
    _healthy(host)
    item = _postboot(host, 47)["ports"]
    assert (item["level"], item["text"]) == (
        "green", "from the kernel's start to the open port: VPN 443 — 41 s, subscription 2096 — 44 s")
    assert item["args"]["vpn_said"]["args"] == {"seconds": "41"}


@pytest.mark.parametrize(("change", "level", "text"), [
    # Not the unit's start (40.9 s), nor the loopback port: the public one, and its first time.
    ({"subscription-log": _journal((40.9, "Started"), (91.0, LOOPBACK), (91.2, PUBLIC), (140.0, PUBLIC))},
     "yellow", "VPN 443 — 41 s, subscription 2096 — 91 s (longer than 90 s)"),
    ({"xray-active": "ActiveState=active\nActiveEnterTimestampMonotonic=90600000\n"},
     "yellow", "VPN 443 — 91 s, subscription 2096 — 44 s (longer than 90 s)"),
    ({"xray-active": "ActiveState=active\nActiveEnterTimestampMonotonic=90000000\n"},
     "green", "VPN 443 — 90 s, subscription 2096 — 44 s"),
    ({"ss": "LISTEN 0 4096 0.0.0.0:443 0.0.0.0:*\nLISTEN 0 4096 0.0.0.0:12096 0.0.0.0:*\n"},
     "yellow", "VPN 443 — 41 s, subscription 2096 — still closed (longer than 90 s)"),
    ({"subscription-log": "-- No entries --\n[1]\n{}\n", "xray-active": "ActiveState=active\nActiveEnterTimestampMonotonic=\n"},
     "green", "VPN 443 — open, since when is not known, subscription 2096 — open, since when is not known"),
], ids=["subscription-late", "xray-late", "just-in-time", "closed", "no-evidence"])
def test_a_port_that_opened_late_is_yellow(host: RebootHost, change: dict[str, str], level: str, text: str) -> None:
    _healthy(host)
    for name, value in change.items():
        host.set(name, value)
    item = _postboot(host, 48)["ports"]
    assert (item["level"], item["text"]) == (level, f"from the kernel's start to the open port: {text}")


@pytest.mark.parametrize(("env", "xray", "text"), [
    ("SUBSCRIPTION_ENABLED=false\nSUBSCRIPTION_PUBLIC_PORT=2096\nXRAY_SERVER_PORT=443\n", True,
     "from the kernel's start to the open port: VPN 443 — 41 s"),
    ("SUBSCRIPTION_ENABLED=true\nSUBSCRIPTION_PUBLIC_PORT=2096\n", False,
     "from the kernel's start to the open port: subscription 2096 — 44 s"),
    ("SUBSCRIPTION_ENABLED=true\nSUBSCRIPTION_PUBLIC_PORT=0\n", False, "neither the VPN nor the subscription has a public port here"),
], ids=["no-subscription", "no-xray", "neither"])
def test_only_the_ports_this_host_has_are_timed(host: RebootHost, env: str, xray: bool, text: str) -> None:
    _healthy(host)
    host.write("/opt/vpn-service/.env", env)
    if not xray:
        host.write("/etc/vpn-bot/uninstalled/xray", "")
    item = _postboot(host, 49)["ports"]
    assert (item["level"], item["text"]) == ("green", text)


def test_a_failsafe_that_has_not_run_yet_is_yellow(host: RebootHost) -> None:
    _healthy(host)
    host.write("/etc/amnezia/out-warp.conf", "[Interface]\n")
    host.write("/proc/uptime", "60.00 100.00\n")
    host.stub("awg", "exit 1\n")
    host.set("failsafe-enabled", "enabled\n")
    item = _postboot(host, 42)["failsafe"]
    assert item["level"] == "yellow" and "it waits 75 s" in item["text"]


def test_a_failsafe_timer_counts_as_enabled(host: RebootHost) -> None:
    """Z11-030: the timer is what is enabled; the service itself reads "static"."""
    _healthy(host)
    host.write("/etc/amnezia/out-warp.conf", "[Interface]\n")
    host.write("/proc/uptime", "60.00 100.00\n")
    host.stub("awg", "exit 1\n")
    host.set("failsafe-timer-enabled", "enabled\n")
    host.set("failsafe-enabled", "static\n")
    item = _postboot(host, 44)["failsafe"]
    assert item["level"] == "yellow" and "it waits 75 s" in item["text"]


def test_a_healthy_failsafe_is_green(host: RebootHost) -> None:
    _healthy(host)
    host.write("/etc/amnezia/out-warp.conf", "[Interface]\n")
    host.stub("awg", "exit 1\n")
    host.set("failsafe-enabled", "enabled\n")
    host.set("failsafe-log", "host egress not via out-warp (WAN eth0) — healthy, no action\n")
    item = _postboot(host, 43)["failsafe"]
    assert item["level"] == "green" and "healthy, nothing to revert" in item["text"]


def test_another_kernel_than_the_gate_expected_is_yellow(host: RebootHost) -> None:
    _healthy(host)
    host.write("/var/lib/vpn-bot-wizard/reboot.json", json.dumps({"run": 9, "state": "fired", "kernel": NEW}))
    item = _postboot(host, 44)["boot"]
    assert item["level"] == "yellow" and f"expected {NEW}" in item["text"]


def test_the_checks_after_the_boot_are_counted(host: RebootHost) -> None:
    _healthy(host)
    _postboot(host, 46)
    assert shown_steps(host.events(46)) == [*(f"checks run {i}/9" for i in range(10)), "checks ok 9/9"]


def test_the_report_changes_nothing(host: RebootHost) -> None:
    _healthy(host)
    _postboot(host, 45)
    mutating = [c for c in host.calls.read_text().splitlines()
                if c.startswith(("systemctl restart", "systemctl start", "systemctl stop", "systemctl reboot", "systemd-run"))]
    assert mutating == []
