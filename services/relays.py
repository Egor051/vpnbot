"""Relays — ONE model, ONE service (docs/relay.md).

A relay is one row of ``relays``. How it is managed is a property of that row,
not a separate entity:

* **with an agent** (``relay.agent`` set — ``relays.ssh_host IS NOT NULL``): the
  bot reaches ``vpn-relay-agent`` on the relay over SSH with its one key and runs
  ``status`` / ``update`` / ``apply`` / ``uninstall`` there;
* **without** (``relay.agent is None``): a relay set up by hand — the legacy one
  from ``.env`` among them. It keeps working exactly as before; the panel offers
  to connect an agent to it, which changes nothing about the relay or its keys.

:class:`RelayService` is the only writer of the table and of ``relay_pairings``.
Everything goes through it, SUPERADMIN only (:class:`services.errors.AccessDenied`
otherwise), audited (entity ``relay``), under ONE asyncio lock. An agent call that
can take minutes (``update``, ``apply``, ``uninstall``) does not hold the lock
while the relay works: the relay is marked busy under the lock, the call runs, the
result is written under the lock again — anything else that wants to change that
relay meanwhile is refused («relay занят»), everything else goes on.

Ways a relay comes into existence or gets its agent — both through a pairing code
(services/relay_pairing.py) and ``scripts/install.sh --relay`` on the relay:

* **new relay** (:meth:`RelayService.issue_new`): name + the PUBLIC host its links
  will point at (a DNS name; an IPv4 works but a burned address then has to be
  changed at every client) + the main server's DNS name. Completing the code
  creates the relay with its agent in one transaction. The SSH address the
  operator sends is stored as the agent's ``ssh_host`` and never becomes
  ``relay.host``. The panel offers no other way to create a relay.
* **agent for an existing relay** (:meth:`RelayService.issue_attach`): completing
  the code writes ONLY the agent columns — name, label, host and keys stay as they
  are; ``source_ips`` may only grow (by the addresses the agent reports). The SSH
  address must be this relay (equal to its host, inside its source IPs, or the
  same address its host resolves to) — otherwise «это другой сервер». Any failure
  leaves the relay exactly as it was.

Every write replaces the bot's :class:`services.relay.RelayCatalog` snapshot right
away (the bot is the single writer; the subscription endpoint reads the table on
every request anyway). A relay's ``name`` is the value its keys carry in
``vpn_keys.relay`` and never changes; a name that any key row still carries can
never be given to a new relay.

Deleting a relay with an agent runs ``uninstall`` on the relay FIRST (so no DNAT
to this server is left behind), then removes the row. A relay that still has keys
loses each through the SAME path the key screen uses (backend removal, traffic
archive, audit), stopping at the first failure; running it again finishes the job.

THROUGH AN EXTERNAL RELAY (docs/relay.md «Managing a relay through another one»). The TSPU cuts SSH
from the main server to the RU relays. Every agent call to a relay that is **behind the
hub** — «через hub» on its card (``relays.via_hub``), or any relay that is not external
while the DNS names point at a spare — goes through an external relay, the jump host of
the call (:meth:`_through`; the code and its messages call it «hub»; no relay HAS such a
role: the spare in use, else the first live one by the admin's order, and the next one
when it does not answer): ssh to it with the bot's JUMP key, ``-W`` on to the relay, both
hops pinned (services/relay_ssh.py). Its agent keeps ONE authorized_keys line for the jump
key whose ``permitopen`` lists exactly those relays' ``ssh_host:ssh_port``;
:meth:`sync_jumps` writes it on EVERY external relay (``jump key=… open=…`` / ``jump-off``)
whenever the set changes — the flag, a switch of the names, a pairing, a detach, a delete —
so any of them can take over, and before a call through one. A pairing completed while the
relay is behind the hub says ``hello`` through it too; the outside checks from here cannot
pass then, so the relay's own ``vpn-relay-apply check`` (``status``, through the hub)
stands in for them.

BRINGING A RELAY TO THE DEFAULTS («Довести», :meth:`RelayService.harden`).
scripts/install.sh writes a NEW relay ``SSH_PORT=<the port sshd listens on>`` and
``RELAY_INPUT_FILTER=off`` — on purpose, so its first deploy cannot cut the bot off —
and nothing moved them on afterwards (he2, the hub all traffic goes through, ran SSH on
22 with no input filter). :func:`hardening_of` reads what is left from the agent's last
status; ``harden`` does it in two atomic steps, each rolled back when it fails:

1. the input filter: ``input-filter on`` (the agent applies it from a staged .env, the
   helper's dead-man armed), confirmed by ``input-confirm`` from a NEW ssh session of
   the bot (through the hub for a relay behind it), then ``input-filter on`` again
   commits .env. Not confirmed → ``input-filter off`` (or, when the relay cannot be
   reached at all, the dead-man within 5 minutes; .env never said on).
2. SSH off 22: ``ssh-port-set port=54321`` (phase 1: both ports), then
   :meth:`finish_ssh_port` — the bot's call ON 54321 is the proof, phase 2 closes 22.
   The new port not answering → ``ssh-port-set port=22`` cancels phase 1.

The filter goes FIRST: it is the bigger protection (every listener but sshd closed on
the host that carries the traffic) and the step that heals itself (the dead-man), so a
port move that cannot finish — a provider's firewall dropping 54321 — leaves the relay
filtered, on 22. The move then runs the path every default relay takes (filter on; the
filter follows the listeners; main's probe or the bot's new session confirms each TCP
set, and main's probe of {22, 54321} is a proof for phase 2 too). The price: two more
dead-man rounds, each confirmed by the bot itself.

THE INPUT FILTER. A ``status`` that reports ``PENDING CONFIRM`` (a deploy applied a
TCP set main's probe could not confirm — in the fallback mode main cannot reach the
relay at all) is answered with ``input-confirm``: the agent runs ``vpn-relay-apply
input-confirm`` inside the bot's ssh session, a NEW one, which is exactly the proof
that check wants. After ``update``, in the health loop, and from the card.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import ipaddress
import json
import logging
import re
import socket
import sqlite3
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from adapters.clock import ClockProvider
from config import validators
from config.settings import Settings
from i18n import t
from models.dto import AGENT_UNINSTALLED_KEY, Relay, RelayAgent, RelayPairing, ServerPolicy
from models.enums import AuditEntityType, VpnKeyType
from repositories.relays import MAIN_SERVER_ID, RelayRepository, RelayUsage
from services.audit import AuditService
from services.deploy_result import (
    REPO_SSHD_DROPINS,
    SSHD_AUTH_KEYS,
    SSHD_DROPIN,
    DeployFailure,
    deploy_failure_from,
)
from services.errors import InvalidOperation, NotFound, ServiceError
from services.notes import MAX_NOTE_LENGTH, normalize_note
from services.relay import RelayCatalog, RelaySnapshot, relay_ipv4, spare_order
from services.relay_topology import carriers
from services.relay_health import AgentCheck, agent_check_from_status, stage_text, tls_probe, udp_relay_probe
from services.relay_operator_keys import KEY_REASONS, RSA_MIN_BITS, OperatorKey, kept_keys, with_key
from services.relay_reboot import (
    REBOOT_OFFSET_MAX,
    RebootStatus,
    SlotPlan,
    last_slot,
    pairing_slot,
    plan_slots,
    reboot_slots,
    reboot_status_of,
)
from services.relay_pairing import (
    COMPLETION_GRACE_SECONDS,
    PAIRING_TTL_SECONDS,
    SETUP_TTL_SECONDS,
    PairingCode,
    PairingCodeError,
    encode_pairing_code,
    format_ports,
    installer_source,
    new_token,
    parse_ports,
    parse_target_host,
    relay_command,
    valid_dns_name,
)
from services.relay_ssh import (
    AgentReply,
    JumpHost,
    RelayAgentClient,
    RelayKeyStore,
    RelaySshError,
    SSH_REASON_KEYS,
    host_key_fingerprint,
    jump_request,
)
from services.service_text import ServiceText, error_said
from services.users import UserService
from utils.stages import OnStage, nobody

logger = logging.getLogger(__name__)

# Removes one key through its protocol's normal delete path: (actor, key_id).
KeyDeleter = Callable[[int, int], Awaitable[None]]

PROTOCOL = 1
DEFAULT_SSH_PORT = 22
# `update` / `rollback` run a whole relay deploy in the agent's transient unit — minutes when CI is
# green for the release, and well over 40 on a 1 vCPU relay when it has no verdict: the relay then
# runs the test suite itself. The
# call has NO total limit (None): the agent ends it — with the deploy's result, or with
# «stalled» when the deploy printed nothing for its quiet limit (UPDATE_QUIET_LIMIT in
# scripts/vpn-relay-agent; an older agent with its own total limit) — and a connection
# that dies ends it through ssh's ServerAlive* (services/relay_ssh.py) within ~30 s.
AGENT_UPDATE_TIMEOUT: float | None = None
# Following a deploy whose ssh session died (RelayDeployDetached, services/tracked_ops.py):
# how long the bot keeps asking `update-status` for its verdict (the relay's own quiet
# limit ends a stalled deploy well before), and how long a status that is not this run's
# may stand before the deploy is taken as never started.
UPDATE_FOLLOW_LIMIT_SECONDS = 4 * 3600
UPDATE_START_GRACE_SECONDS = 90
# Never seen running and the relay never answers: the deploy is not taken as started for
# longer than this (its ssh error is the answer).
UPDATE_UNREACHABLE_LIMIT_SECONDS = 30 * 60
# The ssh errors of a session that was CUT (services/relay_ssh.py _ssh_failure): only
# these may have left a deploy running on the relay.
DETACHED_SSH_KEYS = frozenset({"relay_ssh_dropped", "relay_ssh_timeout"})
UNINSTALLED_KEY = AGENT_UNINSTALLED_KEY
# The agent's AGENT_VERSION from which it knows a request (scripts/vpn-relay-agent:
# 3 — update-status and the progress of an update; 4 — input-filter on|off).
AGENT_SSH_PORT = 3
AGENT_UPDATE_STATUS = 3
AGENT_INPUT_FILTER = 4
# 5 — sshd-check, sshd-override-off, update-log; sshd_drift / sshd_overrides in status.
AGENT_SSHD_OVERRIDE = 5
# 6 — check-sni (RELAY_CHECK_SNI from the bot, «🌐 Смена домена»); check_sni in status.
AGENT_CHECK_SNI = 6
# 7 — rollback: back to the previous release (deploy.sh DEPLOY_ROLLBACK=1, docs/relay.md).
AGENT_ROLLBACK = 7
# 12 — `update-status` says whether the deploy's unit still runs (`unit`).
# 14 — the OS packages: `packages` in status, pkg-check, pkg-upgrade, pkg-status (docs/packages.md).
AGENT_PACKAGES = 14
# What an upgrade installs (scripts/vpn-pkg-update SCOPES): everything, all but the red ones, only
# the green ones, only security.
PACKAGE_SCOPES = ("all", "nored", "green", "security")
# Only the security updates up to a label: the bot's automatic runs (docs/packages.md).
SECURITY_SCOPES = ("security-nored", "security-green")
AGENT_UPDATE_UNIT = 12
# 16 — `pkg-upgrade … repair=1`, `pkg-status` with `alive` / `end`, `past` in update.json.
AGENT_PACKAGES_REPAIR = 16
# 24 — `… repair=1 remove=<id>`: the packages the run before asked about (scripts/vpn-pkg-update).
AGENT_PACKAGES_REMOVE = 24
# 21 — `stops` in update.json: what stopped the deploy, by codes (docs/drift.md).
# 19 — the packages' labels: pkg-plan, the scopes nored / green, risk= (scripts/vpn-pkg-update).
AGENT_PACKAGES_RISK = 19
# 20 — who installs the security updates: pkg-security, `security` in the packages' summary, the
# scopes SECURITY_SCOPES (scripts/vpn-pkg-security).
AGENT_SECURITY = 20
# 15 — an internal relay chooses its upstream itself (docs/failover.md): `failover` in status,
# failover-set / -off / -return, probe, `apply … opt=`.
AGENT_FAILOVER = 15
# 17 — failover-pin; `probe deep=1` (32 KB of answers, as the relay judges its own upstreams).
AGENT_PIN = 17
# 18 — failover-drill: through a spare for two minutes on purpose, back by itself (services/relay_drill.py).
AGENT_DRILL = 18
# …`main-watch-set` / `main-watch-off` (services/main_watch.py).
AGENT_MAIN_WATCH = 22
# 23 — tcp-probe: does an SSH server answer at an address (services/relay_access.py).
AGENT_TCP_PROBE = 23
# 8 — a bare `hello` reads the pairing token from stdin; every answer carries `agent`, so
# the host-key probe (no secret) tells the version before the hello (audit Z09-008).
AGENT_HELLO_STDIN = 8
# 10 — authorized-key-add: an operator's public key (ONE line on stdin) into root's
# authorized_keys (services/relay_operator_keys.py, docs/relay.md «Adding your SSH key»).
AGENT_AUTHORIZED_KEY = 10
# `reboot-offset-set` and `reboot` in the facts (docs/relay.md «Scheduled reboot»).
AGENT_REBOOT_OFFSET = 11
# «Довести relay до нормы» (docs/relay.md#bringing-a-relay-to-the-defaults): the defaults a
# relay is brought to — SSH_PORT's default (DEFAULT_PORT of scripts/vpn-bot-ssh-port,
# deploy/relay/relay.env.example) away from 22, and RELAY_INPUT_FILTER=on.
HARDEN_SSH_PORT = 54321
HARDEN_FROM_PORT = 22
# How `vpn-relay-apply input-status` starts while a TCP set waits for input-confirm.
INPUT_PENDING = "PENDING CONFIRM"
# `vpn-relay-apply check` exit codes a relay may report and still forward: 0, or only
# the input filter's own complaints (16-18) — judged by the FAIL lines.
CHECK_OK_CODES = frozenset({0, 16, 17, 18})
# Why an ssh through the hub may just need the hub's jump line written again.
_JUMP_RESYNC_KEYS = frozenset({"relay_ssh_jump_refused", "relay_ssh_jump_denied"})
# An ssh that did not get to the relay through one external relay (nothing was asked of it):
# the next one is tried.
_JUMP_NEXT_KEYS = _JUMP_RESYNC_KEYS | SSH_REASON_KEYS | {
    "relay_ssh_jump_connect", "relay_ssh_hub_down", "relay_ssh_failed", "relay_agent_refused"}
# External relays one call through another relay tries.
JUMP_TRIES = 2
_ADDRESS = re.compile(r"(?P<host>[A-Za-z0-9.-]{1,253})(?::(?P<port>[0-9]{1,5}))?")


# ── input validation (shared by the service and the panel's steps) ────────────


def parse_relay_name(value: str) -> str:
    """A new relay's name, or a localized error saying what the format is."""
    name = (value or "").strip()
    try:
        return validators.relay_name("name", name)
    except validators.InvalidValue as exc:
        raise InvalidOperation(str(exc), key="err_relay_name_invalid", params={"value": name}) from exc


def parse_relay_label(value: str) -> str:
    """A relay's marker, or a localized error saying what the format is."""
    label = (value or "").strip()
    try:
        return validators.relay_label("label", label)
    except validators.InvalidValue as exc:
        raise InvalidOperation(str(exc), key="err_relay_label_invalid", params={"value": label}) from exc


def parse_relay_host(value: str) -> str:
    """A relay's public host: a DNS name or an IPv4 address, never empty.

    An address must be one clients can reach (:func:`routable`): every key's link
    points at it, and the health loop sends its TLS and QUIC probes to it from this
    server every pass — never to loopback, a private network or link-local (the
    cloud metadata service), the same rule as the relay's SSH address.
    """
    try:
        host = validators.dns_name_or_ipv4("host", value or "")
    except validators.InvalidValue as exc:
        raise InvalidOperation(
            str(exc), key="err_relay_host_invalid", params={"value": (value or "").strip()}
        ) from exc
    if not host:
        raise InvalidOperation("host не задан", key="err_relay_host_required")
    if validators.ipv4_address(host) is not None and not routable(host):
        raise InvalidOperation("это не публичный адрес", key="relay_pair_private_address", params={"value": host})
    return host


def host_is_ipv4(host: str) -> bool:
    """The host is an IPv4 address (allowed, but a burned IP means re-importing every key)."""
    return validators.ipv4_address(host) is not None


def parse_relay_source_ips(value: str) -> tuple[ipaddress.IPv4Network, ...]:
    """A relay's egress list: IPv4 addresses / CIDR networks, comma-separated, never empty.

    Parsed with :func:`config.validators.parse_ipv4_networks`. On a bad entry the
    error names that entry, found by running the same parser over the items one
    by one.
    """
    raw = value or ""
    try:
        networks = validators.parse_ipv4_networks("source_ips", raw)
    except validators.InvalidValue as exc:
        bad = raw.strip()
        for item in raw.split(","):
            try:
                validators.parse_ipv4_networks("source_ips", item)
            except validators.InvalidValue:
                bad = item.strip()
                break
        raise InvalidOperation(str(exc), key="err_relay_source_ips_invalid", params={"value": bad}) from exc
    if not networks:
        raise InvalidOperation("source_ips пуст", key="err_relay_source_ips_required")
    return networks


def parse_relay_note(value: str | None) -> str | None:
    """A relay's note: the key-note rules (one line, bounded length; ``-`` clears it)."""
    try:
        return normalize_note(value)
    except ValueError as exc:
        raise InvalidOperation(str(exc), key="err_relay_note_invalid", params={"max": MAX_NOTE_LENGTH}) from exc


_NOT_REACHABLE = tuple(
    ipaddress.IPv4Network(n)
    for n in (
        "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12",
        "192.168.0.0/16", "224.0.0.0/3",
    )
)


def routable(address: str) -> bool:
    """An address the main server can reach and see traffic from: not RFC 1918, CGNAT,
    loopback, link-local, multicast or reserved (documentation ranges pass: tests)."""
    ip = ipaddress.IPv4Address(address)
    return not any(ip in network for network in _NOT_REACHABLE)


def parse_address(value: str) -> tuple[str, int]:
    """The relay's SSH address: ``host[:port]`` — a DNS name or IPv4, port 22 by default."""
    text = (value or "").strip()
    match = _ADDRESS.fullmatch(text)
    if match is None:
        raise InvalidOperation("адрес relay: host или host:port", key="relay_pair_bad_address", params={"value": text})
    host, port = match["host"].lower(), int(match["port"] or DEFAULT_SSH_PORT)
    is_ip = validators.ipv4_address(host) is not None
    if not (is_ip or valid_dns_name(host)) or not 1 <= port <= 65535:
        raise InvalidOperation("адрес relay: host или host:port", key="relay_pair_bad_address", params={"value": text})
    if is_ip and not routable(host):
        raise InvalidOperation("это не публичный адрес", key="relay_pair_private_address", params={"value": host})
    return host, port


async def resolve_ipv4(host: str) -> list[str]:
    if validators.ipv4_address(host) is not None:
        return [host]
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, None, family=socket.AF_INET, type=socket.SOCK_STREAM)
    except OSError:
        return []
    return sorted({str(info[4][0]) for info in infos})


def _sort_ips(addresses: Iterable[str]) -> list[str]:
    return sorted(set(addresses), key=lambda a: tuple(int(x) for x in a.split(".")))


def _covers(networks: tuple[ipaddress.IPv4Network, ...], host: str) -> bool:
    address = validators.ipv4_address(host)
    return address is not None and any(address in network for network in networks)


def merge_source_ips(
    current: tuple[ipaddress.IPv4Network, ...], found: Iterable[str]
) -> tuple[tuple[ipaddress.IPv4Network, ...], tuple[str, ...]]:
    """*current* plus every address of *found* it does not cover yet — nothing is removed.

    Returns the merged list and the addresses that were added.
    """
    merged = list(current)
    added: list[str] = []
    for address in _sort_ips(found):
        if not _covers(tuple(merged), address):
            merged.append(ipaddress.IPv4Network(f"{address}/32"))
            added.append(address)
    return tuple(merged), tuple(added)


def _audit_view(relay: Relay) -> dict[str, object]:
    """The audited fields of a relay (no secrets — a relay has none; the host key is public)."""
    view: dict[str, object] = {
        "name": relay.name,
        "label": relay.label,
        "host": relay.host,
        "source_ips": validators.format_ipv4_networks(relay.source_ips),
        "enabled": relay.enabled,
        "in_subscriptions": relay.in_subscriptions,
        "note": relay.note,
        "location": relay.location,
    }
    if relay.agent is not None:
        view["agent"] = {
            "ssh": f"{relay.agent.ssh_host}:{relay.agent.ssh_port}",
            "target_host": relay.agent.target_host,
            "tcp": list(relay.agent.tcp_ports),
            "udp": list(relay.agent.udp_ports),
        }
    return view


def _version_number(raw: str) -> int | None:
    raw = raw.strip()
    return int(raw) if raw.isdigit() and len(raw) <= 6 else None


def agent_version_number(agent: RelayAgent | None) -> int | None:
    """The agent's AGENT_VERSION (scripts/vpn-relay-agent) as its last answer said it,
    None when it is not known (no answer kept yet, not a number)."""
    return _version_number(agent.agent_version) if agent is not None else None


def agent_older_than(agent: RelayAgent | None, version: int) -> bool:
    """The agent is KNOWN to be older than *version* (an unknown version is not)."""
    number = agent_version_number(agent)
    return number is not None and number < version


@dataclass(frozen=True, slots=True)
class FailoverConfig:
    """What an internal relay is told (docs/failover.md): the SNI and the port of its probe,
    N failures in a row within T seconds, the least time between two switches of its own, the
    auto-return (0: off) and its other upstreams by priority as (relay name, host)."""

    sni: str
    fails: int
    window: int
    interval: int
    back: int = 0
    upstreams: tuple[tuple[str, str], ...] = ()
    port: int = 443

    def request(self) -> str:
        via = ",".join(f"{name}@{host}" for name, host in self.upstreams)
        port = f" port={self.port}" if self.port != 443 else ""
        return (f"failover-set sni={self.sni}{port} fails={self.fails} window={self.window} interval={self.interval} "
                f"back={self.back}" + (f" via={via}" if via else ""))

    def matches(self, report: Mapping[str, Any]) -> bool:
        """The relay's ``failover`` report says it already runs with exactly this."""
        config = report.get("config")
        if report.get("enabled") is not True or not isinstance(config, Mapping):
            return False
        rows = config.get("upstreams")
        have = tuple((str(r.get("id")), str(r.get("host"))) for r in rows if isinstance(r, Mapping)) if isinstance(rows, list) else ()
        return (config.get("sni"), config.get("port", 443), config.get("fails"), config.get("window"), config.get("interval"),
                config.get("return_after"), have) == (
                self.sni, self.port, self.fails, self.window, self.interval, self.back, self.upstreams)


def agent_release(agent: RelayAgent | None) -> str:
    """How the agent is named to a superadmin: the release its checkout is on
    (``git describe`` of the last status, «v3.2.0»), else its AGENT_VERSION («#2»)."""
    status = (agent.last_status or {}) if agent is not None else {}
    checkout = status.get("checkout")
    describe = str(checkout.get("describe") or "") if isinstance(checkout, dict) else ""
    if re.fullmatch(r"v[0-9][A-Za-z0-9.+-]{0,60}", describe):
        return describe
    number = agent_version_number(agent)
    return f"#{number}" if number is not None else "?"


