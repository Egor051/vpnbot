"""The bot's own way of installing a relay, against a real sshd and systemd (tests/e2e/run_relay_setup_e2e.sh).

Not a test module. It is the bot's half: services/relay_setup_ssh.py and services/relay_ssh.py over the
real ``ssh``, with a key store and a password file of its own — stdlib only, as those two are. The
server is this host, root@127.0.0.1, prepared by the shell script. Every phase is a hard assertion.

  python3 drive_relay_setup.py <work dir> <commit> <root's password>
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import secrets
import subprocess  # noqa: S404 — fixed argv lists on a throw-away CI host
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from adapters.shell_runner import ShellRunner  # noqa: E402
from services.errors import ServiceError  # noqa: E402
from services.relay_pairing import PairingCode, encode_pairing_code  # noqa: E402
from services.relay_setup_ssh import RelaySetupClient, SetupReply  # noqa: E402
from services.relay_ssh import AgentReply, RelayAgentClient, RelayKeyStore  # noqa: E402

HOST, PORT, ALIAS, TARGET = "127.0.0.1", 22, "vpn-relay-setup-1", "vpn-main.e2e.test"
KEYS = Path("/root/.ssh/authorized_keys")
SETUP_DIR = Path("/var/lib/vpn-relay-setup")
AGENT_LINE = 'restrict,command="/usr/local/sbin/vpn-relay-agent" ssh-ed25519 '
KEYONLY = Path("/etc/ssh/sshd_config.d/00-vpnrelay-keyonly.conf")
INSTALL_SECONDS = 900.0


def step(text: str) -> None:
    print(f"\n=== {text}", flush=True)


def check(what: str, ok: object, seen: object = "") -> None:
    if not ok:
        raise SystemExit(f"RELAY SETUP E2E FAILURE: {what}: {seen}")
    print(f"  ok: {what}", flush=True)


def host(*argv: str) -> str:
    return subprocess.run(argv, capture_output=True, text=True, timeout=60, check=False).stdout


def sshd(option: str) -> str:
    return next((line.split()[1] for line in host("sshd", "-T").splitlines() if line.startswith(f"{option} ")), "?")


class Bot:
    def __init__(self, work: Path, commit: str, password: str) -> None:
        self.keys = RelayKeyStore(work / "bot_ssh")
        self.agent = RelayAgentClient(ShellRunner(), self.keys)
        self.client = RelaySetupClient(self.agent, ROOT)
        self.password, self.host_key = password, ""
        self.public = self.keys.ensure()
        self.blob = self.public.split()[1]
        installer = ROOT / "scripts" / "install.sh"
        self.what = {
            "blob": self.blob, "target": TARGET, "tcp": [443], "udp": [443], "commit": commit,
            "sha256": hashlib.sha256(installer.read_bytes()).hexdigest(), "installer_url": installer.as_uri(), "repo_url": ROOT.as_uri(),
        }

    @property
    def at(self) -> dict[str, Any]:
        return {"alias": ALIAS, "host_key": self.host_key}

    async def by_password(self, action: str, password: str | None = None, **more: object) -> SetupReply:
        return await self.client.login(HOST, PORT, action, {**self.what, **more}, password=password or self.password, **self.at)

    async def by_key(self, action: str) -> SetupReply:
        return await self.client.login(HOST, PORT, action, self.what, password=None, **self.at)

    async def ask(self, request: str, stdin: str | None = None) -> SetupReply:
        return await self.client.request(HOST, PORT, request, stdin=stdin, **self.at)

    async def call(self, request: str, stdin: str | None = None, timeout: float = 120.0) -> AgentReply:
        return await self.agent.call(HOST, PORT, request, alias=ALIAS, host_key=self.host_key, stdin=stdin, timeout=timeout)

    async def shell(self) -> bool:
        return await self.client.opens_shell(HOST, PORT, **self.at)

    async def refused(self, what: str, key: str, password: str) -> None:
        try:
            reply = await self.by_password("preflight", password)
        except ServiceError as exc:
            check(what, exc.key == key, f"{exc.key}: {exc}")
        else:
            check(what, False, reply)

    async def installed(self) -> dict[str, Any]:
        """Every question is a session of its own: the installation lives in the server's unit."""
        until, last = time.monotonic() + INSTALL_SECONDS, ""
        while time.monotonic() < until:
            reply = await self.ask("setup-status")
            check("setup-status answers", reply.ok, reply) if not reply.ok else None
            state = dict(reply.payload)
            if (now := f"{state.get('state')} {state.get('step', '')}") != last:
                print(f"  {now}", flush=True)
                last = now
            if state.get("state") != "running":
                return state
            await asyncio.sleep(2)
        raise SystemExit("RELAY SETUP E2E FAILURE: the installation did not end")


