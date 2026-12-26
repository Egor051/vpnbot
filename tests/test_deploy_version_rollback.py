"""deploy.sh's VERSION ROLLBACK (ROLLBACK_ARCHIVE / ROLLBACK_LIST, docs/version-rollback.md).

Driven through the DEPLOY_SELFTEST seam on a real git repository and real tar archives,
with sqlite3 as a stub over python's sqlite3 (hermetic: no CLI needed):

* every deploy backup gets a .meta (prev_sha, schema, created); the rotation takes it
  with its archive and removes an orphan one;
* the list: the revision a backup holds (its .meta, else HEAD in the reflog just BEFORE
  the archive's time — never the oldest entry instead), its schemas, and the verdict:
  a same-schema target keeps the DB, a lower one restores it (the backup's DB must be at
  exactly that schema), the running revision / a newer one / an unknown one are refused;
* ROLLBACK_ARCHIVE is a bare name of BACKUP_DIR (no path, no relay archive, no symlink);
* what the restore takes from the archive: the units, and the DB with the files that
  mirror it only when the DB goes back — never a config of a protocol removed since; it
  goes through the ONE extraction into / (restore_archive_into_root) with the member list;
* the plan names the data loss and the backup's time; Phase 2's order is the deploy's.
"""

from __future__ import annotations

import os
import sqlite3
import subprocess
import tarfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DEPLOY_SH = ROOT / "scripts" / "deploy.sh"
REDEPLOY_SH = ROOT / "scripts" / "redeploy.sh"

pytestmark = pytest.mark.timeout(120)

SQLITE_STUB = r'''#!/usr/bin/env python3
import sqlite3, sys
args = [a for a in sys.argv[1:]]
db = query = None
i = 0
while i < len(args):
    a = args[i]
    if a == "-cmd":
        i += 2
        continue
    if a.startswith("-"):
        i += 1
        continue
    if db is None:
        db = a
    else:
        query = a
    i += 1
try:
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    for row in conn.execute(query):
        print("|".join(str(v) for v in row))
except sqlite3.Error as exc:
    print(exc, file=sys.stderr)
    sys.exit(1)
'''


