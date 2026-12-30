#!/usr/bin/python3 -I
#
# backend-config-sync.py — reconcile the two CO-OWNED backend configs with the repo.
#
# WHY THIS EXISTS
#
# Three backend configs, three different ownership models. The third column is the
# whole reason this script is not just a `cp`:
#
#   /etc/hysteria/config.yaml          operator only    deploy/hysteria/install-config.sh
#                                                       copies it whole (the bot never
#                                                       writes this file — it writes DB
#                                                       rows, hy2_auth reads them live)
#   /usr/local/etc/xray/config.json    operator + BOT   this script
#   /etc/amnezia/amneziawg/awg0.conf   operator + BOT   this script (check only)
#
# The bot REWRITES the latter two on every key issue/revoke (adapters/xray_config.py
# via os.replace, adapters/awg_config.py via atomic_write_text). Copying a tracked
# file over either one would delete every live key. So the repo cannot ship an
# installable config for them — it ships a SKELETON, and this script reconciles the
# two owners' regions separately.
#
# WHO OWNS WHAT (the one definition; tests/test_backend_config_sync.py pins these
# against the adapters, so this file cannot silently drift from the writer)
#
#   xray  bot:      inbounds[*].settings.clients
#                   inbounds[*].streamSettings.realitySettings.shortIds
#                   outbounds[*].sendThrough   (freedom outbounds; re-asserted on
#                                               every write by apply_warp_send_through)
#         operator: everything else — log, dns, api, policy, routing, stats, the
#                   inbound skeletons (ports, REALITY keys, target, serverNames)
#
#   awg   bot:      each block delimited by
#                   `# vpn-bot peer start key_id=<N> ...` .. `# vpn-bot peer end key_id=<N>`
#         operator: the whole [Interface] section
#
# /etc/danted.conf is the third file of this kind, the other way round: the operator's
# whole file with ONE region of the repo's, the closed networks between two marker lines
# (deploy/danted.conf.example). `render-danted` prints the host's file with that region as
# the template has it, every other byte and the region's place unchanged; scripts/deploy.sh
# (render=danted) validates and installs it, scripts/vpn-bot-host-check compares with it.
#
# Placeholders (`<LIKE_THIS>`) in the skeleton match ANY live value, so no secret has
# to be in the repo for `check` to work.
#
# USAGE
#   python deploy/backend-config-sync.py check [--repo-root DIR]
#   python deploy/backend-config-sync.py install-xray [--dry-run] [--env PATH]
#   python deploy/backend-config-sync.py render-danted --config PATH [--template PATH]
#   python deploy/backend-config-sync.py --selftest
#
# EXIT CODES
#   0  no structural drift / installed / rendered / selftest passed
#   1  fail-closed: a precondition was not met (see stderr) — nothing written
#   2  usage error
#   3  structural drift found (`check` only) — nothing is ever written by `check`
#
# A backend that is not deployed at all (no live config file) is NOT drift: it is
# reported as absent and exits 0, the same policy as an `absent-ok` entry in
# deploy.sh's OUT_OF_REPO_HELPERS. A host running only Hysteria2 must not fail here.

from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

# PyYAML is NOT a dependency of this project — the bot never parses YAML, and Phase 1
# runs this script under the SYSTEM python3, not the venv. So the hysteria check is
# the one part of this tool that can be unavailable. It degrades to a loud SKIPPED
# line rather than an error: /etc/hysteria/config.yaml had no gate at all before this
# check existed, and turning a missing optional module into a failed deploy would be
# a regression. Install `python3-yaml` to arm it.
try:
    import yaml as _yaml
except ImportError:  # pragma: no cover - exercised by test monkeypatching, not by CI
    _yaml = None  # type: ignore[assignment]

ME = "backend-config-sync"

# install-xray: the locks every other writer of the live xray config takes, held from
# the read of the live file to its replacement — otherwise a key the bot issues in
# between is read before and overwritten after (lost). `.<name>.lock` is the bot's own
# ConfigFileLock in the api-root model (adapters/file_lock.py, next to the config);
# `.<name>.helper.lock` is the one vpn-bot-xray-apply holds over an install in the
# helper-nonroot model (deploy/helpers/README.md). Neither writer ever holds both, so
# taking both here cannot deadlock.
XRAY_LOCK_SUFFIXES = (".lock", ".helper.lock")
LOCK_WAIT_SECONDS = 10.0
LOCK_POLL_SECONDS = 0.1
# `xray run -test` parses one file; a minute means it hangs, not that it is slow.
XRAY_TEST_TIMEOUT_SECONDS = 60.0

# --- the bot-owned region definitions (pinned by tests against adapters/) ---------
AWG_MANAGED_START_PREFIX = "# vpn-bot peer start key_id="
AWG_MANAGED_END_PREFIX = "# vpn-bot peer end key_id="
FREEDOM_OUTBOUND_PROTOCOL = "freedom"
XRAY_BOT_OWNED_INBOUND_PATHS = (
    ("settings", "clients"),
    ("streamSettings", "realitySettings", "shortIds"),
)
XRAY_BOT_OWNED_OUTBOUND_KEYS = ("sendThrough",)

