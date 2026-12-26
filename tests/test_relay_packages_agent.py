"""The relay agent's OS packages requests (docs/packages.md, docs/relay.md) — `pkg-check`,
`pkg-upgrade`, `pkg-status` — run on the shipped agent with its commands as stubs
(tests/test_vpn_relay_agent.py); the engine (/usr/local/sbin/vpn-pkg-update) is a stub too: its
own behaviour is tests/test_pkg_update_engine.py's.

* `pkg-upgrade` asks THE network check first (PR-3's scripts/vpn-relay-netcheck): ``dns`` /
  ``egress`` refuse it with the reason `update` gives, before the engine is asked anything.
* A relay update running refuses it (``busy``); the engine's own refusal (the dpkg lock …) is
  passed on as ``refused``.
* `status` carries the daily check's few facts and vpn-pkg-check.timer.
* `pkg-security` (agent 20): who installs the security updates, through the real
  scripts/vpn-pkg-security; the state is in the summary; `uninstall` gives them back to Ubuntu.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
from test_relay_net_update import NETCHECK, _net
from test_vpn_relay_agent import Host, _installed, agent

pytestmark = pytest.mark.timeout(60)

ENGINE = "vpn-pkg-update"
CHECK = {
    "v": 1, "checked_at": 1765000000, "ok": True, "error": "", "refreshed": True,
    "sources_broken": [{"source": "https://packagecloud.io/ookla/speedtest-cli/ubuntu jammy", "reason": "403"}],
    "update": {"rc": 100, "reached": 2, "ok": True, "error": ""},
    "packages": [{"name": "openssl", "from": "1", "to": "2", "security": True, "kernel": False, "archive": "x"}],
    "counts": {"security": 1, "kernel": 0, "other": 0, "kernel_security": 0}, "digest": "0123456789abcdef",
    "kept_back": [], "held": [], "preflight": [],
    "unattended": {"installed": True, "enabled": True, "last_run": "", "runs": []},
    "reboot": {"required": True, "packages": ["libc6"], "reasons": ["glibc"]},
    "kernel": {"running": "5.15.0-130-generic", "newest": "5.15.0-130-generic", "new": False, "awg_used": False,
               "dkms": "", "reboot_blocked": False, "why": ""},
}


@pytest.fixture
def host(tmp_path: Path) -> Host:
    h = Host(tmp_path)
    h.pair(paired=True)
    return h


def _with(host: Host, *, net: dict[str, Any] | None = None, engine: str | None = None, updating: bool = False) -> None:
    """The engine answering *engine* (a bash body; None: its default answers), the network
    check *net* (None: ok), vpn-relay-update.service active when *updating*."""
    original = host.stubs
    net = net if net is not None else _net("ok")
    body = engine if engine is not None else (
        'case "$1" in\n'
        f"  start) echo '{{\"started_at\": 1765000500, \"scope\": \"'\"$3\"'\"}}' ;;\n"
        f"  check) echo '{json.dumps(CHECK)}' ;;\n"
        "  status) echo '{\"run\": {\"state\": \"running\", \"step\": \"upgrade\", \"done\": 3, \"planned\": 9}, "
        "\"unit\": \"active\"}' ;;\n"
        "esac\n"
    )

    def stubs() -> None:
        original()
        code = {"ok": 0, "dns": 3, "egress": 4}.get(str(net.get("result")), 0)
        host.stub(NETCHECK, f"cat <<'EOF'\n{json.dumps(net)}\nEOF\nexit {code}\n")
        host.stub(ENGINE, body)
        host.stub("systemctl", (
            'case "$*" in\n'
            f'  "is-active vpn-relay-update.service") echo {"active" if updating else "inactive"} ;;\n'
            "  is-active*) echo active ;;\n"
            "esac\nexit 0\n"
        ))

    host.stubs = stubs  # type: ignore[method-assign]


def engine_calls(host: Host) -> list[str]:
    return [c for c in host.calls() if c.split(" ", 1)[0] == ENGINE]


@pytest.mark.parametrize(
    ("raw", "args"),
    [
        ("pkg-check", {}),
        ("pkg-check refresh=1", {"refresh": "1"}),
        ("pkg-check refresh=0", {"refresh": "0"}),
        ("pkg-upgrade scope=security", {"scope": "security"}),
        ("pkg-upgrade scope=all", {"scope": "all"}),
        ("pkg-upgrade scope=all repair=1", {"scope": "all", "repair": "1"}),
        ("pkg-upgrade scope=all repair=1 remove=0123456789abcdef", {"scope": "all", "repair": "1", "remove": "0123456789abcdef"}),
        ("pkg-upgrade scope=nored risk=curl:r,libssl3:y", {"scope": "nored", "risk": "curl:r,libssl3:y"}),
        ("pkg-upgrade scope=green repair=1 risk=-", {"scope": "green", "repair": "1", "risk": "-"}),
        ("pkg-check risk=g++:g", {"risk": "g++:g"}),
        ("pkg-plan scope=green", {"scope": "green"}),
        ("pkg-plan scope=security risk=netplan.io:r", {"scope": "security", "risk": "netplan.io:r"}),
        ("pkg-status", {}),
        ("pkg-upgrade scope=security-nored risk=-", {"scope": "security-nored", "risk": "-"}),
        ("pkg-security owner=bot choice=1766000000", {"owner": "bot", "choice": "1766000000"}),
    ],
)
def test_the_requests_are_on_the_whitelist(raw: str, args: dict[str, str]) -> None:
    name, parsed = agent.parse_request(raw)
    assert name == raw.split(" ", 1)[0]
    assert {k: v for k, v in parsed.items() if v is not None} == args


@pytest.mark.parametrize("raw", [
    "pkg-upgrade", "pkg-upgrade scope=dist-upgrade", "pkg-upgrade scope=all;id", "pkg-upgrade scope=all extra=1",
    "pkg-check refresh=2", "pkg-check refresh=1 x", "pkg-check refresh=", "pkg-status now", "pkg-upgrade scope=$(id)",
    "pkg-upgrade scope=all repair=0", "pkg-upgrade repair=1", "pkg-upgrade scope=all repair=1;id",
    "pkg-security", "pkg-security owner=bot", "pkg-security owner=bot choice=", "pkg-security owner=root choice=1", "pkg-security choice=1 owner=bot",
    "pkg-plan", "pkg-plan scope=red", "pkg-plan scope=all repair=1", "pkg-plan scope=all risk=curl", "pkg-plan scope=all risk=curl:x",
    "pkg-check risk=", "pkg-check risk=curl:r;id", "pkg-check risk=$(id):r", "pkg-upgrade risk=curl:r", "pkg-upgrade scope=all risk=CURL:r",
])
def test_anything_else_is_refused(raw: str) -> None:
    with pytest.raises(agent.Refused):
        agent.parse_request(raw)


@pytest.mark.parametrize("request_", ["pkg-check", "pkg-plan scope=all", "pkg-upgrade scope=security", "pkg-status"])
def test_the_requests_need_the_pairing(tmp_path: Path, request_: str) -> None:
    host = Host(tmp_path)
    host.pair(paired=False)
    _with(host)
    rc, _ = host.run(request_)
    assert rc == 3 and engine_calls(host) == []


@pytest.mark.parametrize("result", ["dns", "egress"])
def test_an_upgrade_on_a_relay_without_dns_or_egress_is_refused_before_anything(host: Host, result: str) -> None:
    _with(host, net=_net(result))
    rc, payload = host.run("pkg-upgrade scope=security")
    assert rc == 4, payload
    assert payload["refused"] == result and payload["net"]["result"] == result
    assert "nothing was changed" in payload["error"]
    assert engine_calls(host) == [], "refused before the engine is asked"


def test_an_upgrade_while_the_relay_updates_is_refused(host: Host) -> None:
    _with(host, updating=True)
    rc, payload = host.run("pkg-upgrade scope=all")
    assert rc == 4 and payload["refused"] == "busy"
    assert engine_calls(host) == []


def test_an_upgrade_starts_the_engines_unit(host: Host) -> None:
    _with(host)
    rc, payload = host.run("pkg-upgrade scope=security")
    assert rc == 0, payload
    assert payload["started"] == {"started_at": 1765000500, "scope": "security"}
    assert engine_calls(host) == [f"{ENGINE} start --scope security"]


def test_the_engines_refusal_is_passed_on(host: Host) -> None:
    _with(host, engine=(
        "echo '{\"refused\": \"dpkg_lock\", \"message\": \"a package manager runs now (unattended-upgr)\"}'\nexit 3\n"
    ))
    rc, payload = host.run("pkg-upgrade scope=all")
    assert rc == 4
    assert payload["refused"] == "dpkg_lock" and "unattended-upgr" in payload["error"]


def test_an_engine_that_is_not_installed_fails_with_a_reason(host: Host) -> None:
    original = host.stubs

    def stubs() -> None:
        original()
        host.stub(NETCHECK, f"cat <<'EOF'\n{json.dumps(_net('ok'))}\nEOF\nexit 0\n")
        host.stub("systemctl", 'case "$*" in "is-active vpn-relay-update.service") echo inactive ;; esac\nexit 0\n')
        (host.bin / ENGINE).unlink(missing_ok=True)

    host.stubs = stubs  # type: ignore[method-assign]
    rc, payload = host.run("pkg-upgrade scope=all")
    assert rc == 4 and payload["refused"] == "failed"


def test_check_without_refresh_reads_the_daily_check(host: Host) -> None:
    _with(host)
    rc, payload = host.run("pkg-check")
    assert rc == 0 and payload["packages"] == {}
    target = host.root / "var/lib/vpn-pkg-update/check.json"
    target.parent.mkdir(parents=True)
    target.write_text(json.dumps(CHECK), encoding="utf-8")
    rc, payload = host.run("pkg-check")
    assert rc == 0 and payload["packages"]["digest"] == "0123456789abcdef"
    assert engine_calls(host) == []


def test_check_with_refresh_runs_the_engine(host: Host) -> None:
    _with(host)
    rc, payload = host.run("pkg-check refresh=1")
    assert rc == 0, payload
    assert payload["packages"]["counts"]["security"] == 1
    assert engine_calls(host) == [f"{ENGINE} check --refresh --out /var/lib/vpn-pkg-update/check.json"]


def test_the_labels_go_to_the_engine(host: Host) -> None:
    """The admin's labels travel with each request; without them the relay keeps the ones it has."""
    _with(host)
    assert host.run("pkg-upgrade scope=nored risk=curl:r")[0] == 0
    assert host.run("pkg-check refresh=1 risk=-")[0] == 0
    assert host.run("pkg-check risk=curl:y")[0] == 0
    calls = engine_calls(host)
    assert calls[0] == f"{ENGINE} start --scope nored --risk curl:r"
    assert "--refresh" in calls[1] and calls[1].endswith("--risk -")
    assert "--relabel" in calls[2] and "--refresh" not in calls[2] and calls[2].endswith("--risk curl:y"), "no apt: the list is only labelled anew"


