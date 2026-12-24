"""The labels of OS packages and what a choice really installs (scripts/vpn-pkg-update, docs/packages.md).

* The label by name (RISK_RULES), by the versions (a new epoch or major version is never green),
  by the services that have the package loaded; the admin's own label wins, but never makes a
  new epoch or major version green. Every reason has its words.
* The sets: «all but red», «only green», «security»: what needs a package of a higher label is
  left out with it and named, what comes along is named, the run uses the same pins as the plan,
  nothing comes silently: an apt that would bring it anyway is an error.
* The labels set in the bot are kept on the host, so the daily check has them too.
"""

from __future__ import annotations

import json
import os
import sys
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from typing import Any

import pytest

from test_pkg_update_engine import ROOT, PkgHost, eng

pytestmark = pytest.mark.timeout(60)


@pytest.fixture
def host(tmp_path: Path) -> PkgHost:
    return PkgHost(tmp_path)


def inst(name: str, old: str, new: str, *, security: bool = False) -> str:
    archive = "Ubuntu:22.04/jammy-security" if security else "Ubuntu:22.04/jammy-updates"
    return f"Inst {name}{f' [{old}]' if old else ''} ({new} {archive} [amd64])\n"


def labelled(name: str, old: str = "1.0-1", new: str = "1.0-2", *, used: tuple[str, ...] = (), own: str | None = None) -> dict[str, Any]:
    package: dict[str, Any] = {"name": name, "from": old, "to": new}
    eng.label(package, used, own)
    return package


# ── the labels ────────────────────────────────────────────────────────────────
@pytest.mark.parametrize(("name", "risk", "why"), [
    ("linux-image-generic", "red", "kernel"), ("linux-headers-5.15.0-131", "red", "kernel"), ("libc6", "red", "glibc"),
    ("libc-bin", "red", "glibc"), ("systemd", "red", "systemd"), ("systemd-resolved", "red", "systemd"),
    ("libsystemd0", "red", "systemd"), ("udev", "red", "systemd"), ("dbus", "red", "dbus"), ("libdbus-1-3", "red", "dbus"),
    ("openssh-server", "red", "ssh"), ("netplan.io", "red", "network"), ("nftables", "red", "network"),
    ("iptables", "red", "network"), ("amneziawg", "red", "awg"), ("amneziawg-dkms", "red", "awg"),
    ("amneziawg-tools", "red", "awg"), ("grub-common", "red", "boot"),
    ("openssl", "yellow", "tls"), ("libssl3", "yellow", "tls"), ("libssl3t64", "yellow", "tls"), ("nginx", "yellow", "web"),
    ("nginx-common", "yellow", "web"), ("dante-server", "yellow", "proxy"), ("sqlite3", "yellow", "database"),
    ("libsqlite3-0", "yellow", "database"), ("python3", "yellow", "python"), ("python3.10-minimal", "yellow", "python"),
    ("libpython3.10-stdlib", "yellow", "python"),
    ("curl", "green", "plain"), ("libc-ares2", "green", "plain"), ("openssh-client", "green", "plain"), ("vim", "green", "plain"),
])
def test_the_label_of_a_name(name: str, risk: str, why: str) -> None:
    package = labelled(name)
    assert (package["risk"], package["why"]) == (risk, [why])


@pytest.mark.parametrize(("old", "new", "jump"), [
    ("1.2.3-1", "1.2.4-1", ""), ("1.2.3-1", "1.3.0-1", ""), ("1.2.3-1", "2.0.0-1", "major"),
    ("1.2.3-1", "1:1.2.3-1", "epoch"), ("1:8.9p1-3", "1:8.9p1-4", ""), ("1:8.9p1-3", "1:9.6p1-3", "major"),
    ("2:4.13.17-1", "3:4.13.17-1", "epoch"), ("0:1.2-1", "1.2-2", ""), ("0.9.1-1", "0.10.0-1", "major"),
    ("0.9.1-1", "0.9.2-1", ""), ("20211016", "20240203", "major"), ("", "1.0-1", ""), ("5.15.0.130.128", "5.15.0.131.129", ""),
])
def test_a_jump_of_the_version(old: str, new: str, jump: str) -> None:
    assert eng.version_jump(old, new) == jump


