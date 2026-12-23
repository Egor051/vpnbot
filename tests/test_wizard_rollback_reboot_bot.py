"""The bot's side of «↩️ Откатить версию», «🔁 Безопасный ребут» and the report after a boot.

* The listing run's ``backups`` event: typed, junk dropped; the list shows each backup's
  time and version, whether the DB is kept or goes back (and to WHEN), why one cannot be
  taken; only the ones the rollback may take get a button.
* A picked backup: the plan screen says the data loss with the backup's exact time (or that
  the DB is kept); the button starts the run of THAT backup — behind TOTP.
* The report after a boot (services/postboot.py): once per boot id, after the host has been
  up long enough and nothing runs; after a safe reboot always, after any other boot as the
  setting says; a safe reboot whose timer aborted is told once.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from test_admin_wizard_handlers import Callback, FakeWizard, fsm, services, wizard_run
from test_wizard_service import ADMIN, World

from bot.handlers import admin_wizard
from db.database import Database
from bot.wizard_views import final_keyboard, final_text, listed_backups, menu_keyboard, plan_text, postboot_alert_text
from i18n import t
from services.postboot import META_BOOT, META_MANUAL, META_PENDING, PostbootService
from services.wizard import BackupChoice, Item, StatusSnapshot, parse_status

pytestmark = pytest.mark.timeout(60)

KEEP = "backup-ccccccc-20261121T100000"
RESTORE = "backup-ccccccc-20261120T100000"
LEGACY = "backup-ddddddd-20261001T090000"
BACKUPS = [
    {"name": KEEP, "created": "2026-11-21T10:00:00Z", "version": "aaaaaaa", "subject": "fix: same schema",
     "db_schema": 48, "code_schema": 48, "live_schema": 48, "eligible": True, "db": "keep", "reason": "ok"},
    {"name": RESTORE, "created": "2026-11-20T10:00:00Z", "version": "bbbbbbb", "subject": "feat: <b>old</b>",
     "db_schema": 47, "code_schema": 47, "live_schema": 48, "eligible": True, "db": "restore", "reason": "ok"},
    {"name": LEGACY, "created": "2026-10-01T09:00:00Z", "version": "", "subject": "",
     "db_schema": 46, "code_schema": None, "live_schema": 48, "eligible": False, "db": "", "reason": "unknown_version"},
]


@pytest.fixture
async def world(tmp_path: Path) -> AsyncIterator[World]:
    """test_wizard_service's world: a bootstrapped database with one superadmin."""
    db = Database(tmp_path / "vpn.db")
    await db.connect()
    await db.bootstrap()
    await db.conn.execute(
        "INSERT INTO users (telegram_user_id, role, created_at, updated_at) VALUES (?, 'SUPERADMIN', 'x', 'x')", (ADMIN,)
    )
    await db.commit()
    try:
        yield World(db, tmp_path)
    finally:
        await db.close()


@pytest.fixture(autouse=True)
def _private(monkeypatch: pytest.MonkeyPatch) -> None:
    async def ok(*_: Any) -> bool:
        return True

    async def edit(message: Any, text: str, **_: Any) -> bool:
        message.edits.append(text)
        return True

    monkeypatch.setattr(admin_wizard, "ensure_private_callback", ok)
    monkeypatch.setattr(admin_wizard, "safe_edit_message_text", edit)


def _status(*events: dict[str, Any]) -> StatusSnapshot:
    return parse_status("\n".join(json.dumps(e) for e in events))


def _listing() -> StatusSnapshot:
    return _status(
        {"event": "launched", "phase": "plan"},
        {"event": "backups", "backups": [*BACKUPS, {"name": "../../etc/passwd"}, "junk",
                                         {"name": KEEP.replace("ccccccc", "x"), "eligible": True}]},
        {"event": "plan", "text": "list", "noop": True, "listing": True},
        {"event": "finished", "phase": "plan", "outcome": "planned"},
    )