# A placeholder standing in for a whole value. Both repo conventions are accepted:
# `<UPPER_SNAKE>` (xray/awg skeletons) and `<lower-kebab>` (the hysteria config's
# `secret: "<random-secret>"`, whose spelling is pinned by install-config.sh and its
# tests). A live config can never hold a bare `<...>` token as a real value, so
# widening this cannot mask drift — it only stops a second convention from being
# compared as a literal and reported as drift on every host.
PLACEHOLDER_RE = re.compile(r"^<[A-Za-z0-9_-]+>$")
# Any placeholder, for values that only partly consist of one (AWG PostUp lines).
# Deliberately NOT widened: this one matches substrings, so a looser character class
# would start swallowing literal text that must stay asserted.
ANY_PLACEHOLDER_RE = re.compile(r"<[A-Z0-9_]+>")

# install-xray only: where a placeholder's real value comes from. Anything not
# listed here is resolved by PRESERVING the live file's value at the same path —
# which is the only possible source for a secret the repo must not hold, and for a
# port whose .env semantics are ambiguous.
PLACEHOLDER_ENV = {
    "<REALITY_SERVER_NAME>": "XRAY_SNI",
    "<XHTTP_PATH>": "XRAY_XHTTP_PATH",
}

# REALITY's serverNames: the skeleton's ONE placeholder item stands for the host's whole
# list. A domain change (docs/domain-change.md) keeps the old and the new names side by side
# for weeks (the grace); compared item by item, every deploy of that time would stop on
# "skeleton has 1 item(s), host has 2", and install-xray would collapse the list to XRAY_SNI
# — the old names' clients dead mid-grace. Any non-empty list of names matches; install-xray
# keeps the live list while XRAY_SNI is in it (the grace), else XRAY_SNI alone (.env is the
# intent: the operator changed the decoy).
XRAY_NAME_LIST_SUFFIX = ".streamSettings.realitySettings.serverNames"


def is_name_list(expected: Any, actual: Any, path: str) -> bool:
    """*path* is REALITY's serverNames, the skeleton holds one placeholder there and the
    host a non-empty list of non-empty strings."""
    return (
        path.endswith(XRAY_NAME_LIST_SUFFIX)
        and isinstance(expected, list) and len(expected) == 1
        and isinstance(expected[0], str) and bool(PLACEHOLDER_RE.match(expected[0]))
        and isinstance(actual, list) and bool(actual)
        and all(isinstance(name, str) and name for name in actual)
    )


# /etc/danted.conf: the markers around the repo's region, by their start — the rest of the
# line is a note that may change. Any other line that carries DANTED_MARK is a damaged one.
DANTED_MARK = b"vpn-bot: closed networks"
DANTED_START = b"# >>> " + DANTED_MARK
DANTED_END = b"# <<< " + DANTED_MARK
# The operator's first rule that lets a client out: `socks pass`, or `pass` as older configs
# spell it (danted 1.4 still reads both). `client pass` is about who may connect, not where to.
DANTED_PASS_RE = re.compile(rb"^\s*(?:socks\s+)?pass\b")
# A danted.conf is a few KB; a file beyond this is something else.
DANTED_MAX_BYTES = 1024 * 1024

DEFAULT_XRAY_CONF = "/usr/local/etc/xray/config.json"
DEFAULT_AWG_CONF = "/etc/amnezia/amneziawg/awg0.conf"
DEFAULT_HYSTERIA_CONF = "/etc/hysteria/config.yaml"


def warn(msg: str) -> None:
    print(f"[{ME}] WARN: {msg}", file=sys.stderr)


# --- the stop lines of the deploy gate (check --stops) -----------------------------
# A field whose value never appears in a report: the report reaches the deploy log and
# Telegram. The names, not the values: a REALITY key looks like any other identifier.
SECRET_FIELD_RE = re.compile(
    r"(?i)(password|passwd|secret|token|auth|private_?key|preshared_?key|shortids)$"
)
STOP_SIDE_LINES = 3
STOP_LINE_CHARS = 160


def shown(path: str, value: Any) -> str:
    """*value* as a report may print it: masked under a secret-named field or an item of one."""
    if SECRET_FIELD_RE.search(re.sub(r"(\[[^\]]*\])+$", "", path)):
        return "'***'"
    return repr(value)


class Stop:
    """One backend that differs, as deploy.sh reads it: a line `code|hash|file|host|repo`."""

    def __init__(self, code: str, path: Path, findings: list[str], live: Any, repo: Any) -> None:
        self.code, self.path, self.findings = code, path, findings
        # The structures the check compared: the bot's own regions (clients, shortIds, peers)
        # are already out of them, so a key issued since does not change the hash.
        both = json.dumps([live, repo], sort_keys=True, ensure_ascii=False, default=str)
        self.hash = hashlib.sha256(f"{code}\n{path}\n{both}".encode()).hexdigest()[:16]

    def sides(self) -> tuple[list[str], list[str]]:
        host: list[str] = []
        repo: list[str] = []
        for finding in self.findings:
            kind, _, rest = finding.partition(" ")
            rest = re.sub(r"^on host\s+", "", rest.strip())
            if kind == "MISSING":
                host.append(f"{rest}: —")
                repo.append(f"{rest}: +")
            elif kind == "EXTRA":
                host.append(f"{rest}: +")
                repo.append(f"{rest}: —")
            else:
                m = re.match(r"(?P<path>.+?): skeleton (?:has )?(?P<repo>.*?)(?:, host has | vs host )(?P<host>.*)$", rest)
                host.append(f"{m['path']}: {m['host']}" if m else rest)
                repo.append(f"{m['path']}: {m['repo']}" if m else rest)
        return [x[:STOP_LINE_CHARS] for x in host[:STOP_SIDE_LINES]], [x[:STOP_LINE_CHARS] for x in repo[:STOP_SIDE_LINES]]

    def line(self) -> str:
        sides = (json.dumps(x, ensure_ascii=False).replace("|", "\\u007c") for x in self.sides())
        return "|".join((self.code, self.hash, str(self.path), *sides))