def no_secret(what: str, secret: str) -> None:
    places = [*Path("/var/log").glob("vpn-*"), *SETUP_DIR.glob("*"), *Path("/etc/vpn-relay").glob("*")]
    held = [str(p) for p in places if p.is_file() and secret in p.read_text(encoding="utf-8", errors="replace")]
    check(f"{what} is in no log and no file", not held and secret not in host("journalctl", "--no-pager", "-n", "2000"), held)


async def main(work: Path, commit: str, password: str) -> None:
    bot = Bot(work, commit, password)

    step("S1. the server's key, nobody logs in")
    seen = await bot.client.host_key(HOST, PORT, alias=ALIAS)
    bot.host_key = seen.key
    want = host("ssh-keygen", "-l", "-E", "sha256", "-f", "/etc/ssh/ssh_host_ed25519_key.pub").split()[1]
    check("the fingerprint is ssh-keygen's", seen.fingerprint == f"{want} (ED25519)", (seen.fingerprint, want))
    check("the ways in are named", {"publickey", "password"} <= seen.ways, seen.ways)

    step("S2. the password: a wrong one, an expired one, the right one")
    await bot.refused("a wrong password is told", "relay_ssh_bad_password", "not-the-password")
    host("chage", "-d", "0", "root")
    await bot.refused("an expired one is told", "relay_ssh_password_expired", password)
    fresh = await bot.client.renew_password(HOST, PORT, password=password, **bot.at)
    check("the bot sets a new one", fresh is not None)
    assert fresh is not None
    bot.password = fresh
    reply = await bot.by_password("preflight")
    check("the right one is let in, nothing is in the way", reply.ok and not reply.payload.get("problems"), reply.payload)
    check("looking changed nothing", not SETUP_DIR.exists() and not Path("/opt/vpn-service").exists())

    step("S3. the hoster's line of the bot's key is a root shell; `prepare` ends it")
    mine = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIE2eOperatorKeyOperatorKeyOperatorKey00 operator@e2e"
    before = f"{mine}\n{bot.public} hoster\n"
    KEYS.write_text(before, encoding="utf-8")
    KEYS.chmod(0o600)
    check("the key opens a shell first", await bot.shell())
    bot.what["sha256"] = "0" * 64
    check("prepare, by the password", (await bot.by_password("prepare")).ok)
    lines = KEYS.read_text(encoding="utf-8").splitlines()
    check("one restricted line, the other keys as they were", len(lines) == 2 and mine in lines and
          sum(bot.blob in line for line in lines) == 1 and any(line.startswith("restrict,command=") for line in lines), lines)
    check("the key opens no shell any more", not await bot.shell())
    try:
        again = await bot.by_key("preflight")
        check("and runs nothing but its requests", not again.ok, again)
    except ServiceError as exc:
        check("and runs nothing but its requests", True, exc)

    step("S4. a file that is not the main server's installer is not run; «Закончить» puts the server back")
    code = pairing_code(bot, secrets.token_urlsafe(32))
    check("setup-start", (await bot.ask("setup-start", f"{code}\n")).ok)
    state = await bot.installed()
    check("the checksum stops it", (state.get("state"), state.get("code"), state.get("rolled_back")) == ("failed", "checksum", "nothing"), state)
    check("setup-clean", (await bot.ask("setup-clean")).ok)
    check("authorized_keys is what it was", sorted(KEYS.read_text(encoding="utf-8").splitlines()) == sorted(before.splitlines()))
    check("nothing is left", not SETUP_DIR.exists() and not Path("/opt/vpn-service").exists())

    step("S5. the installation in a unit of the server's own")
    bot.what["sha256"] = hashlib.sha256((ROOT / "scripts" / "install.sh").read_bytes()).hexdigest()
    KEYS.write_text(f"{bot.public} hoster\n", encoding="utf-8")   # no personal key: S7 needs that
    check("prepare, by the hoster's line", (await bot.by_key("prepare")).ok)
    token = secrets.token_urlsafe(32)
    code = pairing_code(bot, token)
    check("setup-start", (await bot.ask("setup-start", f"{code}\n")).ok)
    second = await bot.ask("setup-start", f"{code}\n")
    check("a second start is refused", not second.ok, second)
    state = await bot.installed()
    if state.get("state") != "ok":
        print((await bot.ask("setup-log")).payload.get("log", ""))
    check("installed", state.get("state") == "ok", state)
    check("the agent answers in the setup's place", "agent" in state, state)
    lines = KEYS.read_text(encoding="utf-8").splitlines()
    check("the bot's key has the agent's line and no other", len(lines) == 1 and lines[0].startswith(AGENT_LINE + bot.blob), lines)
    check("which opens no shell", not await bot.shell())
    no_secret("the token", token)
    no_secret("the pairing code", code)
    no_secret("the password", bot.password)

    step("S6. the pairing over the pinned key")
    refused = await bot.call("hello", "Z" * 43 + "\n")
    check("a wrong token is refused", refused.returncode == 3, refused)
    hello = await bot.call("hello", f"{token}\n")
    check("hello", hello.ok, hello)
    check("the setup's files are gone with it", not SETUP_DIR.exists())
    status = await bot.call("status")
    check("status", status.ok and status.payload.get("live_target") == "198.51.100.10", status)

    step("S7. the login by password")
    refused = await bot.call("sshd-keyonly")
    check("without a personal key it stays open", not refused.ok and not KEYONLY.exists() and sshd("passwordauthentication") == "yes", refused)
    personal = work / "operator"
    host("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "operator@e2e", "-f", str(personal))
    added = await bot.call("authorized-key-add", personal.with_suffix(".pub").read_text(encoding="utf-8"))
    check("the operator's key is added", added.ok, added)
    closed = await bot.call("sshd-keyonly")
    check("now it closes", closed.ok and KEYONLY.is_file() and sshd("passwordauthentication") == "no", closed)
    await bot.refused("the password opens nothing", "relay_ssh_password_disabled", bot.password)
    out = subprocess.run(["ssh", "-F", "/dev/null", "-i", str(personal), "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes", "-o",
                          "StrictHostKeyChecking=no", "-o", f"UserKnownHostsFile={work}/known", f"root@{HOST}", "id -u"],
                         capture_output=True, text=True, timeout=60, check=False)
    check("the operator still gets in", out.stdout.strip() == "0", out)
    again = await bot.call("sshd-keyonly")
    check("a second time changes nothing", again.ok, again)

    step("S8. uninstall")
    gone = await bot.call("uninstall", timeout=300)
    check("uninstall", gone.ok and not Path("/opt/vpn-service").exists() and bot.blob not in KEYS.read_text(encoding="utf-8"), gone)
    left = [str(p) for p in Path("/dev/shm").glob("vpn-*")] + [str(p) for p in Path("/run").glob("vpn-relay-setup*")]
    check("no password or code is left in memory", not left, left)
    step("ALL RELAY SETUP E2E CHECKS PASSED")


def pairing_code(bot: Bot, token: str) -> str:
    return encode_pairing_code(PairingCode(target_host=TARGET, tcp_ports=(443,), udp_ports=(443,), main_pubkey=bot.public, token=token,
                                           exp=int(time.time()) + 1800))


if __name__ == "__main__":
    if os.geteuid() != 0 or len(sys.argv) != 4:
        raise SystemExit(__doc__)
    asyncio.run(main(Path(sys.argv[1]), sys.argv[2], sys.argv[3]))