# --------------------------------------------------------------------------- #
# The list
# --------------------------------------------------------------------------- #
def test_the_backups_event_is_typed_and_junk_is_dropped() -> None:
    snap = _listing()
    assert [b.name for b in snap.backups] == [KEEP, RESTORE, LEGACY]
    keep, restore, legacy = snap.backups
    assert keep == BackupChoice(name=KEEP, created="2026-11-21T10:00:00Z", version="aaaaaaa", subject="fix: same schema",
                                code_schema=48, db_schema=48, live_schema=48, eligible=True, db="keep", reason="ok")
    assert restore.db == "restore" and restore.eligible
    assert not legacy.eligible and legacy.db == "" and legacy.code_schema is None


def test_an_entry_claiming_eligibility_without_a_db_decision_is_not_offered() -> None:
    snap = _status({"event": "backups", "backups": [{"name": KEEP, "eligible": True, "db": "drop"}]})
    assert snap.backups[0].eligible is False


def test_the_list_says_what_happens_to_the_database_and_when() -> None:
    run = wizard_run(mode="rollback", state="succeeded", phase="plan", active=False)
    snap = _listing()
    text = final_text(run, snap)
    assert t("wizard_rollback_list_title") in text
    assert "21.11.2026 13:00:00 МСК" in text and "aaaaaaa" in text
    assert t("wizard_rollback_db_keep") in text
    assert t("wizard_rollback_db_restore", when="20.11.2026 13:00:00 МСК (10:00 UTC)") in text
    assert t("wizard_rollback_reason_unknown_version") in text
    assert "feat: &lt;b&gt;old&lt;/b&gt;" in text, "the commit subject is escaped"
    assert t("wizard_rollback_pick_hint") in text


def test_only_the_backups_the_rollback_may_take_get_a_button() -> None:
    run = wizard_run(id=12, mode="rollback", state="succeeded", phase="plan", active=False)
    snap = _listing()
    markup = final_keyboard(run, backups=listed_backups(run, snap))
    data = [b.callback_data for row in markup.inline_keyboard for b in row]
    assert data[:2] == ["wiz:rb:12:0", "wiz:rb:12:1"]
    assert "wiz:rb:12:2" not in data
    assert data[-2:] == ["wiz:log:12", "wiz:menu"]


def test_a_finished_rollback_offers_no_list() -> None:
    run = wizard_run(mode="rollback", state="succeeded", phase="execute", active=False)
    snap = _status({"event": "launched", "phase": "execute"}, {"event": "deploy", "progress": {"step": "verify", "steps": {}}})
    snap.backups = _listing().backups
    assert listed_backups(run, snap) == []


# --------------------------------------------------------------------------- #
# The plan of a picked backup
# --------------------------------------------------------------------------- #
def test_the_plan_names_the_data_loss_with_the_backups_exact_time() -> None:
    run = wizard_run(mode="rollback", state="planned", phase="plan", plan_ready=True)
    snap = _status({"event": "launched", "phase": "plan"},
                   {"event": "plan", "text": "===== ROLLBACK PLAN =====", "db": "restore",
                    "data_loss_since": "2026-11-20T10:00:00Z", "schema_from": 48, "schema_to": 47, "noop": False})
    text = plan_text(run, snap)
    assert t("wizard_rollback_data_loss", when="20.11.2026 13:00:00 МСК (10:00 UTC)", schema_from="48", schema_to="47") in text
    assert "ROLLBACK PLAN" in text


def test_the_plan_says_the_database_is_kept() -> None:
    run = wizard_run(mode="rollback", state="planned", phase="plan", plan_ready=True)
    snap = _status({"event": "launched", "phase": "plan"},
                   {"event": "plan", "text": "plan", "db": "keep", "data_loss_since": "", "schema_from": 48, "schema_to": 48})
    text = plan_text(run, snap)
    assert t("wizard_rollback_db_kept", schema="48") in text
    assert "⚠️ <b>" not in text


