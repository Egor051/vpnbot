"""«↩️ Вернуть» (scripts/wizard/vpn-bot-wizard-protoback, docs/protocol-uninstall.md): the REAL
vpn-bot-protocol-uninstall takes a protocol off a fake host, the REAL wizard puts it back from the
backup of that removal. The host and its stubs are those of tests/test_protocol_uninstall_helper.py."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from test_protocol_uninstall_helper import BUILDERS, EXIT_ROLLED_BACK, STUBS, Host, _stub
from test_wizard_helpers import LAUNCHER

pytestmark = pytest.mark.timeout(120)

MARKERS = "etc/vpn-bot/uninstalled"
BACKUPS = "var/backups/vpn-bot/uninstall"


class BackHost(Host):
    def __init__(self, tmp: Path) -> None:
        super().__init__(tmp)
        # The wizard gives its commands an environment of their own: the stubs carry theirs.
        known = f'export ST="{self.st}" CALLS="{self.calls}" ROOTFS="{self.root.resolve()}"\n'
        tar = '[[ -f "$ST/fail_tar" ]] && exit 2\nPATH=/usr/bin:/bin exec tar "$@"\n'
        # Only `chpasswd -e` with the line on stdin puts a hash back; its argv is written down.
        chpasswd = """echo "chpasswd $*" >> "$CALLS"
[[ "$*" == "-e" ]] || exit 2
IFS=: read -r name hash
[[ -n "$name" && -n "$hash" ]] || exit 2
sed -i "s|^$name:[^:]*:|$name:$hash:|" "$ST/shadow"
"""
        # The certificate's helper as it is: a removed reader gets nothing, a changed pair restarts the service.
        cert = """echo "vpn-bot-cert $*" >> "$CALLS"
[[ -f "$ST/kill_check" ]] && { kill -9 $PPID; exit 1; }
[[ -f "$ST/new_cert" && ! -e "$ROOTFS/etc/vpn-bot/uninstalled/hysteria2" ]] || exit 0
[[ -f "$ST/fail_cert" ]] && exit 1
cat "$ST/new_cert" > "$ROOTFS/etc/hysteria/cert.pem"; systemctl restart -- hysteria-server.service; systemctl start -- hysteria-server.service
"""
        openssl = """[[ "$*" == "x509 -noout -checkend 0 -in "* ]] || exit 2
! grep -q expired "${@: -1}"
"""
        for name, body in {**STUBS, "tar": tar, "chpasswd": chpasswd, "vpn-bot-cert": cert, "openssl": openssl}.items():
            _stub(self.bin / name, known + body)
        # A package that starts its service and switches it on, unless policy-rc.d says no to the start.
        self.stub_package = f"""
if [[ " $* " == *" install "* && "$*" != *" -s "* ]]; then
  "{self.bin}/systemctl" enable -- danted.service
  rc=0; [[ -x "$ROOTFS/usr/sbin/policy-rc.d" ]] && {{ "$ROOTFS/usr/sbin/policy-rc.d" danted start || rc=$?; }}
  [[ $rc == 101 ]] || "{self.bin}/systemctl" start -- danted.service
fi
"""

    def wizard(self, run: int, phase: str, proto: str) -> subprocess.CompletedProcess[str]:
        env = {"PATH": f"{self.bin}:/usr/bin:/bin", "HOME": str(self.tmp), "LANG": "C.UTF-8", "VPN_BOT_WIZARD_SELFTEST": "1",
               "VPN_BOT_WIZARD_ROOT": str(self.root), "VPN_BOT_WIZARD_SELFTEST_BIN": str(self.bin)}
        return subprocess.run([sys.executable, "-I", str(LAUNCHER), "run", "--mode", "protoback", "--run", str(run), "--phase", phase,
                               "--param", f"proto={proto}"], env=env, capture_output=True, text=True, timeout=110, check=False)

    def events(self, run: int) -> list[dict[str, Any]]:
        path = self.p(f"var/lib/vpn-bot-wizard/{run}.status")
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def said(self, run: int) -> str:
        return "\n".join(str(e.get("text")) for e in self.events(run) if e["event"] in ("plan", "result"))

    def outcome(self, run: int) -> str:
        return next(str(e.get("outcome")) for e in reversed(self.events(run)) if e["event"] == "finished")

    def steps(self, run: int) -> dict[str, str]:
        return next(dict(e["steps"]) for e in reversed(self.events(run)) if e["event"] == "steps")

    def remove(self, proto: str) -> dict[str, Any]:
        proc, report = self.apply(proto)
        assert proc.returncode == 0 and report["ok"], proc.stdout + proc.stderr
        return report

    def back(self, proto: str, run: int = 1) -> str:
        assert self.wizard(run, "plan", proto).returncode == 0, self.said(run)
        self.wizard(run, "execute", proto)
        return self.outcome(run)

    def stand(self) -> dict[str, Any]:
        """The host without the wizard's own files."""
        found = self.snapshot()
        found["tree"] = {rel: value for rel, value in found["tree"].items()
                         if not rel.startswith(("var/lib", "var/log", "run", MARKERS)) and rel not in ("etc/vpn-bot", "var/backups/vpn-bot")}
        return found


