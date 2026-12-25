"""ONE backup: one format, one file, one channel (docs/backup-restore.md).

The incident (v3.5.1, 2026-12-17): one scheduled pass of the old offsite loop
(services/offsite_backup.py, started by main.py) sent THREE files in a row — the database,
the «recovery bundle» and the «system bundle» —, and the wizard's scheduled full backup
(services/full_backup.py, ``maybe_scheduled`` → the read-only ``backup`` run →
``_after_backup``) sent a FOURTH, the canonical ``vpnbot_full_*.tar.gz.enc``. The admin
panel's «💾 Бэкап БД» sent the three again on demand.

The full snapshot is the one format; these tests fail while anything else still sends a
backup.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
from full_backup_fakes import make_source, take_backup
from test_admin_wizard_handlers import wizard_run
from test_full_backup_service import World
from test_relay import ADMIN

from bot import nav
from bot.keyboards import admin as kb
from services import full_backup as fb

ROOT = Path(__file__).resolve().parents[1]
# The runtime code: whatever the bot, its sidecars and the entry points execute.
RUNTIME = ("main.py", "bot", "services", "adapters", "repositories", "config", "subscription_server", "hy2_auth")
# The file names of the three old artifacts, as the old code made them (f"vpnbot_backup_{stamp}…"):
# services/backup_legacy.py only READS them (a restore of an old file).
OLD_NAMES = re.compile(r'f"vpnbot_(?:backup|recovery|system)_\{')


def _runtime_sources() -> list[Path]:
    out: list[Path] = []
    for top in RUNTIME:
        path = ROOT / top
        out.extend([path] if path.is_file() else sorted(path.rglob("*.py")))
    return out


def test_main_starts_no_second_backup_scheduler() -> None:
    """The wizard's loop is the backup's only scheduler (its ``add_scheduler`` hook)."""
    tree = ast.parse((ROOT / "main.py").read_text(encoding="utf-8"))
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    names |= {a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) for a in n.names}
    task_names = {
        kw.value.value
        for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        for kw in n.keywords
        if kw.arg == "name" and isinstance(kw.value, ast.Constant)
    }
    assert "offsite_backup_loop" not in names
    assert not {name for name in task_names if "backup" in str(name)}


def test_no_runtime_code_makes_the_old_artifacts() -> None:
    found = {
        str(path.relative_to(ROOT))
        for path in _runtime_sources()
        if OLD_NAMES.search(path.read_text(encoding="utf-8"))
    }
    assert found == set(), f"the old three-file backup is still made by: {sorted(found)}"


def test_the_panels_backup_button_opens_the_full_backup_screen() -> None:
    markup = kb.admin_group_keyboard("ops")
    data = [b.callback_data for row in markup.inline_keyboard for b in row]
    assert nav.split(next(d for d in data if d.startswith("bkp:")))[0] == "bkp:menu"
    assert "admin:backup" not in data


@pytest.fixture(scope="module")
def plain(tmp_path_factory: pytest.TempPathFactory) -> bytes:
    return take_backup(make_source(tmp_path_factory.mktemp("src")))


async def test_one_scheduled_run_sends_one_file_to_each_superadmin(tmp_path: Path, plain: bytes) -> None:
    world = World(tmp_path / "world")
    world.leave_snapshot(6, plain)
    await world.svc._after_backup(wizard_run(id=6, mode="backup", chat_id=None, origin="scheduled", state="succeeded"))
    assert sorted(chat for chat, *_ in world.sent) == sorted([ADMIN, 2])
    names = {name for _chat, _blob, name, _caption in world.sent}
    assert len(names) == 1 and next(iter(names)).startswith("vpnbot_full_")
    assert fb.decrypt(world.sent[0][1], world.svc.key) == plain