def test_the_rollback_shows_the_deploys_steps_like_the_update() -> None:
    run = wizard_run(mode="rollback", state="failed", phase="execute", active=False)
    snap = _status({"event": "launched", "phase": "execute"},
                   {"event": "deploy", "progress": {"step": "restart", "steps": {"restart": "run"}}},
                   {"event": "result", "text": "===== ROLLBACK REPORT =====", "verdict": "rolled_back",
                    "reason": "rolled_back", "fail_step": "restart"})
    text = final_text(run, snap)
    assert t("deploy_step_restart") in text


# --------------------------------------------------------------------------- #
# The handlers
# --------------------------------------------------------------------------- #
class ListingWizard(FakeWizard):
    def __init__(self) -> None:
        super().__init__()
        self.listing = wizard_run(id=12, mode="rollback", state="succeeded", phase="plan", active=False)
        self.raw: list[Any] = []

    async def get(self, run_id: int) -> Any:
        return self.listing

    async def start(self, actor: int, mode: str, raw: Any = None, **kw: Any) -> Any:
        self.raw.append(raw)
        return await super().start(actor, mode, raw, **kw)

    async def snapshot(self, run_id: int) -> StatusSnapshot:
        return _listing() if run_id == 12 else StatusSnapshot()


def _svc(*, totp: bool) -> Any:
    svc = services(totp=totp)
    svc.wizard = ListingWizard()
    return svc


async def test_picking_a_backup_starts_the_run_of_that_backup() -> None:
    svc = _svc(totp=False)
    cb = Callback("wiz:rb:12:1")
    await admin_wizard.wizard_rollback_pick(cb, fsm(), svc)
    assert svc.wizard.started == [("rollback", {"chat_id": 77, "message_id": 10})]
    assert svc.wizard.raw == [{"archive": RESTORE}]
    assert cb.message.edits, "the run's screen replaces the list"


async def test_picking_asks_the_code_first() -> None:
    svc = _svc(totp=True)
    cb = Callback("wiz:rb:12:0")
    await admin_wizard.wizard_rollback_pick(cb, fsm(), svc)
    assert svc.wizard.started == []


@pytest.mark.parametrize("data", ["wiz:rb:12:2", "wiz:rb:12:9"])
async def test_a_backup_that_cannot_be_taken_is_not_started(data: str) -> None:
    svc = _svc(totp=False)
    cb = Callback(data)
    await admin_wizard.wizard_rollback_pick(cb, fsm(), svc)
    assert svc.wizard.started == []
    assert cb.alerts == [(t("wizard_rollback_pick_gone"), True)]


@pytest.mark.parametrize("data", ["wiz:rb:0:0", f"wiz:rb:{'9' * 40}:0"])
async def test_a_run_number_out_of_range_is_refused_before_the_database(data: str) -> None:
    """«wiz:rb:<run>:<i>» took any run number: one past SQLite's integer range raised
    OverflowError there, logged as an unhandled error (Z05-024). It is bounded like the
    other wizard buttons and answered «run not found»."""
    from bot.handlers.common import service_error_text
    from services.errors import ServiceError

    asked: list[int] = []

    class Sqlite(ListingWizard):
        async def get(self, run_id: int) -> Any:
            asked.append(run_id)
            if not -(2**63) <= run_id < 2**63:
                raise OverflowError("Python int too large to convert to SQLite INTEGER")
            return await super().get(run_id)

    svc = services(totp=False)
    svc.wizard = Sqlite()
    cb = Callback(data)
    await admin_wizard.wizard_rollback_pick(cb, fsm(), svc)
    assert asked == [] and svc.wizard.started == []
    assert cb.alerts == [(service_error_text(ServiceError("x", key="wizard_run_not_found")), True)]


async def test_the_menu_offers_both_modes_and_the_postboot_setting() -> None:
    markup = menu_keyboard(active=None, daily=False, postboot="always")
    data = [b.callback_data for row in markup.inline_keyboard for b in row]
    texts = [b.text for row in markup.inline_keyboard for b in row]
    assert "wiz:start:rollback" in data and "wiz:start:reboot" in data
    assert "wiz:start:postboot" not in data, "started by the bot, never from the menu"
    assert "wiz:pbr" in data and t("btn_wizard_postboot_always") in texts


