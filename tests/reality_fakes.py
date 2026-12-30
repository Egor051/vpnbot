"""A fake host for the REALITY rotation, the compromise and the core update modes
(scripts/wizard/vpn-bot-wizard-reality, -compromise, -core).

`xray`, `hysteria`, `openssl`, `ss`, `systemctl` and `systemd-run` are stubs. The fake `xray`
plays the real one closely enough to prove what matters:

* `xray version` / `run -test` answer from the "binary" itself — a text file
  (``version=…`` / ``test=…``) at /usr/local/bin/xray under the fake root, or the new one
  the core mode is testing (``VPN_BOT_CORE_BINARY``);
* `xray run -config <client>` is the probe client: it reads the client's publicKey and
  shortId, and computes — with the RFC 7748 code of the helper itself — whether the server's
  privateKey in the fake config.json belongs to that publicKey and the shortId is in its
  shortIds. It prints Xray's own words when it does not ("REALITY: received real
  certificate") and leaves its verdict for the fake `openssl`, which then verifies — or not —
  through the probe's port. The verdict is of THAT client: the fake `openssl` waits for the one
  signed by a client that is still running, on the port it connects to. A client that starts
  slowly (python on a relay with 1 vCPU) used to be answered for by the previous probe's «ok».

Nothing reaches the network or a loopback listener of the host the suite runs on.
"""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any

from test_wizard_helpers import WIZ, Host

# Pairs printed by Xray v25.10.15's `xray x25519` (tests/test_protocol_install_helper.py).
PRIV = "iLNMs3bFQNewI21767HiJf-9UlGHyLWyX9p3LirWJXw"
PUB = "zVECifX1_gxZpC9A--sqbV1TZ1LLSIiVh92Vi6Y-4HQ"
PRIV2 = "iCZp7VnIze6RAvLPt8tRf0tIsLuLiYzETODLKj4l7HE"
PUB2 = "dVH8NRXqCSVT9lhQeGugnFi2ILWMXeLvoZLspWdoJB4"
SID = "ab12cd34"
SNI = "vpn.example.org"
CLIENT_UUID = "11111111-2222-4333-8444-555555555555"

# How long the fake `openssl` waits for the probe client's verdict: below the helper's own limit
# on s_client (TLS_TIMEOUT). Only a client that never answers costs this much.
VERDICT_WAIT = 8.0