@pytest.mark.parametrize(("old", "new", "why"), [("3.1-2", "4.0-1", "major"), ("3.1-2", "1:3.1-3", "epoch")])
def test_an_unknown_package_with_a_jump_is_never_green(old: str, new: str, why: str) -> None:
    assert labelled("libunheard7", old, new)["risk"] == "yellow"
    green = labelled("libunheard7", old, new, own="green")
    assert (green["risk"], green["why"]) == ("yellow", ["own", why]), "not even by the admin's label"
    assert labelled("tzdata", "2025b-0", "2026a-0")["risk"] == "green", "a year of time zones is not a major version"


def test_the_admins_label_wins() -> None:
    assert labelled("curl", own="red")["why"] == ["own"] and labelled("curl", own="red")["risk"] == "red"
    assert labelled("nginx", own="green")["risk"] == "green"
    assert labelled("libzstd1", used=("xray", "nginx"), own="green")["risk"] == "green"


def test_every_reason_has_its_words_and_every_rule_a_known_label() -> None:
    plain = str(eng.risk_why("plain"))
    codes = [code for code, _, _ in eng.RISK_RULES] + ["own", "epoch", "major", "used", "new"]
    said = [str(eng.risk_why(code, ["xray"])) for code in codes]
    assert plain not in said and len(set(said)) == len(said)
    assert {risk for _, risk, _ in eng.RISK_RULES} <= set(eng.RISKS)


@pytest.mark.parametrize("raw", ["curl", "curl:x", "curl:r,", "CURL:r", "curl:r;id", "../x:r", "a:r", "curl:r nginx:g"])
def test_a_bad_label_is_refused(host: PkgHost, raw: str) -> None:
    with pytest.raises(ValueError):
        eng.parse_own(raw)
    assert host.run("check", "--risk", raw)[0] == 2
    assert not host.file("/var/lib/vpn-pkg-update/risk.json").exists()


def test_the_labels_are_checked_alike_everywhere() -> None:
    """The engine, the wizard's root side and the bot take the same strings."""
    from services import wizard_modes

    loader = SourceFileLoader("vpn_bot_wizard_lib_risk", str(ROOT / "scripts" / "wizard" / "vpn-bot-wizard-lib"))
    spec = spec_from_loader(loader.name, loader)
    assert spec is not None
    lib = module_from_spec(spec)
    sys.modules[loader.name] = lib
    loader.exec_module(lib)
    many = ",".join(f"pkg{i}:y" for i in range(eng.MAX_OWN + 1))
    for raw, good in (("curl:r,libssl3:y,netplan.io:g,g++:r", True), ("-", True), ("curl:x", False), ("curl:r,", False), (many, False),
                      (many.rpartition(",")[0], True), ("curl:r\n", False)):
        taken = []
        for check, refusal in ((lambda raw=raw: lib.Param("labels", "").check(raw), lib.WizardError),
                               (lambda raw=raw: wizard_modes.ParamSpec("labels", "").coerce("risk", raw), wizard_modes.WizardParamError),
                               (lambda raw=raw: eng.parse_own(raw), ValueError)):
            try:
                check()
                taken.append(True)
            except refusal:
                taken.append(False)
        assert taken == [good] * 3, raw


# ── the services that use a package ───────────────────────────────────────────
def process(host: PkgHost, pid: int, unit: str, program: str, *loaded: str) -> None:
    base = host.file(f"/proc/{pid}")
    base.mkdir(parents=True)
    (base / "cgroup").write_text(f"0::/system.slice/{unit}\n", encoding="utf-8")
    (base / "maps").write_text("".join(f"7f00-7f01 r-xp 00000000 fd:01 1 {path}\n" for path in (program, *loaded))
                               + "7f02-7f03 rw-p 00000000 00:00 0 [heap]\n", encoding="utf-8")
    os.symlink(program, base / "exe")


def dpkg_list(host: PkgHost, name: str, *paths: str) -> None:
    base = host.file("/var/lib/dpkg/info")
    base.mkdir(parents=True, exist_ok=True)
    (base / f"{name}.list").write_text("\n".join(["/.", "/usr", *paths]) + "\n", encoding="utf-8")


