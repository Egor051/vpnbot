"""The bot's part of the full backup and the restore (services/full_backup.py, bot/handlers/admin_backup.py).

The snapshot is the real one: taken by scripts/wizard/vpn-bot-wizard-backup on a fake host
(tests/full_backup_fakes.py). Then:

* the bot encrypts it with the offsite key and sends it — to the chat that asked, or every
  superadmin for the scheduled one — and no plaintext stays in its RuntimeDirectory;
* an upload is refused when it is of another key or damaged (Fernet), too old, not a full
  backup, of another bot, of a newer format or schema; the key the superadmin types is
  deleted at once and never echoed;
* after a restore the IP change starts by itself once the restore's unit is gone, then the
  relays with an agent are re-pointed.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import tarfile
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from full_backup_fakes import BOT_ID, IP_A, IP_B, KEY, TOKEN_B, make_source, take_backup
from test_admin_fallback_ui import FakeMessage
from test_admin_wizard_handlers import wizard_run
from test_relay import ADMIN

from bot.fsm.states import RestoreStates
from bot.handlers import admin_backup
from db.database import CURRENT_SCHEMA_VERSION
from models.dto import WizardRun
from services import full_backup as fb
from services.errors import ServiceError
from services.notices import with_ok

pytestmark = pytest.mark.timeout(120)
OTHER_KEY = base64.urlsafe_b64encode(b"z" * 32).decode()


@pytest.fixture(scope="module")
def plain(tmp_path_factory: pytest.TempPathFactory) -> bytes:
    return take_backup(make_source(tmp_path_factory.mktemp("src")))


def _rebuild(data: bytes, edit: Any) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as src, tarfile.open(fileobj=out, mode="w:gz") as dst:
        for info in src.getmembers():
            blob = src.extractfile(info).read()  # type: ignore[union-attr]
            blob = edit(info.name, blob)
            info.size = len(blob)
            dst.addfile(info, io.BytesIO(blob))
    return out.getvalue()


# --------------------------------------------------------------------------- #
# Encryption, the format, the refusals
# --------------------------------------------------------------------------- #
def test_inspect_reads_the_helpers_snapshot(plain: bytes) -> None:
    info = fb.inspect(plain, code_schema=CURRENT_SCHEMA_VERSION, bot_id=BOT_ID)
    assert info.bot_id == BOT_ID and info.schema_version == CURRENT_SCHEMA_VERSION
    assert info.superadmins == {111, 222} and info.ipv4 == IP_A
    assert "xray" in info.protocols and info.relays == 1 and info.users == 3
    assert info.files > 15


def test_encrypt_then_decrypt_is_the_same_snapshot(plain: bytes) -> None:
    blob = fb.encrypt(plain, KEY)
    assert plain not in blob
    assert fb.decrypt(blob, KEY) == plain


@pytest.mark.parametrize("case", ["other_key", "flipped_byte", "truncated"])
def test_another_key_or_a_damaged_file_is_refused(plain: bytes, case: str) -> None:
    blob = fb.encrypt(plain, KEY)
    if case == "flipped_byte":
        middle = len(blob) // 2
        blob = blob[:middle] + (b"A" if blob[middle:middle + 1] != b"A" else b"B") + blob[middle + 1:]
    elif case == "truncated":
        blob = blob[: len(blob) - 100]
    with pytest.raises(fb.FullBackupError) as err:
        fb.decrypt(blob, OTHER_KEY if case == "other_key" else KEY)
    assert err.value.key == "fbk_err_decrypt"


def test_an_old_backup_is_refused(plain: bytes) -> None:
    blob = fb.encrypt(plain, KEY)
    with pytest.raises(fb.FullBackupError) as err:
        fb.decrypt(blob, KEY, now=time.time() + 31 * 86400)
    assert err.value.key == "fbk_err_too_old" and err.value.params["max"] == fb.MAX_AGE_DAYS


def test_a_key_that_is_not_fernets_is_refused(plain: bytes) -> None:
    with pytest.raises(fb.FullBackupError) as err:
        fb.decrypt(fb.encrypt(plain, KEY), "hunter2")
    assert err.value.key == "fbk_err_key_format"


@pytest.mark.parametrize(
    ("edit", "key"),
    [
        (lambda n, b: f"vpnbot-full {fb.FORMAT_VERSION + 1}\n".encode() if n == "FORMAT" else b, "fbk_err_format_new"),
        (lambda n, b: b"something else\n" if n == "FORMAT" else b, "fbk_err_not_full"),
        (lambda n, b: b"EVIL\n" if n == "files/etc/vpn-bot/totp.key" else b, "fbk_err_damaged"),
        (lambda n, b: b[:200] + bytes([b[200] ^ 1]) + b[201:] if n == "db/vpn.db" else b, "fbk_err_damaged"),
    ],
    ids=["format_newer", "not_a_snapshot", "a_file_replaced", "the_db_changed"],
)
def test_a_broken_or_newer_snapshot_is_refused(plain: bytes, edit: Any, key: str) -> None:
    with pytest.raises(fb.FullBackupError) as err:
        fb.inspect(_rebuild(plain, edit), code_schema=CURRENT_SCHEMA_VERSION, bot_id=BOT_ID)
    assert err.value.key == key


def _manifest_edit(change: Any) -> Any:
    def edit(name: str, blob: bytes) -> bytes:
        if name != "manifest.json":
            return blob
        manifest = json.loads(blob)
        change(manifest)
        return json.dumps(manifest).encode()

    return edit


def test_a_record_beneath_a_link_is_refused_by_the_bot_too(plain: bytes) -> None:
    """The bot reads a snapshot the way the helper does: a record beneath a link (Z05-016)."""
    def link(manifest: dict[str, Any]) -> None:
        for rec in manifest["files"]:
            if rec["path"] == "/var/www/selfsteal":
                rec.update(type="symlink", target="/etc")

    with pytest.raises(fb.FullBackupError) as err:
        fb.inspect(_rebuild(plain, _manifest_edit(link)), code_schema=CURRENT_SCHEMA_VERSION, bot_id=BOT_ID)
    assert err.value.key == "fbk_err_damaged"


def test_junk_counts_in_the_manifest_are_not_a_crash(plain: bytes) -> None:
    """`int("many")` was a ValueError out of inspect, past every FullBackupError (Z05-023)."""
    def junk(manifest: dict[str, Any]) -> None:
        manifest["db"].update(users="many", keys=None, relays=True)

    info = fb.inspect(_rebuild(plain, _manifest_edit(junk)), code_schema=CURRENT_SCHEMA_VERSION, bot_id=BOT_ID)
    assert (info.users, info.keys, info.relays) == (0, 0, 0)


def test_a_backup_of_another_bot_is_refused(plain: bytes) -> None:
    with pytest.raises(fb.FullBackupError) as err:
        fb.inspect(plain, code_schema=CURRENT_SCHEMA_VERSION, bot_id=987654321)
    assert err.value.key == "fbk_err_other_bot" and err.value.params == {"theirs": BOT_ID, "ours": 987654321}


def test_a_database_newer_than_the_code_is_refused(plain: bytes) -> None:
    with pytest.raises(fb.FullBackupError) as err:
        fb.inspect(plain, code_schema=CURRENT_SCHEMA_VERSION - 1, bot_id=BOT_ID)
    assert err.value.key == "fbk_err_schema_new"


def test_the_old_db_only_offsite_backup_is_not_a_full_one() -> None:
    import sqlite3

    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE t (x)")
    image = conn.serialize()
    with pytest.raises(fb.FullBackupError) as err:
        fb.inspect(image, code_schema=CURRENT_SCHEMA_VERSION, bot_id=BOT_ID)
    assert err.value.key == "fbk_err_not_full"


# The helper-nonroot model: the bot's user owns /run/vpn-bot and full-backup/ in it, so it can
# swap a name there for a symlink while root writes the snapshot. Driven in a child interpreter
# (the helper is loaded the way the launcher runs it), with os.fsync hooked to do the swap at the
# widest moment: the tmp file written, its mode and owner not yet set.
_SWAP_DRIVER = """\
import importlib.machinery, importlib.util, os, sys
from pathlib import Path
loader = importlib.machinery.SourceFileLoader("vpn_bot_wizard_backup", sys.argv[1])
spec = importlib.util.spec_from_loader(loader.name, loader)
mod = importlib.util.module_from_spec(spec)
sys.modules[loader.name] = mod
loader.exec_module(mod)
out_dir, victim = Path(sys.argv[2]), sys.argv[3]
real_fsync = os.fsync
def fsync(fd):
    real_fsync(fd)
    for tmp in out_dir.glob(".7.tar.gz.*"):
        if not tmp.is_symlink():
            tmp.rename(out_dir.parent / "stolen")
            tmp.symlink_to(victim)
