"""SSH from the main server to a relay's agent (docs/relay.md).

* :class:`RelayKeyStore` — the bot's ONE key for every relay,
  ``/etc/vpn-bot/relay_ssh/id_ed25519`` (0600, owned by the bot's user), generated
  once with ``cryptography`` and never replaced. Read with the checks of the TOTP
  key: a regular file, no symlink, private to the bot's uid. In the helper-nonroot
  model, where the bot cannot write ``/etc/vpn-bot``, create it once as root
  (docs/relay.md). The JUMP key (:func:`jump_key_store`,
  ``/etc/vpn-bot/relay_ssh/id_ed25519_jump``) is a second key of the same model:
  it only opens the way THROUGH another relay (below) and never reaches an agent.
* :class:`RelayAgentClient` — one call = one ``ssh`` process (OpenSSH client) with
  every option pinned on the command line (``-F /dev/null``: no user or system
  config), the bot's key only, no agent, no forwarding, no tty, batch mode. The
  relay's authorized_keys forces ``vpn-relay-agent`` anyway; the request is one of
  its whitelisted command lines, built here from validated values only.

Host keys: trust on first use, CONFIRMED by the operator. The pairing's first call
(a ``status`` the unpaired agent refuses — no secret goes out) runs with an empty
known_hosts and ``StrictHostKeyChecking=accept-new`` under ``HostKeyAlias``; the key
it learned is returned, its fingerprint (:func:`host_key_fingerprint`) is shown in the
bot next to the one scripts/install.sh printed on the relay, and only after
«Совпадает» does the ``hello`` run — already pinned to that key — and the key is
stored in ``relays.host_key`` (services/relays.py). Every later call
writes that one key to a private temporary known_hosts and runs with
``StrictHostKeyChecking=yes`` — a relay that shows another key is refused
(:class:`RelayHostKeyMismatch`). The alias makes the pin independent of the address
(a relay re-addressed by DNS keeps its key).

THROUGH A HUB (:class:`JumpHost`) — here the word for the external relay a call goes
through; no relay has such a role (services/relays.py chooses it per call). The TSPU cuts
SSH from the main server to the relays in Russia; one abroad reaches both. Such a call is
the same ssh to the relay with a ``ProxyCommand`` — a second, fully pinned ``ssh``
(``-F /dev/null``, the SAME option set, the JUMP key, the hub's own alias and pinned
host key, ``StrictHostKeyChecking=yes`` always) that only runs ``-W <relay>:<port>``.
Not ``-J``: ProxyJump starts the jump ssh with defaults (``~/.ssh``, any identity)
that cannot be pinned. The relay's hop keeps its own alias, key and known_hosts:
the session on the relay is an ordinary agent session (a NEW one — the proof
``vpn-relay-apply input-confirm`` wants). On the hub the jump key's ONE line is

    restrict,port-forwarding,permitopen="<relay>:<port>"[,...],command="/bin/false" ssh-ed25519 …

written by the hub's agent (``jump key=… open=…``): no shell, no pty, forwarding
only to the relays the bot lists — and the client refuses a target that is not in
that list (:attr:`JumpHost.opens`) before any process starts.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import os
import re
import shlex
import shutil
import stat
import tempfile
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from adapters.shell_runner import COMMAND_NOT_FOUND_RETURNCODE, TIMEOUT_RETURNCODE, ShellRunner
from config import validators
from services.service_text import service_text
from services.errors import ServiceError

logger = logging.getLogger(__name__)

RELAY_SSH_DIR = Path("/etc/vpn-bot/relay_ssh")
KEY_NAME = "id_ed25519"
KEY_COMMENT = "vpn-bot-relay"
# The jump key: the hub lets it forward to the relays behind it, nothing else.
JUMP_KEY_NAME = "id_ed25519_jump"
JUMP_KEY_COMMENT = "vpn-bot-relay-jump"
_MAX_KEY_BYTES = 16 * 1024
_HOST_KEY = re.compile(r"(ssh-ed25519|ecdsa-sha2-nistp(?:256|384|521)|ssh-rsa) ([A-Za-z0-9+/]+={0,2})")
_ALIAS = re.compile(r"vpn-relay-[a-z0-9-]{1,40}")
# What ProxyCommand runs in: ssh hands it to $SHELL -c, and the bot's own $SHELL may
# be /usr/sbin/nologin (deploy/create-vpn-bot-user.sh).
PROXY_SHELL = "/bin/sh"
# The longest request (MAX_REQUEST of scripts/vpn-relay-agent): a `jump` list.
MAX_REQUEST = 4096
# At most this many relays behind one hub (MAX_JUMP_OPEN of scripts/vpn-relay-agent).
MAX_JUMP_OPEN = 32
# An ed25519 public key's base64 blob: "ssh-ed25519" + 32 bytes, always 68 characters.
_ED25519_BLOB = r"AAAAC3NzaC1lZDI1NTE5AAAAI[A-Za-z0-9+/]{43}"
_JUMP_OPEN = r"[A-Za-z0-9.-]{1,253}:[0-9]{1,5}"
# `failover-set` / `probe` (docs/failover.md): an upstream, a target.
_VIA = r"[a-z0-9][a-z0-9-]{0,31}@[A-Za-z0-9.-]{1,253}"
_PROBE = r"[A-Za-z0-9.-]{1,253}:[0-9]{1,5}/[A-Za-z0-9.-]{1,253}"
# `tcp-probe` (services/relay_access.py): an address.
_TCP = r"[0-9]{1,3}(?:\.[0-9]{1,3}){3}:[0-9]{1,5}"
# `pkg-…`: the scopes and the admin's labels of the OS packages (docs/packages.md).
_PKG_SCOPES = r"(?:security|all|nored|green|security-nored|security-green)"
_PKG_LABEL = r"[a-z0-9][a-z0-9+.-]{1,54}:[ryg]"
_PKG_RISK = rf"(?: risk=(?:-|{_PKG_LABEL}(?:,{_PKG_LABEL}){{0,39}}))?"
# The whitelist of scripts/vpn-relay-agent, again: nothing else is ever sent.
# tests/test_relay_jump.py runs both on the same requests.
_REQUEST = re.compile(
    r"hello(?: [A-Za-z0-9_-]{43})?|status|update|update-status|rollback|uninstall|input-confirm|input-filter (?:on|off)|jump-off"
    r"|ssh-port-finish port=[0-9]{1,5} since=[0-9]{1,12}|ssh-port-keep since=[0-9]{1,12}"
    r"|ssh-port-resume since=[0-9]{1,12}|ssh-port-set port=[0-9]{1,5}|sshd-check|update-log"
    r"|check-sni sni=[A-Za-z0-9.-]{1,253}|authorized-key-add|main-watch-set|main-watch-off|reboot-offset-set minutes=[0-9]{1,3}"
    rf"|pkg-check(?: refresh=[01])?{_PKG_RISK}|pkg-plan scope={_PKG_SCOPES}{_PKG_RISK}"
    rf"|pkg-upgrade scope={_PKG_SCOPES}(?: repair=1(?: remove=[0-9a-f]{{16}})?)?{_PKG_RISK}|pkg-status"
    r"|pkg-security owner=(?:bot|ubuntu) choice=[0-9]{1,11}"
    r"|sshd-override-off path=/etc/ssh/sshd_config\.d/[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}\.conf"
    r"|apply target=[A-Za-z0-9.-]{1,253} tcp=[0-9]{1,5}(?:,[0-9]{1,5}){0,7} udp=[0-9]{1,5}(?:,[0-9]{1,5}){0,7}"
    r"(?: opt=(?:none|[0-9]{1,5}(?:,[0-9]{1,5}){0,7}))?"
    r"|failover-set sni=[A-Za-z0-9.-]{1,253}(?: port=[0-9]{1,5})? fails=[0-9]{1,2} window=[0-9]{1,4} interval=[0-9]{1,5} back=[0-9]{1,5}"
    rf"(?: via={_VIA}(?:,{_VIA}){{0,3}})?|failover-off|failover-return|failover-pin to=[a-z0-9][a-z0-9-]{{0,31}}"
    r"|failover-drill to=[a-z0-9][a-z0-9-]{0,31} seconds=[0-9]{1,3}"
    rf"|probe(?: deep=1)? targets={_PROBE}(?:,{_PROBE}){{0,7}}"
    rf"|tcp-probe targets={_TCP}(?:,{_TCP}){{0,3}}|setup-status|sshd-keyonly"
    rf"|jump key={_ED25519_BLOB} open={_JUMP_OPEN}(?:,{_JUMP_OPEN}){{0,{MAX_JUMP_OPEN - 1}}}"
)


class RelayKeyUnavailable(ServiceError):
    """The bot's relay key cannot be read or created."""


