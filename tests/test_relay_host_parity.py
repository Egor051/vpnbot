"""The relay's host plumbing on a par with main (docs/host-state.md, relay).

The manifest (MANAGED_HOST_FILES of scripts/deploy.sh) for role relay is EXACTLY the set
below — the journal cap and the swap tuning as on main, 99-relay-forwarding.conf (only the
forwarding-path sysctls of main's), the scheduled reboot — and main's is byte-for-byte
what it was before (sha256 of its entries). deploy.sh's own scan for each role sees just
that; a relay deploy installs and applies the three files; invariants.list pins their
values for role relay.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

import pytest
from test_deploy_host_state import BOTH, Lab

ROOT = Path(__file__).resolve().parents[1]
DEPLOY_SH = ROOT / "scripts" / "deploy.sh"
INVARIANTS = ROOT / "deploy" / "host" / "invariants.list"
FORWARDING = ROOT / "deploy" / "host" / "sysctl" / "99-relay-forwarding.conf"

pytestmark = pytest.mark.timeout(60)

RELAY_MANIFEST = [
    "deploy/host/ssh/00-vpnrelay-keyonly.conf|/etc/ssh/sshd_config.d/00-vpnrelay-keyonly.conf|0644|root:root|ssh|relay|gate=PERSONAL_KEY",
    "deploy/host/ssh/00-vpnrelay-forwarding.conf|/etc/ssh/sshd_config.d/00-vpnrelay-forwarding.conf|0644|root:root|ssh|relay",
    "deploy/host/ssh/ssh.socket-override.conf|/etc/systemd/system/ssh.socket.d/override.conf|0644|root:root|ssh|relay|render=ssh-port",
    "deploy/host/ssh/00-vpn-bot-port.conf|/etc/ssh/sshd_config.d/00-vpn-bot-port.conf|0644|root:root|ssh|relay|render=ssh-port",
    "deploy/host/systemd/vpn-bot-ssh-port.service|/etc/systemd/system/vpn-bot-ssh-port.service|0644|root:root|unit|relay",
    "ucf:/usr/share/openssh/sshd_config|/etc/ssh/sshd_config|0644|root:root|pristine|relay",
    "deploy/host/systemd/vpn-bot-host-check.service|/etc/systemd/system/vpn-bot-host-check.service|0644|root:root|unit|relay",
    "deploy/host/systemd/vpn-bot-host-check.timer|/etc/systemd/system/vpn-bot-host-check.timer|0644|root:root|unit|relay",
    # The daily OS packages check, as on main (docs/packages.md).
    "deploy/host/systemd/vpn-pkg-check.service|/etc/systemd/system/vpn-pkg-check.service|0644|root:root|unit|relay",
    "deploy/host/systemd/vpn-pkg-check.timer|/etc/systemd/system/vpn-pkg-check.timer|0644|root:root|unit|relay",
    # The guard of the security updates, as on main (docs/packages.md).
    "deploy/host/systemd/vpn-pkg-security.service|/etc/systemd/system/vpn-pkg-security.service|0644|root:root|unit|relay",
    "deploy/host/systemd/vpn-pkg-security.timer|/etc/systemd/system/vpn-pkg-security.timer|0644|root:root|unit|relay",
    # Parity with main (this change).
    "deploy/host/journald/10-vpn-bot.conf|/etc/systemd/journald.conf.d/10-vpn-bot.conf|0644|root:root|journald|relay",
    "deploy/host/sysctl/99-swap-tuning.conf|/etc/sysctl.d/99-swap-tuning.conf|0644|root:root|sysctl|relay",
    "deploy/host/sysctl/99-relay-forwarding.conf|/etc/sysctl.d/99-relay-forwarding.conf|0644|root:root|sysctl|relay",
    # The scheduled reboot, offset from main's (tests/test_relay_reboot.py).
    "deploy/host/systemd/even-day-reboot.service|/etc/systemd/system/even-day-reboot.service|0644|root:root|unit|relay",
    "deploy/host/systemd/even-day-reboot-relay-guard.conf|/etc/systemd/system/even-day-reboot.service.d/10-vpnrelay-guard.conf|0644|root:root|unit|relay",
    "deploy/host/systemd/even-day-reboot.timer|/etc/systemd/system/even-day-reboot.timer|0644|root:root|unit|relay",
    "deploy/host/systemd/even-day-reboot-relay-offset.conf|/etc/systemd/system/even-day-reboot.timer.d/10-vpnrelay-offset.conf|0644|root:root|unit|relay|render=reboot-offset;restart=even-day-reboot.timer",
    "deploy/host/cloud/cloud-init.disabled|/etc/cloud/cloud-init.disabled|0644|root:root|plain|relay",
    "-|/etc/ssh/sshd_config.d/50-cloud-init.conf|-|-|absent|relay",
    "-|/etc/sudoers.d/90-cloud-init-users|-|-|absent|relay",
    "-|/etc/apt/sources.list.d/ookla_speedtest-cli.list|-|-|absent|relay",
    "-|/etc/systemd/system/ModemManager.service|-|-|masked|relay",
    "-|/etc/systemd/system/udisks2.service|-|-|masked|relay",
    "-|/etc/systemd/system/snapd.socket|-|-|masked|relay",
    "-|/etc/systemd/system/snapd.service|-|-|masked|relay",
    "-|/etc/systemd/system/snapd.seeded.service|-|-|masked|relay",
    "-|/etc/systemd/system/multipathd.socket|-|-|masked|relay",
    "-|/etc/systemd/system/multipathd.service|-|-|masked|relay",
]
# main's entries: the 57 of before the relay got its parity (unchanged by it), the daily
# OS packages check (vpn-pkg-check.service / .timer, docs/packages.md), the guard of the security
# updates (vpn-pkg-security.service / .timer) and the scheduled
# reboot's guard while an upgrade runs (even-day-reboot.service.d/10-vpn-bot-guard.conf), the
# rescue bot (vpn-bot-rescue.service, docs/rescue-bot.md), the events of the decoy site
# (vpn-bot-site-events.service / .timer, docs/site.md), the closed networks of danted.conf
# (docs/proxy.md).
# A deliberate change of main's manifest updates this pin in the same PR.
MAIN_MANIFEST_COUNT = 66
MAIN_MANIFEST_SHA256 = "b3f4745fd9a951b57051e40fba5364e75db69c97b3ee3e00b7ecc2d0327cd175"
# What a relay must NOT get of main's: it terminates no client TCP and has no UFW/WARP.
MAIN_ONLY = {
    "/etc/sysctl.d/99-network-buffers.conf",  # socket buffers, tcp_rmem/wmem, somaxconn
    "/etc/sysctl.d/99-bbr.conf",  # BBR (the relay's fq comes from 99-relay-forwarding.conf)
    "/etc/sysctl.d/90-no-mptcp.conf",
    "/etc/sysctl.d/99-vpn-forwarding.conf",  # the relay's ip_forward is vpn-relay-apply's
    "/etc/systemd/journald.conf",  # the package default is restored on main only
}


def _manifest(role: str) -> list[str]:
    text = DEPLOY_SH.read_text(encoding="utf-8")
    body = text[text.index("MANAGED_HOST_FILES=(") :].split("\n)\n", 1)[0].splitlines()[1:]
    lines = [ln.strip().strip('"') for ln in body if ln.strip().startswith('"')]
    return [ln for ln in lines if ln.split("|")[5] == role]


def test_the_relay_manifest_is_exactly_the_expected_set() -> None:
    assert _manifest("relay") == RELAY_MANIFEST
    assert not MAIN_ONLY & {e.split("|")[1] for e in _manifest("relay")}


def test_the_main_manifest_did_not_change() -> None:
    main = _manifest("main")
    assert len(main) == MAIN_MANIFEST_COUNT
    digest = hashlib.sha256(("\n".join(main) + "\n").encode()).hexdigest()
    assert digest == MAIN_MANIFEST_SHA256, "main's MANAGED_HOST_FILES changed — the relay parity must not touch it"
    # The files a relay now shares are the same repo files main installs.
    shared = {e.split("|")[0] for e in main} & {e.split("|")[0] for e in RELAY_MANIFEST}
    assert {"deploy/host/journald/10-vpn-bot.conf", "deploy/host/sysctl/99-swap-tuning.conf"} <= shared


@pytest.mark.parametrize("role", ["main", "relay"])
def test_the_deploy_renders_each_roles_manifest(tmp_path: Path, role: str) -> None:
    """deploy.sh's own scan of the real registry for NODE_ROLE=<role> — read-only."""
    lab = Lab(tmp_path)
    entries = _manifest("main") + _manifest("relay")
    body = ("MANAGED_HOST_FILES=(\n" + "\n".join(f'  "{e}"' for e in entries)
            + "\n)\nscan_managed_host_files \"$APP_DIR\" | cut -d'|' -f1\n")
    proc = lab.run(body, NODE_ROLE=role, MTPROTO_ON="no")
    assert proc.returncode == 0, proc.stdout
    scanned = proc.stdout.split("--STDERR--")[0].split()
    assert scanned == [e.split("|")[1] for e in (RELAY_MANIFEST if role == "relay" else _manifest("main"))]