os.fsync = fsync
sys.exit(mod.lib.contract_main(mod.MODE, mod.HANDLERS, ["apply", "--run", "7"]))
"""


def test_the_snapshot_is_never_written_through_a_symlink_the_bots_user_swaps_in(tmp_path: Path) -> None:
    """Root never chmods/chowns a file the bot's user points it at (Z05-001): the mode and
    the owner are set on the tmp's fd, the names resolved against the directory's fd with
    O_NOFOLLOW — and verify does not follow the symlink left in place of the snapshot."""
    source = make_source(tmp_path / "host")
    victim = source.write("/etc/victim.conf", "secret\n", mode=0o644)
    out_dir = source.file("/run/vpn-bot/full-backup")
    out_dir.mkdir(mode=0o700)
    driver = tmp_path / "driver.py"
    driver.write_text(_SWAP_DRIVER, encoding="utf-8")
    from test_wizard_helpers import WIZ

    proc = source.run([str(driver), str(WIZ / "vpn-bot-wizard-backup"), str(out_dir), str(victim)])
    assert (tmp_path / "host" / "root" / "run" / "vpn-bot" / "stolen").exists(), proc.stdout + proc.stderr
    assert victim.stat().st_mode & 0o7777 == 0o644, "root changed the mode of the file the symlink points at"
    assert victim.read_text(encoding="utf-8") == "secret\n"
    verify = source.wizard("vpn-bot-wizard-backup", "verify", 7)
    assert verify.returncode == 4 and victim.read_text(encoding="utf-8") == "secret\n"


def test_a_full_backup_directory_swapped_for_a_symlink_is_refused(tmp_path: Path) -> None:
    source = make_source(tmp_path / "host")
    elsewhere = source.file("/etc/elsewhere")
    elsewhere.mkdir(mode=0o755)
    source.file("/run/vpn-bot/full-backup").symlink_to(elsewhere)
    result = source.wizard("vpn-bot-wizard-backup", "apply", 8)
    assert result.returncode != 0 and "is not a directory" in result.stderr
    assert elsewhere.stat().st_mode & 0o7777 == 0o755 and not any(elsewhere.iterdir())
    assert source.wizard("vpn-bot-wizard-backup", "rollback", 8).returncode == 0


# --------------------------------------------------------------------------- #
# The service
# --------------------------------------------------------------------------- #
class Store:
    def __init__(self) -> None:
        self.meta: dict[str, str] = {}

    async def get_meta(self, key: str) -> str | None:
        return self.meta.get(key)

    async def set_meta(self, key: str, value: str) -> None:
        self.meta[key] = value


class Audit:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    async def write_best_effort(self, **kw: Any) -> None:
        self.rows.append(kw)


class Users:
    async def require_superadmin(self, user_id: int) -> object:
        return object()


class Wizard:
    def __init__(self) -> None:
        self.after_success: dict[str, Any] = {}
        self.after_finish: dict[str, Any] = {}
        self.listeners: list[Any] = []
        self.ticks: list[Any] = []
        self.schedulers: list[Any] = []
        self.started: list[tuple[int | None, str, dict[str, Any], dict[str, Any]]] = []
        self.running: WizardRun | None = None
        self.alive: bool | None = False

    def register_after_success(self, mode: str, hook: Any) -> None:
        self.after_success[mode] = hook

    def register_after_finish(self, mode: str, hook: Any) -> None:
        self.after_finish[mode] = hook

    def add_finish_listener(self, hook: Any) -> None:
        self.listeners.append(hook)

    def add_tick_hook(self, hook: Any) -> None:
        self.ticks.append(hook)

    def add_scheduler(self, hook: Any) -> None:
        self.schedulers.append(hook)

    def installed(self) -> bool:
        return True

    async def active(self) -> WizardRun | None:
        return self.running

    async def unit_alive(self, run_id: int) -> bool | None:
        return self.alive

    async def start(self, actor: int | None, mode: str, raw: dict[str, Any] | None = None, **kw: Any) -> WizardRun:
        self.started.append((actor, mode, dict(raw or {}), kw))
        return wizard_run(id=40 + len(self.started), mode=mode, origin=kw.get("origin", "manual"))


class Relays:
    def __init__(self) -> None:
        self.calls: list[tuple[int, int, str, str, str]] = []

    async def change_forward(self, actor: int, relay_id: int, *, target_host: str, tcp: str, udp: str) -> object:
        if relay_id == 3:
            raise ServiceError("relay занят", key="relay_busy")
        self.calls.append((actor, relay_id, target_host, tcp, udp))
        return object()


class RelaysRepo:
    async def list_all(self) -> list[Any]:
        agent = SimpleNamespace(target_host="vpn.example.net", tcp_ports=(443,), udp_ports=(443,), last_status={}, uninstalled=False)
        return [
            SimpleNamespace(id=1, name="he1", enabled=True, agent=agent),
            SimpleNamespace(id=2, name="spare", enabled=True, agent=agent),
            SimpleNamespace(id=3, name="busy", enabled=True, agent=agent),
            SimpleNamespace(id=4, name="manual", enabled=True, agent=None),
            SimpleNamespace(id=5, name="off", enabled=False, agent=agent),
        ]


class Firewall:
    def __init__(self) -> None:
        self.reasons: list[str] = []

    async def apply(self, reason: str) -> object:
        self.reasons.append(reason)
        return SimpleNamespace(ok=True, summary="3 rule(s)")


class World:
    def __init__(self, tmp: Path, *, key: str = KEY) -> None:
        self.wizard = Wizard()
        self.store = Store()
        self.audit = Audit()
        self.relays = Relays()
        self.firewall = Firewall()
        self.staging = tmp / "run"
        self.state = tmp / "state"
        self.staging.mkdir(parents=True)
        self.state.mkdir(parents=True)
        self.sent: list[tuple[int, bytes, str, str]] = []
        self.messages: list[tuple[int, str]] = []
        self.markups: list[object] = []
        self.svc = fb.FullBackupService(
            wizard=self.wizard,  # type: ignore[arg-type]
            store=self.store, audit=self.audit, users=Users(), staging_root=self.staging,  # type: ignore[arg-type]
            key=lambda: key, interval=604800, scheduled=True, bot_token=TOKEN_B, admins=lambda: [ADMIN, 2],
            state_dir=self.state, relays=self.relays, relays_repo=RelaysRepo(), firewall=self.firewall,
        )

        async def send_document(chat: int, data: bytes, name: str, caption: str) -> bool:
            self.sent.append((chat, data, name, caption))
            return True

        async def send_message(chat: int, text: str, reply_markup: object = None) -> int | None:
            self.messages.append((chat, text))
            self.markups.append(reply_markup)
            return 900 + len(self.messages)

        self.svc.send_document = send_document
        self.svc.send_message = send_message

    def leave_snapshot(self, run_id: int, data: bytes) -> Path:
        path = self.svc.backup_path(run_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


def test_the_service_registers_its_hooks(world: World) -> None:
    assert set(world.wizard.after_success) == {"backup", "restore"}
    assert set(world.wizard.after_finish) == {"backup"}
    assert world.wizard.listeners and world.wizard.ticks and world.wizard.schedulers


async def test_a_manual_backup_is_encrypted_sent_to_its_chat_and_the_plaintext_removed(world: World, plain: bytes) -> None:
    path = world.leave_snapshot(5, plain)
    note = await world.svc._after_backup(wizard_run(id=5, mode="backup", chat_id=ADMIN, state="succeeded"))
    assert not path.exists()
    ((chat, blob, name, _caption),) = world.sent
    assert chat == ADMIN and name.startswith("vpnbot_full_") and name.endswith(".tar.gz.enc")
    assert fb.decrypt(blob, KEY) == plain and plain[:200] not in blob
    assert note is not None and name in note and "1/1" in note
    assert world.store.meta[fb.META_LAST]
    assert world.audit.rows[-1]["action"] == "full_backup_sent"


async def test_the_scheduled_backup_goes_to_every_superadmin(world: World, plain: bytes) -> None:
    world.leave_snapshot(6, plain)
    await world.svc._after_backup(wizard_run(id=6, mode="backup", chat_id=None, origin="scheduled", state="succeeded"))
    assert [s[0] for s in world.sent] == [ADMIN, 2]


async def test_without_a_key_nothing_is_sent_and_no_plaintext_stays(tmp_path: Path, plain: bytes) -> None:
    world = World(tmp_path, key="")
    path = world.leave_snapshot(7, plain)
    note = await world.svc._after_backup(wizard_run(id=7, mode="backup", state="succeeded"))
    assert world.sent == [] and not path.exists() and note and "OFFSITE_BACKUP_ENCRYPTION_KEY" in note
    with pytest.raises(fb.FullBackupError) as err:
        await world.svc.start_backup(ADMIN, chat_id=ADMIN, message_id=1)
    assert err.value.key == "fbk_err_no_key"


async def test_a_failed_backup_run_leaves_no_plaintext(world: World, plain: bytes) -> None:
    path = world.leave_snapshot(8, plain)
    await world.svc._discard_backup(wizard_run(id=8, mode="backup", state="failed"))
    assert not path.exists()


async def test_the_scheduled_backup_runs_when_due_and_backs_off_after_an_attempt(world: World) -> None:
    run = await world.svc.maybe_scheduled()
    assert run is not None and world.wizard.started[-1][:2] == (None, "backup")
    assert world.wizard.started[-1][3] == {"origin": "scheduled"}
    assert await world.svc.maybe_scheduled() is None  # the attempt waits an hour
    world.store.meta[fb.META_ATTEMPT] = "2000-01-01T00:00:00+00:00"
    from datetime import datetime, timezone

    world.store.meta[fb.META_LAST] = datetime.now(timezone.utc).isoformat()
    assert await world.svc.maybe_scheduled() is None  # the last one is recent
    world.wizard.running = wizard_run()
    world.store.meta[fb.META_LAST] = "2000-01-01T00:00:00+00:00"
    assert await world.svc.maybe_scheduled() is None  # something else runs


def test_an_upload_opens_with_the_configured_key_or_the_one_given(world: World, plain: bytes) -> None:
    got, info = world.svc.open_upload(fb.encrypt(plain, KEY))
    assert got == plain and info.bot_id == BOT_ID
    with pytest.raises(fb.FullBackupError) as err:
        world.svc.open_upload(fb.encrypt(plain, OTHER_KEY))
    assert err.value.key == "fbk_err_decrypt"
    got, _ = world.svc.open_upload(fb.encrypt(plain, OTHER_KEY), OTHER_KEY)
    assert got == plain


def test_staging_is_private_and_the_digest_is_the_plaintexts(world: World, plain: bytes) -> None:
    import hashlib

    digest = world.svc.stage(plain)
    assert digest == hashlib.sha256(plain).hexdigest()[:16]
    assert world.svc.upload_path.read_bytes() == plain
    assert world.svc.upload_path.stat().st_mode & 0o777 == 0o600
    assert world.svc.upload_path.parent.stat().st_mode & 0o777 == 0o700
    world.svc.discard_upload()
    assert not world.svc.upload_path.exists()


async def test_a_restore_queues_the_ip_change_and_the_tick_starts_it_once_the_unit_is_gone(world: World) -> None:
    (world.state / f"21.{fb.RESULT_ARTIFACT}").write_text(json.dumps(
        {"ip_change": True, "ip_old": IP_A, "ip_new": IP_B, "created_at": "t", "source_host": "old"}), encoding="utf-8")
    restore = wizard_run(id=21, mode="restore", state="succeeded", started_by=ADMIN, chat_id=ADMIN)
    note = await world.svc._after_restore(restore)
    assert note == f"UFW: 3 rule(s)\n🌐 {IP_A} → {IP_B}" and await world.svc.chain_pending()
    assert world.firewall.reasons == ["restoring a backup"]
    assert world.audit.rows[-1]["action"] == "restore_applied"
    world.wizard.alive = True
    assert await world.svc.tick() is True and world.wizard.started == []  # the restore's unit still runs
    world.wizard.alive = False
    assert await world.svc.tick() is False
    ((actor, mode, params, kw),) = world.wizard.started
    assert (actor, mode, params) == (ADMIN, "ipchange", {"old": IP_A, "new": IP_B})
    assert kw["confirmed"] is True and kw["chat_id"] == ADMIN and kw["message_id"] == 901
    assert await world.svc.tick() is False and len(world.wizard.started) == 1  # started once
    # The IP change succeeded: the relays with an agent (not one that is off) re-pointed.
    ipc = wizard_run(id=41, mode="ipchange", state="succeeded")
    await world.svc._on_finished(ipc)
    assert world.relays.calls == [(ADMIN, n, "vpn.example.net", "443", "443") for n in (1, 2)]
    text = world.messages[-1][1]
    assert "✅ he1" in text and "✅ spare" in text and "❌ busy" in text and "manual" not in text
    assert world.markups == [None, with_ok()], "the progress is edited by the wizard, the result may go"
    assert not await world.svc.chain_pending()


async def test_a_failed_ip_change_after_a_restore_says_so(world: World) -> None:
    (world.state / f"22.{fb.RESULT_ARTIFACT}").write_text(json.dumps(
        {"ip_change": True, "ip_old": IP_A, "ip_new": IP_B}), encoding="utf-8")
    await world.svc._after_restore(wizard_run(id=22, mode="restore", state="succeeded", chat_id=ADMIN))
    await world.svc.tick()
    await world.svc._on_finished(wizard_run(id=41, mode="ipchange", state="rolled_back"))
    assert world.relays.calls == []
    assert IP_B in world.messages[-1][1] and "❌" in world.messages[-1][1] and world.markups[-1] == with_ok()
    assert not await world.svc.chain_pending()


async def test_a_restore_on_the_same_address_queues_nothing(world: World) -> None:
    (world.state / f"23.{fb.RESULT_ARTIFACT}").write_text(json.dumps(
        {"ip_change": False, "ip_old": IP_B, "ip_new": IP_B}), encoding="utf-8")
    assert await world.svc._after_restore(wizard_run(id=23, mode="restore", state="succeeded")) == "UFW: 3 rule(s)"
    assert not await world.svc.chain_pending()
    assert await world.svc.tick() is False and world.wizard.started == []


# --------------------------------------------------------------------------- #
# The screen: the key typed into the chat
# --------------------------------------------------------------------------- #
@pytest.fixture(autouse=True)
def _private_chat(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fakes are not aiogram Messages; the private-chat guard is tested elsewhere."""

    async def yes(*_: Any) -> bool:
        return True

    monkeypatch.setattr(admin_backup, "ensure_private_callback", yes)
    monkeypatch.setattr(admin_backup, "ensure_private_message", yes)