def _db(path: Path, schema: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    conn.execute("INSERT INTO schema_meta VALUES ('schema_version', ?)", (str(schema),))
    conn.commit()
    conn.close()


class Lab:
    """A checkout: A (schema 47) - B (47, another file) - C (48) = HEAD on main."""

    def __init__(self, tmp: Path, *, spaced: bool = False) -> None:
        self.tmp = tmp
        # Distinct reflog seconds between the commits: only the reflog test needs them.
        self.spaced = spaced
        self.repo = tmp / "repo"
        self.backups = tmp / "backups"
        self.stub = tmp / "stub"
        for d in (self.repo / "db", self.backups, self.stub):
            d.mkdir(parents=True)
        (self.stub / "sqlite3").write_text(SQLITE_STUB, encoding="utf-8")
        (self.stub / "sqlite3").chmod(0o755)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "DEPLOY_", "ROLLBACK_"))}
        self.env.update(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid", GIT_COMMITTER_NAME="t",
                        GIT_COMMITTER_EMAIL="t@example.invalid", GIT_CONFIG_NOSYSTEM="1", HOME=str(tmp),
                        PATH=f"{self.stub}:{os.environ['PATH']}", TZ="UTC")
        self.git("init", "-q", "-b", "main")
        self.a = self.commit(47, "A")
        self.b = self.commit(47, "B")
        self.c = self.commit(48, "C")
        self.db_path = tmp / "data" / "vpn.db"
        _db(self.db_path, 48)

    def git(self, *args: str) -> str:
        return subprocess.run(["git", *args], cwd=self.repo, env=self.env, capture_output=True, text=True,
                              check=True).stdout.strip()

    def commit(self, schema: int, name: str) -> str:
        (self.repo / "db" / "database.py").write_text(f"CURRENT_SCHEMA_VERSION = {schema}\n", encoding="utf-8")
        (self.repo / f"{name}.txt").write_text(name, encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", f"commit {name}")
        if self.spaced:
            time.sleep(1.1)
        return self.git("rev-parse", "HEAD")

    def archive(self, name: str, *, db_schema: int | None = 47, extra: dict[str, str] | None = None,
                meta: dict[str, str] | None = None, mtime: float | None = None) -> Path:
        stage = self.tmp / f"stage-{name}"
        stage.mkdir()
        unit = stage / "etc/systemd/system/vpn-bot.service"
        unit.parent.mkdir(parents=True)
        unit.write_text("[Service]\nUser=vpn-bot\n", encoding="utf-8")
        if db_schema is not None:
            _db(stage / str(self.db_path).lstrip("/"), db_schema)
        for path, text in (extra or {}).items():
            target = stage / path.lstrip("/")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        archive = self.backups / f"{name}.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            tar.add(stage, arcname=".")
        if meta is not None:
            (self.backups / f"{name}.meta").write_text("".join(f"{k}={v}\n" for k, v in meta.items()), encoding="utf-8")
        if mtime is not None:
            os.utime(archive, (mtime, mtime))
        return archive

    def run(self, body: str, **knobs: str) -> subprocess.CompletedProcess[str]:
        driver = self.tmp / "driver.sh"
        driver.write_text(
            "set -euo pipefail\nexport DEPLOY_SELFTEST=1\n"
            + "".join(f"export {k}={v!r}\n" for k, v in knobs.items())
            + f'source "{DEPLOY_SH}"\n'
            + f'BACKUP_DIR="{self.backups}"; DB_PATH="{self.db_path}"; WT=""; STAGE=""\n'
            + f"{body}\n",
            encoding="utf-8",
        )
        return subprocess.run(["bash", str(driver)], cwd=self.repo, env=self.env, capture_output=True, text=True)


@pytest.fixture
def lab(tmp_path: Path) -> Lab:
    return Lab(tmp_path)


def _meta(prev: str, schema: int, created: str = "2026-11-20T10:00:00Z") -> dict[str, str]:
    return {"version": "1", "kind": "deploy", "prev_sha": prev, "schema": str(schema), "target": "ccccccc",
            "created": created}


def _listed(proc: subprocess.CompletedProcess[str]) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for line in proc.stdout.splitlines():
        if line.startswith("[rollback:backup "):
            fields = dict(pair.split("=", 1) for pair in line[len("[rollback:backup "):-1].split(" "))
            out[fields["name"]] = fields
    return out


# --------------------------------------------------------------------------- #
# The list and the verdict
# --------------------------------------------------------------------------- #
def test_the_list_says_what_each_backup_holds_and_whether_it_may_be_taken(lab: Lab) -> None:
    lab.archive("backup-ccccccc-20261121T100000", db_schema=47, meta=_meta(lab.b, 47), mtime=time.time() - 10)
    lab.archive("backup-ccccccc-20261120T100000", db_schema=47, meta=_meta(lab.a, 47), mtime=time.time() - 20)
    lab.archive("backup-ccccccc-20261119T100000", db_schema=46, meta=_meta(lab.a, 46), mtime=time.time() - 30)
    lab.archive("backup-ccccccc-20261118T100000", meta=_meta(lab.c, 48), mtime=time.time() - 40)
    lab.archive("backup-relay-ccccccc-20261118T100000", meta=_meta(lab.a, 47), mtime=time.time() - 5)
    proc = lab.run("rollback_list")
    assert proc.returncode == 0, proc.stderr
    head = proc.stdout.splitlines()[0]
    assert head == f"[rollback:head sha={lab.c} live_schema=48]"
    listed = _listed(proc)
    assert list(listed) == [f"backup-ccccccc-2026112{d}T100000.tar.gz" for d in (1, 0)] + [
        "backup-ccccccc-20261119T100000.tar.gz", "backup-ccccccc-20261118T100000.tar.gz"], "newest first, no relay"
    b = listed["backup-ccccccc-20261121T100000.tar.gz"]
    assert (b["sha"], b["source"], b["code_schema"], b["db_schema"]) == (lab.b, "meta", "47", "47")
    assert (b["eligible"], b["db"], b["reason"]) == ("yes", "restore", "ok"), "47 < 48: the DB goes back"
    assert b["created"] == "2026-11-20T10:00:00Z", "the time the .meta says"
    mismatch = listed["backup-ccccccc-20261119T100000.tar.gz"]
    assert (mismatch["eligible"], mismatch["reason"]) == ("no", "schema_mismatch")
    current = listed["backup-ccccccc-20261118T100000.tar.gz"]
    assert (current["eligible"], current["reason"]) == ("no", "current")


def test_a_same_schema_target_keeps_the_database(lab: Lab) -> None:
    _db(lab.db_path.with_name("x.db"), 47)
    lab.db_path.unlink()
    _db(lab.db_path, 47)
    lab.git("checkout", "-q", "-B", "main", lab.b)  # HEAD = B (47), live 47
    lab.archive("backup-bbbbbbb-20261120T100000", meta=_meta(lab.a, 47))
    fields = _listed(lab.run("rollback_list"))["backup-bbbbbbb-20261120T100000.tar.gz"]
    assert (fields["eligible"], fields["db"]) == ("yes", "keep")


def test_a_target_ahead_or_with_a_newer_schema_is_refused(lab: Lab) -> None:
    lab.git("checkout", "-q", "-B", "main", lab.b)
    lab.archive("backup-ccccccc-20261120T100000", meta=_meta(lab.c, 48))
    fields = _listed(lab.run("rollback_list"))["backup-ccccccc-20261120T100000.tar.gz"]
    assert (fields["eligible"], fields["reason"]) == ("no", "not_older")


def test_a_backup_without_meta_takes_its_version_from_the_reflog_before_its_time(tmp_path: Path) -> None:
    # HEAD moved A -> B -> C a second apart; an archive named in the second after B's
    # commit holds B (the deploy's own checkout to C came after it).
    lab = Lab(tmp_path, spaced=True)
    stamp = int(lab.git("log", "-1", "--format=%ct", lab.b)) + 1
    name = "backup-ccccccc-" + time.strftime("%Y%m%dT%H%M%S", time.localtime(stamp))
    lab.archive(name, db_schema=47)
    fields = _listed(lab.run("rollback_list"))[f"{name}.tar.gz"]
    assert (fields["sha"], fields["source"], fields["db_schema"]) == (lab.b, "reflog", "47")


def test_a_backup_older_than_the_reflog_has_an_unknown_version_never_the_oldest_entry(lab: Lab) -> None:
    lab.archive("backup-ccccccc-20200101T000000", db_schema=47)
    fields = _listed(lab.run("rollback_list"))["backup-ccccccc-20200101T000000.tar.gz"]
    assert (fields["sha"], fields["source"], fields["eligible"], fields["reason"]) == ("-", "none", "no", "unknown_version")


# --------------------------------------------------------------------------- #
# .meta and the rotation
# --------------------------------------------------------------------------- #
def test_the_meta_is_written_private_and_rotated_with_its_archive(lab: Lab) -> None:
    now = time.time()
    for i, name in enumerate(("backup-aaaaaaa-20261101T000000", "backup-bbbbbbb-20261102T000000",
                              "backup-ccccccc-20261103T000000")):
        lab.archive(name, mtime=now - 100 + i)
    orphan = lab.backups / "backup-ddddddd-20261001T000000.meta"
    orphan.write_text("x", encoding="utf-8")
    proc = lab.run(
        f'for f in "$BACKUP_DIR"/backup-*.tar.gz; do backup_meta_write "$f" {lab.a} 47 deploy ccccccc; done\n'
        "rotate_backups\n", BACKUP_KEEP="2")
    assert proc.returncode == 0, proc.stderr
    left = sorted(p.name for p in lab.backups.iterdir())
    assert left == ["backup-bbbbbbb-20261102T000000.meta", "backup-bbbbbbb-20261102T000000.tar.gz",
                    "backup-ccccccc-20261103T000000.meta", "backup-ccccccc-20261103T000000.tar.gz"]
    meta = lab.backups / "backup-ccccccc-20261103T000000.meta"
    assert oct(meta.stat().st_mode & 0o777) == "0o600"
    text = meta.read_text(encoding="utf-8")
    assert f"prev_sha={lab.a}\n" in text and "schema=47\n" in text and "kind=deploy\n" in text
    assert "created=20" in text


def test_a_deploy_refused_as_busy_rotates_nothing(lab: Lab) -> None:
    """The rotation runs only under the deploy lock (audit Z08-013).

    A second deploy that dies "busy" used to rotate first — deleting the archive a
    running ROLLBACK_ARCHIVE restores from, which that rollback's own fresh backup had
    just pushed past BACKUP_KEEP.
    """
    now = time.time()
    names = ("backup-aaaaaaa-20261101T000000", "backup-bbbbbbb-20261102T000000",
             "backup-ccccccc-20261103T000000")
    for i, name in enumerate(names):
        lab.archive(name, mtime=now - 100 + i)
    lock = lab.tmp / "deploy.lock"
    proc = lab.run(
        "require_tools() { :; }\n"
        f'APP_DIR="{lab.repo}"; LOCK="{lock}"\n'
        # The running deploy holds the lock (another open file description: flock(2)
        # refuses it to this process's second one as it would to another process).
        'exec 9>"$LOCK"; flock -n 9\n'
        "relay_deploy\n",
        BACKUP_KEEP="1",
    )
    assert proc.returncode == 1, proc.stderr
    assert "another deploy already holds" in proc.stderr
    assert sorted(p.name for p in lab.backups.iterdir()) == sorted(f"{n}.tar.gz" for n in names)


def test_the_main_flow_rotates_only_under_the_lock() -> None:
    text = DEPLOY_SH.read_text(encoding="utf-8")
    main = text[text.index('if [[ "${DEPLOY_SELFTEST:-0}" == "1" ]]; then return 0'):]
    lock = main.index('flock -n "$LOCK_FD" || { DEPLOY_FAIL_REASON=busy; die "another deploy already holds ${LOCK}"; }')
    assert main.index("\nrotate_backups\n") > lock, "the start-of-deploy rotation must follow the flock"
    relay = text[text.index("\nrelay_deploy() {"):]
    relay = relay[: relay.index("\n}\n")]
    assert relay.index("  rotate_backups\n") > relay.index('flock -n "$LOCK_FD"')


def test_the_deploy_writes_the_meta_of_its_backup() -> None:
    text = DEPLOY_SH.read_text(encoding="utf-8")
    at = text.index('create_backup_archive "$ARCHIVE"\nlog "backup archive ${ARCHIVE}"')
    assert text.index('backup_meta_write "$ARCHIVE" "$PREV_SHA" "${SCHEMA_BEFORE:-}" deploy "$TAG"', at) \
        < text.index("arm_rollback                # from here, any failure triggers full rollback()", at)


# --------------------------------------------------------------------------- #
# ROLLBACK_ARCHIVE
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("name", ["../backup-ccccccc-20261120T100000.tar.gz", "/etc/passwd",
                                  "backup-relay-ccccccc-20261120T100000.tar.gz", "backup-ccccccc-20261120T100000",
                                  "backup-ccccccc-20261120T100000.tar.gz;id"])
def test_rollback_archive_is_a_bare_backup_name(lab: Lab, name: str) -> None:
    proc = lab.run("version_rollback_resolve", ROLLBACK_ARCHIVE=name)
    assert proc.returncode == 1 and "is not the name of a deploy backup" in proc.stderr
    assert "nothing was changed" in proc.stderr


def test_a_missing_or_linked_backup_is_refused(lab: Lab) -> None:
    proc = lab.run("version_rollback_resolve", ROLLBACK_ARCHIVE="backup-ccccccc-20261120T100000.tar.gz")
    assert proc.returncode == 1 and "no deploy backup" in proc.stderr
    real = lab.archive("backup-ccccccc-20261119T100000", meta=_meta(lab.a, 47))
    (lab.backups / "backup-ccccccc-20261120T100000.tar.gz").symlink_to(real)
    proc = lab.run("version_rollback_resolve", ROLLBACK_ARCHIVE="backup-ccccccc-20261120T100000.tar.gz")
    assert proc.returncode == 1 and "no deploy backup" in proc.stderr


def test_a_refused_verdict_stops_before_anything(lab: Lab) -> None:
    lab.archive("backup-ccccccc-20261120T100000", db_schema=46, meta=_meta(lab.a, 46))
    proc = lab.run("version_rollback_resolve", ROLLBACK_ARCHIVE="backup-ccccccc-20261120T100000.tar.gz")
    assert proc.returncode == 1
    assert "version rollback refused:" in proc.stderr and "the DB in this backup is at 46" in proc.stderr


def _members(lab: Lab, **knobs: str) -> list[str]:
    proc = lab.run(
        f'ENV_FILE=/opt/vpn-service/.env; XRAY_CONF=/usr/local/etc/xray/config.json; AWG_CONF=/etc/amnezia/amneziawg/awg0.conf\n'
        f'MTPROXY_DIR=/etc/mtproxy; UNINSTALL_MARKER_DIR="{lab.tmp}/uninstalled"\n'
        f'HY2_AUTH_UNIT_DST=/etc/systemd/system/vpnbot-hy2-auth.service; HYSTERIA2_ON="${{HY2:-no}}"\n'
        "version_rollback_resolve\nversion_rollback_members\n",
        ROLLBACK_ARCHIVE="backup-ccccccc-20261120T100000.tar.gz", **knobs)
    assert proc.returncode == 0, proc.stderr
    return [ln for ln in proc.stdout.splitlines() if ln.startswith("./")]


CONFIGS = {
    "/opt/vpn-service/.env": "BOT_TOKEN=x\n", "/usr/local/etc/xray/config.json": "{}",
    "/etc/amnezia/amneziawg/awg0.conf": "[Interface]\n", "/etc/mtproxy/secret": "x",
    "/etc/systemd/system/vpnbot-hy2-auth.service": "[Service]\n",
}


def test_a_db_that_goes_back_takes_its_mirrors_with_it(lab: Lab) -> None:
    lab.archive("backup-ccccccc-20261120T100000", meta=_meta(lab.a, 47), extra=CONFIGS)
    members = _members(lab)
    assert members == ["./etc/systemd/system/vpn-bot.service", f"./{str(lab.db_path).lstrip('/')}",
                       "./opt/vpn-service/.env", "./usr/local/etc/xray/config.json",
                       "./etc/amnezia/amneziawg/awg0.conf", "./etc/mtproxy"]
    assert "./etc/systemd/system/vpnbot-hy2-auth.service" not in members, "Hysteria2 is not on here"
    assert "./etc/systemd/system/vpnbot-hy2-auth.service" in _members(lab, HY2="yes")


def test_a_protocol_removed_since_does_not_get_its_config_back(lab: Lab) -> None:
    lab.archive("backup-ccccccc-20261120T100000", meta=_meta(lab.a, 47), extra=CONFIGS)
    (lab.tmp / "uninstalled").mkdir()
    (lab.tmp / "uninstalled" / "xray").write_text("", encoding="utf-8")
    (lab.tmp / "uninstalled" / "mtproto").write_text("", encoding="utf-8")
    members = _members(lab)
    assert "./usr/local/etc/xray/config.json" not in members and "./etc/mtproxy" not in members
    assert "./etc/amnezia/amneziawg/awg0.conf" in members


def test_a_kept_db_restores_only_the_units(lab: Lab) -> None:
    lab.db_path.unlink()
    _db(lab.db_path, 47)
    lab.git("checkout", "-q", "-B", "main", lab.b)
    lab.archive("backup-ccccccc-20261120T100000", meta=_meta(lab.a, 47), extra=CONFIGS)
    assert _members(lab) == ["./etc/systemd/system/vpn-bot.service"]


def test_the_restore_goes_through_the_one_extraction_and_checks_the_db(lab: Lab) -> None:
    lab.archive("backup-ccccccc-20261120T100000", meta=_meta(lab.a, 47))
    wal = Path(f"{lab.db_path}-wal")
    wal.write_text("x", encoding="utf-8")
    proc = lab.run(
        'restore_archive_into_root() { echo "EXTRACT $*"; }\n'
        'fix_db_perms() { echo FIXED; }\nassert_db_ownership() { echo "owner ok"; }\n'
        'assert_restore_permissions() { echo "canary ok"; }\n'
        'rollback_now() { echo "ROLLBACK: $1"; exit 42; }\n'
        "version_rollback_resolve\nversion_rollback_restore\n",
        ROLLBACK_ARCHIVE="backup-ccccccc-20261120T100000.tar.gz")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    (extract,) = [ln for ln in proc.stdout.splitlines() if ln.startswith("EXTRACT ")]
    assert extract == (f"EXTRACT {lab.backups}/backup-ccccccc-20261120T100000.tar.gz "
                       f"./etc/systemd/system/vpn-bot.service ./{str(lab.db_path).lstrip('/')}")
    assert "FIXED" in proc.stdout and "restored DB: owner ok" in proc.stdout and "canary ok" in proc.stdout
    assert not wal.exists(), "the live WAL never meets the restored DB"


def test_a_wrong_owner_after_the_restore_rolls_back(lab: Lab) -> None:
    lab.archive("backup-ccccccc-20261120T100000", meta=_meta(lab.a, 47))
    proc = lab.run(
        'restore_archive_into_root() { :; }\nfix_db_perms() { :; }\n'
        'assert_db_ownership() { echo "vpn.db is root:root"; return 1; }\n'
        'rollback_now() { echo "ROLLBACK: $1"; exit 42; }\n'
        "version_rollback_resolve\nversion_rollback_restore\n",
        ROLLBACK_ARCHIVE="backup-ccccccc-20261120T100000.tar.gz")
    assert proc.returncode == 42 and "ROLLBACK: the restored DB's ownership is wrong" in proc.stdout


def test_the_extraction_into_root_keeps_its_guard() -> None:
    text = DEPLOY_SH.read_text(encoding="utf-8")
    body = text[text.index("restore_archive_into_root() {"):]
    body = body[:body.index("\n}\n")]
    assert 'tar -p --no-overwrite-dir --xattrs --acls -xzf "$archive" -C / "$@"' in body


# --------------------------------------------------------------------------- #
# The plan, and Phase 2's order
# --------------------------------------------------------------------------- #
def test_the_plan_names_the_data_loss_and_the_backups_time(lab: Lab) -> None:
    venv = lab.tmp / "venv" / "bin"
    venv.mkdir(parents=True)
    (venv / "python").write_text("#!/bin/sh\n", encoding="utf-8")
    (venv / "python").chmod(0o755)
    logs = lab.tmp / "logs"
    logs.mkdir()
    env_file = lab.tmp / ".env"
    env_file.write_text(f"LOG_DIR={logs}\n", encoding="utf-8")
    unit = lab.tmp / "installed.service"
    unit.write_text("[Service]\nUser=vpn-bot\nExecStart=/x\n", encoding="utf-8")
    lab.archive("backup-ccccccc-20261120T100000", meta=_meta(lab.a, 47))
    proc = lab.run(
        f'VENV="{lab.tmp}/venv"; ENV_FILE="{env_file}"; SYSTEM_UNIT=/etc/systemd/system/vpn-bot.service\n'
        "fs_avail_bytes() { echo 999999999999; }\nassemble_unit_set() { :; }\nsnapshot_sidecar_units() { :; }\n"
        f'unit_val() {{ grep -E "^$2=" "{unit}" | tail -n1 | cut -d= -f2; }}\n'
        "version_rollback_phase1\n",
        ROLLBACK_ARCHIVE="backup-ccccccc-20261120T100000.tar.gz")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "===== ROLLBACK PLAN =====" in proc.stdout
    assert f"back to          : {lab.a[:7]} commit A (schema 47)" in proc.stdout
    assert "commits undone   : 2" in proc.stdout
    assert "RESTORED from the backup (schema 48 -> 47)" in proc.stdout
    assert "!! DATA LOSS     : every record written after 2026-11-20T10:00:00Z" in proc.stdout
    assert "[deploy:skip tests]" in proc.stdout, "a version rollback does not run the tests again"


@pytest.mark.parametrize(("python", "works"), [
    pytest.param("exit 0", True, id="works"), pytest.param("exit 1", False, id="a-library-is-gone"), pytest.param("", False, id="no-interpreter"),
    pytest.param('[ "$1" != -B ]', False, id="its-cacert-is-gone"),
])
def test_a_broken_venv_is_built_anew_instead_of_stopping_the_way_back(lab: Lab, python: str, works: bool) -> None:
    venv = lab.tmp / "venv" / "bin"
    venv.mkdir(parents=True)
    if python:
        (venv / "python").write_text(f"#!/bin/sh\n{python}\n", encoding="utf-8")
        (venv / "python").chmod(0o755)
    proc = lab.run(f'VENV="{lab.tmp}/venv"\nif prod_venv_works; then echo works; else echo broken; fi\n')
    assert proc.stdout.strip().endswith("works" if works else "broken"), proc.stderr
    text = DEPLOY_SH.read_text(encoding="utf-8")
    block = text[text.index('if [[ -n "$ROLLBACK_ARCHIVE" ]]; then\n  version_rollback_phase1'):]
    build = block.index('    python3 -m venv "$VENV"\n')
    assert block.index("  arm_rollback") < build < block.index('cp -a "$VENV" "$VENV_PREV"') < block.index("install_prod_deps")


def test_every_library_the_bot_needs_is_looked_at() -> None:
    names = {"python-dotenv": "dotenv"}
    wanted = {names.get(n := line.split("==")[0].strip(), n) for line in (DEPLOY_SH.parents[1] / "requirements.txt").read_text(encoding="utf-8").splitlines()
              if "==" in line and not line.startswith("#")}
    block = DEPLOY_SH.read_text(encoding="utf-8").split("prod_venv_works() {")[1].split("\n}")[0]
    asked = set(block.split("-c 'import ")[1].split("'")[0].split(", "))
    assert wanted and wanted <= asked, wanted - asked


def test_a_deleted_venv_takes_no_room_and_does_not_stop_the_plan(lab: Lab) -> None:
    """`set -euo pipefail`: du of a directory that is not there must not end phase 1."""
    text = DEPLOY_SH.read_text(encoding="utf-8")
    block = text[text.index("version_rollback_phase1() {"):]
    line = next(line for line in block.splitlines() if "need_app=$((" in line)
    proc = lab.run(f'VENV="{lab.tmp}/no-venv"\n{line}\necho "need=$need_app"\n')
    assert proc.returncode == 0 and "need=1073741824" in proc.stdout, proc.stderr


def test_phase2_is_the_deploys_shape() -> None:
    text = DEPLOY_SH.read_text(encoding="utf-8")
    block = text[text.index('if [[ -n "$ROLLBACK_ARCHIVE" ]]; then\n  version_rollback_phase1'):]
    block = block[:block.index("\nfi\n")]
    order = [
        "  arm_interim", 'systemctl stop "$BOT_UNIT"', "stage_db_snapshot", 'create_backup_archive "$ARCHIVE"',
        'backup_meta_write "$ARCHIVE" "$PREV_SHA" "${SCHEMA_BEFORE:-}" rollback "$TAG"', "  arm_rollback",
        'pin_tree_to_main "$RB_SHA"', 'cp -a "$VENV" "$VENV_PREV"', "VENV_SNAPSHOT_DONE=1",
        "install_prod_deps", "assert_venv_ssl",
        "version_rollback_restore", "systemctl daemon-reload", "dataplane_after_restore",
        "bot_start_health_poll", "unit_set_regression_check", "verify_schema_migration", "restart_sidecar_units",
        "post_start_log_scan", 'rm -rf "$VENV_PREV"', "  disarm\n  trap - ERR INT TERM HUP", "===== ROLLBACK OK =====",
        "deploy_result_ok",
    ]
    at = 0
    for step in order:
        assert step in block[at:], f"{step!r} is not after the step before it"
        at = block.index(step, at) + len(step)
    assert "run_checkout_tests" not in block and "install_out_of_repo_helpers" not in block
    assert "install_managed_host_files" not in block and "ufw_phase2_apply" not in block


def test_the_rollback_reuses_rollbacks_own_data_plane_step() -> None:
    text = DEPLOY_SH.read_text(encoding="utf-8")
    rollback = text[text.index("\nrollback() {"):]
    rollback = rollback[:rollback.index("\n}\n")]
    assert 'dataplane_after_restore "$xray_before" "$awg_before"' in rollback
    assert "WARP_ONESHOTS" not in rollback, "the reapply lives in dataplane_after_restore only"


# --------------------------------------------------------------------------- #
# redeploy.sh
# --------------------------------------------------------------------------- #
def _redeploy(body: str, **knobs: str) -> subprocess.CompletedProcess[str]:
    script = ("set -euo pipefail\nexport REDEPLOY_SELFTEST=1\n"
              + "".join(f"export {k}={v!r}\n" for k, v in knobs.items())
              + f'source "{REDEPLOY_SH}"\n{body}\n')
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True)


