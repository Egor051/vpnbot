"""The screens of «🔑 Ротация REALITY», «🚨 Компрометация» and «⬆️ Xray / Hysteria2»
(bot/handlers/admin_rotation.py, bot/rotation_views.py) on the real services of
tests/test_rotation_bot.py: what the superadmin sees, what each button starts — every run and
every broadcast behind TOTP — and the wizard's ask loop those modes answer through
(services/wizard_asks.py).
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from test_admin_fallback_ui import FakeCallback, _callbacks
from test_relay import ADMIN
from test_rotation_bot import NEW_SID, OLD_SID, Wizard, add_key, audit, run_of

from adapters.clock import ClockProvider
from bot import notice_run
from bot.handlers import admin_rotation
from db.database import Database
from models.dto import TelegramUserProfile, WizardRun
from models.enums import UserRole, VpnKeyType
from repositories.failover import FailoverRepository
from repositories.key_bundles import KeyBundleRepository
from repositories.proxy_accesses import ProxyAccessRepository
from repositories.users import UserRepository
from repositories.vpn_keys import VpnKeyRepository
from i18n import t
from services.compromise import META_NOTICE as CMP_NOTICE
from services.compromise import CompromiseService
from services.core_update import CoreUpdateService
from services.ip_change import NoticeResult
from services.reality_rotation import META_GRACE, META_NOTICE, RealityRotationService
from services.wizard import parse_status
from services.wizard_asks import AskResponder

pytestmark = pytest.mark.timeout(60)
ALICE = 4101


class Users:
    async def require_superadmin(self, user_id: int) -> object:
        if user_id != ADMIN:
            raise PermissionError("not a superadmin")
        return object()


class UiWizard(Wizard):
    def __init__(self) -> None:
        super().__init__()
        self.lock = asyncio.Lock()
        self.run: WizardRun | None = None

    def exclusive(self) -> asyncio.Lock:
        return self.lock

    async def active(self) -> Any:
        return self.run


class Totp:
    def __init__(self) -> None:
        self.elevated = False

    async def is_enabled(self, user_id: int) -> bool:
        return True

    def is_elevated(self, user_id: int) -> bool:
        return self.elevated


class IpChange:
    def __init__(self) -> None:
        self.specs: list[dict[str, Any]] = []

    async def send_notice(self, actor: int, spec: dict[str, Any], **_: Any) -> NoticeResult:
        self.specs.append(dict(spec))
        return NoticeResult(owners=1, keys=1, sent=1, failed=0)


class Shell:
    async def run(self, args: list[str], **_: Any) -> Any:
        out = "Xray 25.10.15 (Xray, Penetrates Everything.)" if args[0].endswith("xray") else "Version:\tv2.8.2"
        return SimpleNamespace(returncode=0, stdout=out, stderr="")


class Bot:
    def __init__(self) -> None:
        self.sent: list[tuple[int, str]] = []

    async def send_message(self, chat_id: int, text: str, **_: Any) -> None:
        self.sent.append((chat_id, text))


def _fsm() -> FSMContext:
    return FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=ADMIN, user_id=ADMIN))


@pytest.fixture(autouse=True)
def _private_chat(monkeypatch: pytest.MonkeyPatch) -> None:
    async def yes(*_: Any) -> bool:
        return True

    monkeypatch.setattr(admin_rotation, "ensure_private_callback", yes)


@pytest.fixture
async def ui(tmp_path: Path) -> Any:
    db = Database(tmp_path / "vpn.db")
    await db.connect()
    await db.bootstrap()
    users = UserRepository(db)
    for uid in (ADMIN, ALICE):
        await users.upsert_profile(TelegramUserProfile(uid, f"u{uid}", "U"),
                                   UserRole.SUPERADMIN if uid == ADMIN else UserRole.APPROVED_USER, "2026-12-01T00:00:00")
    wizard = UiWizard()
    ip_change = IpChange()
    (tmp_path / "config.json").write_text("{}")
    settings = SimpleNamespace(xray_config_path=tmp_path / "config.json", xray_reality_public_key="PUBKEY",
                               xray_short_id=OLD_SID, xray_manage_short_ids=False)
    common: dict[str, Any] = {"store": db, "users": Users(), "audit": audit(db)}
    reality = RealityRotationService(settings=settings, vpn_keys=VpnKeyRepository(db),  # type: ignore[arg-type]
                                     failover=FailoverRepository(db), clock=ClockProvider(), answer_dir=tmp_path / "a",
                                     wizard=wizard, ip_change=ip_change, **common)  # type: ignore[arg-type]
    compromise = CompromiseService(vpn_keys=VpnKeyRepository(db), bundles=KeyBundleRepository(db),
                                   accesses=ProxyAccessRepository(db), failover=FailoverRepository(db),
                                   clock=ClockProvider(), answer_dir=tmp_path / "a", wizard=wizard, **common)  # type: ignore[arg-type]
    xray, hy2 = tmp_path / "xray", tmp_path / "hysteria"
    xray.write_text("x")
    core = CoreUpdateService(shell=Shell(), wizard=wizard, binaries={"xray": xray, "hysteria2": hy2},  # type: ignore[arg-type]
                             **common)
    totp = Totp()
    services = SimpleNamespace(reality=reality, compromise=compromise, core_update=core, wizard=wizard, totp=totp,
                               users=Users())
    try:
        yield SimpleNamespace(db=db, wizard=wizard, services=services, totp=totp, ip_change=ip_change,
                              compromise=compromise, tmp=tmp_path)
    finally:
        await db.close()


async def _drain() -> None:
    # Once, not «while there are any»: gather() of a task that is done returns without a turn of the
    # loop, and the callback that takes the task out of SENDING would never run.
    await asyncio.gather(*notice_run.SENDING, return_exceptions=True)


# ── «🔑 Ротация REALITY» ──────────────────────────────────────────────────────


async def test_the_reality_screen_shows_the_key_and_what_a_rotation_breaks(ui: Any) -> None:
    await add_key(ui.db, ALICE, VpnKeyType.XRAY, {"uuid": "u1", "short_id": OLD_SID})
    callback = FakeCallback("rea:menu")
    await admin_rotation.reality_menu(callback, _fsm(), ui.services)  # type: ignore[arg-type]
    text, markup = callback.message.edits[-1]
    assert "PUBKEY" in text and OLD_SID in text
    assert t("rea_standalone_line", keys=1, owners=1) in text
    assert _callbacks(markup) == ["rea:go:both", "rea:go:sid", "rea:go:key", "wiz:menu"]


async def test_a_rotation_is_behind_totp_then_starts_its_run(ui: Any) -> None:
    callback = FakeCallback("rea:go:both")
    await admin_rotation.reality_go(callback, _fsm(), ui.services)  # type: ignore[arg-type]
    assert ui.wizard.started == [], "the code first"
    assert any(t("dangerous_wizard_reality") in text for text, _ in callback.message.answers)
    ui.totp.elevated = True
    for data, params in (("rea:go:both", {"stage": "rotate", "key": True, "sid": True, "grace": True}),
                         ("rea:go:key", {"stage": "rotate", "key": True, "sid": False, "grace": True})):
        callback = FakeCallback(data)
        await admin_rotation.reality_go(callback, _fsm(), ui.services)  # type: ignore[arg-type]
        assert ui.wizard.started[-1] == ("reality", params)
        assert t("wizard_mode_reality") in callback.message.edits[-1][0]


async def test_a_running_run_is_answered_not_started_twice(ui: Any) -> None:
    ui.totp.elevated = True
    ui.wizard.run = run_of("core", {"component": "xray"})
    callback = FakeCallback("rea:go:key")
    await admin_rotation.reality_go(callback, _fsm(), ui.services)  # type: ignore[arg-type]
    assert ui.wizard.started == [] and callback.alerts[-1][1] is True


async def test_the_end_of_the_grace_starts_finish_with_the_old_short_id(ui: Any) -> None:
    ui.totp.elevated = True
    await ui.db.set_meta(META_GRACE, json.dumps({"old_sid": OLD_SID, "new_sid": NEW_SID, "since": "2026-12-01T10:00"}))
    menu = FakeCallback("rea:menu")
    await admin_rotation.reality_menu(menu, _fsm(), ui.services)  # type: ignore[arg-type]
    assert "rea:go:sid" not in _callbacks(menu.message.edits[-1][1]) and "rea:finish" in _callbacks(menu.message.edits[-1][1])
    callback = FakeCallback("rea:finish")
    await admin_rotation.reality_finish(callback, _fsm(), ui.services)  # type: ignore[arg-type]
    assert ui.wizard.started == [("reality", {"stage": "finish", "old_sid": OLD_SID})]


async def test_the_reality_notice_is_confirmed_then_sent_behind_totp(ui: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    await add_key(ui.db, ALICE, VpnKeyType.XRAY, {"uuid": "u1", "short_id": OLD_SID})
    nothing = FakeCallback("rea:notify")
    await admin_rotation.reality_notify(nothing, ui.services)  # type: ignore[arg-type]
    assert nothing.alerts[-1] == (t("ipc_notice_none"), True)
    await ui.db.set_meta(META_NOTICE, json.dumps({"reason": "reality", "types": ["xray"], "with_relays": True,
                                                  "issued_before": "2099-01-01T00:00:00+00:00", "key": True}))
    confirm = FakeCallback("rea:notify")
    await admin_rotation.reality_notify(confirm, ui.services)  # type: ignore[arg-type]
    assert _callbacks(confirm.message.edits[-1][1]) == ["rea:notify:go", "rea:menu"]
    go = FakeCallback("rea:notify:go")
    await admin_rotation.reality_notify_go(go, _fsm(), ui.services)  # type: ignore[arg-type]
    assert ui.ip_change.specs == [], "the code first"
    ui.totp.elevated = True
    go = FakeCallback("rea:notify:go")
    await admin_rotation.reality_notify_go(go, _fsm(), ui.services)  # type: ignore[arg-type]
    await _drain()
    assert ui.ip_change.specs and ui.ip_change.specs[0]["reason"] == "reality"
    assert go.message.answers[-1][0] == t("ipc_notice_sent", owners=1, keys=1, sent=1, failed=0)
    assert not await ui.db.get_meta(META_NOTICE), "sent once"


# ── «🚨 Компрометация» ────────────────────────────────────────────────────────


async def test_the_checkboxes_preview_who_is_affected(ui: Any) -> None:
    await add_key(ui.db, ALICE, VpnKeyType.HYSTERIA2, {"secret": "s"}, label="hy2_x")
    callback = FakeCallback("cmp:menu")
    await admin_rotation.compromise_menu(callback, _fsm(), ui.services)  # type: ignore[arg-type]
    text, markup = callback.message.edits[-1]
    assert t("cmp_preview_none") in text and "cmp:go:0" not in _callbacks(markup)
    callback = FakeCallback("cmp:m:1")
    await admin_rotation.compromise_menu(callback, _fsm(), ui.services)  # type: ignore[arg-type]
    text, markup = callback.message.edits[-1]
    assert t("cmp_preview_line", users=1) in text and "cmp:go:1" in _callbacks(markup)
    bad = FakeCallback("cmp:m:99")
    await admin_rotation.compromise_menu(bad, _fsm(), ui.services)  # type: ignore[arg-type]
    assert bad.alerts and bad.alerts[-1][1] is True, "a mask out of range is refused"


async def test_the_compromise_run_is_behind_totp(ui: Any) -> None:
    callback = FakeCallback("cmp:go:3")
    await admin_rotation.compromise_go(callback, _fsm(), ui.services)  # type: ignore[arg-type]
    assert ui.wizard.started == []
    ui.totp.elevated = True
    callback = FakeCallback("cmp:go:3")
    await admin_rotation.compromise_go(callback, _fsm(), ui.services)  # type: ignore[arg-type]
    assert ui.wizard.started == [("compromise", {"hy2": True, "socks5": True, "subs": False, "reality": False,
                                                 "totp": False, "rescue": False})]


async def test_the_one_broadcast_after_a_compromise(ui: Any) -> None:
    nothing = FakeCallback("cmp:notify")
    await admin_rotation.compromise_notify(nothing, ui.services)  # type: ignore[arg-type]
    assert nothing.alerts[-1] == (t("ipc_notice_none"), True)
    await ui.db.set_meta(CMP_NOTICE, json.dumps({"run": 9, "users": {str(ALICE): {"hy2": [5]}}}))
    confirm = FakeCallback("cmp:notify")
    await admin_rotation.compromise_notify(confirm, ui.services)  # type: ignore[arg-type]
    assert confirm.message.edits[-1][0] == t("cmp_notify_confirm", users=1)
    ui.totp.elevated = True
    bot = Bot()
    ui.compromise.bot = bot
    go = FakeCallback("cmp:notify:go")
    await admin_rotation.compromise_notify_go(go, _fsm(), ui.services)  # type: ignore[arg-type]
    await _drain()
    assert [chat for chat, _t in bot.sent] == [ALICE]
    assert go.message.answers[-1][0] == t("cmp_notice_sent", users=1, sent=1, failed=0)


# ── «⬆️ Xray / Hysteria2» ─────────────────────────────────────────────────────


async def test_the_core_screen_and_its_update(ui: Any) -> None:
    await ui.db.set_meta("core_versions", json.dumps({"xray": "v25.9.1"}))
    callback = FakeCallback("core:menu")
    await admin_rotation.core_menu(callback, _fsm(), ui.services)  # type: ignore[arg-type]
    text, markup = callback.message.edits[-1]
    assert "v25.10.15" in text and t("core_pinned_other", pinned="<code>v25.9.1</code>") in text
    assert t("core_line_absent", name="Hysteria2") in text
    assert _callbacks(markup) == ["core:c:xray", "core:go:geodata", "core:keep", "core:notify", "wiz:menu"]
    ui.totp.elevated = True
    go = FakeCallback("core:go:xray")
    await admin_rotation.core_go(go, _fsm(), ui.services)  # type: ignore[arg-type]
    assert ui.wizard.started == [("core", {"component": "xray"})]
    absent = FakeCallback("core:go:hysteria2")
    await admin_rotation.core_go(absent, _fsm(), ui.services)  # type: ignore[arg-type]
    assert len(ui.wizard.started) == 1 and absent.alerts[-1][1] is True


async def test_a_screen_without_its_service_says_so(ui: Any) -> None:
    services = SimpleNamespace(wizard=ui.wizard, totp=ui.totp, users=Users())
    for handler, data in ((admin_rotation.reality_menu, "rea:menu"), (admin_rotation.core_menu, "core:menu")):
        callback = FakeCallback(data)
        await handler(callback, _fsm(), services)  # type: ignore[arg-type]
        assert callback.alerts and callback.alerts[-1][1] is True


# ── the ask loop (services/wizard_asks.py) ────────────────────────────────────


async def test_an_ask_of_the_active_run_gets_its_answer_file(tmp_path: Path) -> None:
    wizard = UiWizard()
    responder = AskResponder("reality", wizard, tmp_path / "answers")  # type: ignore[arg-type]
    assert wizard.ticks == [responder.tick]
    assert await responder.tick() is False, "no active run"

    async def plan(run: WizardRun, ask: Any) -> dict[str, Any]:
        return {"ok": True, "text": "password=hunter2 seen", "n": ask.fields.get("n")}

    responder.on("plan", plan)
    wizard.run = run_of("reality", {})
    wizard.status = json.dumps({"event": "launched", "phase": "plan"}) + "\n" + json.dumps(
        {"event": "ask", "what": "plan", "nonce": "0123456789abcdef", "n": 3}) + "\n"
    assert await responder.tick() is True
    assert await responder.tick() is True, "answered once, still pending until the helper reads it"
    await responder.wait_answers()
    answer = json.loads((tmp_path / "answers" / "9.0123456789abcdef.json").read_text())
    assert answer == {"ok": True, "text": "password=*** seen", "n": 3, "run": 9, "nonce": "0123456789abcdef"}
    assert oct((tmp_path / "answers").stat().st_mode & 0o777) == "0o700"
    assert parse_status(wizard.status).pending_ask is not None
    unknown = await responder.answer_now(wizard.run, SimpleNamespace(what="nope", fields={}))  # type: ignore[arg-type]
    assert unknown["ok"] is False

    async def broken(run: WizardRun, ask: Any) -> dict[str, Any]:
        raise RuntimeError("boom")

    responder.on("verify", broken)
    failed = await responder.answer_now(wizard.run, SimpleNamespace(what="verify", fields={}))  # type: ignore[arg-type]
    assert failed == {"ok": False, "text": "RuntimeError: boom"}
    await responder.shutdown()