def _fsm() -> FSMContext:
    return FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=ADMIN, user_id=ADMIN))


class HandlerWizard(Wizard):
    def __init__(self) -> None:
        super().__init__()
        self.lock = asyncio.Lock()

    def exclusive(self) -> Any:
        return self.lock

    async def snapshot(self, run_id: int) -> Any:
        from services.wizard import StatusSnapshot

        return StatusSnapshot()


async def test_the_typed_key_is_deleted_first_and_never_echoed(tmp_path: Path, plain: bytes) -> None:
    world = World(tmp_path, key="")
    wizard = HandlerWizard()
    world.svc.wizard = wizard  # type: ignore[assignment]
    services = SimpleNamespace(full_backup=world.svc, wizard=wizard, users=Users(), totp=None)
    world.svc.hold(ADMIN, fb.encrypt(plain, OTHER_KEY))
    state = _fsm()
    await state.set_state(RestoreStates.key)
    wrong = FakeMessage(KEY)
    await admin_backup.restore_key_input(wrong, state, services)  # type: ignore[arg-type]
    assert wrong.deleted and KEY not in wrong.everything()
    assert await state.get_state() == RestoreStates.key.state and wizard.started == []
    right = FakeMessage(OTHER_KEY)
    await admin_backup.restore_key_input(right, state, services)  # type: ignore[arg-type]
    assert right.deleted and OTHER_KEY not in right.everything()
    assert await state.get_state() is None
    ((_, mode, params, _kw),) = wizard.started
    assert mode == "restore" and params["digest"] == world.svc.stage(plain)
    assert world.svc.held(ADMIN) is None
    text = right.everything()
    assert "111" in text and "222" in text  # the backup's superadmins, and that this user is not one of them
    assert "s3cret-pw" not in text and "PRIVATE-A" not in text


