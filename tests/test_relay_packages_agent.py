"""The relay agent's OS packages requests (docs/packages.md, docs/relay.md) — `pkg-check`,
`pkg-upgrade`, `pkg-status` — run on the shipped agent with its commands as stubs
(tests/test_vpn_relay_agent.py); the engine (/usr/local/sbin/vpn-pkg-update) is a stub too: its
own behaviour is tests/test_pkg_update_engine.py's.

* `pkg-upgrade` asks THE network check first (PR-3's scripts/vpn-relay-netcheck): ``dns`` /
  ``egress`` refuse it with the reason `update` gives, before the engine is asked anything.
* A relay update running refuses it (``busy``); the engine's own refusal (the dpkg lock …) is
  passed on as ``refused``.
* `status` carries the daily check's few facts and vpn-pkg-check.timer.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from test_relay_net_update import NETCHECK, _net
from test_vpn_relay_agent import Host, agent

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
        ("pkg-status", {}),
    ],
)
def test_the_requests_are_on_the_whitelist(raw: str, args: dict[str, str]) -> None:
    name, parsed = agent.parse_request(raw)
    assert name == raw.split(" ", 1)[0]
    assert {k: v for k, v in parsed.items() if v is not None} == args


@pytest.mark.parametrize("raw", [
    "pkg-upgrade", "pkg-upgrade scope=dist-upgrade", "pkg-upgrade scope=all;id", "pkg-upgrade scope=all extra=1",
    "pkg-check refresh=2", "pkg-check refresh=1 x", "pkg-check refresh=", "pkg-status now", "pkg-upgrade scope=$(id)",
])
def test_anything_else_is_refused(raw: str) -> None:
    with pytest.raises(agent.Refused):
        agent.parse_request(raw)


@pytest.mark.parametrize("request_", ["pkg-check", "pkg-upgrade scope=security", "pkg-status"])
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
        "reboot_reasons": ["glibc"], "reboot_blocked": False,
    }
    assert payload["units"]["vpn-pkg-check.timer"] == "active"
    assert "packages" not in json.dumps(payload["packages"]), "the list itself stays on the relay"


def test_status_before_the_first_check(host: Host) -> None:
    _with(host)
    rc, payload = host.run("status")
    assert rc == 0 and payload["packages"] == {}