async def test_the_postboot_setting_toggles() -> None:
    changed: list[str] = []

    class Post:
        value = "deviations"

        async def policy(self) -> str:
            return self.value

        async def set_policy(self, actor: int, policy: str) -> None:
            changed.append(policy)
            self.value = policy

        async def pending_reboot(self) -> int | None:
            return None

    svc = services(totp=False)
    svc.postboot = Post()

    async def daily() -> bool:
        return False

    svc.wizard.daily_selfcheck_enabled = daily
    svc.wizard.installed = lambda: True
    cb = Callback("wiz:pbr")
    await admin_wizard.wizard_toggle_postboot(cb, svc)
    assert changed == ["always"]
    assert t("wizard_postboot_line_always") in cb.message.edits[-1]


# --------------------------------------------------------------------------- #
# The report after a boot
# --------------------------------------------------------------------------- #
class Host:
    def __init__(self, tmp: Path) -> None:
        self.boot = tmp / "boot_id"
        self.uptime = tmp / "uptime"
        self.state = tmp / "state"
        self.set(boot="boot-1", up=600)

    def set(self, *, boot: str | None = None, up: float | None = None) -> None:
        if boot is not None:
            self.boot.write_text(boot + "\n", encoding="utf-8")
        if up is not None:
            self.uptime.write_text(f"{up:.2f} 1.00\n", encoding="utf-8")


def _post(world: World, host: Host) -> tuple[Any, PostbootService]:
    wizard = world.service()
    host.state = world.state_dir
    post = PostbootService(wizard=wizard, store=world.db, audit=wizard.audit, boot_id_path=host.boot,
                           uptime_path=host.uptime, state_dir=world.state_dir)
    return wizard, post


async def test_the_first_pass_only_records_the_boot(world: World, tmp_path: Path) -> None:
    host = Host(tmp_path)
    _, post = _post(world, host)
    assert await post.maybe_start() is None
    assert await world.db.get_meta(META_BOOT) == "boot-1"
    assert await post.maybe_start() is None, "the same boot: nothing to report"
    assert world.runner.calls == []


async def test_a_new_boot_is_reported_once_after_the_host_settled(world: World, tmp_path: Path) -> None:
    host = Host(tmp_path)
    wizard, post = _post(world, host)
    await post.maybe_start()
    host.set(boot="boot-2", up=60)
    assert await post.maybe_start() is None, "warp-failsafe has not judged yet"
    host.set(up=200)
    run = await post.maybe_start()
    assert run is not None and run.mode == "postboot" and run.origin == "scheduled"
    assert world.runner.calls[-1][1:] == ["launch", "--mode", "postboot", "--run", str(run.id), "--phase", "execute"]
    assert await world.db.get_meta(META_BOOT) == "boot-2"
    await wizard._finish(run.id, "succeeded", "")
    assert await post.maybe_start() is None, "one report per boot"


async def test_a_report_that_cannot_be_launched_is_tried_once_per_boot(world: World, tmp_path: Path) -> None:
    """A failed launch is a failed scheduled run (and an alert to every superadmin): tried once
    for the boot, not again on every idle pass (Z05-005)."""
    host = Host(tmp_path)
    _, post = _post(world, host)
    await post.maybe_start()
    await post._after_reboot(wizard_run(id=7, mode="reboot"))
    host.set(boot="boot-2", up=200)
    world.runner.rc = 1
    for _ in range(3):
        assert await post.maybe_start() is None
    assert len(world.runner.calls) == 1, "one launch for this boot"
    assert await world.db.get_meta(META_BOOT) == "boot-2"
    assert await post.pending_reboot() is None
    world.runner.rc = 0
    host.set(boot="boot-3")
    run = await post.maybe_start()
    assert run is not None and await post._manual_of(run) is None, "the next boot reports as usual"


async def _report(world: World, wizard: Any, run_id: int, items: list[tuple[str, str]]) -> None:
    world.emit(run_id, "launched", phase="execute")
    for level, key in items:
        world.emit(run_id, "item", level=level, key=key, text=key)
    world.emit(run_id, "finished", phase="execute", outcome="succeeded")
    await wizard.poll_once()