def test_a_plan_installs_nothing(host: Host) -> None:
    plan = {"v": 1, "scope": "green", "ok": True, "packages": [], "count": 0}
    _with(host, engine=f"echo {json.dumps(json.dumps(plan))}\n")
    rc, payload = host.run("pkg-plan scope=green risk=curl:r")
    assert rc == 0 and payload["plan"]["scope"] == "green"
    (call,) = engine_calls(host)
    assert call.startswith(f"{ENGINE} plan --scope green") and "start" not in call and "--risk curl:r" in call


def test_a_check_that_says_nothing_usable_fails(host: Host) -> None:
    _with(host, engine="echo 'Traceback …' >&2\nexit 1\n")
    rc, payload = host.run("pkg-check refresh=1")
    assert rc == 4 and "said nothing usable" in payload["error"]


def test_status_of_the_upgrade(host: Host) -> None:
    _with(host)
    rc, payload = host.run("pkg-status")
    assert rc == 0, payload
    assert payload["unit"] == "active" and payload["run"]["step"] == "upgrade" and payload["run"]["done"] == 3


def test_status_carries_the_packages_summary_and_the_timer(host: Host) -> None:
    _with(host)
    target = host.root / "var/lib/vpn-pkg-update/check.json"
    target.parent.mkdir(parents=True)
    target.write_text(json.dumps(CHECK), encoding="utf-8")
    rc, payload = host.run("status")
    assert rc == 0, payload
    assert payload["packages"] == {
        "checked_at": 1765000000, "ok": True, "counts": {"security": 1, "kernel": 0, "other": 0, "kernel_security": 0},
        "digest": "0123456789abcdef", "sources_broken": 1, "unattended": True, "reboot_required": True,
        "reboot_reasons": ["glibc"], "reboot_blocked": False, "repair": False, "repair_scope": "security",
    }
    assert payload["units"]["vpn-pkg-check.timer"] == "active"
    assert "packages" not in json.dumps(payload["packages"]), "the list itself stays on the relay"


