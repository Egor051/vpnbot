"""services/relay_setup_ssh.py: the bot's ssh to a server that is not a relay yet.

A fake ``ssh`` with the words of OpenSSH 9.6 (the table of tests/test_relay_access.py) and the real
``scripts/relay-askpass``: what is asked for the password, what is left of it, and what each answer
of a hoster's image becomes. The real sshd is tests/e2e/run_relay_setup_e2e.sh.
"""

from __future__ import annotations

import json
import logging
import os
import stat
import sys
from pathlib import Path
from typing import Any

import pytest

from test_relay_agents import HOST_KEY

from adapters.shell_runner import ShellRunner
from services import relay_setup_ssh as module
from services.relay_setup_ssh import PASS_PREFIX, RelaySetupClient, private_directory, sweep, valid_password
from services.relay_ssh import JumpHost, RelayAgentClient, RelayKeyStore, RelaySshError

ROOT = Path(__file__).resolve().parents[1]
NEW, HUB = "192.0.2.70", "192.0.2.9"
PASSWORD = "Hoster-s3cret-Pa55"
ALIAS = "vpn-relay-setup-1"
DENIED = f"root@{NEW}: Permission denied (publickey,password).\n"

SSH = r'''#!%(python)s -I
"""ssh as the client sees it: what it was given goes to a log, what it answers comes from a plan."""
import json, os, re, stat, subprocess, sys
base = %(base)r
argv = sys.argv[1:]
options = dict(argv[i + 1].split("=", 1) for i, word in enumerate(argv) if word == "-o")
known = options["UserKnownHostsFile"].strip('"')
note = {"argv": argv, "options": options, "remote": argv[-1], "env": dict(os.environ), "pins": open(known).read(),
        "key": argv[argv.index("-i") + 1] if "-i" in argv else None, "at": os.path.dirname(known)}
note["modes"] = {name: stat.S_IMODE(os.stat(os.path.join(note["at"], name)).st_mode) for name in [".", *os.listdir(note["at"])]}
def ask(question):
    return subprocess.run([os.environ["SSH_ASKPASS"], question], stdout=subprocess.PIPE, text=True).stdout
if "SSH_ASKPASS" in os.environ:
    # A question that is not for the password gets nothing; the password comes once.
    note["other"] = [ask("Are you sure you want to continue connecting (yes/no/[fingerprint])? "), ask("Enter passphrase for key 'x': ")]
    note["asked"], note["again"] = ask("root@host's password: "), ask("root@host's password: ")
plan = json.load(open(base + "/plan"))
said = plan.pop(0) if len(plan) > 1 else plan[0]
json.dump(plan, open(base + "/plan", "w"))
if said.get("tty"):
    note["typed"] = []
    for question in said["tty"]:
        sys.stdout.write(question); sys.stdout.flush()
        if question.endswith(": "):
            note["typed"].append(sys.stdin.readline())
elif options.get("RequestTTY") != "force":
    note["stdin"] = sys.stdin.read()
if said.get("learn"):
    with open(known, "a") as fh:
        fh.write(options["HostKeyAlias"] + " " + said["learn"] + "\n")
with open(base + "/calls", "a") as fh:
    fh.write(json.dumps(note) + "\n")
sys.stdout.write(said.get("out", "")); sys.stderr.write(said.get("err", ""))
sys.exit(said.get("rc", 0))
'''


class Ssh:
    def __init__(self, tmp: Path) -> None:
        self.base = tmp / "ssh"
        self.base.mkdir()
        self.memory = tmp / "shm"
        self.memory.mkdir(mode=0o700)
        self.work = tmp / "work"
        self.work.mkdir()
        binary = self.base / "ssh"
        binary.write_text(SSH % {"python": sys.executable, "base": str(self.base)}, encoding="utf-8")
        binary.chmod(0o755)
        keys, jump = RelayKeyStore(tmp / "keys"), RelayKeyStore(tmp / "keys", name="jump")
        keys.ensure()
        jump.ensure()
        self.key = str(keys.key_path)
        self.client = RelaySetupClient(RelayAgentClient(ShellRunner(), keys, jump_keys=jump, ssh_binary=str(binary), work_dir=self.work), ROOT,
                                       tmpfs=(self.memory,))

    def says(self, *plan: dict[str, Any]) -> None:
        (self.base / "plan").write_text(json.dumps(plan), encoding="utf-8")

    @property
    def calls(self) -> list[dict[str, Any]]:
        log = self.base / "calls"
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []

    async def login(self, action: str = "preflight", *, password: str | None = PASSWORD, **kw: Any) -> module.SetupReply:
        return await self.client.login(NEW, 22, action, {"blob": "B"}, alias=ALIAS, host_key=HOST_KEY, password=password, **kw)