@pytest.fixture
def host(tmp_path: Path) -> BackHost:
    return BackHost(tmp_path)


@pytest.mark.parametrize("proto", list(BUILDERS))
def test_a_removed_protocol_comes_back_as_it_was(host: BackHost, proto: str) -> None:
    BUILDERS[proto](host)
    before = host.stand()
    host.remove(proto)
    gone = host.stand()
    assert gone != before
    assert host.wizard(1, "plan", proto).returncode == 0, host.said(1)
    assert host.stand() == gone, "the plan changed the server"
    assert set(host.steps(1).values()) == {"wait"}
    assert host.wizard(1, "execute", proto).returncode == 0, host.said(1)
    assert host.outcome(1) == "succeeded" and set(host.steps(1).values()) == {"ok"}
    after = host.stand()
    assert after["units"] == before["units"]
    assert after["passwd"] == before["passwd"] and after["group"] == before["group"] and after["pkgs"] == before["pkgs"]
    assert after["tree"] == before["tree"]
    assert not host.p(f"{MARKERS}/{proto}").exists() and list(host.p(BACKUPS).glob("*.tar.gz")), "the backup is kept"
    assert any(call.startswith("systemctl try-restart --no-block vpn-bot.service") for call in host.calls_of("systemctl"))


@pytest.mark.parametrize(("fresh", "words"), [("new cert\n", ""), (None, "no valid certificate"), ("expired\n", "no valid certificate")],
                         ids=["renewed_meanwhile", "nothing_newer", "expired_too"])
def test_hysteria2_comes_back_with_the_certificate_of_today(host: BackHost, fresh: str | None, words: str) -> None:
    BUILDERS["hysteria2"](host)
    host.put("etc/hysteria/cert.pem", "expired since\n")
    host.remove("hysteria2")
    if fresh is not None:
        host.flag("new_cert", fresh)
    assert host.back("hysteria2") == "succeeded", host.said(1)
    assert host.p("etc/hysteria/cert.pem").read_text(encoding="utf-8") == (fresh or "expired since\n")
    assert words in host.said(1) and ("certificate" in host.said(1)) == bool(words)
    assert host.unit_state("hysteria-server.service")["active"] == "active"


@pytest.mark.parametrize("half", [False, True], ids=["removed", "removed_half_way"])
def test_a_check_that_is_cut_off_leaves_the_removal_on_record(host: BackHost, half: bool) -> None:
    """The certificate's helper may wait longer than the check has: the return can be tried again then."""
    BUILDERS["hysteria2"](host)
    before = host.stand()
    host.remove("hysteria2")
    marker, pending = host.p(f"{MARKERS}/hysteria2"), host.p(f"{BACKUPS}/hysteria2.pending")
    if half:
        pending.write_bytes(marker.read_bytes())
        pending.chmod(0o600)
        marker.unlink()
    records = {path: (path.read_bytes(), path.stat().st_mode) for path in (marker, pending) if path.exists()}
    gone = host.stand()
    host.flag("kill_check")
    assert host.back("hysteria2") == "rolled_back", host.said(1)
    assert host.stand() == gone and {path: (path.read_bytes(), path.stat().st_mode) for path in (marker, pending) if path.exists()} == records
    (host.st / "kill_check").unlink()
    assert host.back("hysteria2", run=2) == "succeeded", host.said(2)
    assert host.stand()["tree"] == before["tree"] and not marker.exists() and not pending.exists()


def test_a_stopped_hysteria2_gets_its_certificate_and_stays_stopped(host: BackHost) -> None:
    BUILDERS["hysteria2"](host)
    host.unit("hysteria-server.service", active="inactive", filestate="disabled", wants=False)
    host.p("etc/systemd/system/multi-user.target.wants/hysteria-server.service").unlink(missing_ok=True)
    host.remove("hysteria2")
    host.flag("new_cert", "new cert\n")
    assert host.back("hysteria2") == "succeeded", host.said(1)
    assert host.p("etc/hysteria/cert.pem").read_text(encoding="utf-8") == "new cert\n"
    assert host.unit_state("hysteria-server.service")["active"] == "inactive"