class RelaySshError(ServiceError):
    """The relay could not be reached over SSH (network, auth, host key)."""


class RelayHostKeyMismatch(RelaySshError):
    """The relay presented another host key than the one pinned at pairing."""


class RelayKeyStore:
    """An ed25519 key of the bot for the relays (generated once, 0600).

    The agent key by default; :func:`jump_key_store` is the jump key, the same model
    next to it.
    """

    def __init__(self, directory: Path = RELAY_SSH_DIR, *, name: str = KEY_NAME, comment: str = KEY_COMMENT) -> None:
        self.directory = directory
        self.comment = comment
        self.key_path = directory / name
        self.pub_path = directory / f"{name}.pub"

    def _unavailable(self, message: str, key: str) -> RelayKeyUnavailable:
        return RelayKeyUnavailable(message, key=key, params={"path": str(self.key_path)})

    def exists(self) -> bool:
        return os.path.lexists(self.key_path)

    def _read_private(self) -> bytes:
        try:
            fd = os.open(self.key_path, os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError:
            raise self._unavailable("нет ключа relay", "relay_key_missing") from None
        except OSError as exc:
            raise self._unavailable("ключ relay недоступен", "relay_key_unusable") from exc
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_size > _MAX_KEY_BYTES:
                raise self._unavailable("ключ relay не обычный файл", "relay_key_unusable")
            if os.name == "posix" and (st.st_uid != os.geteuid() or st.st_mode & 0o077):
                logger.warning(
                    "Relay key %s: owner %s mode %o is not private to uid %s",
                    self.key_path, st.st_uid, st.st_mode & 0o777, os.geteuid(),
                )
                raise self._unavailable("ключ relay не приватный", "relay_key_unusable")
            return os.read(fd, _MAX_KEY_BYTES + 1)
        finally:
            os.close(fd)

    def public_key(self) -> str:
        """``ssh-ed25519 AAAA…`` of the existing key (derived from the private key)."""
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        try:
            key = serialization.load_ssh_private_key(self._read_private(), password=None)
        except (ValueError, TypeError) as exc:
            raise self._unavailable("ключ relay повреждён", "relay_key_unusable") from exc
        if not isinstance(key, Ed25519PrivateKey):
            raise self._unavailable("ключ relay не ed25519", "relay_key_unusable")
        return key.public_key().public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH).decode()

    def ensure(self) -> str:
        """The public key; the key pair is generated first if there is none (never replaced)."""
        if self.exists():
            return self.public_key()
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        key = Ed25519PrivateKey.generate()
        private = key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.OpenSSH, serialization.NoEncryption()
        )
        public = key.public_key().public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH)
        try:
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd = os.open(self.key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        except FileExistsError:
            return self.public_key()
        except OSError as exc:
            logger.warning("Relay key %s cannot be created: %s", self.key_path, exc)
            raise self._unavailable("не удалось создать ключ relay", "relay_key_create_failed") from exc
        try:
            os.write(fd, private)
            os.fsync(fd)
        finally:
            os.close(fd)
        try:
            self.pub_path.write_bytes(public + f" {self.comment}\n".encode())
            os.chmod(self.pub_path, 0o644)
        except OSError:
            logger.warning("Relay public key %s could not be written (the private key is fine)", self.pub_path)
        logger.info("Relay SSH key created at %s", self.key_path)
        return public.decode()


def jump_key_store(directory: Path = RELAY_SSH_DIR) -> RelayKeyStore:
    """The bot's jump key: ``<directory>/id_ed25519_jump``, the agent key's model."""
    return RelayKeyStore(directory, name=JUMP_KEY_NAME, comment=JUMP_KEY_COMMENT)


@dataclass(frozen=True, slots=True)
class JumpHost:
    """The hub a call goes through: where its sshd answers, its pinned host key (it
    is a relay with an agent — the same TOFU pin), and the relays its jump line
    opens. The client refuses a target outside *opens* before any process starts."""

    host: str
    port: int
    alias: str
    host_key: str
    opens: frozenset[tuple[str, int]]


def jump_request(public_key: str, opens: Iterable[tuple[str, int]]) -> str:
    """The hub agent's request for the jump line: ``jump key=<blob> open=<h:p>,…``
    (sorted, unique) — or ``jump-off`` when nothing is behind the hub."""
    fields = (public_key or "").split()
    if len(fields) < 2 or fields[0] != "ssh-ed25519" or re.fullmatch(_ED25519_BLOB, fields[1]) is None:
        raise RelaySshError("jump-ключ не ssh-ed25519", key="relay_ssh_bad_request")
    entries = sorted({(host.lower(), int(port)) for host, port in opens})
    if not entries:
        return "jump-off"
    if len(entries) > MAX_JUMP_OPEN:
        raise RelaySshError(
            f"за hub больше {MAX_JUMP_OPEN} relay", key="relay_jump_too_many", params={"count": len(entries)}
        )
    for host, port in entries:
        if not valid_ssh_host(host) or not 1 <= port <= 65535:
            raise RelaySshError(f"{host}:{port} — не адрес relay", key="relay_ssh_bad_host")
    request = f"jump key={fields[1]} open=" + ",".join(f"{host}:{port}" for host, port in entries)
    if len(request) > MAX_REQUEST or _REQUEST.fullmatch(request) is None:
        raise RelaySshError("список jump не помещается в запрос", key="relay_jump_too_many",
                            params={"count": len(entries)})
    return request


@dataclass(frozen=True, slots=True)
class AgentReply:
    """One answer of the agent: its exit code and JSON (``{}`` when there was none)."""

    returncode: int
    payload: dict[str, Any]
    # The host key learned on a trust-on-first-use call: "<type> <base64>".
    learned_host_key: str | None = None

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and self.payload.get("ok") is True

    @property
    def error(self) -> str:
        """The agent's words, with their code when it sent one (services/service_text.py)."""
        return service_text(self.payload, "error") or f"agent exit {self.returncode}"


def valid_ssh_host(host: str) -> bool:
    """A DNS name or an IPv4 address — never something ssh could read as an option."""
    try:
        return bool(validators.dns_name_or_ipv4("host", host)) and not host.startswith("-")
    except validators.InvalidValue:
        return False


def parse_host_key(value: str) -> str:
    match = _HOST_KEY.fullmatch((value or "").strip())
    if match is None:
        raise RelaySshError("непонятный ключ хоста", key="relay_ssh_bad_host_key")
    return f"{match[1]} {match[2]}"


# ssh-keygen's names of the key types, in the fingerprint line.
_KEY_LABELS = {
    "ssh-ed25519": "ED25519",
    "ecdsa-sha2-nistp256": "ECDSA",
    "ecdsa-sha2-nistp384": "ECDSA",
    "ecdsa-sha2-nistp521": "ECDSA",
    "ssh-rsa": "RSA",
}


def host_key_fingerprint(host_key: str) -> str:
    """``SHA256:<base64> (ED25519)`` — what ``ssh-keygen -l -E sha256`` says of the key,
    and exactly the line scripts/install.sh prints on the relay at the end of its run
    (``relay_host_key_fingerprints``, the same rule; tests/test_install_relay.py runs
    both on the same keys). The operator compares the two before the bot pins the key."""
    key_type, blob = parse_host_key(host_key).split()
    try:
        raw = base64.b64decode(blob, validate=True)
    except binascii.Error as exc:
        raise RelaySshError("непонятный ключ хоста", key="relay_ssh_bad_host_key") from exc
    digest = base64.b64encode(hashlib.sha256(raw).digest()).decode("ascii").rstrip("=")
    return f"SHA256:{digest} ({_KEY_LABELS[key_type]})"


class RelayAgentClient:
    """Runs one whitelisted agent request on a relay over ssh (directly, or via a hub)."""

    def __init__(
        self,
        runner: ShellRunner,
        keys: RelayKeyStore,
        *,
        jump_keys: RelayKeyStore | None = None,
        ssh_binary: str = "ssh",
        work_dir: Path | None = None,
        connect_timeout: int = 10,
    ) -> None:
        self.runner = runner
        self.keys = keys
        self.jump_keys = jump_keys
        self.ssh_binary = ssh_binary
        self.work_dir = work_dir
        self.connect_timeout = connect_timeout

    def _options(self, *, known_hosts: Path, alias: str, strict: bool) -> dict[str, str]:
        """THE option set of every hop (the relay's and the hub's alike)."""
        return {
            "BatchMode": "yes",
            "IdentitiesOnly": "yes",
            "IdentityAgent": "none",
            "PubkeyAuthentication": "yes",
            "PasswordAuthentication": "no",
            "KbdInteractiveAuthentication": "no",
            "UserKnownHostsFile": str(known_hosts),
            "GlobalKnownHostsFile": "/dev/null",
            "HostKeyAlias": alias,
            "StrictHostKeyChecking": "yes" if strict else "accept-new",
            "CheckHostIP": "no",
            "UpdateHostKeys": "no",
            "HashKnownHosts": "no",
            "ConnectTimeout": str(self.connect_timeout),
            "ServerAliveInterval": "10",
            "ServerAliveCountMax": "3",
            "ForwardAgent": "no",
            "ForwardX11": "no",
            "ClearAllForwardings": "yes",
            "RequestTTY": "no",
            "ControlMaster": "no",
            "ControlPath": "none",
            "LogLevel": "ERROR",
        }

    @staticmethod
    def _check_target(host: str, port: int) -> None:
        if not valid_ssh_host(host):
            raise RelaySshError(f"{host!r} — не DNS-имя и не IPv4", key="relay_ssh_bad_host")
        if not 1 <= port <= 65535:
            raise RelaySshError("порт ssh вне 1..65535", key="relay_ssh_bad_host")

    def jump_argv(self, jump: JumpHost, host: str, port: int, *, known_hosts: Path) -> list[str]:
        """The hub's hop: ``ssh … -W <relay>:<port> -- <hub>`` with the jump key, the
        hub's alias and pinned key — strict, always (the hub was paired long ago)."""
        self._check_target(jump.host, jump.port)
        self._check_target(host, port)
        if _ALIAS.fullmatch(jump.alias) is None:
            raise RelaySshError("плохой alias", key="relay_ssh_bad_request")
        if (host.lower(), port) not in jump.opens:
            raise RelaySshError(
                f"{host}:{port} не за hub {jump.host}", key="relay_ssh_not_behind_hub",
                params={"value": f"{host}:{port}", "hub": jump.host},
            )
        if self.jump_keys is None:
            raise RelaySshError("нет jump-ключа", key="relay_agent_unavailable")
        options = self._options(known_hosts=known_hosts, alias=jump.alias, strict=True)
        # The one value that differs: at ERROR the hop says only "stdio forwarding
        # failed"; at INFO it says why ("administratively prohibited" — not in the
        # hub's permitopen; "connect failed" — the hub cannot reach the relay).
        options["LogLevel"] = "INFO"
        argv = [self.ssh_binary, "-F", "/dev/null", "-i", str(self.jump_keys.key_path), "-p", str(jump.port), "-l", "root"]
        for name, value in options.items():
            argv += ["-o", f"{name}={value}"]
        # Lower case, like the hub's list: sshd compares a permitopen host with strcmp.
        return [*argv, "-W", f"{host.lower()}:{port}", "--", jump.host]

    @staticmethod
    def proxy_command(argv: Sequence[str]) -> str:
        """*argv* as ONE ProxyCommand value: ssh runs it as ``$SHELL -c "exec …"`` and
        expands ``%`` tokens first — every word is shell-quoted, every ``%`` doubled."""
        return " ".join(shlex.quote(word) for word in argv).replace("%", "%%")

    def argv(
        self,
        host: str,
        port: int,
        request: str,
        *,
        alias: str,
        known_hosts: Path,
        pinned: bool,
        jump: JumpHost | None = None,
        jump_known_hosts: Path | None = None,
    ) -> list[str]:
        self._check_target(host, port)
        if len(request) > MAX_REQUEST or _REQUEST.fullmatch(request) is None:
            raise RelaySshError("запрос не из списка агента", key="relay_ssh_bad_request")
        if _ALIAS.fullmatch(alias) is None:
            raise RelaySshError("плохой alias", key="relay_ssh_bad_request")
        options = self._options(known_hosts=known_hosts, alias=alias, strict=pinned)
        if jump is not None:
            if jump_known_hosts is None or jump.alias == alias:
                raise RelaySshError("hub и relay — один alias", key="relay_ssh_bad_request")
            options["ProxyCommand"] = self.proxy_command(self.jump_argv(jump, host, port, known_hosts=jump_known_hosts))
            options["ProxyUseFdpass"] = "no"
        argv = [self.ssh_binary, "-F", "/dev/null", "-i", str(self.keys.key_path), "-p", str(port), "-l", "root"]
        for name, value in options.items():
            argv += ["-o", f"{name}={value}"]
        return [*argv, "--", host, request]

    async def call(
        self,
        host: str,
        port: int,
        request: str,
        *,
        alias: str,
        host_key: str | None,
        timeout: float | None = 60.0,
        sensitive: Sequence[str] = (),
        via: JumpHost | None = None,
        stdin: str | None = None,
    ) -> AgentReply:
        """Run *request*; ``host_key=None`` = the trust-on-first-use call of a pairing
        (the relay's hop only: a hub's hop is always pinned). *stdin* goes to the agent's
        stdin (a pairing's bare ``hello``: the token, never in this host's argv).
        ``timeout=None``: no total limit — the agent ends the call, and a connection that
        dies ends it through ServerAlive* (the long ``update``, services/relays.py)."""
        self.keys.public_key()  # fails early, with a clear reason, without a usable key
        if via is not None:
            if self.jump_keys is None:
                raise RelaySshError("нет jump-ключа", key="relay_agent_unavailable")
            self.jump_keys.public_key()
        work = Path(tempfile.mkdtemp(prefix="relay-ssh-", dir=self.work_dir))
        try:
            os.chmod(work, 0o700)
            known_hosts = work / "known_hosts"
            if host_key is None:
                known_hosts.write_text("", encoding="utf-8")
            else:
                known_hosts.write_text(_pin_lines(alias, port, host_key), encoding="utf-8")
            jump_known: Path | None = None
            if via is not None:
                jump_known = work / "known_hosts.hub"
                jump_known.write_text(_pin_lines(via.alias, via.port, via.host_key), encoding="utf-8")
            argv = self.argv(
                host, port, request, alias=alias, known_hosts=known_hosts, pinned=host_key is not None,
                jump=via, jump_known_hosts=jump_known,
            )
            extra: dict[str, Any] = {}
            if via is not None:
                extra["env"] = {**os.environ, "SHELL": PROXY_SHELL}
            if stdin is not None:
                extra["input_text"] = stdin
            result = await self.runner.run(
                argv, timeout=timeout, sensitive_values=sensitive, max_output_chars=200_000, **extra
            )
            learned = None
            if host_key is None:
                learned = _learned_key(known_hosts.read_text(encoding="utf-8"), alias)
        finally:
            shutil.rmtree(work, ignore_errors=True)
        if result.returncode == COMMAND_NOT_FOUND_RETURNCODE:
            raise RelaySshError("нет ssh-клиента на сервере (apt install openssh-client)", key="relay_ssh_no_client")
        if result.returncode == TIMEOUT_RETURNCODE:
            raise RelaySshError("relay не ответил вовремя", key="relay_ssh_timeout")
        if result.returncode == 255:
            raise _ssh_failure(result.stderr.strip(), via=via, target=f"{host}:{port}")
        payload = _last_json(result.stdout)
        if not payload and (reason := ssh_reason(result.returncode, result.stdout, result.stderr)) is not None:
            # The server let ssh in and ran something else than the agent.
            raise ssh_reason_error(reason, f"{host}:{port}", result.stderr or result.stdout)
        return AgentReply(returncode=result.returncode, payload=payload, learned_host_key=learned)


def _pin_lines(alias: str, port: int, host_key: str) -> str:
    pinned_key = parse_host_key(host_key)
    return f"{alias} {pinned_key}\n[{alias}]:{port} {pinned_key}\n"


# What ssh prints when an ESTABLISHED session is cut (never at the connect or the auth):
# its own kill by a signal, the peer closing the session («Connection to X closed by
# remote host.» — not kex_exchange_identification's, which is a refused connect), a
# ServerAlive timeout, a read or a write on a dead connection.
_DROPPED_MARKS = (
    re.compile(r"Killed by signal \d+"),
    re.compile(r"^Connection to \S+ closed by remote host\.", re.M),
    re.compile(r"^Timeout, server \S+ not responding\.", re.M),
    re.compile(r"^(?:client_loop: send disconnect|Read from remote host \S+|Write failed): ", re.M),
)


# Why ssh did not get in, by its own words (OpenSSH 9.6 of Ubuntu 24.04). The first that
# fits: a banner that never came is a time-out as well.
TCP_TIMEOUT, BANNER_TIMEOUT, BANNER_CUT, CONN_REFUSED, NO_ROUTE, DNS = (
    "tcp_timeout", "banner_timeout", "banner_cut", "refused", "no_route", "dns")
KEY_REFUSED, BAD_PASSWORD, PASSWORD_DISABLED, PASSWORD_EXPIRED, ROOT_DISABLED, HOST_KEY_CHANGED = (
    "key_refused", "bad_password", "password_disabled", "password_expired", "root_disabled", "host_key_changed")
_REASONS = (
    (HOST_KEY_CHANGED, re.compile(r"Host key verification failed|REMOTE HOST IDENTIFICATION HAS CHANGED")),
    (DNS, re.compile(r"Could not resolve hostname")),
    (BANNER_TIMEOUT, re.compile(r"Connection timed out during banner exchange")),
    (TCP_TIMEOUT, re.compile(r"(?:Connection|Operation) timed out|^Connection to \S+ port \d+ timed out", re.M)),
    (CONN_REFUSED, re.compile(r"Connection refused")),
    (NO_ROUTE, re.compile(r"No route to host|Network is unreachable")),
    (PASSWORD_EXPIRED, re.compile(r"Password change required but no TTY available")),
    (ROOT_DISABLED, re.compile(r'Please login as the user "')),
    (BANNER_CUT, re.compile(
        r"^(?:kex_exchange_identification|banner exchange): |^Connection (?:closed|reset) by \S+ port \d+", re.M)),
)
_DENIED = re.compile(r"Permission denied \((?P<ways>[a-z,-]{1,80})\)")
# Nothing was asked of the relay when a call ends with one of these.
SSH_REASONS = (*(name for name, _ in _REASONS if name != HOST_KEY_CHANGED), KEY_REFUSED, BAD_PASSWORD, PASSWORD_DISABLED)
SSH_REASON_KEYS = frozenset(f"relay_ssh_{name}" for name in SSH_REASONS)


def ssh_reason(returncode: int, stdout: str, stderr: str, *, password: bool = False) -> str | None:
    """Why ssh did not let us in, one of the words above; None — it does not say, or it did.
    *password*: the login was by a password, not by the bot's key.

    Two of them are not ssh's 255: an expired password ends the session with 1, and an image
    that wants another user than root (`command=` in its authorized_keys) says so on stdout."""
    text = f"{stderr[-8192:]}\n{stdout[-2048:] if returncode != 255 else ''}"
    if returncode != 255:
        return next((name for name, mark in _REASONS if name in (PASSWORD_EXPIRED, ROOT_DISABLED) and mark.search(text)), None)
    denied = _DENIED.search(text)
    if denied is not None:
        if not password:
            return KEY_REFUSED
        return BAD_PASSWORD if {"password", "keyboard-interactive"} & set(denied["ways"].split(",")) else PASSWORD_DISABLED
    return next((name for name, mark in _REASONS if mark.search(text)), None)


def _last_line(text: str) -> str:
    return next((line.strip()[:300] for line in reversed(text.splitlines()) if line.strip()), "—")


def ssh_reason_error(reason: str, target: str, said: str) -> RelaySshError:
    if reason == HOST_KEY_CHANGED:
        return RelayHostKeyMismatch("ключ хоста relay не совпадает с закреплённым", key="relay_ssh_host_key_changed")
    return RelaySshError(f"ssh не вошёл на {target}: {_last_line(said)}", key=f"relay_ssh_{reason}", params={"target": target, "source": _last_line(said)})


def _hub_failed(stderr: str, hub: str) -> str | None:
    """What the hop TO the hub said, when it is that hop that failed: ssh names its host. Only when
    nothing can have started on the relay: a hub that was not connected to, or one that went away
    before the relay said its banner. A hub lost later cut a session that was up (``_session_cut``):
    asking again through another one could run the command twice."""
    early = "kex_exchange_identification: " in stderr
    named = re.compile(rf"(?:connect to host|resolve hostname{'|Connection to|closed by|reset by' if early else ''}) {re.escape(hub)}\b")
    return next((line.strip()[:300] for line in stderr.splitlines() if named.search(line)), None)


def _hub_cut(stderr: str, hub: str) -> bool:
    """A connection to the hub that ended when the relay could have begun its work."""
    return re.search(rf"(?:Connection to|closed by|reset by) {re.escape(hub)}\b", stderr) is not None


def _session_cut(stderr: str) -> bool:
    return not stderr or any(mark.search(stderr) for mark in _DROPPED_MARKS)


def _ssh_failure(stderr: str, *, via: JumpHost | None, target: str, password: bool = False) -> RelaySshError:
    """What an ssh exit 255 means, in one error (the hub's hop prints to the same stderr)."""
    last = stderr.splitlines()[-1][:300] if stderr else "—"
    if via is not None:
        if "administratively prohibited" in stderr:
            return RelaySshError(
                f"hub {via.host} не пускает к {target}", key="relay_ssh_jump_refused",
                params={"hub": via.host, "value": target},
            )
        if f"@{via.host}: Permission denied" in stderr:
            # The HUB refused the jump key (ssh names the host it was given): its jump
            # line is gone or holds another key — the hub's agent can write it again.
            return RelaySshError(
                f"hub {via.host} не принял jump-ключ", key="relay_ssh_jump_denied", params={"hub": via.host},
            )
        if "open failed: connect failed" in stderr or "stdio forwarding failed" in stderr:
            return RelaySshError(
                f"hub {via.host} не достучался до {target}", key="relay_ssh_jump_connect",
                params={"hub": via.host, "value": target, "error": last},
            )
        if (said := _hub_failed(stderr, via.host)) is not None:
            return RelaySshError(f"hub {via.host} не ответил: {said}", key="relay_ssh_hub_down", params={"hub": via.host, "source": said})
    if "Host key verification failed" in stderr or "REMOTE HOST IDENTIFICATION HAS CHANGED" in stderr:
        if via is not None:
            return RelayHostKeyMismatch(
                "ключ хоста hub или relay не совпадает с закреплённым", key="relay_ssh_host_key_changed_hub",
                params={"hub": via.host},
            )
        return RelayHostKeyMismatch("ключ хоста relay не совпадает с закреплённым", key="relay_ssh_host_key_changed")
    if _session_cut(stderr) or (via is not None and _hub_cut(stderr, via.host)):
        # ssh exited 255 without a reason of its own (the session was cut: a dropped
        # connection, the host or the network restarting, ssh killed by the bot's own
        # stop) — say that, not «SSH: —».
        return RelaySshError("ssh-соединение оборвалось", key="relay_ssh_dropped",
                             params={"error": last if stderr else ""})
    if (reason := ssh_reason(255, "", stderr, password=password)) is not None:
        return ssh_reason_error(reason, target, stderr)
    return RelaySshError(
        f"ssh: {last if stderr else 'ошибка соединения'}",
        key="relay_ssh_failed",
        params={"error": last},
    )


def _learned_key(text: str, alias: str) -> str | None:
    for line in text.splitlines():
        fields = line.split()
        if len(fields) >= 3 and (fields[0] == alias or fields[0].startswith(f"[{alias}]:")):
            try:
                return parse_host_key(f"{fields[1]} {fields[2]}")
            except RelaySshError:
                return None
    return None


def _last_json(stdout: str) -> dict[str, Any]:
    for line in reversed(stdout.strip().splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                data = json.loads(line)
            except ValueError:
                continue
            return data if isinstance(data, dict) else {}
    return {}