@dataclass(frozen=True, slots=True)
class SshdOverride:
    """A FOREIGN SSHD OVERRIDE (scripts/vpn-relay-agent, docs/relay.md «A foreign
    sshd override»): a file in sshd_config.d the repo does not install that beats a repo
    auth key — the keys it beats, the check's texts, the file's mtime (a file that comes
    back is a new one)."""

    path: str
    keys: tuple[str, ...]
    texts: tuple[str, ...] = ()
    mtime: int | None = None

    @property
    def name(self) -> str:
        return self.path.rsplit("/", 1)[-1]


def sshd_overrides_of(raw: object) -> tuple[SshdOverride, ...]:
    """An agent's ``sshd_overrides`` (``status`` / ``sshd-check``), validated: only a file
    directly in sshd_config.d that the repo does not install, beating a known auth key."""
    if not isinstance(raw, list):
        return ()
    found: list[SshdOverride] = []
    for item in raw[:16]:
        if not isinstance(item, Mapping):
            continue
        path, keys, texts, mtime = item.get("path"), item.get("keys"), item.get("texts"), item.get("mtime")
        if not isinstance(path, str) or SSHD_DROPIN.fullmatch(path) is None or path.rsplit("/", 1)[-1] in REPO_SSHD_DROPINS:
            continue
        clean = tuple(k for k in (keys if isinstance(keys, list) else []) if isinstance(k, str) and k in SSHD_AUTH_KEYS)
        if not clean or any(o.path == path for o in found):
            continue
        found.append(SshdOverride(
            path=path, keys=clean,
            texts=tuple(str(x)[:300] for x in (texts if isinstance(texts, list) else [])[:8]),
            mtime=mtime if type(mtime) is int and 0 <= mtime < 10**11 else None,
        ))
    return tuple(found)


def personal_keys_of(status: Mapping[str, Any] | None) -> int | None:
    """An agent's ``personal_keys`` (9+): root's authorized_keys lines a person can log in
    with (no command=). None when the status does not say (an older agent, none kept).
    0 is the state docs/relay.md «No personal key, no key-only» is about: the relay's
    deploys neither enable key-only login nor move the SSH port until one is added."""
    raw = (status or {}).get("personal_keys")
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        return None
    return raw


def no_personal_key(reply: AgentReply) -> bool:
    """The agent refused a step that would leave a key-only relay with no key of a person's."""
    if reply.ok:
        return False
    for key in ("ssh_port", "sshd_override", "authorized_key"):
        part = reply.payload.get(key)
        if isinstance(part, Mapping) and part.get("refused") == "no_personal_key":
            return True
    return False


def sshd_drift_of(raw: object) -> dict[str, tuple[str, str]]:
    """An agent's ``sshd_drift``: {auth key: (effective, the repo's)}."""
    if not isinstance(raw, Mapping):
        return {}
    out: dict[str, tuple[str, str]] = {}
    for key, value in raw.items():
        if key in SSHD_AUTH_KEYS and isinstance(value, Mapping):
            out[str(key)] = (str(value.get("have") or "")[:80], str(value.get("want") or "")[:80])
    return out


@dataclass(frozen=True, slots=True)
class SshdCheck:
    """``sshd-check``: the foreign overrides a fresh host check names, the drift of the
    auth keys, when the check ran."""

    overrides: tuple[SshdOverride, ...]
    drift: dict[str, tuple[str, str]]
    checked_at: str = ""


@dataclass(frozen=True, slots=True)
class RelayHardening:
    """What is left to bring a relay to the defaults (see the module docstring)."""

    ssh_on_22: bool    # SSH_PORT is 22 and no migration is under way
    filter_off: bool   # RELAY_INPUT_FILTER=off (input-status «off …»)
    # Foreign sshd overrides the relay's last status names (step 0 checks afresh anyway).
    overrides: tuple[str, ...] = ()

    @property
    def needed(self) -> bool:
        return bool(self.overrides) or self.ssh_on_22 or self.filter_off

    @property
    def agent_version(self) -> int:
        """The agent «Довести» needs: ``sshd-override-off`` (5) for an override,
        ``input-filter`` (4), else ``ssh-port-set`` (3)."""
        if self.overrides:
            return AGENT_SSHD_OVERRIDE
        return AGENT_INPUT_FILTER if self.filter_off else AGENT_SSH_PORT


def hardening_of_status(status: Mapping[str, Any], ssh_port: int) -> RelayHardening | None:
    """What a ``status`` (or a pairing's ``hello``) answer says is left; None when it
    tells nothing about either (no answer kept, an agent too old to say)."""
    filt = status.get("input_status")
    plan = status.get("ssh_migration")
    ports = status.get("ssh_ports")
    if not (isinstance(filt, str) and filt) and not (isinstance(plan, dict) and plan) and not isinstance(ports, list):
        return None
    filter_off = isinstance(filt, str) and filt.startswith("off")
    if isinstance(plan, dict) and plan.get("ssh_port"):
        ssh_on_22 = str(plan.get("ssh_port")) == str(HARDEN_FROM_PORT) and str(plan.get("state") or "") != "phase1"
    else:
        listening = [str(p) for p in ports] if isinstance(ports, list) else []
        ssh_on_22 = ssh_port == HARDEN_FROM_PORT and listening in ([], [str(HARDEN_FROM_PORT)])
    overrides = tuple(o.path for o in sshd_overrides_of(status.get("sshd_overrides")))
    return RelayHardening(ssh_on_22=ssh_on_22, filter_off=filter_off, overrides=overrides)


def hardening_of(relay: Relay) -> RelayHardening | None:
    """:func:`hardening_of_status` of the relay's last kept status (None: no agent, an
    uninstalled one, nothing kept)."""
    agent = relay.agent
    if agent is None or agent_uninstalled(agent) or not agent.last_status:
        return None
    return hardening_of_status(agent.last_status, agent.ssh_port)


def _phase1_since(relay: Relay, port: int) -> int | None:
    """The start of the relay's migration to *port* (phase 1, from its kept status)."""
    plan = (relay.agent.last_status or {}).get("ssh_migration") if relay.agent is not None else None
    if not isinstance(plan, dict) or str(plan.get("state") or "") != "phase1" or str(plan.get("to") or "") != str(port):
        return None
    since = str(plan.get("since") or "")
    return int(since) if since.isdigit() and 0 < int(since) < 10**12 else None


def _ssh_failed(rollback: str, error: str) -> RelayAgentError:
    """Step 2 of «Довести» failed; *rollback* — «restored» or why not."""
    if rollback == "restored":
        return RelayAgentError("переезд SSH не удался, откачен", key="relay_harden_ssh_failed",
                               params={"port": HARDEN_SSH_PORT, "error": error[:300]})
    return RelayAgentError("переезд SSH не удался, откат тоже", key="relay_harden_ssh_failed_stuck",
                           params={"port": HARDEN_SSH_PORT, "error": error[:300], "rollback": rollback[:300]})


def _filter_committed(reply: AgentReply) -> bool:
    state = reply.payload.get("input_filter")
    return reply.ok and isinstance(state, dict) and state.get("committed") is True


# A followed deploy (RelayDeployDetached): update.json's started_at is the relay's clock;
# a status older than the bot's start by more than this is a previous run's.
UPDATE_CLOCK_SKEW_SECONDS = 120
UPDATE_DONE_STATES = frozenset({"succeeded", "noop", "failed"})
# The states of the update unit (``systemctl is-active``) that PROVE it has ended. Anything
# else — active, activating, deactivating, reloading, or "unknown" (the agent's own probe of
# the unit timed out) — proves nothing: the deploy is followed on.
UNIT_ENDED_STATES = frozenset({"inactive", "failed"})


def update_kind(update: Mapping[str, Any]) -> str:
    """``update`` / ``rollback`` of an update.json (an agent before 7 wrote no kind: update)."""
    return "rollback" if update.get("kind") == "rollback" else "update"


def judge_update(
    update: Mapping[str, Any], *, command: str, started_at: int, unit: str | None = None, previous: int | None = None
) -> str:
    """What an ``update-status`` answer says of the deploy the bot started at *started_at*
    (services/tracked_ops.py's verdicts): ``stale`` — not this run (older, another kind,
    empty, or the very update.json that was there before the start: its ``started_at`` is
    *previous* — a retry within the clocks' skew would otherwise take the previous run's
    verdict); ``running``; ``finished`` — succeeded / noop / failed, or "running" while
    the agent (12+) says its unit is gone (killed: it never wrote its verdict)."""
    from services.tracked_ops import FINISHED, RUNNING, STALE, fresh

    if not update or not fresh(update.get("started_at"), started_at, skew=UPDATE_CLOCK_SKEW_SECONDS):
        return STALE
    if previous is not None and update.get("started_at") == previous:
        return STALE
    if update_kind(update) != command:
        return STALE
    state = update.get("state")
    if state in UPDATE_DONE_STATES:
        return FINISHED
    if state == "running":
        return FINISHED if unit in UNIT_ENDED_STATES else RUNNING
    return STALE


# What tells one run of an update from another, kept while it is followed (the pin).
UPDATE_RUN_KEYS = ("started_at", "kind", "from_commit", "release")


def update_run(update: Mapping[str, Any]) -> dict[str, Any]:
    """The pin of the run an update.json tells of (:data:`UPDATE_RUN_KEYS`)."""
    return {k: update[k] for k in UPDATE_RUN_KEYS if update.get(k) is not None}


def _stamp(update: Mapping[str, Any]) -> int:
    value = update.get("started_at")
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def own_update(update: Mapping[str, Any], run: Mapping[str, Any] | None, *, started_at: int = 0,
               previous: int | None = None) -> dict[str, Any] | None:
    """The update.json of ONE run out of an answer that may already tell of a later one.

    A second ``update`` right after a finished one («already at vX», a second long) replaces
    update.json; its ``noop`` was taken for the first run's verdict, whose success nobody ever
    saw or audited (2026-12-23). *run*: the pin of the run that is followed (seen running) —
    only its own ``started_at`` counts. The later file carries it in ``past`` (agent 16+); an
    older agent's does not: then the commit the later run began FROM tells how this one ended.
    None: the later run has not said it yet — ask again. Not pinned yet: the first run after
    *previous* is the one the bot started."""
    raw = update.get("past")
    past = [r for r in raw if isinstance(r, Mapping)] if isinstance(raw, list) else []
    if run is None:
        if previous is not None:
            later = [r for r in past if _stamp(r) > previous and _stamp(r) >= started_at - UPDATE_CLOCK_SKEW_SECONDS]
            if later:
                return _ended_run(min(later, key=_stamp))
        return dict(update)
    if _stamp(update) <= _stamp(run):
        return dict(update)
    for old in past:
        if _stamp(old) == _stamp(run):
            return _ended_run(old)
    began_from = update.get("from_commit")
    if not isinstance(began_from, str) or not began_from:
        return None if update.get("state") == "running" else unit_gone_update(run)
    if run.get("from_commit") and began_from != run["from_commit"]:
        release = str(run.get("release") or update.get("release") or began_from[:12])
        word = "rolled back" if update_kind(run) == "rollback" else "updated"
        return {**run, "state": "succeeded", "to_commit": began_from, "message": f"{word} to {release}", "msg": "to",
                "args": {"rollback": {"text": word, "msg": word.replace(" ", "_"), "args": {}}, "latest": release}}
    return unit_gone_update(run)


def _ended_run(run: Mapping[str, Any]) -> dict[str, Any]:
    """A run another one followed: it is over — «running» there is a run that wrote no verdict."""
    return dict(run) if run.get("state") in UPDATE_DONE_STATES else unit_gone_update(run)


def unit_gone_update(update: Mapping[str, Any]) -> dict[str, Any]:
    """update.json still "running" though its unit is gone: the failure ``update`` itself
    reports in that case (scripts/vpn-relay-agent cmd_update)."""
    return {**update, "state": "failed", "reason": "failed",
            "message": "the update unit ended without a result — the update's log has the cause",
            "msg": "update_unit_ended_without_result_update", "args": {}}


def unknown_request(reply: AgentReply) -> bool:
    """The agent refused the request as one it does not know (an agent from before it)."""
    return not reply.ok and reply.returncode == 2 and "not an agent command" in reply.error


def agent_uninstalled(agent: RelayAgent) -> bool:
    """``uninstall`` already ran on this relay (a delete or a detach that did not finish)."""
    return agent.uninstalled


def main_watch_report(relay: Relay) -> Mapping[str, Any] | None:
    """The relay's ``main_watch`` (scripts/vpn-relay-watch); None: an agent before 22, or none."""
    raw = (relay.agent.last_status or {}).get("main_watch") if relay.agent is not None else None
    return raw if isinstance(raw, Mapping) else None


def watches_main(relay: Relay) -> bool:
    """The relay has the rescue bot's token and watches the main server."""
    return (main_watch_report(relay) or {}).get("enabled") is True


def _slim(payload: Mapping[str, Any]) -> dict[str, object]:
    """What is kept of a status answer (no unbounded fields)."""
    keep = ("agent", "protocol", "target_host", "tcp", "udp", "live_target", "resolved", "ip_forward",
            "units", "ssh_ports", "egress", "checkout", "update", "check", "paired_at", "input_status", "jump",
            "ssh_migration", "sshd_drift", "sshd_overrides", "host_check_at", "check_sni", "personal_keys",
            "reboot", "net", "packages", "optional_tcp", "failover", "main_watch")
    return {k: payload[k] for k in keep if k in payload}


def _risk_word(risk: str) -> str:
    """The admin's labels in a ``pkg-…`` request ("" — nothing said; «-» — none are set)."""
    return f" risk={risk}" if risk else ""


def newer_packages(kept: object, came: object) -> object:
    """The newer of two packages summaries by their ``checked_at``; *came* when it is as new,
    or when one of them is none (an agent that says nothing of the packages any more)."""
    def at(value: object) -> int:
        stamp = value.get("checked_at") if isinstance(value, Mapping) else None
        return stamp if isinstance(stamp, int) and not isinstance(stamp, bool) else 0

    return kept if isinstance(came, Mapping) and at(kept) > at(came) else came


def _beside_check(kept: object, came: Mapping[str, Any]) -> dict[str, Any]:
    """What a relay's kept summary has and a check does not say: the last reboot that was skipped, and
    who installs the security updates — with it, when that changed after the check *came* is of,
    whether unattended-upgrades is on."""
    if not isinstance(kept, Mapping):
        return {}
    beside = {key: kept[key] for key in ("reboot_skip", "security") if key in kept and key not in came}
    security, checked = beside.get("security"), came.get("checked_at")
    if isinstance(security, Mapping) and isinstance(security.get("at"), int) and isinstance(checked, int) and security["at"] >= checked:
        beside["unattended"] = security.get("enabled") is True
    return beside


def only_input_filter_failures(lines: Iterable[str]) -> bool:
    """Every ``FAIL:`` line of a ``vpn-relay-apply check`` is about the input filter.

    The check exits with the code of its FIRST failure and runs the input filter's
    steps before ip_forward, conntrack, TCP and TLS, so an exit 16-18 alone does
    not say the forward is fine — the FAIL lines do. The agent's apply uses the
    same rule (scripts/vpn-relay-agent: only_input_filter_failures) with one
    difference: here NO ``FAIL:`` line at all also passes, because a ``status``
    answer carries only the last 25 lines of the check, and the input filter's
    FAIL lines — the first ones printed — may be cut off; the agent reads the
    whole output and demands at least one.
    """
    fails = [line for line in lines if "FAIL: " in line]
    return all("vpnrelay_input" in line or "listening but filtered" in line for line in fails)


def own_check_healthy(status: Mapping[str, Any]) -> bool:
    """The relay's own ``vpn-relay-apply check`` (in a ``status`` answer) passed, or
    failed on nothing but the input filter: its forward reaches its upstream."""
    check = status.get("check")
    lines = check.get("lines") if isinstance(check, dict) else None
    rc = check.get("rc") if isinstance(check, dict) else None
    text = [str(line) for line in lines] if isinstance(lines, list) else []
    return isinstance(rc, int) and (rc == 0 or (rc in CHECK_OK_CODES and only_input_filter_failures(text)))


def input_pending(status: Mapping[str, Any]) -> bool:
    """The relay's input filter waits for ``input-confirm`` (its dead-man is armed)."""
    value = status.get("input_status")
    return isinstance(value, str) and value.startswith(INPUT_PENDING)


async def _agent_call(
    client: RelayAgentClient,
    host: str,
    port: int,
    request: str,
    *,
    alias: str,
    host_key: str | None,
    timeout: float | None = 60.0,
    sensitive: tuple[str, ...] = (),
    via: JumpHost | None = None,
    stdin: str | None = None,
) -> AgentReply:
    """One agent call; ``via=`` only for a call through the hub and ``stdin=`` only for
    a pairing's bare ``hello`` and ``authorized-key-add`` (any other call is exactly the
    call it always was)."""
    extra: dict[str, Any] = {}
    if via is not None:
        extra["via"] = via
    if stdin is not None:
        extra["stdin"] = stdin
    return await client.call(host, port, request, alias=alias, host_key=host_key, timeout=timeout,
                             sensitive=sensitive, **extra)


def hello_request(token: str, agent_version: str) -> tuple[str, str | None]:
    """A pairing's ``hello`` for an agent that said *agent_version* at the host-key
    probe: the request and what goes on the agent's stdin.

    From AGENT_HELLO_STDIN on, the token goes on stdin and the request is a bare
    ``hello``, so the token is never in ssh's argv on this host (``ps``, audit Z09-008).
    An older agent (its refusal carries no version) only knows ``hello <token>``.
    """
    number = _version_number(agent_version)
    if number is not None and number >= AGENT_HELLO_STDIN:
        return "hello", token + "\n"
    # DEPRECATED: the token in ssh's argv, for agents before v8 only. Remove this path
    # (and `hello <token>` from both whitelists) once every agent is >= v8.
    logger.warning(
        "relay-агент %s не читает токен из stdin: токен спаривания уйдёт в argv ssh (виден в ps "
        "на этом сервере). Обновите relay до агента v%d (scripts/install.sh с новым кодом)",
        f"v{number}" if number is not None else "старой версии", AGENT_HELLO_STDIN,
    )
    return f"hello {token}", None


def warn_legacy_relay_env(settings: Settings) -> bool:
    """At startup: ONE warning when the obsolete RELAY_* variables are still in .env.

    They are not read (relays live in the ``relays`` table); the wizard's
    self-check shows the same thing as a yellow item. True when it warned.
    """
    if not settings.relay_env_vars:
        return False
    logger.warning(
        "RELAY_* в .env устарели и не читаются (relay управляются из админки) — удалите их: %s",
        ", ".join(settings.relay_env_vars),
    )
    return True


# ── errors and results ────────────────────────────────────────────────────────


class RelayAgentError(ServiceError):
    """The agent on the relay refused or failed a request (its reason in params)."""


class RelayUpdateFailed(RelayAgentError):
    """``update`` failed on the relay: :attr:`failure` says why (the cause deploy.sh
    reported, the step, the lines that tell it, the deploy log on the relay)."""

    def __init__(self, failure: DeployFailure) -> None:
        super().__init__(
            f"relay update: {failure.reason}: {failure.message}", key="relay_agent_refused",
            params={"error": failure.message[:300] or failure.reason},
        )
        self.failure = failure


class RelayPackagesRefused(RelayAgentError):
    """``pkg-upgrade`` did not start: *refused* is the agent's reason — dns / egress (the
    network check, as for an update), busy (an update runs), dpkg_lock, dpkg_audit, disk,
    disk:boot, running (an upgrade runs already), failed."""

    def __init__(self, message: str, *, refused: str, relay: str) -> None:
        super().__init__(message, key="relay_packages_refused",
                         params={"name": relay, "error": message[:300], "reason": refused})
        self.refused = refused


class RelayFailoverRefused(RelayAgentError):
    """``failover-return`` or ``failover-drill`` was refused: main (*upstream* None), or the
    spare server, does not pass the relay's probe (*stage*)."""

    def __init__(self, *, relay: str, stage: str, error: str, upstream: str | None = None) -> None:
        params: dict[str, object] = {"name": relay, "stage": stage_text(stage), "error": error[:200] or "—"}
        super().__init__(f"{upstream or 'main'} does not answer the relay: {stage} {error}",
                         key="relay_failover_main_dead" if upstream is None else "relay_failover_backup_dead",
                         params=params if upstream is None else {**params, "upstream": upstream})
        self.stage = stage


class RelayDeployDetached(RelayAgentError):
    """The ssh session of ``update`` / ``rollback`` died (exit 255, a timeout, killed by a
    signal — the bot's own stop among them) while the deploy may go on on the relay, in
    the agent's transient unit. Nothing is decided and nothing is audited yet: the caller
    follows ``update-status`` (:func:`judge_update`, :meth:`RelayService.finish_followed`).
    *started_at*: when the bot started it (unix seconds); *cause*: the ssh error, the
    answer when the deploy turns out never to have started."""

    def __init__(self, *, command: str, started_at: int, cause: ServiceError) -> None:
        super().__init__(str(cause), key=cause.key or "relay_ssh_failed", params=dict(cause.params))
        self.command = command
        self.started_at = started_at
        self.cause = cause


@dataclass(frozen=True, slots=True)
class CheckResult:
    """The outside checks of a relay: True / False / None (not checked: protocol off)."""

    tcp: bool | None
    udp: bool | None
    # True: not probed from here (the relay is behind the hub) — ``tcp`` is the
    # relay's own `vpn-relay-apply check`, asked through the hub.
    via_hub: bool = False

    @property
    def passed(self) -> bool:
        return self.tcp is not False and self.udp is not False

    def describe(self) -> str:
        def mark(value: bool | None) -> str:
            return "—" if value is None else ("ok" if value else "FAIL")

        text = f"TCP {mark(self.tcp)}, UDP {mark(self.udp)}"
        return f"{text} (relay's own check, via hub)" if self.via_hub else text

    def said(self) -> str:
        """:meth:`describe` for a message, in the reader's language."""
        def mark(value: bool | None) -> str:
            return "—" if value is None else t("relay_checks_ok" if value else "relay_checks_fail")

        return t("relay_checks_via_hub" if self.via_hub else "relay_checks", tcp=mark(self.tcp), udp=mark(self.udp))


class PairingCheckFailed(InvalidOperation):
    """The relay answered hello, but traffic through it does not reach this server."""

    def __init__(self, checks: CheckResult) -> None:
        super().__init__(
            "проверка через relay не прошла", key="relay_pair_check_failed", params={"checks": checks.said()}
        )
        self.checks = checks


@dataclass(frozen=True, slots=True)
class RelayOverview:
    """One row of the relay list."""

    relay: Relay
    # ACTIVE keys through this relay right now.
    active_keys: int


@dataclass(frozen=True, slots=True)
class RelayUpdateResult:
    """What an edit changed, plus what the admin should be told about it."""

    before: Relay
    relay: Relay
    changed: tuple[str, ...]
    # Set when the host changed: ACTIVE single (non-bundle) keys through this relay,
    # which hold the old host in a link the user imported and must re-import.
    # Subscriptions follow the new host on their next refresh.
    single_keys_to_reimport: int | None = None
    # Set when the (new) host is an IPv4 address the relay's source IPs do not
    # cover: the panel offers to add it, since a DNAT relay usually egresses from
    # the address it is reached at.
    suggest_source_ip: str | None = None