def test_a_package_a_running_service_has_loaded_is_yellow(host: PkgHost) -> None:
    process(host, 11, "nginx.service", "/usr/sbin/nginx", "/usr/lib/x86_64-linux-gnu/libzstd.so.1.4.8 (deleted)")
    process(host, 12, "system-getty.slice/getty@tty1.service", "/usr/sbin/agetty")
    process(host, 13, "xray.service", "/usr/local/bin/xray", "/lib/x86_64-linux-gnu/libzstd.so.1.4.8", "/lib/x86_64-linux-gnu/libc.so.6")
    dpkg_list(host, "libzstd1:amd64", "/lib/x86_64-linux-gnu/libzstd.so.1.4.8")
    dpkg_list(host, "libc6:amd64", "/lib/x86_64-linux-gnu/libc.so.6")
    dpkg_list(host, "curl", "/usr/bin/curl")
    host.put("apt-sim", inst("libzstd1", "1.4.8-1", "1.4.8-2") + inst("curl", "7.81-1", "7.81-2") + inst("libc6", "2.35-1", "2.35-2"))
    process(host, 14, "ivans-notes.service", "/usr/bin/python3.10")
    host.put("dpkg-search", "nginx-core: /usr/sbin/nginx\nutil-linux: /usr/sbin/agetty\ndpkg-query: no path found\n"
                            "systemd: /lib/systemd/system/getty@.service\npython3.10-minimal: /usr/bin/python3.10\n")
    host.stub("xray", 'printf "Xray 26.3.27 (Xray, Penetrates Everything.) d2758a0 (go1.26.1 linux/amd64)\\n"\n')
    host.file("/var/lib/dpkg/status").write_text("Package: nginx-core\nStatus: install ok installed\nVersion: 1.18.0-6\n\n"
                                                 "Package: other\nVersion: 9\n", encoding="utf-8")
    host.file("/etc").mkdir(parents=True, exist_ok=True)
    host.file("/etc/os-release").write_text('NAME="Ubuntu"\nPRETTY_NAME="Ubuntu 22.04.5 LTS"\n', encoding="utf-8")
    _, data = host.run("check")
    found = {p["name"]: p for p in data["packages"]}
    assert found["libzstd1"]["risk"] == "yellow" and found["libzstd1"]["why"] == ["used"]
    assert found["libzstd1"]["used"] == ["nginx", "xray"]
    assert eng.risk_line(found["libzstd1"]) == "used by: nginx, xray"
    assert found["curl"]["risk"] == "green" and found["curl"]["used"] == []
    assert found["libc6"]["why"] == ["glibc"] and found["libc6"]["used"] == [], "everything uses it: no list"
    assert [p["name"] for p in data["packages"]] == ["libc6", "libzstd1", "curl"], "the higher labels first"
    assert data["risks"] == {"green": 1, "yellow": 1, "red": 1} and data["os"] == "Ubuntu 22.04.5 LTS"
    assert data["services"] == [{"unit": "nginx", "package": "nginx-core", "version": "1.18.0-6"},
                                {"unit": "xray", "package": "", "version": "26.3.27"},
                                {"unit": "getty@", "package": "util-linux", "version": ""},
                                {"unit": "", "package": "python3.10-minimal", "version": ""}], "a name of the owner's own is not told"


# ── what a choice installs ────────────────────────────────────────────────────
WORLD = (inst("curl", "7.81-1", "7.81-2") + inst("vim", "8.2-1", "8.2-2") + inst("libzz1", "1.0-1", "1.0-2")
         + inst("nginx", "1.18.0-1", "1.18.0-2", security=True) + inst("systemd", "249.11-1", "249.11-2")
         + inst("libpam-systemd", "249.11-1", "249.11-2"))


def names(plan: dict[str, Any]) -> set[str]:
    return {p["name"] for p in plan["packages"]}


def test_a_green_package_that_needs_a_red_one_is_left_out_and_named(host: PkgHost) -> None:
    host.put("apt-sim", WORLD)
    host.put("apt-ties", "vim libpam-systemd\nlibpam-systemd systemd\n")
    rc, plan = host.run("plan", "--scope", "green")
    assert rc == 0 and names(plan) == {"curl", "libzz1"} and plan["count"] == 2
    assert plan["left"] == ["vim"] and set(plan["because"]) == {"systemd", "libpam-systemd"} and plan["pulled"] == []
    assert plan["rest"] == 4 and plan["risks"] == {"green": 2, "yellow": 0, "red": 0}
    assert not host.file("/var/lib/vpn-pkg-update/pins").exists(), "a plan never touches a run's pins"
    rc, run = host.run("run", "--scope", "green")
    assert rc == 0 and run["planned"] == 2 and run["left"] == ["vim"] and run["because"] == plan["because"]
    assert host.pinned() == {"nginx", "systemd", "libpam-systemd"}