async def test_without_a_held_upload_the_key_prompt_asks_for_the_file_again(tmp_path: Path) -> None:
    world = World(tmp_path, key="")
    services = SimpleNamespace(full_backup=world.svc, wizard=HandlerWizard(), users=Users(), totp=None)
    state = _fsm()
    await state.set_state(RestoreStates.key)
    msg = FakeMessage(OTHER_KEY)
    await admin_backup.restore_key_input(msg, state, services)  # type: ignore[arg-type]
    assert msg.deleted and await state.get_state() == RestoreStates.file.state


# --------------------------------------------------------------------------- #
# The screen: the menu, the download, the upload
# --------------------------------------------------------------------------- #
class FakeBot:
    def __init__(self, data: bytes) -> None:
        self.data = data

    async def download(self, _document: Any, destination: Any) -> None:
        destination.write(self.data)


def _services(world: World, wizard: HandlerWizard) -> Any:
    world.svc.wizard = wizard  # type: ignore[assignment]
    return SimpleNamespace(full_backup=world.svc, wizard=wizard, users=Users(), totp=None,
                           settings=SimpleNamespace(offsite_backup_interval=604800))


def _document_message(size: int) -> FakeMessage:
    msg = FakeMessage("")
    msg.document = SimpleNamespace(file_size=size, file_name="vpnbot_full_x.tar.gz.enc")  # type: ignore[attr-defined]
    return msg