def test_the_summary_has_the_labels_counts(host: Host) -> None:
    _with(host)
    target = host.root / "var/lib/vpn-pkg-update/check.json"
    target.parent.mkdir(parents=True)
    target.write_text(json.dumps({**CHECK, "risks": {"red": 2, "yellow": 1, "green": 0, "x": 5}}), encoding="utf-8")
    rc, payload = host.run("status")
    assert rc == 0 and payload["packages"]["risks"] == {"red": 2, "yellow": 1, "green": 0}


def test_status_before_the_first_check(host: Host) -> None:
    _with(host)
    rc, payload = host.run("status")
    assert rc == 0 and payload["packages"] == {}


def test_a_repair_is_the_engines_repair(host: Host) -> None:
    _with(host)
    assert host.run("pkg-upgrade scope=all repair=1")[0] == 0
    assert engine_calls(host) == [f"{ENGINE} start --scope all --repair"]
    assert host.run("pkg-upgrade scope=all repair=1 remove=0123456789abcdef risk=-")[0] == 0
    assert engine_calls(host)[-1] == f"{ENGINE} start --scope all --repair --remove 0123456789abcdef --risk -"


def test_a_conflict_of_the_packages_is_something_to_repair(host: Host) -> None:
    _with(host)
    kept = host.root / "var/lib/vpn-pkg-update/check.json"
    kept.parent.mkdir(parents=True, exist_ok=True)
    kept.write_text(json.dumps(
        {**CHECK, "repair": {"audit": False, "conflict": True, "interrupted": "", "scope": "security"}}), encoding="utf-8")
    assert host.run("status")[1]["packages"]["repair"] is True