async def test_after_a_safe_reboot_the_report_is_always_sent(world: World, tmp_path: Path) -> None:
    host = Host(tmp_path)
    wizard, post = _post(world, host)
    await post.maybe_start()
    await post._after_reboot(wizard_run(id=7, mode="reboot"))
    assert await post.pending_reboot() == 7
    host.set(boot="boot-2")
    run = await post.maybe_start()
    assert run is not None
    assert await world.db.get_meta(META_MANUAL) == f"{run.id}:7"
    assert await post.pending_reboot() is None
    await _report(world, wizard, run.id, [("green", "boot"), ("green", "egress")])
    assert ("alert", run.id, "") in world.notifier.events, "all green, and still sent"
    assert await post._after_postboot(run) == t("wizard_postboot_after_reboot", id=7)


@pytest.mark.parametrize(("policy", "sent"), [("deviations", False), ("always", True)])
async def test_after_another_boot_the_setting_decides(world: World, tmp_path: Path, policy: str, sent: bool) -> None:
    host = Host(tmp_path)
    wizard, post = _post(world, host)
    await post.set_policy(ADMIN, policy)
    await post.maybe_start()
    host.set(boot="boot-2")
    run = await post.maybe_start()
    assert run is not None
    await _report(world, wizard, run.id, [("green", "boot")])
    assert (("alert", run.id, "") in world.notifier.events) is sent
    assert "wizard_postboot_policy_changed" in await world.actions()


async def test_a_deviation_is_always_sent(world: World, tmp_path: Path) -> None:
    host = Host(tmp_path)
    wizard, post = _post(world, host)
    await post.maybe_start()
    host.set(boot="boot-2")
    run = await post.maybe_start()
    assert run is not None
    await _report(world, wizard, run.id, [("green", "boot"), ("red", "failsafe")])
    assert ("alert", run.id, "failsafe") in world.notifier.events


async def test_an_aborted_safe_reboot_is_told_once(world: World, tmp_path: Path) -> None:
    host = Host(tmp_path)
    _, post = _post(world, host)
    told: list[str] = []

    async def notify(text: str, markup: Any) -> None:
        told.append(text)

    post.notify = notify
    await world.db.set_meta(META_PENDING, "9")
    (world.state_dir / "reboot.json").write_text(json.dumps({"run": 9, "state": "armed"}), encoding="utf-8")
    await post.tick()
    assert told == [] and await post.pending_reboot() == 9
    (world.state_dir / "reboot.json").write_text(
        json.dumps({"run": 9, "state": "aborted", "reason": "busy: running now: vpn-bot-wizard-10.service <x>"}), encoding="utf-8")
    await post.tick()
    await post.tick()
    assert len(told) == 1 and "сейчас работает" in told[0] and "vpn-bot-wizard-10.service &lt;x&gt;" in told[0]
    assert "running now" not in told[0], "the reason is said in the reader's language"
    assert await post.pending_reboot() is None


def test_the_postboot_alert_says_which_boot_and_what_deviates() -> None:
    run = wizard_run(id=3, mode="postboot", state="succeeded", origin="scheduled", active=False)
    snap = StatusSnapshot(items=[Item("green", "boot", "ok"), Item("red", "egress", "via out-warp")],
                          notes=[t("wizard_postboot_after_reboot", id=7)])
    text = postboot_alert_text(run, snap)
    assert t("wizard_postboot_title", id=3) in text and t("wizard_postboot_after_reboot", id=7) in text
    assert "выход в интернет" in text and "via out-warp" in text and "🔴" in text
    green = StatusSnapshot(items=[Item("green", "boot", "ok")], notes=[t("wizard_postboot_after_boot")])
    assert t("wizard_postboot_all_green") in postboot_alert_text(run, green)


async def test_the_setting_refuses_an_unknown_value(world: World, tmp_path: Path) -> None:
    _, post = _post(world, Host(tmp_path))
    from services.errors import InvalidOperation

    with pytest.raises(InvalidOperation):
        await post.set_policy(ADMIN, "never")
    assert await post.policy() == "deviations"

