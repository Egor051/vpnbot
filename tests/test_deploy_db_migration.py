"""deploy.sh Phase 1: the new version migrates a COPY of the live database (``db_migration_phase1``).

The broken v33 of #269 passed every test, and failed on the live rows with the bot already stopped.
Here the gate runs through the DEPLOY_SELFTEST=1 seam with the bot's own db/database.py, sound and
broken on purpose, on databases of older versions (tests/schema_snapshots). Whatever happens to the
copy, the live files stay byte for byte as they were and no copy is left behind.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager, nullcontext
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from typing import Any

import pytest

from bot.deploy_views import deploy_failure_text
from db.database import CURRENT_SCHEMA_VERSION
from i18n import t
from services.deploy_result import deploy_failure_from

ROOT = Path(__file__).resolve().parents[1]
DEPLOY_SH = ROOT / "scripts" / "deploy.sh"
SNAPSHOTS = ROOT / "tests" / "schema_snapshots"

pytestmark = [pytest.mark.timeout(120), pytest.mark.skipif(shutil.which("sqlite3") is None, reason="no sqlite3 CLI")]

SECRET = "203.0.113.7-of-a-client"
LAST = f"_migrate_v{CURRENT_SCHEMA_VERSION}"


def _database(path: Path, version: int) -> None:
    """A database of schema *version* with its seed, in WAL mode like the live one."""
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("PRAGMA synchronous = OFF")
        conn.executescript((SNAPSHOTS / f"v{version}.sql").read_text(encoding="utf-8"))
        seed = SNAPSHOTS / f"v{version}.seed.sql"
        if seed.exists():
            conn.executescript(seed.read_text(encoding="utf-8"))
        conn.execute("INSERT OR REPLACE INTO schema_meta (key, value) VALUES ('schema_version', ?)", (str(version),))
        conn.commit()
        conn.execute("PRAGMA journal_mode = WAL")


# The bot that has the database open: a process of its own. In this one, reading the file's bytes
# would drop the locks of a connection (POSIX), and the next reader would take itself for the last.
BOT = """
import sqlite3, sys
conn = sqlite3.connect(sys.argv[1])
if sys.argv[2] == "writes":
    conn.execute("INSERT INTO schema_meta (key, value) VALUES ('only_in_the_wal', '1')")
    conn.commit()