async def test_the_menu_says_whether_a_backup_can_be_taken(tmp_path: Path) -> None:
    from test_admin_fallback_ui import FakeCallback

    for key, expect in ((KEY, "✅"), ("", "❌")):
        world = World(tmp_path / (key[:4] or "nokey"), key=key)
        cb = FakeCallback("bkp:menu")
        await admin_backup.backup_menu(cb, _fsm(), _services(world, HandlerWizard()))  # type: ignore[arg-type]
        text, markup = cb.message.edits[-1]
        assert "OFFSITE_BACKUP_ENCRYPTION_KEY" in text and expect in text.split("OFFSITE_BACKUP_ENCRYPTION_KEY")[1][:6]
        assert [b.callback_data for row in markup.inline_keyboard for b in row] == ["bkp:download", "bkp:restore", "wiz:menu"]


async def test_download_without_a_key_starts_nothing(tmp_path: Path) -> None:
    from test_admin_fallback_ui import FakeCallback

    world = World(tmp_path, key="")
    wizard = HandlerWizard()
    cb = FakeCallback("bkp:download")
    await admin_backup.backup_download(cb, _fsm(), _services(world, wizard))  # type: ignore[arg-type]
    assert wizard.started == [] and cb.alerts[-1][1] is True


async def test_download_starts_a_backup_run_on_this_message(world: World) -> None:
    from test_admin_fallback_ui import FakeCallback

    wizard = HandlerWizard()
    cb = FakeCallback("bkp:download")
    await admin_backup.backup_download(cb, _fsm(), _services(world, wizard))  # type: ignore[arg-type]
    ((actor, mode, _params, kw),) = wizard.started
    assert (actor, mode) == (ADMIN, "backup") and kw["message_id"] == cb.message.message_id
    assert cb.message.edits  # the run's view