@dataclass(frozen=True, slots=True)
class RelayDeletionReport:
    """How far a delete got.

    ``deleted`` — the relay row is gone (every key through it was removed first).
    Otherwise ``failed_key_id``/``failure`` name the key that stopped it (None when
    keys simply remain — e.g. one was issued while this ran), ``remaining_keys``
    says how many keys still name the relay, and running the delete again
    continues from there. ``uninstalled`` — ``uninstall`` ran on the relay (now or
    by an earlier, interrupted delete); False for a relay with an agent means the
    relay itself was left as it is (record only).
    """

    relay: Relay
    deleted: bool
    deleted_key_ids: tuple[int, ...] = ()
    failed_key_id: int | None = None
    failure: Exception | None = None
    remaining_keys: int = 0
    uninstalled: bool = False
    # As in DetachReport: only the record went, and the relay has the rescue bot's token.
    watch_left: bool = False


@dataclass(frozen=True, slots=True)
class IssuedPairing:
    pairing: RelayPairing
    code: str
    command: str


# The request of the host-key probe (step 1 of completing a pairing): before its
# ``hello`` the agent refuses everything else at once (exit 3, scripts/vpn-relay-agent),
# but the ssh handshake — and with it the host key — is done by then. Nothing secret
# is in it. From agent v8 on, its refusal says the agent's version (hello_request).
HOST_KEY_PROBE_REQUEST = "status"


@dataclass(frozen=True, slots=True)
class HostKeyProbe:
    """The relay's host key as step 1 of completing a pairing learned it — not pinned,
    not stored: the operator confirms its fingerprint first."""

    pairing_id: int
    ssh_host: str
    ssh_port: int
    host_key: str
    # ``SHA256:<base64> (ED25519)``, as scripts/install.sh prints it on the relay.
    fingerprint: str
    # The agent's AGENT_VERSION from the probe's answer ("" from an agent before v8,
    # whose refusal carries none): how the hello passes the token (hello_request).
    agent_version: str = ""
    # The way the access check found (services/relay_access.py): the relay abroad the calls go
    # through, 0 — directly; None: nobody looked, the bot chooses as for any relay.
    via: int | None = None

    @property
    def tag(self) -> str:
        """What the «Совпадает» button carries: THIS key, so a button of an earlier
        probe (another key) cannot confirm a later one."""
        return hashlib.sha256(self.host_key.encode("ascii")).hexdigest()[:16]


@dataclass(frozen=True, slots=True)
class PairingOutcome:
    relay: Relay
    # True: an agent was connected to an existing relay; False: a new relay.
    attached: bool
    checks: CheckResult
    health_interval: int
    # The source IPs the agent's answer added (an attach never removes any).
    added_source_ips: tuple[str, ...] = ()
    # A NEW relay whose public host does not resolve to the relay: what it
    # resolves to (empty: it does not resolve). None when it is fine.
    host_mismatch: tuple[str, ...] | None = None


@dataclass(frozen=True, slots=True)
class JumpSync:
    """What :meth:`RelayService.sync_jumps` left on the external relays: the relays their
    jump line opens, those that have it now, and the first error of one that does not."""

    opens: tuple[tuple[str, int], ...]
    hubs: tuple[Relay, ...] = ()
    error: ServiceError | None = None


@dataclass(frozen=True, slots=True)
class RouteInfo:
    """How the bot reaches a relay's agent, for its card: through an external relay (because
    of the «через hub» flag, or while the DNS names point at a spare) or directly."""

    via_hub: bool
    # "flag" | "mode" | "" (directly).
    reason: str = ""
    # The one the calls go through; None with via_hub — there is none (calls fail).
    hub: Relay | None = None


@dataclass(frozen=True, slots=True)
class ViaHubResult:
    relay: Relay
    # The hub's jump line could not be written (the flag is saved all the same; the
    # next call through the hub tries again).
    sync_error: ServiceError | None = None


@dataclass(frozen=True, slots=True)
class DetachReport:
    relay: Relay
    uninstalled: bool
    # The rescue bot's token stays there: the relay watched the main server and did not answer.
    watch_left: bool = False


_UNSET = object()


@dataclass(frozen=True, slots=True)
class AuthorizedKeyOutcome:
    """What ``authorized-key-add`` did on one relay."""

    relay: Relay
    key: OperatorKey
    # False: the key was already there (nothing written).
    added: bool
    # ssh-keygen's on the relay (SHA256:…).
    fingerprint: str
    personal_keys: int | None


@dataclass(frozen=True, slots=True)
class AuthorizedKeyPush:
    """One relay of «Применить ко всем relay»: its outcome, or the error."""

    relay: Relay
    outcome: AuthorizedKeyOutcome | None = None
    error: ServiceError | None = None


@dataclass(frozen=True, slots=True)
class RebootOutcome:
    """What ``reboot-offset-set`` did on one relay."""

    relay: Relay
    minutes: int
    # False: the relay's release has no timer yet — .env only, the next update installs it.
    applied: bool
    reboot: RebootStatus | None


@dataclass(frozen=True, slots=True)
class RebootPush:
    """One relay of «Авто для всех relay»: its slot and what became of it."""

    relay: Relay
    minutes: int
    outcome: RebootOutcome | None = None
    # The relay already had this slot: nothing sent.
    unchanged: bool = False
    error: ServiceError | None = None