def test_status_of_a_broken_upgrade_says_why(host: Host) -> None:
    said = {"run": {"state": "running", "step": "upgrade"}, "unit": "inactive", "alive": False,
            "end": {"result": "oom-kill", "line": "Failed with result 'oom-kill'.", "more": "x"}}
    _with(host, engine=f"echo {json.dumps(json.dumps(said))}\n")
    rc, payload = host.run("pkg-status")
    assert rc == 0 and payload["alive"] is False
    assert payload["end"] == {"result": "oom-kill", "line": "Failed with result 'oom-kill'."}


@pytest.mark.parametrize(("run", "alive", "repair"), [
    pytest.param({"state": "running", "scope": "all", "pid": 4242}, False, "all", id="killed"),
    pytest.param({"state": "running", "scope": "all", "pid": 4242}, True, "", id="still_runs"),
    pytest.param({"state": "failed", "reason": "crashed", "scope": "security"}, False, "security", id="crashed"),
    pytest.param({"state": "failed", "reason": "apt_failed", "scope": "all"}, False, "", id="an_ordinary_failure"),
    pytest.param({"state": "ok", "scope": "all"}, False, "", id="ended_well"),
])
def test_the_summary_says_whether_there_is_something_to_finish(host: Host, run: dict[str, Any], alive: bool, repair: str) -> None:
    """Read from run.json as it is now: a killed run could not make its check again."""
    _with(host)
    state = host.root / "var/lib/vpn-pkg-update"
    state.mkdir(parents=True)
    (state / "check.json").write_text(json.dumps(CHECK), encoding="utf-8")
    (state / "run.json").write_text(json.dumps(run), encoding="utf-8")
    (state / "reboot-skip.json").write_text(
        json.dumps({"at": 1765000900, "reasons": [{"key": "interrupted", "text": "x"}]}), encoding="utf-8")
    if alive:
        (host.root / "proc/4242").mkdir(parents=True)
        (host.root / "proc/4242/cmdline").write_text("/usr/bin/python3\0/usr/local/sbin/vpn-pkg-update\0run", encoding="utf-8")
    summary = host.run("status")[1]["packages"]
    assert summary["repair"] is bool(repair) and summary["repair_scope"] == (repair or "security")
    assert summary["reboot_skip"] == {"at": 1765000900, "keys": ["interrupted"]}


# ── who installs the security updates (agent 20) ─────────────────────────────
CONF = "etc/apt/apt.conf.d/99vpn-bot-security"
SECURITY = "vpn-pkg-security"


