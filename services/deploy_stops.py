"""What stopped a deploy before any change, and what may be done about it (docs/drift.md).

scripts/deploy.sh prints ``[deploy:stop <code>] {...}`` for every finding of its checks
(docs/deployment.md «Stops»); the DEPLOY VERDICT block of the two callers hands them on as
``stops``. This module validates them — they come from another host or from a status file —
and says which of them the wizard's ``drift`` mode can bring to the repository
(:attr:`DeployStop.fixable`) and which one run of an update may leave as they are
(:attr:`DeployStop.keepable`).

What was left as it is is remembered by its hash, with the date (``schema_meta`` ``drift_kept``,
the last :data:`KEPT_MAX`): the screen says so when the same difference comes again. It is never a
permission — every update asks anew.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass

from services.wizard_modes import DRIFT_CODES
from utils.redact import redact_text

# deploy.sh's DEPLOY_STOP_CODES, in its order (tests/test_deploy_stops.py pins the two).
DEPLOY_STOP_CODES: tuple[str, ...] = (
    "not_root", "node_role", "deploy_args", "tools_missing", "app_dir", "tmp_files", "dirty_tree", "branch_held",
    "venv_missing", "disk_space", "repo_file", "log_dir", "env_optimize", "env_model", "env_ports", "model_switch",
    "nonroot_setup", "unit_invalid", "unit_hardening", "sudoers", "unit_drift", "hy2_auth_unit", "config_xray",
    "config_awg", "config_hysteria", "config_unreadable", "host_file", "host_mask", "host_file_legacy", "ssh_config",
    "ssh_port", "host_check", "host_beaten", "host_mismatch", "host_latent", "host_effect", "ufw_plan", "ufw_listener",
    "rollback_archive", "rollback_refused", "relay_release", "relay_ruleset", "relay_backup",
    "ci_pending", "ci_failed", "smoke", "db_migration", "other",
)
# What GitHub's CI said about the commit: `file` is the link to the run, `repo` the jobs that failed.
CI_CODES: frozenset[str] = frozenset({"ci_pending", "ci_failed"})
# About the new version itself: nothing on the server differs, and there is nothing to put right on it.
VERSION_CODES: frozenset[str] = CI_CODES | {"smoke", "db_migration"}
# What deploy.sh has a knob for: KEEP_KNOBS of scripts/wizard/vpn-bot-wizard-update.
KEEPABLE: frozenset[str] = frozenset({"config_xray", "config_awg", "config_hysteria", "unit_drift", "host_file_legacy"})
# The findings of the host invariants check (scripts/vpn-bot-host-check).
HOST_CODES: frozenset[str] = frozenset({"host_beaten", "host_mismatch", "host_latent", "host_effect"})
# The drop-in directories the drift helper moves a foreign file out of (its DROPINS).
DROPIN = re.compile(
    r"/etc/(?:ssh/sshd_config\.d|sysctl\.d|systemd/journald\.conf\.d|systemd/resolved\.conf\.d"
    r"|systemd/networkd\.conf\.d)/[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}\.conf"
)
MISMATCH_FAMILIES = ("sysctl", "unit", "masked")
MAX_STOPS = 12
MAX_SIDE = 3
MAX_SIDE_CHARS = 160
MAX_TEXT_CHARS = 300
KEPT_KEY = "drift_kept"
KEPT_MAX = 50

_FILE = re.compile(r"[^\x00-\x1f\x7f]{1,300}")
_HASH = re.compile(r"[0-9a-f]{16}")
_RUN_URL = re.compile(r"https://github\.com/[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}/actions/runs/[1-9][0-9]{0,17}")
_FIX_PATH = re.compile(r"/[A-Za-z0-9._@:+/-]{1,250}")  # the drift mode's `path` parameter


def fixable_finding(code: str, path: str, family: str) -> bool:
    """The drift mode has a fix for a finding of *code* about the file *path*. The helper checks
    again, against the registries of the new version."""
    if code not in DRIFT_CODES or not _FIX_PATH.fullmatch(path):
        return False
    if code == "host_beaten":
        # A row about a unit names the repository's own drop-in, not the file that wins.
        return family != "unit" and DROPIN.fullmatch(path) is not None
    if code == "host_mismatch":
        return family in MISMATCH_FAMILIES
    return True


@dataclass(frozen=True, slots=True)
class DeployStop:
    """One finding: its code, the file it is about, deploy.sh's own words (English), the hash of
    the difference and up to three lines of each side, already without secrets."""

    code: str
    file: str = ""
    hash: str = ""
    text: str = ""
    host: tuple[str, ...] = ()
    repo: tuple[str, ...] = ()

    @property
    def fixable(self) -> bool:
        return bool(self.hash) and fixable_finding(self.code, self.file, self.text.partition(" ")[0])

    @property
    def keepable(self) -> bool:
        return bool(self.hash) and self.code in KEEPABLE

    @property
    def run_url(self) -> str:
        """The link to CI's run, "" when *file* is not one."""
        return self.file if self.code in CI_CODES and _RUN_URL.fullmatch(self.file) else ""

    @property
    def accept(self) -> str:
        """How the update mode's `accept` names it."""
        return f"{self.code}:{self.hash}"


def _side(raw: object) -> tuple[str, ...]:
    if not isinstance(raw, list):
        return ()
    return tuple(redact_text(line)[:MAX_SIDE_CHARS] for line in raw[:MAX_SIDE] if isinstance(line, str) and line.strip())


def stops_from(raw: object) -> tuple[DeployStop, ...]:
    """``[{"code", "file", "hash", "text", "host", "repo"}, ...]`` → validated stops. A code this
    bot does not know (a newer deploy.sh) is «other»: its text still says what it is."""
    if not isinstance(raw, list):
        return ()
    found: list[DeployStop] = []
    for item in raw[:MAX_STOPS]:
        if not isinstance(item, Mapping):
            continue
        code, file, digest = item.get("code"), str(item.get("file") or ""), str(item.get("hash") or "")
        stop = DeployStop(
            code=code if isinstance(code, str) and code in DEPLOY_STOP_CODES else "other",
            file=file if _FILE.fullmatch(file) else "",
            hash=digest if _HASH.fullmatch(digest) else "",
            text=redact_text(" ".join(str(item.get("text") or "").split()))[:MAX_TEXT_CHARS],
            host=_side(item.get("host")),
            repo=_side(item.get("repo")),
        )
        if stop not in found:
            found.append(stop)
    return tuple(found)


def kept_from(raw: str | None) -> dict[str, str]:
    """What was left as it is: ``{"<code>:<hash>": the time it was}``."""
    try:
        data = json.loads(raw or "{}")
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): str(v) for k, v in data.items() if isinstance(v, str)}


def kept_with(raw: str | None, accept: str, now: str) -> str:
    """*raw* with the findings of *accept* left at *now*; the oldest beyond KEPT_MAX go."""
    kept = kept_from(raw)
    kept.update(dict.fromkeys((item for item in accept.split(",") if item), now))
    newest = sorted(kept.items(), key=lambda pair: pair[1])[-KEPT_MAX:]
    return json.dumps(dict(newest), sort_keys=True)
