"""Fake main servers for the full backup and the restore (tests/test_full_backup_*.py).

A :class:`FbHost` is tests/test_wizard_helpers.py's Host (VPN_BOT_WIZARD_SELFTEST=1: every
path under a temporary root, every command a stub) with a realistic state: the bot's
database bootstrapped by db/database.py at CURRENT_SCHEMA_VERSION, a .env, and a file in
every entry of the snapshot's registry. Two of them are the two servers of a move: the
source the backup is taken on, the target it is restored on.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any

from test_wizard_helpers import WIZ, Host

from db.database import CURRENT_SCHEMA_VERSION, Database

ROOT = Path(__file__).resolve().parents[1]
BOT_ID = 123456789
TOKEN_A = f"{BOT_ID}:" + "A" * 35
TOKEN_B = f"{BOT_ID}:" + "B" * 35
OTHER_TOKEN = "987654321:" + "C" * 35
KEY = base64.urlsafe_b64encode(b"k" * 32).decode()  # a valid Fernet key
IP_A = "198.51.100.1"
IP_B = "203.0.113.50"
CRON = '41 3 * * * "/root/.acme.sh"/acme.sh --cron --home "/root/.acme.sh" > /dev/null'

SYSTEMCTL = r'''
u="$SD/units"; mkdir -p "$u"
case "$1" in
  is-active) [ -f "$u/$2" ] && cat "$u/$2" || echo inactive ;;
  is-enabled) [ -f "$u/$2" ] && echo enabled || echo disabled ;;
  show) unit="${@: -1}"; [ -f "$u/$unit" ] && echo loaded || echo not-found ;;
  stop) [ -f "$u/$2" ] && echo inactive > "$u/$2" ;;
  start|restart|reload-or-restart) echo active > "$u/$2" ;;
  *) : ;;
esac
exit 0
'''
IP = r'''
case "$*" in
  "-4 route show default") echo "default via 192.0.2.1 dev eth0 proto dhcp" ;;
  "-4 -o addr show dev eth0 scope global") echo "2: eth0    inet $(cat "$SD/addr")/24 brd 0.0.0.0 scope global eth0" ;;
  *) exit 1 ;;
esac
'''
INSTALLER = r'''
st="$SD/proto"; mkdir -p "$st"
state() { cat "$st/$1" 2>/dev/null || echo absent; }
case "$1" in
  status) printf '{"protocols": {"xray": {"state": "%s"}, "hysteria2": {"state": "%s"}, "socks5": {"state": "%s"}}}\n' \
            "$(state xray)" "$(state hysteria2)" "$(state socks5)" ;;
  plan) printf '{"sha256": "%064d", "blocking": []}\n' 7 ;;
  apply) [ "$(cat "$SD/install_fail" 2>/dev/null)" = "$2" ] && { echo "apt-get failed"; exit 6; }; echo installed > "$st/$2" ;;
  verify) [ "$(state "$2")" = installed ] || exit 4 ;;
  rollback) echo absent > "$st/$2" ;;
  commit) : ;;
esac
'''
CRONTAB = r'''
case "$*" in
  "-l -u root") [ -f "$SD/crontab" ] && cat "$SD/crontab" || { echo "no crontab for root" >&2; exit 1; } ;;
  "-u root -") cat > "$SD/crontab" ;;
esac
'''
# The migration: the checkout's own bootstrap on the fake root's database (init_db.py's work).
INIT_DB = r'''
DB="$VPN_BOT_WIZARD_ROOT/opt/vpn-service/data/vpn.db" exec "$PYBIN" - <<'PY'
import asyncio, os, sys
from pathlib import Path
sys.path.insert(0, os.environ["REPO"])
from db.database import Database
async def main():
    db = Database(Path(os.environ["DB"])); await db.connect()
    try:
        await db.bootstrap()
    finally:
        await db.close()
asyncio.run(main())
PY
'''


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


async def _bootstrap(path: Path) -> None:
    db = Database(path)
    await db.connect()
    try:
        await db.bootstrap()
    finally:
        await db.close()


class FbHost(Host):
    def __init__(self, tmp: Path, *, token: str, addr: str, env_extra: str = "") -> None:
        tmp.mkdir(parents=True, exist_ok=True)
        super().__init__(tmp)
        (self.bin.parent / "addr").write_text(addr, encoding="utf-8")
        self.stub("systemctl", SYSTEMCTL)
        self.stub("ip", IP)
        self.stub("git", 'echo 0123456789abcdef0123456789abcdef01234567\n')
        self.stub("vpn-bot-protocol-install", INSTALLER)
        self.stub("crontab", CRONTAB)
        self.stub("vpn-bot-init-db", INIT_DB)
        for name in ("vpn-bot-cert", "nginx", "vpn-bot-db-perms", "useradd", "groupadd", "userdel", "groupdel"):
            self.stub(name, "exit 0\n")
        self.stub("chpasswd", 'cat > /dev/null\n')
        self.stub("getent", "exit 2\n")
        app = self.root / "opt" / "vpn-service"
        (app / "db" / "database.py").write_text(f"CURRENT_SCHEMA_VERSION = {CURRENT_SCHEMA_VERSION}\n", encoding="utf-8")
        db = app / "data" / "vpn.db"
        db.unlink()
        asyncio.run(_bootstrap(db))
        self.write("/opt/vpn-service/.env", f"BOT_TOKEN={token}\n{env_extra}", mode=0o600)
        self.unit("vpn-bot.service", "active")
        (self.root / "run" / "vpn-bot").mkdir(parents=True, mode=0o700)

    def env(self, **extra: str) -> dict[str, str]:
        # coverage's subprocess patch ([tool.coverage.run] patch = ["subprocess"]) rides on its
        # COVERAGE_* variables: the helpers run here are measured; the rest of the environment
        # stays the Host's clean one.
        passed = {k: v for k, v in os.environ.items() if k.startswith("COVERAGE_")}
        return {**passed, **super().env(**extra)}

    # ------------------------------------------------------------------ state
    def write(self, rel: str, text: str | bytes, mode: int = 0o644) -> Path:
        path = self.file(rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode() if isinstance(text, str) else text)
        path.chmod(mode)
        return path

    def unit(self, name: str, state: str) -> None:
        units = self.bin.parent / "units"
        units.mkdir(exist_ok=True)
        (units / name).write_text(state + "\n", encoding="utf-8")

    def unit_state(self, name: str) -> str:
        path = self.bin.parent / "units" / name
        return path.read_text(encoding="utf-8").strip() if path.exists() else "absent"

    def proto(self, name: str, state: str) -> None:
        d = self.bin.parent / "proto"
        d.mkdir(exist_ok=True)
        (d / name).write_text(state, encoding="utf-8")

    def proto_state(self, name: str) -> str:
        path = self.bin.parent / "proto" / name
        return path.read_text(encoding="utf-8").strip() if path.exists() else "absent"

    @property
    def db(self) -> Path:
        return self.file("/opt/vpn-service/data/vpn.db")

    def sql(self, statement: str, args: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
        conn = sqlite3.connect(self.db)
        try:
            with conn:
                return list(conn.execute(statement, args))
        finally:
            conn.close()

    def tree(self, *, skip: tuple[str, ...] = ("var/lib/vpn-bot-wizard", "var/log", "run", "opt/vpn-service/data")) -> dict[str, str]:
        """sha256 (or the link target) of every path under the fake root but the run's own state."""
        out: dict[str, str] = {}
        for dirpath, dirnames, filenames in os.walk(self.root):
            rel_dir = os.path.relpath(dirpath, self.root)
            if any(rel_dir == s or rel_dir.startswith(s + "/") for s in skip):
                dirnames[:] = []
                continue
            for name in dirnames + filenames:
                p = Path(dirpath) / name
                rel = os.path.relpath(p, self.root)
                # The run's own state and the directories that only lead to it.
                if any(s == rel or s.startswith(rel + "/") or rel.startswith(s + "/") for s in skip):
                    continue
                if p.is_symlink():
                    out[rel] = "-> " + os.readlink(p)
                elif p.is_file():
                    out[rel] = sha(p) + f" {p.stat().st_mode & 0o7777:o}"
                elif p.is_dir():
                    out[rel] = "dir"
        return out

    def run_py(self, argv: list[str], **extra: str) -> Any:
        return self.run(argv, PYBIN=sys.executable, REPO=str(ROOT), **extra)

    def wizard(self, helper: str, step: str, run_id: int, *params: str, **extra: str) -> Any:
        args = [str(WIZ / helper), step, "--run", str(run_id)]
        for p in params:
            args += ["--param", p]
        return self.run_py(args, **extra)

    def artifact(self, run_id: int, name: str) -> dict[str, Any]:
        return json.loads(self.file(f"/var/lib/vpn-bot-wizard/{run_id}.{name}").read_text(encoding="utf-8"))