STOPS: list[Stop] = []


def note_stop(code: str, path: Path, findings: list[str], live: Any, repo: Any) -> None:
    if findings:
        STOPS.append(Stop(code, path, findings, live, repo))


def die(msg: str, code: int = 1) -> None:
    print(f"[{ME}] FAIL: {msg}", file=sys.stderr)
    raise SystemExit(code)


@contextlib.contextmanager
def xray_writer_locks(live_path: Path) -> Iterator[None]:
    """Hold every lock another writer of `live_path` takes, or fail closed."""
    with contextlib.ExitStack() as stack:
        deadline = time.monotonic() + LOCK_WAIT_SECONDS
        for suffix in XRAY_LOCK_SUFFIXES:
            lock_path = live_path.with_name(f".{live_path.name}{suffix}")
            try:
                fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
            except OSError as exc:
                die(f"cannot open the writer lock {lock_path}: {exc} — nothing written")
            stack.callback(os.close, fd)
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        die(
                            f"the bot or a privileged helper is writing {live_path} (holds "
                            f"{lock_path}) — nothing written. Stop vpn-bot (docs/backend-config-sync.md) "
                            f"and retry."
                        )
                    time.sleep(LOCK_POLL_SECONDS)
        yield


def fsync_dir(path: Path) -> None:
    """Make a rename in `path` durable (a power cut must not bring back the old name)."""
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


# --- .env reading -----------------------------------------------------------------
def read_env(path: Path) -> dict[str, str]:
    """Parse KEY=value lines. A key must start at the first column, so a
    commented-out `# KEY=...` never matches (the leading '#' is not whitespace)."""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=(.*)$", raw)
        if not m:
            continue
        val = m.group(2).strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
            val = val[1:-1]
        values[m.group(1)] = val
    return values


# --- xray: strip the bot-owned region ---------------------------------------------
def strip_xray_bot_owned(config: dict[str, Any]) -> dict[str, Any]:
    """Return a deep copy with every bot-owned region emptied/removed, so what is
    left is exactly the operator's structure and can be compared."""
    cfg = json.loads(json.dumps(config))

    for inbound in cfg.get("inbounds", []) or []:
        if not isinstance(inbound, dict):
            continue
        for path in XRAY_BOT_OWNED_INBOUND_PATHS:
            node = inbound
            for key in path[:-1]:
                node = node.get(key) if isinstance(node, dict) else None
                if not isinstance(node, dict):
                    node = None
                    break
            if isinstance(node, dict) and path[-1] in node:
                node[path[-1]] = []

    for outbound in cfg.get("outbounds", []) or []:
        if not isinstance(outbound, dict):
            continue
        # ONLY freedom outbounds, matching apply_warp_send_through() exactly. Popping
        # sendThrough from every outbound would be a wider exclusion than the writer's
        # region, so a hand-set sendThrough on some other outbound — operator
        # structure the bot never touches — would stop being reported as drift.
        if outbound.get("protocol") != FREEDOM_OUTBOUND_PROTOCOL:
            continue
        for key in XRAY_BOT_OWNED_OUTBOUND_KEYS:
            outbound.pop(key, None)

    return cfg


def key_inbounds_by_tag(cfg: dict[str, Any]) -> dict[str, Any]:
    """inbounds are matched by tag, never by position — the order on the host is
    whatever history produced, and reordering is not drift."""
    out: dict[str, Any] = {}
    for index, inbound in enumerate(cfg.get("inbounds", []) or []):
        if not isinstance(inbound, dict):
            continue
        tag = inbound.get("tag") or f"<untagged #{index}>"
        out[str(tag)] = inbound
    return out