conn.execute("SELECT * FROM schema_meta").fetchall()
print("open", flush=True)
sys.stdin.read()
"""


@contextmanager
def _bot(path: Path, does: str) -> Iterator[None]:
    with subprocess.Popen([sys.executable, "-I", "-c", BOT, str(path), does], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as bot:
        assert bot.stdout is not None and bot.stdout.readline() == "open\n"
        yield   # leaving closes its stdin, and it ends


class Host:
    def __init__(self, tmp_path: Path) -> None:
        self.tmp, self.wt, self.check = tmp_path, tmp_path / "wt", tmp_path / "check"
        self.data = tmp_path / "data"
        self.db = self.data / "vpn.db"
        self.data.mkdir()
        # The checkout under test: a copy of the database's code, to be broken; the rest as it is.
        self.wt.mkdir()
        shutil.copytree(ROOT / "db", self.wt / "db", ignore=shutil.ignore_patterns("__pycache__"))
        (self.wt / "deploy").mkdir()
        shutil.copy(ROOT / "deploy" / "db-migration-check.py", self.wt / "deploy")
        (self.wt / "utils").symlink_to(ROOT / "utils")
        python = tmp_path / "venv" / "bin" / "python"
        python.parent.mkdir(parents=True)
        python.write_text(f'#!/bin/bash\nexec {sys.executable} "$@"\n', encoding="utf-8")
        python.chmod(0o755)

    def break_migration(self, statement: str) -> None:
        path = self.wt / "db" / "database.py"
        head = f"    async def {LAST}(self) -> None:\n"
        text = path.read_text(encoding="utf-8")
        assert text.count(head) == 1
        path.write_text(text.replace(head, f"{head}        {statement}\n"), encoding="utf-8")

    def driver(self, body: str = "", **env: str) -> list[str]:
        env = {"DB_PATH": str(self.db), "DB_CHECK_ROOT": str(self.check), "TEST_VENV": str(self.tmp / "venv"),
               "TMPDIR": str(self.tmp), **env}
        path = self.tmp / "driver.sh"
        path.write_text(
            "set -euo pipefail\nexport DEPLOY_SELFTEST=1\n" + "".join(f"export {k}='{v}'\n" for k, v in env.items())
            + f'source "{DEPLOY_SH}"\nVENV=/nonexistent; VENV_PREV=/nonexistent; NODE_ROLE=main\nWT="{self.wt}"\n'
            + 'test_venv_ensure() { echo "VENV $1"; }\nphase1_mem_probe() { PHASE1_MEM_MODE=plain; }\nstep checks\n'
            + body + 'db_migration_phase1\necho "LINE=$DB_MIGRATION_LINE REASON=[$DEPLOY_FAIL_REASON]"\n', encoding="utf-8")
        return ["bash", str(path)]

    def run(self, body: str = "", **env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(self.driver(body, **env), cwd=self.tmp, capture_output=True, text=True, check=False, timeout=100)

    def files(self) -> dict[str, tuple[bytes, int, int, int]]:
        """Every file of the live database: bytes, owner, group, mode (-shm is a shared index: no bytes)."""
        return {p.name: (b"" if p.name.endswith("-shm") else p.read_bytes(), p.stat().st_uid, p.stat().st_gid,
                         stat.S_IMODE(p.stat().st_mode)) for p in sorted(self.data.iterdir())}

    def left(self) -> list[str]:
        return sorted(p.name for p in self.check.iterdir()) if self.check.exists() else []


@pytest.fixture
def host(tmp_path: Path) -> Host:
    return Host(tmp_path)


@pytest.fixture
def live(host: Host) -> Iterator[Host]:
    """An older database that the bot has open: its last changes are in the -wal only."""
    _database(host.db, 49)
    host.db.chmod(0o600)
    with _bot(host.db, "writes"):
        assert (host.data / "vpn.db-wal").stat().st_size > 0
        yield host


def _stop(proc: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    ((code, data),) = re.findall(r"^\[deploy:stop (\w+)\] (.+)$", proc.stdout, re.MULTILINE)
    return {"code": code, **json.loads(data)}


# ── the gate ─────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("version", [32, 49, CURRENT_SCHEMA_VERSION - 1])
def test_an_older_database_migrates_and_stays_as_it_was(host: Host, version: int) -> None:
    _database(host.db, version)
    before = host.files()
    proc = host.run()
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (f"LINE=the new version migrates a copy of it: schema {version} -> {CURRENT_SCHEMA_VERSION}, integrity ok REASON=[]"
            in proc.stdout)
    assert host.files() == before and host.left() == []
    assert "VENV runtime" in proc.stdout, "whatever way the tests passed, the gate has its interpreter"


def test_what_the_bot_wrote_last_is_in_the_copy(live: Host) -> None:
    before = live.files()
    look = 'import sqlite3, sys\nn = sqlite3.connect(sys.argv[2]).execute("SELECT COUNT(*) FROM schema_meta WHERE key=\'only_in_the_wal\'").fetchone()[0]\nprint("ok", n, 54)\n'
    (live.wt / "deploy" / "db-migration-check.py").write_text(look, encoding="utf-8")
    assert "schema 1 -> 54" in live.run().stdout
    assert live.files() == before


@pytest.mark.parametrize(("statement", "shown"), [
    pytest.param('await self.conn.execute("CREATE INDEX i ON key_bundles(no_such)")',
                 "OperationalError: no such column: no_such", id="sqlite_says_why"),
    pytest.param(f'raise RuntimeError("the row {SECRET} is bad")', "RuntimeError", id="our_own_text_may_quote_rows"),
    pytest.param(f'import logging; logging.error("{SECRET}"); raise ValueError("{SECRET}")', "ValueError", id="nor_does_the_log"),
])
def test_a_broken_migration_stops_before_any_change(live: Host, statement: str, shown: str) -> None:
    live.break_migration(statement)
    before = live.files()
    proc = live.run()
    out = proc.stdout + proc.stderr
    assert proc.returncode != 0 and "LINE=" not in proc.stdout
    assert "[deploy:result failed step=checks reason=db_migration]" in out
    stop = _stop(proc)
    assert (stop["code"], stop["file"]) == ("db_migration", str(live.db))
    assert re.search(rf"nothing was changed: {re.escape(shown)} in {LAST} \(db/database\.py:\d+\)", stop["text"]), stop["text"]
    assert SECRET not in out
    assert live.files() == before and live.left() == []


def test_the_bot_shows_the_failure_whatever_the_agent_knows(live: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    live.break_migration("raise RuntimeError('x')")
    proc = live.run()
    loader = SourceFileLoader("vpn_relay_agent_db", str(ROOT / "scripts" / "vpn-relay-agent"))
    spec = spec_from_loader(loader.name, loader)
    assert spec is not None
    agent = module_from_spec(spec)
    loader.exec_module(agent)
    for known in (agent.DEPLOY_REASONS, tuple(r for r in agent.DEPLOY_REASONS if r != "db_migration")):
        monkeypatch.setattr(agent, "DEPLOY_REASONS", known)
        failure = deploy_failure_from(agent.deploy_verdict(proc.stdout + proc.stderr, proc.returncode))
        assert (failure.reason, failure.step) == ("db_migration", "checks")
        text = deploy_failure_text(failure)
        assert t("stop_db_migration") in text and t("stop_db_migration_note") in text


def test_an_inspection_reports_it_and_goes_on(live: Host) -> None:
    live.break_migration("raise RuntimeError('x')")
    proc = live.run(PHASE1_ONLY="1")
    assert proc.returncode == 0, proc.stderr
    assert _stop(proc)["code"] == "db_migration" and "REASON=[]" in proc.stdout
    assert "LINE=FAILED on a copy — RuntimeError in" in proc.stdout and live.left() == []


@pytest.mark.parametrize("group", [False, True], ids=["deploy_sh_alone", "the_whole_unit"])
def test_a_deploy_stopped_in_the_middle_leaves_no_copy(live: Host, group: bool) -> None:
    """SIGTERM while the migration runs: systemd sends it to every process of the unit."""
    live.break_migration(f"import time; open({str(live.tmp / 'began')!r}, 'w').close(); time.sleep(60)")
    before = live.files()
    proc = subprocess.Popen(live.driver(), cwd=live.tmp, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        deadline = time.monotonic() + 60
        while not (live.tmp / "began").exists():
            assert proc.poll() is None and time.monotonic() < deadline, "the migration did not start"
            time.sleep(0.05)
        (copy,) = live.check.iterdir()
        assert stat.S_IMODE(copy.stat().st_mode) == 0o700 and stat.S_IMODE((copy / "vpn.db").stat().st_mode) == 0o600
        if group:
            os.killpg(proc.pid, signal.SIGTERM)
        else:
            proc.terminate()
        proc.wait(30)
        assert live.left() == [] and live.files() == before
    finally:
        try:
            os.killpg(proc.pid, signal.SIGKILL)   # the sleeping check, when only deploy.sh was stopped
        except ProcessLookupError:
            pass
        proc.wait(30)


def test_a_copy_of_a_killed_deploy_goes_with_the_next_one(live: Host) -> None:
    (live.check / ".db-check.Ab12Cd").mkdir(parents=True)
    (live.check / ".db-check.Ab12Cd" / "vpn.db").write_text("old", encoding="utf-8")
    (live.check / "phase1-ok").write_text("the stamp", encoding="utf-8")
    assert live.run().returncode == 0
    assert live.left() == ["phase1-ok"], "and nothing else of that directory"


def test_no_database_is_no_failure(host: Host) -> None:
    proc = host.run()
    assert proc.returncode == 0 and f"LINE=not checked — no database at {host.db}" in proc.stdout
    assert "nothing to migrate, the check is skipped" in proc.stdout
    assert not host.check.exists() and "VENV" not in proc.stdout and list(host.data.iterdir()) == []


def test_without_the_space_nothing_is_copied(live: Host) -> None:
    before = live.files()
    proc = live.run("fs_avail_bytes() { echo 67108864; }\nsqlite3() { echo COPIED; }\n")
    assert proc.returncode != 0 and "[deploy:result failed step=checks reason=checks]" in proc.stdout + proc.stderr
    stop = _stop(proc)
    assert stop["code"] == "disk_space" and "need >" in stop["text"] and "COPIED" not in proc.stdout
    assert live.files() == before and live.left() == []


def test_a_database_that_cannot_be_read_stops(host: Host) -> None:
    host.db.write_bytes(b"not a database, " * 512)
    proc = host.run()
    assert proc.returncode != 0 and _stop(proc)["code"] == "db_migration" and host.left() == []


# ── the live files keep their owner ──────────────────────────────────────────
@pytest.mark.skipif(os.geteuid() != 0, reason="another owner needs root")
@pytest.mark.parametrize("opened", [True, False], ids=["the_bot_runs", "the_bot_is_stopped"])
def test_the_owner_and_the_modes_stay_the_bots(host: Host, opened: bool) -> None:
    """Files that root created beside the live database have stopped the bot before."""
    _database(host.db, 49)
    for path in (host.data, *host.data.iterdir()):
        os.chown(path, 12345, 12346)
    host.db.chmod(0o600)
    with _bot(host.db, "reads") if opened else nullcontext():
        before = host.files()
        assert set(before) == ({"vpn.db", "vpn.db-shm", "vpn.db-wal"} if opened else {"vpn.db"})
        assert {(uid, gid) for _, uid, gid, _ in before.values()} == {(12345, 12346)}
        proc = host.run()
        assert proc.returncode == 0, proc.stderr
        assert host.files() == before and "putting it back" not in proc.stderr


@pytest.mark.parametrize(("before", "after", "fixed"), [
    ("1:1 600|1:1 600|1:1 600", "1:1 600|1:1 600|1:1 600", False),
    ("1:1 600|absent|absent", "1:1 600|1:1 600|1:1 600", False),
    ("1:1 600|1:1 600|1:1 600", "1:1 600|absent|absent", False),
    ("1:1 600|absent|absent", "1:1 600|0:0 644|1:1 600", True),
    ("1:1 600|1:1 600|1:1 600", "1:1 600|1:1 600|0:0 600", True),
    ("1:1 600|1:1 600|1:1 600", "1:1 640|1:1 600|1:1 600", True),
], ids=["same", "the_bot_opened_it", "the_bot_closed_it", "a_new_one_of_roots", "one_taken_over", "another_mode"])
def test_a_change_of_owner_is_put_right(host: Host, before: str, after: str, fixed: bool) -> None:
    lines = [state.replace("|", "\\n") for state in (before, after)]
    body = f"fix_db_perms() {{ echo FIXED; }}\ndb_files_state() {{ printf '{lines[1]}\\n'; }}\n"
    proc = host.run(body + f"db_files_keep \"$(printf '{lines[0]}\\n')\"\n")
    assert proc.returncode == 0, proc.stderr
    assert ("FIXED" in proc.stdout) == fixed == ("putting it back" in proc.stderr)


# ── the check itself, on a database's code of its own ────────────────────────
FAKE = '''
import sqlite3
CURRENT_SCHEMA_VERSION = 2
class Database:
    def __init__(self, path, spider_x_pool=()):
        self.path = path
    async def connect(self):
        self.conn = sqlite3.connect(self.path)
    async def bootstrap(self):
        self.conn.executescript("""%s""")
        self.conn.commit()
    async def close(self):
        self.conn.close()
'''
V2 = "UPDATE schema_meta SET value='2';"


def _check(tmp_path: Path, script: str, version: str = "1") -> str:
    wt, copy = tmp_path / "wt", tmp_path / "copy.db"
    (wt / "db").mkdir(parents=True)
    (wt / "db" / "__init__.py").write_text("", encoding="utf-8")
    (wt / "db" / "database.py").write_text(FAKE % script, encoding="utf-8")
    with closing(sqlite3.connect(copy)) as conn:
        conn.executescript(
            "CREATE TABLE schema_meta (key TEXT PRIMARY KEY, value TEXT); CREATE TABLE users (id INTEGER PRIMARY KEY);"
            "CREATE TABLE keys (id INTEGER PRIMARY KEY, owner INTEGER REFERENCES users(id)); INSERT INTO keys VALUES (1, 77);")
        conn.execute("INSERT INTO schema_meta VALUES ('schema_version', ?)", (version,))
        conn.commit()
    done = subprocess.run([sys.executable, "-I", str(ROOT / "deploy" / "db-migration-check.py"), str(wt), str(copy)],
                          capture_output=True, text=True, timeout=60, check=False)
    said = done.stdout.strip().splitlines()[-1]
    assert (done.returncode == 0) == said.startswith("ok "), done.stdout + done.stderr
    return said


@pytest.mark.parametrize(("script", "version", "said"), [
    pytest.param(V2, "1", "ok 1 2", id="a_reference_broken_before_is_not_the_migrations"),
    pytest.param(V2, "2", "ok 2 2", id="nothing_to_do"),
    pytest.param("UPDATE schema_meta SET value='2'; DELETE FROM keys; INSERT INTO keys VALUES (500, 77);", "1", "ok 1 2", id="the_same_row_under_another_number"),
    pytest.param("SELECT 1;", "1", "failed the schema is at version 1 after the migration, the code needs 2", id="it_did_not_arrive"),
    pytest.param(V2, "3", "failed the database is at schema 3, the new version knows only 2", id="a_newer_database"),
    pytest.param("UPDATE schema_meta SET value='2'; INSERT INTO keys VALUES (2, 78);", "1", "failed the migration leaves broken references: keys -> users (1)", id="a_new_broken_reference"),
    pytest.param("INSERT INTO users VALUES ('x');", "1", "failed IntegrityError: datatype mismatch in bootstrap (db/database.py:10)", id="sqlite_refuses"),
])
def test_what_the_check_accepts(tmp_path: Path, script: str, version: str, said: str) -> None:
    assert _check(tmp_path, script, version) == said


def test_a_damaged_copy_fails(tmp_path: Path) -> None:
    # An index that lost its entries: what PRAGMA integrity_check is for.
    damage = ("PRAGMA writable_schema=ON; CREATE INDEX by_owner ON keys(owner);"
              "UPDATE sqlite_master SET sql='CREATE INDEX by_owner ON keys(id)' WHERE name='by_owner'; PRAGMA writable_schema=OFF;")
    assert _check(tmp_path, V2 + damage) == "failed PRAGMA integrity_check fails after the migration"


def test_a_code_that_does_not_load_is_a_failure_with_its_place(tmp_path: Path) -> None:
    assert _check(tmp_path, '""" + undefined_name + """').startswith("failed NameError in bootstrap (db/database.py:")
    assert "undefined_name" not in _check(tmp_path / "again", '""" + undefined_name + """')


# ── where it stands ──────────────────────────────────────────────────────────
def test_it_is_a_gate_of_the_main_servers_checks_and_of_nothing_else() -> None:
    text = DEPLOY_SH.read_text(encoding="utf-8")
    calls = [m.start() for m in re.finditer(r"^ *db_migration_phase1$", text, re.MULTILINE)]
    assert len(calls) == 1, "neither the relay path nor the version rollback calls it"
    before = text[: calls[0]]
    assert before.rindex("\nstep checks\n") > before.rindex("\nrun_checkout_tests\n") > before.rindex("\n}\n")
    assert before.rindex("\nphase1_smoke\n") > before.rindex("\nstep checks\n")
    assert '1) DB_CHECK_ROOT="${DB_CHECK_ROOT:-/nonexistent/vpn-bot-selftest/db-check}" ;;' in text
    assert "*) DB_CHECK_ROOT=/var/lib/vpn-bot-deploy ;;" in text, "a deploy has no knob for it"
