"""The bot's part of «🔑 Ротация REALITY», «🚨 Компрометация» and «⬆️ Xray / Hysteria2»
(services/reality_rotation.py, services/compromise.py, services/core_update.py) on a real SQLite
database and the real repositories; the root helpers are tests/test_wizard_*_mode.py.

* REALITY: the keys that STORE the old shared shortId move to the new one (a managed shortId is not
  touched), journaled first; a run that does not succeed is put back; a success opens the grace and
  arms «обновите ключ» for the links imported by hand (direct and relay, not a subscription child).
* Compromise: the preview counts who must re-import; apply rotates every ticked secret (the hy2
  secret, the subscription token, the SOCKS5 password through the adapter's stdin path); one
  message per user, a button per link; TOTP re-encrypted with the key file's first key.
* The core: the version a run's verify found healthy is pinned in schema_meta.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from stage_log import StageLog
from cryptography.fernet import Fernet, InvalidToken

from adapters.clock import ClockProvider
from db.database import Database
from models.dto import TelegramUserProfile, WizardRun
from models.enums import KeyBundleStatus, ProxyAccessStatus, ProxyAccessType, UserRole, VpnKeyType
from repositories.audit_log import AuditLogRepository
from repositories.failover import FailoverRepository
from repositories.key_bundles import KeyBundleRepository
from repositories.proxy_accesses import ProxyAccessRepository
from repositories.relays import RelayRepository
from repositories.totp import TotpRepository
from repositories.users import UserRepository
from repositories.vpn_keys import VpnKeyRepository
from services.audit import AuditService
from services.compromise import META_NOTICE as CMP_NOTICE
from services.compromise import CompromiseService, notice_keyboard, notice_text
from services.core_update import META_PINS, CoreUpdateService, version_of
from services.errors import InvalidOperation
from services.ip_change import NoticeResult
from services.reality_rotation import META_GRACE, META_JOURNAL, META_NOTICE, RealityError, RealityRotationService
from services.totp import TotpKeyFile, TotpService
from services.wizard import Ask, parse_status

pytestmark = pytest.mark.timeout(60)

ADMIN = 1
ALICE, BOB, CAROL = 101, 102, 103
NOW = "2026-12-01T10:00:00+00:00"
OLD_SID, NEW_SID = "ab12cd34", "ef567890"


class Users:
    async def require_superadmin(self, user_id: int) -> object:
        if user_id != ADMIN:
            raise PermissionError("not a superadmin")
        return object()


class Wizard:
    def __init__(self) -> None:
        self.finish: dict[str, Any] = {}
        self.success: dict[str, Any] = {}
        self.ticks: list[Any] = []
        self.started: list[tuple[str, dict[str, object]]] = []
        self.status = ""

    def register_after_finish(self, mode: str, hook: Any) -> None:
        self.finish[mode] = hook

    def register_after_success(self, mode: str, hook: Any) -> None:
        self.success[mode] = hook

    def add_tick_hook(self, hook: Any) -> None:
        self.ticks.append(hook)

    async def active(self) -> None:
        return None

    async def snapshot(self, run_id: int) -> Any:
        return parse_status(self.status)

    async def start(self, actor: int, mode: str, params: dict[str, object], **_: Any) -> WizardRun:
        self.started.append((mode, dict(params)))
        return run_of(mode, {k: "1" if v is True else "0" if v is False else str(v) for k, v in params.items()})


def run_of(mode: str, params: dict[str, str], *, run_id: int = 9, state: str = "running") -> WizardRun:
    return WizardRun(
        id=run_id, mode=mode, state=state, phase="execute", current_step="apply", params=params, started_by=ADMIN,
        origin="manual", chat_id=ADMIN, message_id=1, log_path="", summary="", plan_ready=False,
        active=state == "running", created_at=NOW, updated_at=NOW, finished_at=None, reported_at=None,
    )


def ask(what: str, **fields: Any) -> Ask:
    return Ask(what=what, nonce="0123456789abcdef", fields=fields)


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[Database]:
    database = Database(tmp_path / "vpn.db")
    await database.connect()
    await database.bootstrap()
    users = UserRepository(database)
    for uid in (ADMIN, ALICE, BOB, CAROL):
        await users.upsert_profile(TelegramUserProfile(uid, f"u{uid}", "U"),
                                   UserRole.SUPERADMIN if uid == ADMIN else UserRole.APPROVED_USER, NOW)
    try:
        yield database
    finally:
        await database.close()


async def add_key(db: Database, owner: int, key_type: VpnKeyType, payload: dict[str, Any], *, relay: str | None = None,
                  label: str | None = None) -> int:
    repo = VpnKeyRepository(db)
    key = await repo.create_pending(owner_user_id=owner, username=None, key_type=key_type, note=None, payload=payload,
                                   public_payload={k: v for k, v in payload.items() if k == "short_id"}, created_by=ADMIN,
                                   now=NOW, email_label=label, relay=relay)
    await repo.mark_active(key.id, NOW, payload=payload, public_payload={k: v for k, v in payload.items() if k == "short_id"})
    return key.id


def audit(db: Database) -> AuditService:
    return AuditService(AuditLogRepository(db), ClockProvider(), UserRepository(db))


def reality_service(db: Database, tmp_path: Path, wizard: Wizard | None = None) -> RealityRotationService:
    settings = SimpleNamespace(xray_config_path=tmp_path / "config.json", xray_reality_public_key="PUB", xray_short_id=OLD_SID,
                               xray_manage_short_ids=False)
    return RealityRotationService(store=db, settings=settings, vpn_keys=VpnKeyRepository(db),  # type: ignore[arg-type]
                                  failover=FailoverRepository(db), users=Users(), audit=audit(db), clock=ClockProvider(),
                                  answer_dir=tmp_path / "answers", wizard=wizard)  # type: ignore[arg-type]


# --------------------------------------------------------------------------- #
# REALITY
# --------------------------------------------------------------------------- #
async def test_the_keys_storing_the_shared_short_id_move_and_a_managed_one_stays(db: Database, tmp_path: Path) -> None:
    await RelayRepository(db).create(name="he1", label="HE", host="198.51.100.7",
                                     source_ips=(ipaddress.IPv4Network("198.51.100.7/32"),), now=NOW)
    shared = await add_key(db, ALICE, VpnKeyType.XRAY, {"uuid": "u1", "short_id": OLD_SID})
    relayed = await add_key(db, BOB, VpnKeyType.XRAY, {"uuid": "u2", "short_id": OLD_SID}, relay="he1")
    managed = await add_key(db, CAROL, VpnKeyType.XRAY, {"uuid": "u3", "short_id": OLD_SID, "short_id_managed": True})
    svc = reality_service(db, tmp_path, Wizard())
    run = run_of("reality", {"stage": "rotate", "key": "0", "sid": "1", "grace": "1"})
    plan = await svc.asks.answer_now(run, ask("plan", stage="rotate", sid=1, old_sid=OLD_SID, new_sid=NEW_SID))
    assert plan["ok"] and plan["keys"] == 2 and plan["standalone"] == 3 and plan["owners"] == 3
    done = await svc.asks.answer_now(run, ask("apply", old_sid=OLD_SID, new_sid=NEW_SID))
    assert done["ok"], done
    repo = VpnKeyRepository(db)
    for key_id, want in ((shared, NEW_SID), (relayed, NEW_SID), (managed, OLD_SID)):
        key = await repo.get_by_id(key_id)
        assert key is not None and key.payload["short_id"] == want and key.public_payload["short_id"] == want
    assert json.loads(await db.get_meta(META_JOURNAL) or "{}")["keys"] == [shared, relayed]
    verified = await svc.asks.answer_now(run, ask("verify", stage="rotate", sid=1, old_sid=OLD_SID, new_sid=NEW_SID))
    assert verified["ok"], verified


async def test_a_run_that_does_not_succeed_puts_the_keys_back(db: Database, tmp_path: Path) -> None:
    key_id = await add_key(db, ALICE, VpnKeyType.XRAY, {"uuid": "u1", "short_id": OLD_SID})
    svc = reality_service(db, tmp_path, Wizard())
    run = run_of("reality", {"stage": "rotate", "key": "1", "sid": "1", "grace": "1"})
    await svc.asks.answer_now(run, ask("apply", old_sid=OLD_SID, new_sid=NEW_SID))
    note = await svc.after_finish(run_of("reality", run.params, state="rolled_back"))
    assert note is not None and "1 key(s)" in note
    key = await VpnKeyRepository(db).get_by_id(key_id)
    assert key is not None and key.payload["short_id"] == OLD_SID
    assert await svc.grace() is None and not await db.get_meta(META_JOURNAL)


async def test_a_success_opens_the_grace_and_arms_the_notice(db: Database, tmp_path: Path) -> None:
    await add_key(db, ALICE, VpnKeyType.XRAY, {"uuid": "u1", "short_id": OLD_SID})
    await add_key(db, BOB, VpnKeyType.XRAY, {"uuid": "u2", "short_id": OLD_SID})
    svc = reality_service(db, tmp_path, Wizard())
    run = run_of("reality", {"stage": "rotate", "key": "1", "sid": "1", "grace": "1"}, state="succeeded")
    await svc.asks.answer_now(run, ask("apply", old_sid=OLD_SID, new_sid=NEW_SID))
    note = await svc.after_finish(run)
    assert note is not None and "2 user(s)" in note
    grace = await svc.grace()
    assert grace is not None and (grace["old_sid"], grace["new_sid"]) == (OLD_SID, NEW_SID)
    notice = json.loads(await db.get_meta(META_NOTICE) or "{}")
    assert notice["reason"] == "reality" and notice["key"] is True and notice["with_relays"] is True
    with pytest.raises(RealityError):
        await svc.start(ADMIN, key=False, sid=True)
    # The end of the grace: refused while a key still stores the old shortId — none does now.
    plan = await svc.asks.answer_now(run, ask("plan", stage="finish", old_sid=OLD_SID))
    assert plan["blocking"] == []
    await svc.after_finish(run_of("reality", {"stage": "finish", "old_sid": OLD_SID}, state="succeeded"))
    assert await svc.grace() is None


async def test_finish_is_refused_while_a_key_stores_the_old_short_id(db: Database, tmp_path: Path) -> None:
    await add_key(db, ALICE, VpnKeyType.XRAY, {"uuid": "u1", "short_id": OLD_SID})
    svc = reality_service(db, tmp_path)
    plan = await svc.asks.answer_now(run_of("reality", {}), ask("plan", stage="finish", old_sid=OLD_SID))
    assert plan["blocking"] and "still store the shortId" in plan["blocking"][0]


# --------------------------------------------------------------------------- #
# Compromise
# --------------------------------------------------------------------------- #
class FakeSocks5:
    def __init__(self, accesses: ProxyAccessRepository) -> None:
        self.accesses = accesses
        self.rotated: list[int] = []

    async def rotate_password(self, access_id: int) -> None:
        self.rotated.append(access_id)


class FakeHysteria:
    def __init__(self, repo: VpnKeyRepository) -> None:
        self.repo = repo

    async def rotate_secret(self, key_id: int) -> None:
        key = await self.repo.get_by_id(key_id)
        assert key is not None
        await self.repo.update_payload(key_id, {**key.payload, "secret": "fresh"}, dict(key.public_payload), NOW)


class FakeBot:
    def __init__(self) -> None:
        self.sent: list[tuple[int, str, Any]] = []

    async def send_message(self, chat_id: int, text: str, reply_markup: Any = None) -> None:
        self.sent.append((chat_id, text, reply_markup))


async def _socks5(db: Database, owner: int) -> int:
    repo = ProxyAccessRepository(db)
    access = await repo.create(owner_user_id=owner, username=None, access_type=ProxyAccessType.SOCKS5,
                               status=ProxyAccessStatus.ACTIVE, payload={"login": f"socks_{owner}"},
                               public_payload={"login": f"socks_{owner}"}, created_by=ADMIN, now=NOW)
    got = await repo.get_by_id(access.id)
    assert got is not None and got.status == ProxyAccessStatus.ACTIVE
    return access.id


def compromise_service(db: Database, tmp_path: Path, **extra: Any) -> CompromiseService:
    return CompromiseService(store=db, vpn_keys=VpnKeyRepository(db), bundles=KeyBundleRepository(db),
                             accesses=ProxyAccessRepository(db), failover=FailoverRepository(db), users=Users(),
                             audit=audit(db), clock=ClockProvider(), answer_dir=tmp_path / "answers", **extra)


async def test_compromise_previews_rotates_and_tells_each_user_once(db: Database, tmp_path: Path) -> None:
    hy2_alice = await add_key(db, ALICE, VpnKeyType.HYSTERIA2, {"secret": "old"}, label="hy2_a")
    bundles = KeyBundleRepository(db)
    bundle = await bundles.create(user_id=BOB, label="b1", now=NOW)
    old_token = bundle.token
    access = await _socks5(db, CAROL)
    socks5 = FakeSocks5(ProxyAccessRepository(db))
    svc = compromise_service(db, tmp_path, hysteria=FakeHysteria(VpnKeyRepository(db)), socks5=socks5)
    preview = await svc.preview(ADMIN, ["hy2", "subs", "socks5"])
    assert len(preview.users) == 3 and preview.hy2_keys == 1 and preview.subs == 1 and preview.socks5 == 1
    run = run_of("compromise", {"hy2": "1", "socks5": "1", "subs": "1", "reality": "0", "totp": "0"})
    plan = await svc.asks.answer_now(run, ask("plan"))
    assert plan["users"] == 3 and any("every old sub-URL dies" in b for b in plan["breaks"])
    done = await svc.asks.answer_now(run, ask("apply"))
    assert done["ok"], done
    key = await VpnKeyRepository(db).get_by_id(hy2_alice)
    assert key is not None and key.payload["secret"] == "fresh"
    fresh_bundle = await bundles.get_by_id(bundle.id)
    assert fresh_bundle is not None and fresh_bundle.token != old_token and fresh_bundle.status == KeyBundleStatus.ACTIVE
    assert socks5.rotated == [access]
    assert (await svc.asks.answer_now(run, ask("verify")))["ok"]
    note = await svc.after_finish(run_of("compromise", run.params, state="succeeded"))
    assert note is not None and "3 user(s)" in note
    bot = FakeBot()
    svc.bot = bot
    stages = StageLog()
    result = await svc.send_notice(ADMIN, on_stage=stages)
    assert stages == [("send", number, 3) for number in range(3)]
    assert (result.users, result.sent, result.failed) == (3, 3, 0)
    assert sorted(chat for chat, _t, _m in bot.sent) == [ALICE, BOB, CAROL]
    buttons = {chat: [b.callback_data for row in markup.inline_keyboard for b in row] for chat, _t, markup in bot.sent}
    assert f"key:open:{hy2_alice}" in buttons[ALICE]
    assert f"bundle:open:{bundle.id}" in buttons[BOB]
    assert "proxy:show" in buttons[CAROL]
    assert not await db.get_meta(CMP_NOTICE), "one broadcast: the notice is spent"


async def test_a_failed_item_is_reported_and_the_rest_is_kept(db: Database, tmp_path: Path) -> None:
    await add_key(db, ALICE, VpnKeyType.HYSTERIA2, {"secret": "old"}, label="hy2_a")
    await _socks5(db, CAROL)

    class Broken:
        async def rotate_password(self, access_id: int) -> None:
            raise RuntimeError("helper refused")

    svc = compromise_service(db, tmp_path, hysteria=FakeHysteria(VpnKeyRepository(db)), socks5=Broken())
    run = run_of("compromise", {"hy2": "1", "socks5": "1", "subs": "0", "reality": "0", "totp": "0"})
    done = await svc.asks.answer_now(run, ask("apply"))
    assert not done["ok"] and "socks5 #" in done["text"]
    key = (await VpnKeyRepository(db).list_active_hysteria2())[0]
    assert key.payload["secret"] == "fresh", "the hy2 rotation stays"


def test_the_notice_names_each_thing_and_has_its_button() -> None:
    what = {"hy2": [5], "xray": [6, 7], "subs": [3], "socks5": [9]}
    text = notice_text(what)
    assert "#5" in text and "#6, #7" in text
    data = [b.callback_data for row in notice_keyboard(what).inline_keyboard for b in row]
    assert data[:4] == ["key:open:5", "key:open:6", "key:open:7", "bundle:open:3"] and "proxy:show" in data


async def test_totp_is_re_encrypted_with_the_first_key_of_the_file(db: Database, tmp_path: Path) -> None:
    key_path = tmp_path / "totp.key"
    old = Fernet.generate_key()
    key_path.write_bytes(old + b"\n")
    key_path.chmod(0o600)
    totp = TotpService(repo=TotpRepository(db), audit=audit(db), clock=ClockProvider(), key_file=TotpKeyFile(key_path))
    token = Fernet(old).encrypt(b"secret-bytes").decode()
    await TotpRepository(db).save_pending(ADMIN, token, NOW)
    new = Fernet.generate_key()
    key_path.write_bytes(new + b"\n" + old + b"\n")   # what the helper writes first
    svc = compromise_service(db, tmp_path, totp=totp)
    answer = await svc.asks.answer_now(run_of("compromise", {"totp": "1"}), ask("totp"))
    assert answer["ok"] and answer["count"] == 1
    stored = (await TotpRepository(db).list_secrets())[0][1]
    assert Fernet(new).decrypt(stored.encode()) == b"secret-bytes"
    with pytest.raises(InvalidToken):
        Fernet(old).decrypt(stored.encode())
    key_path.write_bytes(new + b"\n")                  # then the new key alone
    assert await totp.undecryptable() == []
    verify = await svc.asks.answer_now(run_of("compromise", {"totp": "1"}), ask("verify"))
    assert verify["ok"], verify


# --------------------------------------------------------------------------- #
# The core's pin
# --------------------------------------------------------------------------- #
def test_versions_are_read_as_the_release_tags_write_them() -> None:
    assert version_of("xray", "Xray 26.1.0 (Xray, Penetrates Everything.) Custom (go1.25)") == "v26.1.0"
    assert version_of("hysteria2", "Version:\tv2.9.0\nBuildDate:\t2026") == "app/v2.9.0"
    assert version_of("xray", "garbage") == ""


async def test_a_healthy_core_run_pins_its_version(db: Database, tmp_path: Path) -> None:
    wizard = Wizard()
    svc = CoreUpdateService(store=db, shell=SimpleNamespace(), users=Users(), audit=audit(db), wizard=wizard)  # type: ignore[arg-type]
    assert "core" in wizard.success
    wizard.status = json.dumps({"event": "launched", "phase": "execute"}) + "\n" + json.dumps(
        {"event": "core", "component": "xray", "version": "v26.1.0", "previous": "v25.10.15"}) + "\n"
    note = await svc.after_success(run_of("core", {"component": "xray"}, state="succeeded"))
    assert note == "📌 xray v26.1.0 pinned"
    assert json.loads(await db.get_meta(META_PINS) or "{}") == {"xray": "v26.1.0"}
    assert await svc.after_success(run_of("core", {"component": "xray"}, state="succeeded")) is None, "idempotent"


async def test_a_bad_core_event_pins_nothing(db: Database) -> None:
    wizard = Wizard()
    svc = CoreUpdateService(store=db, shell=SimpleNamespace(), users=Users(), audit=audit(db), wizard=wizard)  # type: ignore[arg-type]
    wizard.status = json.dumps({"event": "core", "component": "xray", "version": "latest"}) + "\n"
    assert await svc.after_success(run_of("core", {"component": "xray"}, state="succeeded")) is None
    assert not await db.get_meta(META_PINS)


async def test_grace_meta_is_json(db: Database, tmp_path: Path) -> None:
    await db.set_meta(META_GRACE, "not json")
    assert await reality_service(db, tmp_path).grace() is None


# --------------------------------------------------------------------------- #
# The screens
# --------------------------------------------------------------------------- #
def test_the_compromise_mask_round_trips_and_each_box_toggles_one_bit() -> None:
    from bot.rotation_views import categories_of_mask, compromise_keyboard, mask_of

    assert categories_of_mask(mask_of(["hy2", "totp"])) == ["hy2", "totp"]
    data = [b.callback_data for row in compromise_keyboard(mask_of(["hy2"]), 0).inline_keyboard for b in row]
    assert data[:5] == ["cmp:m:0", "cmp:m:3", "cmp:m:5", "cmp:m:9", "cmp:m:17"]
    assert "cmp:go:1" in data and "cmp:notify" not in data
    assert "cmp:go:0" not in [b.callback_data for row in compromise_keyboard(0, 2).inline_keyboard for b in row]


def test_the_reality_screen_offers_no_second_short_id_rotation_during_a_grace() -> None:
    from bot.rotation_views import reality_keyboard
    from services.reality_rotation import RealityOverview

    def buttons(grace: dict[str, Any] | None) -> list[str]:
        o = RealityOverview(installed=True, public_key="PUB", short_id=OLD_SID, managed=False, grace=grace,
                            standalone_keys=1, standalone_owners=1, notice_keys=0, notice_owners=0)
        return [str(b.callback_data) for row in reality_keyboard(o).inline_keyboard for b in row]

    assert buttons(None)[:3] == ["rea:go:both", "rea:go:sid", "rea:go:key"]
    during = buttons({"old_sid": OLD_SID, "new_sid": NEW_SID})
    assert "rea:go:both" not in during and "rea:go:sid" not in during and "rea:finish" in during


async def test_the_reality_notice_is_sent_once_and_kept_when_refused(db: Database, tmp_path: Path) -> None:
    """Z06-003: read and cleared without a lock (a double tap sent it twice), and cleared
    before the broadcast — a refusal (another broadcast running) lost it."""
    svc = reality_service(db, tmp_path)
    spec = {"reason": "reality", "types": ["xray"]}
    await db.set_meta(META_NOTICE, json.dumps(spec))
    gate, started = asyncio.Event(), asyncio.Event()
    calls: list[Any] = []

    class Ip:
        refuse = True

        async def send_notice(self, actor: int, sent: Any, **_: Any) -> NoticeResult:
            calls.append(sent)
            if self.refuse:
                raise InvalidOperation("busy", key="ipc_notice_busy")
            started.set()
            await gate.wait()
            return NoticeResult(1, 1, 1, 0)

    ip = Ip()
    svc.ip_change = ip  # type: ignore[assignment]
    with pytest.raises(InvalidOperation):
        await svc.send_notice(ADMIN)
    assert json.loads(await db.get_meta(META_NOTICE) or "null") == spec, "refused: still pending"
    ip.refuse = False
    first = asyncio.create_task(svc.send_notice(ADMIN))
    await asyncio.wait_for(started.wait(), 10)  # the first broadcast is sending
    with pytest.raises(InvalidOperation) as busy:
        await svc.send_notice(ADMIN)
    assert busy.value.key == "ipc_notice_busy"
    gate.set()
    assert (await first).sent == 1
    assert len(calls) == 2 and not await db.get_meta(META_NOTICE)


async def test_one_compromise_broadcast_at_a_time_and_a_failed_lookup_does_not_stop_it(
    db: Database, tmp_path: Path,
) -> None:
    """Z06-003: a double tap sent the notice twice; a user lookup that raised ended the
    broadcast with the notice already cleared."""
    gate, started = asyncio.Event(), asyncio.Event()
    waiting: list[int] = []

    class SlowBot(FakeBot):
        async def send_message(self, chat_id: int, text: str, reply_markup: Any = None) -> None:
            waiting.append(chat_id)
            started.set()
            await gate.wait()
            await super().send_message(chat_id, text, reply_markup)

    async def get_user(user_id: int) -> Any:
        if user_id == ALICE:
            raise RuntimeError("database is locked")
        return None

    svc = compromise_service(db, tmp_path)
    svc.get_user = get_user
    bot = SlowBot()
    svc.bot = bot
    await db.set_meta(CMP_NOTICE, json.dumps({"users": {str(ALICE): {"hy2": [1]}, str(BOB): {"subs": [2]}}}))
    first = asyncio.create_task(svc.send_notice(ADMIN))
    await asyncio.wait_for(started.wait(), 10)  # the first broadcast is sending
    with pytest.raises(InvalidOperation) as busy:
        await svc.send_notice(ADMIN)
    assert busy.value.key == "ipc_notice_busy"
    gate.set()
    result = await first
    assert (result.users, result.sent, result.failed) == (2, 2, 0)
    assert sorted(chat for chat, _t, _m in bot.sent) == [ALICE, BOB]


async def test_moving_the_short_id_keeps_a_change_made_after_the_keys_were_listed(db: Database, tmp_path: Path) -> None:
    """Z06-005: the payload was written whole from the list read before the loop — a change
    made meanwhile (a fingerprint) was undone."""
    first = await add_key(db, ALICE, VpnKeyType.XRAY, {"uuid": "u1", "short_id": OLD_SID, "fingerprint": "chrome"})
    second = await add_key(db, BOB, VpnKeyType.XRAY, {"uuid": "u2", "short_id": OLD_SID, "fingerprint": "chrome"})
    svc = reality_service(db, tmp_path)
    repo = VpnKeyRepository(db)
    listed = await svc._live_xray_keys()
    stale = await repo.get_by_id(second)
    assert stale is not None
    await repo.update_payload(second, {**stale.payload, "fingerprint": "firefox"},
                              {**stale.public_payload, "fingerprint": "firefox"}, NOW)

    async def snapshot() -> list[Any]:
        return listed

    svc._live_xray_keys = snapshot  # type: ignore[method-assign]
    assert await svc.move_short_id(1, OLD_SID, NEW_SID) == 2
    for key_id, fingerprint in ((first, "chrome"), (second, "firefox")):
        key = await repo.get_by_id(key_id)
        assert key is not None and key.payload["short_id"] == NEW_SID
        assert key.payload["fingerprint"] == fingerprint