FAKE_XRAY = r'''
import importlib.machinery, importlib.util, json, os, sys, time
from pathlib import Path

SD = Path(os.environ["SD"])
ROOT = Path(os.environ["VPN_BOT_WIZARD_ROOT"])
WIZ = Path(%(wiz)r)
NAME = %(name)r


def reroot(p):
    return ROOT / p.lstrip("/") if p.startswith("/") and not p.startswith(str(ROOT)) else Path(p)


def meta():
    binf = Path(os.environ.get("VPN_BOT_CORE_BINARY") or ROOT / "usr/local/bin" / NAME)
    try:
        return dict(line.split("=", 1) for line in binf.read_text().splitlines() if "=" in line)
    except OSError:
        return {}


def x25519_public(private):
    loader = importlib.machinery.SourceFileLoader("rea_under_stub", str(WIZ / "vpn-bot-wizard-reality"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod.x25519_public(private)


args = sys.argv[1:]
if args[:1] == ["version"]:
    v = meta().get("version", "25.10.15")
    if NAME == "xray":
        print(f"Xray {v} (Xray, Penetrates Everything.) Custom (go1.25.1 linux/amd64)")
    else:
        print(f"Version:\tv{v}\nBuildDate:\t2026-01-01")
    sys.exit(0)
if NAME == "xray" and args[:2] == ["api", "statssys"]:
    if (SD / "api-down").exists():
        print("failed to dial " + args[2].split("=", 1)[-1] + ": connection refused")
        sys.exit(1)
    print('{"NumGoroutine": 12, "Uptime": 3}')
    sys.exit(0)
if NAME == "xray" and args[:2] == ["run", "-test"]:
    cfg = reroot(args[args.index("-config") + 1])
    (SD / "tested.json").write_text(cfg.read_text())
    rc = int((SD / "xray-test-rc").read_text()) if (SD / "xray-test-rc").exists() else int(meta().get("test", "0"))
    asset = os.environ.get("XRAY_LOCATION_ASSET")
    if asset:
        (SD / "asset-tested").write_text(asset)
        geoip = reroot(asset) / "geoip.dat"
        if geoip.exists() and b"broken" in geoip.open("rb").read(4096):  # its head: a test's file can be large
            print("Failed to start: main: failed to load config files > geoip.dat: invalid")
            sys.exit(1)
    print("Configuration OK." if rc == 0 else "Failed to start: main: failed to load config files > invalid")
    sys.exit(rc)
if NAME == "xray" and args[:2] == ["run", "-config"]:
    client = json.loads(reroot(args[2]).read_text())
    settings = client["outbounds"][0]["settings"]
    version = tuple(int(n) for n in meta().get("version", "25.10.15").split("."))
    # Like the real ones: the flat form came with v25.9.11, `vnext` went with v26.12.22.
    if "vnext" not in settings and version < (25, 9, 11):
        print('Failed to start: main: failed to load config files > VLESS settings: "vnext" is empty')
        sys.exit(23)
    if "vnext" in settings and version >= (26, 12, 22):
        print('Failed to start: main: failed to load config files > VLESS outbound "settings.vnext" has been removed')
        sys.exit(23)
    n = len(list(SD.glob("probe-*.json")))
    (SD / f"probe-{n}.json").write_text(json.dumps(client))
    rs = client["outbounds"][0]["streamSettings"]["realitySettings"]
    user = settings["vnext"][0]["users"][0] if "vnext" in settings else settings
    server = json.loads((ROOT / "usr/local/etc/xray/config.json").read_text())
    reality = server["inbounds"][0]["streamSettings"]["realitySettings"]
    clients = server["inbounds"][0]["settings"]["clients"]
    installed = (ROOT / "usr/local/bin/xray").read_text() if (ROOT / "usr/local/bin/xray").exists() else ""
    ok = (x25519_public(reality["privateKey"]) == rs["publicKey"] and rs["shortId"] in reality["shortIds"]
          and any(c["id"] == user["id"] for c in clients) and not (SD / "core-broken").exists()
          and "broken=1" not in installed)
    time.sleep(float((SD / "probe-delay").read_text()) if (SD / "probe-delay").exists() else 0)
    verdict = "ok" if ok else "refused"
    if (SD / "probe-blocked").exists() and ok:
        verdict = "blocked"
    print("Xray started")
    if verdict == "refused":
        print("transport/internet/reality: REALITY: received real certificate (potential MITM or redirection)")
    elif not (SD / "probe-silent").exists():
        print(f"proxy/vless/outbound: tunneling request to tcp:127.0.0.1:443 via 127.0.0.1:443")
    sys.stdout.flush()
    # Last, and in one piece: once it is there the helper may stop this process at any moment.
    port = client["inbounds"][0]["port"]
    tmp = SD / f"probe-verdict.{os.getpid()}"
    tmp.write_text(f"{verdict} {port} {os.getpid()}")
    tmp.replace(SD / "probe-verdict")
    time.sleep(60)
    sys.exit(0)
if NAME == "hysteria" and args[:1] == ["server"]:
    (SD / "hy2-check.yaml").write_text(reroot(args[args.index("-c") + 1]).read_text())
    rc = meta().get("test", "0")
    if rc != "0":
        print("FATAL failed to load server config")
        sys.exit(1)
    print("INFO server up and running")
    sys.stdout.flush()
    time.sleep(60)
    sys.exit(0)
if NAME == "hysteria" and args[:1] == ["client"]:
    installed = (ROOT / "usr/local/bin/hysteria").read_text() if (ROOT / "usr/local/bin/hysteria").exists() else ""
    if (SD / "core-broken").exists() or "broken=1" in installed:
        print("FATAL failed to initialize client: timeout: no recent network activity")
        sys.exit(1)
    print("FATAL failed to initialize client: authentication error, HTTP status code: 404")
    sys.exit(1)
print("fake " + NAME + ": " + " ".join(args))
'''

