"""«↩️ Откатить версию» — the wizard's `rollback` mode (scripts/wizard/vpn-bot-wizard-rollback).

The helper is a wrapper around deploy.sh's version rollback (ROLLBACK_LIST / ROLLBACK_ARCHIVE,
docs/version-rollback.md): here deploy.sh and redeploy.sh are a stub that prints what the
real ones print, and the helper runs through the launcher's contract on a fake root.

* The list: every deploy backup with its revision, time and schemas; a backup whose DB goes
  back says so (the time records would be lost from); a plan with no archive lists only.
* A picked backup: the facts again, `CHECK=1 ROLLBACK_ARCHIVE=…` — the plan names the data
  loss and its exact time; a backup deploy.sh refuses fails the plan.
* apply runs only what the plan showed: the archive's sha256 and HEAD must not have moved.
* verify needs ROLLBACK OK, the planned revision and the bot running; a ROLLBACK REPORT is
  rolled_back (deploy.sh put the version that ran back).
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from test_wizard_helpers import Host

pytestmark = pytest.mark.timeout(120)

HEAD = "c" * 40
OLD_SAME = "a" * 40   # the schema of HEAD: the DB is kept
OLD_LOWER = "b" * 40  # a lower schema: the DB goes back
KEEP = "backup-ccccccc-20261121T100000"
RESTORE = "backup-ccccccc-20261120T100000"
LEGACY = "backup-ddddddd-20261001T090000"

LIST = f"""[rollback:head sha={HEAD} live_schema=48]
[rollback:backup name={KEEP}.tar.gz created=2026-11-21T10:00:00Z sha={OLD_SAME} source=meta db_schema=48 code_schema=48 live_schema=48 eligible=yes db=keep reason=ok bytes=100]
[rollback:backup name={RESTORE}.tar.gz created=2026-11-20T10:00:00Z sha={OLD_LOWER} source=meta db_schema=47 code_schema=47 live_schema=48 eligible=yes db=restore reason=ok bytes=100]
[rollback:backup name={LEGACY}.tar.gz created=2026-10-01T09:00:00Z sha=- source=none db_schema=46 code_schema=- live_schema=48 eligible=no db=- reason=unknown_version bytes=100]
"""


@pytest.fixture
def host(tmp_path: Path) -> Host:
    h = Host(tmp_path)
    (h.bin.parent / "list").write_text(LIST, encoding="utf-8")
    h.stub("git", rf'''
case "$*" in
  *"rev-parse HEAD"*) cat "$SD/head" 2>/dev/null || echo {HEAD} ;;
  *"log -1 --format=%s {OLD_SAME}"*) echo "fix: the same schema" ;;
  *"log -1 --format=%s {OLD_LOWER}"*) echo "feat: before the migration" ;;
esac
''')
    # deploy.sh (ROLLBACK_LIST) and redeploy.sh (CHECK / the rollback) through `bash`.
    h.stub("bash", r'''
echo "env: LIST=${ROLLBACK_LIST:-} CHECK=${CHECK:-} ARCHIVE=${ROLLBACK_ARCHIVE:-} ATTACH=${REDEPLOY_ATTACH:-}" >> "$CALLS"
case "$1" in
  */deploy.sh) cat "$SD/list"; exit "$(cat "$SD/list-rc" 2>/dev/null || echo 0)" ;;
esac
if [ "${CHECK:-}" = 1 ]; then
  if [ -f "$SD/check-refuse" ]; then
    echo "[deploy][FAIL] version rollback refused: the schema mismatch; nothing was changed"
    echo "[deploy:result failed step=fetch reason=preflight]"; exit 1
  fi
  printf '%s\n' "[deploy:step 2/4 fetch]" "[deploy:skip tests] a version rollback" "[deploy:step 4/4 checks]" \
    "===== ROLLBACK PLAN =====" "  running          : ccccccc (schema 48)" \
    "  !! DATA LOSS     : every record written after 2026-11-20T10:00:00Z is gone" "=========================" \
    "[deploy:result ok]"
  exit 0
fi
case "$(cat "$SD/outcome" 2>/dev/null || echo ok)" in
  ok) printf '%s\n' "[deploy:step 5/8 backup]" "[deploy:step 7/8 restart]" "===== ROLLBACK OK =====" \
        "  rolled back      : cccc -> bbbb" "=======================" "[deploy:result ok]"
      cat "$SD/after-head" > "$SD/head" 2>/dev/null || true ;;
  failed) printf '%s\n' "[deploy:step 7/8 restart]" "[deploy][WARN] vpn-bot did not become active within 60s" \
        "[deploy][WARN] ROLLBACK: restoring PREV_SHA=cccc" "===== ROLLBACK REPORT =====" "  - start vpn-bot: rc=0" \
        "===========================" "[deploy:result failed step=restart reason=rolled_back]"; exit 1 ;;
esac
''')
    return h


def finished(events: list[dict[str, Any]]) -> dict[str, Any]:
    """The phase that ran last (a plan and its execute share the run's status file)."""
    done = [e for e in events if e["event"] == "finished"]
    assert done, events
    return done[-1]


def _archive(host: Host, name: str, data: bytes = b"archive") -> Path:
    path = host.file(f"/var/backups/vpn-bot/{name}.tar.gz")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _plan(host: Host, run_id: int, archive: str = "") -> list[dict[str, Any]]:
    host.launcher("run", "--mode", "rollback", "--run", str(run_id), "--phase", "plan", "--param", f"archive={archive}")
    return host.events(run_id)


def _execute(host: Host, run_id: int, archive: str) -> list[dict[str, Any]]:
    host.launcher("run", "--mode", "rollback", "--run", str(run_id), "--phase", "execute", "--param", f"archive={archive}")
    return host.events(run_id)


def _env_calls(host: Host) -> list[str]:
    return [c for c in host.calls.read_text().splitlines() if c.startswith("env:")]


# --------------------------------------------------------------------------- #
# The list
# --------------------------------------------------------------------------- #
def test_a_plan_without_an_archive_lists_the_backups_and_changes_nothing(host: Host) -> None:
    events = _plan(host, 1)
    assert finished(events)["outcome"] == "planned"
    (listing,) = [e for e in events if e["event"] == "backups"]
    by_name = {b["name"]: b for b in listing["backups"]}
    assert list(by_name) == [KEEP, RESTORE, LEGACY], "newest first, as deploy.sh listed them"
    assert by_name[KEEP] == {
        "name": KEEP, "created": "2026-11-21T10:00:00Z", "version": "aaaaaaa", "subject": "fix: the same schema",
        "db_schema": 48, "code_schema": 48, "live_schema": 48, "eligible": True, "db": "keep", "reason": "ok",
        "source": "meta",
    }
    assert by_name[RESTORE]["db"] == "restore" and by_name[RESTORE]["eligible"] is True
    assert by_name[LEGACY]["eligible"] is False and by_name[LEGACY]["reason"] == "unknown_version"
    assert by_name[LEGACY]["version"] == ""
    plan = [e for e in events if e["event"] == "plan"][-1]
    assert plan["noop"] is True and plan["listing"] is True
    assert "DB back to 2026-11-20T10:00:00Z — newer records are lost" in plan["text"]
    assert "DB kept" in plan["text"]
    assert _env_calls(host) == ["env: LIST=1 CHECK= ARCHIVE= ATTACH="], "only the read-only list ran"


def test_a_failed_list_fails_the_plan(host: Host) -> None:
    (host.bin.parent / "list").write_text("[deploy][FAIL] run as root\n", encoding="utf-8")
    (host.bin.parent / "list-rc").write_text("1", encoding="utf-8")
    events = _plan(host, 2)
    assert finished(events)["outcome"] == "failed"
    assert "the list of deploy backups failed" in [e for e in events if e["event"] == "plan"][-1]["text"]


# --------------------------------------------------------------------------- #
# A picked backup: the plan, the data-loss warning
# --------------------------------------------------------------------------- #
def test_a_backup_whose_db_goes_back_warns_of_the_data_loss_with_its_time(host: Host) -> None:
    path = _archive(host, RESTORE)
    events = _plan(host, 3, RESTORE)
    assert finished(events)["outcome"] == "planned"
    plan = [e for e in events if e["event"] == "plan"][-1]
    assert plan["noop"] is False and plan["db"] == "restore"
    assert plan["data_loss_since"] == "2026-11-20T10:00:00Z"
    assert plan["schema_from"] == 48 and plan["schema_to"] == 47
    assert plan["version"] == "bbbbbbb" and plan["subject"] == "feat: before the migration"
    assert "ROLLBACK PLAN" in plan["text"] and "DATA LOSS" in plan["text"]
    assert _env_calls(host)[-1] == f"env: LIST= CHECK=1 ARCHIVE={RESTORE}.tar.gz ATTACH=pipe"
    saved = json.loads(host.file("/var/lib/vpn-bot-wizard/3.rollback-plan.json").read_text())
    assert saved == {"archive": RESTORE, "head": HEAD, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                     "target": OLD_LOWER}


def test_a_backup_that_keeps_the_db_has_no_data_loss(host: Host) -> None:
    _archive(host, KEEP)
    plan = [e for e in _plan(host, 4, KEEP) if e["event"] == "plan"][-1]
    assert plan["db"] == "keep" and plan["data_loss_since"] == ""


@pytest.mark.parametrize("archive", [LEGACY, "backup-eeeeeee-20260101T000000"])
def test_a_backup_that_cannot_be_taken_fails_the_plan_before_any_check(host: Host, archive: str) -> None:
    events = _plan(host, 5, archive)
    assert finished(events)["outcome"] == "failed"
    plan = [e for e in events if e["event"] == "plan"][-1]
    assert plan["refused"] in ("unknown_version", "not in /var/backups/vpn-bot (rotated away?)")
    assert not any("CHECK=1" in c for c in _env_calls(host))


def test_deploy_sh_refusing_the_rollback_fails_the_plan_with_its_cause(host: Host) -> None:
    _archive(host, RESTORE)
    (host.bin.parent / "check-refuse").write_text("1", encoding="utf-8")
    events = _plan(host, 6, RESTORE)
    assert finished(events)["outcome"] == "failed"
    plan = [e for e in events if e["event"] == "plan"][-1]
    assert plan["reason"] == "preflight" and "schema mismatch" in plan["text"]


@pytest.mark.parametrize("archive", ["backup-CCCCCCC-20261120T100000", "backup-ccccccc-20261120", "../../etc/x",
                                     "backup-" + "c" * 17 + "-20261120T100000"])
def test_the_archive_parameter_is_typed(host: Host, archive: str) -> None:
    result = host.launcher("launch", "--mode", "rollback", "--run", "7", "--phase", "plan", "--param", f"archive={archive}")
    assert result.returncode == 2
    assert host.calls_of("systemd-run") == []


# --------------------------------------------------------------------------- #
# apply / verify / rollback
# --------------------------------------------------------------------------- #
def test_the_rollback_runs_what_the_plan_showed_and_verifies_it(host: Host) -> None:
    _archive(host, RESTORE)
    assert finished(_plan(host, 10, RESTORE))["outcome"] == "planned"
    (host.bin.parent / "after-head").write_text(OLD_LOWER + "\n", encoding="utf-8")
    events = _execute(host, 10, RESTORE)
    assert finished(events)["outcome"] == "succeeded"
    assert _env_calls(host)[-1] == f"env: LIST= CHECK= ARCHIVE={RESTORE}.tar.gz ATTACH=pipe"
    result = [e for e in events if e["event"] == "result"][-1]
    assert result["verdict"] == "rollback_ok" and "ROLLBACK OK" in result["text"]
    assert [e for e in events if e["event"] == "deploy"], "the deploy's steps streamed for the bot"


def test_verify_refuses_another_revision_than_the_plans(host: Host) -> None:
    _archive(host, RESTORE)
    _plan(host, 11, RESTORE)
    (host.bin.parent / "after-head").write_text("f" * 40 + "\n", encoding="utf-8")
    events = _execute(host, 11, RESTORE)
    steps = [(e["step"], e["state"]) for e in events if e["event"] == "step"]
    assert ("verify", "fail") in steps


@pytest.mark.parametrize("move", ["archive", "head", "gone"])
def test_apply_refuses_when_the_host_moved_since_the_plan(host: Host, move: str) -> None:
    path = _archive(host, RESTORE)
    _plan(host, 12, RESTORE)
    if move == "archive":
        path.write_bytes(b"another archive")
    elif move == "head":
        (host.bin.parent / "head").write_text("e" * 40 + "\n", encoding="utf-8")
    else:
        path.unlink()
    events = _execute(host, 12, RESTORE)
    assert finished(events)["outcome"] == "failed"
    result = [e for e in events if e["event"] == "result"][0]
    assert result["verdict"] == "refused" and "nothing was rolled back" in result["text"]
    assert not any(c.startswith("env: LIST= CHECK= ") for c in _env_calls(host)), "redeploy.sh never ran"


def test_apply_without_a_plan_rolls_nothing_back(host: Host) -> None:
    _archive(host, RESTORE)
    events = _execute(host, 13, RESTORE)
    assert finished(events)["outcome"] == "failed"
    assert host.calls_of("bash") == []


def test_a_failed_rollback_that_deploy_sh_undid_is_rolled_back(host: Host) -> None:
    _archive(host, RESTORE)
    _plan(host, 14, RESTORE)
    (host.bin.parent / "outcome").write_text("failed", encoding="utf-8")
    events = _execute(host, 14, RESTORE)
    assert finished(events)["outcome"] == "rolled_back"
    result = [e for e in events if e["event"] == "result"][-1]
    assert result["verdict"] == "rolled_back" and result["reason"] == "rolled_back"
    assert result["fail_step"] == "restart"


def test_a_failed_rollback_with_the_bot_down_is_failed(host: Host) -> None:
    _archive(host, RESTORE)
    _plan(host, 15, RESTORE)
    (host.bin.parent / "outcome").write_text("failed", encoding="utf-8")
    (host.bin.parent / "bot-state").write_text("failed\n", encoding="utf-8")
    assert finished(_execute(host, 15, RESTORE))["outcome"] == "failed"


def test_the_helper_speaks_the_contract(host: Host) -> None:
    helper = "vpn-bot-wizard-rollback"
    assert host.helper(helper, "shell", "--run", "1").returncode == 2
    assert host.helper(helper, "plan").returncode == 2
    assert host.helper(helper, "plan", "--run", "1", "--param", "nope=1").returncode == 2
