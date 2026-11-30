"""scripts/vpn-bot-domain-stats — the SNI of Xray's XHTTP clients per day, from a log fixture.

The fixture is what Xray v25 writes at loglevel info on the VLESS inbound's fallback path
(`realName = <sni>`, docs/domain-change.md), mixed with the lines of every other path, in
the live error.log and its newest rotated copy. VPN_BOT_DOMAIN_STATS_SELFTEST=1 + --root:
nothing on the host the suite runs on is read.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "scripts" / "vpn-bot-domain-stats"

LIVE = """2026/11/30 00:00:01.000001 [Info] [111] proxy/vless/inbound: firstLen = 517
2026/11/30 00:00:01.000002 [Info] [111] proxy/vless/inbound: fallback starts > proxy/vless/encoding: invalid request version
2026/11/30 00:00:01.000003 [Info] [111] proxy/vless/inbound: realName = vpn.example.org
2026/11/30 00:00:01.000004 [Info] [111] proxy/vless/inbound: realAlpn = h2
2026/11/30 08:12:00.123456 [Info] [222] proxy/vless/inbound: realName = edge.example.org
2026/11/30 08:13:00.123456 [Info] [223] proxy/vless/inbound: realName = EDGE.example.org.
2026/11/30 09:00:00.000000 [Info] [224] proxy/vless/inbound: received request for tcp:www.google.com:443
2026/11/30 09:01:00.000000 [Warning] [225] app/dispatcher: realName = not.a.real.line.example.org trailing
2026/11/30 09:02:00.000000 [Info] [226] proxy/vless/inbound: realName =
"""
ROTATED = """2026/11/29 23:59:59.999999 [Info] [100] proxy/vless/inbound: realName = vpn.example.org
2026/11/29 23:59:59.999999 [Info] [101] proxy/vless/inbound: realName = vpn.example.org
2026/11/29 12:00:00.000000 [Info] [102] proxy/vless/inbound: realName = www.vpn.example.org
"""
OLDER_GZ = "2026/11/20 00:00:00.000000 [Info] [1] proxy/vless/inbound: realName = vpn.example.org\n"


def _run(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {"PATH": "/usr/bin:/bin", "VPN_BOT_DOMAIN_STATS_SELFTEST": "1"}
    return subprocess.run([sys.executable, "-I", str(HELPER), *args], capture_output=True, text=True, env=env,
                          timeout=60, check=False)


def _host(tmp_path: Path, *, loglevel: str = "info", log_path: str | None = None) -> Path:
    root = tmp_path / "root"
    logs = root / "var" / "log" / "xray"
    logs.mkdir(parents=True)
    (logs / "error.log").write_text(LIVE, encoding="utf-8")
    rotated = logs / "error.log-20261130-1764480000"
    rotated.write_text(ROTATED, encoding="utf-8")
    older = logs / "error.log-20261121-1763700000"
    older.write_text(OLDER_GZ, encoding="utf-8")
    os.utime(older, (1_763_700_000, 1_763_700_000))
    os.utime(rotated, (1_764_480_000, 1_764_480_000))
    config = root / "usr" / "local" / "etc" / "xray" / "config.json"
    config.parent.mkdir(parents=True)
    log: dict[str, str] = {"loglevel": loglevel}
    if log_path is not None:
        log["error"] = log_path
    config.write_text(json.dumps({"log": log}), encoding="utf-8")
    return root


def test_counts_the_sni_per_day_from_the_log_and_its_newest_rotation(tmp_path: Path) -> None:
    root = _host(tmp_path, log_path="/var/log/xray/error.log")
    proc = _run(root, "--json", "--root", str(root))
    assert proc.returncode == 0, proc.stderr
    report = json.loads(proc.stdout)
    assert report["loglevel"] == "info" and report["log"] == "/var/log/xray/error.log"
    assert report["files"] == ["/var/log/xray/error.log", "/var/log/xray/error.log-20261130-1764480000"]
    assert report["days"] == {
        "2026-11-29": {"vpn.example.org": 2, "www.vpn.example.org": 1},
        # Lower-cased, the root dot dropped; an empty realName is "?" (a client without SNI);
        # a line where the phrase is not the line's end is not a realName line.
        "2026-11-30": {"?": 1, "edge.example.org": 2, "vpn.example.org": 1},
    }
    assert "2026-11-20" not in report["days"], "only the newest rotated copy is read"


def test_a_log_path_outside_var_log_falls_back_to_the_default(tmp_path: Path) -> None:
    root = _host(tmp_path, log_path="/etc/shadow")
    report = json.loads(_run(root, "--json", "--root", str(root)).stdout)
    assert report["log"] == "/var/log/xray/error.log"


def test_no_log_is_an_empty_report_and_the_loglevel_is_told(tmp_path: Path) -> None:
    root = tmp_path / "root"
    (root / "usr/local/etc/xray").mkdir(parents=True)
    (root / "usr/local/etc/xray/config.json").write_text(json.dumps({"log": {"loglevel": "warning"}}), encoding="utf-8")
    proc = _run(root, "--json", "--root", str(root))
    assert proc.returncode == 0
    report = json.loads(proc.stdout)
    assert report["files"] == [] and report["days"] == {} and report["loglevel"] == "warning"


def test_names_per_day_are_capped(tmp_path: Path) -> None:
    root = _host(tmp_path)
    lines = "".join(f"2026/11/30 10:00:00.000000 [Info] [9] proxy/vless/inbound: realName = n{i}.example.org\n"
                    for i in range(60))
    (root / "var/log/xray/error.log").write_text(lines, encoding="utf-8")
    report = json.loads(_run(root, "--json", "--root", str(root)).stdout)
    day = report["days"]["2026-11-30"]
    assert len(day) == 51 and day["*"] == 10 and report["capped"] is True


def test_usage_and_the_seam() -> None:
    assert _run(Path("/"), "--root", "/tmp").returncode == 2, "--json is the only verb"
    env = {"PATH": "/usr/bin:/bin"}
    proc = subprocess.run([sys.executable, "-I", str(HELPER), "--json", "--root", "/tmp"], capture_output=True, text=True,
                          env=env, timeout=60, check=False)
    assert proc.returncode == 2 and "--root is a test option" in proc.stderr
    assert os.access(HELPER, os.X_OK)


def test_the_sudoers_grant_is_json_only() -> None:
    text = (ROOT / "deploy/sudoers.d/vpn-bot.example").read_text(encoding="utf-8")
    grants = [ln.strip().rstrip(", \\") for ln in text.splitlines()
              if "/usr/local/sbin/vpn-bot-domain-stats" in ln and not ln.lstrip().startswith("#")]
    assert grants == ["/usr/local/sbin/vpn-bot-domain-stats --json"]
    user_line = next(ln for ln in text.splitlines() if ln.startswith("vpn-bot ALL=(root) NOPASSWD:"))
    assert user_line.rstrip().endswith(", VPN_BOT_DOMAIN_STATS")