async def test_a_run_already_active_refuses_the_download_and_the_upload(world: World) -> None:
    from test_admin_fallback_ui import FakeCallback

    wizard = HandlerWizard()
    wizard.running = wizard_run(mode="update")
    for handler, data in ((admin_backup.backup_download, "bkp:download"), (admin_backup.restore_upload, "bkp:restore")):
        cb = FakeCallback(data)
        state = _fsm()
        await handler(cb, state, _services(world, wizard))  # type: ignore[operator]
        assert cb.alerts[-1][1] is True and await state.get_state() is None
    assert wizard.started == []


async def test_the_upload_with_this_hosts_key_starts_the_restores_plan(world: World, plain: bytes) -> None:
    from test_admin_fallback_ui import FakeCallback

    wizard = HandlerWizard()
    services = _services(world, wizard)
    state = _fsm()
    cb = FakeCallback("bkp:restore")
    await admin_backup.restore_upload(cb, state, services)  # type: ignore[arg-type]
    assert await state.get_state() == RestoreStates.file.state
    assert "vpnbot_full_" in cb.message.edits[-1][0]
    blob = fb.encrypt(plain, KEY)
    msg = _document_message(len(blob))
    await admin_backup.restore_file_input(msg, state, services, FakeBot(blob))  # type: ignore[arg-type]
    ((_, mode, params, _kw),) = wizard.started
    assert mode == "restore" and params == {"digest": fb.hashlib.sha256(plain).hexdigest()[:16]}
    assert world.svc.upload_path.read_bytes() == plain
    assert await state.get_state() is None
    assert "111" in msg.everything()