@pytest.fixture
def ssh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Ssh:
    monkeypatch.setattr(module, "_tmpfs", lambda _: {str(tmp_path / "shm")})
    return Ssh(tmp_path)


def _hub() -> JumpHost:
    return JumpHost(host=HUB, port=2202, alias="vpn-relay-1", host_key=HOST_KEY, opens=frozenset({(NEW, 22)}))


# ── the password ─────────────────────────────────────────────────────────────
async def test_the_password_reaches_ssh_once_and_is_nowhere_else(ssh: Ssh, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    ssh.says({"rc": 1, "out": json.dumps({"ok": False, "code": "refused"}), "err": f"a server that repeats {PASSWORD}\n"})
    reply = await ssh.login()
    assert not reply.ok and reply.code == "refused"
    call, = ssh.calls
    assert call["asked"] == PASSWORD + "\n" and call["again"] == "" and call["other"] == ["", ""]
    assert PASSWORD not in json.dumps([call["argv"], call["env"], call["stdin"]])
    assert PASSWORD not in caplog.text
    # In memory, for the call only, for its owner only.
    assert Path(call["at"]).parent == ssh.memory and Path(call["at"]).name.startswith(PASS_PREFIX)
    assert call["modes"] == {".": 0o700, "known_hosts": call["modes"]["known_hosts"], "password": 0o600}
    assert list(ssh.memory.iterdir()) == [] and list(ssh.work.iterdir()) == []


async def test_one_question_only_the_password_and_the_pinned_key(ssh: Ssh) -> None:
    ssh.says({"out": json.dumps({"ok": True, "problems": []})})
    assert (await ssh.login()).ok
    call, = ssh.calls
    options = call["options"]
    assert options["PreferredAuthentications"] == "password" and options["NumberOfPasswordPrompts"] == "1"
    assert options["PubkeyAuthentication"] == "no" and options["StrictHostKeyChecking"] == "yes" and call["key"] is None
    assert HOST_KEY.split()[1] in call["pins"]
    assert call["env"]["SSH_ASKPASS_REQUIRE"] == "force"
    script = (ROOT / "scripts/vpn-relay-setup").read_text(encoding="utf-8")
    assert call["stdin"] == script + json.dumps({"blob": "B"})
    assert call["remote"].count("preflight") == 1 and str(len(script.encode())) in call["remote"]


async def test_the_relay_in_between_never_gets_it(ssh: Ssh) -> None:
    ssh.says({"out": json.dumps({"ok": True})})
    await ssh.login(via=_hub())
    call, = ssh.calls
    proxy = call["options"]["ProxyCommand"]
    assert "BatchMode=yes" in proxy and "jump" in proxy and PASSWORD not in proxy
    for name in ("SSH_ASKPASS", "SSH_ASKPASS_REQUIRE", module.ASKPASS_FILE_VAR):
        assert f"-u {name}" in proxy.replace("'", "")


async def test_a_call_that_breaks_off_leaves_no_password(ssh: Ssh, monkeypatch: pytest.MonkeyPatch) -> None:
    async def broken(*args: object, **kw: object) -> None:
        raise OSError("no more processes")

    monkeypatch.setattr(ssh.client.agent.runner, "run", broken)
    with pytest.raises(OSError, match="processes"):
        await ssh.login()
    assert list(ssh.memory.iterdir()) == []


def test_what_a_killed_bot_left_goes_at_the_next_start(tmp_path: Path) -> None:
    left, other = tmp_path / f"{PASS_PREFIX}abc", tmp_path / "somebody"
    for place in (left, other):
        place.mkdir()
        (place / "password").write_text("x")
    away = tmp_path / "away"
    away.mkdir()
    (tmp_path / f"{PASS_PREFIX}link").symlink_to(away)
    sweep((tmp_path, tmp_path / "none"))
    assert not left.exists() and other.exists() and away.exists()


def test_no_memory_to_hold_it_no_login(tmp_path: Path) -> None:
    disk, mounts = tmp_path / "disk", tmp_path / "mounts"
    disk.mkdir()
    mounts.write_text(f"/dev/vda1 {tmp_path} ext4 rw 0 0\n")
    with pytest.raises(RelaySshError) as refused:
        private_directory((disk, tmp_path / "none"), mounts=mounts)
    assert refused.value.key == "rsetup_err_no_tmpfs"
    mounts.write_text(f"tmpfs {tmp_path} tmpfs rw 0 0\n")
    assert private_directory((disk,), mounts=mounts) == disk


@pytest.mark.parametrize(("text", "ok"), [("x", True), ("пароль с пробелом", True), ("", False), ("a\nb", False), ("a\0", False), ("x" * 257, False)],
                         ids=["short", "any-script", "empty", "newline", "nul", "long"])
def test_what_may_be_a_password(text: str, ok: bool) -> None:
    assert valid_password(text) is ok


async def test_a_password_that_is_a_word_of_the_answer_does_not_spoil_it(ssh: Ssh) -> None:
    ssh.says({"out": json.dumps({"ok": True, "facts": {"user": "root"}})})
    assert (await ssh.login(password="root")).payload["facts"] == {"user": "root"}


# ── what a server answers ────────────────────────────────────────────────────
@pytest.mark.parametrize(("said", "password", "key"), [
    ({"rc": 255, "err": DENIED}, PASSWORD, "relay_ssh_bad_password"),
    ({"rc": 255, "err": f"root@{NEW}: Permission denied (publickey).\n"}, PASSWORD, "relay_ssh_password_disabled"),
    ({"rc": 1, "err": "Password change required but no TTY available.\n"}, PASSWORD, "relay_ssh_password_expired"),
    ({"rc": 142, "out": 'Please login as the user "ubuntu" rather than the user "root".\n'}, None, "relay_ssh_root_disabled"),
    ({"rc": 255, "err": DENIED}, None, "relay_ssh_key_refused"),
    ({"rc": 255, "err": "Host key verification failed.\n"}, PASSWORD, "relay_ssh_host_key_changed"),
    ({"rc": 255, "err": f"ssh: connect to host {NEW} port 22: Connection timed out\n"}, PASSWORD, "relay_ssh_tcp_timeout"),
    ({"rc": 255, "err": f"ssh: connect to host {NEW} port 22: Connection refused\n"}, PASSWORD, "relay_ssh_refused"),
    ({"rc": 1, "out": "what is this\n"}, PASSWORD, "rsetup_err_answer"),
], ids=["bad", "disabled", "expired", "ubuntu", "no-key", "host-key", "timeout", "refused", "nonsense"])
async def test_the_answers_of_the_table(ssh: Ssh, said: dict[str, Any], password: str | None, key: str) -> None:
    ssh.says(said)
    with pytest.raises(RelaySshError) as error:
        await ssh.login(password=password)
    assert error.value.key == key
    assert PASSWORD not in repr(error.value) + json.dumps(error.value.params or {}, default=str)
    assert len(ssh.calls) == 1   # one refusal is not tried again


async def test_a_server_without_python_says_what_it_is(ssh: Ssh) -> None:
    ssh.says({"rc": 97, "out": 'NAME="Alpine Linux"\nPRETTY_NAME="Alpine Linux v3.20"\n'})
    assert (await ssh.login()).payload["problems"] == [{"code": "os", "args": {"found": "Alpine Linux v3.20"}}]


async def test_nothing_but_the_two_actions_and_the_four_requests(ssh: Ssh) -> None:
    ssh.says({"out": "{}"})
    with pytest.raises(RelaySshError):
        await ssh.login("run")
    with pytest.raises(RelaySshError):
        await ssh.client.request(NEW, 22, "id", alias=ALIAS, host_key=HOST_KEY)
    assert ssh.calls == []


# ── the host key, without logging in ─────────────────────────────────────────
@pytest.mark.parametrize("via", [None, _hub()], ids=["directly", "through-a-relay"])
async def test_the_host_key_is_learned_without_a_login(ssh: Ssh, via: JumpHost | None) -> None:
    ssh.says({"rc": 255, "err": DENIED, "learn": HOST_KEY})
    found = await ssh.client.host_key(NEW, 22, alias=ALIAS, via=via)
    assert found.key == HOST_KEY and found.ways == {"publickey", "password"} and found.fingerprint.startswith("SHA256:")
    call, = ssh.calls
    assert call["options"]["PreferredAuthentications"] == "none" and call["key"] is None and "SSH_ASKPASS" not in call["env"]
    assert call["pins"] == ""


@pytest.mark.parametrize(("said", "key"), [
    ({"rc": 0, "learn": HOST_KEY}, "rsetup_err_open"),
    ({"rc": 255, "err": f"ssh: connect to host {NEW} port 22: No route to host\n"}, "relay_ssh_no_route"),
], ids=["lets-anybody-in", "no-route"])
async def test_no_host_key_is_an_error_with_a_reason(ssh: Ssh, said: dict[str, Any], key: str) -> None:
    ssh.says(said)
    with pytest.raises(RelaySshError) as error:
        await ssh.client.host_key(NEW, 22, alias=ALIAS)
    assert error.value.key == key


# ── with the bot's key ───────────────────────────────────────────────────────
async def test_the_requests_go_with_the_key_and_the_code_on_stdin(ssh: Ssh, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    code = "c" * 60
    ssh.says({"rc": 4, "out": json.dumps({"ok": False, "code": "unit", "args": {"why": "x"}}), "err": code})
    reply = await ssh.client.request(NEW, 22, "setup-start", alias=ALIAS, host_key=HOST_KEY, stdin=code + "\n", sensitive=(code,))
    assert (reply.ok, reply.code, reply.args) == (False, "unit", {"why": "x"})
    call, = ssh.calls
    assert call["key"] == ssh.key and call["remote"] == "setup-start" and call["stdin"] == code + "\n"
    assert code not in json.dumps(call["argv"]) and code not in caplog.text and "SSH_ASKPASS" not in call["env"]


@pytest.mark.parametrize(("said", "shell"), [
    ({"rc": 0}, True), ({"rc": 2, "out": json.dumps({"ok": False, "error": "refused"})}, False),
], ids=["a-shell", "the-agents-line"])
async def test_whether_the_key_still_opens_a_shell(ssh: Ssh, said: dict[str, Any], shell: bool) -> None:
    ssh.says(said)
    assert await ssh.client.opens_shell(NEW, 22, alias=ALIAS, host_key=HOST_KEY) is shell


# ── an expired password ──────────────────────────────────────────────────────
ASKED = ["You are required to change your password immediately (administrator enforced).\r\n",
         "Current password: ", "New password: ", "Retype new password: "]


async def test_an_expired_password_becomes_a_new_one(ssh: Ssh, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    ssh.says({"tty": ASKED, "rc": 0})
    fresh = await ssh.client.renew_password(NEW, 22, alias=ALIAS, host_key=HOST_KEY, password=PASSWORD)
    assert fresh is not None and valid_password(fresh) and len(fresh) >= 20
    call, = ssh.calls
    assert call["typed"] == [PASSWORD + "\n", fresh + "\n", fresh + "\n"] and call["options"]["RequestTTY"] == "force"
    assert fresh not in json.dumps([call["argv"], call["env"]]) and fresh not in caplog.text and PASSWORD not in caplog.text
    assert list(ssh.memory.iterdir()) == []


@pytest.mark.parametrize("said", [
    {"tty": [*ASKED[:3], "BAD PASSWORD: it is too simple\r\nNew password: "], "rc": 1},
    {"tty": [*ASKED[:2], "\r\npasswd: Authentication token manipulation error\r\n"], "rc": 1},
    {"tty": ASKED, "rc": 10},
    {"tty": ["Enter the hoster's one-time code: "], "rc": 1},
    {"rc": 255, "err": DENIED},
], ids=["asked-again", "old-one-refused", "passwd-failed", "another-question", "no-login"])
async def test_anything_else_ends_the_exchange(ssh: Ssh, said: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module, "RENEW_TIMEOUT", 1.0)
    ssh.says(said)
    assert await ssh.client.renew_password(NEW, 22, alias=ALIAS, host_key=HOST_KEY, password=PASSWORD) is None
    assert list(ssh.memory.iterdir()) == []


def test_the_askpass_is_a_program(tmp_path: Path) -> None:
    helper = ROOT / module.ASKPASS
    assert os.access(helper, os.X_OK) and stat.S_IMODE(helper.stat().st_mode) == 0o755
    assert helper.read_text(encoding="utf-8").startswith("#!/bin/sh\n")