def _settings(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.lstrip().startswith("#"):
            key, _, value = line.partition("=")
            out[key.strip()] = value.strip()
    return out


def test_the_forwarding_file_takes_only_the_forwarding_path_of_mains() -> None:
    relay = _settings(FORWARDING)
    assert relay == {"net.core.netdev_max_backlog": "5000", "net.core.default_qdisc": "fq"}
    main = {**_settings(ROOT / "deploy/host/sysctl/99-network-buffers.conf"),
            **_settings(ROOT / "deploy/host/sysctl/99-bbr.conf")}
    assert all(main[k] == v for k, v in relay.items()), "the same values as main's"
    for key in ("net.ipv4.tcp_rmem", "net.ipv4.tcp_wmem", "net.core.somaxconn", "net.core.rmem_max",
                "net.core.wmem_max", "net.ipv4.tcp_congestion_control", "net.mptcp.enabled"):
        assert key not in relay


def test_invariants_pin_the_relays_values() -> None:
    pinned = {tuple(ln.split("|")[1:4]) for ln in INVARIANTS.read_text(encoding="utf-8").splitlines()
              if ln.startswith("relay|")}
    for rel in ("deploy/host/sysctl/99-swap-tuning.conf", "deploy/host/sysctl/99-relay-forwarding.conf"):
        for key, value in _settings(ROOT / rel).items():
            assert ("sysctl", key, value) in pinned, (rel, key)
    journald = (ROOT / "deploy/host/journald/10-vpn-bot.conf").read_text(encoding="utf-8")
    cap = re.search(r"^SystemMaxUse=(\S+)$", journald, re.M)
    assert cap and ("systemd-conf:journald", "Journal.SystemMaxUse", cap.group(1)) in pinned


def test_a_relay_deploy_installs_and_applies_them(tmp_path: Path) -> None:
    lab = Lab(tmp_path)
    files = {
        "etc/systemd/journald.conf.d/10-vpn-bot.conf": ("journald", "deploy/host/journald/10-vpn-bot.conf"),
        "etc/sysctl.d/99-swap-tuning.conf": ("sysctl", "deploy/host/sysctl/99-swap-tuning.conf"),
        "etc/sysctl.d/99-relay-forwarding.conf": ("sysctl", "deploy/host/sysctl/99-relay-forwarding.conf"),
    }
    dsts = {rel: lab.add(cls, rel, (ROOT / src).read_text(encoding="utf-8"), role="relay", src=src)
            for rel, (cls, src) in files.items()}
    # main's buffers stay off the relay.
    main = lab.add("sysctl", "etc/sysctl.d/99-network-buffers.conf",
                   (ROOT / "deploy/host/sysctl/99-network-buffers.conf").read_text(encoding="utf-8"),
                   src="deploy/host/sysctl/99-network-buffers.conf")
    # The keys exist on a real relay's /proc/sys (the validator refuses an unknown key).
    for key in ("vm/swappiness", "vm/vfs_cache_pressure", "net/core/netdev_max_backlog", "net/core/default_qdisc"):
        (lab.proc / key).parent.mkdir(parents=True, exist_ok=True)
        (lab.proc / key).write_text("0\n", encoding="utf-8")
    lab.ssh_up("22")
    proc = lab.run(BOTH, NODE_ROLE="relay")
    out = proc.stdout
    assert proc.returncode == 0 and "PHASE2-OK" in out, out
    for rel, (_cls, src) in files.items():
        assert dsts[rel].read_text(encoding="utf-8") == (ROOT / src).read_text(encoding="utf-8")
    assert not main.exists()
    assert f"sysctl -e -p {dsts['etc/sysctl.d/99-relay-forwarding.conf']}: applied" in out
    assert f"sysctl -e -p {dsts['etc/sysctl.d/99-swap-tuning.conf']}: applied" in out
    assert "systemctl restart systemd-journald" in lab.mutating_systemctl()
