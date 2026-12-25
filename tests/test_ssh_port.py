"""The SSH port follows SSH_PORT on both roles, in two proven phases.

scripts/vpn-bot-ssh-port (the decision, the proofs, phase 2 outside a deploy),
scripts/deploy.sh (Phase 1 plan, the render=ssh-port host files, phase 1 / phase 2
inside a deploy, the rollback), scripts/vpn-bot-host-check (family ssh-port) and the
bot's monitor (services/ssh_port.py) — docs/host-state.md#the-ssh-port.

Every command is a stub on PATH that emulates ssh.socket from the files on a fake
host (tmp/root): `systemctl daemon-reload` loads the ListenStream ports of the
override, `systemctl restart ssh.socket` makes them listen, `ss` shows what listens,
`sshd -T` reads the Port lines, `journalctl` prints a fixture, `ufw` keeps its rules
in a file. VPN_BOT_SSH_PORT_SELFTEST=1 fences every write of the helper to that root.
deploy.sh runs this suite AS ROOT on the production host in Phase 1: nothing here may
reach a real path or a real command.

Pinned:
1. SSH_PORT: absent -> 54321; not a port, or the port of a service of the role, or a
   port another process listens on -> refused (Phase 1 stops, nothing changed).
2. Phase 1 listens on BOTH ports and opens the new one in the firewall first; the old
   port is never touched; the state file is written.
3. Without a proof there is no phase 2 — not in a deploy, not in `advance`.
4. Each proof — main's probe of the relay, a non-local connection in the sshd log, the
   bot's «Подтвердить» — leads to phase 2: the old port leaves the socket, the Port
   drop-in and the firewall.
5. A failed post-check rolls back to the previous set (deploy: rollback_now; advance:
   its own revert), the firewall rule phase 1 opened goes again.
6. main already on SSH_PORT: nothing changes but the new Port drop-in.
7. The host check: MISMATCH before a migration started, PENDING in phase 1, the
   fallback port (`sshd -T`) checked against SSH_PORT afterwards.
"""

from __future__ import annotations

import asyncio
import fcntl
import hashlib
import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest

from services.notices import with_ok

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "scripts" / "vpn-bot-ssh-port"
DEPLOY_SH = ROOT / "scripts" / "deploy.sh"
HOST_CHECK = ROOT / "scripts" / "vpn-bot-host-check"
SOCKET_TPL = ROOT / "deploy" / "host" / "ssh" / "ssh.socket-override.conf"
PORT_TPL = ROOT / "deploy" / "host" / "ssh" / "00-vpn-bot-port.conf"

OVERRIDE = "/etc/systemd/system/ssh.socket.d/override.conf"
PORT_DROPIN = "/etc/ssh/sshd_config.d/00-vpn-bot-port.conf"
STATE = "/var/lib/vpn-bot/ssh-migration.json"
MARKER = "/etc/vpn-relay/input.confirmed"
DEPLOY_LOCK = "/run/vpn-bot-deploy.lock"

pytestmark = pytest.mark.timeout(90)

AGENT_KEY_LINE = 'restrict,command="/usr/local/sbin/vpn-relay-agent" ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIBOT vpn-relay-agent\n'
OPERATOR_KEY_LINE = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOPER operator@laptop\n"


def _stub(path: Path, body: str) -> None:
    path.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
    path.chmod(0o755)


def render(template: Path, *ports: int) -> str:
    out: list[str] = []
    for line in template.read_text(encoding="utf-8").splitlines(keepends=True):
        if "@SSH_PORT@" in line:
            out.extend(line.replace("@SSH_PORT@", str(p)) for p in sorted(set(ports)))
        else:
            out.append(line)
    return "".join(out)


# --------------------------------------------------------------------------- #
# Stubs. $R = the fake host root, $SD = stub state, $LOGS = call logs.
# --------------------------------------------------------------------------- #
# The ports the override's ListenStream= lines leave (after the last reset), or the
# package's 22 without an override — what `daemon-reload` makes systemd "load".
SYSTEMCTL = r"""
echo "systemctl $*" >> "$LOGS/systemctl.log"
loaded_ports() {
  local f="$R/etc/systemd/system/ssh.socket.d/override.conf"
  if [[ ! -f "$f" ]]; then echo 22; return; fi
  awk '/^ListenStream=/ { v = substr($0, 14); if (v == "") { n = 0; next }; sub(/.*:/, "", v); p[++n] = v }
       END { for (i = 1; i <= n; i++) if (!s[p[i]]++) print p[i] }' "$f" | sort -n
}
verb="$1"; shift
case "$verb" in
  show)
    props=(); unit=""
    while (( $# )); do case "$1" in -p) props+=("$2"); shift 2 ;; --value) shift ;; *) unit="$1"; shift ;; esac; done
    for p in "${props[@]}"; do
      case "$p" in
        ActiveState) echo "ActiveState=$(cat "$SD/$unit.active" 2>/dev/null || echo inactive)" ;;
        LoadState)   echo "LoadState=loaded" ;;
        Listen) if [[ "$unit" == ssh.socket ]]; then
                  for port in $(cat "$SD/loaded" 2>/dev/null); do echo "Listen=0.0.0.0:$port (Stream)"; echo "Listen=[::]:$port (Stream)"; done
                fi ;;
      esac
    done
    exit 0 ;;
  is-active) s="$(cat "$SD/${!#}.active" 2>/dev/null || echo inactive)"; echo "$s"; [[ "$s" == active ]]; exit ;;
  is-enabled) echo enabled; exit 0 ;;
  cat) [[ "${!#}" == ssh.socket ]] || exit 1
       echo "[Socket]"; echo "ListenStream="
       for port in $(cat "$SD/loaded" 2>/dev/null); do echo "ListenStream=0.0.0.0:$port"; done; exit 0 ;;
esac
unit="${!#}"
[[ -f "$SD/fail_${verb}" || -f "$SD/fail_${verb}_${unit}" ]] && { echo "Job for $unit failed." >&2; exit 1; }
case "$verb" in
  daemon-reload) loaded_ports > "$SD/loaded" ;;
  restart|start|reload|try-restart)
    if [[ "$unit" == ssh.socket && ! -f "$SD/socket_stuck" ]]; then cp "$SD/loaded" "$SD/listening"; fi
    [[ " $* " == *" --no-block "* ]] || echo active > "$SD/$unit.active" ;;
  stop) echo inactive > "$SD/$unit.active" ;;
esac
exit 0
"""

# What listens: the ssh.socket ports (held by systemd, PID 1) and $SD/other ("<port> <proc>").
SS = r"""
echo "ss $*" >> "$LOGS/ss.log"
[[ "$*" == *H* ]] || echo "State Recv-Q Send-Q Local Address:Port Peer Address:Port Process"
for port in $(cat "$SD/listening" 2>/dev/null); do
  echo "LISTEN 0 4096 0.0.0.0:$port 0.0.0.0:* users:((\"systemd\",pid=1,fd=50))"
  echo "LISTEN 0 4096 [::]:$port [::]:* users:((\"systemd\",pid=1,fd=51))"
done
while read -r port proc; do
  [[ -n "$port" ]] && echo "LISTEN 0 511 0.0.0.0:$port 0.0.0.0:* users:((\"$proc\",pid=4242,fd=6))"
done < <(cat "$SD/other" 2>/dev/null)
exit 0
"""

# sshd -t: a BadOption anywhere fails; sshd -T: the Port lines of the config and its
# drop-ins (22 without one) and the LogLevel.
SSHD = r"""
echo "sshd $*" >> "$LOGS/sshd.log"
cfg="$R/etc/ssh/sshd_config"; mode=""
while (( $# )); do case "$1" in -t) mode=t ;; -T) mode=T ;; -f) cfg="$2"; shift ;; esac; shift; done
files=("$cfg")
while read -r inc; do for g in $inc; do [[ -f "$g" ]] && files+=("$g"); done; done < <(awk 'tolower($1)=="include"{print $2}' "$cfg")
if [[ -f "$SD/sshd_t_fail" ]] || cat "${files[@]}" | grep -q BadOption; then echo "$cfg: Bad configuration option: BadOption"; exit 255; fi
if [[ "$mode" == T ]]; then
  ports="$(cat "${files[@]}" | awk 'tolower($1)=="port"{print $2}' | sort -n -u)"
  [[ -n "$ports" ]] || ports=22
  for p in $ports; do echo "port $p"; done
  ll="$(cat "${files[@]}" | awk 'tolower($1)=="loglevel"{print toupper($2); exit}')"
  echo "loglevel ${ll:-INFO}"
fi
exit 0
"""

JOURNALCTL = r"""
echo "journalctl $*" >> "$LOGS/journalctl.log"
cat "$SD/journal" 2>/dev/null; exit 0
"""

IP = r"""
echo "1: lo    inet 127.0.0.1/8 scope host lo"
echo "2: eth0    inet 198.51.100.7/24 brd 198.51.100.255 scope global eth0"
echo "2: eth0    inet6 2001:db8::7/64 scope global"
"""

# UFW: one rule per line in $SD/ufw, "<rule>|<comment>"; `allow` of an existing rule
# updates its comment in place (as ufw 0.36 does), `delete` ignores the comment.
UFW = r"""
echo "ufw $*" >> "$LOGS/ufw.log"
f="$SD/ufw"; touch "$f"
case "$1" in
  show) echo "Added user rules (see 'ufw status' for running firewall):"
        while IFS='|' read -r r c; do [[ -n "$r" ]] || continue; if [[ -n "$c" ]]; then echo "ufw $r comment '$c'"; else echo "ufw $r"; fi; done < "$f"
        exit 0 ;;
  delete) shift; rule="$*"
          grep -q "^${rule}|" "$f" || { echo "Could not delete non-existent rule"; exit 0; }
          grep -v "^${rule}|" "$f" > "$f.new"; mv "$f.new" "$f"; echo "Rule deleted"; exit 0 ;;
  allow|limit)
    [[ -f "$SD/ufw_fail" ]] && { echo "ERROR: ufw failed"; exit 1; }
    args=("$@"); c=""; rule=""
    for (( i = 0; i < ${#args[@]}; i++ )); do
      if [[ "${args[$i]}" == comment ]]; then c="${args[$((i+1))]}"; break; fi
      rule+="${rule:+ }${args[$i]}"
    done
    if grep -q "^${rule}|" "$f"; then grep -v "^${rule}|" "$f" > "$f.new"; mv "$f.new" "$f"; fi
    echo "${rule}|${c}" >> "$f"; echo "Rules updated"; exit 0 ;;
esac
exit 0
"""

# The relay's input filter re-applied by `advance`.
RELAY_APPLY = r"""
echo "vpn-relay-apply $*" >> "$LOGS/vpn-relay-apply.log"
if [[ -f "$SD/relay-apply.fail" ]]; then rm -f "$SD/relay-apply.fail"; echo "nft: transaction failed" >&2; exit 6; fi
exit 0
"""