def test_all_but_red_takes_the_yellow_ones(host: PkgHost) -> None:
    host.put("apt-sim", WORLD)
    host.put("apt-ties", "libpam-systemd systemd\n")
    _, plan = host.run("plan", "--scope", "nored")
    assert names(plan) == {"curl", "vim", "libzz1", "nginx"} and plan["left"] == []
    assert [p["name"] for p in plan["packages"]][0] == "nginx", "the higher labels first"
    _, everything = host.run("plan", "--scope", "all")
    assert everything["count"] == 6 and everything["risks"]["red"] == 2


def test_security_brings_what_it_needs_up_to_its_own_label(host: PkgHost) -> None:
    host.put("apt-sim", WORLD)
    host.put("apt-ties", "nginx libzz1\n")
    _, plan = host.run("plan", "--scope", "security")
    assert names(plan) == {"nginx", "libzz1"} and plan["pulled"] == ["libzz1"] and plan["left"] == []
    host.put("apt-ties", "nginx systemd\n")
    _, plan = host.run("plan", "--scope", "security")
    assert plan["count"] == 0 and plan["left"] == ["nginx"] and plan["because"] == ["systemd"]
    rc, run = host.run("run", "--scope", "security")
    assert rc == 0 and run["state"] == "noop" and run["left"] == ["nginx"], "asked for, left out, said"


def test_a_held_package_does_not_come_along(host: PkgHost) -> None:
    host.put("apt-sim", WORLD)
    host.put("apt-ties", "nginx libzz1\n")
    host.put("held", "libzz1\n")
    _, plan = host.run("plan", "--scope", "security")
    assert plan["count"] == 0 and plan["left"] == ["nginx"] and plan["because"] == ["libzz1"]


def test_a_newcomer_the_full_upgrade_did_not_name_is_labelled_too(host: PkgHost) -> None:
    """The pinned simulation finds another way out, through a package nobody saw before."""
    host.put("apt-sim", inst("curl", "7.81-1", "7.81-2") + inst("systemd", "249-1", "249-2"))
    host.stub("apt-get", (
        'case "$*" in\n  *Dir::Etc::Preferences=*)\n'
        '    pins="$(printf "%s\\n" "$@" | sed -n "s/^Dir::Etc::Preferences=//p")"\n'
        '    grep -q "udev" "$pins" || printf "Inst udev (249-2 Ubuntu:22.04/jammy-updates [amd64])\\n"\n'
        '    printf "Inst curl [7.81-1] (7.81-2 Ubuntu:22.04/jammy-updates [amd64])\\n" ;;\n'
        '  *" -s "*|-s*) cat "$SD/apt-sim" ;;\nesac\n'))
    rc, plan = host.run("plan", "--scope", "green")
    assert rc == 0 and names(plan) == {"curl"}, plan


def test_an_apt_that_brings_a_pinned_package_anyway_stops_the_run(host: PkgHost) -> None:
    host.put("apt-sim", inst("curl", "7.81-1", "7.81-2") + inst("systemd", "249-1", "249-2"))
    host.stub("apt-get", 'case "$*" in *" -s "*|-s*) cat "$SD/apt-sim" ;; *) printf "%s\\n" "$*" >> "$SD/ran" ;; esac\n')
    rc, plan = host.run("plan", "--scope", "green")
    assert rc == 1 and "systemd" in str(plan["error"])
    rc, run = host.run("run", "--scope", "green")
    assert rc == 1 and run["state"] == "failed" and run["reason"] == "apt_simulate"
    assert "upgrade" not in (host.sd / "ran").read_text(encoding="utf-8").split(), "nothing was installed"