FAKE_OPENSSL = r'''
import os, sys, time
from pathlib import Path

SD = Path(os.environ["SD"])
args = sys.argv[1:]


def verdict_of(port, wait=%(wait)r):
    """What the probe client listening on *port* found; an earlier client's word does not count."""
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        try:
            verdict, of_port, pid = (SD / "probe-verdict").read_text().split()
            os.kill(int(pid), 0)  # the client of an earlier probe is stopped and reaped
            if of_port == port:
                return verdict
        except (FileNotFoundError, ProcessLookupError):
            pass
        time.sleep(0.02)
    return "none"


if args[:1] == ["s_client"]:
    port = args[args.index("-connect") + 1].rsplit(":", 1)[-1]
    if port == "443":
        rc = int((SD / "sclient-rc").read_text()) if (SD / "sclient-rc").exists() else 0
    else:
        rc = 0 if verdict_of(port) == "ok" else 1
    print("CONNECTION ESTABLISHED\nProtocol version: TLSv1.3\nVerification: OK" if rc == 0
          else "40F7:error:0A000086:SSL routines::certificate verify failed")
    sys.exit(rc)
print("notAfter=Jan  1 00:00:00 2099 GMT")
'''


def server_config(*, priv: str = PRIV, sids: list[str] | None = None) -> dict[str, Any]:
    return {
        "log": {"loglevel": "info"},
        "inbounds": [
            {"tag": "vless-in", "listen": "0.0.0.0", "port": 443, "protocol": "vless",  # noqa: S104 — a fixture
             "settings": {"clients": [{"id": CLIENT_UUID, "email": "k1", "flow": "xtls-rprx-vision"}], "decryption": "none"},
             "streamSettings": {"network": "raw", "security": "reality", "realitySettings": {
                 "show": False, "target": "127.0.0.1:8443", "xver": 0, "serverNames": [SNI],
                 "privateKey": priv, "shortIds": list(sids if sids is not None else [SID])}}},
            {"tag": "api", "listen": "127.0.0.1", "port": 10085, "protocol": "dokodemo-door", "settings": {"address": "127.0.0.1"}},
            {"tag": "vless-xhttp-reality", "listen": "127.0.0.1", "port": 8001, "protocol": "vless",
             "settings": {"clients": [], "decryption": "none"}, "streamSettings": {"network": "xhttp", "security": "none"}},
        ],
        "outbounds": [{"protocol": "freedom"}],
        # As deploy/xray/config.skeleton.json: the API on the "api" inbound (verify asks it).
        "api": {"tag": "api", "services": ["HandlerService", "LoggerService", "StatsService"]},
    }


ENV = (
    "BOT_TOKEN=123456789:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA\n"
    "# REALITY\n"
    f"XRAY_REALITY_PUBLIC_KEY={PUB}\n"
    f"XRAY_SHORT_ID={SID}   # the shared shortId\n"
    f"XRAY_SNI={SNI}\n"
    "XRAY_MANAGE_SHORT_IDS=false\n"
    "HYSTERIA2_SNI=vpn.example.org\n"
)

HY2_CONFIG = (
    "listen: :443\n"
    "tls:\n  cert: /etc/hysteria/cert.pem\n  key: /etc/hysteria/key.pem\n"
    "auth:\n  type: http\n  http:\n    url: http://127.0.0.1:8444/auth\n"
    "trafficStats:\n  listen: 127.0.0.1:9999\n  secret: s\n"
)