@pytest.mark.parametrize(("value", "ok"), [
    ("", True), ("backup-ccccccc-20261120T100000.tar.gz", True), ("../x", False),
    ("backup-ccccccc-20261120T100000", False), ("backup-relay-ccccccc-20261120T100000.tar.gz", False),
])
def test_redeploy_checks_the_archive_name(value: str, ok: bool) -> None:
    proc = _redeploy("check_rollback_archive && echo OK", ROLLBACK_ARCHIVE=value)
    assert ("OK" in proc.stdout) is ok


def test_redeploy_forwards_the_rollback_knobs() -> None:
    proc = _redeploy('build_deploy_env; printf "%s\\n" "${deploy_env[@]}"',
                     ROLLBACK_ARCHIVE="backup-ccccccc-20261120T100000.tar.gz", DEPLOY_ROLLBACK="1")
    assert "ROLLBACK_ARCHIVE=backup-ccccccc-20261120T100000.tar.gz" in proc.stdout
    assert "DEPLOY_ROLLBACK=1" in proc.stdout


def test_a_version_rollback_runs_heads_deploy_sh_without_a_fetch() -> None:
    text = REDEPLOY_SH.read_text(encoding="utf-8")
    assert 'if [[ -n "${ROLLBACK_ARCHIVE:-}" ]]; then\n  echo "redeploy: version rollback' in text
    assert '[[ -n "${ROLLBACK_ARCHIVE:-}" ]] || reexec_from_origin_main' in text
    assert 'write_deploy_sh HEAD\n' in text and 'git show "${rev}:scripts/deploy.sh"' in text
