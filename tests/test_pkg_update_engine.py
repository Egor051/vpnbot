"""scripts/vpn-pkg-update — THE OS packages engine of main and the relays (docs/packages.md).

Pinned by loading it as a module (the parsers) and by running the shipped CLI against
tests/pkg_fakes.py's apt world (VPN_PKG_UPDATE_SELFTEST: a fake root, stubs first on PATH):

* `apt-get update`: a broken source (packagecloud's 403, a GPG error, no Release file) is a
  line of its own and never fails the check; no source reached at all is told.
* The simulated upgrade: security = the candidate is published in a security archive (Ubuntu
  -security, Debian-Security); kernel = linux-image / -modules / -headers and the metas;
  held and kept-back packages; the counts and a stable digest.
* The pre-checks: the dpkg lock (held by another process), dpkg --audit, free space on / and
  /boot (a kernel in the set) — a red one refuses `run` and `start`.
* `run`: security only installs the security packages installed now, held ones left out;
  all = `upgrade --with-new-pkgs`; what a scope leaves out is pinned (the labels and the
  sets: tests/test_pkg_risk.py); noninteractive, --force-confold (the kept conffiles
  listed), needrestart's services restarted but never dbus / systemd-* (the bot last), the
  facts after: reboot-required and why, the new kernel and amneziawg's dkms state for it
  (not installed: the reboot is BLOCKED), failed units, is-system-running; apt failing → failed.
* unattended-upgrades: enabled or not, what its last runs installed.
* A run that breaks says where: an exception, SIGTERM and a dead process are told apart from a
  systemd that does not answer; the packages set up so far are in run.json; `--repair` starts
  with `dpkg --configure -a`; after every run the check is made again.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

import pkg_fakes as fk

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "scripts" / "vpn-pkg-update"

pytestmark = pytest.mark.timeout(60)


def _load() -> ModuleType:
    loader = SourceFileLoader("vpn_pkg_update_t", str(ENGINE))
    spec = spec_from_loader("vpn_pkg_update_t", loader)
    assert spec is not None
    module = module_from_spec(spec)
    loader.exec_module(module)
    return module


eng = _load()


# ── the parsers (pure) ────────────────────────────────────────────────────────
def test_a_broken_source_is_its_own_line_and_the_rest_counts() -> None:
    broken, reached = eng.parse_update(fk.UPDATE_BROKEN)
    assert reached == 2
    assert broken == [{"source": "https://packagecloud.io/ookla/speedtest-cli/ubuntu jammy",
                       "reason": "403  Forbidden [IP: 198.51.100.7 443]"}]


def test_a_gpg_error_and_a_source_without_a_release_file() -> None:
    broken, reached = eng.parse_update(fk.UPDATE_GPG)
    assert reached == 2
    assert [b["source"] for b in broken] == ["https://download.example.org/apt stable"]
    assert "NO_PUBKEY" in broken[0]["reason"]
    unsigned, _ = eng.parse_update(
        "Hit:1 http://a jammy InRelease\nE: The repository 'http://ppa.example jammy Release' does not have a Release file.\n")
    assert unsigned == [{"source": "http://ppa.example jammy", "reason": "does not have a Release file"}]


def test_no_source_reached() -> None:
    broken, reached = eng.parse_update(fk.UPDATE_NOTHING)
    assert reached == 0
    assert broken[0]["source"] == "http://archive.ubuntu.com/ubuntu jammy"


def test_the_simulation_is_classified() -> None:
    packages = {p["name"]: p for p in eng.parse_simulation(fk.SIMULATION)}
    assert set(packages) == {"libc6", "libc-bin", "openssl", "curl", "linux-image-5.15.0-131-generic", "linux-image-generic"}
    assert packages["openssl"] == {"name": "openssl", "from": "3.0.2-0ubuntu1.15", "to": "3.0.2-0ubuntu1.18",
                                   "security": True, "kernel": False, "archive": "Ubuntu:22.04/jammy-security"}
    assert packages["curl"]["security"] is False and packages["curl"]["kernel"] is False
    assert packages["linux-image-5.15.0-131-generic"]["from"] == ""
    assert packages["linux-image-generic"]["kernel"] is True
    assert eng.parse_kept_back(fk.SIMULATION) == ["linux-generic-hwe-22.04"]
    debian = eng.parse_simulation("Inst libssl3 [3.0.11-1~deb12u1] (3.0.13-1~deb12u1 Debian-Security:12/stable-security [amd64])\n")
    assert debian[0]["security"] is True


@pytest.mark.parametrize(("archive", "security"), [
    pytest.param("Ubuntu:22.04/jammy-security", True, id="ubuntu"),
    pytest.param("UbuntuESM:22.04/jammy-infra-security", True, id="esm_infra"),
    pytest.param("UbuntuESMApps:22.04/jammy-apps-security", True, id="esm_apps"),
    pytest.param("Debian-Security:12/stable-security", True, id="debian"),
    pytest.param("Debian-Security:10/oldoldstable", True, id="debian_before_11"),
    pytest.param("Ubuntu:22.04/jammy-updates", False, id="ubuntu_updates"),
    pytest.param("Debian:12.5/stable", False, id="debian_stable"),
    pytest.param("Acme Security Tools:1/stable", False, id="a_label_with_security_in_it"),
    pytest.param("Acme:1/jammy-security", False, id="a_foreign_suite_named_security"),
    pytest.param("LP-PPA-acme-security:22.04/jammy", False, id="a_ppa"),
    pytest.param("Debian-Security-Mirror:12/stable-security", False, id="a_label_that_begins_alike"),
])
def test_only_the_distributions_own_security_archives_are_security(archive: str, security: bool) -> None:
    """«Auto security» installs these without asking: a third-party source must not get in by
    a word in its name."""
    parsed = eng.parse_simulation(f"Inst tool [1.0] (1.1 {archive} [amd64])\n")
    assert parsed[0]["security"] is security


def test_counts_digest_and_the_scopes() -> None:
    packages = eng.parse_simulation(fk.SIMULATION)
    assert eng.counts(packages) == {"security": 3, "kernel": 2, "other": 1, "kernel_security": 2}
    assert eng.digest(packages) == eng.digest(list(reversed(packages)))
    assert len(eng.digest(packages)) == 16
    # security: only what is installed now (a new kernel package comes as a dependency); held left out.
    assert eng.selected(packages, "security", ["libc-bin"]) == ["libc6", "openssl", "linux-image-generic"]
    assert eng.selected(packages, "all", ["curl"]) == [p["name"] for p in packages if p["name"] != "curl"]


@pytest.mark.parametrize("name", ["linux-image-5.15.0-131-generic", "linux-modules-6.8.0-1-generic", "linux-headers-generic",
                                  "linux-generic", "linux-generic-hwe-22.04", "linux-virtual", "linux-kvm", "linux-image-amd64"])
def test_kernel_packages(name: str) -> None:
    assert eng.is_kernel(name)


@pytest.mark.parametrize("name", ["linux-libc-dev", "linux-firmware", "linux-base", "libc6"])
def test_not_kernel_packages(name: str) -> None:
    assert not eng.is_kernel(name)


def test_unattended_upgrades_runs_from_its_log() -> None:
    runs, last = eng.uu_runs(fk.UU_LOG)
    assert last == "2026-12-18 06:31:12"
    assert runs == [{"at": "2026-12-17 06:12:01", "packages": []},
                    {"at": "2026-12-18 06:31:12", "packages": ["libssl3", "openssl"]}]


def test_reboot_reasons() -> None:
    assert eng.reboot_reasons(["linux-image-5.15.0-131-generic", "libc6", "systemd"]) == ["kernel", "glibc", "systemd"]
    assert eng.reboot_reasons(["dbus"]) == ["dbus"]
    assert eng.reboot_reasons(["libssl3"]) == ["other"]
    assert eng.reboot_reasons([]) == []


def test_the_bots_copy_of_the_reboot_reasons_is_the_engines() -> None:
    from services.packages import reboot_reasons

    for pkgs in (["linux-image-5.15.0-131-generic", "libc6", "systemd"], ["dbus"], ["libssl3"], [], ["libc-bin", "udev"]):
        assert list(reboot_reasons(pkgs)) == eng.reboot_reasons(pkgs)


def test_dkms_states() -> None:
    assert eng.dkms_states(fk.DKMS_BOTH) == {"5.15.0-130-generic": "installed", "5.15.0-131-generic": "installed"}
    assert eng.dkms_states("amneziawg, 1.0, 6.8.0-1-generic, x86_64: built\n") == {"6.8.0-1-generic": "built"}


# ── the CLI on a fake host ────────────────────────────────────────────────────
class PkgHost:
    def __init__(self, tmp: Path) -> None:
        self.root = tmp / "root"
        self.bin = tmp / "bin"
        self.sd = tmp
        self.calls = tmp / "calls.log"
        self.root.mkdir()
        self.bin.mkdir()
        self.calls.write_text("", encoding="utf-8")
        fk.install(self.stub)
        fk.world(self.sd, self.root)
        self.free = "4096:900"

    def stub(self, name: str, body: str) -> None:
        path = self.bin / name
        path.write_text('#!/bin/bash\nprintf "%s\\n" "$(basename "$0") $*" >> "$CALLS"\n' + body, encoding="utf-8")
        path.chmod(0o755)

    def put(self, name: str, text: str) -> None:
        (self.sd / name).write_text(text, encoding="utf-8")

    def environ(self) -> dict[str, str]:
        return {
            "PATH": f"{self.bin}:/usr/bin:/bin",
            "VPN_PKG_UPDATE_SELFTEST": "1",
            "VPN_PKG_UPDATE_ROOT": str(self.root),
            "VPN_PKG_UPDATE_SELFTEST_FREE_MB": self.free,
            "SD": str(self.sd),
            "CALLS": str(self.calls),
            "ROOTFS": str(self.root),
        }

    def run(self, *args: str, **extra: str) -> tuple[int, dict[str, Any]]:
        done = subprocess.run([sys.executable, "-I", str(ENGINE), *args], capture_output=True, text=True,
                              env={**self.environ(), **extra}, timeout=50, check=False)
        try:
            payload = json.loads(done.stdout) if done.stdout.strip() else {}
        except ValueError:
            payload = {"raw": done.stdout, "stderr": done.stderr}
        return done.returncode, payload

    def called(self, name: str) -> list[str]:
        return [ln for ln in self.calls.read_text(encoding="utf-8").splitlines() if ln.split(" ", 1)[0] == name]

    def file(self, path: str) -> Path:
        return self.root / path.lstrip("/")

    def pinned(self) -> set[str]:
        """The packages the real apt call was told to leave as they are."""
        argv = (self.sd / "apt-run-argv").read_text(encoding="utf-8")
        path = Path(argv.split("Dir::Etc::Preferences=", 1)[1].split()[0])
        assert "Pin-Priority: -1" in path.read_text(encoding="utf-8")
        return {n for line in path.read_text(encoding="utf-8").splitlines() if line.startswith("Package: ") for n in line.split()[1:]}

    def json(self, path: str) -> dict[str, Any]:
        return json.loads(self.file(path).read_text(encoding="utf-8"))

    def inside(self, monkeypatch: pytest.MonkeyPatch) -> Any:
        """The engine's Host over this fake one, in the test's own process: the stubs only."""
        for key, value in self.environ().items():
            monkeypatch.setenv(key, value)
        return eng.Host(root=str(self.root), resolve=lambda name: str(self.bin / name) if (self.bin / name).exists() else None)


@pytest.fixture
def host(tmp_path: Path) -> PkgHost:
    return PkgHost(tmp_path)


def items_of(data: dict[str, Any]) -> dict[str, str]:
    return {i["key"]: i["level"] for i in data["preflight"]}


def test_check_refresh_reports_and_keeps_the_broken_source_apart(host: PkgHost) -> None:
    host.put("apt-update", fk.UPDATE_BROKEN)
    host.put("apt-update-rc", "100")
    rc, data = host.run("check", "--refresh", "--out", "/var/lib/vpn-pkg-update/check.json")
    assert rc == 0, data
    assert data["ok"] is True and data["update"]["ok"] is True
    assert data["sources_broken"][0]["source"].startswith("https://packagecloud.io/ookla/speedtest-cli")
    assert data["counts"] == {"security": 3, "kernel": 2, "other": 1, "kernel_security": 2}
    assert data["kept_back"] == ["linux-generic-hwe-22.04"]
    assert items_of(data) == {"dpkg_lock": "green", "dpkg_audit": "green", "disk": "green", "disk:boot": "green"}
    kept = host.file("/var/lib/vpn-pkg-update/check.json")
    assert json.loads(kept.read_text(encoding="utf-8"))["digest"] == data["digest"]
    assert oct(kept.stat().st_mode & 0o777) == "0o644"
    # The simulation never takes the lock (a running unattended-upgrades does not fail the check).
    assert any("Debug::NoLocking=1" in c for c in host.called("apt-get"))


def test_check_without_refresh_runs_no_apt_get_update(host: PkgHost) -> None:
    rc, data = host.run("check")
    assert rc == 0 and data["refreshed"] is False
    assert not any(" update" in c for c in host.called("apt-get"))


def test_a_failed_simulation_fails_the_check(host: PkgHost) -> None:
    host.put("apt-sim", "E: Could not open lock file\n")
    host.put("apt-sim-rc", "100")
    rc, data = host.run("check")
    assert rc == 1
    assert data["ok"] is False and "apt-get -s upgrade failed" in data["error"]


def test_no_source_reached_is_told(host: PkgHost) -> None:
    host.put("apt-update", fk.UPDATE_NOTHING)
    host.put("apt-update-rc", "100")
    _, data = host.run("check", "--refresh")
    assert data["update"]["ok"] is False and data["update"]["reached"] == 0


def test_the_dpkg_lock_held_by_another_process_is_red(host: PkgHost) -> None:
    with fk.dpkg_locked(host.root):
        _, data = host.run("check")
        rc, refused = host.run("start", "--scope", "security")
    assert items_of(data)["dpkg_lock"] == "red"
    assert rc == 3 and refused["refused"] == "dpkg_lock"
    assert not host.called("systemd-run")


def test_the_lock_names_the_package_manager_that_holds_it(host: PkgHost) -> None:
    proc = host.root / "proc" / "4242"
    proc.mkdir(parents=True)
    (proc / "comm").write_text("unattended-upgr\n", encoding="utf-8")
    with fk.dpkg_locked(host.root):
        _, data = host.run("check")
    text = next(i["text"] for i in data["preflight"] if i["key"] == "dpkg_lock")
    assert "unattended-upgr" in text


def test_dpkg_audit_and_low_disk_refuse(host: PkgHost) -> None:
    host.put("dpkg-audit", "The following packages are only half configured:\n openssl\n")
    rc, refused = host.run("start", "--scope", "all")
    assert rc == 3 and refused["refused"] == "dpkg_audit"
    (host.sd / "dpkg-audit").unlink()
    host.free = "200:900"
    rc, refused = host.run("start", "--scope", "all")
    assert rc == 3 and refused["refused"] == "disk"
    assert "200 MiB free on /" in refused["message"]


def test_start_runs_the_upgrade_in_its_own_unit(host: PkgHost) -> None:
    rc, started = host.run("start", "--scope", "security")
    assert rc == 0 and started["scope"] == "security" and isinstance(started["started_at"], int)
    call = host.called("systemd-run")[0]
    assert "--unit=vpn-pkg-update" in call and "OOMPolicy=continue" in call
    assert call.endswith(f"run --scope security --started {started['started_at']}")
    _, status = host.run("status")
    assert status["run"]["state"] == "starting" and status["unit"] == "inactive"


def test_start_refuses_while_an_upgrade_runs(host: PkgHost) -> None:
    host.put("pkg-unit", "active\n")
    rc, refused = host.run("start", "--scope", "all")
    assert rc == 3 and refused["refused"] == "running"


def test_start_refuses_a_bad_scope(host: PkgHost) -> None:
    rc, refused = host.run("start", "--scope", "everything")
    assert rc == 2 and refused["refused"] == "scope"


def test_run_security_installs_only_the_security_packages(host: PkgHost) -> None:
    host.put("held", "libc-bin\n")
    host.put("apt-ties", "linux-image-generic linux-image-5.15.0-131-generic\n")
    host.put("needrestart", fk.NEEDRESTART)
    host.put("apt-run-touch", "/etc/ssl/openssl.cnf.dpkg-dist\n/var/run/reboot-required\n")
    (host.root / "var/run/reboot-required.pkgs").write_text("linux-image-5.15.0-131-generic\nlibc6\n", encoding="utf-8")
    (host.root / "boot/vmlinuz-5.15.0-131-generic").write_text("", encoding="utf-8")
    rc, run = host.run("run", "--scope", "security", "--started", "1700000000")
    assert rc == 0, run
    assert run["state"] == "ok" and run["started_at"] == 1700000000
    argv = (host.sd / "apt-run-argv").read_text(encoding="utf-8").split()
    assert argv[-2:] == ["--with-new-pkgs", "upgrade"] and host.pinned() == {"curl", "libc-bin"}, "everything else stays as it is"
    assert run["pulled"] == ["linux-image-5.15.0-131-generic"] and run["planned"] == 4 and run["left"] == []
    assert "Dpkg::Options::=--force-confold" in argv and "Dpkg::Options::=--force-confdef" in argv
    # noninteractive, needrestart's hook suspended, ucf keeps the old file
    assert (host.sd / "apt-run-env").read_text(encoding="utf-8").strip() == "noninteractive|1|1"
    assert run["held"] == ["libc-bin"]
    assert run["installed"][:2] == ["libc6:amd64 2.35-0ubuntu3.7", "libc-bin 2.35-0ubuntu3.7"]
    assert run["conffiles"] == ["/etc/ssl/openssl.cnf", "/etc/ssl/openssl.cnf.dpkg-dist"]
    assert run["restarts"]["restarted"] == ["xray.service", "vpn-bot.service"]
    assert run["restarts"]["skipped"] == ["dbus.service", "systemd-logind.service"]
    assert run["reboot"] == {"required": True, "packages": ["libc6", "linux-image-5.15.0-131-generic"],
                             "reasons": ["kernel", "glibc"]}
    assert run["kernel"]["new"] is True and run["kernel"]["awg_used"] is False
    assert run["system_state"] == "running"
    assert host.file("/var/lib/vpn-pkg-update/run.log").read_text(encoding="utf-8").count("Setting up") == 5


def test_run_all_upgrades_with_new_packages(host: PkgHost) -> None:
    rc, run = host.run("run", "--scope", "all")
    assert rc == 0, run
    argv = (host.sd / "apt-run-argv").read_text(encoding="utf-8").split()
    assert argv[-2:] == ["--with-new-pkgs", "upgrade"]
    assert run["restarts"]["missing"] == []


def test_run_with_nothing_in_the_scope_is_a_noop(host: PkgHost) -> None:
    host.put("apt-sim", fk.SIMULATION_OTHER_ONLY)
    rc, run = host.run("run", "--scope", "security")
    assert rc == 0 and run["state"] == "noop"
    assert not (host.sd / "apt-run-argv").exists()


def test_apt_failing_fails_the_run(host: PkgHost) -> None:
    host.put("apt-run", "E: Sub-process /usr/bin/dpkg returned an error code (1)\n")
    host.put("apt-run-rc", "100")
    rc, run = host.run("run", "--scope", "all")
    assert rc == 1
    assert run["state"] == "failed" and run["reason"] == "apt_failed"
    assert "dpkg returned an error code" in run["message"]


def test_a_failed_restart_and_a_unit_that_fails_are_reported(host: PkgHost) -> None:
    host.put("needrestart", "NEEDRESTART-SVC: xray.service\n")
    host.put("restart-fail", "xray.service\n")
    host.put("failed", "hysteria-server.service loaded failed failed Hysteria\n")
    host.put("system-state", "degraded\n")
    rc, run = host.run("run", "--scope", "all")
    assert rc == 0
    assert run["restarts"]["failed"] == ["xray.service"]
    assert run["failed_units"] == ["hysteria-server.service"]
    assert run["system_state"] == "degraded"


def test_needrestart_missing_is_said(host: PkgHost) -> None:
    (host.bin / "needrestart").unlink()
    _, run = host.run("run", "--scope", "all")
    assert run["restarts"]["missing"] == ["needrestart"]


def test_a_new_kernel_without_the_amneziawg_module_blocks_the_reboot(host: PkgHost) -> None:
    (host.root / "etc/amnezia/amneziawg").mkdir(parents=True)
    (host.root / "etc/amnezia/amneziawg/awg0.conf").write_text("[Interface]\n", encoding="utf-8")
    (host.root / "boot/vmlinuz-5.15.0-131-generic").write_text("", encoding="utf-8")
    host.put("dkms", fk.DKMS_OLD_ONLY)
    _, data = host.run("check")
    kernel = data["kernel"]
    assert kernel == {"running": "5.15.0-130-generic", "newest": "5.15.0-131-generic", "new": True, "awg_used": True,
                      "dkms": "none", "reboot_blocked": True, "why": kernel["why"],
                      "why_msg": "amneziawg_not_installed_dkms_after_reboot", "why_args": kernel["why_args"]}
    assert kernel["why_args"]["newest"] == "5.15.0-131-generic"
    assert "for 5.15.0-131-generic" in kernel["why"] and "«🔧 Build the AmneziaWG module»" in kernel["why"]
    host.put("dkms", fk.DKMS_BOTH)
    _, data = host.run("check")
    assert data["kernel"]["dkms"] == "installed" and data["kernel"]["reboot_blocked"] is False


def test_dkms_missing_where_amneziawg_is_used_blocks_too(host: PkgHost) -> None:
    (host.root / "sys/module/amneziawg").mkdir(parents=True)
    (host.root / "boot/vmlinuz-5.15.0-131-generic").write_text("", encoding="utf-8")
    host.put("no-dkms", "")
    _, data = host.run("check")
    assert data["kernel"]["dkms"] == "missing" and data["kernel"]["reboot_blocked"] is True


def test_unattended_upgrades_on_and_its_runs(host: PkgHost) -> None:
    (host.root / "usr/bin").mkdir(parents=True)
    (host.root / "usr/bin/unattended-upgrade").write_text("", encoding="utf-8")
    log = host.root / "var/log/unattended-upgrades"
    log.mkdir(parents=True)
    (log / "unattended-upgrades.log").write_text(fk.UU_LOG, encoding="utf-8")
    host.put("uu-config", "UU='1'\n")
    _, data = host.run("check")
    assert data["unattended"]["enabled"] is True and data["unattended"]["last_run"] == "2026-12-18 06:31:12"
    host.put("uu-config", "UU='0'\n")
    _, data = host.run("check")
    assert data["unattended"]["enabled"] is False and data["unattended"]["installed"] is True
    # The switch of all of apt's daily jobs (apt.systemd.daily): off, nothing runs unattended.
    host.put("uu-config", "UU='1'\nDAILY='0'\n")
    _, data = host.run("check")
    assert data["unattended"]["enabled"] is False
    host.put("uu-config", "UU='1'\nDAILY='1'\n")
    _, data = host.run("check")
    assert data["unattended"]["enabled"] is True


def test_last_without_a_check(host: PkgHost) -> None:
    rc, data = host.run("last")
    assert rc == 1 and data["ok"] is False


def test_out_must_be_absolute(host: PkgHost) -> None:
    rc, _ = host.run("check", "--out", "relative.json")
    assert rc == 2


def test_the_check_is_bounded(host: PkgHost) -> None:
    many = "".join(f"Inst pkg{i} [1] (2 Ubuntu:22.04/jammy-updates [amd64])\n" for i in range(eng.MAX_PACKAGES + 50))
    host.put("apt-sim", many)
    _, data = host.run("check")
    assert len(data["packages"]) == eng.MAX_PACKAGES


def test_progress_is_saved_while_the_run_goes(tmp_path: Path) -> None:
    """Progress.save throttles: every SAVE_EVERY seconds, and always on a step."""
    host = eng.Host(root=str(tmp_path))
    state: dict[str, Any] = {"state": "running"}
    progress = eng.Progress(host, state, None)
    progress.step("upgrade", "go")
    first = json.loads((tmp_path / "var/lib/vpn-pkg-update/run.json").read_text(encoding="utf-8"))
    assert first["step"] == "upgrade" and first["tail"] == ["go"]
    progress.note("Setting up x (1) ...")
    progress.save()  # within SAVE_EVERY: not written
    again = json.loads((tmp_path / "var/lib/vpn-pkg-update/run.json").read_text(encoding="utf-8"))
    assert again["tail"] == ["go"]
    progress.close()


def test_the_run_log_is_bounded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(eng, "LOG_MAX", 100)
    progress = eng.Progress(eng.Host(root=str(tmp_path)), {}, None)
    for i in range(50):
        progress.note(f"line {i:04d} with some text")
    progress.close()
    text = (tmp_path / "var/lib/vpn-pkg-update/run.log").read_text(encoding="utf-8")
    assert len(text) < 300 and "not kept" in text
    assert len(progress.tail) == eng.TAIL_LINES


def test_root_is_required_outside_the_seam() -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("VPN_PKG_UPDATE")}
    if os.geteuid() == 0:
        pytest.skip("root: the guard does not apply")
    done = subprocess.run([sys.executable, "-I", str(ENGINE), "check"], capture_output=True, text=True, env=env,
                          timeout=30, check=False)
    assert done.returncode == 3 and "run as root" in done.stderr


# ── secrets (docs/packages.md: a source's credentials in its URL) ────────────
SECRET = "s3cr3t-T0ken-value"
UPDATE_WITH_CREDENTIALS = f"""Hit:1 http://archive.ubuntu.com/ubuntu jammy InRelease
Err:2 https://deploy:{SECRET}@apt.example.com/repo stable InRelease
  401  Unauthorized [IP: 198.51.100.9 443]