def make_source(tmp: Path) -> FbHost:
    """The server the backup is taken on: a file in every registry entry, xray installed."""
    h = FbHost(tmp, token=TOKEN_A, addr=IP_A, env_extra=(
        "ADMIN_IDS=111\n"
        "XRAY_PUBLIC_HOST=vpn.example.net\n"
        f"OFFSITE_BACKUP_ENCRYPTION_KEY={KEY}\n"
        "XRAY_ENABLED=true\n"
    ))
    h.sql("INSERT INTO users (telegram_user_id, role, created_at, updated_at) VALUES "
          "(111, 'SUPERADMIN', 't', 't'), (222, 'SUPERADMIN', 't', 't'), (500, 'APPROVED_USER', 't', 't')")
    h.sql("INSERT INTO claimed_superadmins (telegram_user_id, claimed_at) VALUES (222, 't')")
    h.sql("INSERT OR REPLACE INTO schema_meta (key, value) VALUES ('ip_expected_ipv4', ?)", (IP_A,))
    h.sql("INSERT INTO relays (name, label, host, source_ips, created_at, updated_at, host_key, target_host, tcp_ports, "
          "udp_ports, agent_paired_at) VALUES ('he1', 'he1', 'relay.example.net', '192.0.2.7', 't', 't', "
          "'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExample', 'vpn.example.net', '443', '443', 't')")
    h.sql("INSERT INTO wizard_runs (mode, state, phase, created_at, updated_at, finished_at, reported_at) "
          "VALUES ('selfcheck', 'succeeded', 'execute', 't', 't', 't', 't')")
    h.sql("INSERT INTO proxy_accesses (owner_user_id, access_type, status, payload_json, public_payload_json, created_at, "
          "updated_at, created_by) VALUES (500, 'socks5', 'active', ?, '{}', 't', 't', 111)",
          (json.dumps({"login": "vpn_socks_alice", "password": "s3cret-pw"}),))
    h.write("/usr/local/etc/xray/config.json", '{"inbounds": [{"tag": "vless-in"}]}\n', 0o640)
    h.write("/etc/hysteria/config.yaml", "listen: :443\n", 0o600)
    h.write("/etc/danted.conf", "logoutput: syslog\n")
    h.write("/etc/nginx/conf.d/selfsteal.conf", "# vpn-bot-protocol-install\nserver { listen 127.0.0.1:8443; }\n")
    h.write("/var/www/selfsteal/index.html", "<html>decoy</html>\n")
    h.write("/var/lib/vpn-bot-site/state.json", '{"live": "abc"}\n', 0o600)
    h.write("/var/lib/vpn-bot-site/releases/old/index.html", "old release\n")  # excluded: kept releases
    h.write("/etc/vpn-bot/tls/fullchain.pem", "CERT\n", 0o640)
    h.write("/etc/vpn-bot/tls/privkey.pem", "KEY\n", 0o640)
    h.write("/root/.acme.sh/account.conf", "SAVED_CF_Token=x\n", 0o600)
    h.write("/root/.acme.sh/acme.sh", "#!/bin/sh\n", 0o755)
    h.write("/root/.acme.sh/dnsapi/dns_vpnbot_hook.sh", "#!/bin/sh\n", 0o755)
    h.write("/root/.acme.sh/acme.sh.log", "a log\n")  # excluded: a log
    h.write("/root/.acme.sh/vpn.example.net_ecc/fullchain.cer", "CERT\n")
    h.write("/var/lib/vpn-bot-cert/state.json", '{"domain": "vpn.example.net"}\n', 0o600)
    h.write("/etc/vpn-bot/totp.key", "TOTPKEY-A\n", 0o600)
    h.write("/etc/vpn-bot/relay_ssh/id_ed25519", "PRIVATE-A\n", 0o600)
    h.write("/etc/vpn-bot/relay_ssh/id_ed25519.pub", "ssh-ed25519 PUB-A\n", 0o644)
    h.file("/etc/vpn-bot/relay_ssh").chmod(0o700)
    h.write("/etc/vpn-bot/dns_failover/cloudflare_token", "CFTOKEN-A\n", 0o600)
    h.write("/etc/amnezia/out-warp.conf", "[Interface]\nPrivateKey = WARP\n", 0o600)
    h.write("/etc/amnezia/out-warp.conf.bak", "old copy\n", 0o600)  # excluded: *.bak
    h.write("/etc/vpn-bot/warp-split.list", "10.0.0.0/8\n")
    h.write("/etc/vpn-bot/warp-split.disabled", "")
    h.write("/etc/vpn-bot/uninstalled/awg", "removed\n")
    h.write("/etc/mtproxy/vpn-bot/mtproxy.env", "SECRET=x\n", 0o600)
    h.write("/etc/vpn-bot/claim.json", '{"sha256": "x"}\n', 0o600)  # NOT_STATE: never in a snapshot
    (h.bin.parent / "crontab").write_text(CRON + "\n", encoding="utf-8")
    h.proto("xray", "installed")
    h.unit("xray.service", "active")
    return h