def test_the_hosts_own_preferences_stay_in_force(host: PkgHost) -> None:
    host.put("apt-sim", WORLD)
    host.file("/etc/apt").mkdir(parents=True, exist_ok=True)
    host.file("/etc/apt/preferences").write_text("Package: vim\nPin: version 8.2-1\nPin-Priority: 1001\n", encoding="utf-8")
    assert host.run("run", "--scope", "green")[0] == 0
    text = host.file("/var/lib/vpn-pkg-update/pins").read_text(encoding="utf-8")
    assert text.endswith("\nPackage: vim\nPin: version 8.2-1\nPin-Priority: 1001\n")
    assert text.startswith("Package: libpam-systemd nginx systemd\nPin: release *\nPin-Priority: -1\n")


# ── the admin's labels on the host ────────────────────────────────────────────
def test_the_labels_from_the_bot_are_kept_for_the_daily_check(host: PkgHost) -> None:
    host.put("apt-sim", WORLD)
    kept = "/var/lib/vpn-pkg-update/check.json"
    host.run("check", "--refresh", "--out", kept, "--risk", "curl:r,nginx:g")
    assert {p["name"]: p["risk"] for p in host.json(kept)["packages"]}["curl"] == "red"
    _, data = host.run("check", "--refresh", "--out", kept)  # the timer's: no --risk
    assert {p["name"]: p["risk"] for p in data["packages"]}["nginx"] == "green"
    assert data["selected"]["green"] == 3 and data["risks"] == {"green": 3, "yellow": 0, "red": 3}
    calls = len(host.called("apt-get"))
    _, again = host.run("check", "--relabel", "--out", kept, "--risk", "-")
    assert len(host.called("apt-get")) == calls, "only the labels anew: no apt"
    assert {p["name"]: p["risk"] for p in again["packages"]}["nginx"] == "yellow" and again["checked_at"] == data["checked_at"]
    assert json.loads(host.file("/var/lib/vpn-pkg-update/risk.json").read_text(encoding="utf-8"))["labels"] == {}
    assert again["digest"] == data["digest"], "the same set: no second notice"


def test_a_check_of_an_older_engine_is_made_anew(host: PkgHost) -> None:
    host.put("apt-sim", WORLD)
    kept = host.file("/var/lib/vpn-pkg-update/check.json")
    kept.parent.mkdir(parents=True, exist_ok=True)
    kept.write_text(json.dumps({"v": 1, "ok": True, "packages": [{"name": "curl"}], "total": 1}), encoding="utf-8")
    _, data = host.run("check", "--relabel")
    assert data["total"] == 6 and sum(data["risks"].values()) == 6


# ── the security updates up to a label: the bot's automatic runs ──────────────
SECURITY_WORLD = (inst("curl", "7.81-1", "7.81-2", security=True) + inst("nginx", "1.18.0-1", "1.18.0-2", security=True)
                  + inst("systemd", "249.11-1", "249.11-2", security=True) + inst("vim", "8.2-1", "8.2-2")
                  + inst("linux-image-5.15.0-131-generic", "", "5.15.0-131.141", security=True))


@pytest.mark.parametrize(("scope", "wanted"), [
    ("security-nored", {"curl", "nginx"}), ("security-green", {"curl"}), ("security", {"curl", "nginx", "systemd"}),
])
def test_the_security_updates_up_to_a_label(host: PkgHost, scope: str, wanted: set[str]) -> None:
    host.put("apt-sim", SECURITY_WORLD)
    rc, plan = host.run("plan", "--scope", scope)
    assert rc == 0 and names(plan) == wanted
    _, data = host.run("check")
    assert data["selected"][scope] == len(wanted)
    assert data["security_risks"] == {"green": 1, "yellow": 1, "red": 1}, "a new package comes along, it does not wait"


@pytest.mark.parametrize(("scope", "tied_to", "wanted", "left"), [
    # The dependency's label decides, security or not.
    pytest.param("security-nored", "systemd", {"curl"}, ["nginx"], id="red"),
    pytest.param("security-nored", "vim", {"curl", "nginx", "vim"}, [], id="green"),
    pytest.param("security-green", "vim", {"curl"}, [], id="not_asked"),
])
def test_a_security_update_never_brings_a_higher_label(host: PkgHost, scope: str, tied_to: str, wanted: set[str], left: list[str]) -> None:
    host.put("apt-sim", SECURITY_WORLD)
    host.put("apt-ties", f"nginx {tied_to}\n")
    rc, plan = host.run("plan", "--scope", scope)
    assert rc == 0 and names(plan) == wanted and plan["left"] == left