class Host:
    """A fake host of one role: root, stubs, .env; the helper run against it."""

    def __init__(self, tmp: Path, role: str = "main", *, listening: tuple[int, ...] = (54321,),
                 env: str = "") -> None:
        self.tmp = tmp
        self.role = role
        self.root = tmp / "root"
        self.stub = tmp / "stub"
        self.sd = tmp / "sd"
        self.logs = tmp / "logs"
        for d in (self.root, self.stub, self.sd, self.logs):
            d.mkdir(parents=True, exist_ok=True)
        for name, body in (("systemctl", SYSTEMCTL), ("ss", SS), ("sshd", SSHD), ("journalctl", JOURNALCTL),
                           ("ip", IP), ("ufw", UFW)):
            _stub(self.stub / name, body)
        self.put("etc/ssh/sshd_config", f"Include {self.root}/etc/ssh/sshd_config.d/*.conf\n")
        (self.root / "etc/ssh/sshd_config.d").mkdir(parents=True, exist_ok=True)
        self.relay_apply = self.root / "usr/local/sbin/vpn-relay-apply"
        self.relay_apply.parent.mkdir(parents=True, exist_ok=True)
        _stub(self.relay_apply, RELAY_APPLY)
        self.env_file = tmp / "dot.env"
        self.env_file.write_text(("NODE_ROLE=relay\n" if role == "relay" else "") + env, encoding="utf-8")
        self.flag("ssh.socket.active", "active")
        self.flag("ssh.service.active", "active")
        if role == "relay":
            self.flag("vpn-relay.service.active", "active")
            # An operator's own key next to the bot's: a relay without one does not move
            # its port at all (`keyless`, tests/test_relay_personal_key.py).
            self.put("root/.ssh/authorized_keys", AGENT_KEY_LINE + OPERATOR_KEY_LINE)
        self.ssh_on(*listening)

    # --- fixtures -----------------------------------------------------------
    def h(self, path: str) -> Path:
        return self.root / path.lstrip("/")

    def put(self, path: str, content: str) -> Path:
        p = self.h(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return p

    def flag(self, name: str, content: str = "") -> None:
        (self.sd / name).write_text(content, encoding="utf-8")

    def ssh_on(self, *ports: int) -> None:
        """ssh listens on <ports> through the repo files (none for the package's 22)."""
        if tuple(ports) != (22,):
            self.put(OVERRIDE, render(SOCKET_TPL, *ports))
        self.flag("loaded", "".join(f"{p}\n" for p in sorted(ports)))
        self.flag("listening", "".join(f"{p}\n" for p in sorted(ports)))

    def with_port_dropin(self, *ports: int) -> None:
        self.put(PORT_DROPIN, render(PORT_TPL, *ports))

    def state(self) -> dict[str, Any] | None:
        p = self.h(STATE)
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None

    def write_state(self, **data: Any) -> None:
        base: dict[str, Any] = {"version": 1, "role": self.role, "from": [22], "to": 54321, "phase": 1,
                                "since": int(time.time()) - 600, "proof": None, "bot_confirm": None,
                                "done_at": None, "done_iso": None, "last_error": None}
        base.update(data)
        self.put(STATE, json.dumps(base))

    def phase1(self, old: tuple[int, ...] = (22,), new: int = 54321, *, ago: int = 600) -> int:
        """A host in phase 1 of old -> new: both ports listen, the state file says so."""
        since = int(time.time()) - ago
        self.ssh_on(*old, new)
        self.with_port_dropin(*old, new)
        self.write_state(**{"from": list(old), "to": new, "since": since})
        return since

    def journal(self, *lines: str) -> None:
        self.flag("journal", "".join(f"{ln}\n" for ln in lines))

    def env_run(self) -> dict[str, str]:
        return {"PATH": f"{self.stub}:{os.environ.get('PATH', '/usr/bin:/bin')}", "HOME": str(self.tmp),
                "SD": str(self.sd), "LOGS": str(self.logs), "R": str(self.root), "LANG": "C.UTF-8",
                "VPN_BOT_SSH_PORT_SELFTEST": "1"}

    # --- running the helper ---------------------------------------------------
    def helper(self, *args: str) -> subprocess.CompletedProcess[str]:
        argv = ["python3", "-I", str(HELPER), "--env", str(self.env_file), "--repo", str(ROOT),
                "--role", self.role, "--root", str(self.root), *args]
        return subprocess.run(argv, env=self.env_run(), capture_output=True, text=True, check=False, timeout=60)

    def plan(self) -> dict[str, str]:
        proc = self.helper("plan")
        assert proc.returncode in (0, 3), proc.stdout + proc.stderr
        return dict(ln.split("=", 1) for ln in proc.stdout.splitlines() if "=" in ln)

    def log(self, name: str) -> list[str]:
        p = self.logs / f"{name}.log"
        return p.read_text(encoding="utf-8").splitlines() if p.exists() else []

    def ufw_rules(self) -> list[str]:
        p = self.sd / "ufw"
        return [ln for ln in p.read_text(encoding="utf-8").splitlines() if ln] if p.exists() else []


def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


CONN = "2026-11-12T10:00:00+0000 relay sshd[901]: Connection from {raddr} port 51022 on {laddr} port {lport} rdomain \"\""


# --------------------------------------------------------------------------- #
# 1. The templates and the registry
# --------------------------------------------------------------------------- #
def test_the_socket_template_for_54321_is_the_hosts_override_byte_for_byte() -> None:
    """main's override.conf (sha256 measured on the host, 2026-11-04) is the rendering
    for 54321: the first deploy reads it `synced` — main does not change."""
    rendered = render(SOCKET_TPL, 54321)
    assert hashlib.sha256(rendered.encode()).hexdigest() == \
        "0a66a1fd2b14fca1ece3e0f48be3cf1a6ed149de26571891d021c28933896e6b"
    proc = subprocess.run(["python3", "-I", str(HELPER), "render", "--template", str(SOCKET_TPL), "--ports", "54321"],
                          capture_output=True, text=True, check=False)
    assert proc.returncode == 0 and proc.stdout == rendered, proc.stderr


def test_both_ports_are_rendered_into_both_files() -> None:
    sock = render(SOCKET_TPL, 54321, 22)
    assert sock.splitlines() == ["[Socket]", "ListenStream=", "ListenStream=0.0.0.0:22", "ListenStream=0.0.0.0:54321",
                                 "ListenStream=[::]:22", "ListenStream=[::]:54321"]
    port = [ln for ln in render(PORT_TPL, 22, 54321).splitlines() if not ln.startswith("#")]
    assert port == ["Port 22", "Port 54321", "LogLevel VERBOSE"]


def _registry() -> list[list[str]]:
    text = DEPLOY_SH.read_text(encoding="utf-8")
    block = text.split("\nMANAGED_HOST_FILES=(\n", 1)[1].split("\n)\n", 1)[0]
    return [ln.strip().strip('"').split("|") for ln in block.splitlines() if ln.strip().startswith('"')]


def test_the_helpers_templates_are_the_registrys_render_entries_of_both_roles() -> None:
    import re
    helper = HELPER.read_text(encoding="utf-8")
    pairs = set(re.findall(r'\("(deploy/host/ssh/[^"]+)", "(/etc/[^"]+)"\)', helper))
    for role in ("main", "relay"):
        rendered = {(e[0], e[1]) for e in _registry() if e[5] == role and len(e) > 6 and "render=ssh-port" in e[6]}
        assert rendered == pairs, role
        units = {e[1] for e in _registry() if e[5] == role}
        assert "/etc/systemd/system/vpn-bot-ssh-port.service" in units, role
        assert all(e[4] == "ssh" for e in _registry() if len(e) > 6 and "render=ssh-port" in e[6])


def test_the_helper_is_installed_on_both_roles_and_the_host_check_pulls_the_unit_in() -> None:
    text = DEPLOY_SH.read_text(encoding="utf-8")
    assert '"scripts/vpn-bot-ssh-port|/usr/local/sbin/vpn-bot-ssh-port|required"' in text
    assert '"scripts/vpn-bot-ssh-port|/usr/local/sbin/vpn-bot-ssh-port|required|relay"' in text
    hc = (ROOT / "deploy/host/systemd/vpn-bot-host-check.service").read_text(encoding="utf-8")
    assert "Wants=vpn-bot-ssh-port.service" in hc and "After=vpn-bot-ssh-port.service" in hc
    unit = (ROOT / "deploy/host/systemd/vpn-bot-ssh-port.service").read_text(encoding="utf-8")
    assert "ExecStart=/usr/local/sbin/vpn-bot-ssh-port advance" in unit
    assert "[Install]" not in unit, "pulled in by the host check, never enabled on its own"


# --------------------------------------------------------------------------- #
# 2. SSH_PORT
# --------------------------------------------------------------------------- #
def test_ssh_port_absent_means_54321(tmp_path: Path) -> None:
    host = Host(tmp_path, "relay", listening=(22,))
    plan = host.plan()
    assert plan["ssh_port"] == "54321" and plan["ssh_port_source"] == "default"
    assert plan["action"] == "start" and plan["from"] == "22" and plan["listen"] == "22,54321"


def test_main_already_on_ssh_port_is_steady(tmp_path: Path) -> None:
    host = Host(tmp_path, "main", listening=(54321,))
    plan = host.plan()
    assert plan["action"] == "steady" and plan["listen"] == "54321", plan
    assert plan["status"] == "ssh port: 54321 (SSH_PORT, default)"


@pytest.mark.parametrize(("role", "env", "why"), [
    ("main", "SSH_PORT=443\n", "XRAY_PUBLIC_PORT"),
    ("main", "SSH_PORT=2096\nSUBSCRIPTION_PUBLIC_PORT=2096\n", "SUBSCRIPTION_PUBLIC_PORT"),
    ("main", "SSH_PORT=31337\nSOCKS5_PORT=31337\n", "SOCKS5_PORT"),
    ("main", "SSH_PORT=8443\n", "XRAY_XHTTP_PORT"),
    ("relay", "SSH_PORT=443\n", "RELAY_FORWARD_TCP_PORTS"),
    ("relay", "SSH_PORT=8080\nRELAY_INPUT_EXTRA_TCP=80,8080\n", "RELAY_INPUT_EXTRA_TCP"),
    ("main", "SSH_PORT=70000\n", "is not a TCP port"),
    ("main", "SSH_PORT=022\n", "is not a TCP port"),
    ("main", "SSH_PORT=ssh\n", "is not a TCP port"),
])
def test_ssh_port_that_is_no_port_or_a_services_port_is_refused(tmp_path: Path, role: str, env: str, why: str) -> None:
    host = Host(tmp_path, role, listening=(22,), env=env)
    proc = host.helper("plan")
    assert proc.returncode == 3, proc.stdout
    assert "action=refused" in proc.stdout and why in proc.stdout


@pytest.mark.parametrize(("env", "why"), [
    pytest.param("SSH_PORT=8444\n", "HYSTERIA2_AUTH_LISTEN", id="hy2_auth_default"),
    pytest.param("SSH_PORT=9999\n", "HYSTERIA2_STATS_LISTEN", id="hy2_stats_default"),
    pytest.param("SSH_PORT=7000\nHYSTERIA2_AUTH_LISTEN=127.0.0.1:7000\n", "HYSTERIA2_AUTH_LISTEN", id="hy2_auth_set"),
    pytest.param("SSH_PORT=7001\nHYSTERIA2_STATS_LISTEN=[::1]:7001\n", "HYSTERIA2_STATS_LISTEN", id="hy2_stats_v6"),
])
def test_the_hy2_loopback_ports_are_taken_while_hy2_is_stopped(tmp_path: Path, env: str, why: str) -> None:
    """Audit Z07-010: hy2-auth and hy2's stats API listen on loopback (config/settings.py
    defaults 127.0.0.1:8444 / :9999). Only `ss` guarded them: with hy2 stopped at plan
    time, SSH_PORT=8444 was accepted and ssh.socket took the port hy2-auth needs."""
    host = Host(tmp_path, "main", listening=(54321,), env=env)
    proc = host.helper("plan")
    assert proc.returncode == 3 and "action=refused" in proc.stdout and why in proc.stdout, proc.stdout


def test_a_port_another_process_listens_on_is_refused(tmp_path: Path) -> None:
    host = Host(tmp_path, "main", listening=(22,), env="SSH_PORT=2222\n")
    host.flag("other", "2222 nginx\n")
    proc = host.helper("plan")
    assert proc.returncode == 3 and "in use by nginx" in proc.stdout, proc.stdout


def test_ssh_socket_not_active_is_refused(tmp_path: Path) -> None:
    host = Host(tmp_path, "relay", listening=(22,))
    host.flag("ssh.socket.active", "inactive")
    proc = host.helper("plan")
    assert proc.returncode == 3 and "ssh.socket is inactive" in proc.stdout, proc.stdout


# --------------------------------------------------------------------------- #
# 3. Proofs: without one there is no phase 2
# --------------------------------------------------------------------------- #
def test_phase1_without_a_proof_waits(tmp_path: Path) -> None:
    host = Host(tmp_path, "relay")
    host.phase1()
    host.journal(CONN.format(raddr="127.0.0.1", laddr="127.0.0.1", lport=54321),          # loopback
                 CONN.format(raddr="198.51.100.7", laddr="198.51.100.7", lport=54321),    # the host itself
                 CONN.format(raddr="203.0.113.9", laddr="198.51.100.7", lport=22))        # the OLD port
    host.put(MARKER, f"sha256={'a' * 64}\ntcp=22,54321\nconfirmed_at={_iso(time.time())}\nconfirmed_by=ssh-session\n")
    plan = host.plan()
    assert plan["action"] == "wait" and plan["listen"] == "22,54321" and plan["proof"] == "none", plan
    assert plan["status"].startswith("ssh port: migrating 22 -> 54321 (waiting for proof: main's probe of tcp 54321")


def test_main_probe_of_the_relay_is_a_proof(tmp_path: Path) -> None:
    host = Host(tmp_path, "relay")
    since = host.phase1()
    host.put(MARKER, f"sha256={'a' * 64}\ntcp=22,54321\nconfirmed_at={_iso(since + 5)}\nconfirmed_by=main-probe\n")
    plan = host.plan()
    assert plan["action"] == "finish" and plan["listen"] == "54321" and plan["proof"] == "relay-probe", plan


def test_a_main_probe_from_before_phase1_proves_nothing(tmp_path: Path) -> None:
    host = Host(tmp_path, "relay")
    since = host.phase1()
    host.put(MARKER, f"sha256={'a' * 64}\ntcp=22,54321\nconfirmed_at={_iso(since - 60)}\nconfirmed_by=main-probe\n")
    assert host.plan()["action"] == "wait"


@pytest.mark.parametrize("role", ["main", "relay"])
def test_a_connection_from_outside_on_the_new_port_in_the_sshd_log_is_a_proof(tmp_path: Path, role: str) -> None:
    host = Host(tmp_path, role, listening=(22,) if role == "relay" else (54321,),
                env="" if role == "relay" else "SSH_PORT=60022\n")
    old = (22,) if role == "relay" else (54321,)
    new = 54321 if role == "relay" else 60022
    host.phase1(old, new)
    host.journal(CONN.format(raddr="203.0.113.9", laddr="198.51.100.7", lport=new))
    plan = host.plan()
    assert plan["action"] == "finish" and plan["proof"] == "journal", plan
    assert "203.0.113.9" in plan["proof_detail"]
    # Read since the start of phase 1, from ssh.service.
    assert any("-u ssh.service" in ln and "--since @" in ln for ln in host.log("journalctl"))


def test_the_firewall_apply_is_not_killed_half_way() -> None:
    """Audit Z07-002: firewall-open/-close run `vpn-bot-ufw-apply apply`, which itself
    waits up to 180 s for its `plan` of the ssh ports. A shorter timeout here killed it
    half way (its lock released, a ufw child still running), and the unit must outlast
    the apply plus the listen check of phase 2."""
    text = HELPER.read_text(encoding="utf-8")
    m = re.search(r"^UFW_APPLY_TIMEOUT = (\d+)$", text, re.M)
    assert m is not None
    timeout = int(m.group(1))
    calls = re.findall(r'run\(\[str\(ctx\.host\(UFW_APPLY\)\), "apply"\](.*)\)', text)
    assert calls == [", timeout=UFW_APPLY_TIMEOUT"] * 2, calls
    ufw_apply = (ROOT / "scripts" / "vpn-bot-ufw-apply").read_text(encoding="utf-8")
    inner = re.search(r'rc, text = run\(\[\*argv, "plan"\], timeout=(\d+)\)', ufw_apply)
    assert inner is not None and timeout > int(inner.group(1)) + 30, (timeout, inner)
    unit = (ROOT / "deploy/host/systemd/vpn-bot-ssh-port.service").read_text(encoding="utf-8")
    start = re.search(r"^TimeoutStartSec=(\d+)$", unit, re.M)
    assert start is not None and int(start.group(1)) >= timeout + 120, (start, timeout)


def test_the_journal_read_is_bounded(tmp_path: Path) -> None:
    """Audit Z07-001: every journalctl call carries `-n <bound>` — a phase 1 that waits
    for days next to a brute force on the old port must not pull the whole sshd log
    into RAM. The stub here honours -n like journalctl: a connection older than the
    newest <bound> entries is not read."""
    host = Host(tmp_path, "relay")
    host.phase1()
    _stub(host.stub / "journalctl", 'echo "journalctl $*" >> "$LOGS/journalctl.log"\n'
          'n=""; while (( $# )); do [[ "$1" == -n ]] && n="$2"; shift; done\n'
          '[[ -n "$n" ]] || { echo "unbounded journal read" >&2; exit 64; }\n'
          'tail -n "$n" "$SD/journal" 2>/dev/null; exit 0\n')
    text = HELPER.read_text(encoding="utf-8")
    bound = int(re.search(r"^JOURNAL_MAX_LINES = (\d+)$", text, re.M).group(1))  # type: ignore[union-attr]
    assert 1000 <= bound <= 50000, bound
    # The only proof is older than the newest <bound> entries: not read, no proof.
    noise = CONN.format(raddr="203.0.113.7", laddr="198.51.100.7", lport=22)
    host.flag("journal", CONN.format(raddr="203.0.113.9", laddr="198.51.100.7", lport=54321) + "\n"
              + (noise + "\n") * bound)
    plan = host.plan()
    assert plan["proof"] == "none", plan
    calls = host.log("journalctl")
    assert calls and all(f" -n {bound}" in ln for ln in calls), calls
    # Within the bound it is found.
    host.flag("journal", (noise + "\n") * 10 + CONN.format(raddr="203.0.113.9", laddr="198.51.100.7", lport=54321) + "\n")
    assert host.plan()["proof"] == "journal"


def test_the_bots_confirmation_is_a_proof_and_a_stale_button_is_refused(tmp_path: Path) -> None:
    host = Host(tmp_path, "main", env="SSH_PORT=60022\n")
    since = host.phase1((54321,), 60022)
    stale = host.helper("confirm", "--port", "60022", "--since", str(since - 1), "--admin", "77")
    assert stale.returncode == 3 and "stale" in stale.stderr
    assert host.plan()["action"] == "wait"
    ok = host.helper("confirm", "--port", "60022", "--since", str(since), "--admin", "77")
    assert ok.returncode == 0, ok.stderr
    assert "systemctl start --no-block vpn-bot-ssh-port.service" in host.log("systemctl")
    state = host.state()
    assert state is not None and state["bot_confirm"]["admin_id"] == 77
    plan = host.plan()
    assert plan["action"] == "finish" and plan["proof"] == "bot", plan


STATE_LOCK = "/run/vpn-bot-ssh-migration.lock"


def _waits_on(proc: subprocess.Popen[str], lock: Path) -> None:
    """Until *proc* has *lock* open (it is at its flock) — polled, never slept on."""
    fd_dir = Path(f"/proc/{proc.pid}/fd")
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        assert proc.poll() is None, proc.communicate()
        try:
            if any(os.readlink(fd) == str(lock) for fd in fd_dir.iterdir()):
                return
        except OSError:
            pass
        time.sleep(0.02)
    proc.kill()
    raise AssertionError(f"the helper never opened {lock}: {proc.communicate()}")


def _finished_meanwhile(host: Host, cmd: list[str]) -> tuple[subprocess.CompletedProcess[str], dict[str, Any]]:
    """Audit Z07-003: *cmd* runs while the state lock is held; the migration is finished
    under it (as `advance`'s `record finish` does), then the lock goes. The state *cmd*
    then reads is the finished one — it must not write back the phase 1 it saw before."""
    lock = host.h(STATE_LOCK)
    lock.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        argv = ["python3", "-I", str(HELPER), "--env", str(host.env_file), "--repo", str(ROOT),
                "--role", host.role, "--root", str(host.root), *cmd]
        proc = subprocess.Popen(argv, env=host.env_run(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            _waits_on(proc, lock)
            st = host.state()
            assert st is not None
            st.update({"phase": 2, "done_at": int(time.time()), "done_iso": _iso(time.time()),
                       "proof": {"kind": "journal", "detail": "x", "at": int(time.time())}})
            host.put(STATE, json.dumps(st))
        except BaseException:
            proc.kill()
            proc.communicate()
            raise
    finally:
        os.close(fd)
    out, err = proc.communicate(timeout=60)
    after = host.state()
    assert after is not None
    return subprocess.CompletedProcess(argv, proc.returncode, out, err), after


def test_the_bots_confirm_waits_for_the_state_lock_and_never_undoes_a_finish(tmp_path: Path) -> None:
    host = Host(tmp_path, "main", env="SSH_PORT=60022\n")
    since = host.phase1((54321,), 60022)
    proc, after = _finished_meanwhile(host, ["confirm", "--port", "60022", "--since", str(since), "--admin", "77"])
    assert proc.returncode == 0 and "already finished" in proc.stdout, proc.stdout + proc.stderr
    assert after["phase"] == 2 and after.get("bot_confirm") is None, after
    assert not [c for c in host.log("systemctl") if "vpn-bot-ssh-port.service" in c]


def test_the_agents_confirm_reads_the_state_again_under_the_lock(tmp_path: Path) -> None:
    host = Host(tmp_path, "relay")
    since = host.phase1()
    proc, after = _finished_meanwhile(host, ["confirm-session", "--port", "54321", "--since", str(since),
                                             "--local-port", "54321", "--addr", "203.0.113.5", "--listen-wait", "0"])
    assert proc.returncode == 0 and "already finished" in proc.stdout, proc.stdout + proc.stderr
    assert after["phase"] == 2 and "agent_confirm" not in after, after
    assert not host.log("vpn-relay-apply"), "phase 2 did not run a second time"


# --------------------------------------------------------------------------- #
# 3b. A relay without a deploy: the bot's confirmation, the hold, a new port
# --------------------------------------------------------------------------- #
def test_the_agents_session_on_the_new_port_is_the_proof_and_runs_phase2(tmp_path: Path) -> None:
    host = Host(tmp_path, "relay")
    since = host.phase1()
    proc = host.helper("confirm-session", "--port", "54321", "--since", str(since), "--local-port", "54321",
                       "--addr", "203.0.113.5", "--listen-wait", "0")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert host.h(OVERRIDE).read_text(encoding="utf-8") == render(SOCKET_TPL, 54321)
    assert (host.sd / "listening").read_text(encoding="utf-8").split() == ["54321"]
    assert host.log("vpn-relay-apply") == ["vpn-relay-apply apply"]
    state = host.state()
    assert state is not None and state["phase"] == 2 and state["proof"]["kind"] == "agent"
    assert "203.0.113.5" in state["proof"]["detail"]


@pytest.mark.parametrize(
    ("args", "why"),
    [
        (("--local-port", "22"), "came in on 22, not on 54321"),
        (("--since", "1"), "stale"),
        (("--port", "60022", "--local-port", "60022"), "goes to 54321"),
        (("--addr", "not-an-ip"), "not an address"),
    ],
)
def test_a_confirmation_that_did_not_come_over_the_new_port_closes_nothing(
    tmp_path: Path, args: tuple[str, ...], why: str
) -> None:
    host = Host(tmp_path, "relay")
    since = host.phase1()
    base = {"--port": "54321", "--since": str(since), "--local-port": "54321", "--addr": "203.0.113.5"}
    base.update(dict(zip(args[::2], args[1::2], strict=True)))
    before = host.h(OVERRIDE).read_text(encoding="utf-8")
    proc = host.helper("confirm-session", *[x for kv in base.items() for x in kv], "--listen-wait", "0")
    assert proc.returncode == 3 and why in proc.stderr, proc.stdout + proc.stderr
    assert host.h(OVERRIDE).read_text(encoding="utf-8") == before
    assert host.state()["phase"] == 1  # type: ignore[index]


def test_confirm_after_the_timer_finished_the_same_migration_is_ok(tmp_path: Path) -> None:
    """Another proof came first (here main's probe) and `advance` closed 22 before the
    button: «Подтвердить» over the new port is a success, so the bot moves its row."""
    host = Host(tmp_path, "relay")
    since = host.phase1()
    host.put(MARKER, f"tcp=22,54321\nconfirmed_at={_iso(since + 5)}\nconfirmed_by=main-probe\n")
    assert host.helper("advance", "--listen-wait", "0").returncode == 0
    assert host.state()["phase"] == 2  # type: ignore[index]
    ok = host.helper("confirm-session", "--port", "54321", "--since", str(since), "--local-port", "54321",
                     "--addr", "203.0.113.5", "--listen-wait", "0")
    assert ok.returncode == 0 and "already finished" in ok.stdout, ok.stdout + ok.stderr
    assert host.state()["proof"]["kind"] == "relay-probe", "the state is not rewritten"  # type: ignore[index]
    # Not over the new port, or another migration: still refused.
    old = host.helper("confirm-session", "--port", "54321", "--since", str(since), "--local-port", "22",
                      "--addr", "203.0.113.5")
    assert old.returncode == 3 and "came in on 22" in old.stderr
    stale = host.helper("confirm-session", "--port", "54321", "--since", str(since - 1), "--local-port", "54321",
                        "--addr", "203.0.113.5")
    assert stale.returncode == 3 and "stale" in stale.stderr


def test_confirm_session_is_for_a_relay(tmp_path: Path) -> None:
    host = Host(tmp_path, "main", env="SSH_PORT=60022\n")
    since = host.phase1((54321,), 60022)
    proc = host.helper("confirm-session", "--port", "60022", "--since", str(since), "--local-port", "60022",
                       "--addr", "203.0.113.5")
    assert proc.returncode == 3 and "relay only" in proc.stderr


def test_a_held_migration_keeps_the_old_port_against_every_proof(tmp_path: Path) -> None:
    """«Оставить 22»: a proof the helper finds by itself must not close 22 either."""
    host = Host(tmp_path, "relay")
    since = host.phase1()
    host.put(MARKER, f"tcp=22,54321\nconfirmed_at={_iso(since + 5)}\nconfirmed_by=main-probe\n")
    assert host.plan()["action"] == "finish"
    assert host.helper("hold", "--since", str(since)).returncode == 0
    plan = host.plan()
    assert plan["action"] == "wait" and plan["hold"] == "1" and plan["proof"] == "none", plan
    assert "HELD by the bot" in plan["status"]
    before = host.h(OVERRIDE).read_text(encoding="utf-8")
    assert host.helper("advance", "--listen-wait", "0").returncode == 0
    assert host.h(OVERRIDE).read_text(encoding="utf-8") == before, "the timer does not close a held port"
    assert host.helper("unhold", "--since", str(since)).returncode == 0
    assert host.plan()["action"] == "finish"
    assert host.helper("hold", "--since", str(since - 1)).returncode == 3, "a stale button"


def test_begin_moves_a_relay_to_a_new_port_without_a_deploy(tmp_path: Path) -> None:
    host = Host(tmp_path, "relay", listening=(54321,), env="SSH_PORT=60022\n")
    host.with_port_dropin(54321)
    proc = host.helper("begin", "--listen-wait", "0")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert host.h(OVERRIDE).read_text(encoding="utf-8") == render(SOCKET_TPL, 54321, 60022)
    assert host.h(PORT_DROPIN).read_text(encoding="utf-8") == render(PORT_TPL, 54321, 60022)
    assert (host.sd / "listening").read_text(encoding="utf-8").split() == ["54321", "60022"]
    assert host.log("vpn-relay-apply") == ["vpn-relay-apply apply"]
    state = host.state()
    assert state is not None and state["phase"] == 1 and state["from"] == [54321] and state["to"] == 60022
    assert state["hold"] is False and state["agent_confirm"] is None


def test_begin_from_the_package_default_port(tmp_path: Path) -> None:
    host = Host(tmp_path, "relay", listening=(22,))
    proc = host.helper("begin", "--listen-wait", "0")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (host.sd / "listening").read_text(encoding="utf-8").split() == ["22", "54321"]


def test_begin_reverts_when_the_relay_filter_cannot_follow(tmp_path: Path) -> None:
    """nft refuses the new filter: the old one drops the new port — so ssh goes back to
    the old ports, nothing is recorded, and a retry starts over."""
    host = Host(tmp_path, "relay", listening=(54321,), env="SSH_PORT=60022\n")
    host.with_port_dropin(54321)
    before = (host.h(OVERRIDE).read_text(encoding="utf-8"), host.h(PORT_DROPIN).read_text(encoding="utf-8"))
    host.flag("relay-apply.fail")
    proc = host.helper("begin", "--listen-wait", "0")
    assert proc.returncode == 4, proc.stdout + proc.stderr
    assert "would drop 60022" in proc.stderr and "reverted to 54321" in proc.stderr
    assert (host.h(OVERRIDE).read_text(encoding="utf-8"), host.h(PORT_DROPIN).read_text(encoding="utf-8")) == before
    assert (host.sd / "listening").read_text(encoding="utf-8").split() == ["54321"]
    assert host.log("vpn-relay-apply") == ["vpn-relay-apply apply", "vpn-relay-apply apply"], \
        "applied again to the listeners as they are after the revert"
    assert host.state() is None
    retry = host.helper("begin", "--listen-wait", "0")
    assert retry.returncode == 0, retry.stdout + retry.stderr
    assert host.state()["to"] == 60022  # type: ignore[index]


def test_begin_never_closes_the_port_the_caller_came_in_on(tmp_path: Path) -> None:
    """22 -> 54321 waits for proof, the bot is on 54321; a new target 60022 would drop
    54321 — refused before anything changes."""
    host = Host(tmp_path, "relay", env="SSH_PORT=60022\n")
    host.phase1((22,), 54321)
    before = host.h(OVERRIDE).read_text(encoding="utf-8")
    proc = host.helper("begin", "--keep", "54321", "--listen-wait", "0")
    assert proc.returncode == 3 and "came in on 54321" in proc.stderr, proc.stdout + proc.stderr
    assert host.h(OVERRIDE).read_text(encoding="utf-8") == before
    assert host.state()["to"] == 54321  # type: ignore[index]
    # On the old port the bot keeps its session: the new target goes ahead.
    ok = host.helper("begin", "--keep", "22", "--listen-wait", "0")
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert (host.sd / "listening").read_text(encoding="utf-8").split() == ["22", "60022"]


def test_hold_waits_for_the_deploy_lock(tmp_path: Path) -> None:
    """«Оставить» does not write the state while a deploy or `advance` holds the lock."""
    host = Host(tmp_path, "relay")
    since = host.phase1()
    lock = host.h(DEPLOY_LOCK)
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        proc = host.helper("hold", "--since", str(since))
    assert proc.returncode == 3 and "holds the lock" in proc.stderr, proc.stdout + proc.stderr
    assert host.state().get("hold") is not True  # type: ignore[union-attr]
    assert host.helper("hold", "--since", str(since)).returncode == 0
    assert host.state()["hold"] is True  # type: ignore[index]


def test_begin_leaves_a_hand_edited_file_to_a_deploy(tmp_path: Path) -> None:
    host = Host(tmp_path, "relay", listening=(54321,), env="SSH_PORT=60022\n")
    host.put(OVERRIDE, "# edited by hand\n[Socket]\nListenStream=54321\n")
    proc = host.helper("begin", "--listen-wait", "0")
    assert proc.returncode == 3 and "a deploy decides" in proc.stderr
    assert host.state() is None


# --------------------------------------------------------------------------- #
# 4. advance: phase 2 outside a deploy
# --------------------------------------------------------------------------- #
def test_advance_without_a_proof_changes_nothing(tmp_path: Path) -> None:
    host = Host(tmp_path, "relay")
    host.phase1()
    before = host.h(OVERRIDE).read_text(encoding="utf-8")
    proc = host.helper("advance", "--listen-wait", "0")
    assert proc.returncode == 0, proc.stderr
    assert "waiting for proof" in proc.stdout
    assert host.h(OVERRIDE).read_text(encoding="utf-8") == before
    assert not [ln for ln in host.log("systemctl") if "restart" in ln or "daemon-reload" in ln]
    assert host.state()["phase"] == 1  # type: ignore[index]


def test_advance_with_the_relay_probe_closes_the_old_port(tmp_path: Path) -> None:
    host = Host(tmp_path, "relay")
    since = host.phase1()
    host.put(MARKER, f"tcp=22,54321\nconfirmed_at={_iso(since + 5)}\nconfirmed_by=main-probe\n")
    proc = host.helper("advance", "--listen-wait", "0")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert host.h(OVERRIDE).read_text(encoding="utf-8") == render(SOCKET_TPL, 54321)
    assert host.h(PORT_DROPIN).read_text(encoding="utf-8") == render(PORT_TPL, 54321)
    assert (host.sd / "listening").read_text(encoding="utf-8").split() == ["54321"]
    sc = [ln for ln in host.log("systemctl") if ln.split()[1] not in ("show", "is-active")]
    assert sc == ["systemctl daemon-reload", "systemctl restart ssh.socket", "systemctl restart ssh.service"]
    assert host.log("vpn-relay-apply") == ["vpn-relay-apply apply"], "the input filter follows the ports"
    assert host.log("ufw") == [], "a relay never touches ufw"
    state = host.state()
    assert state is not None and state["phase"] == 2 and state["proof"]["kind"] == "relay-probe"
    assert host.plan()["status"].startswith("ssh port: 54321 (SSH_PORT, default); migrated from 22 at ")


def test_advance_on_main_closes_the_old_port_in_ufw_and_keeps_the_new_one(tmp_path: Path) -> None:
    host = Host(tmp_path, "main", env="SSH_PORT=60022\n")
    host.phase1((54321,), 60022)
    host.flag("ufw", "allow 22/tcp|\nallow 54321/tcp|ssh\nallow 443|\nallow 60022/tcp|vpn-bot:ssh-migration\n")
    host.journal(CONN.format(raddr="203.0.113.9", laddr="198.51.100.7", lport=60022))
    proc = host.helper("advance", "--listen-wait", "0")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert host.ufw_rules() == ["allow 22/tcp|", "allow 443|", "allow 60022/tcp|vpn-bot:ssh"], \
        "54321 closed, the migration rule kept (relabelled in place), 22 and 443 untouched"
    assert host.state()["phase"] == 2  # type: ignore[index]


def test_advance_reverts_when_the_new_set_does_not_come_up(tmp_path: Path) -> None:
    host = Host(tmp_path, "relay")
    since = host.phase1()
    host.put(MARKER, f"tcp=22,54321\nconfirmed_at={_iso(since + 5)}\nconfirmed_by=main-probe\n")
    host.flag("socket_stuck")            # restart does not apply the new set: 22 still listens
    proc = host.helper("advance", "--listen-wait", "0")
    assert proc.returncode == 4, proc.stdout + proc.stderr
    assert host.h(OVERRIDE).read_text(encoding="utf-8") == render(SOCKET_TPL, 22, 54321), "reverted"
    assert host.h(PORT_DROPIN).read_text(encoding="utf-8") == render(PORT_TPL, 22, 54321)
    state = host.state()
    assert state is not None and state["phase"] == 1 and "reverted to 22,54321" in state["last_error"]
    assert host.log("vpn-relay-apply") == []


def test_advance_leaves_a_hand_edited_file_to_a_deploy(tmp_path: Path) -> None:
    host = Host(tmp_path, "relay")
    since = host.phase1()
    host.put(MARKER, f"tcp=22,54321\nconfirmed_at={_iso(since + 5)}\nconfirmed_by=main-probe\n")
    host.put(PORT_DROPIN, "Port 22\nPort 54321\nPort 2200\n")
    proc = host.helper("advance", "--listen-wait", "0")
    assert proc.returncode == 3 and "a deploy decides" in proc.stderr
    assert host.h(OVERRIDE).read_text(encoding="utf-8") == render(SOCKET_TPL, 22, 54321)


def test_advance_never_runs_next_to_a_deploy(tmp_path: Path) -> None:
    import fcntl
    host = Host(tmp_path, "relay")
    since = host.phase1()
    host.put(MARKER, f"tcp=22,54321\nconfirmed_at={_iso(since + 5)}\nconfirmed_by=main-probe\n")
    lock = host.h("/run/vpn-bot-deploy.lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("w") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        proc = host.helper("advance", "--listen-wait", "0")
    assert proc.returncode == 0 and "a deploy holds the lock" in proc.stdout
    assert host.state()["phase"] == 1  # type: ignore[index]


def test_phase2_keeps_the_udp_half_of_a_rule_without_a_protocol(tmp_path: Path) -> None:
    """`ufw allow 54321` opens tcp AND udp (ufw(8)); a udp service may share the number
    (Hysteria2). Phase 2 closes tcp only: the same rule for udp first, then the shared one."""
    host = Deploy(tmp_path, "main", env="SSH_PORT=60022\nHYSTERIA2_PORT=54321\n")
    host.phase1((54321,), 60022)
    host.flag("ufw", "allow 54321|ssh\nallow from 10.0.0.0/8 to any port 54321|\nallow 60022/tcp|vpn-bot:ssh-migration\n")
    host.journal(CONN.format(raddr="203.0.113.9", laddr="198.51.100.7", lport=60022))
    proc = host.helper("advance", "--listen-wait", "0")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    rules = host.ufw_rules()
    assert "allow 54321|ssh" not in rules and "allow from 10.0.0.0/8 to any port 54321|" not in rules
    assert "allow 54321/udp|ssh" in rules, rules
    assert "allow from 10.0.0.0/8 to any port 54321 proto udp|" in rules, rules
    assert "allow 60022/tcp|vpn-bot:ssh" in rules
    log = host.log("ufw")
    assert log.index("ufw allow 54321/udp comment ssh") < log.index("ufw delete allow 54321"), "udp first"
    assert "udp 54321 stays open" in proc.stdout


def test_phase2_leaves_a_shared_rule_when_its_udp_half_cannot_be_added(tmp_path: Path) -> None:
    host = Deploy(tmp_path, "main", env="SSH_PORT=60022\n")
    host.phase1((54321,), 60022)
    host.flag("ufw", "allow 54321|\n")
    host.journal(CONN.format(raddr="203.0.113.9", laddr="198.51.100.7", lport=60022))
    host.flag("ufw_fail")                     # every `ufw allow` fails from here
    proc = host.helper("advance", "--listen-wait", "0")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert host.ufw_rules() == ["allow 54321|"], "tcp stays open rather than udp closing"
    assert "left as it is, tcp 54321 stays open" in proc.stdout


def test_the_helper_reenters_the_host_mount_namespace_as_root(monkeypatch: pytest.MonkeyPatch) -> None:
    """The non-root bot runs under ProtectSystem=strict and sudo keeps that mount
    namespace: `confirm` re-executes itself in PID 1's (nsenter), like the other helpers."""
    import importlib.machinery
    import importlib.util
    import sys
    monkeypatch.delenv("VPN_BOT_SSH_PORT_SELFTEST", raising=False)
    monkeypatch.delenv("VPN_BOT_SSH_PORT_HOSTNS", raising=False)
    loader = importlib.machinery.SourceFileLoader("vpn_bot_ssh_port_ns", str(HELPER))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = mod
    loader.exec_module(mod)
    ns = {"/proc/self/ns/mnt": "mnt:[4026532999]", "/proc/1/ns/mnt": "mnt:[4026531841]"}
    monkeypatch.setattr(mod.os, "geteuid", lambda: 0)
    monkeypatch.setattr(mod.os, "readlink", lambda p: ns[p])
    argv = mod.host_mount_namespace_argv(["confirm", "--port", "60022", "--since", "1", "--admin", "5"])
    assert argv[:3] == ["nsenter", "--mount=/proc/1/ns/mnt", "--"] and argv[-7:] == [
        "confirm", "--port", "60022", "--since", "1", "--admin", "5"]
    assert mod.host_mount_namespace_argv(["--role", "relay", "advance"]) is not None
    # A read stays in the caller's sandbox (vpn-bot-host-check.service: ProtectSystem=full).
    assert mod.host_mount_namespace_argv(["--env", "/x", "plan"]) is None
    ns["/proc/self/ns/mnt"] = ns["/proc/1/ns/mnt"]
    assert mod.host_mount_namespace_argv(["confirm"]) is None, "already in the host namespace"
    ns["/proc/self/ns/mnt"] = "mnt:[4026532999]"
    monkeypatch.setenv("VPN_BOT_SSH_PORT_HOSTNS", "1")
    assert mod.host_mount_namespace_argv(["confirm"]) is None, "never twice"
    monkeypatch.delenv("VPN_BOT_SSH_PORT_HOSTNS")
    monkeypatch.setattr(mod.os, "geteuid", lambda: 1000)
    assert mod.host_mount_namespace_argv(["confirm"]) is None, "only as root"


def test_firewall_open_adds_a_migration_rule_and_undo_removes_only_that(tmp_path: Path) -> None:
    host = Host(tmp_path, "main", env="SSH_PORT=60022\n")
    host.flag("ufw", "allow 54321/tcp|\n")
    opened = host.helper("firewall-open", "--port", "60022")
    assert opened.returncode == 0 and opened.stdout.splitlines()[-1] == "added=yes"
    assert host.ufw_rules() == ["allow 54321/tcp|", "allow 60022/tcp|vpn-bot:ssh-migration"]
    assert host.helper("firewall-undo", "--port", "60022").returncode == 0
    assert host.ufw_rules() == ["allow 54321/tcp|"]
    # Already open by the operator: nothing added, so nothing to undo either.
    host.flag("ufw", "allow 60022/tcp|mine\n")
    out = host.helper("firewall-open", "--port", "60022").stdout
    assert "already allows 60022/tcp" in out and out.splitlines()[-1] == "added=no"
    host.helper("firewall-undo", "--port", "60022")
    assert host.ufw_rules() == ["allow 60022/tcp|mine"]


def test_env_reader_is_deploy_shs(tmp_path: Path) -> None:
    """The helper reads SSH_PORT/NODE_ROLE with deploy.sh's env_sed_val semantics."""
    matrix = ["K=7\n", 'K="7"\n', "K='7'\n", " export K = 7 # c\n", "K=1\nK=7\n", "K=7\nK=\n", "# K=7\n",
              "KX=7\n", "K=7\r\n", 'K="7"\r\n', "K=7#c\n", ""]
    for text in matrix:
        env = tmp_path / "e.env"
        env.write_text(text, encoding="utf-8")
        drv = (f'set -uo pipefail\nexport DEPLOY_SELFTEST=1\nsource "{DEPLOY_SH}"\n'
               f'VENV=/nonexistent; VENV_PREV=/nonexistent; WT=""; STAGE=""\nENV_FILE="{env}"\n'
               'printf "[%s]" "$(env_sed_val K)"\n')
        want = subprocess.run(["bash", "-c", drv], capture_output=True, text=True, check=False).stdout
        code = ("import importlib.machinery, importlib.util, sys\n"
                f"l = importlib.machinery.SourceFileLoader('h', {str(HELPER)!r})\n"
                "s = importlib.util.spec_from_loader('h', l); m = importlib.util.module_from_spec(s)\n"
                "sys.modules['h'] = m; l.exec_module(m)\n"
                f"print('[' + m.env_sed_val(open({str(env)!r}, newline='').read(), 'K') + ']', end='')\n")
        got = subprocess.run(["python3", "-I", "-c", code], capture_output=True, text=True, check=False)
        assert got.stdout == want, (text, got.stdout, want, got.stderr)


# --------------------------------------------------------------------------- #
# 5. deploy.sh: Phase 1 plan, the render=ssh-port files, phase 1 / phase 2, rollback
# --------------------------------------------------------------------------- #
PHASE1 = 'ssh_port_phase1 "$APP_DIR"; host_state_phase1 "$APP_DIR"; echo PHASE1-OK\n'
PHASE2 = (
    'readarray -t _p < <(managed_host_stage_paths); stage_host_paths "${_p[@]}" "$(ssh_port_state_path)"\n'
    "ssh_port_phase2_pre\ninstall_managed_host_files\nssh_port_phase2_post\necho PHASE2-OK\n"
    "ssh_port_after_deploy\necho \"FINAL: ${SSH_FINAL_STATUS}\"\n"
)
FAIL_LATER = (
    'readarray -t _p < <(managed_host_stage_paths); stage_host_paths "${_p[@]}" "$(ssh_port_state_path)"\n'
    "ssh_port_phase2_pre\ninstall_managed_host_files\nssh_port_phase2_post\n"
    'rollback_now "a later step failed"\n'
)


class Deploy(Host):
    """The same fake host, deployed by scripts/deploy.sh (DEPLOY_SELFTEST seam)."""

    def __init__(self, tmp: Path, role: str = "main", **kw: Any) -> None:
        super().__init__(tmp, role, **kw)
        self.repo = tmp / "repo"
        for rel in ("scripts/vpn-bot-ssh-port", "deploy/host/ssh/ssh.socket-override.conf",
                    "deploy/host/ssh/00-vpn-bot-port.conf"):
            dst = self.repo / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes((ROOT / rel).read_bytes())
        self.stage = tmp / "stage"
        self.stage.mkdir()
        self.unitdir = self.h("/etc/systemd/system")
        self.unitdir.mkdir(parents=True, exist_ok=True)
        # deploy.sh creates a missing drop-in directory with `install -d -o root -g root`:
        # the suite also runs unprivileged (CI), so `install` is the same stub as in
        # tests/test_deploy_host_state.py — it copies and sets the mode, never the owner.
        from test_deploy_host_state import INSTALL
        _stub(self.stub / "install", INSTALL)

    def entries(self) -> list[str]:
        import grp
        import pwd
        owner = f"{pwd.getpwuid(os.getuid()).pw_name}:{grp.getgrgid(os.getgid()).gr_name}"
        return [
            f"deploy/host/ssh/ssh.socket-override.conf|{self.h(OVERRIDE)}|0644|{owner}|ssh|{self.role}|render=ssh-port",
            f"deploy/host/ssh/00-vpn-bot-port.conf|{self.h(PORT_DROPIN)}|0644|{owner}|ssh|{self.role}|render=ssh-port",
        ]

    def deploy(self, body: str, **knobs: str) -> subprocess.CompletedProcess[str]:
        entries = "\n".join(f'  "{e}"' for e in self.entries())
        knob_lines = "".join(f'{k}="{v}"\n' for k, v in knobs.items())
        driver = self.tmp / "driver.sh"
        driver.write_text(
            "set -uo pipefail\nexport DEPLOY_SELFTEST=1\n"
            f'source "{DEPLOY_SH}"\n'
            'VENV=/nonexistent; VENV_PREV=/nonexistent; WT=""\n'
            f'STAGE="{self.stage}"; APP_DIR="{self.repo}"; ENV_FILE="{self.env_file}"\n'
            f'MH_SELFTEST_ROOT="{self.tmp}"; SSH_PORT_ROOT="{self.root}"\n'
            f'SYSTEMD_UNIT_DIR="{self.unitdir}"; SSHD_CONFIG="{self.h("/etc/ssh/sshd_config")}"\n'
            "SSH_LISTEN_WAIT=1; ABSENT_REF_PATHS=(); UNMANAGED_SCAN_DIRS=(); CONFFILE_REPORT_PATHS=()\n"
            f"ALLOW_SSH_CHANGE=0; ALLOW_UNIT_DRIFT=0; PHASE1_ONLY=0; NODE_ROLE={self.role}\n"
            f"MANAGED_HOST_FILES=(\n{entries}\n)\nOUT_OF_REPO_HELPERS=()\n"
            'ssh_banner_ok() { [[ ! -f "$SD/no_banner_$1" ]]; }\n'
            'rollback() { set +e; echo "ROLLBACK_CALLED"; host_files_rollback; exit 42; }\n'
            'relay_rollback() { set +e; echo "RELAY_ROLLBACK_CALLED"; host_files_rollback; exit 43; }\n'
            + knob_lines + body,
            encoding="utf-8",
        )
        proc = subprocess.run(["bash", str(driver)], cwd=str(self.tmp), env=self.env_run(),
                              capture_output=True, text=True, check=False, timeout=120)
        proc.stdout = proc.stdout + "\n--STDERR--\n" + proc.stderr
        return proc

    def mutating(self) -> list[str]:
        reads = {"show", "is-active", "is-enabled", "cat"}
        return [ln for ln in self.log("systemctl") if ln.split()[1] not in reads]


def test_deploy_relay_phase1_listens_on_both_ports_without_the_knob(tmp_path: Path) -> None:
    host = Deploy(tmp_path, "relay", listening=(22,))
    proc = host.deploy(PHASE1 + PHASE2)
    assert proc.returncode == 0, proc.stdout
    assert "ssh port: migrating 22 -> 54321 (phase 1 starts now: ssh.socket listens on both" in proc.stdout
    assert host.h(OVERRIDE).read_text(encoding="utf-8") == render(SOCKET_TPL, 22, 54321)
    assert host.h(PORT_DROPIN).read_text(encoding="utf-8") == render(PORT_TPL, 22, 54321)
    assert any(" -d " in f" {ln} " and "ssh.socket.d" in ln for ln in host.log("install")), \
        "the relay had no ssh.socket.d: the deploy creates it"
    assert (host.sd / "listening").read_text(encoding="utf-8").split() == ["22", "54321"], "22 never stops"
    assert "ssh port: ssh.socket holds exactly 22 54321" in proc.stdout
    state = host.state()
    assert state is not None and state["phase"] == 1 and state["from"] == [22] and state["to"] == 54321
    assert "FINAL: ssh port: migrating 22 -> 54321 (waiting for proof: main's probe of tcp 54321" in proc.stdout
    assert "systemctl start vpn-bot-ssh-port.service" in host.log("systemctl"), "the proof is looked for at once"
    assert host.log("ufw") == []


def test_deploy_main_phase1_opens_the_new_port_in_ufw_first(tmp_path: Path) -> None:
    host = Deploy(tmp_path, "main", listening=(54321,), env="SSH_PORT=60022\n")
    host.flag("ufw", "allow 22/tcp|\nallow 54321/tcp|\n")
    proc = host.deploy(PHASE1 + PHASE2)
    assert proc.returncode == 0, proc.stdout
    # override.conf differs from the repo rendering, but it IS the rendering of what
    # listens now: a migration step — no ALLOW_SSH_CHANGE.
    assert "a migration step from 54321" in proc.stdout
    assert "allow 60022/tcp|vpn-bot:ssh-migration" in host.ufw_rules()
    assert "allow 54321/tcp|" in host.ufw_rules(), "the old port is not touched in phase 1"
    ufw_at = (host.logs / "ufw.log").stat().st_mtime_ns
    assert host.h(OVERRIDE).read_text(encoding="utf-8") == render(SOCKET_TPL, 54321, 60022)
    assert ufw_at <= host.h(OVERRIDE).stat().st_mtime_ns, "the firewall opens before the socket listens"
    assert (host.sd / "listening").read_text(encoding="utf-8").split() == ["54321", "60022"]
    assert host.state()["phase"] == 1  # type: ignore[index]


def test_deploy_phase1_failure_rolls_back_files_state_and_the_ufw_rule(tmp_path: Path) -> None:
    host = Deploy(tmp_path, "main", listening=(54321,), env="SSH_PORT=60022\n")
    host.flag("ufw", "allow 54321/tcp|\n")
    host.flag("socket_stuck")                 # the new set never comes up
    proc = host.deploy(PHASE1 + PHASE2)
    assert proc.returncode == 42, proc.stdout
    assert "NOT listening on :60022" in proc.stdout
    assert host.h(OVERRIDE).read_text(encoding="utf-8") == render(SOCKET_TPL, 54321)
    assert not host.h(PORT_DROPIN).exists()
    assert host.state() is None
    assert host.ufw_rules() == ["allow 54321/tcp|"], "the rule phase 1 opened is gone again"
    assert host.mutating()[-2:] == ["systemctl restart ssh.socket", "systemctl restart ssh.service"]


def test_a_rollback_undoes_only_a_firewall_rule_this_deploy_added(tmp_path: Path) -> None:
    """A migration whose state file was lost: both ports listen and its UFW rule is
    there. The plan starts phase 1 again; firewall-open adds nothing — so a rollback
    must not delete that rule (the restored host listens on both ports again)."""
    host = Deploy(tmp_path, "main", listening=(54321,), env="SSH_PORT=60022\n")
    host.phase1((54321,), 60022)
    host.h(STATE).unlink()
    host.flag("ufw", "allow 54321/tcp|\nallow 60022/tcp|vpn-bot:ssh-migration\n")
    proc = host.deploy(PHASE1 + FAIL_LATER)
    assert proc.returncode == 42, proc.stdout
    assert "ufw already allows 60022/tcp" in proc.stdout and "added=" not in proc.stdout
    assert host.ufw_rules() == ["allow 54321/tcp|", "allow 60022/tcp|vpn-bot:ssh-migration"]
    assert "ssh port firewall" not in proc.stdout, "nothing to undo"


def test_deploy_a_later_failure_rolls_phase1_back_too(tmp_path: Path) -> None:
    host = Deploy(tmp_path, "relay", listening=(22,))
    proc = host.deploy(PHASE1 + FAIL_LATER)
    assert proc.returncode == 43, proc.stdout
    # Phase 1 got all the way through before the later step failed.
    assert "ssh port: phase 1 — ssh.socket listens on 22,54321" in proc.stdout
    assert "a later step failed" in proc.stdout
    assert not host.h(OVERRIDE).exists() and not host.h(PORT_DROPIN).exists()
    assert host.state() is None, "the state file Phase 2 wrote is removed again"
    assert host.mutating()[-1] == "systemctl restart ssh.service"


def test_deploy_main_already_on_ssh_port_changes_nothing_but_the_port_dropin(tmp_path: Path) -> None:
    host = Deploy(tmp_path, "main", listening=(54321,))
    host.flag("ufw", "allow 22/tcp|\nallow 54321/tcp|\n")
    before = host.h(OVERRIDE).read_text(encoding="utf-8")
    proc = host.deploy(PHASE1 + PHASE2)
    assert proc.returncode == 0, proc.stdout
    assert "ssh port: 54321 (SSH_PORT, default)" in proc.stdout
    assert host.h(OVERRIDE).read_text(encoding="utf-8") == before
    assert host.h(PORT_DROPIN).read_text(encoding="utf-8") == render(PORT_TPL, 54321)
    assert host.mutating() == ["systemctl reload ssh.service"], "no socket restart, no new port"
    assert [ln for ln in host.log("ufw") if not ln.startswith("ufw show")] == []
    assert host.state() is None
    # And the next deploy finds everything in sync.
    for f in ("systemctl.log", "ufw.log"):
        (host.logs / f).unlink(missing_ok=True)
    proc = host.deploy(PHASE1 + PHASE2)
    assert proc.returncode == 0 and host.mutating() == [], proc.stdout


def test_deploy_without_a_proof_leaves_phase1_as_it_is(tmp_path: Path) -> None:
    host = Deploy(tmp_path, "relay")
    host.phase1()
    proc = host.deploy(PHASE1 + PHASE2)
    assert proc.returncode == 0, proc.stdout
    assert "ssh port: migrating 22 -> 54321 (waiting for proof:" in proc.stdout
    assert host.h(OVERRIDE).read_text(encoding="utf-8") == render(SOCKET_TPL, 22, 54321)
    assert host.mutating() == ["systemctl start vpn-bot-ssh-port.service"]
    assert host.state()["phase"] == 1  # type: ignore[index]


def _prove(host: Deploy, kind: str, since: int, new: int) -> None:
    if kind == "relay-probe":
        host.put(MARKER, f"tcp=22,{new}\nconfirmed_at={_iso(since + 5)}\nconfirmed_by=main-probe\n")
    elif kind == "journal":
        host.journal(CONN.format(raddr="203.0.113.9", laddr="198.51.100.7", lport=new))
    else:
        state = host.state()
        assert state is not None
        state["bot_confirm"] = {"port": new, "admin_id": 5, "at": since + 30}
        host.put(STATE, json.dumps(state))


@pytest.mark.parametrize(("role", "kind"), [("relay", "relay-probe"), ("relay", "journal"),
                                            ("main", "journal"), ("main", "bot")])
def test_deploy_each_proof_leads_to_phase2(tmp_path: Path, role: str, kind: str) -> None:
    old, new = ((22,), 54321) if role == "relay" else ((54321,), 60022)
    host = Deploy(tmp_path, role, listening=old, env="" if role == "relay" else "SSH_PORT=60022\n")
    since = host.phase1(old, new)
    if role == "main":
        host.flag("ufw", f"allow 22/tcp|\nallow {old[0]}/tcp|\nallow {new}/tcp|vpn-bot:ssh-migration\n")
    _prove(host, kind, since, new)
    proc = host.deploy(PHASE1 + PHASE2)
    assert proc.returncode == 0, proc.stdout
    assert f"— proven ({kind}:" in proc.stdout
    assert host.h(OVERRIDE).read_text(encoding="utf-8") == render(SOCKET_TPL, new)
    assert host.h(PORT_DROPIN).read_text(encoding="utf-8") == render(PORT_TPL, new)
    assert (host.sd / "listening").read_text(encoding="utf-8").split() == [str(new)]
    assert f"ssh.socket holds exactly {new}; {old[0]} no longer listens" in proc.stdout
    state = host.state()
    assert state is not None and state["phase"] == 2 and state["proof"]["kind"] == kind
    assert f"FINAL: ssh port: {new} (SSH_PORT" in proc.stdout
    if role == "main":
        assert host.ufw_rules() == ["allow 22/tcp|", f"allow {new}/tcp|vpn-bot:ssh"], "the old port closed after DEPLOY OK"


def test_deploy_phase2_failure_rolls_back_to_both_ports(tmp_path: Path) -> None:
    host = Deploy(tmp_path, "relay")
    since = host.phase1()
    _prove(host, "relay-probe", since, 54321)
    host.flag("socket_stuck")                 # 22 keeps listening: not the planned set
    proc = host.deploy(PHASE1 + PHASE2)
    assert proc.returncode == 43, proc.stdout
    assert "ssh port check failed after the change" in proc.stdout
    assert "port 22 still listens" in proc.stdout
    assert host.h(OVERRIDE).read_text(encoding="utf-8") == render(SOCKET_TPL, 22, 54321)
    assert host.h(PORT_DROPIN).read_text(encoding="utf-8") == render(PORT_TPL, 22, 54321)
    assert host.state()["phase"] == 1  # type: ignore[index]


def test_a_hand_edited_ssh_port_file_still_needs_the_knob(tmp_path: Path) -> None:
    host = Deploy(tmp_path, "main", listening=(54321,))
    host.put(OVERRIDE, render(SOCKET_TPL, 54321) + "Backlog=4096\n")
    proc = host.deploy(PHASE1 + PHASE2)
    assert proc.returncode == 1, proc.stdout
    assert "refusing to deploy without ALLOW_SSH_CHANGE=1; nothing was changed" in proc.stdout
    assert host.mutating() == [] and host.log("ufw") == []


def test_deploy_refuses_a_service_port_in_phase1_before_any_change(tmp_path: Path) -> None:
    host = Deploy(tmp_path, "main", listening=(54321,), env="SSH_PORT=443\n")
    proc = host.deploy(PHASE1 + PHASE2)
    assert proc.returncode == 1, proc.stdout
    assert "ssh port: REFUSED — SSH_PORT=443 is the port of XRAY_PUBLIC_PORT" in proc.stdout
    assert "nothing was changed" in proc.stdout and "PHASE1-OK" not in proc.stdout
    assert host.mutating() == [] and host.log("ufw") == [] and not host.h(PORT_DROPIN).exists()


def test_inspection_mode_reports_a_refusal(tmp_path: Path) -> None:
    host = Deploy(tmp_path, "relay", listening=(22,), env="SSH_PORT=443\n")
    proc = host.deploy(PHASE1 + "ssh_port_report_block\n", PHASE1_ONLY="1")
    assert proc.returncode == 0, proc.stdout
    assert "PHASE1_ONLY=1: reported, not fatal in inspection mode — a real deploy stops here" in proc.stdout
    assert "cannot-render" in proc.stdout and "PHASE1-OK" in proc.stdout


def test_ssh_port_phase1_runs_before_the_host_file_scan_in_both_roles() -> None:
    text = DEPLOY_SH.read_text(encoding="utf-8")
    # mh_ssh_comment_steps sits between them: it reads the MH_SSH_STEP that
    # ssh_port_phase1 resets, and the scan reads what it marks.
    assert 'ssh_port_phase1 "$WT"\nmh_ssh_comment_steps "$WT"\nhost_state_phase1 "$WT"' in text
    # The relay's: inside its DEPLOY_ROLLBACK guard (a release rollback leaves host files alone).
    assert (
        '    ssh_port_phase1 "$WT"\n    relay_personal_key_phase1 "$WT"\n    mh_ssh_comment_steps "$WT"\n'
        '    host_state_phase1 "$WT"'
        in text
    )
    assert "ssh_port_phase2_pre\ninstall_managed_host_files\nssh_port_phase2_post" in text
    assert "    ssh_port_phase2_pre\n    install_managed_host_files\n" in text


# --------------------------------------------------------------------------- #
# 6. The host check: family ssh-port
# --------------------------------------------------------------------------- #
def _hc_lab(tmp_path: Path, role: str, *, listen: tuple[int, ...], sshd_ports: tuple[int, ...], env: str = "") -> Any:
    from test_host_check import HostLab, _stub as hc_stub
    lab = HostLab(tmp_path)
    for rel in ("scripts/vpn-bot-ssh-port", "deploy/host/ssh/ssh.socket-override.conf",
                "deploy/host/ssh/00-vpn-bot-port.conf"):
        lab.repo_file(rel, (ROOT / rel).read_text(encoding="utf-8"))
    hc_stub(lab.stub / "journalctl", 'cat "$SD/journal" 2>/dev/null; exit 0\n')
    hc_stub(lab.stub / "ip", IP)
    lab.env.write_text(("NODE_ROLE=relay\n" if role == "relay" else "") + env, encoding="utf-8")
    if role == "relay":
        lab.host("root/.ssh/authorized_keys", AGENT_KEY_LINE + OPERATOR_KEY_LINE)
    lab.unit("ssh.socket", ActiveState="active",
             Listen="\nListen=".join(f"0.0.0.0:{p} (Stream)" for p in listen))
    lab.flag("ss", "".join(f'LISTEN 0 4096 0.0.0.0:{p} 0.0.0.0:* users:(("systemd",pid=1,fd=50))\n' for p in listen))
    (lab.sd / "sshd_T").write_text("".join(f"port {p}\n" for p in sshd_ports), encoding="utf-8")
    return lab


def _ssh_rows(res: Any) -> list[tuple[str, str, str, str, str]]:
    return [r for r in res.rows if r[1] == "ssh-port"]


def test_host_check_mismatch_when_ssh_port_is_not_where_ssh_listens(tmp_path: Path) -> None:
    lab = _hc_lab(tmp_path, "relay", listen=(22,), sshd_ports=(22,))
    res = lab.run(role="relay")
    rows = _ssh_rows(res)
    assert [r[0] for r in rows] == ["MISMATCH"], res.out
    assert "SSH_PORT=54321, but ssh.socket listens on 22 and no migration has started" in rows[0][4]
    assert res.rc == 1
    # Phase 1 of a deploy: the deploy starts it now.
    pre = _ssh_rows(lab.run("--pre-install", role="relay"))
    assert [r[0] for r in pre] == ["PENDING"] and "phase 1 starts now" in pre[0][4]


def test_host_check_phase1_is_pending_with_its_reason(tmp_path: Path) -> None:
    lab = _hc_lab(tmp_path, "relay", listen=(22, 54321), sshd_ports=(22, 54321))
    lab.host(STATE.lstrip("/"), json.dumps({"version": 1, "from": [22], "to": 54321, "phase": 1,
                                            "since": int(time.time()) - 60}))
    res = lab.run(role="relay")
    rows = _ssh_rows(res)
    assert [r[0] for r in rows] == ["PENDING"], res.out
    assert rows[0][4].startswith("ssh port: migrating 22 -> 54321 (waiting for proof:")
    assert res.rc == 0


def test_host_check_after_phase2_checks_the_fallback_port(tmp_path: Path) -> None:
    lab = _hc_lab(tmp_path, "main", listen=(54321,), sshd_ports=(54321,))
    res = lab.run()
    assert {(r[0], r[2]) for r in _ssh_rows(res)} == {("OK", "ssh.socket"), ("OK", "fallback")}, res.out
    (lab.sd / "sshd_T").write_text("port 22\n", encoding="utf-8")     # the Port drop-in not in effect
    res = lab.run()
    bad = [r for r in _ssh_rows(res) if r[0] == "MISMATCH"]
    assert bad and bad[0][2] == "fallback" and "sshd -T would listen on 22, not on SSH_PORT=54321" in bad[0][4]


def test_host_check_refused_ssh_port_is_a_mismatch(tmp_path: Path) -> None:
    lab = _hc_lab(tmp_path, "main", listen=(54321,), sshd_ports=(54321,), env="SSH_PORT=443\n")
    rows = _ssh_rows(lab.run())
    assert [r[0] for r in rows] == ["MISMATCH"] and "XRAY_PUBLIC_PORT" in rows[0][4]


# --------------------------------------------------------------------------- #
# 7. The bot: one message per step, «Подтвердить» runs the helper
# --------------------------------------------------------------------------- #
class _Meta:
    def __init__(self) -> None:
        self.data: dict[str, str] = {}

    async def get_meta(self, key: str) -> str | None:
        return self.data.get(key)

    async def set_meta(self, key: str, value: str) -> None:
        self.data[key] = value


class _Runner:
    def __init__(self, rc: int = 0) -> None:
        self.calls: list[tuple[str, list[str]]] = []
        self.rc = rc

    async def run(self, helper: Path, args: Any, **_: Any) -> Any:
        from models.dto import ShellResult
        self.calls.append((str(helper), list(args)))
        return ShellResult(args=(str(helper), *args), returncode=self.rc, stdout="confirmed: 60022\n", stderr="")


def test_bot_tells_each_step_once_and_confirms_through_the_helper(tmp_path: Path) -> None:
    from services.ssh_port import SshPortConfirmError, SshPortMonitor, parse_callback_data

    state = tmp_path / "ssh-migration.json"
    sent: list[tuple[str, Any]] = []

    async def send(text: str, markup: Any) -> None:
        sent.append((text, markup))

    meta, runner = _Meta(), _Runner()
    mon = SshPortMonitor(store=meta, admin_ids=frozenset({5}), path=state, runner=runner,  # type: ignore[arg-type]
                         send=send)

    async def scenario() -> None:
        await mon.check_once()
        assert sent == [], "no migration, no message"
        state.write_text(json.dumps({"from": [54321], "to": 60022, "phase": 1, "since": 1700000000}))
        await mon.check_once()
        await mon.check_once()
        assert len(sent) == 1, "phase 1 is told once"
        text, markup = sent[0]
        assert "54321 → 60022" in text and "60022" in text
        data = markup.inline_keyboard[0][0].callback_data
        assert parse_callback_data(data) == (60022, 1700000000)
        # A restart (a new monitor on the same database) does not repeat it.
        again = SshPortMonitor(store=meta, admin_ids=frozenset({5}), path=state, send=send)
        await again.check_once()
        assert len(sent) == 1
        with pytest.raises(SshPortConfirmError):
            await mon.confirm(5, 60022, 1699999999)          # a button of another migration
        assert await mon.confirm(5, 60022, 1700000000) == "confirmed: 60022"
        assert runner.calls == [("/usr/local/sbin/vpn-bot-ssh-port",
                                 ["confirm", "--port", "60022", "--since", "1700000000", "--admin", "5"])]
        state.write_text(json.dumps({"from": [54321], "to": 60022, "phase": 2, "since": 1700000000,
                                     "done_iso": "2026-11-12T10:00:00Z",
                                     "proof": {"kind": "bot", "detail": "superadmin 5 pressed it"}}))
        await mon.check_once()
        await mon.check_once()
        assert len(sent) == 2 and "superadmin 5 pressed it" in sent[1][0] and sent[1][1] == with_ok()
        with pytest.raises(SshPortConfirmError):
            await mon.confirm(5, 60022, 1700000000)          # done: nothing waits any more

    asyncio.run(scenario())



def test_a_called_off_migration_is_told_once_and_only_if_its_start_was(tmp_path: Path) -> None:
    """Audit Z07-014: the docs listed the start and done messages only. The "called off"
    message goes out once, and only for a migration whose start the superadmins were told
    of; both docs now say so."""
    from services.ssh_port import SshPortMonitor

    state = tmp_path / "ssh-migration.json"
    sent: list[str] = []

    async def send(text: str, _markup: Any) -> None:
        sent.append(text)

    meta = _Meta()
    mon = SshPortMonitor(store=meta, admin_ids=frozenset({5}), path=state, send=send)

    def phase(n: int, since: int) -> None:
        state.write_text(json.dumps({"from": [54321], "to": 60022, "phase": n, "since": since}))

    async def scenario() -> None:
        phase(0, 1700000000)                 # called off before the bot saw phase 1
        await mon.check_once()
        assert sent == [], "nothing was started, nothing is called off"
        phase(1, 1700000100)
        await mon.check_once()
        phase(0, 1700000100)
        await mon.check_once()
        await SshPortMonitor(store=meta, admin_ids=frozenset({5}), path=state, send=send).check_once()
        assert len(sent) == 2 and "54321" in sent[1] and "60022" in sent[1], sent

    asyncio.run(scenario())
    en, ru = (" ".join((ROOT / "docs" / name).read_text(encoding="utf-8").split())
              for name in ("host-state.md", "host-state.ru.md"))
    assert "when the migration is called off" in en and "only if it had told them that phase 1 started" in en
    assert "об отмене переезда" in ru and "только если он сообщал о старте фазы 1" in ru


class _Cb:
    """A callback query from a chat of *chat_type* (a forward into a group keeps the button)."""

    def __init__(self, data: str, chat_type: str) -> None:
        from types import SimpleNamespace

        self.data = data
        self.from_user = SimpleNamespace(id=5)
        self.edits: list[tuple[str, Any]] = []
        self.message = SimpleNamespace(chat=SimpleNamespace(id=-100, type=chat_type), message_id=1, edit_text=self._edit_text)
        self.alerts: list[tuple[str | None, bool | None]] = []

    async def answer(self, text: str | None = None, show_alert: bool | None = None, **_: Any) -> None:
        self.alerts.append((text, show_alert))

    async def _edit_text(self, text: str, reply_markup: Any = None) -> None:
        self.edits.append((text, reply_markup))


class _Calls:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []

    async def outdated(self, *_: Any) -> bool:
        return False

    async def get(self, *_: Any) -> Any:
        raise RuntimeError("the relay's status is not needed here")

    async def require_superadmin(self, user_id: int) -> None:
        self.calls.append(("require_superadmin", user_id))

    async def confirm(self, *args: Any) -> str:
        self.calls.append(("confirm", *args))
        return "confirmed"


@pytest.mark.parametrize("data", ["sshport:ok:60022:1700000000", "sshport:r:ok:1:54321:1763460000"])
def test_the_ssh_port_buttons_work_in_a_private_chat_only(data: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Audit Z07-006: «Подтвердить» asks for a TOTP code, typed into the chat the button
    is in — a group, after a forward. The button is refused there before anything else."""
    from types import SimpleNamespace

    from bot.handlers import ssh_port as handlers
    from i18n import t

    seen = _Calls()
    services = SimpleNamespace(users=seen, ssh_port=seen, relays=seen, totp=None)
    relay = ":r:" in data

    def run(cb: _Cb) -> None:
        if relay:
            asyncio.run(handlers.relay_ssh_port_button(cb, None, services))  # type: ignore[arg-type]
        else:
            asyncio.run(handlers.ssh_port_confirm(cb, services, None))  # type: ignore[arg-type]

    cb = _Cb(data, "supergroup")
    run(cb)
    assert seen.calls == [] and cb.alerts == [(t("admin_private_only_text"), True)]
    if not relay:
        checked: list[str] = []

        async def private(callback: Any, text: str | None = None) -> bool:
            checked.append(callback.message.chat.type)
            return True

        monkeypatch.setattr(handlers, "ensure_private_chat", private)
        cb = _Cb(data, "private")
        run(cb)
        assert checked == ["private"] and ("confirm", 5, 60022, 1700000000) in seen.calls, seen.calls
        assert cb.edits == [(t("ssh_port_confirmed", port=60022, line="confirmed"), with_ok())], "the card is the result"


def test_a_relay_confirm_that_fails_before_its_steps_still_says_why(monkeypatch: pytest.MonkeyPatch) -> None:
    """Audit Z07-009: steps_text was set only in the inner `finally`; a ServiceError
    before it (the progress message itself) hit an unbound local — a generic error
    instead of relay_ssh_port_failed with the reason."""
    from types import SimpleNamespace

    from bot.handlers import ssh_port as handlers
    from i18n import t
    from services.errors import ServiceError

    async def ok(*_: Any) -> bool:
        return True

    class _Broken:
        def __init__(self, *_: Any, **__: Any) -> None:
            pass

        async def push(self, *_: Any, **__: Any) -> None:
            raise ServiceError("the progress message cannot be shown")

    shown: list[str] = []

    async def screen(_services: Any, _actor: int, _relay_id: int, notice: str | None = None) -> tuple[str, Any]:
        return notice or "", with_ok()

    async def edit(_message: Any, text: str, **_: Any) -> bool:
        shown.append(text)
        return True

    async def waiting(*_: Any) -> bool:
        return False

    monkeypatch.setattr(handlers, "ensure_private_chat", ok)
    monkeypatch.setattr(handlers, "_outdated", waiting)
    monkeypatch.setattr(handlers, "ProgressMessage", _Broken)
    monkeypatch.setattr(handlers, "_relay_screen", screen)
    monkeypatch.setattr("bot.messages.safe_edit_message_text", edit)
    seen = _Calls()
    cb = _Cb("sshport:r:ok:1:54321:1763460000", "private")
    asyncio.run(handlers.relay_ssh_port_button(cb, None, SimpleNamespace(users=seen, relays=seen, totp=None)))  # type: ignore[arg-type]
    assert len(shown) == 1 and shown[0].startswith(t("relay_ssh_port_failed", error="").split(":")[0]), shown
    assert "the progress message cannot be shown" in shown[0]


def test_the_sudoers_grant_is_the_confirm_verb_only() -> None:
    text = (ROOT / "deploy/sudoers.d/vpn-bot.example").read_text(encoding="utf-8")
    grants = [ln.strip().rstrip(",\\").strip() for ln in text.splitlines() if "vpn-bot-ssh-port" in ln and not ln.lstrip().startswith("#")]
    assert grants == ["/usr/local/sbin/vpn-bot-ssh-port confirm *"]
    assert "VPN_BOT_SSH_PORT" in text.split("vpn-bot ALL=(root) NOPASSWD:", 1)[1]


# --------------------------------------------------------------------------- #
# The bot and a relay's migration (its agent's status)
# --------------------------------------------------------------------------- #
RELAY_PLAN = {"ssh_port": "54321", "current": "22,54321", "state": "phase1", "action": "wait", "from": "22",
              "to": "54321", "since": "1763460000", "hold": "0", "proof": "none", "status": "x"}


class _Relay:
    def __init__(self, relay_id: int = 7, name: str = "ru1") -> None:
        self.id, self.name = relay_id, name


def test_a_relay_in_phase1_is_asked_once_in_bold_with_both_buttons(tmp_path: Path) -> None:
    from services.ssh_port import SshPortMonitor, parse_relay_callback

    meta = _Meta()
    sent: list[tuple[str, Any]] = []

    async def send(text: str, markup: Any) -> None:
        sent.append((text, markup))

    monitor = SshPortMonitor(store=meta, admin_ids=frozenset({1}), path=tmp_path / "none.json", send=send)

    async def go() -> None:
        await monitor.relay_status(_Relay(), {"ssh_migration": RELAY_PLAN})
        await monitor.relay_status(_Relay(), {"ssh_migration": RELAY_PLAN})       # told: not again
        await monitor.relay_status(_Relay(8, "ru2"), {"ssh_migration": {**RELAY_PLAN, "hold": "1"}})  # kept
        await monitor.relay_status(_Relay(9, "ru3"), {"ssh_migration": {**RELAY_PLAN, "state": "done", "action": "steady"}})
        await monitor.relay_status(_Relay(10, "ru4"), {})                          # an older agent

    asyncio.run(go())
    assert len(sent) == 1
    text, markup = sent[0]
    assert text.startswith("<b>") and "ru1" in text and "22" in text and "54321" in text
    data = [b.callback_data for row in markup.inline_keyboard for b in row]
    assert data == ["sshport:r:ok:7:54321:1763460000", "sshport:r:keep:7:1763460000"]
    assert parse_relay_callback(data[0]) == ("ok", 7, 54321, 1763460000)
    assert parse_relay_callback(data[1]) == ("keep", 7, 0, 1763460000)
    assert json.loads(meta.data["relay_ssh_port_alerted"]) == {"7": 1763460000}

    # A NEW migration of the same relay is asked again.
    asyncio.run(monitor.relay_status(_Relay(), {"ssh_migration": {**RELAY_PLAN, "since": "1763470000"}}))
    assert len(sent) == 2


def test_two_relays_told_together_are_both_remembered(tmp_path: Path) -> None:
    """Audit Z07-011: relay_status read the map of told relays, awaited the send and wrote
    the map back — two statuses at once each wrote a map without the other's entry, and
    the lost relay was asked again on its next status."""
    from services.ssh_port import SshPortMonitor

    meta = _Meta()
    sent: list[str] = []
    release = asyncio.Event()

    async def send(text: str, markup: Any) -> None:
        sent.append(text)
        await release.wait()          # both statuses are in flight before either is sent

    monitor = SshPortMonitor(store=meta, admin_ids=frozenset({1}), path=tmp_path / "none.json", send=send)

    async def go() -> None:
        first = asyncio.create_task(monitor.relay_status(_Relay(7, "ru1"), {"ssh_migration": RELAY_PLAN}))
        second = asyncio.create_task(monitor.relay_status(_Relay(8, "ru2"), {"ssh_migration": RELAY_PLAN}))
        for _ in range(20):
            await asyncio.sleep(0)
        release.set()
        await asyncio.wait_for(asyncio.gather(first, second), timeout=10)

    asyncio.run(go())
    assert len(sent) == 2
    assert json.loads(meta.data["relay_ssh_port_alerted"]) == {"7": 1763460000, "8": 1763460000}


@pytest.mark.parametrize(
    "data", ["sshport:r:ok:7:0:1", "sshport:r:ok:7:54321", "sshport:r:drop:7:1", "sshport:r:keep:x:1",
             "sshport:r:ok:7:70000:1", "sshport:ok:54321:1"],
)
def test_bad_relay_buttons_are_not_parsed(data: str) -> None:
    from services.ssh_port import parse_relay_callback

    assert parse_relay_callback(data) is None


@pytest.mark.parametrize("data", [
    pytest.param("sshport:r:ok:7:²:1763460000", id="relay_port_superscript"),
    pytest.param("sshport:r:keep:\u0667:1763460000", id="relay_id_arabic_indic"),
    pytest.param("sshport:ok:²:1700000000", id="main_port_superscript"),
    pytest.param("sshport:ok:60022:\uff11\uff17", id="main_since_fullwidth"),
    pytest.param("ufw:ok:²", id="ufw_superscript"),
])
def test_non_ascii_digits_are_a_stale_button_not_a_crash(data: str) -> None:
    """Audit Z07-007: str.isdigit() takes «²», Arabic-Indic and fullwidth digits; int() then raised ValueError
    and the admin saw a generic error instead of «the button is stale»."""
    from services import ssh_port, ufw

    parse = (ufw.parse_callback_data if data.startswith("ufw:")
             else ssh_port.parse_relay_callback if ":r:" in data else ssh_port.parse_callback_data)
    assert parse(data) is None


def test_a_relay_port_typed_in_non_ascii_digits_is_refused_as_a_bad_port(monkeypatch: pytest.MonkeyPatch) -> None:
    """Audit Z07-007: «²» passed isdigit() and int() raised — a generic error instead of
    relay_ssh_port_bad; nothing reaches the relay."""
    from types import SimpleNamespace

    from aiogram.fsm.context import FSMContext
    from aiogram.fsm.storage.base import StorageKey
    from aiogram.fsm.storage.memory import MemoryStorage

    from bot.handlers import ssh_port as handlers
    from i18n import t

    async def ok(*_: Any) -> bool:
        return True

    monkeypatch.setattr(handlers, "ensure_private_message", ok)
    seen = _Calls()
    services = SimpleNamespace(users=seen, relays=seen, totp=None)
    answers: list[str] = []

    class _Msg:
        text = "²"
        from_user = SimpleNamespace(id=5)
        chat = SimpleNamespace(id=5, type="private")

        async def answer(self, text: str, **_: Any) -> None:
            answers.append(text)

    async def go() -> None:
        state = FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=5, user_id=5))
        await state.set_state(handlers.RelaySshPortStates.port)
        await state.update_data({"relay_id": 1})
        await handlers.relay_ssh_port_set_input(_Msg(), state, services)  # type: ignore[arg-type]

    asyncio.run(go())
    assert answers == [t("relay_ssh_port_bad", value="²")], answers
    assert seen.calls == [("require_superadmin", 5)]


def test_every_sshd_check_of_deploy_sh_has_its_privilege_separation_directory() -> None:
    """sshd -t / -T refuse to run without /run/sshd, which only ssh.service creates — absent
    under socket activation until the first ssh login (a host rebooted and deployed from the
    bot, a fresh VM: «Missing privilege separation directory: /run/sshd», every ssh candidate
    refused). Each call in a function is preceded by sshd_privsep_dir in that function."""
    text = DEPLOY_SH.read_text(encoding="utf-8")
    body = text[text.index("sshd_privsep_dir() {"):]
    body = body[:body.index("\n}\n")]
    assert "case \"${DEPLOY_SELFTEST:-0}\" in 1) return 0 ;; esac" in body, "never under the selftest seam"
    assert "install -d -m 0755 /run/sshd" in body
    lines = text.splitlines()
    calls = [i for i, ln in enumerate(lines)
             if re.search(r"\bsshd -[tT]\b", ln) and not ln.lstrip().startswith("#") and "echo " not in ln
             and "--label" not in ln]
    assert len(calls) >= 5, calls
    for i in calls:
        start = max(j for j in range(i + 1) if re.match(r"^[A-Za-z_][A-Za-z0-9_]*\(\) \{", lines[j]))
        assert any("sshd_privsep_dir" in ln for ln in lines[start:i]), f"deploy.sh:{i + 1}: {lines[i].strip()}"


def test_the_handlers_nested_callbacks_shadow_no_argument_and_need_no_type_ignore() -> None:
    """Audit Z07-016: «Подтвердить»'s on_progress(step, state) shadowed the handler's
    FSMContext `state`, and _progress_edit took `object` behind a type: ignore. Nested
    callbacks now use their own names and the edit callable is typed as aiogram's."""
    import ast

    src = (ROOT / "bot" / "handlers" / "ssh_port.py").read_text(encoding="utf-8")
    assert "type: ignore" not in src
    funcs = (ast.FunctionDef, ast.AsyncFunctionDef)

    def names(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
        a = fn.args
        return {x.arg for x in (*a.posonlyargs, *a.args, *a.kwonlyargs)}

    shadowed = [(outer.name, inner.name, sorted(names(outer) & names(inner)))
                for outer in ast.walk(ast.parse(src)) if isinstance(outer, funcs)
                for inner in ast.walk(outer) if isinstance(inner, funcs) and inner is not outer
                and names(outer) & names(inner)]
    assert shadowed == []