@pytest.mark.parametrize("policy", [None, "#!/bin/sh\nexit 0\n"], ids=["none_there", "its_own_there"])
@pytest.mark.parametrize(("active", "filestate"), [("inactive", "disabled"), ("active", "disabled"), ("active", "enabled")])
def test_a_package_does_not_decide_what_runs(host: BackHost, active: str, filestate: str, policy: str | None) -> None:
    BUILDERS["socks5"](host)
    fragment = "/usr/lib/systemd/system/danted.service"
    host.p("etc/systemd/system/multi-user.target.wants/danted.service").unlink()
    host.unit("danted.service", active=active, filestate=filestate, fragment=fragment)
    if policy is not None:
        host.put("usr/sbin/policy-rc.d", policy, 0o755)
    host.remove("socks5")
    apt = host.bin / "apt-get"
    apt.write_text(apt.read_text(encoding="utf-8").replace("  exit 0 ;;\nesac", host.stub_package + "  exit 0 ;;\nesac"), encoding="utf-8")
    assert "policy-rc.d" in apt.read_text(encoding="utf-8")
    assert host.back("socks5") == "succeeded", host.said(1)
    state = host.unit_state("danted.service")
    assert (state["active"], state["filestate"]) == (active, filestate)
    if active == "inactive":   # it did not even run in between, or was stopped again
        assert ("systemctl stop -- danted.service" in host.calls_of("systemctl")) == (policy is not None)
    there = host.p("usr/sbin/policy-rc.d")
    assert (there.read_text(encoding="utf-8") if there.exists() else None) == policy


def test_only_its_own_line_of_env_goes_back(host: BackHost) -> None:
    BUILDERS["socks5"](host)
    host.remove("socks5")
    env = host.p("opt/vpn-service/.env")
    env.write_text(env.read_text(encoding="utf-8") + "WEEKLY_REPORT_HOUR=9\n", encoding="utf-8")
    assert "SOCKS5_ENABLED=true" not in env.read_text(encoding="utf-8")
    assert host.back("socks5") == "succeeded", host.said(1)
    text = env.read_text(encoding="utf-8")
    assert "SOCKS5_ENABLED=true" in text and text.endswith("WEEKLY_REPORT_HOUR=9\n") and "BOT_TOKEN=x" in text


def test_what_a_removal_left_half_way_goes_back(host: BackHost) -> None:
    """The step failed and its own rollback did not finish: no marker, but the record beside the backups."""
    BUILDERS["xray"](host)
    before = host.stand()
    host.flag("fail_systemctl_start_xray.service", "once")
    proc, report = host.apply("xray", fail="files")
    assert proc.returncode != 0 and report["rollback_errors"], report
    assert host.p(f"{BACKUPS}/xray.pending").is_file() and not host.p(f"{MARKERS}/xray").exists()
    assert host.back("xray") == "succeeded", host.said(1)
    after = host.stand()
    assert after["units"] == before["units"] and after["tree"] == before["tree"]
    assert not host.p(f"{BACKUPS}/xray.pending").exists()


def test_a_removal_that_rolled_itself_back_leaves_nothing_to_return(host: BackHost) -> None:
    BUILDERS["xray"](host)
    proc, _ = host.apply("xray", fail="files")
    assert proc.returncode == EXIT_ROLLED_BACK
    assert not host.p(f"{BACKUPS}/xray.pending").exists()
    assert host.wizard(1, "plan", "xray").returncode != 0
    assert "did not remove this protocol" in host.said(1)


def test_a_log_that_is_there_stays(host: BackHost) -> None:
    """A service has written to it since, and a large one is not copied for the way back either."""
    BUILDERS["xray"](host)
    host.remove("xray")
    log = host.p("var/log/xray/access.log")
    log.parent.mkdir()
    log.write_text("since\n", encoding="utf-8")
    assert host.back("xray") == "succeeded", host.said(1)
    assert log.read_text(encoding="utf-8") == "since\n"
    assert host.p("var/log/xray/error.log").read_text(encoding="utf-8") == "e\n"
    assert not list(host.p("var/backups/vpn-bot").rglob("backup-*.tar.gz"))


@pytest.mark.parametrize(("unit", "words"), [
    ("vpn-bot-subscription.service", "vpn-bot-subscription did not restart"), ("--no-block", "the bot did not restart"),
], ids=["subscription", "bot"])
def test_a_reader_of_env_that_did_not_restart_is_named(host: BackHost, unit: str, words: str) -> None:
    BUILDERS["xray"](host)
    host.remove("xray")
    host.flag(f"fail_systemctl_try-restart_{unit}")
    assert host.back("xray") == "succeeded", host.said(1)
    assert "The protocol is back" in host.said(1) and host.said(1).count("did not restart") == 1 and words in host.said(1)


