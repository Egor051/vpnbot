"""«📦 Пакеты» — scripts/wizard/vpn-bot-wizard-packages (docs/packages.md) on a fake host.

The helper loads THE engine (scripts/vpn-pkg-update) as a module and hands it the run's runner
and root, so every command goes through the lib's seam (stubs only: tests/pkg_fakes.py).

* plan: a fresh check kept as check.json; a broken apt source is a yellow line, never a
  failure; the dpkg lock (or dpkg --audit, or a full disk) blocks the plan; nothing in the
  scope is a plan with nothing to confirm.
* apply + verify: the scope's packages installed noninteractively, the kept conffiles
  (yellow), the restarts, reboot-required and why, a unit failed since the upgrade (red), the
  reboot BLOCKED when amneziawg is not built for the new kernel.
* apt failing: no rollback exists — the run ends failed and says so.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from reality_fakes import items, outcome, run_phase, shown_steps
from test_wizard_helpers import Host

import pkg_fakes as fk

pytestmark = pytest.mark.timeout(120)


class PkgWizardHost(Host):
    def __init__(self, tmp: Path) -> None:
        super().__init__(tmp)
        fk.install(self.stub)
        fk.world(self.bin.parent, self.root)
        self.free = "4096:900"

    def env(self, **extra: str) -> dict[str, str]:
        passed = {k: v for k, v in os.environ.items() if k.startswith("COVERAGE_")}
        return {**passed, **super().env(VPN_PKG_UPDATE_SELFTEST="1", VPN_PKG_UPDATE_SELFTEST_FREE_MB=self.free,
                                        ROOTFS=str(self.root), **extra)}

    def put(self, name: str, text: str) -> None:
        (self.bin.parent / name).write_text(text, encoding="utf-8")


@pytest.fixture
def host(tmp_path: Path) -> PkgWizardHost:
    return PkgWizardHost(tmp_path)


def event(events: list[dict[str, Any]], kind: str) -> dict[str, Any]:
    found = [e for e in events if e["event"] == kind]
    assert found, events
    return found[-1]


def keyed(events: list[dict[str, Any]]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for level, key, _text in items(events):
        out.setdefault(key, []).append(level)
    return out


def test_the_plan_keeps_the_check_and_a_broken_source_is_yellow(host: PkgWizardHost) -> None:
    host.put("apt-update", fk.UPDATE_BROKEN)
    host.put("apt-update-rc", "100")
    events = run_phase(host, 1, "packages", "plan", "scope=security")
    assert outcome(events) == "planned"
    plan = event(events, "plan")
    assert plan["blocked"] is False and plan["noop"] is False and plan["count"] == 4 and plan["scope"] == "security"
    assert "🔴 libc6 2.35-0ubuntu3.6 → 2.35-0ubuntu3.7 [security]\n    every program uses it" in plan["text"]
    assert "labels: 🔴 3 · 🟡 1 · 🟢 0" in plan["text"]
    assert "not in this run: 2 package(s) (outside your choice, or held)" in plan["text"]
    levels = keyed(events)
    assert levels["source"] == ["yellow"] and levels["dpkg_lock"] == ["green"] and levels["kept_back"] == ["yellow"]
    check = json.loads(host.file("/var/lib/vpn-pkg-update/check.json").read_text(encoding="utf-8"))
    assert check["counts"]["security"] == 3 and check["sources_broken"]
    # the simulation never takes the lock; nothing was installed
    assert not (host.bin.parent / "apt-run-argv").exists()


def test_a_huge_output_is_neither_held_nor_logged_whole(host: PkgWizardHost) -> None:
    """The wizard's runs go through the engine's own bounded reader, not the wizard's
    run_cmd (which keeps a command's whole output): main has ~200 MiB of RAM free."""
    with open(host.bin.parent / "apt-update", "w", encoding="utf-8") as fh:
        fh.writelines("Get:1 http://archive.ubuntu.com/ubuntu jammy InRelease [270 kB]\n" for _ in range(100_000))
        fh.write(fk.UPDATE_OK)
    events = run_phase(host, 4, "packages", "plan", "scope=security")
    assert outcome(events) == "planned"
    log = host.file("/var/log/vpn-bot-wizard/4.log")
    assert log.stat().st_size < 512 << 10, f"{log.stat().st_size >> 10} KiB of log for a 6 MiB output"
    text = log.read_text(encoding="utf-8")
    assert "$ apt-get " in text and "(the last 64 KiB)" in text


def test_the_dpkg_lock_blocks_the_plan(host: PkgWizardHost) -> None:
    with fk.dpkg_locked(host.root):
        events = run_phase(host, 2, "packages", "plan", "scope=all")
    assert outcome(events) == "failed"
    assert event(events, "plan")["blocked"] is True
    assert keyed(events)["dpkg_lock"] == ["red"]


def test_low_disk_and_a_broken_dpkg_block_the_plan(host: PkgWizardHost) -> None:
    host.free = "100:900"
    host.put("dpkg-audit", "The following packages are only half configured:\n openssl\n")
    events = run_phase(host, 3, "packages", "plan", "scope=all")
    assert outcome(events) == "failed"
    levels = keyed(events)
    assert levels["disk"] == ["red"] and levels["dpkg_audit"] == ["red"]


def test_boot_space_is_asked_only_when_the_scope_installs_a_kernel(host: PkgWizardHost) -> None:
    """/boot is short and a kernel update is available, but not a security one: a security
    run does not install it, so it is not blocked by the space it does not need."""
    host.free = "4096:50"
    host.put("apt-sim", (
        "Inst openssl [3.0.2-0ubuntu1.15] (3.0.2-0ubuntu1.18 Ubuntu:22.04/jammy-security [amd64])\n"
        "Inst linux-image-generic [5.15.0.130.1] (5.15.0.131.1 Ubuntu:22.04/jammy-updates [amd64])\n"))
    events = run_phase(host, 21, "packages", "plan", "scope=security")
    assert outcome(events) == "planned", events
    assert event(events, "plan")["blocked"] is False and "disk:boot" not in keyed(events)
    events = run_phase(host, 22, "packages", "plan", "scope=all")
    assert event(events, "plan")["blocked"] is True and keyed(events)["disk:boot"] == ["red"]


def test_nothing_in_the_scope_is_a_plan_without_a_confirmation(host: PkgWizardHost) -> None:
    host.put("apt-sim", fk.SIMULATION_OTHER_ONLY)
    events = run_phase(host, 4, "packages", "plan", "scope=security")
    assert outcome(events) == "planned"
    plan = event(events, "plan")
    assert plan["noop"] is True and plan["count"] == 0 and "nothing to install" in plan["text"]


def test_a_plan_past_the_kept_list_counts_every_package(host: PkgWizardHost) -> None:
    """More packages than the engine keeps (MAX_PACKAGES): the plan sees the whole simulation,
    the security ones at its very end included, and says how many more there are."""
    others = [f"Inst lib{i:04d} [1.0-1] (1.0-2 Ubuntu:22.04/jammy-updates [amd64])" for i in range(450)]
    tail = ["Inst openssl [3.0.2-0ubuntu1.15] (3.0.2-0ubuntu1.18 Ubuntu:22.04/jammy-security [amd64])"]
    host.put("apt-sim", "\n".join(others + tail) + "\n")
    plan = event(run_phase(host, 6, "packages", "plan", "scope=security"), "plan")
    assert plan["count"] == 1 and plan["noop"] is False
    assert "to install: 1 package(s)" in plan["text"] and "🟡 openssl " in plan["text"]
    assert "not in this run: 450 package(s)" in plan["text"]
    plan = event(run_phase(host, 7, "packages", "plan", "scope=all"), "plan")
    assert plan["count"] == 451 and "🟡 openssl " in plan["text"], "the higher labels first"
    assert "… and 421 more" in plan["text"]


def test_unattended_upgrades_on_is_shown(host: PkgWizardHost) -> None:
    (host.root / "usr/bin").mkdir(parents=True, exist_ok=True)
    (host.root / "usr/bin/unattended-upgrade").write_text("", encoding="utf-8")
    host.put("uu-config", "UU='1'\n")
    events = run_phase(host, 5, "packages", "plan", "scope=security")
    assert keyed(events)["unattended"] == ["green"]


def test_execute_installs_the_security_packages_and_reports(host: PkgWizardHost) -> None:
    host.put("needrestart", fk.NEEDRESTART)
    host.put("apt-run-touch", "/etc/ssl/openssl.cnf.dpkg-dist\n/var/run/reboot-required\n")
    (host.root / "var/run/reboot-required.pkgs").write_text("libc6\nlinux-image-5.15.0-131-generic\n", encoding="utf-8")
    (host.root / "boot/vmlinuz-5.15.0-131-generic").write_text("", encoding="utf-8")
    events = run_phase(host, 6, "packages", "execute", "scope=security")
    assert outcome(events) == "succeeded", events
    argv = (host.bin.parent / "apt-run-argv").read_text(encoding="utf-8").split()
    assert argv[-2:] == ["--with-new-pkgs", "upgrade"]
    pins = next(Path(a.partition("=")[2]) for a in argv if a.startswith("Dir::Etc::Preferences="))
    assert "Package: curl linux-image-5.15.0-131-generic\n" in pins.read_text(encoding="utf-8"), "not security: as they are"
    assert "Dpkg::Options::=--force-confold" in argv
    levels = keyed(events)
    assert levels["conffiles"] == ["yellow"]
    assert levels["restart"] == ["green", "yellow"]  # xray + the bot restarted; dbus / logind left to a reboot
    assert levels["reboot"] == ["yellow"] and levels["system"] == ["green"]
    assert "dkms" not in levels  # amneziawg is not used here
    result = event(events, "result")
    assert result["verdict"] == "ok" and result["installed"] == 5
    assert result["reboot"] is True and result["reasons"] == "kernel,glibc" and result["reboot_blocked"] is False
    run = json.loads(host.file("/var/lib/vpn-pkg-update/run.json").read_text(encoding="utf-8"))
    assert run["state"] == "ok" and run["conffiles"] == ["/etc/ssl/openssl.cnf", "/etc/ssl/openssl.cnf.dpkg-dist"]


def _waiting(*, repair: bool = False) -> list[str]:
    names = ("preflight", *(("repair",) if repair else ()), "update", "upgrade", "restart", "after", "recheck")
    return [f"pkg_{name} wait" for name in names]


def test_the_bot_is_shown_the_engines_steps(host: PkgWizardHost) -> None:
    """The plan lists them, the run moves them one by one; apt's step counts the packages."""
    assert shown_steps(run_phase(host, 50, "packages", "plan", "scope=security")) == _waiting()
    seen = shown_steps(run_phase(host, 51, "packages", "execute", "scope=security"))
    running = [line for line in seen if " run" in line]
    assert [line.split()[0] for line in running] == [
        "pkg_preflight", "pkg_update", *["pkg_upgrade"] * (len(running) - 5), "pkg_restart", "pkg_after", "pkg_recheck"]
    assert "pkg_upgrade run 0/4" in running, "none of the 4 packages the scope takes yet"
    last = run_phase(host, 52, "packages", "execute", "scope=security")
    assert set([e for e in last if e["event"] == "steps"][-1]["steps"].values()) == {"ok"}


def test_the_step_that_failed_is_named_and_the_rest_never_ran(host: PkgWizardHost) -> None:
    host.put("apt-run", "E: Sub-process /usr/bin/dpkg returned an error code (1)\n")
    host.put("apt-run-rc", "100")
    last = [e for e in run_phase(host, 53, "packages", "execute", "scope=all") if e["event"] == "steps"][-1]
    assert last["steps"] == {"pkg_preflight": "ok", "pkg_update": "ok", "pkg_upgrade": "fail", "pkg_restart": "ok",
                             "pkg_after": "ok", "pkg_recheck": "ok"}
    with fk.dpkg_locked(host.root):
        blocked = [e for e in run_phase(host, 54, "packages", "execute", "scope=all") if e["event"] == "steps"][-1]
    assert [blocked["steps"][key] for key in blocked["order"]] == ["fail"] + ["skip"] * 5


def test_a_new_kernel_without_amneziawg_blocks_the_reboot(host: PkgWizardHost) -> None:
    (host.root / "etc/amnezia/amneziawg").mkdir(parents=True)
    (host.root / "etc/amnezia/amneziawg/awg0.conf").write_text("[Interface]\n", encoding="utf-8")
    host.put("apt-run-touch", "/boot/vmlinuz-5.15.0-131-generic\n/var/run/reboot-required\n")
    (host.root / "var/run/reboot-required.pkgs").write_text("linux-image-5.15.0-131-generic\n", encoding="utf-8")
    host.put("dkms", fk.DKMS_OLD_ONLY)
    events = run_phase(host, 7, "packages", "execute", "scope=all")
    assert outcome(events) == "succeeded"
    texts = {key: text for _level, key, text in items(events)}
    assert "BLOCKED" in texts["dkms"] and "dkms autoinstall -k 5.15.0-131-generic" in texts["dkms"]
    result = event(events, "result")
    assert result["reboot_blocked"] is True and result["reasons"] == "kernel"


def test_a_unit_failed_since_the_upgrade_is_red(host: PkgWizardHost) -> None:
    # nothing failed before; the real apt-get run makes hysteria fail (`systemctl --failed` reads $SD/failed)
    stub_failed = host.bin.parent / "failed"
    host.stub("apt-get", fk.STUBS["apt-get"].replace(
        'cat "$SD/apt-run" 2>/dev/null',
        f'cat "$SD/apt-run" 2>/dev/null; printf "hysteria-server.service loaded failed failed H\\n" > {stub_failed}'))
    events = run_phase(host, 8, "packages", "execute", "scope=all")
    assert outcome(events) == "succeeded"
    assert keyed(events)["units"] == ["red"]


def test_apt_failing_fails_the_run_and_nothing_is_rolled_back(host: PkgWizardHost) -> None:
    host.put("apt-run", "E: Sub-process /usr/bin/dpkg returned an error code (1)\n")
    host.put("apt-run-rc", "100")
    events = run_phase(host, 9, "packages", "execute", "scope=all")
    assert outcome(events) == "failed"
    results = [e for e in events if e["event"] == "result"]
    assert results[0]["verdict"] == "failed" and results[0]["reason"] == "apt_failed"
    assert "apt has no undo" in results[-1]["text"]


def test_the_launcher_knows_the_mode_and_its_scope(host: PkgWizardHost) -> None:
    assert host.launcher("launch", "--mode", "packages", "--run", "11", "--phase", "plan").returncode == 0
    (call,) = host.calls_of("systemd-run")
    assert call.endswith("--phase plan --param check=0 --param choice= --param owner=none --param remove= --param repair=0 --param risk= --param scope=security")
    refused = host.launcher("launch", "--mode", "packages", "--run", "12", "--phase", "plan", "--param", "scope=dist-upgrade")
    assert refused.returncode == 2


def test_only_a_check_never_applies(host: PkgWizardHost) -> None:
    """«🔄 Проверить сейчас» of main: a plan with nothing to confirm; check.json is renewed even
    when a red item stands, and an execute with check=1 installs nothing."""
    host.put("dpkg-audit", " openssl\n")
    events = run_phase(host, 31, "packages", "plan", "scope=all", "check=1")
    plan = event(events, "plan")
    assert outcome(events) == "planned" and plan["noop"] is True and plan["blocked"] is False
    assert host.file("/var/lib/vpn-pkg-update/check.json").exists()
    events = run_phase(host, 32, "packages", "execute", "scope=all", "check=1")
    assert outcome(events) == "failed" and not (host.bin.parent / "apt-run-argv").exists()


def test_repair_is_planned_and_done(host: PkgWizardHost) -> None:
    host.put("dpkg-audit", " openssl\n")
    host.put("apt-sim", fk.SIMULATION_NONE)
    host.stub("dpkg", 'case "$*" in\n  *--configure*) rm -f "$SD/dpkg-audit" ;;\n'
                      '  *) cat "$SD/dpkg-audit" 2>/dev/null || true ;;\nesac\n')
    plan = event(run_phase(host, 33, "packages", "plan", "scope=security", "repair=1"), "plan")
    assert plan["blocked"] is False and plan["noop"] is False, "nothing to install, but something to set up"
    assert "dpkg --configure -a" in plan["text"]
    events = run_phase(host, 34, "packages", "execute", "scope=security", "repair=1")
    assert outcome(events) == "succeeded", events
    running = [line for line in shown_steps(events) if line.endswith(" run")]
    assert running[:3] == ["pkg_preflight run", "pkg_repair run", "pkg_update run"], "the list never goes back"
    assert not (host.bin.parent / "dpkg-audit").exists()


def test_packages_to_remove_are_a_question_of_their_own(host: PkgWizardHost) -> None:
    """The plan lists them and stops; the run started from its button plans their removal and does it."""
    host.put("fix-sim", fk.FIX_REMOVE)
    events = run_phase(host, 35, "packages", "plan", "scope=all", "repair=1")
    plan = event(events, "plan")
    assert outcome(events) == "failed" and plan["blocked"] is True
    (key,) = [k for _level, k, _text in items(events) if k.startswith("fix_remove:")]
    assert "it would remove 2 package(s):" in plan["text"] and "🟢 needs-third 2.0-1" in plan["text"]
    agreed = f"remove={key.partition(':')[2]}"
    events = run_phase(host, 36, "packages", "plan", "scope=all", "repair=1", agreed)
    plan = event(events, "plan")
    assert outcome(events) == "planned" and plan["blocked"] is False and plan["noop"] is False
    assert "it removes 2 package(s), as you confirmed:" in plan["text"] and keyed(events)["apt"] == ["yellow"]
    events = run_phase(host, 37, "packages", "execute", "scope=all", "repair=1", agreed)
    assert outcome(events) == "succeeded" and "needs-third, thirdparty" in {k: text for _l, k, text in items(events)}["removed"]


def test_a_list_that_changed_since_the_plan_is_asked_anew(host: PkgWizardHost) -> None:
    host.put("fix-sim", fk.FIX_REMOVE)
    events = run_phase(host, 38, "packages", "execute", "scope=all", "repair=1", "remove=0123456789abcdef")
    assert outcome(events) == "failed" and [k for _l, k, _t in items(events) if k.startswith("fix_remove:")]
    assert not (host.bin.parent / "fix-argv").exists()


def test_what_apt_cannot_solve_blocks_the_plan(host: PkgWizardHost) -> None:
    host.put("fix-sim", fk.FIX_NO_WAY)
    events = run_phase(host, 39, "packages", "plan", "scope=all", "repair=1")
    assert outcome(events) == "failed" and keyed(events)["fix_failed"] == ["red"] and "apt" not in keyed(events), "said once"


# ── who installs the security updates ─────────────────────────────────────────
CONF = "/etc/apt/apt.conf.d/99vpn-bot-security"
APT_SAYS = 'if [[ -s "$ROOTFS/etc/apt/apt.conf.d/99vpn-bot-security" ]] && [[ ! -e "$SD/beaten" ]]; then echo "UU=\'0\'"; else echo "UU=\'1\'"; fi\n'


@pytest.fixture
def ubuntu(host: PkgWizardHost) -> PkgWizardHost:
    """A host whose unattended-upgrades installs, unless our file switches it off."""
    host.stub("apt-config", APT_SAYS)
    host.file("/usr/bin").mkdir(parents=True, exist_ok=True)
    host.file("/usr/bin/unattended-upgrade").write_text("", encoding="utf-8")
    return host


def test_the_bot_takes_the_security_updates_and_gives_them_back(ubuntu: PkgWizardHost) -> None:
    plan = event(run_phase(ubuntu, 41, "packages", "plan", "owner=bot", "choice=100"), "plan")
    assert plan["blocked"] is False and plan["noop"] is False and CONF in plan["text"] and "7 days" in plan["text"]
    assert not ubuntu.file(CONF).exists() and ubuntu.calls_of("apt-get") == [], "a plan changes nothing, and asks apt for nothing"

    events = run_phase(ubuntu, 42, "packages", "execute", "owner=bot", "choice=100")
    assert outcome(events) == "succeeded" and keyed(events)["security"] == ["green"]
    assert ubuntu.file(CONF).exists() and not (ubuntu.bin.parent / "apt-run-argv").exists()
    state = json.loads(ubuntu.file("/var/lib/vpn-pkg-update/security.json").read_text(encoding="utf-8"))
    assert (state["owner"], state["choice"], state["enabled"]) == ("bot", 100, False)

    events = run_phase(ubuntu, 43, "packages", "execute", "owner=ubuntu", "choice=200")
    assert outcome(events) == "succeeded" and keyed(events)["security"] == ["green"]
    assert not ubuntu.file(CONF).exists()


def test_a_change_that_does_not_take_effect_fails_and_leaves_ubuntu(ubuntu: PkgWizardHost) -> None:
    ubuntu.put("beaten", "")
    events = run_phase(ubuntu, 44, "packages", "execute", "owner=bot", "choice=100")
    assert outcome(events) == "failed" and event(events, "result")["verdict"] == "failed"
    assert "outranks ours" in json.dumps(events) and not ubuntu.file(CONF).exists()


def test_without_unattended_upgrades_both_ways_are_said(host: PkgWizardHost) -> None:
    plan = event(run_phase(host, 45, "packages", "plan", "owner=bot", "choice=100"), "plan")
    assert "nothing to switch on again" in plan["text"]
    events = run_phase(host, 46, "packages", "execute", "owner=ubuntu", "choice=100")
    assert outcome(events) == "succeeded" and keyed(events)["security"] == ["yellow"], "nobody installs them by itself now"


@pytest.mark.parametrize("params", [("owner=root", "choice=1"), ("owner=bot", "choice=x"), ("owner=bot", "choice=0"), ("owner=bot", "choice=-3")])
def test_a_choice_that_is_none_is_refused_by_the_root_side(host: PkgWizardHost, params: tuple[str, str]) -> None:
    pairs = [x for p in params for x in ("--param", p)]
    assert host.launcher("launch", "--mode", "packages", "--run", "47", "--phase", "execute", *pairs).returncode == 2


def test_a_choice_without_its_time_changes_nothing(ubuntu: PkgWizardHost) -> None:
    assert outcome(run_phase(ubuntu, 48, "packages", "execute", "owner=bot")) == "failed"
    assert not ubuntu.file(CONF).exists()