E: Failed to fetch https://deploy:{SECRET}@apt.example.com/repo/dists/stable/InRelease  401  Unauthorized
"""


def test_a_sources_credentials_never_reach_the_check() -> None:
    broken, _ = eng.parse_update(UPDATE_WITH_CREDENTIALS)
    assert broken == [{"source": "https://***@apt.example.com/repo stable", "reason": "401  Unauthorized [IP: 198.51.100.9 443]"}]
    assert SECRET not in eng.tail(UPDATE_WITH_CREDENTIALS)
    assert eng.scrub("Authorization: Bearer abcdefghijklmnopqrstuvwxyz") == "Authorization: Bearer ***"


def test_a_sources_credentials_never_reach_the_files(host: PkgHost) -> None:
    host.put("apt-update", UPDATE_WITH_CREDENTIALS)
    host.put("apt-update-rc", "100")
    host.put("apt-run", f"Get:1 https://deploy:{SECRET}@apt.example.com/repo stable/main amd64 x 1 [10 kB]\n"
                        f"E: Failed to fetch https://deploy:{SECRET}@apt.example.com/repo/x.deb  401\n")
    host.put("apt-run-rc", "100")
    host.run("check", "--refresh", "--out", "/var/lib/vpn-pkg-update/check.json")
    _, run = host.run("run", "--scope", "all")
    assert run["state"] == "failed"
    for name in ("check.json", "run.json", "run.log"):
        assert SECRET not in host.file(f"/var/lib/vpn-pkg-update/{name}").read_text(encoding="utf-8"), name


# ── a command's output is read in chunks, never held whole ─────────────────────


def _peak_of(call: Any) -> tuple[Any, int]:
    import tracemalloc

    tracemalloc.start()
    try:
        result = call()
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    return result, peak


def test_a_commands_output_is_bounded_while_it_is_read() -> None:
    """32 MiB on stdout: the last OUT_MAX bytes come back, and the reader never held much more."""
    script = "import sys; out = sys.stdout.buffer; [out.write(b'x' * 1023 + b'\\n') for _ in range(32 * 1024)]; out.write(b'END')"
    host = eng.Host()
    (rc, out), peak = _peak_of(lambda: host.run([sys.executable, "-c", script], timeout=60))
    assert rc == 0
    assert out.endswith("END") and len(out) <= eng.OUT_MAX
    assert peak < 3 * eng.OUT_MAX, f"peak {peak >> 20} MiB while reading 32 MiB of output"


def test_a_command_past_its_timeout_is_killed_and_reported() -> None:
    host = eng.Host()
    rc, out = host.run([sys.executable, "-c", "import time; print('started', flush=True); time.sleep(30)"], timeout=1)
    assert rc == 124 and "timed out after 1s" in out


def test_a_streamed_line_without_an_end_is_cut_not_held() -> None:
    script = "import sys; sys.stdout.write('a' * (8 << 20)); sys.stdout.write('\\nnext\\n')"
    lines: list[str] = []
    host = eng.Host()
    rc, peak = _peak_of(lambda: host.stream([sys.executable, "-c", script], env=None, on_line=lines.append))
    assert rc == 0
    assert lines == ["a" * 2000, "next"]
    assert peak < (2 << 20), f"peak {peak >> 20} MiB for one 8 MiB line"


# --------------------------------------------------------------------------- #
# reboot-guard: main's even-day-reboot.service skips its run while an upgrade runs
# (deploy/host/systemd/even-day-reboot-main-guard.conf, ExecCondition=)
# --------------------------------------------------------------------------- #
def _running(host: PkgHost, state: str, *, pid: int | None = 4242, age: int = 5) -> None:
    import time
    run = {"v": 1, "scope": "security", "state": state, "started_at": int(time.time()) - age, "step": "install"}
    if pid is not None:
        run["pid"] = pid
    path = host.file(eng.RUN_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(run), encoding="utf-8")


def _process(host: PkgHost, pid: int, *argv: str) -> None:
    proc = host.root / "proc" / str(pid)
    proc.mkdir(parents=True, exist_ok=True)
    (proc / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + b"\0")


def test_the_reboot_guard_is_quiet_when_nothing_runs(host: PkgHost) -> None:
    rc, data = host.run("reboot-guard")
    assert rc == 0 and data == {"busy": False, "reasons": []}
    _running(host, "ok", pid=None)
    assert host.run("reboot-guard")[0] == 0


def test_the_reboot_guard_waits_for_the_dpkg_lock(host: PkgHost) -> None:
    with fk.dpkg_locked(host.root):
        rc, data = host.run("reboot-guard")
    assert rc == 1 and data["busy"] is True and [r["key"] for r in data["reasons"]] == ["dpkg_lock"]


@pytest.mark.parametrize("argv", [
    pytest.param(("/usr/bin/python3", "/usr/local/sbin/vpn-bot-wizard-packages", "apply"), id="the_wizards_run"),
    pytest.param(("/usr/bin/python3", "/usr/local/sbin/vpn-pkg-update", "run", "--scope", "all"), id="the_units_run"),
])
def test_the_reboot_guard_waits_for_a_running_upgrade(host: PkgHost, argv: tuple[str, ...]) -> None:
    _running(host, "running")
    _process(host, 4242, *argv)
    rc, data = host.run("reboot-guard")
    assert rc == 1 and [r["key"] for r in data["reasons"]] == ["upgrade"]


def test_a_run_that_broke_off_holds_the_reboot(host: PkgHost) -> None:
    """A run killed in the middle of dpkg left who knows what: finished first, then rebooted."""
    _running(host, "running")  # its process is gone (a kill, the last reboot)
    rc, data = host.run("reboot-guard")
    assert rc == 1 and [r["key"] for r in data["reasons"]] == ["interrupted"] and "install" in data["reasons"][0]["text"]
    _process(host, 4242, "/usr/sbin/nginx")  # the pid now names somebody else
    assert host.run("reboot-guard")[0] == 1
    _running(host, "ok", pid=None)  # the next run ended well
    assert host.run("reboot-guard")[0] == 0


def test_the_reboot_waits_for_a_clean_dpkg(host: PkgHost) -> None:
    host.put("dpkg-audit", "The following packages are only half configured:\n openssl\n")
    rc, data = host.run("reboot-guard")
    assert rc == 1 and [r["key"] for r in data["reasons"]] == ["dpkg_audit"]


def test_a_skipped_reboot_is_kept_for_the_bot_only_when_systemd_asked(host: PkgHost) -> None:
    host.put("dpkg-audit", " openssl\n")
    assert host.run("reboot-guard")[0] == 1
    assert not host.file(eng.REBOOT_SKIP_FILE).exists(), "a person looked: nothing was skipped"
    assert host.run("reboot-guard", INVOCATION_ID="0" * 32)[0] == 1
    kept = host.json(eng.REBOOT_SKIP_FILE)
    assert [r["key"] for r in kept["reasons"]] == ["dpkg_audit"] and abs(kept["at"] - time.time()) < 60


@pytest.mark.parametrize(("dkms", "skips"), [
    pytest.param("amneziawg/1.0.20250706, 5.15.0-130-generic, x86_64: installed\n", True, id="not_built_for_the_new_kernel"),
    pytest.param("amneziawg/1.0.20250706, 5.15.0-130-generic, x86_64: installed\n"
                 "amneziawg/1.0.20250706, 5.15.0-131-generic, x86_64: built\n", True, id="built_not_installed"),
    pytest.param("amneziawg/1.0.20250706, 5.15.0-130-generic, x86_64: installed\n"
                 "amneziawg/1.0.20250706, 5.15.0-131-generic, x86_64: installed\n", False, id="installed"),
    pytest.param("", False, id="amneziawg_not_used"),
])
def test_the_reboot_guard_keeps_the_host_off_a_kernel_without_amneziawg(host: PkgHost, dkms: str, skips: bool) -> None:
    """The upgrade is over, its report says «reboot blocked»: the scheduled reboot must not
    boot that kernel either — asked now, not read from the report (dkms may have been run since)."""
    _running(host, "ok", pid=None)
    host.put("dkms", dkms)
    (host.root / "boot").mkdir(exist_ok=True)
    for kernel in ("5.15.0-130-generic", "5.15.0-131-generic"):
        (host.root / "boot" / f"vmlinuz-{kernel}").write_text("", encoding="utf-8")
    if not dkms:
        for path in (*eng.AWG_CONFS, eng.AWG_MODULE):
            target = host.file(path)
            shutil.rmtree(target) if target.is_dir() else target.unlink(missing_ok=True)
    rc, data = host.run("reboot-guard")
    assert rc == (1 if skips else 0), data
    assert [r["key"] for r in data["reasons"]] == (["kernel"] if skips else [])
    if skips:
        assert "for 5.15.0-131-generic" in data["reasons"][0]["text"] and "«🔧 Build the AmneziaWG module»" in data["reasons"][0]["text"]


def test_an_upgrade_being_started_holds_the_reboot_for_a_while(host: PkgHost) -> None:
    _running(host, "starting", pid=None)
    assert host.run("reboot-guard")[0] == 1
    _running(host, "starting", pid=None, age=3600)  # systemd-run never came back
    assert host.run("reboot-guard")[0] == 0


# --------------------------------------------------------------------------- #
# A simulation past MAX_PACKAGES: the stored list is cut, the selection is not
# --------------------------------------------------------------------------- #
def _long_simulation(others: int) -> str:
    lines = [f"Inst lib{i:04d} [1.0-1] (1.0-2 Ubuntu:22.04/jammy-updates [amd64])" for i in range(others)]
    lines.append("Inst openssl [3.0.2-0ubuntu1.15] (3.0.2-0ubuntu1.18 Ubuntu:22.04/jammy-security [amd64])")
    lines.append("Inst libssl3 [3.0.2-0ubuntu1.15] (3.0.2-0ubuntu1.18 Ubuntu:22.04/jammy-security [amd64])")
    return "\n".join(lines) + "\n"


def test_a_long_simulation_still_counts_and_selects_every_security_package(host: PkgHost) -> None:
    others = eng.MAX_PACKAGES + 50
    host.put("apt-sim", _long_simulation(others))
    _, data = host.run("check")
    assert len(data["packages"]) == eng.MAX_PACKAGES, "the kept list stays bounded"
    assert data["total"] == others + 2
    assert data["counts"]["security"] == 2 and data["counts"]["other"] == others
    assert data["selected"] == {"security": 2, "all": others + 2, "nored": others + 2, "green": others,
                                "security-nored": 2, "security-green": 0}
    assert data["risks"] == {"green": others, "yellow": 2, "red": 0} and data["packages"][0]["risk"] == "yellow"
    rc, run = host.run("run", "--scope", "security", "--started", "1700000000")
    assert rc == 0, run
    assert len(host.pinned()) == others and run["planned"] == 2


# --------------------------------------------------------------------------- #
# A run that breaks, and one that only looks broken
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("said", [
    pytest.param("Failed to connect to bus: Connection refused\n", id="no_bus"),
    pytest.param("unknown\n", id="unknown"),
    pytest.param("\n", id="empty"),
])
def test_a_systemd_that_does_not_answer_is_not_a_unit_that_ended(host: PkgHost, said: str) -> None:
    """systemd was in the upgraded set: for a while `is-active` had nothing to say."""
    host.put("pkg-unit", said)
    _running(host, "running")
    _, data = host.run("status")
    assert data["unit"] == "unknown" and data["alive"] is False and "end" not in data
    rc, refused = host.run("start", "--scope", "all")
    assert rc == 3 and refused["refused"] == "systemd" and host.called("systemd-run") == []


def test_a_living_process_is_an_upgrade_that_runs(host: PkgHost) -> None:
    _running(host, "running")
    _process(host, 4242, "/usr/bin/python3", "/usr/local/sbin/vpn-pkg-update", "run")
    _, data = host.run("status")
    assert data["unit"] == "inactive" and data["alive"] is True and "end" not in data
    rc, refused = host.run("start", "--scope", "all")
    assert rc == 3 and refused["refused"] == "running"


@pytest.mark.parametrize(("journal", "result"), [
    pytest.param("vpn-pkg-update.service: A process of this unit has been killed by the OOM killer.\n"
                 "vpn-pkg-update.service: Main process exited, code=killed, status=9/KILL\n"
                 "vpn-pkg-update.service: Failed with result 'oom-kill'.\n", "oom-kill", id="oom"),
    pytest.param("vpn-pkg-update.service: Main process exited, code=killed, status=9/KILL\n"
                 "vpn-pkg-update.service: Failed with result 'signal'.\n", "signal", id="killed"),
    pytest.param("Setting up libc6 (2.35) ...\n", "", id="nothing_said"),
])
def test_why_the_unit_ended(host: PkgHost, journal: str, result: str) -> None:
    host.put("journal", journal)
    _running(host, "running")
    _, data = host.run("status")
    assert data["end"]["result"] == result and bool(data["end"]["line"]) is bool(result)


def test_a_host_that_rebooted_says_so(host: PkgHost) -> None:
    _running(host, "running", age=600)
    host.file("/proc/stat").write_text(f"cpu 1 2 3\nbtime {int(time.time()) - 60}\n", encoding="utf-8")
    assert host.run("status")[1]["end"] == {"result": "reboot", "line": ""}


def test_an_exception_is_a_verdict_with_its_step(host: PkgHost, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_: Any) -> None:
        raise RuntimeError("no needrestart today")

    inside = host.inside(monkeypatch)
    monkeypatch.setattr(eng, "restart_services", broken)
    assert eng.run_upgrade(inside, "all") == 1
    run = host.json(eng.RUN_FILE)
    assert run["state"] == "failed" and run["reason"] == "crashed" and run["failed_step"] == "restart"
    assert "RuntimeError: no needrestart today" in run["message"] and len(run["installed"]) == 5
    assert host.json(eng.CHECK_FILE)["repair"] == {"audit": False, "conflict": False, "interrupted": "restart", "scope": "all"}
    assert host.run("reboot-guard")[1]["reasons"][0]["key"] == "interrupted"


def test_a_stopped_run_writes_its_verdict(host: PkgHost) -> None:
    host.stub("apt-get", fk.STUBS["apt-get"].replace('cat "$SD/apt-run" 2>/dev/null', 'echo "Setting up libc6 (1) ..."; exec sleep 5'))
    with subprocess.Popen([sys.executable, "-I", str(ENGINE), "run", "--scope", "all"], env=host.environ(),
                          stdout=subprocess.DEVNULL) as proc:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and not (host.sd / "apt-run-env").exists():
            time.sleep(0.05)
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=20) == 1
    run = host.json(eng.RUN_FILE)
    assert run["state"] == "failed" and run["reason"] == "stopped" and run["failed_step"] == "upgrade"


def test_the_installed_packages_are_saved_as_they_come(host: PkgHost, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[int] = []
    write = eng.write_json

    def watched(path: Path, data: dict[str, Any]) -> None:
        if path.name == "run.json" and data.get("state") == "running" and data.get("step") == "upgrade":
            seen.append(len(data["installed"]))
        write(path, data)

    inside = host.inside(monkeypatch)
    monkeypatch.setattr(eng, "write_json", watched)
    monkeypatch.setattr(eng, "SAVE_EVERY", 0.0)
    assert eng.run_upgrade(inside, "all") == 0
    assert seen[0] == 0 and seen[-1] == 5 and {1, 2, 3, 4} <= set(seen), "a killed run leaves what it had set up"


def _nothing_left_after_the_run(host: PkgHost, extra: str = "") -> None:
    host.stub("apt-get", fk.STUBS["apt-get"].replace(
        'cat "$SD/apt-run" 2>/dev/null', f'cat "$SD/apt-run" 2>/dev/null; echo "Reading package lists..." > "$SD/apt-sim"{extra}'))


def test_a_run_makes_the_check_again(host: PkgHost) -> None:
    """The screen showed the numbers of before the upgrade and no «reboot required»."""
    assert host.run("check", "--refresh", "--out", eng.CHECK_FILE)[1]["counts"]["security"] == 3
    _nothing_left_after_the_run(host)
    host.put("apt-run-touch", "/var/run/reboot-required\n")
    assert host.run("run", "--scope", "all")[0] == 0
    after = host.json(eng.CHECK_FILE)
    assert after["counts"] == {"security": 0, "kernel": 0, "other": 0, "kernel_security": 0}
    assert after["reboot"]["required"] is True and after["refreshed"] is True
    assert after["repair"] == {"audit": False, "conflict": False, "interrupted": "", "scope": "security"}


def test_a_failed_check_after_the_run_keeps_the_verdict(host: PkgHost) -> None:
    host.run("check", "--refresh", "--out", eng.CHECK_FILE)
    before = host.file(eng.CHECK_FILE).read_text(encoding="utf-8")
    _nothing_left_after_the_run(host, '; echo 100 > "$SD/apt-sim-rc"')
    rc, run = host.run("run", "--scope", "all")
    assert rc == 0 and run["state"] == "ok" and host.file(eng.CHECK_FILE).read_text(encoding="utf-8") == before


def _dpkg_that_can_be_repaired(host: PkgHost, *, helps: bool = True) -> None:
    host.put("dpkg-audit", " openssl\n")
    host.stub("dpkg", 'case "$*" in\n  *--configure*) echo "Setting up openssl (3.0.2) ..."; '
                      + ('rm -f "$SD/dpkg-audit" ;;' if helps else ":  ;;")
                      + '\n  *) cat "$SD/dpkg-audit" 2>/dev/null || true ;;\nesac\n')


def test_repair_configures_what_a_broken_run_left_then_upgrades(host: PkgHost) -> None:
    _dpkg_that_can_be_repaired(host)
    assert host.run("check")[1]["repair"]["audit"] is True
    assert host.run("start", "--scope", "security")[1]["refused"] == "dpkg_audit"
    rc, started = host.run("start", "--scope", "security", "--repair")
    assert rc == 0, started
    assert host.called("systemd-run")[0].endswith(f"--started {started['started_at']} --repair")
    rc, run = host.run("run", "--scope", "security", "--repair")
    assert rc == 0 and run["state"] == "ok" and run["repaired"] == ["openssl"] and run["repair"] is True
    calls = host.calls.read_text(encoding="utf-8").splitlines()
    configure = next(i for i, c in enumerate(calls) if c.startswith("dpkg ") and "--configure -a" in c)
    install = next(i for i, c in enumerate(calls) if c.startswith("apt-get ") and " install " in c)
    assert configure < install and "--force-confold" in calls[configure]


def test_a_repair_that_does_not_help_installs_nothing(host: PkgHost) -> None:
    _dpkg_that_can_be_repaired(host, helps=False)
    rc, run = host.run("run", "--scope", "security", "--repair")
    assert rc == 1 and run["reason"] == "dpkg_audit" and not (host.sd / "apt-run-argv").exists()
    assert host.json(eng.CHECK_FILE)["repair"]["audit"] is True


def test_repair_waits_for_the_dpkg_lock_like_any_run(host: PkgHost) -> None:
    _dpkg_that_can_be_repaired(host)
    with fk.dpkg_locked(host.root):
        rc, run = host.run("run", "--scope", "security", "--repair")
    assert rc == 1 and run["reason"] == "dpkg_lock" and not [c for c in host.called("dpkg") if "--configure" in c]


# ── dependencies that do not fit: `apt-get -f install` (docs/packages.md) ──────
def _listed(*names: str) -> str:
    return hashlib.sha256(" ".join(sorted(names)).encode()).hexdigest()[:16]


def _fixes(host: PkgHost) -> list[str]:
    path = host.sd / "fix-argv"
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def test_a_conflict_is_a_state_the_repair_ends(host: PkgHost) -> None:
    host.put("fix-sim", fk.FIX_INSTALL)
    rc, data = host.run("check")
    assert rc == 1 and data["repair"]["conflict"] is True and data["repair"]["audit"] is False
    rc, run = host.run("run", "--scope", "all")
    assert rc == 1 and run["reason"] == "apt_simulate" and not _fixes(host), "nothing is put in order unasked"
    rc, run = host.run("run", "--scope", "all", "--repair")
    assert rc == 0 and run["state"] == "ok" and run["fixed"] == ["libcurl4"] and run["removed"] == [], run
    (argv,) = _fixes(host)
    assert "--no-remove -f install" in argv and "--force-confold" in argv
    assert host.json(eng.CHECK_FILE)["repair"]["conflict"] is False


@pytest.mark.parametrize("then, state", [("nothing", "noop"), ("apt-away", "failed")])
def test_a_repair_without_an_upgrade_after_it_restarts_the_services_too(host: PkgHost, then: str, state: str) -> None:
    """They still run the library the repair replaced."""
    host.put("fix-sim", fk.FIX_INSTALL)
    host.put("needrestart", "NEEDRESTART-SVC: xray.service\n")
    host.put("apt-sim", fk.SIMULATION_NONE)
    if then == "apt-away":
        host.put("apt-sim-rc", "100")
    _, run = host.run("run", "--scope", "all", "--repair")
    assert (run["state"], run["fixed"]) == (state, ["libcurl4"]) and not (host.sd / "apt-run-argv").exists(), run
    assert run["restarts"]["restarted"] == ["xray.service"] and run["system_state"] == "running" and "mended" not in run
    assert run.get("failed_step") == ("update" if state == "failed" else None), "the step it failed at, not the one after"


def test_nothing_restarts_when_there_was_nothing_to_repair(host: PkgHost) -> None:
    host.put("apt-sim", fk.SIMULATION_NONE)
    host.put("needrestart", "NEEDRESTART-SVC: xray.service\n")
    _, run = host.run("run", "--scope", "all", "--repair")
    assert run["state"] == "noop" and run["restarts"] == {} and not [c for c in host.called("systemctl") if "restart" in c]


def test_a_removal_is_asked_for_and_only_that_list_goes(host: PkgHost) -> None:
    host.put("fix-sim", fk.FIX_REMOVE)
    rc, run = host.run("run", "--scope", "all", "--repair")
    assert rc == 1 and run["reason"] == "fix_remove" and run["failed_step"] == "repair" and not _fixes(host)
    assert [(p["name"], p["from"], p["risk"]) for p in run["fix_remove"]] == [("needs-third", "2.0-1", "green"), ("thirdparty", "1.0", "green")]
    agreed = run["fix_remove_id"]
    assert agreed == _listed("needs-third", "thirdparty")
    # Another list than the one that was shown is another question.
    rc, run = host.run("run", "--scope", "all", "--repair", "--remove", _listed("thirdparty"))
    assert rc == 1 and run["reason"] == "fix_remove" and not _fixes(host)
    rc, started = host.run("start", "--scope", "all", "--repair", "--remove", agreed)
    assert rc == 0 and host.called("systemd-run")[0].endswith(f"--repair --remove {agreed}"), started
    rc, run = host.run("run", "--scope", "all", "--repair", "--remove", agreed)
    assert rc == 0 and run["removed"] == ["needs-third", "thirdparty"] and "fix_remove" not in run
    assert "--no-remove" not in _fixes(host)[0]


@pytest.mark.parametrize("name", ["openssh-server", "linux-image-generic", "python3", "python3.12-minimal", "libpython3-stdlib"])
def test_what_the_server_needs_is_never_removed(host: PkgHost, name: str) -> None:
    host.put("fix-sim", f"{fk.FIX_REMOVE}Remv {name} [1:9.6p1]\n")
    for remove in ((), ("--remove", _listed("needs-third", "thirdparty", name))):
        rc, run = host.run("run", "--scope", "all", "--repair", *remove)
        assert rc == 1 and run["reason"] == "fix_never" and name in run["message"] and not _fixes(host)
        assert "fix_remove_id" not in run, "nothing to confirm"


def test_a_label_of_the_admin_and_our_services_keep_a_package_too(host: PkgHost) -> None:
    host.put("fix-sim", fk.FIX_REMOVE)
    agreed = _listed("needs-third", "thirdparty")
    host.run("check", "--risk", "thirdparty:r")
    assert host.run("run", "--scope", "all", "--repair", "--remove", agreed)[1]["reason"] == "fix_never"
    # A green label does not make a red package less needed.
    assert eng.needed({"name": "ufw", "risk": "green", "rule": "red"}) and eng.needed({"name": "libfoo", "risk": "yellow", "used": ["cron", "xray"]})
    assert not eng.needed({"name": "python3-foo", "risk": "yellow", "used": ["cron"]})


def test_apt_without_a_way_out_is_told_as_it_is(host: PkgHost) -> None:
    host.put("fix-sim", fk.FIX_NO_WAY)
    rc, run = host.run("run", "--scope", "all", "--repair", "--remove", _listed("thirdparty"))
    assert rc == 1 and run["reason"] == "fix_failed" and "Unable to correct" in run["message"] and not _fixes(host)
    host.put("fix-sim", fk.FIX_INSTALL)
    host.put("fix-rc", "100")
    rc, run = host.run("run", "--scope", "all", "--repair")
    assert rc == 1 and run["reason"] == "apt_failed" and not (host.sd / "apt-run-argv").exists(), "no upgrade on top of it"


def test_remove_takes_an_id_and_nothing_else(host: PkgHost) -> None:
    for bad in ("openssh-server", "ABCDEF0123456789", "0123456789abcdef0", "0123456789abcde"):
        assert host.run("run", "--scope", "all", "--repair", "--remove", bad)[0] == 2
    assert host.calls.read_text(encoding="utf-8") == ""