class CoreHost(Host):
    """REALITY on Xray, Hysteria2, a fake database with schema_meta, GitHub's releases as fixture
    files (``releases``: a directory the lib reads every URL from under the seam)."""

    def __init__(self, tmp: Path) -> None:
        super().__init__(tmp)
        sd = self.bin.parent
        self.releases = tmp / "releases"
        self.releases.mkdir()
        self.write("/opt/vpn-service/.env", ENV, 0o600)
        self.write("/usr/local/etc/xray/config.json", json.dumps(server_config(), indent=2), 0o600)
        self.write("/usr/local/bin/xray", "version=25.10.15\ntest=0\n", 0o755)
        self.write("/usr/local/bin/hysteria", "version=2.8.2\ntest=0\n", 0o755)
        self.write("/usr/local/share/xray/geoip.dat", "geoip-old", 0o644)
        self.write("/usr/local/share/xray/geosite.dat", "geosite-old", 0o644)
        self.write("/etc/hysteria/config.yaml", HY2_CONFIG, 0o640)
        (sd / "fake_xray.py").write_text(FAKE_XRAY % {"wiz": str(WIZ), "name": "xray"}, encoding="utf-8")
        (sd / "fake_hysteria.py").write_text(FAKE_XRAY % {"wiz": str(WIZ), "name": "hysteria"}, encoding="utf-8")
        (sd / "fake_openssl.py").write_text(FAKE_OPENSSL % {"wait": VERDICT_WAIT}, encoding="utf-8")
        self.stub("xray", 'exec python3 -I "$SD/fake_xray.py" "$@"\n')
        self.stub("hysteria", 'exec python3 -I "$SD/fake_hysteria.py" "$@"\n')
        self.stub("openssl", 'exec python3 -I "$SD/fake_openssl.py" "$@"\n')
        self.stub("ss", r'''
case "$*" in
  "-Hltn") cat "$SD/ss-tcp" 2>/dev/null || echo "LISTEN 0 4096 0.0.0.0:443 0.0.0.0:*" ;;
  "-Hlun") cat "$SD/ss-udp" 2>/dev/null || echo "UNCONN 0 0 *:443 *:*" ;;
esac
''')
        self.stub("systemctl", r'''
case "$*" in
  "list-units"*) cat "$SD/units" 2>/dev/null || true ;;
  "is-active xray"|"is-active hysteria-server.service") cat "$SD/unit-state" 2>/dev/null || echo active ;;
  "is-active vpn-bot.service") echo active ;;
  "is-enabled warp-routes.service") echo disabled; exit 1 ;;
  "--failed"*) : ;;
  "show -p User -p AmbientCapabilities "*) cat "$SD/unit-show" 2>/dev/null || printf 'User=nobody\nAmbientCapabilities=cap_net_admin cap_net_bind_service\n' ;;
  "show -p MainPID --value xray") cat "$SD/mainpid" 2>/dev/null || echo 4242 ;;
  "show -p MainPID --value hysteria-server.service") cat "$SD/mainpid" 2>/dev/null || echo 4343 ;;
  "restart "*) date +%s.%N > "$SD/restarted" ;;
  *) : ;;
esac
''')
        # The unit's main process: /proc/<pid>/exe of the binary it runs ("exe" overrides).
        self.stub("readlink", r'''
case "$*" in
  "/proc/4242/exe") cat "$SD/exe" 2>/dev/null || echo /usr/local/bin/xray ;;
  "/proc/4343/exe") cat "$SD/exe" 2>/dev/null || echo /usr/local/bin/hysteria ;;
  *) exit 1 ;;
esac
''')
        self.stub("journalctl", 'cat "$SD/journal" 2>/dev/null || true\n')

    def env(self, **extra: str) -> dict[str, str]:
        # coverage's subprocess patch ([tool.coverage.run] patch = ["subprocess"]) rides on its
        # COVERAGE_* variables (tests/full_backup_fakes.py): the helpers run here are measured; the
        # rest of the environment stays the Host's clean one.
        passed = {k: v for k, v in os.environ.items() if k.startswith("COVERAGE_")}
        return {**passed, **super().env(VPN_BOT_WIZARD_SELFTEST_RELEASES=str(self.releases),
                                        VPN_BOT_WIZARD_SELFTEST_MACHINE="x86_64", **extra)}

    def write(self, rel: str, text: str, mode: int = 0o644) -> Path:
        path = self.file(rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        path.chmod(mode)
        return path

    def config(self) -> dict[str, Any]:
        data: dict[str, Any] = json.loads(self.file("/usr/local/etc/xray/config.json").read_text(encoding="utf-8"))
        return data

    def reality(self) -> dict[str, Any]:
        reality: dict[str, Any] = self.config()["inbounds"][0]["streamSettings"]["realitySettings"]
        return reality

    def env_text(self) -> str:
        return self.file("/opt/vpn-service/.env").read_text(encoding="utf-8")

    def set(self, name: str, text: str) -> None:
        (self.bin.parent / name).write_text(text, encoding="utf-8")

    def probes(self) -> list[dict[str, Any]]:
        out = []
        for path in sorted(self.bin.parent.glob("probe-*.json"), key=lambda p: int(p.stem.split("-")[1])):
            out.append(json.loads(path.read_text(encoding="utf-8")))
        return out

    def set_core_settings(self, value: dict[str, Any]) -> None:
        """schema_meta core_update_settings, as services/core_update.py writes it."""
        db = self.file("/opt/vpn-service/data/vpn.db")
        conn = sqlite3.connect(db)
        conn.execute("INSERT OR REPLACE INTO schema_meta VALUES ('core_update_settings', ?)", (json.dumps(value),))
        conn.commit()
        conn.close()

    def set_pin(self, value: dict[str, str]) -> None:
        db = self.file("/opt/vpn-service/data/vpn.db")
        conn = sqlite3.connect(db)
        conn.execute("INSERT OR REPLACE INTO schema_meta VALUES ('core_versions', ?)", (json.dumps(value),))
        conn.commit()
        conn.close()


HELPERS = {"reality": "vpn-bot-wizard-reality", "compromise": "vpn-bot-wizard-compromise", "core": "vpn-bot-wizard-core",
           "selfcheck": "vpn-bot-wizard-selfcheck", "packages": "vpn-bot-wizard-packages"}


def run_phase(host: Host, run_id: int, mode: str, phase: str, *params: str, launcher: bool = False) -> list[dict[str, Any]]:
    """One phase of a run. *launcher*: through the real runner (`vpn-bot-wizard run`), which
    executes each step by the helper's shebang — the system python, which coverage does not see.
    Otherwise the runner's own sequence (plan; apply → verify, rollback on a failure) with each
    step run by this interpreter (Host.helper), so the helper's code is measured; the outcome
    is written as the runner writes it."""
    pairs = [x for p in params for x in ("--param", p)]
    if launcher:
        host.launcher("run", "--mode", mode, "--run", str(run_id), "--phase", phase, *pairs)
        return host.events(run_id)

    def step(name: str) -> int:
        return host.helper(HELPERS[mode], name, "--run", str(run_id), *pairs).returncode

    if phase == "plan":
        result = "planned" if step("plan") == 0 else "failed"
    else:
        rc = step("apply")
        if rc == 0:
            rc = step("verify")
        if rc == 0:
            result = "succeeded"
        else:
            undone = step("rollback") == 0
            result = "rolled_back" if undone and mode != "selfcheck" else "failed"
    status = host.file(f"/var/lib/vpn-bot-wizard/{run_id}.status")
    status.parent.mkdir(parents=True, exist_ok=True)
    with status.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"run": run_id, "event": "finished", "phase": phase, "outcome": result}) + "\n")
    return host.events(run_id)


def items(events: list[dict[str, Any]]) -> list[tuple[str, str, str]]:
    return [(e["level"], e["key"], e["text"]) for e in events if e["event"] == "item"]


def shown_steps(events: list[dict[str, Any]]) -> list[str]:
    """What the bot's list went through (the ``steps`` events): «key state» of every step that
    changed, in turn, with the counter of a counted one. Each event names every step in order."""
    seen: list[str] = []
    before: dict[str, str] = {}
    for event in events:
        if event["event"] != "steps":
            continue
        assert event["order"] and set(event["order"]) == set(event["steps"]), event
        counts = event.get("counts") or {}
        now = {key: f"{key} {event['steps'][key]}" + (f" {counts[key][0]}/{counts[key][1]}" if key in counts else "")
               for key in event["order"]}
        seen += [text for key, text in now.items() if before.get(key) != text]
        before = now
    return seen


def outcome(events: list[dict[str, Any]]) -> str:
    """The outcome of the LAST phase that finished (a status file holds the plan's and the execute's)."""
    done = [e for e in events if e["event"] == "finished"]
    assert done, events
    return str(done[-1]["outcome"])