def key_outbounds(cfg: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for index, outbound in enumerate(cfg.get("outbounds", []) or []):
        if not isinstance(outbound, dict):
            continue
        tag = outbound.get("tag") or outbound.get("protocol") or f"<#{index}>"
        out[str(tag)] = outbound
    return out


# --- generic structural comparison ------------------------------------------------
def compare(expected: Any, actual: Any, path: str, findings: list[str]) -> None:
    """Compare a skeleton value against a live one. A placeholder matches anything.

    Reports three kinds of finding and nothing else: a key the skeleton has and the
    host lacks, a key the host has and the skeleton lacks, and a leaf whose value
    differs. Extra keys are reported because on these two files an unexplained extra
    key is how an out-of-band hand edit shows up.
    """
    if isinstance(expected, str) and PLACEHOLDER_RE.match(expected):
        return  # placeholder: any live value is acceptable

    if isinstance(expected, dict) and isinstance(actual, dict):
        for key in expected:
            if key not in actual:
                findings.append(f"MISSING on host   {path}.{key}")
            else:
                compare(expected[key], actual[key], f"{path}.{key}", findings)
        for key in actual:
            if key not in expected:
                findings.append(f"EXTRA on host     {path}.{key}")
        return

    if is_name_list(expected, actual, path):
        return  # REALITY serverNames: the host's list of names (XRAY_NAME_LIST_SUFFIX)

    if isinstance(expected, list) and isinstance(actual, list):
        if len(expected) != len(actual):
            findings.append(
                f"DIFFERS           {path}: skeleton has {len(expected)} item(s), host has {len(actual)}"
            )
            return
        # strict=True can never raise here — the length check above returned already.
        # It is the point: if that guard is ever removed, zip() fails loudly instead of
        # silently comparing a prefix and calling the missing items "no drift".
        for index, (exp_item, act_item) in enumerate(zip(expected, actual, strict=True)):
            compare(exp_item, act_item, f"{path}[{index}]", findings)
        return

    if type(expected) is not type(actual) or expected != actual:
        findings.append(f"DIFFERS           {path}: skeleton {shown(path, expected)} vs host {shown(path, actual)}")


def check_xray(skeleton_path: Path, live_path: Path) -> tuple[int, list[str]]:
    """Returns (drift_count, report_lines)."""
    lines: list[str] = []
    if not live_path.is_file():
        lines.append(f"  xray:  {live_path} absent — backend not deployed here, not drift")
        return 0, lines
    if not skeleton_path.is_file():
        die(f"skeleton missing: {skeleton_path}")

    try:
        live = json.loads(live_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        die(f"cannot read live xray config {live_path}: {exc}")
    try:
        skeleton = json.loads(skeleton_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        die(f"cannot read skeleton {skeleton_path}: {exc}")

    live_clean = strip_xray_bot_owned(live)
    skel_clean = strip_xray_bot_owned(skeleton)

    findings: list[str] = []

    # Top level, minus the two lists that need tag-matching.
    for key in sorted(set(skel_clean) | set(live_clean)):
        if key in ("inbounds", "outbounds"):
            continue
        if key not in live_clean:
            findings.append(f"MISSING on host   {key}")
        elif key not in skel_clean:
            findings.append(f"EXTRA on host     {key}")
        else:
            compare(skel_clean[key], live_clean[key], key, findings)

    skel_in, live_in = key_inbounds_by_tag(skel_clean), key_inbounds_by_tag(live_clean)
    for tag in sorted(set(skel_in) | set(live_in)):
        if tag not in live_in:
            findings.append(f"MISSING on host   inbounds[tag={tag}] (whole inbound)")
        elif tag not in skel_in:
            findings.append(f"EXTRA on host     inbounds[tag={tag}] (whole inbound)")
        else:
            compare(skel_in[tag], live_in[tag], f"inbounds[{tag}]", findings)

    skel_out, live_out = key_outbounds(skel_clean), key_outbounds(live_clean)
    for tag in sorted(set(skel_out) | set(live_out)):
        if tag not in live_out:
            findings.append(f"MISSING on host   outbounds[{tag}] (whole outbound)")
        elif tag not in skel_out:
            findings.append(f"EXTRA on host     outbounds[{tag}] (whole outbound)")
        else:
            compare(skel_out[tag], live_out[tag], f"outbounds[{tag}]", findings)

    # Census of the bot-owned region: never drift, but the operator wants the number.
    census = []
    for tag, inbound in sorted(key_inbounds_by_tag(live).items()):
        settings = inbound.get("settings")
        clients = settings.get("clients") if isinstance(settings, dict) else None
        if isinstance(clients, list):
            census.append(f"{tag}={len(clients)}")
    lines.append(
        f"  xray:  {len(findings)} structural finding(s); bot-owned clients: "
        + (", ".join(census) if census else "none")
    )
    lines.extend(f"    {f}" for f in findings)
    note_stop("config_xray", live_path, findings, live_clean, skel_clean)
    return len(findings), lines


# --- awg --------------------------------------------------------------------------
def parse_awg_interface(text: str) -> dict[str, str]:
    """Key/value pairs of the [Interface] section only. Comments and every [Peer]
    section are ignored — peers are runtime state, not structure."""
    values: dict[str, str] = {}
    in_interface = False
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            in_interface = line.lower() == "[interface]"
            continue
        if not in_interface or "=" not in line:
            continue
        key, _, val = line.partition("=")
        values[key.strip()] = val.strip()
    return values


def count_awg_peers(text: str) -> tuple[int, int]:
    """(total [Peer] sections, how many carry a vpn-bot managed marker)."""
    total = 0
    managed = 0
    pending_marker = False
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith(AWG_MANAGED_START_PREFIX):
            pending_marker = True
            continue
        if line == "[Peer]":
            total += 1
            if pending_marker:
                managed += 1
            pending_marker = False
            continue
        if line and not line.startswith("#"):
            pending_marker = False
    return total, managed


def check_awg(example_path: Path, live_path: Path) -> tuple[int, list[str]]:
    lines: list[str] = []
    if not live_path.is_file():
        lines.append(f"  awg:   {live_path} absent — backend not deployed here, not drift")
        return 0, lines
    if not example_path.is_file():
        die(f"example missing: {example_path}")

    try:
        live_text = live_path.read_text(encoding="utf-8")
    except OSError as exc:
        die(f"cannot read live awg config {live_path}: {exc}")
    example_text = example_path.read_text(encoding="utf-8")

    expected = parse_awg_interface(example_text)
    actual = parse_awg_interface(live_text)
    findings: list[str] = []
    for key in expected:
        if key not in actual:
            findings.append(f"MISSING on host   [Interface].{key}")
            continue
        pattern = expected[key]
        if ANY_PLACEHOLDER_RE.search(pattern):
            # Partly-literal value (e.g. PostUp): placeholders become wildcards, so
            # the literal skeleton around them is still asserted.
            regex = "".join(
                ".*" if ANY_PLACEHOLDER_RE.fullmatch(part) else re.escape(part)
                for part in re.split(r"(<[A-Z0-9_]+>)", pattern)
            )
            if not re.fullmatch(regex, actual[key]):
                findings.append(
                    f"DIFFERS           [Interface].{key}: host value does not match the skeleton shape"
                )
        elif expected[key] != actual[key]:
            findings.append(
                f"DIFFERS           [Interface].{key}: skeleton {shown(key, expected[key])} vs host {shown(key, actual[key])}"
            )
    for key in actual:
        if key not in expected:
            findings.append(f"EXTRA on host     [Interface].{key}")

    total, managed = count_awg_peers(live_text)
    unmanaged = total - managed
    lines.append(
        f"  awg:   {len(findings)} structural finding(s); peers: {total} total, "
        f"{managed} bot-managed, {unmanaged} hand-added"
    )
    lines.extend(f"    {f}" for f in findings)
    note_stop("config_awg", live_path, findings, actual, expected)
    if unmanaged:
        # Not drift — but a peer with no marker is invisible to the bot while still
        # holding an address out of AWG_NETWORK, so it must never pass silently.
        lines.append(
            f"    INFO: {unmanaged} [Peer] block(s) carry no vpn-bot marker — the bot "
            f"cannot see or revoke those, and their addresses are not reserved"
        )
    return len(findings), lines


def check_hysteria(repo_path: Path, live_path: Path) -> tuple[int, list[str]]:
    """Compare the live hysteria config against the tracked one.

    Unlike xray and awg this file is operator-owned END TO END: the bot manages
    Hysteria2 users over the HTTP auth service, never by editing this file. So there
    is no bot-owned region to exclude and nothing here is allowed to be "runtime
    state" — every key is compared, and the tracked file is a full config rather than
    a skeleton. That is also why the repair route is `install-config.sh` (a whole-file
    install) instead of a merge like install-xray.
    """
    lines: list[str] = []
    if not live_path.is_file():
        lines.append(f"  hy2:   {live_path} absent — backend not deployed here, not drift")
        return 0, lines
    if not repo_path.is_file():
        die(f"repo config missing: {repo_path}")
    if _yaml is None:
        lines.append(
            "  hy2:   SKIPPED — PyYAML is not importable by this python3, so the live "
            "config cannot be parsed. Install python3-yaml to arm this check."
        )
        return 0, lines

    try:
        live_text = live_path.read_text(encoding="utf-8")
    except OSError as exc:
        die(f"cannot read live hysteria config {live_path}: {exc}")
    try:
        actual = _yaml.safe_load(live_text)
        expected = _yaml.safe_load(repo_path.read_text(encoding="utf-8"))
    except _yaml.YAMLError as exc:
        # Fail closed, exactly like unparseable JSON: an unreadable data-plane config
        # is not drift to be waived, and hysteria-server will reject it too.
        die(f"cannot parse hysteria YAML: {exc}")
    if not isinstance(expected, dict):
        die(f"repo config {repo_path} did not parse as a YAML mapping")
    if not isinstance(actual, dict):
        die(f"live config {live_path} did not parse as a YAML mapping")

    findings: list[str] = []
    compare(expected, actual, "hy2", findings)

    masq = actual.get("masquerade")
    masq_type = masq.get("type") if isinstance(masq, dict) else None
    lines.append(f"  hy2:   {len(findings)} structural finding(s); masquerade type: {masq_type!r}")
    lines.extend(f"    {f}" for f in findings)
    note_stop("config_hysteria", live_path, findings, actual, expected)
    return len(findings), lines


# --- install-xray -----------------------------------------------------------------
def extract_bot_state(live: dict[str, Any]) -> dict[str, Any]:
    """Pull the bot-owned region out of the live config so it can be put back."""
    clients: dict[str, list[Any]] = {}
    short_ids: dict[str, list[Any]] = {}
    for tag, inbound in key_inbounds_by_tag(live).items():
        settings = inbound.get("settings")
        if isinstance(settings, dict) and isinstance(settings.get("clients"), list):
            clients[tag] = settings["clients"]
        reality = (inbound.get("streamSettings") or {}).get("realitySettings")
        if isinstance(reality, dict) and isinstance(reality.get("shortIds"), list):
            short_ids[tag] = reality["shortIds"]
    send_through = [
        ob.get("sendThrough")
        for ob in (live.get("outbounds") or [])
        if isinstance(ob, dict) and ob.get("protocol") == FREEDOM_OUTBOUND_PROTOCOL
    ]
    return {"clients": clients, "shortIds": short_ids, "sendThrough": send_through}


def resolve_placeholders(
    node: Any, live_node: Any, env: dict[str, str], path: str, unresolved: list[str]
) -> Any:
    """Walk the skeleton, replacing every placeholder with a real value.

    Resolution order, and there is no third source: the mapped .env variable, then
    the live config's value at the SAME path. A placeholder that neither provides is
    collected in *unresolved* and makes the install fail closed — writing `<...>`
    into a load-bearing config would take the data plane down.
    """
    if isinstance(node, str) and PLACEHOLDER_RE.match(node):
        env_key = PLACEHOLDER_ENV.get(node)
        if env_key and env.get(env_key):
            return env[env_key]
        if live_node is not None and not (
            isinstance(live_node, str) and PLACEHOLDER_RE.match(live_node)
        ):
            return live_node
        unresolved.append(f"{node} at {path} (env {env_key or '—'}, no live value to preserve)")
        return node

    if isinstance(node, dict):
        live_dict = live_node if isinstance(live_node, dict) else {}
        return {
            key: resolve_placeholders(val, live_dict.get(key), env, f"{path}.{key}", unresolved)
            for key, val in node.items()
        }

    if is_name_list(node, live_node, path):
        # The live list whole while it holds XRAY_SNI (a domain change's grace keeps the old
        # names next to the new one); XRAY_SNI alone when the operator moved the decoy.
        sni = env.get(PLACEHOLDER_ENV[node[0]]) if node[0] in PLACEHOLDER_ENV else None
        if sni and sni not in live_node:
            return [sni]
        return list(live_node)

    if isinstance(node, list):
        live_list = live_node if isinstance(live_node, list) else []
        return [
            resolve_placeholders(
                item, live_list[index] if index < len(live_list) else None, env,
                f"{path}[{index}]", unresolved,
            )
            for index, item in enumerate(node)
        ]

    return node


def install_xray(
    skeleton_path: Path, live_path: Path, env_path: Path, *, dry_run: bool, xray_bin: str | None
) -> int:
    if dry_run:
        # Reads only; needs no lock (and, unprivileged, could not create one).
        return _install_xray(skeleton_path, live_path, env_path, dry_run=True, xray_bin=xray_bin)
    if not live_path.is_file():
        die(
            f"{live_path} does not exist. This subcommand MERGES the repo structure into a live "
            f"config; it cannot bootstrap one, because the REALITY private key exists only there. "
            f"For a fresh host, install the skeleton by hand and fill in the placeholders."
        )
    with xray_writer_locks(live_path):
        return _install_xray(skeleton_path, live_path, env_path, dry_run=False, xray_bin=xray_bin)


def _install_xray(
    skeleton_path: Path, live_path: Path, env_path: Path, *, dry_run: bool, xray_bin: str | None
) -> int:
    if not live_path.is_file():
        die(
            f"{live_path} does not exist. This subcommand MERGES the repo structure into a live "
            f"config; it cannot bootstrap one, because the REALITY private key exists only there. "
            f"For a fresh host, install the skeleton by hand and fill in the placeholders."
        )
    if not skeleton_path.is_file():
        die(f"skeleton missing: {skeleton_path}")

    try:
        live = json.loads(live_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        die(f"cannot read live xray config {live_path}: {exc}")
    skeleton = json.loads(skeleton_path.read_text(encoding="utf-8"))

    state = extract_bot_state(live)
    total_clients = sum(len(v) for v in state["clients"].values())
    if not state["clients"]:
        die(
            "the live config has no `settings.clients` list on any inbound. That is not a config "
            "this script should rewrite — refusing before touching anything."
        )

    env = read_env(env_path)
    unresolved: list[str] = []
    live_by_tag = key_inbounds_by_tag(live)
    merged = resolve_placeholders(skeleton, live, env, "$", unresolved)

    # Placeholders inside inbounds resolve against the live inbound with the SAME
    # TAG, not the same index — the walk above matched by position, so redo those.
    for index, inbound in enumerate(merged.get("inbounds", []) or []):
        tag = str(inbound.get("tag") or "")
        if tag in live_by_tag:
            merged["inbounds"][index] = resolve_placeholders(
                skeleton["inbounds"][index], live_by_tag[tag], env,
                f"$.inbounds[{tag}]", unresolved,
            )
    unresolved = sorted(set(unresolved))
    if unresolved:
        die(
            "unresolved placeholder(s) — nothing written:\n       "
            + "\n       ".join(unresolved)
        )

    # Put the bot-owned region back, matched by tag.
    for inbound in merged.get("inbounds", []) or []:
        tag = str(inbound.get("tag") or "")
        if tag in state["clients"]:
            inbound.setdefault("settings", {})["clients"] = state["clients"][tag]
        if tag in state["shortIds"]:
            reality = (inbound.get("streamSettings") or {}).get("realitySettings")
            if isinstance(reality, dict):
                reality["shortIds"] = state["shortIds"][tag]
    freedom_index = 0
    for outbound in merged.get("outbounds", []) or []:
        if outbound.get("protocol") != FREEDOM_OUTBOUND_PROTOCOL:
            continue
        if freedom_index < len(state["sendThrough"]):
            value = state["sendThrough"][freedom_index]
            if value:
                outbound["sendThrough"] = value
        freedom_index += 1

    content = json.dumps(merged, ensure_ascii=False, indent=2) + "\n"

    merged_clients = sum(
        len(ib.get("settings", {}).get("clients", []))
        for ib in merged.get("inbounds", [])
        if isinstance(ib, dict)
    )
    if merged_clients != total_clients:
        die(
            f"refusing to write: {total_clients} client(s) read from the live config but "
            f"{merged_clients} in the merged result. An inbound tag in the skeleton does not "
            f"match the host — reconcile the tags first."
        )

    if dry_run:
        print(content, end="")
        print(
            f"[{ME}] --dry-run: nothing written. Would preserve {total_clients} client(s) "
            f"across {len(state['clients'])} inbound(s).",
            file=sys.stderr,
        )
        return 0

    # Validate BEFORE replacing: a config xray rejects would take :443 down on the
    # next restart, and the bot's own writes would then fail on a file it cannot parse.
    stat = live_path.stat()
    tmp_dir = live_path.parent
    fd, tmp_name = tempfile.mkstemp(dir=tmp_dir, prefix=".backend-config-sync.", suffix=".json")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            # On disk before the rename: a power cut must leave the old config or the
            # new one, never an empty file under the live name.
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, stat.st_mode & 0o7777)
        try:
            os.chown(tmp_path, stat.st_uid, stat.st_gid)
        except PermissionError:
            warn("could not preserve owner/group (not root?) — check the installed file")

        if xray_bin:
            try:
                result = subprocess.run(
                    [xray_bin, "run", "-test", "-config", str(tmp_path)],
                    capture_output=True, text=True, check=False,
                    timeout=XRAY_TEST_TIMEOUT_SECONDS,
                )
            except subprocess.TimeoutExpired:
                die(
                    f"`xray run -test` did not finish in {XRAY_TEST_TIMEOUT_SECONDS:g}s — "
                    f"nothing written"
                )
            if result.returncode != 0:
                die(
                    "xray rejected the merged config — nothing written:\n"
                    + (result.stderr or result.stdout).strip()
                )
        else:
            die(
                "the `xray` binary was not found, so the merged config cannot be validated. "
                "Refusing to install an unvalidated config over a live one."
            )

        backup = live_path.with_suffix(live_path.suffix + ".pre-sync")
        shutil.copy2(live_path, backup)
        os.replace(tmp_path, live_path)
        tmp_path = None  # type: ignore[assignment]
        fsync_dir(live_path.parent)
    finally:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink()

    print(f"[{ME}] installed {live_path} (previous copy kept at {backup})")
    print(f"[{ME}] preserved {total_clients} client(s), {len(state['shortIds'])} shortIds list(s)")
    print(f"[{ME}] next: systemctl restart xray   # NOT done here — pick the window yourself")
    return 0


# --- danted -----------------------------------------------------------------------
def danted_region(lines: list[bytes], where: Path) -> tuple[int, int] | None:
    """The repo's region of a danted.conf as [first, last + 1), markers included; None
    without one. Anything but one start followed by one end is refused: what the deploy
    would replace then is a guess."""
    marks = [(i, line.strip()) for i, line in enumerate(lines) if DANTED_MARK in line]
    if not marks:
        return None
    if len(marks) != 2 or not marks[0][1].startswith(DANTED_START) or not marks[1][1].startswith(DANTED_END):
        numbers = ", ".join(str(i + 1) for i, _ in marks)
        die(f"{where}: the markers of the closed networks are damaged (line {numbers}) — it takes one "
            f"`{DANTED_START.decode()}` line and one `{DANTED_END.decode()}` line below it; nothing written")
    return marks[0][0], marks[1][0] + 1


def render_danted(template_path: Path, live_path: Path) -> bytes:
    """The host's danted.conf with the repo's region in place, every other byte as it is.

    The region keeps its place: the operator may have moved it below a rule of their own.
    Without one it goes right before the first rule that lets a client out — danted stops
    at the first match, so below that rule it would close nothing.
    """
    texts: list[list[bytes]] = []
    for path in (template_path, live_path):
        if path.is_symlink() or not path.is_file():
            die(f"{path} is not a regular file — nothing written")
        with path.open("rb") as handle:
            data = handle.read(DANTED_MAX_BYTES + 1)
        if len(data) > DANTED_MAX_BYTES:
            die(f"{path} is larger than {DANTED_MAX_BYTES} bytes, that is no danted.conf — nothing written")
        texts.append(data.splitlines(keepends=True))
    template, live = texts
    source = danted_region(template, template_path)
    if source is None:
        die(f"{template_path} has no closed networks between markers — nothing written")
    region = template[source[0]:source[1]]
    first_pass = next((i for i, line in enumerate(live) if DANTED_PASS_RE.match(line)), None)
    if first_pass is None:
        die(f"{live_path} has no `socks pass` rule to put the closed networks before — nothing written")
    start, end = danted_region(live, live_path) or (first_pass, first_pass)
    return b"".join(live[:start] + region + live[end:])


# --- selftest ---------------------------------------------------------------------
def selftest() -> int:
    live = {
        "inbounds": [
            {
                "tag": "vless-in",
                "port": 443,
                "settings": {"clients": [{"id": "a"}, {"id": "b"}], "decryption": "none"},
                "streamSettings": {
                    "realitySettings": {"shortIds": ["dead"], "privateKey": "SECRET", "target": "127.0.0.1:8443"}
                },
            }
        ],
        "outbounds": [{"protocol": "freedom", "sendThrough": "10.9.9.9"}],
    }
    stripped = strip_xray_bot_owned(live)
    assert stripped["inbounds"][0]["settings"]["clients"] == []
    assert stripped["inbounds"][0]["streamSettings"]["realitySettings"]["shortIds"] == []
    assert "sendThrough" not in stripped["outbounds"][0]
    assert live["inbounds"][0]["settings"]["clients"] != [], "input must not be mutated"

    findings: list[str] = []
    compare({"k": "<PLACEHOLDER>"}, {"k": "anything at all"}, "$", findings)
    assert findings == [], findings
    compare({"k": 1}, {"k": 2}, "$", findings)
    assert len(findings) == 1 and "DIFFERS" in findings[0], findings

    findings = []
    compare({"a": 1}, {"b": 1}, "$", findings)
    assert any("MISSING" in f for f in findings) and any("EXTRA" in f for f in findings), findings

    # bool must not compare equal to int 1 — a JSON true/1 mix-up is real drift
    findings = []
    compare({"k": True}, {"k": 1}, "$", findings)
    assert len(findings) == 1, findings

    iface = parse_awg_interface(
        "# c\n[Interface]\nPrivateKey = x\nJc = 4\n\n[Peer]\nPublicKey = y\n"
    )
    assert iface == {"PrivateKey": "x", "Jc": "4"}, iface

    total, managed = count_awg_peers(
        f"[Interface]\nPrivateKey = x\n\n{AWG_MANAGED_START_PREFIX}1 owner=2\n[Peer]\n"
        "PublicKey = a\n# vpn-bot peer end key_id=1\n\n[Peer]\nPublicKey = b\n"
    )
    assert (total, managed) == (2, 1), (total, managed)

    unresolved: list[str] = []
    out = resolve_placeholders(
        {"a": "<REALITY_SERVER_NAME>", "b": "<REALITY_PRIVATE_KEY>", "c": "<NOWHERE>"},
        {"b": "live-key"},
        {"XRAY_SNI": "example.invalid"},
        "$",
        unresolved,
    )
    assert out["a"] == "example.invalid" and out["b"] == "live-key", out
    assert len(unresolved) == 1 and "<NOWHERE>" in unresolved[0], unresolved

    print(f"[{ME}] selftest passed")
    return 0


# --- CLI --------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="backend-config-sync.py", add_help=True)
    parser.add_argument("--selftest", action="store_true", help="run internal checks and exit")
    sub = parser.add_subparsers(dest="cmd")

    repo_default = Path(__file__).resolve().parent.parent

    p_check = sub.add_parser("check", help="read-only structural drift report")
    p_check.add_argument("--repo-root", type=Path, default=repo_default)
    p_check.add_argument("--xray-config", type=Path, default=Path(DEFAULT_XRAY_CONF))
    p_check.add_argument("--awg-config", type=Path, default=Path(DEFAULT_AWG_CONF))
    p_check.add_argument("--hysteria-config", type=Path, default=Path(DEFAULT_HYSTERIA_CONF))
    p_check.add_argument("--stops", type=Path, default=None,
                         help="also write one `code|hash|file|host|repo` line per backend that differs (deploy.sh)")

    p_inst = sub.add_parser("install-xray", help="merge the repo structure into the live config")
    p_inst.add_argument("--repo-root", type=Path, default=repo_default)
    p_inst.add_argument("--xray-config", type=Path, default=Path(DEFAULT_XRAY_CONF))
    p_inst.add_argument("--env", type=Path, default=None)
    p_inst.add_argument("--dry-run", action="store_true")

    p_danted = sub.add_parser("render-danted", help="print the host's danted.conf with the repo's region in place")
    p_danted.add_argument("--template", type=Path, default=repo_default / "deploy" / "danted.conf.example")
    p_danted.add_argument("--config", type=Path, required=True)

    args = parser.parse_args(argv)
    if args.selftest:
        return selftest()
    if not args.cmd:
        parser.print_help(sys.stderr)
        return 2

    if args.cmd == "render-danted":
        sys.stdout.buffer.write(render_danted(args.template, args.config))
        return 0

    root = args.repo_root.resolve()
    skeleton = root / "deploy" / "xray" / "config.skeleton.json"

    if args.cmd == "check":
        example = root / "deploy" / "awg" / "awg0.conf.example"
        hy2_repo = root / "deploy" / "hysteria" / "config.yaml"
        print(f"[{ME}] structural drift, live host vs {root}")
        x_count, x_lines = check_xray(skeleton, args.xray_config)
        a_count, a_lines = check_awg(example, args.awg_config)
        h_count, h_lines = check_hysteria(hy2_repo, args.hysteria_config)
        for line in x_lines + a_lines + h_lines:
            print(line)
        if args.stops is not None:
            args.stops.write_text("".join(stop.line() + "\n" for stop in STOPS), encoding="utf-8")
        total = x_count + a_count + h_count
        if total:
            print(
                f"[{ME}] {total} structural finding(s). The bot-owned regions (xray clients/"
                f"shortIds/sendThrough, awg peers) were excluded and are never drift."
            )
            return 3
        print(f"[{ME}] no structural drift")
        return 0

    env_path = args.env or (root / ".env")
    return install_xray(
        skeleton, args.xray_config, env_path,
        dry_run=args.dry_run, xray_bin=shutil.which("xray"),
    )


if __name__ == "__main__":
    raise SystemExit(main())
