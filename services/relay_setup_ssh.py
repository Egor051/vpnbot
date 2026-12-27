"""The bot's ssh to a server that is to become a relay (docs/relay.md «The bot installs a relay»).

Everything services/relay_ssh.py is not for: a relay's agent answers whitelisted requests to the
bot's key, while a new server has no agent, and the first login is the hoster's root password or
the bot's own key with a full shell behind it. So here, and only here:

* :meth:`RelaySetupClient.host_key` — the host key and the ways to log in, WITHOUT logging in: the
  one connection that trusts on first use. Everything after it is pinned to that key;
* :meth:`RelaySetupClient.login` — ``scripts/vpn-relay-setup`` runs there over ssh's stdin
  (:data:`ACTIONS`, nothing else), with the password or with the key;
* :meth:`RelaySetupClient.request` — the four requests of the line ``prepare`` left in
  authorized_keys, with the key;
* :meth:`RelaySetupClient.renew_password` — an expired password is exchanged for a new one.

THE PASSWORD. ssh takes it from ``scripts/relay-askpass``, which reads a 0600 file in a 0700
directory on tmpfs, once, and deletes it; the directory is gone when the call ends, whatever the end
is, and :func:`sweep` clears what a killed bot left. It is in no argv and in no environment, one
wrong answer ends the call (``NumberOfPasswordPrompts=1``: fail2ban), and on the way through another
relay only the relay's own hop can ask for it: the hub's one runs with ``BatchMode=yes`` and
without the askpass variables.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import secrets
import shutil
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from adapters.shell_runner import COMMAND_NOT_FOUND_RETURNCODE, TIMEOUT_RETURNCODE
from services.relay_ssh import (
    BANNER_CUT,
    PASSWORD_EXPIRED,
    PROXY_SHELL,
    JumpHost,
    RelayAgentClient,
    RelaySshError,
    _DENIED,
    _last_json,
    _learned_key,
    _pin_lines,
    _ssh_failure,
    host_key_fingerprint,
    ssh_reason,
    ssh_reason_error,
)

logger = logging.getLogger(__name__)

SCRIPT = Path("scripts/vpn-relay-setup")
ASKPASS = Path("scripts/relay-askpass")
ACTIONS = ("preflight", "prepare")
REQUESTS = ("setup-status", "setup-start", "setup-log", "setup-clean", "setup-clean-anyway")
ASKPASS_FILE_VAR = "VPN_RELAY_ASKPASS"
# The unit's RuntimeDirectory= (0700), else shared memory: both tmpfs.
TMPFS = (Path("/run/vpn-bot"), Path("/dev/shm"))  # noqa: S108 - a private directory is made there
PASS_PREFIX = "relay-pass-"  # noqa: S105 - a directory's name
MAX_PASSWORD = 256
REDACT_FROM = 8
SCRIPT_MAX = 256 << 10
NO_PYTHON = 97
RENEW_TIMEOUT = 45.0
OUTPUT_MAX = 400_000
KEY, PASSWORD, NOBODY = "key", "password", "nobody"

# What runs there: the length of the script and the action are its arguments, the script and its
# input come on stdin. A server without python3 is not Ubuntu 24.04: it says what it is.
_REMOTE = (
    "if command -v python3 >/dev/null 2>&1; then exec python3 -I -c 'import sys; src = sys.stdin.buffer.read(int(sys.argv[1])); "
    'sys.argv = ["vpn-relay-setup", sys.argv[2]]; exec(compile(src, "vpn-relay-setup", "exec"), '
    '{"__name__": "__main__", "SOURCE": src.decode()})'
    "' %d %s; else cat /etc/os-release; exit 97; fi"
)
# passwd's questions on Ubuntu, in the order they are matched: the second one holds the third.
_AGAIN = re.compile(r"(?:retype|re-enter|repeat)[^\n:]*password: ?$", re.I)
_OLD = re.compile(r"(?:current|\(current\) unix|old) password: ?$", re.I)
_NEW = re.compile(r"new (?:unix )?password: ?$", re.I)


@dataclass(frozen=True, slots=True)
class HostKey:
    """What the server says before anybody logs in."""

    key: str
    # The ways it offers root: "publickey", "password", …
    ways: frozenset[str]

    @property
    def fingerprint(self) -> str:
        return host_key_fingerprint(self.key)


@dataclass(frozen=True, slots=True)
class SetupReply:
    """An answer of scripts/vpn-relay-setup. *code*: why not (i18n ``rsetup_<code>``)."""

    ok: bool
    payload: Mapping[str, Any] = field(default_factory=dict)

    @property
    def code(self) -> str:
        code = self.payload.get("code")
        return code if isinstance(code, str) and re.fullmatch(r"[a-z0-9_]{1,40}", code) else "internal"

    @property
    def args(self) -> dict[str, str]:
        args = self.payload.get("args")
        return {str(k)[:40]: str(v)[:300] for k, v in args.items()} if isinstance(args, Mapping) else {}

    @property
    def error(self) -> str:
        return str(self.payload.get("error") or self.payload.get("text") or "")[:600]


def _tmpfs(mounts: str) -> set[str]:
    return {fields[1] for line in mounts.splitlines() if len(fields := line.split()) > 2 and fields[2] == "tmpfs"}


def private_directory(roots: Sequence[Path] = TMPFS, *, mounts: Path = Path("/proc/mounts")) -> Path:
    """Where the password may lie for the seconds of a login: memory, never a disk."""
    try:
        memory = _tmpfs(mounts.read_text(encoding="utf-8"))
    except OSError:
        memory = set()
    for root in roots:
        if root.is_dir() and os.access(root, os.W_OK) and any(str(place) in memory for place in (root, *root.parents)[:-1]):
            return root
    raise RelaySshError("нет tmpfs для пароля", key="rsetup_err_no_tmpfs")


def sweep(roots: Sequence[Path] = TMPFS) -> None:
    """The bot's start: nothing of a login outlives the process that ran it."""
    for root in roots:
        with contextlib.suppress(OSError):
            for left in root.glob(f"{PASS_PREFIX}*"):
                if left.is_dir() and not left.is_symlink() and left.stat().st_uid == os.geteuid():
                    shutil.rmtree(left, ignore_errors=True)