@pytest.mark.parametrize("harm", ["bytes", "gone", "elsewhere"])
def test_a_backup_that_is_not_the_removals_is_refused(host: BackHost, harm: str) -> None:
    BUILDERS["xray"](host)
    report = host.remove("xray")
    archive = host.p(report["backup"])
    if harm == "bytes":
        with archive.open("ab") as fh:
            fh.write(b"\0")
    elif harm == "gone":
        archive.unlink()
    else:
        marker = host.p(f"{MARKERS}/xray")
        marker.write_text(json.dumps({**json.loads(marker.read_text(encoding="utf-8")), "backup": "/tmp/xray-20261105T100000Z.tar.gz"}), encoding="utf-8")
    gone = host.stand()
    assert host.wizard(1, "plan", "xray").returncode != 0
    assert "Nothing was changed" in host.said(1) and host.stand() == gone


def test_a_backup_replaced_after_the_plan_is_refused(host: BackHost) -> None:
    BUILDERS["xray"](host)
    report = host.remove("xray")
    gone = host.stand()
    assert host.wizard(1, "plan", "xray").returncode == 0
    with host.p(report["backup"]).open("ab") as fh:
        fh.write(b"\0")
    assert host.wizard(1, "execute", "xray").returncode != 0
    assert host.outcome(1) == "rolled_back" and host.stand() == gone


@pytest.mark.parametrize(("proto", "flag"), [
    ("xray", "fail_tar"), ("xray", "fail_systemctl_start_xray.service"), ("socks5", "fail_apt_install"), ("socks5", "half_apt_install"),
], ids=["files", "service", "package", "half_a_package"])
def test_a_return_that_fails_leaves_the_protocol_removed(host: BackHost, proto: str, flag: str) -> None:
    BUILDERS[proto](host)
    host.remove(proto)
    gone = host.stand()
    assert host.wizard(1, "plan", proto).returncode == 0
    host.flag(flag)
    assert host.wizard(1, "execute", proto).returncode != 0
    assert host.outcome(1) == "rolled_back", host.said(1)
    after = host.stand()
    assert after["tree"] == gone["tree"] and after["passwd"] == gone["passwd"] and after["pkgs"] == gone["pkgs"]
    assert {u: s.get("active") for u, s in after["units"].items()} == {u: s.get("active") for u, s in gone["units"].items()}
    assert host.p(f"{MARKERS}/{proto}").is_file(), "it can be tried again"
    host.st.joinpath(flag).unlink()
    assert host.back(proto, run=2) == "succeeded", host.said(2)


@pytest.mark.parametrize(("proto", "mode", "warned"), [
    ("mtproto", None, True), ("mtproto", "static", True), ("mtproto", "managed", False), ("socks5", None, False),
], ids=["static_by_default", "static", "managed", "another_protocol"])
def test_the_plan_says_that_a_shared_secret_comes_back(host: BackHost, proto: str, mode: str | None, warned: bool) -> None:
    """In static mode a removal revokes nobody: the old link works again with the proxy."""
    BUILDERS[proto](host)
    env = host.p("opt/vpn-service/.env")
    if mode is not None:
        env.write_text(env.read_text(encoding="utf-8") + f"MTPROTO_MODE={mode}\n", encoding="utf-8")
    host.remove(proto)
    assert host.wizard(1, "plan", proto).returncode == 0, host.said(1)
    assert ("whoever kept the old link gets in again" in host.said(1)) == warned


def test_a_number_taken_by_another_account_stops_it(host: BackHost) -> None:
    BUILDERS["mtproto"](host)
    host.remove("mtproto")
    host.passwd = [*(host.st / "passwd").read_text(encoding="utf-8").splitlines(), "newcomer:x:999:999::/nonexistent:/usr/sbin/nologin"]
    host._flush_accounts()
    assert host.back("mtproto") == "rolled_back"
    assert "its number belongs to newcomer now" in host.said(1)


def test_a_password_hash_stays_out_of_argv_and_the_log(host: BackHost) -> None:
    BUILDERS["socks5"](host)
    host.remove("socks5")
    assert host.back("socks5") == "succeeded"
    shadow = (host.st / "shadow").read_text(encoding="utf-8")
    assert "vpn_socks_543375855_6f32b9b9:$6$salt$hash988:" in shadow
    assert "chpasswd -e" in host.calls.read_text(encoding="utf-8").splitlines(), "the hash is not in argv"
    for path in host.p("var/log").rglob("*"):
        assert not path.is_file() or "$6$salt" not in path.read_text(encoding="utf-8", errors="replace"), path


def test_the_helper_is_executable() -> None:
    assert os.access(LAUNCHER.parent / "vpn-bot-wizard-protoback", os.X_OK)