async def test_the_upload_is_opened_and_staged_off_the_event_loop(world: World, plain: bytes) -> None:
    """Fernet, gunzip, untar and the sha256 of up to 20 MiB, then the staging write: never on
    the event loop's thread, where they froze every other chat (Z05-010)."""
    import threading

    wizard = HandlerWizard()
    services = _services(world, wizard)
    state = _fsm()
    await state.set_state(RestoreStates.file)
    loop_thread = threading.get_ident()
    threads: dict[str, int] = {}
    svc = world.svc
    real_open, real_stage = svc.open_upload, svc.stage

    def open_upload(blob: bytes, key: str | None = None) -> Any:
        threads["open"] = threading.get_ident()
        return real_open(blob, key)

    def stage(data: bytes) -> str:
        threads["stage"] = threading.get_ident()
        return real_stage(data)

    svc.open_upload = open_upload  # type: ignore[method-assign]
    svc.stage = stage  # type: ignore[method-assign]
    blob = fb.encrypt(plain, KEY)
    await admin_backup.restore_file_input(_document_message(len(blob)), state, services, FakeBot(blob))  # type: ignore[arg-type]
    assert wizard.started, "the restore's plan started"
    assert set(threads) == {"open", "stage"} and loop_thread not in threads.values()


async def test_an_upload_this_hosts_key_does_not_open_asks_for_the_key(world: World, plain: bytes) -> None:
    wizard = HandlerWizard()
    services = _services(world, wizard)
    state = _fsm()
    await state.set_state(RestoreStates.file)
    blob = fb.encrypt(plain, OTHER_KEY)
    msg = _document_message(len(blob))
    await admin_backup.restore_file_input(msg, state, services, FakeBot(blob))  # type: ignore[arg-type]
    assert await state.get_state() == RestoreStates.key.state and world.svc.held(ADMIN) == blob
    assert wizard.started == [] and "OFFSITE_BACKUP_ENCRYPTION_KEY" in msg.everything()


@pytest.mark.parametrize("case", ["not_a_document", "too_big", "another_bot"])
async def test_an_upload_that_cannot_be_restored_is_refused_before_a_run(world: World, plain: bytes, case: str) -> None:
    wizard = HandlerWizard()
    services = _services(world, wizard)
    state = _fsm()
    await state.set_state(RestoreStates.file)
    blob = fb.encrypt(plain, KEY)
    if case == "not_a_document":
        msg = FakeMessage("some text")
        msg.document = None  # type: ignore[attr-defined]
    elif case == "too_big":
        msg = _document_message(fb.MAX_DOCUMENT_BYTES + 1)
    else:
        world.svc.bot_id = 987654321
        msg = _document_message(len(blob))
    await admin_backup.restore_file_input(msg, state, services, FakeBot(blob))  # type: ignore[arg-type]
    assert wizard.started == [] and not world.svc.upload_path.exists()
    assert await state.get_state() == RestoreStates.file.state