class RelayService:
    """Every relay: list, edit, delete, pairing codes, the agent. SUPERADMIN only."""

    def __init__(
        self,
        *,
        relays: RelayRepository,
        users: UserService,
        audit: AuditService,
        clock: ClockProvider,
        catalog: RelayCatalog,
        settings: Settings | None = None,
        keys: RelayKeyStore | None = None,
        client: RelayAgentClient | None = None,
        source_root: Path | None = None,
        key_deleters: Mapping[VpnKeyType, KeyDeleter] | None = None,
        tcp_probe: Callable[[str, int, str], Awaitable[bool]] | None = None,
        udp_probe: Callable[[str, int], Awaitable[bool | None]] | None = None,
        resolve: Callable[[str], Awaitable[list[str]]] = resolve_ipv4,
        now: Callable[[], float] = time.time,
    ) -> None:
        self.relays = relays
        self.users = users
        self.audit = audit
        self.clock = clock
        self.catalog = catalog
        self.settings = settings
        self.keys = keys
        self.client = client
        self.source_root = source_root
        # Protocol -> its normal per-key delete path; wired by bot.app. A key whose
        # protocol has no entry cannot be removed here and stops the delete.
        self._key_deleters: dict[VpnKeyType, KeyDeleter] = dict(key_deleters or {})
        self._tcp_probe = tcp_probe
        self._udp_probe = udp_probe
        self._resolve = resolve
        self._now = now
        # THE lock. Taken before any per-protocol lock (the delete path calls into
        # the key services) and by nothing those services call, so no cycle.
        self._lock = asyncio.Lock()
        # Relays an agent call is running on right now (taken/released under _lock).
        self._busy: set[int] = set()
        # The jump line as the bot last wrote it: external relay's id -> (jump key, opens).
        self._jump_written: dict[int, tuple[str, tuple[tuple[str, int], ...]]] = {}
        # Whether an external relay looks dead now (the health loop's latch, by its id): it is
        # the last one a call goes through. Set by the bot's wiring.
        self.looks_dead: Callable[[int], bool] = lambda relay_id: False
        # Refuses a forward that would break the scheme of docs/failover.md
        # (services/relay_failover.py). Set by the bot's wiring.
        self.forward_guard: Callable[[Relay, str], Awaitable[None]] | None = None
        # Addresses opened on the external relays for a pairing step that is running.
        self._jump_pairing: set[tuple[str, int]] = set()
        # Pairing id -> the relay's host key step 1 learned, until «Совпадает» / «Нет».
        self._probes: dict[int, HostKeyProbe] = {}
        self._jump_lock = asyncio.Lock()
        # {relay behind the hub: the external relay to begin with}, when it is none of the first
        # JUMP_TRIES: the one the last call went through, or the next one to try. Lost with a
        # restart, found again within a few calls. Only of relays there are (refresh_catalog).
        self._hops: dict[int, int] = {}
        # Called with (relay, status payload) after a status answer is kept (the SSH
        # port monitor, services/ssh_port.py). Set by the bot's wiring.
        self.status_listeners: list[Callable[[Relay, Mapping[str, Any]], Awaitable[None]]] = []
        # While a relay's agent is forgotten nobody brings its watch over the main server in line
        # (services/main_watch.py ``leaving``).
        self.leaving: Callable[[int], contextlib.AbstractAsyncContextManager[None]] = lambda _relay_id: contextlib.nullcontext()
        # Called after the snapshot is replaced: what others derive from the relays (the
        # subscription's backup host, services/relay_failover.py). Set by the bot's wiring.
        self.catalog_listeners: list[Callable[[], Awaitable[None]]] = []

    def attach_key_deleters(self, key_deleters: Mapping[VpnKeyType, KeyDeleter]) -> None:
        self._key_deleters = dict(key_deleters)

    @property
    def snapshot(self) -> RelaySnapshot:
        return self.catalog.snapshot

    @property
    def working(self) -> bool:
        """An agent of some relay is being told to change something right now."""
        return bool(self._busy)

    @property
    def agents_available(self) -> bool:
        """The bot can install and manage relays (its SSH client and key store are wired)."""
        return self.client is not None and self.keys is not None and self.settings is not None

    async def load_snapshot(self) -> RelaySnapshot:
        """The table and the main server's policy as they are stored now."""
        return RelaySnapshot.of(
            await self.relays.list_all(), direct_host=await self.relays.direct_host(), main=await self.relays.main_policy(),
            failover=await self.relays.failover())

    async def reload(self) -> None:
        """:meth:`refresh_catalog` after a write made elsewhere (a template copied)."""
        async with self._lock:
            await self.refresh_catalog()

    async def refresh_catalog(self) -> RelaySnapshot:
        """Re-read the table into the bot's snapshot (after every write, and at startup)."""
        snapshot = await self.load_snapshot()
        self.catalog.replace(snapshot)
        for gone in self._hops.keys() - {relay.id for relay in snapshot.relays}:
            del self._hops[gone]
        for listener in self.catalog_listeners:
            try:
                await listener()
            except Exception as exc:  # the change of the relay is written; a listener never undoes it
                logger.warning("A listener of the relay catalog failed: %s: %s", type(exc).__name__, exc)
        return snapshot

    # ── reads ─────────────────────────────────────────────────────────────────

    async def list_overview(self, actor_user_id: int) -> list[RelayOverview]:
        await self.users.require_superadmin(actor_user_id)
        relays = await self.relays.list_all()
        counts = await self.relays.active_key_counts()
        return [RelayOverview(relay=relay, active_keys=counts.get(relay.name, 0)) for relay in relays]

    async def get(self, actor_user_id: int, relay_id: int) -> Relay:
        await self.users.require_superadmin(actor_user_id)
        return await self._require(relay_id)

    async def managed(self, actor_user_id: int) -> list[Relay]:
        """The relays the bot manages through an agent that is still installed."""
        await self.users.require_superadmin(actor_user_id)
        return [r for r in await self.relays.list_all() if r.agent is not None and not agent_uninstalled(r.agent)]

    async def usage(self, actor_user_id: int, relay_id: int) -> tuple[Relay, RelayUsage]:
        await self.users.require_superadmin(actor_user_id)
        relay = await self._require(relay_id)
        return relay, await self.relays.usage(relay.name)

    async def check_new_name(self, actor_user_id: int, value: str) -> str:
        """Validate a name for a NEW relay: format, not taken, not carried by any key,
        not waiting for a pairing."""
        await self.users.require_superadmin(actor_user_id)
        name = parse_relay_name(value)
        await self._ensure_name_free(name)
        if await self.relays.pending_name_taken(name):
            raise InvalidOperation(
                f"имя {name!r} уже ждёт подключения", key="relay_pair_name_pending", params={"value": name}
            )
        return name

    async def suggest_name(self, actor_user_id: int) -> str | None:
        """The first free ``relayN``."""
        for n in range(1, 50):
            try:
                return await self.check_new_name(actor_user_id, f"relay{n}")
            except InvalidOperation:
                continue
        return None

    async def label_free(self, actor_user_id: int, label: str, *, exclude_relay_id: int | None = None) -> bool:
        await self.users.require_superadmin(actor_user_id)
        existing = await self.relays.get_by_label(label)
        return existing is None or existing.id == exclude_relay_id

    async def check_label(self, actor_user_id: int, value: str, *, exclude_relay_id: int | None = None) -> str:
        """Validate a relay marker: format and not used by another relay."""
        label = parse_relay_label(value)
        if not await self.label_free(actor_user_id, label, exclude_relay_id=exclude_relay_id):
            raise InvalidOperation(
                f"label {label!r} уже занят", key="err_relay_label_taken", params={"value": label}
            )
        return label

    async def pending(self, actor_user_id: int) -> list[RelayPairing]:
        """Pairing codes still waiting to be completed (expired ones are closed first)."""
        await self.users.require_superadmin(actor_user_id)
        await self._expire()
        return await self.relays.list_pending()

    def default_target(self) -> str | None:
        """The main server's DNS name: the host of direct links, else Hysteria2's."""
        settings = self.settings
        if settings is None:
            return None
        for value in (settings.xray_public_host, settings.hysteria2_host, settings.hysteria2_sni):
            host = (value or "").strip().lower()
            if valid_dns_name(host):
                return host
        return None

    def default_ports(self) -> tuple[tuple[int, ...], tuple[int, ...]]:
        """1:1 with this server: XRAY_PUBLIC_PORT/tcp and HYSTERIA2_PORT/udp (443 both by default)."""
        settings = self._require_settings()
        return (settings.xray_public_port,), (settings.hysteria2_port,)

    @property
    def health_interval(self) -> int:
        return self.settings.relay_health_interval if self.settings is not None else 0

    # ── create (the pairing completion is its only caller in the bot) ─────────

    async def create(
        self,
        actor_user_id: int,
        *,
        name: str,
        host: str,
        source_ips: str,
        label: str = validators.DEFAULT_RELAY_LABEL,
        note: str | None = None,
        enabled: bool = True,
        in_subscriptions: bool = False,
    ) -> Relay:
        """Insert a relay WITHOUT an agent.

        Not offered in the panel — a new relay is added through a pairing code, so
        it always comes with its agent. Kept as the primitive the tests seed rows
        with; tests/test_relay_unified.py checks no bot handler calls it.

        Like a paired relay it starts OUT of subscriptions: it joins them on its page of
        «🖥 Серверы».
        """
        await self.users.require_superadmin(actor_user_id)
        clean_name = parse_relay_name(name)
        clean_host = parse_relay_host(host)
        clean_sources = parse_relay_source_ips(source_ips)
        clean_label = parse_relay_label(label)
        clean_note = parse_relay_note(note)
        async with self._lock:
            await self._ensure_name_free(clean_name)
            if await self.relays.get_by_label(clean_label) is not None:
                raise InvalidOperation(
                    f"label {clean_label!r} уже занят", key="err_relay_label_taken", params={"value": clean_label}
                )
            try:
                relay = await self.relays.create(
                    name=clean_name,
                    label=clean_label,
                    host=clean_host,
                    source_ips=clean_sources,
                    enabled=enabled,
                    in_subscriptions=in_subscriptions,
                    note=clean_note,
                    created_by=actor_user_id,
                    now=self.clock.now(),
                )
            except sqlite3.IntegrityError as exc:
                # The UNIQUE constraints caught a race the checks above lost.
                raise InvalidOperation(
                    "relay с таким name или label уже есть", key="err_relay_name_taken", params={"value": clean_name}
                ) from exc
            await self._audit(actor_user_id, "relay_created", relay.id, _audit_view(relay))
            await self.refresh_catalog()
            return relay

    # ── update ────────────────────────────────────────────────────────────────

    async def update(
        self,
        actor_user_id: int,
        relay_id: int,
        *,
        host: str | None = None,
        source_ips: str | None = None,
        label: str | None = None,
        note: object = _UNSET,
        enabled: bool | None = None,
    ) -> RelayUpdateResult:
        """Change any editable field; ``name`` is not one of them.

        Takes effect on the very next rendered link: the bot's snapshot is replaced
        before this returns, the subscription endpoint reads the table per request.
        *note* is left alone unless passed (``None`` clears it). Switching the relay off is
        never refused — that is an emergency action; the renderer fails open instead. What
        is handed out through it is services/servers.py's.
        """
        await self.users.require_superadmin(actor_user_id)
        changes: dict[str, object] = {}
        if host is not None:
            changes["host"] = parse_relay_host(host)
        if source_ips is not None:
            changes["source_ips"] = parse_relay_source_ips(source_ips)
        if label is not None:
            changes["label"] = parse_relay_label(label)
        if note is not _UNSET:
            changes["note"] = parse_relay_note(note if isinstance(note, str) or note is None else str(note))
        if enabled is not None:
            changes["enabled"] = bool(enabled)
        async with self._lock:
            before = await self._require(relay_id)
            changes = {field: value for field, value in changes.items() if getattr(before, field) != value}
            if "label" in changes:
                taken = await self.relays.get_by_label(str(changes["label"]))
                if taken is not None and taken.id != relay_id:
                    raise InvalidOperation(
                        "label уже занят", key="err_relay_label_taken", params={"value": changes["label"]}
                    )
            if not changes:
                return RelayUpdateResult(before=before, relay=before, changed=())
            try:
                after = await self.relays.update(relay_id, changes, now=self.clock.now(), updated_by=actor_user_id)
            except sqlite3.IntegrityError as exc:
                raise InvalidOperation(
                    "label уже занят", key="err_relay_label_taken", params={"value": changes.get("label", "")}
                ) from exc
            if after is None:
                raise NotFound("Relay не найден", key="err_relay_not_found")
            before_view, after_view = _audit_view(before), _audit_view(after)
            await self._audit(
                actor_user_id,
                "relay_updated",
                relay_id,
                {
                    "name": after.name,
                    "changes": {
                        field: {"before": before_view[field], "after": after_view[field]} for field in sorted(changes)
                    },
                },
            )
            await self.refresh_catalog()
            reimport: int | None = None
            if "host" in changes:
                reimport = (await self.relays.usage(after.name)).single_active_keys
            suggest = None
            if "host" in changes and host_is_ipv4(after.host) and not _covers(after.source_ips, after.host):
                suggest = after.host
            return RelayUpdateResult(
                before=before,
                relay=after,
                changed=tuple(sorted(changes)),
                single_keys_to_reimport=reimport,
                suggest_source_ip=suggest,
            )

    # ── what is handed out through a server (docs/servers.md) ─────────────────

    async def change_policy(
        self, server_id: int,
        change: Callable[[RelaySnapshot, str | None, ServerPolicy], Awaitable[ServerPolicy]],
    ) -> tuple[ServerPolicy, ServerPolicy]:
        """Read a server's policy (:data:`repositories.relays.MAIN_SERVER_ID` or a relay's id),
        let *change* answer the new one — or refuse it — and write it: before and after.

        Under the lock of every other write of the relays, so *change* sees what is stored
        now and the catalog is replaced once. The rights and the audit are the caller's
        (services/servers.py, the only one that asks)."""
        async with self._lock:
            server = None if server_id == MAIN_SERVER_ID else (await self._require(server_id)).name
            snapshot = await self.load_snapshot()
            before = snapshot.policy(server)
            after = await change(snapshot, server, before)
            if after != before:
                await self.relays.set_policy(server_id, after)
                await self.refresh_catalog()
            return before, after

    async def add_source_ip(self, actor_user_id: int, relay_id: int, address: str) -> RelayUpdateResult:
        """Append one address to the relay's source IPs (the post-host-change offer)."""
        await self.users.require_superadmin(actor_user_id)
        relay = await self._require(relay_id)
        extra = parse_relay_source_ips(address)
        merged = validators.format_ipv4_networks((*relay.source_ips, *extra))
        return await self.update(actor_user_id, relay_id, source_ips=merged)

    # ── delete ────────────────────────────────────────────────────────────────

    async def delete(
        self, actor_user_id: int, relay_id: int, *, with_keys: bool, relay_side: bool = True, on_stage: OnStage = nobody,
    ) -> RelayDeletionReport:
        """Delete a relay; with *with_keys*, first every key through it. *on_stage*:
        ``uninstall``, ``keys`` (counted), ``record``.

        A relay with an agent: ``uninstall`` runs on the relay FIRST, so no DNAT to
        this server is left behind; a refusal or an unreachable relay raises and
        nothing is deleted. ``relay_side=False`` (the relay is gone) deletes only
        the record — the relay keeps forwarding until it is cleaned up by hand.
        After an ``uninstall`` the relay is marked, so an interrupted delete
        resumes without a second one.

        Without *with_keys* the relay goes only if no key (outside status
        'deleted') names it — otherwise nothing changes and the report says how
        many keys are in the way. With it, each key is removed through its
        protocol's normal delete path, oldest first; the first failure stops
        everything (the relay stays) and is reported, and a repeated call carries
        on with the keys that are left.
        """
        await self.users.require_superadmin(actor_user_id)
        relay = await self._require(relay_id)
        await self._refuse_carrier(relay)
        uninstalled = relay.agent is not None and agent_uninstalled(relay.agent)
        if relay.agent is not None and relay_side and not uninstalled:
            if not with_keys:
                usage = await self.relays.usage(relay.name)
                if usage.keys:
                    return RelayDeletionReport(relay=relay, deleted=False, remaining_keys=usage.keys)
            on_stage("uninstall")
            await self._uninstall(actor_user_id, relay)
            uninstalled = True
        async with self._lock:
            relay = await self._require(relay_id)
            self._ensure_idle(relay)
            await self._refuse_carrier(relay)
            deleted_ids: list[int] = []
            if with_keys:
                refs = await self.relays.list_keys(relay.name)
                for number, ref in enumerate(refs):
                    on_stage("keys", number, len(refs))
                    deleter = self._key_deleters.get(ref.key_type)
                    try:
                        if deleter is None:
                            raise InvalidOperation(
                                f"Ключ {ref.key_type.value} нельзя удалить вместе с relay",
                                key="err_relay_key_type_undeletable",
                            )
                        await deleter(actor_user_id, ref.id)
                    except NotFound:
                        # Already gone (deleted concurrently): nothing left to do.
                        continue
                    except Exception as exc:
                        logger.warning(
                            "Relay %s: удаление ключа key_id=%s не удалось — relay не удалён",
                            relay.name,
                            ref.id,
                            exc_info=True,
                        )
                        remaining = (await self.relays.usage(relay.name)).keys
                        await self._audit(
                            actor_user_id,
                            "relay_delete_incomplete",
                            relay_id,
                            {
                                "name": relay.name,
                                "deleted_key_ids": deleted_ids,
                                "failed_key_id": ref.id,
                                "error_type": type(exc).__name__,
                                "remaining_keys": remaining,
                            },
                        )
                        return RelayDeletionReport(
                            relay=relay,
                            deleted=False,
                            deleted_key_ids=tuple(deleted_ids),
                            failed_key_id=ref.id,
                            failure=exc,
                            remaining_keys=remaining,
                            uninstalled=uninstalled,
                        )
                    deleted_ids.append(ref.id)
            on_stage("record")
            if not await self.relays.delete_if_unused(relay_id, now=self.clock.now()):
                remaining = (await self.relays.usage(relay.name)).keys
                if deleted_ids:
                    await self._audit(
                        actor_user_id,
                        "relay_delete_incomplete",
                        relay_id,
                        {"name": relay.name, "deleted_key_ids": deleted_ids, "remaining_keys": remaining},
                    )
                return RelayDeletionReport(
                    relay=relay,
                    deleted=False,
                    deleted_key_ids=tuple(deleted_ids),
                    remaining_keys=remaining,
                    uninstalled=uninstalled,
                )
            await self._audit(
                actor_user_id,
                "relay_deleted",
                relay_id,
                {**_audit_view(relay), "deleted_key_ids": deleted_ids, "uninstalled": uninstalled},
            )
            await self.refresh_catalog()
            done = RelayDeletionReport(
                relay=relay, deleted=True, deleted_key_ids=tuple(deleted_ids), uninstalled=uninstalled,
                watch_left=not uninstalled and watches_main(relay),
            )
        await self.sync_jumps_quietly()
        return done

    # ── pairing codes ─────────────────────────────────────────────────────────

    async def issue_new(self, actor_user_id: int, *, name: str, host: str, target_host: str) -> IssuedPairing:
        """A code for a NEW relay: its name, the public host its links point at, the
        main server's DNS name it forwards to."""
        return self._render(await self._new_pairing(actor_user_id, name=name, host=host, target_host=target_host, ttl=PAIRING_TTL_SECONDS))

    async def _new_pairing(self, actor_user_id: int, *, name: str, host: str, target_host: str, ttl: int) -> RelayPairing:
        await self.users.require_superadmin(actor_user_id)
        target = self._parse_target(target_host)
        clean_host = parse_relay_host(host)
        tcp, udp = self.default_ports()
        keys = self._require_keys()
        async with self._lock:
            await self._expire()
            clean_name = await self.check_new_name(actor_user_id, name)
            keys.ensure()
            pairing = await self.relays.create_pairing(
                kind="new",
                name=clean_name,
                token=new_token(),
                target_host=target,
                tcp_ports=tcp,
                udp_ports=udp,
                expires_at=int(self._now()) + ttl,
                created_by=actor_user_id,
                now=self.clock.now(),
                relay_host=clean_host,
            )
        await self._audit(
            actor_user_id,
            "relay_pairing_issued",
            None,
            {"pairing_id": pairing.id, "kind": "new", "name": clean_name, "host": clean_host,
             "target_host": target, "tcp": list(tcp), "udp": list(udp)},
        )
        return pairing

    async def issue_attach(self, actor_user_id: int, relay_id: int, *, target_host: str) -> IssuedPairing:
        """A code that connects an agent to the EXISTING relay — no name asked, the
        relay and its keys do not change. A code already waiting is shown again."""
        await self.users.require_superadmin(actor_user_id)
        target = self._parse_target(target_host)
        tcp, udp = self.default_ports()
        keys = self._require_keys()
        async with self._lock:
            await self._expire()
            relay = await self._require(relay_id)
            if relay.agent is not None:
                raise InvalidOperation("у relay уже есть агент", key="relay_agent_already", params={"name": relay.name})
            existing = await self.relays.pending_attach(relay_id)
            if existing is not None:
                return self._render(existing)
            keys.ensure()
            pairing = await self.relays.create_pairing(
                kind="attach",
                name=relay.name,
                token=new_token(),
                target_host=target,
                tcp_ports=tcp,
                udp_ports=udp,
                expires_at=int(self._now()) + PAIRING_TTL_SECONDS,
                created_by=actor_user_id,
                now=self.clock.now(),
                relay_id=relay.id,
            )
        await self._audit(
            actor_user_id,
            "relay_pairing_issued",
            relay.id,
            {"pairing_id": pairing.id, "kind": "attach", "name": relay.name, "target_host": target,
             "tcp": list(tcp), "udp": list(udp)},
        )
        return self._render(pairing)

    async def show(self, actor_user_id: int, pairing_id: int) -> IssuedPairing:
        await self.users.require_superadmin(actor_user_id)
        return self._render(await self._pending(pairing_id))

    async def cancel(self, actor_user_id: int, pairing_id: int) -> None:
        """Cancel a pending pairing. Under the lock: a cancel never lands in the middle
        of a completion (it waits for it, then finds nothing pending)."""
        await self.users.require_superadmin(actor_user_id)
        async with self._lock:
            self._probes.pop(pairing_id, None)
            pairing = await self.relays.get_pairing(pairing_id)
            cancelled = await self.relays.finish_pairing(pairing_id, "cancelled", now=self.clock.now())
        if cancelled:
            relay_id = pairing.relay_id if pairing is not None else None
            await self._audit(actor_user_id, "relay_pairing_cancelled", relay_id, {"pairing_id": pairing_id})

    async def checks(self, host: str) -> CheckResult:
        """Traffic through the relay at *host* reaches this server: TCP (TLS with
        XRAY_SNI) and, when Hysteria2 is on, UDP (QUIC version negotiation)."""
        settings = self._require_settings()
        tcp: bool | None = None
        if settings.xray_sni:
            probe = self._tcp_probe or tls_probe
            tcp = bool(await probe(host, settings.xray_public_port, settings.xray_sni))
        udp: bool | None = None
        if settings.hysteria2_enabled:
            uprobe = self._udp_probe or udp_relay_probe
            udp = await uprobe(host, settings.hysteria2_port)
        return CheckResult(tcp=tcp, udp=udp)

    async def _pairing_target(self, actor_user_id: int, pairing: RelayPairing, ssh_host: str) -> Relay | None:
        """The relay an attach writes its agent onto (it must be THIS server), or None
        for a new relay (its name must still be free)."""
        if pairing.kind != "attach":
            await self._ensure_name_free(pairing.name)
            return None
        target = await self._attach_target(pairing)
        if not await self._same_server(target, ssh_host):
            await self._audit(
                actor_user_id, "relay_attach_refused", target.id,
                {"pairing_id": pairing.id, "name": target.name, "host": target.host, "ssh_host": ssh_host},
            )
            raise InvalidOperation(
                "это другой сервер",
                key="relay_attach_other_server",
                params={"value": ssh_host, "name": target.name, "host": target.host},
            )
        return target

    @contextlib.asynccontextmanager
    async def _pairing_route(
        self, ssh_host: str, ssh_port: int, target: Relay | None, through: int | None = None,
    ) -> AsyncIterator[JumpHost | None]:
        """Behind the hub (the DNS names are at a spare and the relay is not known to stand
        abroad, or an attach to a relay «через hub»): the jump line opens this address too,
        for as long as the step runs — kept in the set every sync builds, so a health poll
        syncing the line meanwhile does not close it under the call. Yields the external
        relay to go through (None: directly). *through*: what the access check found."""
        opened: tuple[str, int] | None = None
        if through or (through is None and ((target is not None and target.via_hub) or (
                await self.relays.fallback_mode_on() and not (target is not None and target.external)))):
            opened = (ssh_host.lower(), ssh_port)
            self._jump_pairing.add(opened)
        try:
            if opened is None:
                yield None
            else:
                hosts = await self._jump_hosts(target)
                yield await self._jump_to(next((r for r in hosts if r.id == through), hosts[0]))
        finally:
            if opened is not None:
                # Paired: the relay itself is behind the hub now (the same set, nothing
                # to write). Not paired: the address is closed again.
                self._jump_pairing.discard(opened)
                await self.sync_jumps_quietly()

    async def probe_host_key(
        self, actor_user_id: int, pairing_id: int, address: str, *, through: int | None = None,
    ) -> HostKeyProbe:
        """Step 1 of completing a pairing: the operator sent the relay's SSH address.
        ONE trust-on-first-use ssh learns the relay's host key — its request is a
        ``status`` the unpaired agent refuses, so the pairing token does NOT go to a host
        nobody has vouched for yet. Nothing is pinned or written: the key waits here for
        the operator to compare its fingerprint with the one scripts/install.sh printed
        on the relay (:meth:`complete` on «Совпадает», :meth:`reject_host_key` on «Нет»).
        *through*: :attr:`HostKeyProbe.via`, kept for the second step."""
        await self.users.require_superadmin(actor_user_id)
        client = self._require_client()
        ssh_host, ssh_port = parse_address(address)
        async with self._lock:
            pairing = await self._pending(pairing_id)
            target = await self._pairing_target(actor_user_id, pairing, ssh_host)
            async with self._pairing_route(ssh_host, ssh_port, target, through) as via:
                reply = await _agent_call(
                    client, ssh_host, ssh_port, HOST_KEY_PROBE_REQUEST,
                    alias=f"vpn-relay-pairing-{pairing.id}", host_key=None, via=via,
                )
            if reply.learned_host_key is None:
                raise RelaySshError("ключ хоста relay не получен", key="relay_ssh_bad_host_key")
            probe = HostKeyProbe(
                pairing_id=pairing.id, ssh_host=ssh_host, ssh_port=ssh_port, host_key=reply.learned_host_key,
                fingerprint=host_key_fingerprint(reply.learned_host_key),
                agent_version=str(reply.payload.get("agent", ""))[:16],
                via=through,
            )
            self._probes[pairing.id] = probe
        await self._audit(
            actor_user_id, "relay_pairing_host_key_seen", target.id if target else None,
            {"pairing_id": pairing.id, "ssh": f"{ssh_host}:{ssh_port}", "fingerprint": probe.fingerprint},
        )
        return probe

    async def reject_host_key(self, actor_user_id: int, pairing_id: int) -> HostKeyProbe | None:
        """«Нет»: the fingerprint is not the relay's. The key is dropped (it was never
        pinned) and the pairing is CANCELLED — its code may have reached someone else;
        a new code and a new run of the installer pair the relay."""
        await self.users.require_superadmin(actor_user_id)
        async with self._lock:
            probe = self._probes.pop(pairing_id, None)
            pairing = await self.relays.get_pairing(pairing_id)
            cancelled = await self.relays.finish_pairing(pairing_id, "cancelled", now=self.clock.now())
        if cancelled or probe is not None:
            relay_id = pairing.relay_id if pairing is not None else None
            await self._audit(
                actor_user_id, "relay_pairing_host_key_rejected", relay_id,
                {"pairing_id": pairing_id, "fingerprint": probe.fingerprint if probe else None,
                 "ssh": f"{probe.ssh_host}:{probe.ssh_port}" if probe else None, "cancelled": bool(cancelled)},
            )
        return probe

    def host_key_probe(self, pairing_id: int) -> HostKeyProbe | None:
        """The key step 1 learned for this pairing and the operator has not answered yet."""
        return self._probes.get(pairing_id)

    async def complete(self, actor_user_id: int, pairing_id: int, *, confirmed: str, on_stage: OnStage = nobody) -> PairingOutcome:
        """Step 2, «Совпадает»: *confirmed* is the :attr:`HostKeyProbe.tag` of the
        fingerprint the operator saw. The hello runs PINNED to that key (a host that
        shows another key now is refused), then the outside checks, then a new relay
        with its agent — or the agent written onto the existing relay — with the key.
        Without a probe of this pairing, or for another fingerprint, nothing is done.
        *on_stage*: ``hello``, ``checks``, ``setup``."""
        await self.users.require_superadmin(actor_user_id)
        client = self._require_client()
        async with self._lock:
            pairing = await self._pending(pairing_id)
            probe = self._probes.get(pairing.id)
            if probe is None or not hmac.compare_digest(probe.tag, confirmed):
                raise InvalidOperation("отпечаток ключа relay не подтверждён", key="relay_host_key_unconfirmed")
            # One confirmation, one attempt: a retry probes (and asks) again.
            del self._probes[pairing.id]
            target = await self._pairing_target(actor_user_id, pairing, probe.ssh_host)
            async with self._pairing_route(probe.ssh_host, probe.ssh_port, target, probe.via) as via:
                paired = await self._pair(client, actor_user_id, pairing, probe, target, via, on_stage)
        return await self._paired(actor_user_id, pairing, probe, target, via, paired)

    async def _pair(
        self, client: RelayAgentClient, actor_user_id: int, pairing: RelayPairing, probe: HostKeyProbe, target: Relay | None,
        via: JumpHost | None, on_stage: OnStage, *, partial: bool = False,
    ) -> tuple[AgentReply, CheckResult, Relay, tuple[str, ...], tuple[str, ...] | None]:
        """Under the lock: the hello, the checks, the rows. *partial*: one of TCP and UDP is enough."""
        ssh_host, ssh_port, host_key = probe.ssh_host, probe.ssh_port, probe.host_key
        alias = f"vpn-relay-pairing-{pairing.id}"
        request, stdin = hello_request(pairing.token, probe.agent_version)
        on_stage("hello")
        reply = await _agent_call(
            client,
            ssh_host,
            ssh_port,
            request,
            alias=alias,
            host_key=host_key,
            sensitive=(pairing.token,),
            via=via,
            stdin=stdin,
        )
        if not reply.ok:
            raise RelayAgentError(
                f"relay отказал: {reply.error}", key="relay_agent_refused", params={"error": reply.error[:300]}
            )
        self._expect_pairing(reply.payload, pairing)
        on_stage("checks")
        if via is None:
            checks = await self.checks(target.host if target is not None else ssh_host)
        else:
            checks = await self._checks_through(ssh_host, ssh_port, alias, host_key, via)
        if not (checks.passed or (partial and (checks.tcp or checks.udp))):
            await self._audit(
                actor_user_id, "relay_pairing_check_failed", target.id if target else None,
                {"pairing_id": pairing.id, "host": ssh_host, "checks": checks.describe()},
            )
            raise PairingCheckFailed(checks)
        on_stage("setup")
        found = await self._source_ips(ssh_host, reply.payload)
        now = self.clock.now()
        agent = RelayAgent(
            ssh_host=ssh_host,
            ssh_port=ssh_port,
            host_key=host_key,
            target_host=pairing.target_host,
            tcp_ports=pairing.tcp_ports,
            udp_ports=pairing.udp_ports,
            agent_version=str(reply.payload.get("agent", "")),
            paired_at=now,
            last_status=_slim(reply.payload),
            last_status_at=now,
        )
        if target is None:
            relay, added, mismatch = await self._complete_new(actor_user_id, pairing, agent, found, now)
        else:
            relay, added = await self._complete_attach(actor_user_id, pairing, target, agent, found, now)
            mismatch = None
        relay = await self._keep_way(actor_user_id, relay, probe.via)
        await self.refresh_catalog()
        return reply, checks, relay, added, mismatch

    async def _keep_way(self, actor_user_id: int, relay: Relay, through: int | None) -> Relay:
        """Main does not reach its SSH (*through*: the relay that does): every later call
        goes the way the pairing went."""
        if through and not relay.via_hub:
            await self.relays.set_via_hub(relay.id, True, now=self.clock.now(), updated_by=actor_user_id)
            relay = await self._require(relay.id)
        if through:
            self._hops[relay.id] = through
        return relay

    async def _paired(
        self, actor_user_id: int, pairing: RelayPairing, probe: HostKeyProbe, target: Relay | None, via: JumpHost | None,
        paired: tuple[AgentReply, CheckResult, Relay, tuple[str, ...], tuple[str, ...] | None], keys: Sequence[str] | None = None,
    ) -> PairingOutcome:
        """After it: the audit, the operators' keys, the reboot slot, the listeners."""
        reply, checks, relay, added, mismatch = paired
        ssh_host, ssh_port = probe.ssh_host, probe.ssh_port
        fingerprint = {"fingerprint": probe.fingerprint}
        if target is None:
            await self._audit(
                actor_user_id,
                "relay_paired",
                relay.id,
                {**_audit_view(relay), "checks": checks.describe(), "pairing_id": pairing.id, **fingerprint,
                 **({"via_hub": True} if via is not None else {})},
            )
        else:
            await self._audit(
                actor_user_id,
                "relay_agent_attached",
                relay.id,
                {"name": relay.name, "ssh": f"{ssh_host}:{ssh_port}", "target_host": pairing.target_host,
                 "added_source_ips": list(added), "checks": checks.describe(), "pairing_id": pairing.id,
                 **fingerprint, **({"via_hub": True} if via is not None else {})},
            )
        # The operators' kept keys go onto the new relay first (agent 10+): its first
        # deploy turns key-only on only with one (docs/relay.md «Adding your SSH key»).
        first_status: Mapping[str, Any] = reply.payload
        pushed = await self._push_operator_keys(actor_user_id, relay, keys)
        if pushed is not None:
            first_status = {**first_status, "personal_keys": pushed}
        # Its slot of the scheduled reboot (agent 11+): the bot's order, the spare last.
        reboot = await self._push_reboot_slots(actor_user_id, relay)
        if reboot is not None:
            first_status = {**first_status, "reboot": reboot}
        if first_status is not reply.payload:
            await self._record_answer(relay, replace(reply, payload=dict(first_status)))
        # The pairing's hello is the relay's first status: the listeners hear it too
        # (a relay the installer left on SSH 22 without the input filter is told now).
        await self._tell_listeners(relay, first_status)
        return PairingOutcome(
            relay=relay,
            attached=target is not None,
            checks=checks,
            health_interval=self.health_interval,
            added_source_ips=added,
            host_mismatch=mismatch,
        )

    async def _complete_new(
        self, actor_user_id: int, pairing: RelayPairing, agent: RelayAgent, found: list[str], now: str
    ) -> tuple[Relay, tuple[str, ...], tuple[str, ...] | None]:
        # A pre-v44 code has no public host: the SSH address, as it used to be.
        public_host = pairing.relay_host or agent.ssh_host
        sources = tuple(ipaddress.IPv4Network(f"{a}/32") for a in _sort_ips(found))
        try:
            relay = await self.relays.complete_new(
                pairing.id,
                name=pairing.name,
                label=await self._free_label(pairing.name),
                host=public_host,
                source_ips=sources,
                note="paired by the bot (vpn-relay-agent)",
                agent=agent,
                created_by=actor_user_id,
                now=now,
            )
        except sqlite3.IntegrityError as exc:
            raise InvalidOperation(
                "relay с таким name или label уже есть", key="err_relay_name_taken", params={"value": pairing.name}
            ) from exc
        if relay is None:
            # Expired or cancelled meanwhile: nothing was written.
            raise NotFound("pairing не найден или закрыт", key="relay_pair_not_pending")
        return relay, tuple(_sort_ips(found)), await self.host_mismatch(relay)

    async def host_mismatch(self, relay: Relay) -> tuple[str, ...] | None:
        """What a new relay's public host resolves to instead of the relay; None: it is the relay's."""
        if relay.agent is not None and relay.host == relay.agent.ssh_host:
            return None
        resolved = await self._resolve(relay.host)
        return None if any(_covers(relay.source_ips, ip) for ip in resolved) else tuple(resolved)

    async def _complete_attach(
        self,
        actor_user_id: int,
        pairing: RelayPairing,
        target: Relay,
        agent: RelayAgent,
        found: list[str],
        now: str,
    ) -> tuple[Relay, tuple[str, ...]]:
        merged, added = merge_source_ips(target.source_ips, found)
        relay = await self.relays.complete_attach(
            pairing.id,
            target.id,
            agent=agent,
            source_ips=merged if added else None,
            updated_by=actor_user_id,
            now=now,
        )
        if relay is None:
            # Nothing was written; say why.
            current = await self.relays.get_by_id(target.id)
            if current is None:
                raise NotFound("Relay не найден", key="err_relay_not_found")
            if current.agent is not None:
                raise InvalidOperation("у relay уже есть агент", key="relay_agent_already", params={"name": current.name})
            raise NotFound("pairing не найден или закрыт", key="relay_pair_not_pending")
        return relay, added

    # ── a relay the bot installs itself (services/relay_setup.py) ─────────────

    async def issue_setup(self, actor_user_id: int, *, name: str, host: str, target_host: str) -> RelayPairing:
        """The pairing of such a relay: nobody carries its code, so it waits for as long as the
        installation may be resumed. :meth:`setup_code` renders it for one start of the installer."""
        return await self._new_pairing(actor_user_id, name=name, host=host, target_host=target_host, ttl=SETUP_TTL_SECONDS)

    async def setup_code(self, pairing_id: int) -> str:
        """The code with an expiry of its own: the installer takes none that is far off."""
        pairing = await self._pending(pairing_id)
        fresh = min(pairing.expires_at, int(self._now()) + PAIRING_TTL_SECONDS)
        return self._render(replace(pairing, expires_at=fresh)).code

    async def setup_relay(self, pairing_id: int) -> Relay | None:
        """The relay this pairing has become."""
        pairing = await self.relays.get_pairing(pairing_id)
        return await self.relays.get_by_id(pairing.relay_id) if pairing is not None and pairing.relay_id is not None else None

    def setup_request(self, target_host: str) -> dict[str, object]:
        """What scripts/vpn-relay-setup is told: the bot's key, what the relay forwards, which
        installer (this checkout's own commit)."""
        if self.source_root is None:
            raise ServiceError("relay-агенты не подключены", key="relay_agent_unavailable")
        keys, source = self._require_keys(), installer_source(self.source_root)
        keys.ensure()
        tcp, udp = self.default_ports()
        return {"blob": keys.public_key().split()[1], "target": self._parse_target(target_host), "tcp": list(tcp), "udp": list(udp),
                "commit": source.commit, "sha256": source.installer_sha256, "installer_url": source.raw_url, "repo_url": source.repo_url}

    def target(self, value: str) -> str:
        """The main server's DNS name a new relay forwards to, checked."""
        return self._parse_target(value)

    def bot_key(self) -> str:
        """The bot's public key for the hoster's «SSH key» field."""
        keys = self._require_keys()
        keys.ensure()
        return keys.public_key()

    def setup_route(self, ssh_host: str, ssh_port: int, through: int) -> contextlib.AbstractAsyncContextManager[JumpHost | None]:
        """The way to a server that is no relay yet: *through* the relay the access check named (0:
        directly). The jump line opens the address for as long as the context lasts."""
        return self._pairing_route(ssh_host, ssh_port, None, through)

    async def close_routes(self) -> None:
        """After the bot's restart: every jump line opens what it has to and nothing else, whatever
        the process before this one left there."""
        try:
            await self.sync_jumps(force=True)
        except ServiceError as exc:
            logger.warning("The jump lines were not written: %s", exc)

    async def complete_setup(self, actor_user_id: int, probe: HostKeyProbe, via: JumpHost | None, *, keys: Sequence[str],
                             on_stage: OnStage = nobody) -> PairingOutcome:
        """:meth:`complete` without the second question: the host key was confirmed before the
        installation and every session since was pinned to it. The relay is added when TCP or UDP
        passes: the outcome's checks say which one does not. *keys*: the lines of the personal keys
        the confirmed plan showed; no other one goes there."""
        await self.users.require_superadmin(actor_user_id)
        client = self._require_client()
        async with self._lock:
            pairing = await self._pending(probe.pairing_id)
            await self._ensure_name_free(pairing.name)
            paired = await self._pair(client, actor_user_id, pairing, probe, None, via, on_stage, partial=True)
        return await self._paired(actor_user_id, pairing, probe, None, via, paired, keys)

    async def finish_setup(self, actor_user_id: int, relay: Relay, keys: Sequence[str], *, through: int) -> None:
        """What :meth:`complete_setup` does after the relay's row, once more for a bot that stopped in between:
        the way to it (*through*, as in :meth:`setup_route`), the personal keys of the confirmed plan that are
        still kept, and the slot of the scheduled reboot. A key that is there already stays as it is."""
        await self.users.require_superadmin(actor_user_id)
        async with self._lock:
            relay = await self._keep_way(actor_user_id, relay, through)
            await self.refresh_catalog()
        kept = set(await self.relays.operator_ssh_keys())
        await self._push_operator_keys(actor_user_id, relay, [line for line in keys if line in kept])
        await self._push_reboot_slots(actor_user_id, relay)

    async def close_password_login(self, actor_user_id: int, relay_id: int) -> None:
        """``sshd-keyonly``: what the relay's first deploy would do — root's password is of no use
        over SSH from now on. The relay refuses it without a personal key and puts sshd back itself
        when anything of it fails."""
        await self.users.require_superadmin(actor_user_id)
        relay = await self._require_managed(relay_id)
        reply = await self._call(relay, "sshd-keyonly", timeout=90.0)
        await self._audit(actor_user_id, "relay_sshd_keyonly", relay.id,
                          {"name": relay.name, "ok": reply.ok, **({} if reply.ok else {"error": reply.error[:300]})})
        if not reply.ok and unknown_request(reply):
            raise RelayAgentError("агент relay устарел", key="relay_agent_outdated",
                                  params={"name": relay.name, "version": agent_release(relay.agent)})
        self._require_ok(reply, relay)

    # ── the agent ─────────────────────────────────────────────────────────────

    async def agent_status(self, actor_user_id: int, relay_id: int) -> AgentReply:
        """``status`` on the relay; the answer is kept on the relay's row."""
        await self.users.require_superadmin(actor_user_id)
        relay = await self._require_managed(relay_id)
        reply = self._require_ok(await self._call(relay, "status"))
        await self._record_status(relay, reply)
        return reply

    async def system_status(self, relay_id: int) -> AgentReply:
        """``status`` asked by the bot itself (no actor: the fallback mode's automatic
        switch, services/fallback_auto.py) — kept like any status answer."""
        relay = await self._require_managed(relay_id)
        reply = self._require_ok(await self._call(relay, "status"))
        await self._record_status(relay, reply)
        return reply

    async def poll_agent(self, relay: Relay) -> AgentCheck | None:
        """The health loop's question to a relay's agent (no actor: the bot itself).

        None for a relay without an agent, one already uninstalled, or while an
        agent call runs on it. Never raises a service error — a failure is the answer.
        """
        if relay.agent is None or agent_uninstalled(relay.agent) or relay.id in self._busy or self.client is None:
            return None
        try:
            reply = await self._reach_status(relay)
        except ServiceError as exc:
            return AgentCheck(ok=False, error_key=exc.key or "relay_ssh_failed", error_params=dict(exc.params))
        if not reply.ok:
            return AgentCheck(ok=False, error_key="relay_agent_refused", error_params={"error": reply.error[:300]})
        reply = await self._confirm_if_pending(None, relay, reply)
        await self._record_status(relay, reply)
        return agent_check_from_status(reply.payload)

    async def failover_now(self, relay: Relay) -> Mapping[str, Any] | None:
        """The relay's ``failover`` report, asked for between two health passes (no actor: the bot's
        alert about it, services/relay_failover_monitor.py). Kept for the screens and told to no
        :attr:`status_listeners`: they count whole statuses that come a health pass apart. {}: the
        relay does not choose its upstream (any more); None: an agent call runs on it. Raises when
        it does not answer."""
        if relay.agent is None or agent_uninstalled(relay.agent) or self.client is None:
            return {}
        if relay.id in self._busy:
            return None
        report = self._require_ok(await self._reach_status(relay)).payload.get("failover")
        if not isinstance(report, Mapping):
            return {}
        async with self._lock:
            current = await self.relays.get_by_id(relay.id)
            if (relay.id in self._busy or current is None or current.agent is None
                    or current.agent.host_key != relay.agent.host_key):
                return None  # as in _record_answer: asked before a call that changes it
            await self.relays.patch_agent_status(relay.id, "failover", dict(report))
        return report

    async def _reach_status(self, relay: Relay) -> AgentReply:
        """``status`` the usual way; an INTERNAL relay that does not answer directly is
        asked through an external one as well: what cuts main off from Russia cuts this very
        connection too, and then the relay's own report is worth the most
        (docs/failover.md)."""
        return await self._reach(relay, "status")

    async def _reach(self, relay: Relay, request: str, *, timeout: float = 120.0) -> AgentReply:
        """A read-only *request* the way :meth:`_reach_status` describes."""
        try:
            return await self._call(relay, request, timeout=timeout)
        except RelaySshError as direct:
            if not relay.internal or await self._behind(relay) or not await self._jump_hosts(relay):
                raise
            try:
                return await self._call(relay, request, timeout=timeout, through_hub=True)
            except ServiceError as exc:
                logger.info("Relay %s answers neither directly nor through an external relay (%s)", relay.name, exc)
                raise direct from None

    async def update_agent(self, actor_user_id: int, relay_id: int, *, started_at: int | None = None,
                           on_audited: Callable[[], Awaitable[None]] | None = None,
                           seen: Callable[[], Mapping[str, Any] | None] | None = None) -> AgentReply:
        """``update`` on the relay: deploy.sh of the newest release tag (minutes — its
        pytest gate runs on the relay). *started_at*: when the caller started it (unix
        seconds, the one it keeps to follow it — :class:`RelayDeployDetached`)."""
        return await self._deploy_command(actor_user_id, relay_id, "update", "relay_agent_update",
                                          started_at=started_at, on_audited=on_audited, seen=seen)

    async def rollback_agent(self, actor_user_id: int, relay_id: int, *, started_at: int | None = None,
                             on_audited: Callable[[], Awaitable[None]] | None = None,
                             seen: Callable[[], Mapping[str, Any] | None] | None = None) -> AgentReply:
        """``rollback`` on the relay: back to the PREVIOUS release (the newest release tag
        behind its checkout) with the same engine — deploy.sh with DEPLOY_ROLLBACK=1, its
        tests, its own rollback on a failure. An agent older than :data:`AGENT_ROLLBACK`
        does not know it: update the agent first."""
        relay = await self.get(actor_user_id, relay_id)
        if agent_older_than(relay.agent, AGENT_ROLLBACK):
            raise RelayAgentError("агент без rollback", key="relay_rollback_agent_old",
                                  params={"version": agent_release(relay.agent)})
        return await self._deploy_command(actor_user_id, relay_id, "rollback", "relay_agent_rollback",
                                          started_at=started_at, on_audited=on_audited, seen=seen)

    async def _deploy_command(
        self, actor_user_id: int, relay_id: int, command: str, action: str, *, started_at: int | None = None,
        on_audited: Callable[[], Awaitable[None]] | None = None,
        seen: Callable[[], Mapping[str, Any] | None] | None = None,
    ) -> AgentReply:
        """``update`` / ``rollback``: one long agent call that runs deploy.sh on the relay.

        When its ssh session dies (:class:`RelayDeployDetached`) and the agent can report
        the deploy (``update-status``), nothing is audited here: the caller follows it and
        :meth:`finish_followed` / :meth:`abandon_followed` audit its real outcome once. An
        agent older than ``update-status`` cannot be followed: its ssh error is the answer,
        as before. *on_audited*: called right after the audit row is written (the caller
        marks its tracked run, so a restart before the result is shown never audits it
        again). *seen*: the pin of the run the caller saw running next to this call: an answer
        that tells of another run gives way to that one's own verdict (:func:`own_update`)."""
        await self.users.require_superadmin(actor_user_id)
        relay = await self._claim(relay_id)
        started = int(time.time()) if started_at is None else started_at
        try:
            try:
                reply = await self._call(relay, command, timeout=AGENT_UPDATE_TIMEOUT)
            except RelaySshError as exc:
                # Only a session that was cut may have left a deploy running: one that
                # never connected (refused, no route, a host key, auth) started nothing.
                if exc.key not in DETACHED_SSH_KEYS or agent_older_than(relay.agent, AGENT_UPDATE_STATUS):
                    await self._audit(actor_user_id, action, relay.id,
                                      {"name": relay.name, "ok": False, "result": exc.key or "relay_ssh_failed"},
                                      on_audited=on_audited)
                    raise
                raise RelayDeployDetached(command=command, started_at=started, cause=exc) from exc
        finally:
            self._busy.discard(relay.id)
        if reply.returncode < 0 and not agent_older_than(relay.agent, AGENT_UPDATE_STATUS):
            # ssh itself was killed by a signal (the bot's own stop): the session died.
            raise RelayDeployDetached(command=command, started_at=started, cause=RelaySshError(
                "ssh-соединение оборвалось", key="relay_ssh_dropped"))
        reply = self._own_reply(reply, seen() if seen is not None else None)
        await self._audit(actor_user_id, action, relay.id,
                          {"name": relay.name, "ok": reply.ok, "result": reply.payload.get("update") or reply.error},
                          on_audited=on_audited)
        if not reply.ok:
            update = reply.payload.get("update")
            if reply.returncode == 4 or isinstance(update, Mapping):
                # The deploy itself failed: the cause it reported, not "the relay refused".
                # An agent older than the cause fields says only its message.
                raise RelayUpdateFailed(
                    deploy_failure_from(update if isinstance(update, Mapping) else None, message=reply.error)
                )
        self._require_ok(reply)
        await self._status_after_deploy(actor_user_id, relay)
        return reply

    @staticmethod
    def _own_reply(reply: AgentReply, run: Mapping[str, Any] | None) -> AgentReply:
        """*reply* with the verdict of *run* — the run this call was seen running."""
        said = reply.payload.get("update")
        if run is None or not isinstance(said, Mapping) or _stamp(said) <= _stamp(run):
            return reply
        own = own_update(said, run)
        if own is None:
            return reply
        ok = own.get("state") in ("succeeded", "noop")
        return AgentReply(returncode=0 if ok else 4, payload={**reply.payload, "ok": ok, "update": own},
                          learned_host_key=reply.learned_host_key)

    async def _status_after_deploy(self, actor_user_id: int | None, relay: Relay) -> None:
        try:
            status = await self._call(relay, "status")
            if status.ok:
                # The deploy may have applied a TCP set main's probe could not
                # confirm: this ssh session is the proof (input-confirm).
                status = await self._confirm_if_pending(actor_user_id, relay, status)
                await self._record_status(relay, status)
        except ServiceError:
            logger.info("Relay %s: status after update not received", relay.name)

    async def update_status(self, actor_user_id: int, relay_id: int) -> tuple[dict[str, Any], str | None] | None:
        """``update-status`` for a follower: (update.json, the unit's state — None from an
        agent before 12). None from an agent that does not know the request. Raises the
        ssh error while the relay cannot be reached."""
        await self.users.require_superadmin(actor_user_id)
        relay = await self._require_managed(relay_id)
        reply = await self._call(relay, "update-status", timeout=30.0)
        if unknown_request(reply):
            return None
        if not reply.ok:
            self._require_ok(reply, relay)
        update = reply.payload.get("update")
        unit = reply.payload.get("unit")
        return (dict(update) if isinstance(update, Mapping) else {}), (str(unit)[:32] if isinstance(unit, str) else None)

    async def running_deploy(self, actor_user_id: int, relay_id: int) -> dict[str, Any] | None:
        """The deploy that runs on the relay right now (its update.json), to attach to
        instead of starting another one; None when none runs (or the agent cannot tell).
        An agent before 12 cannot say whether its unit lives: a "running" update.json is
        taken as running only when it started within *limit* (UPDATE_FOLLOW_LIMIT)."""
        return (await self.deploy_probe(actor_user_id, relay_id))[0]

    async def deploy_probe(self, actor_user_id: int, relay_id: int) -> tuple[dict[str, Any] | None, int | None]:
        """Before a start: (the deploy running on the relay right now, None) — to attach to,
        judged by its own update.json —, or (None, the ``started_at`` of the update.json there
        now): the previous run, never to be taken for the next one's verdict
        (:func:`judge_update`'s *previous*). (None, None) when the agent cannot tell or cannot
        be reached."""
        relay = await self._require_managed(relay_id)
        if relay.agent is None or agent_older_than(relay.agent, AGENT_UPDATE_STATUS):
            return None, None
        try:
            answer = await self.update_status(actor_user_id, relay_id)
        except ServiceError:
            return None, None
        if answer is None:
            return None, None
        update, unit = answer
        stamp = update.get("started_at")
        previous = stamp if isinstance(stamp, int) and not isinstance(stamp, bool) else None
        if update.get("state") != "running" or previous is None:
            return None, previous
        if unit in UNIT_ENDED_STATES or (unit is None and time.time() - previous > UPDATE_FOLLOW_LIMIT_SECONDS):
            # Its unit is gone (or, from an agent that does not say, it is too old to be
            # running): nothing to attach to — the next run must not take this file's verdict.
            return None, previous
        # A deploy that runs now (or whose unit the agent could not read): followed — and
        # its own update.json is THE one to judge, never «the previous run».
        return update, None

    async def finish_followed(
        self, actor_user_id: int | None, relay_id: int, command: str, update: Mapping[str, Any], *,
        audit: bool = True, on_audited: Callable[[], Awaitable[None]] | None = None,
    ) -> AgentReply:
        """A followed deploy is over (*update*: its final update.json): audited ONCE with its
        real outcome, then — like a deploy whose session lived — the relay's status, its
        input-confirm and the recorded status; :class:`RelayUpdateFailed` when it failed.
        *audit* False: this run was audited already (before a restart of the bot);
        *on_audited*: called right after the audit row is written."""
        relay = await self._require_managed(relay_id)
        action = "relay_agent_rollback" if command == "rollback" else "relay_agent_update"
        ok = update.get("state") in ("succeeded", "noop")
        if audit:
            await self._audit(actor_user_id, action, relay.id,
                              {"name": relay.name, "ok": ok, "result": dict(update), "followed": True},
                              on_audited=on_audited)
        if not ok:
            raise RelayUpdateFailed(deploy_failure_from(update, message=str(update.get("message") or "")))
        await self._status_after_deploy(actor_user_id, relay)
        return AgentReply(returncode=0, payload={"ok": True, "update": dict(update)})

    async def abandon_followed(
        self, actor_user_id: int | None, relay_id: int, command: str, *, outcome: str, cause: str,
        audit: bool = True, on_audited: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        """A followed deploy without a verdict — never seen starting (*outcome*
        ``unconfirmed``: audited as failed with the ssh error) or never seen ending within
        the limit (``timeout``: audited as unknown). Audited once (*audit*, *on_audited*:
        :meth:`finish_followed`)."""
        relay = await self._require_managed(relay_id)
        if not audit:
            return
        action = "relay_agent_rollback" if command == "rollback" else "relay_agent_update"
        await self._audit(actor_user_id, action, relay.id, {
            "name": relay.name, "ok": False if outcome == "unconfirmed" else None,
            "result": cause if outcome == "unconfirmed" else "unknown", "followed": True,
        }, on_audited=on_audited)

    async def update_progress(self, actor_user_id: int, relay_id: int) -> dict[str, Any] | None:
        """``update-status``: the relay's update.json as it is now — the progress of
        a running ``update`` (its deploy's steps and tests). A light call, made next to
        the long one. None from an agent that does not know the request (older than
        :data:`AGENT_UPDATE_STATUS`: it refuses it as «not an agent command»), {} when
        the answer carries nothing usable."""
        await self.users.require_superadmin(actor_user_id)
        relay = await self._require_managed(relay_id)
        reply = await self._call(relay, "update-status", timeout=30.0)
        if unknown_request(reply):
            return None
        update = reply.payload.get("update") if reply.ok else None
        return dict(update) if isinstance(update, Mapping) else {}

    async def change_forward(
        self, actor_user_id: int | None, relay_id: int, *, target_host: str, tcp: str, udp: str,
        optional: Iterable[int] | None = None, system: bool = False, undo: bool = False,
    ) -> AgentReply:
        """``apply`` on the relay: forward to another main-server name / other ports.

        *optional* (agent 15+): forwarded ports that do not answer are a warning, not a
        failed check — a proxy's port, whose service may be down while the VPN works. None:
        the relay keeps those it has.
        *system*: the bot itself (*actor_user_id* None).

        Another target goes through :attr:`forward_guard` first: a relay never forwards to
        another relay by its own upstream, nor to a name that the failover moves. *undo*: back to
        the upstream it had a moment ago, which is not judged anew.
        """
        if actor_user_id is not None:
            await self.users.require_superadmin(actor_user_id)
        elif not system:
            raise InvalidOperation("нет инициатора", key="err_insufficient_rights")
        try:
            target = parse_target_host(target_host)
            tcp_ports, udp_ports = parse_ports(tcp), parse_ports(udp)
        except PairingCodeError as exc:
            raise InvalidOperation(str(exc), key="relay_agent_bad_forward", params={"error": str(exc)}) from exc
        relay = await self._claim(relay_id)
        agent = relay.agent
        assert agent is not None
        if self.forward_guard is not None and not undo and target != agent.target_host.lower():
            try:
                await self.forward_guard(relay, target)
            except BaseException:
                self._busy.discard(relay.id)
                raise
        request = f"apply target={target} tcp={format_ports(tcp_ports)} udp={format_ports(udp_ports)}"
        soft = sorted({port for port in optional or () if port in tcp_ports and port != 443})
        if soft and not agent_older_than(agent, AGENT_FAILOVER):
            request += f" opt={format_ports(soft)}"
        elif optional is not None:
            has = (agent.last_status or {}).get("optional_tcp")
            if isinstance(has, list) and any(port in tcp_ports for port in has):
                request += " opt=none"
        try:
            reply = await self._call(relay, request, timeout=300.0)
            if reply.ok:
                async with self._lock:
                    await self.relays.update_agent_forward(
                        relay_id, target_host=target, tcp_ports=tcp_ports, udp_ports=udp_ports
                    )
                    # What it forwards now, by its own answer: the kept status is compared with
                    # what is wanted (services/relay_failover.forwarded) before the next poll.
                    for key in ("tcp", "udp", "optional_tcp"):
                        if isinstance(reply.payload.get(key), list):
                            await self.relays.patch_agent_status(relay_id, key, reply.payload[key])
                    await self.refresh_catalog()
        finally:
            self._busy.discard(relay.id)
        await self._audit(
            actor_user_id, "relay_agent_apply", relay.id,
            {"name": relay.name, "ok": reply.ok,
             "before": {"target_host": agent.target_host, "tcp": list(agent.tcp_ports), "udp": list(agent.udp_ports)},
             "after": {"target_host": target, "tcp": list(tcp_ports), "udp": list(udp_ports)},
             **({} if reply.ok else {"error": reply.error[:300]})},
        )
        return self._require_ok(reply)

    async def set_check_sni(self, actor_user_id: int | None, relay_id: int, sni: str) -> AgentReply:
        """``check-sni sni=<name>`` on the relay (agent 6+): the SNI its own check verifies
        main's certificate with — kept by the agent only when that check passes («🌐 Смена
        домена», services/domain_change.py). *actor_user_id* None: the bot itself (a wizard
        run's step or its undo). Raises for an agent that does not know the request."""
        if actor_user_id is not None:
            await self.users.require_superadmin(actor_user_id)
        try:
            name = parse_target_host(sni)
        except PairingCodeError as exc:
            raise InvalidOperation(str(exc), key="relay_agent_bad_forward", params={"error": str(exc)}) from exc
        relay = await self._claim(relay_id)
        try:
            reply = await self._call(relay, f"check-sni sni={name}", timeout=180.0)
        finally:
            self._busy.discard(relay.id)
        if reply.ok:
            # Its facts carry the new check_sni (an answer recorded while busy is dropped).
            await self._record_status(relay, reply)
        if unknown_request(reply):
            # An agent from before check-sni: «⬆️ Обновить агент» first.
            raise RelayAgentError("агент relay устарел", key="relay_agent_outdated", params={"name": relay.name})
        await self._audit(actor_user_id, "relay_agent_check_sni", relay.id,
                          {"name": relay.name, "ok": reply.ok, "sni": name, "tls": reply.payload.get("tls"),
                           **({} if reply.ok else {"error": reply.error[:300]})})
        return self._require_ok(reply)

    # ── the internal relay's choice of its upstream (docs/failover.md; agent 15) ──
    async def failover_set(self, actor_user_id: int | None, relay_id: int, config: FailoverConfig) -> dict[str, Any]:
        """``failover-set …``: the relay keeps *config* and makes one pass; its ``failover``
        report. The relay checks the ranges again and refuses what does not fit."""
        return await self._failover_command(actor_user_id, relay_id, config.request(), "relay_failover_set",
                                            {"fails": config.fails, "window": config.window, "interval": config.interval,
                                             "return_after": config.back, "upstreams": [i for i, _ in config.upstreams]})

    async def failover_off(self, actor_user_id: int | None, relay_id: int) -> dict[str, Any]:
        """``failover-off``: back on the configured upstream, the config gone."""
        return await self._failover_command(actor_user_id, relay_id, "failover-off", "relay_failover_off", {})

    async def failover_return(self, actor_user_id: int, relay_id: int) -> dict[str, Any]:
        """«↩️ Вернуть на основной»: refused while main does not pass the relay's probe."""
        return await self._failover_command(actor_user_id, relay_id, "failover-return", "relay_failover_return", {})

    async def failover_pin(self, actor_user_id: int | None, relay_id: int, upstream: str) -> dict[str, Any]:
        """``failover-pin``: main's name points at that external relay now, so the relay names
        its upstream so from here on. The traffic does not move; refused when it is elsewhere."""
        return await self._failover_command(actor_user_id, relay_id, "failover-pin to=" + upstream, "relay_failover_pin",
                                            {"upstream": upstream})

    async def failover_drill(self, actor_user_id: int, relay_id: int, upstream: str, seconds: int) -> dict[str, Any]:
        """``failover-drill``: through that external relay for *seconds*, then back by itself —
        the relay's own timer ends it, not the bot. Refused unless both main and the spare
        pass the relay's probe."""
        return await self._failover_command(actor_user_id, relay_id, f"failover-drill to={upstream} seconds={seconds}",
                                            "relay_failover_drill", {"upstream": upstream, "seconds": seconds})

    async def _failover_command(
        self, actor_user_id: int | None, relay_id: int, request: str, action: str, details: dict[str, object],
    ) -> dict[str, Any]:
        if actor_user_id is not None:
            await self.users.require_superadmin(actor_user_id)
        relay = await self._claim(relay_id)
        try:
            reply = await self._call(relay, request, timeout=330.0)
        finally:
            self._busy.discard(relay.id)
        if unknown_request(reply):
            raise RelayAgentError("агент relay устарел", key="relay_agent_outdated", params={"name": relay.name})
        report = reply.payload.get("failover")
        if isinstance(report, dict):
            await self.relays.patch_agent_status(relay.id, "failover", report)
            await self.refresh_catalog()
        await self._audit(actor_user_id, action, relay.id,
                          {"name": relay.name, "ok": reply.ok, **details, **({} if reply.ok else {"error": reply.error[:300]})})
        if not reply.ok and (refused := reply.payload.get("refused")) in ("main_dead", "backup_dead"):
            raise RelayFailoverRefused(relay=relay.name, stage=str(reply.payload.get("stage") or "")[:32], error=reply.error,
                                       upstream=None if refused == "main_dead" else str(details.get("upstream") or "?"))
        self._require_ok(reply)
        return report if isinstance(report, dict) else {}

    async def probe_from(self, relay_id: int, targets: Sequence[str], *, deep: bool = False) -> dict[str, Any] | None:
        """``probe targets=<host>:<port>/<sni>,…`` — TLS + HTTP as THIS relay sees them (no
        actor: the bot's own checks). None while an agent call runs on the relay; read-only,
        so it takes no claim and is not audited. A relay main cannot reach is asked through
        an external one: that cut is what these checks are for. *deep* (agent 17+): 32 KB of
        answers, not one — a censor lets a handshake through and cuts later. Raises when the
        relay does not answer."""
        relay = await self._require_managed(relay_id)
        if relay.id in self._busy:
            return None
        reply = await self._reach(relay, ("probe deep=1 targets=" if deep else "probe targets=") + ",".join(targets), timeout=90.0)
        if unknown_request(reply):
            raise RelayAgentError("агент relay устарел", key="relay_agent_outdated", params={"name": relay.name})
        self._require_ok(reply)
        found = reply.payload.get("probe")
        return found if isinstance(found, dict) else {}

    async def tcp_probe_from(self, relay_id: int, targets: Sequence[str]) -> dict[str, Any] | None:
        """``tcp-probe targets=<ipv4>:<port>,…`` — does an SSH server answer there, as THIS relay
        sees it (:meth:`probe_from`'s rules: no claim, no audit, None while the agent is busy)."""
        relay = await self._require_managed(relay_id)
        if relay.id in self._busy:
            return None
        if relay.agent is not None and agent_older_than(relay.agent, AGENT_TCP_PROBE):
            raise RelayAgentError("агент relay устарел", key="relay_agent_outdated", params={"name": relay.name})
        reply = await self._reach(relay, "tcp-probe targets=" + ",".join(targets), timeout=40.0)
        found = self._require_ok(reply).payload.get("tcp_probe")
        return found if isinstance(found, dict) else {}

    async def traffic_passes(self, relay: Relay, probe: Callable[[str, int, str], Awaitable[bool]]) -> bool:
        """A verified TLS handshake with main's site through *relay*, as a client's: from main,
        and when main itself is cut off from the relay — from a relay abroad."""
        settings = self._require_settings()
        address, port, sni = relay_ipv4(relay) or relay.host.lower(), settings.xray_public_port, settings.xray_sni
        if await probe(address, port, sni):
            return True
        target = f"{address}:{port}/{sni}"
        for other in await self.relays.list_all():
            if (other.id == relay.id or not other.enabled or not other.external or other.agent is None
                    or agent_uninstalled(other.agent) or agent_older_than(other.agent, AGENT_FAILOVER)):
                continue
            try:
                found = await self.probe_from(other.id, [target])
            except ServiceError as exc:
                logger.info("Relay %s could not be asked about %s: %s", other.name, relay.name, exc)
                continue
            rows = (found or {}).get("targets")
            row = rows.get(target) if isinstance(rows, Mapping) else None
            if isinstance(row, Mapping) and row.get("ok") is True:
                return True
        return False

    async def agent_alive(self, relay: Relay) -> bool:
        """The relay's agent answers — directly or through the hub."""
        try:
            return (await self._reach_status(relay)).ok
        except ServiceError:
            return False

    # ── the OS packages (docs/packages.md; agent 14) ─────────────────────────
    async def managed_relays(self) -> list[Relay]:
        """:meth:`managed` for the bot's own loops (no actor to check)."""
        return [r for r in await self.relays.list_all() if r.agent is not None and not agent_uninstalled(r.agent)]

    async def carrying_relays(self) -> set[int]:
        """The relays others' traffic goes through now (services/relay_topology.py)."""
        return carriers(await self.relays.list_all(), await self.relays.failover())

    async def packages_check(self, actor_user_id: int | None, relay_id: int, *, refresh: bool,
                             risk: str = "") -> dict[str, Any]:
        """``pkg-check`` (agent 14+): the relay's daily packages check as it is, or — *refresh*
        — a fresh one (apt-get update on the relay: minutes; the relay is busy meanwhile). *risk*
        (agent 19+, not sent to an older one): the labels the admin set, for its packages."""
        if actor_user_id is not None:
            await self.users.require_superadmin(actor_user_id)
        relay = await self._claim(relay_id) if refresh else await self._require_managed(relay_id)
        labels = "" if agent_older_than(relay.agent, AGENT_PACKAGES_RISK) else _risk_word(risk)
        try:
            reply = await self._call(relay, ("pkg-check refresh=1" if refresh else "pkg-check") + labels,
                                     timeout=960.0 if refresh else 300.0 if labels else 60.0)
        finally:
            if refresh:
                self._busy.discard(relay.id)
        if unknown_request(reply):
            raise RelayAgentError("агент relay устарел", key="relay_agent_outdated", params={"name": relay.name})
        self._require_ok(reply, relay)
        data = reply.payload.get("packages")
        return dict(data) if isinstance(data, Mapping) else {}

    async def record_packages(self, relay_id: int, summary: Mapping[str, Any]) -> bool:
        """The packages summary a check of this very relay just gave, into its last status —
        the rest of the status is as old as it was. An older one never replaces a newer
        (:func:`newer_packages`)."""
        async with self._lock:
            current = await self.relays.get_by_id(relay_id)
            if current is None or current.agent is None or agent_uninstalled(current.agent):
                return False
            kept = (current.agent.last_status or {}).get("packages")
            if newer_packages(kept, summary) is not summary:
                return False
            return await self.relays.patch_agent_status(relay_id, "packages", {**_beside_check(kept, summary), **summary})

    async def packages_security(self, actor_user_id: int | None, relay_id: int, owner: str, choice: int) -> dict[str, Any]:
        """``pkg-security`` (agent 20+): who installs the relay's security updates, Ubuntu or the bot;
        the packages summary with the relay's new state. *choice*: when the admin chose — the relay
        keeps a later one, and what its own guard did after this one. *actor_user_id* None: the bot
        brings an earlier choice to a relay that could not be reached then."""
        if owner not in ("bot", "ubuntu") or choice <= 0:
            raise InvalidOperation("owner: bot | ubuntu", key="packages_security_bad")
        if actor_user_id is not None:
            await self.users.require_superadmin(actor_user_id)
        relay = await self._require_managed(relay_id)
        if agent_older_than(relay.agent, AGENT_SECURITY):
            raise RelayAgentError("агент relay устарел", key="relay_agent_outdated", params={"name": relay.name})
        reply = await self._call(relay, f"pkg-security owner={owner} choice={choice}", timeout=100.0)
        if unknown_request(reply):
            raise RelayAgentError("агент relay устарел", key="relay_agent_outdated", params={"name": relay.name})
        await self._audit(actor_user_id, "relay_packages_security", relay.id,
                          {"name": relay.name, "owner": owner, "ok": reply.ok, **({} if reply.ok else {"error": reply.error[:300]})})
        self._require_ok(reply, relay)
        data = reply.payload.get("packages")
        return dict(data) if isinstance(data, Mapping) else {}

    async def _give_security_back(self, relay: Relay) -> None:
        """A relay the bot forgets: Ubuntu installs its security updates again. One that does not
        answer gives them back by itself after a week (the guard of scripts/vpn-pkg-security)."""
        packages = (relay.agent.last_status or {}).get("packages") if relay.agent is not None else None
        security = packages.get("security") if isinstance(packages, Mapping) else None
        if not isinstance(security, Mapping) or security.get("owner") != "bot":
            return
        chosen = security.get("choice")
        after = chosen if isinstance(chosen, int) and not isinstance(chosen, bool) else 0
        try:
            await self.packages_security(None, relay.id, "ubuntu", max(int(time.time()), after))
        except ServiceError as exc:
            logger.warning("Relay %d is forgotten while the bot installs its security updates: %s", relay.id, exc)

    # ── a relay abroad watches the main server (services/main_watch.py; agent 22) ──
    async def main_watch_set(self, actor_user_id: int | None, relay_id: int, config: Mapping[str, Any]) -> dict[str, Any]:
        """``main-watch-set``: *config* on the agent's stdin, the rescue bot's token in it — never
        in the request, the audit or an error. The relay's ``main_watch`` report."""
        return await self._main_watch(actor_user_id, relay_id, "main-watch-set", json.dumps(dict(config), sort_keys=True))

    async def main_watch_off(self, actor_user_id: int | None, relay_id: int) -> dict[str, Any]:
        """``main-watch-off``: the token is deleted on the relay."""
        return await self._main_watch(actor_user_id, relay_id, "main-watch-off", None)

    async def _main_watch(self, actor_user_id: int | None, relay_id: int, request: str, stdin: str | None) -> dict[str, Any]:
        if actor_user_id is not None:
            await self.users.require_superadmin(actor_user_id)
        relay = await self._claim(relay_id)
        try:
            if agent_older_than(relay.agent, AGENT_MAIN_WATCH):
                raise RelayAgentError("агент relay устарел", key="relay_agent_outdated", params={"name": relay.name})
            reply = await self._call(relay, request, timeout=90.0, stdin=stdin)
            raw = reply.payload.get("main_watch")
            report: dict[str, Any] = raw if isinstance(raw, dict) else {}
            if reply.ok:   # before anybody else may delete the relay: what it has is known by then
                await self.relays.patch_agent_status(relay.id, "main_watch", report)
        finally:
            self._busy.discard(relay.id)
        failed = str(report.get("failed") or "")
        if reply.ok:
            await self.refresh_catalog()
        await self._audit(actor_user_id, "relay_main_watch_on" if stdin is not None else "relay_main_watch_off", relay.id,
                          {"name": relay.name, "ok": reply.ok, **({} if reply.ok else {"error": failed or reply.error[:300]})})
        if not reply.ok and failed in ("start", "token", "net"):
            raise RelayAgentError(f"main-watch-set: {failed}", key=f"main_watch_err_{failed}", params={"name": relay.name})
        self._require_ok(reply, relay)
        return report

    async def _stop_main_watch(self, relay: Relay) -> bool:
        """A relay the bot forgets must not keep the rescue bot's token; False: it still does."""
        # Anew: the step before this one asked the relay, and the watch could be switched on meanwhile.
        relay = await self._require(relay.id)
        if not watches_main(relay):
            return True
        try:
            await self.main_watch_off(None, relay.id)
        except ServiceError as exc:
            logger.warning("Relay %d is forgotten with the rescue bot's token on it: %s", relay.id, exc)
            return False
        return True

    async def packages_plan(self, actor_user_id: int, relay_id: int, scope: str, *, risk: str = "") -> dict[str, Any]:
        """``pkg-plan`` (agent 19+): what the upgrade would install, what comes along with it and
        what is left out (scripts/vpn-pkg-update plan). Read-only."""
        await self.users.require_superadmin(actor_user_id)
        if scope not in PACKAGE_SCOPES:
            raise InvalidOperation(f"scope: {' | '.join(PACKAGE_SCOPES)}", key="packages_bad_scope")
        relay = await self._require_managed(relay_id)
        if agent_older_than(relay.agent, AGENT_PACKAGES_RISK):
            raise RelayAgentError("агент relay устарел", key="relay_agent_outdated", params={"name": relay.name})
        reply = await self._call(relay, f"pkg-plan scope={scope}{_risk_word(risk)}", timeout=300.0)
        if unknown_request(reply):
            raise RelayAgentError("агент relay устарел", key="relay_agent_outdated", params={"name": relay.name})
        self._require_ok(reply, relay)
        data = reply.payload.get("plan")
        return dict(data) if isinstance(data, Mapping) else {}

    async def packages_traffic(self, relay_id: int) -> bool | None:
        """Whether clients' traffic passes through the relay now (TLS with main's site and, when
        Hysteria2 is on, UDP). None: nothing passes to compare with — it is off, or gone."""
        relay = await self.relays.get_by_id(relay_id)
        if relay is None or not relay.enabled or self.settings is None or not self.settings.xray_sni:
            return None
        if not await self.traffic_passes(relay, self._tcp_probe or tls_probe):
            return False
        return (await self.checks(relay.host)).udp is not False

    async def packages_upgrade(self, actor_user_id: int | None, relay_id: int, scope: str, *,
                               repair: bool = False, remove: str = "", risk: str = "") -> dict[str, Any]:
        """``pkg-upgrade scope=…`` (agent 14+): the upgrade starts in the relay's own unit —
        {"started_at", "scope"} — or :class:`RelayPackagesRefused` with the agent's reason.
        A session cut before the answer: :class:`RelayDeployDetached` (follow ``pkg-status``).
        *actor_user_id* None: the bot itself (the maintenance window). *repair* (agent 16+):
        `dpkg --configure -a` first; *remove* (agent 24+): the id of the list of packages it may
        remove for that. A scope by label (nored, green) and *risk*: agent 19+."""
        if scope not in (*PACKAGE_SCOPES, *SECURITY_SCOPES):
            raise InvalidOperation(f"scope: {' | '.join(PACKAGE_SCOPES)}", key="packages_bad_scope")
        if actor_user_id is not None:
            await self.users.require_superadmin(actor_user_id)
        relay = await self._claim(relay_id)
        labels = not agent_older_than(relay.agent, AGENT_PACKAGES_RISK)
        if ((repair and agent_older_than(relay.agent, AGENT_PACKAGES_REMOVE if remove else AGENT_PACKAGES_REPAIR))
                or (scope not in ("security", "all") and not labels)
                or (scope in SECURITY_SCOPES and agent_older_than(relay.agent, AGENT_SECURITY))):
            self._busy.discard(relay.id)
            raise RelayAgentError("агент relay устарел", key="relay_agent_outdated", params={"name": relay.name})
        fix = (" repair=1" + (" remove=" + remove if remove else "")) if repair else ""
        command = f"pkg-upgrade scope={scope}" + fix + (_risk_word(risk) if labels else "")
        asked_at = int(time.time())
        try:
            try:
                reply = await self._call(relay, command, timeout=240.0)
            except RelaySshError as exc:
                # A session that was cut may have started the engine's unit before its
                # answer was lost: the caller follows ``pkg-status`` (RelayDeployDetached),
                # as for an update. One that never connected started nothing.
                if exc.key not in DETACHED_SSH_KEYS:
                    raise
                await self._audit(actor_user_id, "relay_packages_upgrade", relay.id,
                                  {"name": relay.name, "scope": scope, "detached": True, "result": exc.key})
                raise RelayDeployDetached(command=command, started_at=asked_at, cause=exc) from exc
        finally:
            self._busy.discard(relay.id)
        if reply.returncode < 0:
            # ssh itself was killed by a signal (the bot's own stop): the session died.
            cause = RelaySshError("ssh-соединение оборвалось", key="relay_ssh_dropped")
            await self._audit(actor_user_id, "relay_packages_upgrade", relay.id,
                              {"name": relay.name, "scope": scope, "detached": True, "result": cause.key})
            raise RelayDeployDetached(command=command, started_at=asked_at, cause=cause)
        if unknown_request(reply):
            raise RelayAgentError("агент relay устарел", key="relay_agent_outdated", params={"name": relay.name})
        refused = "" if reply.ok else str(reply.payload.get("refused") or "failed")[:32]
        await self._audit(actor_user_id, "relay_packages_upgrade", relay.id,
                          {"name": relay.name, "scope": scope, "ok": reply.ok,
                           **({} if reply.ok else {"refused": refused, "error": reply.error[:300]})})
        if not reply.ok:
            raise RelayPackagesRefused(reply.error, refused=refused, relay=relay.name)
        started = reply.payload.get("started")
        return dict(started) if isinstance(started, Mapping) else {}

    async def packages_status(self, relay_id: int) -> dict[str, Any] | None:
        """``pkg-status`` for a follower (the bot's own watch, no actor): {"run", "unit"} and,
        from agent 16, ``alive`` / ``end`` (scripts/vpn-pkg-update status);
        None from an agent that does not know it. Raises the ssh error while the relay
        cannot be reached."""
        relay = await self._require_managed(relay_id)
        reply = await self._call(relay, "pkg-status", timeout=30.0)
        if unknown_request(reply):
            return None
        self._require_ok(reply, relay)
        run = reply.payload.get("run")
        unit = reply.payload.get("unit")
        alive, end = reply.payload.get("alive"), reply.payload.get("end")
        return {"run": dict(run) if isinstance(run, Mapping) else {}, "unit": str(unit)[:32] if isinstance(unit, str) else "",
                **({"alive": alive} if isinstance(alive, bool) else {}),
                **({"end": dict(end)} if isinstance(end, Mapping) else {})}

    async def detach_agent(self, actor_user_id: int, relay_id: int, *, uninstall: bool,
                           on_stage: OnStage = nobody) -> DetachReport:
        """Forget the relay's agent: the agent columns are cleared, the relay and its
        keys stay (back to a relay managed by hand). With *uninstall*, ``uninstall``
        runs on the relay first — that also removes its forwarding, so its keys stop
        working until the relay is set up again. *on_stage*: ``uninstall``, ``record``."""
        await self.users.require_superadmin(actor_user_id)
        relay = await self._require_managed(relay_id)
        await self._refuse_carrier(relay)
        assert relay.agent is not None
        uninstalled = agent_uninstalled(relay.agent)
        if uninstall and not uninstalled:
            on_stage("uninstall")
            await self._uninstall(actor_user_id, relay)
            uninstalled = True
        if not uninstalled:
            await self._give_security_back(relay)
        async with self.leaving(relay_id):
            watch_left = not uninstalled and not await self._stop_main_watch(relay)
            on_stage("record")
            after = await self._forget_agent(actor_user_id, relay_id, uninstalled)
        await self.sync_jumps_quietly()
        return DetachReport(relay=after, uninstalled=uninstalled, watch_left=watch_left)

    async def _forget_agent(self, actor_user_id: int, relay_id: int, uninstalled: bool) -> Relay:
        async with self._lock:
            current = await self._require(relay_id)
            self._ensure_idle(current)
            if current.agent is None:
                return current
            await self.relays.clear_agent(relay_id, now=self.clock.now(), updated_by=actor_user_id)
            after = await self._require(relay_id)
            await self._audit(
                actor_user_id,
                "relay_agent_detached",
                relay_id,
                {"name": after.name, "ssh": f"{current.agent.ssh_host}:{current.agent.ssh_port}",
                 "uninstalled": uninstalled},
            )
            await self.refresh_catalog()
        return after

    # ── «Довести»: the input filter on, then SSH off 22 (module docstring) ────

    async def harden(
        self, actor_user_id: int, relay_id: int,
        on_progress: Callable[[str, str], Awaitable[None]] | None = None,
    ) -> tuple[str, ...]:
        """«Довести»: what :func:`hardening_of` says is left, step by step (keys
        ``filter_on``, ``filter_confirm``, ``ssh_set``, ``ssh_finish`` to *on_progress*).
        Returns what was done ("filter", "ssh"). A failed step was rolled back and raises
        (its error says how); a step before it stays done."""
        await self.users.require_superadmin(actor_user_id)
        relay = await self._require_managed(relay_id)
        hardening = hardening_of(relay)
        if hardening is None or not hardening.needed:
            raise InvalidOperation("relay уже в норме", key="relay_harden_nothing", params={"name": relay.name})
        if agent_older_than(relay.agent, hardening.agent_version):
            raise InvalidOperation(
                "агент relay устарел для этого", key="relay_harden_agent_old",
                params={"name": relay.name, "version": agent_release(relay.agent)},
            )

        async def step(name: str, state: str) -> None:
            if on_progress is not None:
                await on_progress(name, state)

        done: list[str] = []
        # Step 0, always: a foreign sshd override (a fresh host check on the relay); one
        # found is moved away — the relay takes passwords until it is.
        if await self._harden_sshd(actor_user_id, relay, step):
            done.append("sshd")
        if hardening.filter_off:
            await self._harden_filter(actor_user_id, relay, step)
            done.append("filter")
        if hardening.ssh_on_22:
            await self._harden_ssh(actor_user_id, relay_id, step)
            done.append("ssh")
        return tuple(done)

    async def _harden_filter(
        self, actor_user_id: int, relay: Relay, step: Callable[[str, str], Awaitable[None]]
    ) -> None:
        """Step 1: ``input-filter on`` → ``input-confirm`` (a NEW ssh session) →
        ``input-filter on`` (commits). Rolled back with ``input-filter off``."""
        await step("filter_on", "run")
        claimed = await self._claim(relay.id)
        rollback = ""
        try:
            try:
                reply = await self._call(claimed, "input-filter on", timeout=300.0)
            except ServiceError:
                await step("filter_on", "fail")
                raise
            if not reply.ok:
                await step("filter_on", "fail")
                self._require_ok(reply, claimed)  # the agent put .env back itself
            committed = _filter_committed(reply)
            await step("filter_on", "ok")
            await step("filter_confirm", "run")
            error = ""
            if not committed:
                try:
                    confirm = await self._input_confirm(actor_user_id, claimed, auto=False)
                    if confirm.ok:
                        reply = await self._call(claimed, "input-filter on", timeout=300.0)
                        committed = _filter_committed(reply)
                        error = "" if committed else (reply.error or str(reply.payload.get("input_status") or ""))
                    else:
                        error = confirm.error
                except ServiceError as exc:
                    error = error_said(exc)
            if not committed:
                rollback = await self._filter_off(claimed)
                await step("filter_confirm", "fail")
                await self._audit(actor_user_id, "relay_input_filter_on", relay.id,
                                  {"name": relay.name, "ok": False, "error": error[:300], "rollback": rollback})
                raise RelayAgentError(
                    "входной фильтр не подтверждён",
                    key="relay_harden_filter_failed" if rollback == "restored" else "relay_harden_filter_failed_deadman",
                    params={"name": relay.name, "error": error[:300] or "—"},
                )
            await step("filter_confirm", "ok")
        finally:
            self._busy.discard(relay.id)
        await self._audit(actor_user_id, "relay_input_filter_on", relay.id, {"name": relay.name, "ok": True})
        await self._status_after(actor_user_id, relay.id)

    async def _harden_sshd(
        self, actor_user_id: int, relay: Relay, step: Callable[[str, str], Awaitable[None]]
    ) -> bool:
        """Step 0 of «Довести»: ``sshd-check``, then ``sshd-override-off`` for each file
        it names. True when a file was moved. An agent older than the request skips the
        step (⏭: its status cannot name an override either)."""
        await step("sshd_check", "run")
        if agent_older_than(relay.agent, AGENT_SSHD_OVERRIDE):
            await step("sshd_check", "skip")
            return False
        try:
            check = await self.sshd_check(actor_user_id, relay.id)
        except RelayAgentError as exc:
            if exc.key == "relay_agent_outdated":
                await step("sshd_check", "skip")
                return False
            await step("sshd_check", "fail")
            raise
        except ServiceError:
            await step("sshd_check", "fail")
            raise
        for override in check.overrides:
            try:
                await self.remove_sshd_override(actor_user_id, relay.id, override.path)
            except ServiceError:
                await step("sshd_check", "fail")
                raise
        await step("sshd_check", "ok")
        return bool(check.overrides)

    # ── a foreign sshd override (docs/relay.md «A foreign sshd override») ─────────

    async def sshd_check(self, actor_user_id: int | None, relay_id: int) -> SshdCheck:
        """``sshd-check``: a fresh host check on the relay — the foreign sshd overrides it
        names. *actor_user_id* None: the bot itself (the override monitor)."""
        if actor_user_id is not None:
            await self.users.require_superadmin(actor_user_id)
        relay = await self._require_managed(relay_id)
        reply = self._require_ok(await self._call(relay, "sshd-check", timeout=300.0), relay)
        return SshdCheck(
            overrides=sshd_overrides_of(reply.payload.get("sshd_overrides")),
            drift=sshd_drift_of(reply.payload.get("sshd_drift")),
            checked_at=str(reply.payload.get("host_check_at") or "")[:40],
        )

    async def remove_sshd_override(self, actor_user_id: int, relay_id: int, path: str) -> dict[str, Any]:
        """``sshd-override-off path=<path>``: the agent moves the file to /root/attic —
        only one a fresh host check names, only while root keeps an own key — checks
        and reloads sshd, and puts it back on any failure. The answer's ``sshd_override``."""
        await self.users.require_superadmin(actor_user_id)
        if SSHD_DROPIN.fullmatch(path) is None or path.rsplit("/", 1)[-1] in REPO_SSHD_DROPINS:
            raise InvalidOperation("не чужой файл sshd_config.d", key="relay_sshd_override_bad_path",
                                   params={"path": path[:120]})
        relay = await self._require_managed(relay_id)
        if agent_older_than(relay.agent, AGENT_SSHD_OVERRIDE):
            raise RelayAgentError("агент relay устарел", key="relay_sshd_override_agent_old",
                                  params={"name": relay.name, "version": agent_release(relay.agent), "path": path})
        claimed = await self._claim(relay_id)
        try:
            reply = await self._call(claimed, f"sshd-override-off path={path}", timeout=600.0)
        finally:
            self._busy.discard(claimed.id)
        raw = reply.payload.get("sshd_override")
        result: dict[str, Any] = dict(raw) if isinstance(raw, Mapping) else {}
        await self._audit(actor_user_id, "relay_sshd_override_off", relay.id,
                          {"name": relay.name, "path": path, "ok": reply.ok,
                           **({"moved_to": result.get("moved_to")} if reply.ok else {"error": reply.error[:300]})})
        if not reply.ok:
            if result.get("refused") == "no_personal_key":
                raise RelayAgentError("нет личного ключа", key="relay_sshd_override_no_key", params={"name": relay.name})
            if unknown_request(reply):
                raise RelayAgentError("агент relay устарел", key="relay_sshd_override_agent_old",
                                      params={"name": relay.name, "version": agent_release(relay.agent), "path": path})
            raise RelayAgentError(f"relay: {reply.error}", key="relay_sshd_override_error",
                                  params={"path": path, "error": reply.error[:300]})
        await self._status_after(actor_user_id, relay.id)
        return result

    # ── an operator's SSH key (docs/relay.md «Adding your SSH key») ──────────

    async def operator_keys(self, actor_user_id: int) -> list[OperatorKey]:
        """The keys the bot keeps and pushes to a new relay at its pairing."""
        await self.users.require_superadmin(actor_user_id)
        return kept_keys(await self.relays.operator_ssh_keys())

    async def operator_key(self, actor_user_id: int, tag: str) -> OperatorKey | None:
        """The kept key named *tag* (OperatorKey.tag, a callback's), None: not kept."""
        for key in await self.operator_keys(actor_user_id):
            if key.tag == tag:
                return key
        return None

    async def keep_operator_key(self, actor_user_id: int, key: OperatorKey) -> None:
        """Read, add and write the kept list under the lock: two superadmins adding keys at
        once would each write back the list they read, and one key would drop out of it."""
        await self.users.require_superadmin(actor_user_id)
        async with self._lock:
            await self.relays.set_operator_ssh_keys(
                [k.line for k in with_key(kept_keys(await self.relays.operator_ssh_keys()), key)]
            )

    async def add_authorized_key(self, actor_user_id: int, relay_id: int, key: OperatorKey) -> AuthorizedKeyOutcome:
        """``authorized-key-add`` (the key on stdin): the agent checks the line again and
        appends it to root's authorized_keys — not twice. The key is then kept in the
        bot's settings (pushed to every new relay at its pairing); a fresh status
        follows (the card's personal_keys)."""
        await self.users.require_superadmin(actor_user_id)
        relay = await self._require_managed(relay_id)
        if agent_older_than(relay.agent, AGENT_AUTHORIZED_KEY):
            raise RelayAgentError("агент relay устарел", key="relay_ssh_key_agent_old",
                                  params={"name": relay.name, "version": agent_release(relay.agent)})
        reply = await self._call(relay, "authorized-key-add", timeout=60.0, stdin=key.line + "\n")
        raw = reply.payload.get("authorized_key")
        data: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
        await self._audit(actor_user_id, "relay_authorized_key_add", relay.id,
                          {"name": relay.name, "fingerprint": key.fingerprint, "ok": reply.ok,
                           **({"added": bool(data.get("added"))} if reply.ok else {"error": reply.error[:300]})})
        if not reply.ok:
            if unknown_request(reply):
                raise RelayAgentError("агент relay устарел", key="relay_ssh_key_agent_old",
                                      params={"name": relay.name, "version": agent_release(relay.agent)})
            reason = data.get("refused")
            if isinstance(reason, str) and reason in KEY_REASONS:
                raise RelayAgentError(f"relay отказал: {reply.error}", key=f"relay_ssh_key_{reason}",
                                      params={"name": relay.name, "type": key.type, "bits": key.bits,
                                              "min": RSA_MIN_BITS, "error": reply.error[:300]})
            self._require_ok(reply, relay)
        await self.keep_operator_key(actor_user_id, key)
        await self._status_after(actor_user_id, relay.id)
        fingerprint = data.get("fingerprint")
        return AuthorizedKeyOutcome(
            relay=relay,
            key=key,
            added=bool(data.get("added")),
            fingerprint=fingerprint if isinstance(fingerprint, str) and fingerprint else key.fingerprint,
            personal_keys=personal_keys_of(reply.payload),
        )

    async def add_authorized_key_everywhere(
        self, actor_user_id: int, key: OperatorKey, *, skip_relay_id: int | None = None, on_stage: OnStage = nobody,
    ) -> list[AuthorizedKeyPush]:
        """«Применить ко всем relay»: :meth:`add_authorized_key` on every relay the bot
        manages (but *skip_relay_id*), one after another; each relay's outcome or error.
        *on_stage*: ``relays``, counted."""
        await self.users.require_superadmin(actor_user_id)
        pushes: list[AuthorizedKeyPush] = []
        relays = [relay for relay in await self.managed(actor_user_id) if relay.id != skip_relay_id]
        for number, relay in enumerate(relays):
            on_stage("relays", number, len(relays))
            try:
                pushes.append(AuthorizedKeyPush(relay, outcome=await self.add_authorized_key(actor_user_id, relay.id, key)))
            except ServiceError as exc:
                pushes.append(AuthorizedKeyPush(relay, error=exc))
        return pushes

    async def _push_operator_keys(self, actor_user_id: int, relay: Relay, only: Sequence[str] | None = None) -> int | None:
        """At the pairing: every kept operator key (*only*: these lines) onto the new relay. Its personal_keys
        after the last key that went, None when none went (no key kept, an older agent,
        every call failed — logged and audited, the pairing stands)."""
        keys = kept_keys(await self.relays.operator_ssh_keys() if only is None else list(only))
        if not keys or relay.agent is None or agent_older_than(relay.agent, AGENT_AUTHORIZED_KEY):
            return None
        personal: int | None = None
        pushed: list[str] = []
        failed: list[str] = []
        for key in keys:
            try:
                reply = await self._call(relay, "authorized-key-add", timeout=60.0, stdin=key.line + "\n")
            except ServiceError as exc:
                logger.warning("Relay %s: operator key %s not pushed: %s", relay.name, key.fingerprint, exc)
                failed.append(key.fingerprint)
                continue
            if not reply.ok:
                logger.warning("Relay %s: operator key %s refused: %s", relay.name, key.fingerprint, reply.error)
                failed.append(key.fingerprint)
                if unknown_request(reply):
                    break
                continue
            pushed.append(key.fingerprint)
            personal = personal_keys_of(reply.payload)
        await self._audit(actor_user_id, "relay_operator_keys_pushed", relay.id,
                          {"name": relay.name, "pushed": pushed, "failed": failed})
        return personal if pushed else None

    # ── the scheduled reboot (docs/relay.md «Scheduled reboot») ──────────────────

    async def reboot_slots(self, actor_user_id: int) -> dict[int, int]:
        """The bot's proposal for every managed relay (services.relay_reboot.reboot_slots)."""
        return reboot_slots(await self.managed(actor_user_id), await self._last_to_reboot())

    async def _last_to_reboot(self) -> int | None:
        """The spare server of the failover — the one in use, else the first: the relays in
        Russia and the DNS names may be on it, so it reboots after everybody. None while the
        failover is not in use."""
        view = await self.relays.failover()
        spares = spare_order(await self.relays.list_all(), view) if view.in_use else ()
        return spares[0].id if spares else None

    async def set_reboot_offset(self, actor_user_id: int, relay_id: int, minutes: int) -> RebootOutcome:
        """``reboot-offset-set``: RELAY_REBOOT_OFFSET_MIN on the relay, and the timer moved
        where its release installed it. The answer's ``reboot`` replaces the stored one.
        A slot the admin chose: the bot leaves it alone from now on (:meth:`reboot_plan`)."""
        await self.users.require_superadmin(actor_user_id)
        return await self._set_reboot_offset(actor_user_id, relay_id, minutes, own=False)

    async def _set_reboot_offset(self, actor_user_id: int | None, relay_id: int, minutes: int, *, own: bool) -> RebootOutcome:
        """*own*: the slot is the bot's choice, not the admin's. No actor: the bot by itself."""
        if not 0 <= minutes <= REBOOT_OFFSET_MAX:
            raise InvalidOperation("сдвиг 0..360", key="relay_reboot_bad_offset",
                                   params={"value": str(minutes), "max": REBOOT_OFFSET_MAX})
        relay = await self._require_managed(relay_id)
        if agent_older_than(relay.agent, AGENT_REBOOT_OFFSET):
            raise RelayAgentError("агент relay устарел", key="relay_reboot_agent_old",
                                  params={"name": relay.name, "version": agent_release(relay.agent)})
        relay = await self._claim(relay_id)
        try:
            reply = await self._call(relay, f"reboot-offset-set minutes={minutes}", timeout=90.0)
            if reply.ok and isinstance(reply.payload.get("reboot"), Mapping):
                async with self._lock:
                    await self.relays.patch_agent_status(relay.id, "reboot", dict(reply.payload["reboot"]))
                    await self.relays.set_own_reboot_slot(relay.id, minutes if own else None)
        finally:
            self._busy.discard(relay.id)
        applied = reply.payload.get("reboot_applied") is True
        await self._audit(actor_user_id, "relay_reboot_offset_set", relay.id,
                          {"name": relay.name, "minutes": minutes, "ok": reply.ok, **({"auto": True} if own else {}),
                           **({"applied": applied} if reply.ok else {"error": reply.error[:300]})})
        if not reply.ok:
            if unknown_request(reply):
                raise RelayAgentError("агент relay устарел", key="relay_reboot_agent_old",
                                      params={"name": relay.name, "version": agent_release(relay.agent)})
            self._require_ok(reply, relay)
        return RebootOutcome(relay=relay, minutes=minutes, applied=applied, reboot=reboot_status_of(reply.payload))

    async def auto_reboot_offsets(self, actor_user_id: int, *, on_stage: OnStage = nobody) -> list[RebootPush]:
        """«Авто для всех relay»: every managed relay to the bot's slot (reboot_slots),
        one after another; a relay already there is left alone, one with an older agent
        is reported (RelayAgentError relay_reboot_agent_old). *on_stage*: ``relays``, counted."""
        relays = await self.managed(actor_user_id)
        slots = reboot_slots(relays, await self._last_to_reboot())
        pushes: list[RebootPush] = []
        # From here on they are the bot's, also those that are there already.
        for number, relay in enumerate(sorted(relays, key=lambda r: slots[r.id])):
            on_stage("relays", number, len(relays))
            minutes = slots[relay.id]
            current = reboot_status_of(relay.agent.last_status if relay.agent is not None else None)
            if current is not None and current.offset_min == minutes and current.source == "env" and not current.pending:
                await self.relays.set_own_reboot_slot(relay.id, minutes)
                pushes.append(RebootPush(relay, minutes, unchanged=True))
                continue
            try:
                pushes.append(RebootPush(relay, minutes,
                                         outcome=await self._set_reboot_offset(actor_user_id, relay.id, minutes, own=True)))
            except ServiceError as exc:
                pushes.append(RebootPush(relay, minutes, error=exc))
        return pushes

    async def reboot_plan(self) -> SlotPlan:
        """The slots the bot would set by itself now (services.relay_reboot.plan_slots)."""
        return plan_slots(await self.managed_relays(), await self._last_to_reboot(), await self.relays.own_reboot_slots())

    async def give_reboot_slots(self, slots: Mapping[int, int]) -> list[RebootPush]:
        """The slots of :meth:`reboot_plan`, set by the bot itself (services/relay_reboot_slots.py):
        one after another, audited without a user. A relay that fails does not stop the rest."""
        pushes: list[RebootPush] = []
        for relay in sorted((r for r in await self.managed_relays() if r.id in slots), key=lambda r: slots[r.id]):
            before = reboot_status_of(relay.agent.last_status if relay.agent is not None else None)
            minutes = slots[relay.id]
            try:
                outcome = await self._set_reboot_offset(None, relay.id, minutes, own=True)
            except ServiceError as exc:
                logger.warning("Relay %s: reboot slot %s not set: %s", relay.name, minutes, exc)
                pushes.append(RebootPush(relay, minutes, error=exc))
                continue
            pushes.append(RebootPush(relay, minutes, outcome=outcome, unchanged=before is not None and before.offset_min == minutes))
        return pushes

    async def _push_reboot_slots(self, actor_user_id: int, relay: Relay) -> dict[str, Any] | None:
        """At the pairing: the new relay's slot (:func:`pairing_slot`) and the spare's, after
        every other one as they run (:func:`last_slot`). The new relay's ``reboot`` facts
        after the call, None when nothing went (an older agent, a failure — logged and
        audited, the pairing stands)."""
        relays, last = await self.managed(actor_user_id), await self._last_to_reboot()
        slots = reboot_slots(relays, last)
        # A relay removed since the others were set leaves their timers where they are:
        # the new one takes a slot none of them has (the spare still goes last).
        statuses = (reboot_status_of(r.agent.last_status) if r.agent is not None else None
                    for r in relays if r.id not in (relay.id, last))
        running = [s.offset_min for s in statuses if s is not None and s.offset_min is not None]
        if relay.id != last:
            slots[relay.id] = pairing_slot(relays, relay.id, running, last)
            running.append(slots[relay.id])
        # The spare after every other one as it runs, not only after the places: a relay left
        # on a later slot by a removal would otherwise reboot together with it.
        slots.update(last_slot(relays, slots, running, last))
        fresh: dict[str, Any] | None = None
        done: dict[str, int] = {}
        failed: dict[str, str] = {}
        for other in sorted(relays, key=lambda r: slots[r.id]):
            if other.id not in (relay.id, last):
                continue
            if other.agent is None or agent_older_than(other.agent, AGENT_REBOOT_OFFSET):
                continue
            minutes = slots[other.id]
            current = reboot_status_of(other.agent.last_status)
            if other.id != relay.id and current is not None and current.offset_min == minutes \
                    and current.source == "env":
                continue
            try:
                reply = await self._call(other, f"reboot-offset-set minutes={minutes}", timeout=90.0)
            except ServiceError as exc:
                logger.warning("Relay %s: reboot slot %s not set: %s", other.name, minutes, exc)
                failed[other.name] = str(exc)[:200]
                continue
            reboot = reply.payload.get("reboot")
            if not reply.ok or not isinstance(reboot, Mapping):
                logger.warning("Relay %s: reboot slot %s refused: %s", other.name, minutes, reply.error)
                failed[other.name] = reply.error[:200]
                continue
            done[other.name] = minutes
            async with self._lock:
                await self.relays.set_own_reboot_slot(other.id, minutes)
                if other.id == relay.id:
                    fresh = dict(reboot)
                else:
                    await self.relays.patch_agent_status(other.id, "reboot", dict(reboot))
        if done or failed:
            await self._audit(actor_user_id, "relay_reboot_slots_pushed", relay.id,
                              {"name": relay.name, "set": done, "failed": failed})
        return fresh

    async def update_log(self, actor_user_id: int, relay_id: int) -> tuple[str, str] | None:
        """``update-log``: (the deploy log's path on the relay, its end) — None from an
        agent older than the request."""
        await self.users.require_superadmin(actor_user_id)
        relay = await self._require_managed(relay_id)
        reply = await self._call(relay, "update-log", timeout=60.0)
        if unknown_request(reply):
            return None
        raw = reply.payload.get("update_log")
        data: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
        if not reply.ok:
            raise RelayAgentError(f"relay: {reply.error}", key="relay_update_log_missing",
                                  params={"error": reply.error[:300]})
        return str(data.get("log") or "")[:200], str(data.get("text") or "")

    async def _filter_off(self, relay: Relay) -> str:
        """The rollback of step 1: «restored», or why the dead-man does it."""
        try:
            reply = await self._call(relay, "input-filter off", timeout=300.0)
        except ServiceError as exc:
            logger.warning("Relay %s: input-filter off failed: %s", relay.name, exc)
            return "deadman"
        return "restored" if reply.ok else "deadman"

    async def _harden_ssh(self, actor_user_id: int, relay_id: int, step: Callable[[str, str], Awaitable[None]]) -> None:
        """Step 2: ``ssh-port-set port=54321`` (phase 1), then :meth:`finish_ssh_port` on
        54321. Rolled back with ``ssh-port-set port=22`` (phase 1 cancelled)."""
        await step("ssh_set", "run")
        try:
            await self.set_ssh_port(actor_user_id, relay_id, port=HARDEN_SSH_PORT)
        except ServiceError:
            await step("ssh_set", "fail")
            raise
        since = _phase1_since(await self._require(relay_id), HARDEN_SSH_PORT)
        if since is None:
            # The status after the set was not kept (a health call ran next to it): ask.
            with contextlib.suppress(ServiceError):
                await self.agent_status(actor_user_id, relay_id)
            since = _phase1_since(await self._require(relay_id), HARDEN_SSH_PORT)
        if since is None:
            rollback = await self._ssh_port_back(actor_user_id, relay_id)
            await step("ssh_set", "fail")
            raise _ssh_failed(rollback, "no phase 1 of the migration in the relay's status")
        await step("ssh_set", "ok")
        await step("ssh_finish", "run")
        try:
            await self.finish_ssh_port(actor_user_id, relay_id, port=HARDEN_SSH_PORT, since=since)
        except ServiceError as exc:
            rollback = await self._ssh_port_back(actor_user_id, relay_id)
            await step("ssh_finish", "fail")
            raise _ssh_failed(rollback, error_said(exc)) from exc
        await step("ssh_finish", "ok")

    async def _ssh_port_back(self, actor_user_id: int, relay_id: int) -> str:
        """The rollback of step 2: SSH_PORT=22 again, phase 1 cancelled (22 alone)."""
        relay = await self._require(relay_id)
        try:
            claimed = await self._claim(relay_id)
        except ServiceError as exc:
            return ServiceText(f"FAILED: {exc}"[:300], "failed_4", {"error": error_said(exc)})
        try:
            reply = await self._call(claimed, f"ssh-port-set port={HARDEN_FROM_PORT}", timeout=300.0)
        except ServiceError as exc:
            reply = AgentReply(255, {"ok": False, "error": error_said(exc)})
        finally:
            self._busy.discard(relay_id)
        await self._audit(actor_user_id, "relay_ssh_port_set", relay.id,
                          {"name": relay.name, "to": HARDEN_FROM_PORT, "rollback": True, "ok": reply.ok,
                           **({} if reply.ok else {"error": reply.error[:300]})})
        await self._status_after(actor_user_id, relay_id)
        return "restored" if reply.ok else ServiceText(f"FAILED: {reply.error}"[:300], "failed_4", {"error": reply.error})

    # ── the SSH port of a relay (docs/host-state.md#the-ssh-port) ──────────────

    async def finish_ssh_port(
        self, actor_user_id: int, relay_id: int, *, port: int, since: int,
        on_progress: Callable[[str, str], Awaitable[None]] | None = None,
    ) -> AgentReply:
        """«Подтвердить»: phase 2 of the relay's SSH port migration, proven by THIS call.

        The bot reaches the agent on the NEW port — directly, or through the hub with
        the new port opened in the jump line next to the old one — and the agent runs
        phase 2 only when its session came in on that port. A new port that does not
        answer from here fails the call before anything is closed. Afterwards the
        relay's row says the new port, the jump line opens it alone, and a TCP set
        the input filter now waits a confirmation for is confirmed by the same kind of
        NEW session (input-confirm)."""
        await self.users.require_superadmin(actor_user_id)
        if not 1 <= port <= 65535 or since <= 0:
            raise InvalidOperation("плохой порт", key="relay_ssh_port_bad", params={"value": str(port)})

        async def step(name: str, state: str) -> None:
            if on_progress is not None:
                await on_progress(name, state)

        relay = await self._claim(relay_id)
        agent = relay.agent
        assert agent is not None
        request = f"ssh-port-finish port={port} since={since}"
        # Everything after the claim runs inside the try: a progress callback that
        # raises (or a cancellation) must not leave the relay «busy» for good.
        try:
            await step("probe", "run")
            if agent_uninstalled(agent):
                raise RelayAgentError("relay уже снят с хоста", key="relay_agent_uninstalled")
            client = self._require_client()
            via = None
            if await self._behind(relay):
                hosts = await self._jump_hosts(relay)
                via = await self._jump_to(hosts[0], (agent.ssh_host.lower(), port))
            reply = await _agent_call(
                client, agent.ssh_host, port, request, alias=f"vpn-relay-{relay.id}", host_key=agent.host_key,
                timeout=300.0, via=via,
            )
            if reply.ok:
                async with self._lock:
                    await self.relays.update_agent_ssh_port(relay.id, port, now=self.clock.now(), updated_by=actor_user_id)
        finally:
            self._busy.discard(relay.id)
        await self._audit(
            actor_user_id, "relay_ssh_port_finished", relay.id,
            {"name": relay.name, "from": agent.ssh_port, "to": port, "since": since, "ok": reply.ok,
             **({} if reply.ok else {"error": reply.error[:300]})},
        )
        if not reply.ok:
            await step("probe" if reply.returncode in (2, 255) else "phase2", "fail")
        self._require_ok(reply, relay)
        await step("probe", "ok")
        await step("phase2", "ok")
        await step("jump", "run")
        await self.sync_jumps_quietly()
        await step("jump", "ok")
        await step("filter", "run")
        await self._status_after(actor_user_id, relay.id)
        await step("filter", "ok")
        return reply

    async def keep_ssh_port(self, actor_user_id: int, relay_id: int, *, since: int, keep: bool = True) -> AgentReply:
        """«Оставить»: the relay holds phase 1 (both ports, no phase 2 on any proof);
        ``keep=False`` — «Вернуться к переезду»: it waits for proof again."""
        await self.users.require_superadmin(actor_user_id)
        relay = await self._require_managed(relay_id)
        request = f"ssh-port-{'keep' if keep else 'resume'} since={since}"
        reply = await self._call(relay, request, timeout=120.0)
        await self._audit(actor_user_id, "relay_ssh_port_kept" if keep else "relay_ssh_port_resumed", relay.id,
                          {"name": relay.name, "since": since, "ok": reply.ok,
                           **({} if reply.ok else {"error": reply.error[:300]})})
        self._require_ok(reply, relay)
        await self._status_after(actor_user_id, relay.id)
        return reply

    async def set_ssh_port(self, actor_user_id: int, relay_id: int, *, port: int) -> AgentReply:
        """«Сменить порт»: SSH_PORT=<port> on the relay and phase 1 right away (both
        ports listen) — no deploy. The old port closes later, on «Подтвердить»."""
        await self.users.require_superadmin(actor_user_id)
        relay = await self._require_managed(relay_id)
        agent = relay.agent
        assert agent is not None
        if not 1 <= port <= 65535 or port == agent.ssh_port or port in agent.tcp_ports:
            raise InvalidOperation("плохой порт", key="relay_ssh_port_bad", params={"value": str(port)})
        claimed = await self._claim(relay_id)
        try:
            reply = await self._call(claimed, f"ssh-port-set port={port}", timeout=300.0)
        finally:
            self._busy.discard(relay_id)
        await self._audit(actor_user_id, "relay_ssh_port_set", relay.id,
                          {"name": relay.name, "from": agent.ssh_port, "to": port, "ok": reply.ok,
                           **({} if reply.ok else {"error": reply.error[:300]})})
        self._require_ok(reply, relay)
        await self._status_after(actor_user_id, relay.id)
        return reply

    async def _status_after(self, actor_user_id: int | None, relay_id: int) -> None:
        """A fresh status (a NEW session: it confirms a pending input filter), kept."""
        relay = await self._require(relay_id)
        try:
            status = await self._call(relay, "status")
            if status.ok:
                status = await self._confirm_if_pending(actor_user_id, relay, status)
                await self._record_status(relay, status)
        except ServiceError:
            logger.info("Relay %s: status after the SSH port change not received", relay.name)

    # ── helpers ───────────────────────────────────────────────────────────────

    async def _require(self, relay_id: int) -> Relay:
        relay = await self.relays.get_by_id(relay_id)
        if relay is None:
            raise NotFound("Relay не найден", key="err_relay_not_found")
        return relay

    async def _require_managed(self, relay_id: int) -> Relay:
        relay = await self._require(relay_id)
        if relay.agent is None:
            raise NotFound("у relay нет агента", key="relay_agent_not_managed")
        return relay

    def _require_settings(self) -> Settings:
        if self.settings is None:
            raise ServiceError("relay-агенты не подключены", key="relay_agent_unavailable")
        return self.settings

    def _require_keys(self) -> RelayKeyStore:
        self._require_settings()
        if self.keys is None:
            raise ServiceError("relay-агенты не подключены", key="relay_agent_unavailable")
        return self.keys

    def _require_client(self) -> RelayAgentClient:
        self._require_settings()
        if self.client is None:
            raise ServiceError("relay-агенты не подключены", key="relay_agent_unavailable")
        return self.client

    def _require_jump_keys(self) -> RelayKeyStore:
        jump_keys: RelayKeyStore | None = getattr(self._require_client(), "jump_keys", None)
        if jump_keys is None:
            raise ServiceError("jump-ключ не подключён", key="relay_agent_unavailable")
        return jump_keys

    async def _refuse_carrier(self, relay: Relay) -> None:
        """The relay the DNS names point at is not deleted, uninstalled or detached: every
        client of a name reaches the main server through it, and its own key usage counts
        none of them. The names go back to main, or to the next spare, first."""
        view = await self.relays.failover()
        if (view.mode_on and view.acting == relay.id) or relay_ipv4(relay) in view.held:
            raise InvalidOperation("на relay указывают DNS-имена", key="relay_carries_names", params={"name": relay.name})

    def _ensure_idle(self, relay: Relay) -> None:
        if relay.id in self._busy:
            raise InvalidOperation("relay занят", key="relay_busy", params={"name": relay.name})

    async def _claim(self, relay_id: int) -> Relay:
        """Mark a relay with an agent busy for one long agent call (released by the caller)."""
        async with self._lock:
            relay = await self._require_managed(relay_id)
            self._ensure_idle(relay)
            self._busy.add(relay.id)
            return relay

    async def _uninstall(self, actor_user_id: int, relay: Relay) -> None:
        """``uninstall`` on the relay, then mark it (an interrupted delete/detach resumes)."""
        claimed = await self._claim(relay.id)
        agent = claimed.agent
        assert agent is not None
        try:
            reply = await self._call(claimed, "uninstall", timeout=360.0)
            if reply.ok:
                # The bot's key is no longer authorized there; the row stays marked
                # until the delete/detach that asked for this has finished. Written
                # while still busy, so the health loop cannot overwrite the mark.
                async with self._lock:
                    await self.relays.record_agent_status(
                        claimed.id, {**(agent.last_status or {}), UNINSTALLED_KEY: self.clock.now()},
                        now=self.clock.now(), agent_version=agent.agent_version,
                    )
                    await self.refresh_catalog()
        finally:
            self._busy.discard(claimed.id)
        await self._audit(actor_user_id, "relay_agent_uninstall", claimed.id,
                          {"name": claimed.name, "ok": reply.ok, **({} if reply.ok else {"error": reply.error[:300]})})
        self._require_ok(reply)

    async def _call(
        self, relay: Relay, request: str, *, timeout: float | None = 120.0, stdin: str | None = None,
        through_hub: bool = False,
    ) -> AgentReply:
        agent = relay.agent
        if agent is None:
            raise NotFound("у relay нет агента", key="relay_agent_not_managed")
        if agent_uninstalled(agent) and request != "uninstall":
            raise RelayAgentError("relay уже снят с хоста", key="relay_agent_uninstalled")
        client = self._require_client()

        async def ask(via: JumpHost | None) -> AgentReply:
            return await _agent_call(
                client, agent.ssh_host, agent.ssh_port, request, alias=f"vpn-relay-{relay.id}",
                host_key=agent.host_key, timeout=timeout, via=via, stdin=stdin,
            )

        if not through_hub and not await self._behind(relay):
            return await ask(None)
        extra = (agent.ssh_host.lower(), agent.ssh_port) if through_hub else None
        try:
            return await self._through(relay, ask, extra=extra)
        except ServiceError as exc:
            if through_hub or relay.via_hub or exc.key not in _JUMP_NEXT_KEYS | {"relay_hub_route_no_hub"}:
                raise
            # No external relay lets the call pass and nothing was asked of this one yet. The
            # names being at a spare does not mean main cannot reach it: with every external
            # relay dead only this way tells that main is back (services/fallback_auto.py).
            try:
                return await ask(None)
            except RelaySshError:
                raise exc from None

    # ── through an external relay («hub» in the names below) ──────────────────

    async def _behind(self, relay: Relay) -> bool:
        """The bot reaches this relay's agent through an external one now."""
        return self.behind_hub(relay, mode_on=await self.relays.fallback_mode_on())

    def behind_hub(self, relay: Relay, *, mode_on: bool) -> bool:
        """«Через hub» on the card, or the DNS names are at a spare — main is cut off from
        Russia then — and the relay is not known to stand abroad."""
        return (
            relay.agent is not None
            and not agent_uninstalled(relay.agent)
            and (relay.via_hub or (mode_on and not relay.external))
        )

    async def route_info(self, relay: Relay) -> RouteInfo:
        """How calls to *relay*'s agent go right now (its card says so)."""
        if not await self._behind(relay):
            return RouteInfo(via_hub=False)
        hosts = await self._jump_hosts(relay, need=False)
        return RouteInfo(via_hub=True, reason="flag" if relay.via_hub else "mode", hub=hosts[0] if hosts else None)

    async def jump_hosts(self) -> list[Relay]:
        """The external relays the bot can go through to another one, the one to try first."""
        return await self._jump_hosts(need=False)

    async def _jump_hosts(self, relay: Relay | None = None, *, need: bool = True) -> list[Relay]:
        """The external relays a call to *relay* can go through, the one to try first: the
        spare in use, then the admin's order, those that look dead last. Not one that is
        itself reached through another. *need*: refused when there is none."""
        hosts = [r for r in spare_order(await self.relays.list_all(), await self.relays.failover())
                 if not r.via_hub and (relay is None or r.id != relay.id)]
        if not hosts and need:
            raise RelaySshError("нет внешнего relay для пути через hub", key="relay_hub_route_no_hub")
        return sorted(hosts, key=lambda r: self.looks_dead(r.id))

    async def _through(
        self, relay: Relay, ask: Callable[[JumpHost | None], Awaitable[AgentReply]], *, extra: tuple[str, int] | None,
    ) -> AgentReply:
        """*ask* through the first external relay that lets the call pass: one that cannot be
        reached, or does not reach the relay, gives way to the next (nothing was asked of the
        relay then). One whose jump line is not what the bot last wrote (installed anew,
        edited by hand) gets it again, once."""
        first: ServiceError | None = None
        hosts = await self._jump_hosts(relay)
        begin = next((i for i, host in enumerate(hosts) if host.id == self._hops.get(relay.id)), 0)
        if begin >= JUMP_TRIES:
            hosts = hosts[begin:] + hosts[:begin]
        for host in hosts[:JUMP_TRIES]:
            for force in (False, True):
                try:
                    reply = await ask(await self._jump_to(host, extra, force=force))
                    self._hops[relay.id] = host.id
                    return reply
                except ServiceError as exc:
                    if exc.key not in _JUMP_NEXT_KEYS:
                        raise
                    first = first or exc
                    if exc.key not in _JUMP_RESYNC_KEYS:
                        break
                    logger.info("Relay %s: %s refused the forward — %s", relay.name, host.name,
                                "rewriting its jump line" if not force else "again")
        if len(hosts) > JUMP_TRIES:
            self._hops[relay.id] = hosts[JUMP_TRIES].id   # the next call begins where this one ended
        assert first is not None
        raise first

    async def _jump_to(self, host: Relay, extra: tuple[str, int] | None = None, *, force: bool = False) -> JumpHost:
        assert host.agent is not None
        opens = await self.jump_opens(extra)
        async with self._jump_lock:
            await self._sync_jump(None, host, opens, force=force)
        return JumpHost(
            host=host.agent.ssh_host,
            port=host.agent.ssh_port,
            alias=f"vpn-relay-{host.id}",
            host_key=host.agent.host_key,
            opens=frozenset(opens),
        )

    async def jump_opens(self, extra: tuple[str, int] | None = None) -> tuple[tuple[str, int], ...]:
        """``ssh_host:ssh_port`` of every relay a call may have to go through another one to
        (+ *extra*), sorted: those behind the hub now, and while the failover is in use every
        relay in Russia — the line is there before main is cut off, not after."""
        view = await self.relays.failover()
        opens = {
            (relay.agent.ssh_host.lower(), relay.agent.ssh_port)
            for relay in await self.relays.list_all()
            if relay.agent is not None and (
                self.behind_hub(relay, mode_on=view.mode_on)
                or (view.in_use and relay.internal and not agent_uninstalled(relay.agent)))
        }
        opens |= self._jump_pairing
        if extra is not None:
            opens.add(extra)
        return tuple(sorted(opens))

    async def _sync_jump(
        self, actor_user_id: int | None, host: Relay, opens: tuple[tuple[str, int], ...], *, force: bool,
    ) -> None:
        """*host*'s jump line opens exactly *opens* (under the jump lock). No agent call when
        the line is already what the bot last wrote, unless *force*, and none to take a line
        away where there is none."""
        public = self._require_jump_keys().ensure()
        written = self._jump_written.get(host.id)
        if not force and written == (public, opens):
            return
        assert host.agent is not None
        if not force and not opens and written is None and not (host.agent.last_status or {}).get("jump"):
            return
        reply = self._require_ok(await self._call(host, jump_request(public, opens), timeout=60.0), host)
        self._jump_written[host.id] = (public, opens)
        result = reply.payload.get("jump")
        changed = bool(result.get("changed")) if isinstance(result, dict) else False
        if changed or actor_user_id is not None:
            await self._audit(
                actor_user_id, "relay_hub_jump_synced", host.id,
                {"hub": host.name, "open": [f"{name}:{port}" for name, port in opens], "changed": changed},
            )

    async def sync_jumps(self, actor_user_id: int | None = None, *, force: bool = False) -> JumpSync:
        """The jump line of EVERY external relay, one after another; one that does not answer
        does not keep the others from theirs (a call through it writes it then)."""
        opens = await self.jump_opens()
        done: list[Relay] = []
        error: ServiceError | None = None
        async with self._jump_lock:
            for host in await self._jump_hosts(need=False):
                try:
                    await self._sync_jump(actor_user_id, host, opens, force=force)
                    done.append(host)
                except ServiceError as exc:
                    logger.warning("Relay %s: its jump line was not written: %s", host.name, exc)
                    error = error or exc
        for relay in await self.managed_relays():
            if not relay.external or relay.via_hub:
                await self._drop_jump(relay)
        return JumpSync(opens=opens, hubs=tuple(done), error=error)

    async def _drop_jump(self, relay: Relay) -> None:
        """No call goes through this relay (any more): its line goes, asked for once."""
        assert relay.agent is not None
        written = self._jump_written.get(relay.id)
        reported = (relay.agent.last_status or {}).get("jump")
        has = bool(written[1]) if written is not None else isinstance(reported, dict) and bool(reported.get("open"))
        if not has:
            return
        try:
            public = self._require_jump_keys().ensure()
            self._require_ok(await self._call(relay, jump_request(public, ()), timeout=60.0), relay)
        except ServiceError as exc:
            logger.warning("Relay %s: its jump line was not removed: %s", relay.name, exc)
            return
        self._jump_written[relay.id] = (public, ())
        await self._audit(None, "relay_hub_jump_synced", relay.id, {"hub": relay.name, "open": [], "changed": True})

    async def sync_jumps_quietly(self) -> None:
        """:meth:`sync_jumps` where a failure must not undo what was done (logged)."""
        if getattr(self.client, "jump_keys", None) is None:
            return
        try:
            await self.sync_jumps()
        except ServiceError as exc:
            logger.warning("The jump lines were not written: %s", exc)

    async def set_via_hub(self, actor_user_id: int, relay_id: int, on: bool) -> ViaHubResult:
        """«Через hub»: the bot always reaches this relay's agent through an external one."""
        await self.users.require_superadmin(actor_user_id)
        async with self._lock:
            relay = await self._require_managed(relay_id)
            if on:
                await self._jump_hosts(relay)  # refused when there is none
            if relay.via_hub == on:
                return ViaHubResult(relay=relay)
            await self.relays.set_via_hub(relay.id, on, now=self.clock.now(), updated_by=actor_user_id)
            await self.refresh_catalog()
            after = await self._require(relay.id)
        await self._audit(actor_user_id, "relay_via_hub_changed", relay.id, {"name": relay.name, "via_hub": on})
        try:
            error = (await self.sync_jumps(actor_user_id)).error
        except ServiceError as exc:
            error = exc
        return ViaHubResult(relay=after, sync_error=error)

    async def _checks_through(
        self, ssh_host: str, ssh_port: int, alias: str, host_key: str, via: JumpHost
    ) -> CheckResult:
        """A pairing behind the hub: this server cannot probe the relay, so the relay's
        own ``vpn-relay-apply check`` (TCP to its upstream on every forwarded port,
        TLS) — asked through the hub with the key the hello just learned."""
        client = self._require_client()
        reply = await client.call(ssh_host, ssh_port, "status", alias=alias, host_key=host_key, timeout=150.0, via=via)
        return CheckResult(tcp=reply.ok and own_check_healthy(reply.payload), udp=None, via_hub=True)

    # ── the input filter ──────────────────────────────────────────────────────

    async def confirm_input(self, actor_user_id: int, relay_id: int) -> AgentReply:
        """«Подтвердить входной фильтр»: ``input-confirm`` from a NEW ssh session of
        the bot's (through the hub when the relay is behind it)."""
        await self.users.require_superadmin(actor_user_id)
        relay = await self._require_managed(relay_id)
        reply = await self._input_confirm(actor_user_id, relay, auto=False)
        self._require_ok(reply, relay)
        try:
            status = await self._call(relay, "status")
            if status.ok:
                await self._record_status(relay, status)
        except ServiceError:
            logger.info("Relay %s: status after input-confirm not received", relay.name)
        return reply

    async def _input_confirm(self, actor_user_id: int | None, relay: Relay, *, auto: bool) -> AgentReply:
        reply = await self._call(relay, "input-confirm", timeout=90.0)
        await self._audit(
            actor_user_id, "relay_input_confirmed", relay.id,
            {"name": relay.name, "ok": reply.ok, "auto": auto,
             **({"input_status": reply.payload.get("input_status")} if reply.ok else {"error": reply.error[:300]})},
        )
        return reply

    async def _confirm_if_pending(self, actor_user_id: int | None, relay: Relay, status: AgentReply) -> AgentReply:
        """*status* — or, when its input filter waits for a confirmation, the same
        answer after ``input-confirm`` (its ``input_status`` the new one). A failed
        confirmation is logged and audited; the status stays as it was."""
        if not input_pending(status.payload):
            return status
        try:
            confirmed = await self._input_confirm(actor_user_id, relay, auto=True)
        except ServiceError as exc:
            logger.warning("Relay %s: input-confirm failed: %s", relay.name, exc)
            return status
        if not confirmed.ok:
            logger.warning("Relay %s: input-confirm refused: %s", relay.name, confirmed.error)
            return status
        payload = {**status.payload, "input_status": confirmed.payload.get("input_status") or status.payload.get("input_status")}
        return replace(status, payload=payload)

    async def _record_status(self, relay: Relay, reply: AgentReply) -> bool:
        """:meth:`_record_answer`, then every :attr:`status_listeners` with the answer
        (the SSH port monitor asks a superadmin when the relay is in phase 1 of a
        migration). A listener that fails is logged; the answer is kept anyway."""
        recorded = await self._record_answer(relay, reply)
        if recorded:
            await self._tell_listeners(relay, reply.payload)
        return recorded

    async def _tell_listeners(self, relay: Relay, payload: Mapping[str, Any]) -> None:
        for listener in self.status_listeners:
            try:
                await listener(relay, payload)
            except Exception as exc:  # a listener never breaks the health loop
                logger.warning("Relay %s: a status listener failed: %s: %s", relay.name, type(exc).__name__, exc)

    async def _record_answer(self, relay: Relay, reply: AgentReply) -> bool:
        """Keep a ``status`` answer on the relay's row — only if it still describes it.

        The request may have started before an agent call that changes the row: under
        the lock, the answer is dropped while an agent call runs on the relay, or
        when the relay meanwhile lost its agent, got another one or was uninstalled
        (the repository refuses to erase that mark too).
        """
        async with self._lock:
            current = await self.relays.get_by_id(relay.id)
            if (
                relay.id in self._busy
                or current is None
                or current.agent is None
                or relay.agent is None
                or agent_uninstalled(current.agent)
                or current.agent.host_key != relay.agent.host_key
            ):
                return False
            status = _slim(reply.payload)
            # A status that left the relay before a fresh check of its packages was kept
            # (record_packages) must not bring the old summary back.
            kept = (current.agent.last_status or {}).get("packages")
            if (packages := newer_packages(kept, status.get("packages"))) is not None:
                status["packages"] = packages
            return await self.relays.record_agent_status(
                relay.id, status, now=self.clock.now(), agent_version=str(reply.payload.get("agent", ""))
            )

    @staticmethod
    def _require_ok(reply: AgentReply, relay: Relay | None = None) -> AgentReply:
        if not reply.ok:
            if no_personal_key(reply):
                # ssh-port-set / ssh-port-finish without a key of a person's (agent 9+).
                raise RelayAgentError("нет личного ключа", key="relay_no_personal_key",
                                      params={"name": relay.name if relay is not None else "relay"})
            if relay is not None and unknown_request(reply):
                # An agent from before the request existed (input-confirm, jump): update it.
                raise RelayAgentError(
                    "агент relay устарел", key="relay_agent_outdated", params={"name": relay.name}
                )
            raise RelayAgentError(
                f"relay: {reply.error}", key="relay_agent_refused", params={"error": reply.error[:300]}
            )
        return reply

    @staticmethod
    def _parse_target(value: str) -> str:
        try:
            return parse_target_host(value)
        except PairingCodeError as exc:
            raise InvalidOperation(str(exc), key="relay_pair_bad_target", params={"value": value}) from exc

    async def _expire(self) -> None:
        await self.relays.expire_pairings(before=int(self._now()) - COMPLETION_GRACE_SECONDS, now=self.clock.now())
        # A learned key waits for the operator only while its pairing is pending: one
        # left behind by an expired or closed code goes with it (the dict stays bounded).
        for pairing_id in list(self._probes):
            pairing = await self.relays.get_pairing(pairing_id)
            if pairing is None or pairing.state != "pending":
                self._probes.pop(pairing_id, None)

    async def _pending(self, pairing_id: int) -> RelayPairing:
        await self._expire()
        pairing = await self.relays.get_pairing(pairing_id)
        if pairing is None or pairing.state != "pending" or not pairing.token:
            raise NotFound("pairing не найден или закрыт", key="relay_pair_not_pending")
        return pairing

    async def _attach_target(self, pairing: RelayPairing) -> Relay:
        if pairing.relay_id is None:
            raise NotFound("Relay не найден", key="err_relay_not_found")
        relay = await self._require(pairing.relay_id)
        if relay.agent is not None:
            raise InvalidOperation("у relay уже есть агент", key="relay_agent_already", params={"name": relay.name})
        return relay

    async def _same_server(self, relay: Relay, ssh_host: str) -> bool:
        """The SSH address is this relay: its host, inside its source IPs, or the
        address its host resolves to."""
        if ssh_host == relay.host.lower():
            return True
        ssh_ips = await self._resolve(ssh_host)
        if any(_covers(relay.source_ips, ip) for ip in ssh_ips):
            return True
        return bool(set(ssh_ips) & set(await self._resolve(relay.host)))

    def _render(self, pairing: RelayPairing) -> IssuedPairing:
        keys = self._require_keys()
        if self.source_root is None:
            raise ServiceError("relay-агенты не подключены", key="relay_agent_unavailable")
        code = encode_pairing_code(
            PairingCode(
                target_host=pairing.target_host,
                tcp_ports=pairing.tcp_ports,
                udp_ports=pairing.udp_ports,
                main_pubkey=keys.public_key(),
                token=pairing.token,
                exp=pairing.expires_at,
            )
        )
        return IssuedPairing(pairing=pairing, code=code, command=relay_command(code, installer_source(self.source_root)))

    @staticmethod
    def _expect_pairing(payload: Mapping[str, Any], pairing: RelayPairing) -> None:
        if payload.get("protocol") != PROTOCOL:
            raise RelayAgentError(
                "несовместимая версия агента", key="relay_agent_protocol", params={"value": payload.get("protocol")}
            )
        got = (payload.get("target_host"), tuple(payload.get("tcp") or ()), tuple(payload.get("udp") or ()))
        want = (pairing.target_host, pairing.tcp_ports, pairing.udp_ports)
        if got != want:
            raise RelayAgentError(
                "relay настроен не по этому коду", key="relay_agent_mismatch",
                params={"got": f"{got[0]} {format_ports(got[1])}/{format_ports(got[2])}"},
            )

    async def _source_ips(self, host: str, payload: Mapping[str, Any]) -> list[str]:
        """What this server sees relayed traffic come from: the relay's address(es)
        and the source address it reports for the upstream, when that is public."""
        found = set(await self._resolve(host))
        egress = payload.get("egress")
        src = egress.get("src") if isinstance(egress, dict) else None
        if isinstance(src, str) and validators.ipv4_address(src) is not None and routable(src):
            found.add(src)
        if not found:
            raise InvalidOperation("не удалось определить адрес relay", key="relay_pair_no_source", params={"value": host})
        return _sort_ips(found)

    async def _free_label(self, name: str) -> str:
        for candidate in (validators.DEFAULT_RELAY_LABEL, name[:16], f"{name[:15]}_"):
            if await self.relays.get_by_label(candidate) is None:
                return candidate
        return f"r{int(self._now()) % 100000}"

    async def _ensure_name_free(self, name: str) -> None:
        if await self.relays.get_by_name(name) is not None:
            raise InvalidOperation(f"relay {name!r} уже есть", key="err_relay_name_taken", params={"value": name})
        if await self.relays.name_used_by_keys(name):
            raise InvalidOperation(
                f"имя {name!r} уже носят ключи", key="err_relay_name_used_by_keys", params={"value": name}
            )

    async def _audit(
        self, actor_user_id: int | None, action: str, relay_id: int | None, details: dict[str, object], *,
        on_audited: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        await self.audit.write_best_effort(
            actor_user_id=actor_user_id,
            action=action,
            entity_type=AuditEntityType.RELAY,
            entity_id=relay_id,
            details=details,
        )
        if on_audited is not None:
            await on_audited()