def valid_password(text: str) -> bool:
    return 0 < len(text) <= MAX_PASSWORD and text.isprintable()


def new_password() -> str:
    return secrets.token_urlsafe(18)


class RelaySetupClient:
    def __init__(self, agent: RelayAgentClient, repo_root: Path, *, tmpfs: Sequence[Path] = TMPFS) -> None:
        # Its keys, its runner, its option set.
        self.agent = agent
        self.repo_root = repo_root
        self.tmpfs = tmpfs

    # ------------------------------------------------------------ the calls
    async def host_key(self, host: str, port: int, *, alias: str, via: JumpHost | None = None) -> HostKey:
        """Nobody logs in: the server refuses «none» and names the ways it would take."""
        code, _, err, learned = await self._ssh(host, port, "true", alias=alias, host_key=None, login=NOBODY, via=via)
        denied = _DENIED.search(err)
        if learned is None or denied is None:
            if code == 0:
                raise RelaySshError("сервер пускает root без пароля", key="rsetup_err_open")
            raise _ssh_failure(err.strip(), via=via, target=f"{host}:{port}")
        return HostKey(learned, frozenset(denied["ways"].split(",")))

    async def login(
        self, host: str, port: int, action: str, data: Mapping[str, Any], *, alias: str, host_key: str,
        password: str | None, via: JumpHost | None = None, timeout: float = 120.0,
    ) -> SetupReply:
        """*action* of scripts/vpn-relay-setup as root. *password* None: with the bot's key."""
        if action not in ACTIONS:
            raise RelaySshError("не действие установки", key="relay_ssh_bad_request")
        script = await asyncio.to_thread(self._script)
        code, out, err, _ = await self._ssh(
            host, port, _REMOTE % (len(script.encode("utf-8")), action), alias=alias, host_key=host_key,
            login=KEY if password is None else PASSWORD, password=password, via=via, stdin=script + json.dumps(dict(data)), timeout=timeout,
        )
        return self._reply(code, out, err, f"{host}:{port}", via, password=password is not None)

    async def request(
        self, host: str, port: int, request: str, *, alias: str, host_key: str, via: JumpHost | None = None,
        stdin: str | None = None, sensitive: Sequence[str] = (),
    ) -> SetupReply:
        """One request of the forced command `prepare` gave the bot's key."""
        if request not in REQUESTS:
            raise RelaySshError("запрос не из списка установки", key="relay_ssh_bad_request")
        code, out, err, _ = await self._ssh(host, port, request, alias=alias, host_key=host_key, login=KEY, via=via, stdin=stdin,
                                            sensitive=sensitive)
        return self._reply(code, out, err, f"{host}:{port}", via, password=False)

    async def opens_shell(self, host: str, port: int, *, alias: str, host_key: str, via: JumpHost | None = None) -> bool:
        """Whether the bot's key still runs a command of its choice there: the forced command of a
        relay's agent answers everything else than its own requests with a refusal in JSON."""
        code, out, err, _ = await self._ssh(host, port, "true", alias=alias, host_key=host_key, login=KEY, via=via)
        if code == 255:
            raise _ssh_failure(err.strip(), via=via, target=f"{host}:{port}")
        return not _last_json(out)

    # ------------------------------------------------------------ an expired password
    async def renew_password(
        self, host: str, port: int, *, alias: str, host_key: str, password: str | None, via: JumpHost | None = None,
    ) -> str | None:
        """sshd runs `passwd` instead of the command when the password has expired, and wants a
        terminal for it. Three questions at most, each answered once; anything else ends the call.
        None: it did not work, the old password stands."""
        fresh = new_password()
        with self._call(host, port, "true", alias=alias, host_key=host_key, login=KEY if password is None else PASSWORD,
                        password=password, via=via, tty=True) as (argv, env, _):
            process = await asyncio.create_subprocess_exec(
                *argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                env=env, start_new_session=True)
            changed = False
            try:
                async with asyncio.timeout(RENEW_TIMEOUT):
                    # passwd says nothing when it worked: its exit code does. A connection cut after the
                    # last answer leaves it open which one holds now: the new one is tried, and shown.
                    changed = await self._passwd(process, password, fresh) and await process.wait() in (0, 255)
            except (TimeoutError, OSError):
                pass
            finally:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
                await process.wait()
        logger.info("The expired password of a new relay was %s", "renewed" if changed else "not renewed")
        return fresh if changed else None

    @staticmethod
    async def _passwd(process: asyncio.subprocess.Process, password: str | None, fresh: str) -> bool:
        """True: every question was answered, the new password twice, and none was asked again."""
        assert process.stdin is not None and process.stdout is not None
        questions = [(_AGAIN, fresh), (_OLD, password), (_NEW, fresh)]
        seen = ""
        while data := await process.stdout.read(4096):
            seen = (seen + data.decode("utf-8", errors="replace"))[-4096:]
            asked = next((one for one in questions if one[0].search(seen)), None)
            if asked is None:
                if re.search(r"password: ?$", seen, re.I):
                    return False   # a question answered already: the answer was refused
                continue
            if asked[1] is None:
                return False   # with the key: nobody knows the old one
            questions.remove(asked)
            seen = ""
            process.stdin.write((asked[1] + "\n").encode("utf-8"))
            await process.stdin.drain()
        return not any(one[0] in (_AGAIN, _NEW) for one in questions)

    # ------------------------------------------------------------ one ssh
    def _script(self) -> str:
        path = self.repo_root / SCRIPT
        try:
            with open(path, encoding="utf-8") as fh:
                text = fh.read(SCRIPT_MAX + 1)
        except OSError as exc:
            raise RelaySshError(f"нет {SCRIPT} в checkout бота", key="relay_pair_no_installer") from exc
        if len(text) > SCRIPT_MAX:
            raise RelaySshError(f"{SCRIPT} слишком большой", key="relay_pair_no_installer")
        return text

    @contextlib.contextmanager
    def _call(
        self, host: str, port: int, remote: str, *, alias: str, host_key: str | None, login: str, password: str | None = None,
        via: JumpHost | None = None, tty: bool = False,
    ) -> Iterator[tuple[list[str], dict[str, str], Path]]:
        """(argv, environment, known_hosts) of one connection; its files are gone afterwards."""
        agent = self.agent
        agent._check_target(host, port)
        root = private_directory(self.tmpfs) if password is not None else agent.work_dir
        work = Path(tempfile.mkdtemp(prefix=PASS_PREFIX if password is not None else "relay-setup-", dir=root))
        try:
            known = work / "known_hosts"
            known.write_text(_pin_lines(alias, port, host_key) if host_key is not None else "", encoding="utf-8")
            options = agent._options(known_hosts=known, alias=alias, strict=host_key is not None)
            env = {"PATH": os.environ.get("PATH") or os.defpath, "HOME": str(work), "LC_ALL": "C", "SHELL": PROXY_SHELL}
            if login != KEY:
                options |= {"PubkeyAuthentication": "no", "PreferredAuthentications": "none"}
            if password is not None:
                options |= {"BatchMode": "no", "PasswordAuthentication": "yes", "PreferredAuthentications": "password",
                            "NumberOfPasswordPrompts": "1"}
                secret = work / "password"
                fd = os.open(secret, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(password + "\n")
                env |= {"SSH_ASKPASS": str((self.repo_root / ASKPASS).resolve()), "SSH_ASKPASS_REQUIRE": "force", ASKPASS_FILE_VAR: str(secret)}
            if tty:
                options["RequestTTY"] = "force"
            if via is not None:
                hub = work / "known_hosts.hub"
                hub.write_text(_pin_lines(via.alias, via.port, via.host_key), encoding="utf-8")
                # The hub's hop never sees the password: BatchMode=yes, and no askpass in its environment.
                bare = ["env", *(word for name in ("SSH_ASKPASS", "SSH_ASKPASS_REQUIRE", ASKPASS_FILE_VAR) for word in ("-u", name))]
                options["ProxyCommand"] = agent.proxy_command([*bare, *agent.jump_argv(via, host, port, known_hosts=hub)])
                options["ProxyUseFdpass"] = "no"
            argv = [agent.ssh_binary, "-F", "/dev/null", "-p", str(port), "-l", "root"]
            if login == KEY:
                argv += ["-i", str(agent.keys.key_path)]
            for name, value in options.items():
                argv += ["-o", f"{name}={value}"]
            yield [*argv, "--", host, remote], env, known
        finally:
            shutil.rmtree(work, ignore_errors=True)

    async def _ssh(
        self, host: str, port: int, remote: str, *, alias: str, host_key: str | None, login: str, password: str | None = None,
        via: JumpHost | None = None, stdin: str | None = None, timeout: float = 60.0, sensitive: Sequence[str] = (),
    ) -> tuple[int, str, str, str | None]:
        """(exit code, stdout, stderr, the host key learned without a pin)."""
        if login == KEY:
            self.agent.keys.public_key()   # fails early and plainly
        with self._call(host, port, remote, alias=alias, host_key=host_key, login=login, password=password, via=via) as (argv, env, known):
            result = await self.agent.runner.run(
                argv, timeout=timeout, env=env, input_text=stdin or "", max_output_chars=OUTPUT_MAX,
                # Nothing prints it; a short one may be a word of the server's JSON ("root", "22").
                sensitive_values=[*sensitive, *([password] if password is not None and len(password) >= REDACT_FROM else [])])
            learned = _learned_key(known.read_text(encoding="utf-8"), alias) if host_key is None else None
        if result.returncode == COMMAND_NOT_FOUND_RETURNCODE and result.stderr == "command not found":
            raise RelaySshError("нет ssh-клиента на сервере", key="relay_ssh_no_client")
        if result.returncode == TIMEOUT_RETURNCODE and result.stderr == "timeout":
            raise RelaySshError("сервер не ответил вовремя", key="relay_ssh_timeout")
        return result.returncode, result.stdout, result.stderr, learned

    @staticmethod
    def _reply(code: int, out: str, err: str, target: str, via: JumpHost | None, *, password: bool) -> SetupReply:
        payload = _last_json(out)
        if payload:
            return SetupReply(code == 0 and payload.get("ok") is True, payload)
        reason = ssh_reason(code, out, err, password=password)
        if code == 255 and (via is not None or reason in (None, BANNER_CUT)):
            raise _ssh_failure(err.strip(), via=via, target=target, password=password)
        if reason is not None:
            raise ssh_reason_error(reason, target, err if code == 255 or reason == PASSWORD_EXPIRED else out)
        if code == NO_PYTHON:
            name = re.search(r'^PRETTY_NAME="?([^"\n]{1,80})', out, re.M)
            return SetupReply(True, {"problems": [{"code": "os", "args": {"found": name[1] if name else "?"}}], "facts": {}})
        last = next((line.strip()[:300] for line in reversed((err or out).splitlines()) if line.strip()), f"exit {code}")
        raise RelaySshError(f"сервер ответил непонятно: {last}", key="rsetup_err_answer", params={"source": last})