def _switch(host: Host) -> None:
    """The real scripts/vpn-pkg-security over the relay's fake root; apt reads its file."""
    _with(host)
    original = host.stubs
    helper = Path(__file__).resolve().parents[1] / "scripts" / SECURITY

    def stubs() -> None:
        original()
        host.stub("apt-config", f'[[ -s "{host.root}/{CONF}" ]] && [[ ! -e "{host.tmp}/beaten" ]] && echo "UU=\'0\'" || echo "UU=\'1\'"\n')
        host.stub(SECURITY, f'PATH="{host.bin}:$PATH" VPN_PKG_UPDATE_SELFTEST=1 VPN_PKG_UPDATE_ROOT="{host.root}" '
                            f'exec "{sys.executable}" -I "{helper}" "$@"\n')

    host.stubs = stubs  # type: ignore[method-assign]
    (host.root / "usr/bin").mkdir(parents=True, exist_ok=True)
    (host.root / "usr/bin/unattended-upgrade").write_text("", encoding="utf-8")
    state = host.root / "var/lib/vpn-pkg-update"
    state.mkdir(parents=True)
    (state / "check.json").write_text(json.dumps({**CHECK, "security_risks": {"red": 1, "green": 2, "x": 3}}), encoding="utf-8")


def test_the_relay_changes_who_installs_and_says_so(host: Host) -> None:
    _switch(host)
    rc, payload = host.run("status")
    assert rc == 0 and "security" not in payload["packages"], "nobody has chosen here"
    assert payload["packages"]["security_risks"] == {"red": 1, "yellow": 0, "green": 2}
    assert payload["units"]["vpn-pkg-security.timer"] == "active"

    rc, payload = host.run("pkg-security owner=bot choice=1766000000")
    assert rc == 0, payload
    said = payload["packages"]
    assert (said["security"]["owner"], said["security"]["choice"], said["security"]["enabled"]) == ("bot", 1766000000, False)
    assert said["unattended"] is False and said["checked_at"] == CHECK["checked_at"], "newer than the check it stands beside"
    assert (host.root / CONF).exists()
    assert host.run("status")[1]["packages"] == said

    rc, payload = host.run("pkg-security owner=ubuntu choice=1766000100")
    assert rc == 0 and payload["packages"]["unattended"] is True and not (host.root / CONF).exists()


def test_a_change_without_effect_is_refused_with_its_reason(host: Host) -> None:
    _switch(host)
    (host.tmp / "beaten").write_text("", encoding="utf-8")
    rc, payload = host.run("pkg-security owner=bot choice=1766000000")
    assert rc == 4 and payload["error_msg"] == "security_choice_not_effective"
    assert not (host.root / CONF).exists()


def test_who_installs_needs_the_pairing(tmp_path: Path) -> None:
    host = Host(tmp_path)
    host.pair(paired=False)
    _switch(host)
    assert host.run("pkg-security owner=bot choice=1766000000")[0] == 3 and not (host.root / CONF).exists()


def test_a_removed_relay_gives_them_back_to_ubuntu(host: Host) -> None:
    _installed(host, created_app_dir=True)
    _switch(host)
    assert host.run("pkg-security owner=bot choice=4000000000")[0] == 0, "a clock ahead of the relay's"
    rc, payload = host.run("uninstall")
    assert rc == 0, payload
    assert not (host.root / CONF).exists()
    assert "the security updates are Ubuntu's again" in payload["uninstall"]["steps"]


def test_a_removed_relay_gives_them_back_without_the_helper(host: Host) -> None:
    _installed(host, created_app_dir=True)
    _switch(host)
    assert host.run("pkg-security owner=bot choice=1766000000")[0] == 0 and (host.root / CONF).exists()
    (host.bin / "vpn-pkg-security").write_text("#!/bin/bash\nexit 1\n", encoding="utf-8")
    rc, payload = host.run("uninstall")
    assert rc == 0 and not (host.root / CONF).exists() and "the security updates are Ubuntu's again" in payload["uninstall"]["steps"]


def test_a_damaged_state_is_no_choice(host: Host) -> None:
    _switch(host)
    for raw in ("{", "[]", '{"at": "x"}', '{"at": 5, "owner": 7, "names": 3, "choice": -1}'):
        (host.root / "var/lib/vpn-pkg-update/security.json").write_text(raw, encoding="utf-8")
        rc, payload = host.run("status")
        assert rc == 0 and payload["packages"].get("security", {"owner": "ubuntu"})["owner"] == "ubuntu"