def make_target(tmp: Path, *, token: str = TOKEN_B) -> FbHost:
    """A fresh install after its claim: another token of the same bot, the claimer, a claim file,
    a marker the backup does not have, its own TOTP key, no protocol."""
    h = FbHost(tmp, token=token, addr=IP_B, env_extra="TELEGRAM_API_BASE=http://127.0.0.1:8081\nADMIN_IDS=\n")
    h.sql("INSERT INTO users (telegram_user_id, role, created_at, updated_at) VALUES (333, 'SUPERADMIN', 't', 't')")
    h.sql("INSERT INTO claimed_superadmins (telegram_user_id, claimed_at) VALUES (333, 't')")
    for _ in range(6):
        h.sql("INSERT INTO wizard_runs (mode, state, phase, started_by, created_at, updated_at, finished_at, reported_at) "
              "VALUES ('selfcheck', 'succeeded', 'execute', 333, 't', 't', 't', 't')")
    # The restore's own run: active, as the bot recorded it before launching the plan.
    h.sql("INSERT INTO wizard_runs (id, mode, state, phase, started_by, params_json, created_at, updated_at, active) "
          "VALUES (7, 'restore', 'running', 'execute', 333, '{}', 't', 't', 1)")
    h.write("/etc/vpn-bot/claim.json", '{"sha256": "pending"}\n', 0o600)
    h.write("/etc/vpn-bot/uninstalled/xray", "removed\n")
    h.write("/etc/vpn-bot/totp.key", "TOTPKEY-B\n", 0o600)
    h.write("/etc/vpn-bot/tls/stale.pem", "STALE\n", 0o640)
    return h


def take_backup(source: FbHost, run_id: int = 1) -> bytes:
    """The «backup» mode on *source* (apply + verify); the plaintext snapshot it left."""
    for step in ("apply", "verify"):
        result = source.wizard("vpn-bot-wizard-backup", step, run_id)
        assert result.returncode == 0, result.stdout + result.stderr
    return source.file(f"/run/vpn-bot/full-backup/{run_id}.tar.gz").read_bytes()


def stage(target: FbHost, data: bytes) -> str:
    """The bot's staging of a decrypted upload; its digest."""
    path = target.file("/run/vpn-bot/restore/upload.tar.gz")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_bytes(data)
    path.chmod(0o600)
    return hashlib.sha256(data).hexdigest()[:16]
