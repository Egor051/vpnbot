"""The TOTP inventory (bot/totp_gate.py, bot/totp_policy.py): every staff handler is
either behind the code or listed as safe without it, with a reason.

* Every handler registered on a router of ``bot/handlers`` that checks a staff role
  (``require_superadmin`` / ``require_moderator_or_admin``, through any helper of the
  bot) reaches the gate, or is in ``UNGATED_STAFF_HANDLERS`` — a NEW handler that is
  neither fails here, with the list of what to classify.
* An entry of the allowlist whose handler is gone, or gated after all, fails too: one
  place decides.
* Every reason says its kind (view / step / safe) and why.
* Every dangerous action has a call site and a label in both locales.
* The new gates really stop: WARP, maintenance, the broadcast (its dialog kept across
  the code), the moderator role, a block (a moderator passes), a typed command.
"""

from __future__ import annotations

import importlib
import inspect
import pkgutil
import re
import types
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

import bot.handlers as handlers_pkg
from bot.fsm.states import AdminAnnouncementStates, TotpStates
from bot.handlers import admin, admin_maintenance, admin_warp, admin_warp_split, security
from bot.totp_gate import DANGEROUS_ACTIONS, DIALOG_KEY, REPEAT_KEY, RESUME_KEY, require_totp
from bot.totp_policy import UNGATED_STAFF_HANDLERS
from i18n import _CATALOGS, t
from services.notices import with_ok
from services.totp import VerifyResult

ROOT = Path(__file__).resolve().parents[1]
UID = 555
pytestmark = pytest.mark.timeout(60)

ROLE_CHECKS = frozenset({"require_superadmin", "require_moderator_or_admin"})
GATES = frozenset({"require_totp", "require_totp_in_place", "require_totp_message", "still_elevated"})
KINDS = ("view: ", "step: ", "safe: ")


# ── the registry ──────────────────────────────────────────────────────────────


def _names(code: types.CodeType) -> set[str]:
    found = set(code.co_names)
    for const in code.co_consts:
        if isinstance(const, types.CodeType):
            found |= _names(const)
    return found


def _reach(fn: Callable[..., Any], seen: set[Any] | None = None) -> set[str]:
    """Every name *fn* uses, and every name of the bot's own functions it calls."""
    seen = set() if seen is None else seen
    fn = inspect.unwrap(fn)
    code = getattr(fn, "__code__", None)
    if fn in seen or code is None:
        return set()
    seen.add(fn)
    names = _names(code)
    found = set(names)
    for name in names:
        target = fn.__globals__.get(name)
        if isinstance(target, types.FunctionType) and (target.__module__ or "").startswith("bot."):
            found |= _reach(target, seen)
    return found


def _handlers() -> Iterator[tuple[str, Callable[..., Any]]]:
    seen: set[str] = set()
    for info in sorted(pkgutil.iter_modules(handlers_pkg.__path__), key=lambda i: i.name):
        module = importlib.import_module(f"bot.handlers.{info.name}")
        router = getattr(module, "router", None)
        if router is None:
            continue
        for observer in router.observers.values():
            for handler in getattr(observer, "handlers", ()):
                fn = inspect.unwrap(handler.callback)
                key = f"{fn.__module__.removeprefix('bot.handlers.')}.{fn.__qualname__}"
                if key not in seen:
                    seen.add(key)
                    yield key, fn


def _staff() -> dict[str, set[str]]:
    return {key: reach for key, fn in _handlers() if ROLE_CHECKS & (reach := _reach(fn))}


def test_the_registry_sees_the_routers() -> None:
    staff = _staff()
    # A sanity floor: the walk must find the panel, so an empty walk cannot pass.
    assert len(staff) > 250, len(staff)
    assert "admin.admin_command" in staff and "admin_warp.warp_enable" in staff


def test_every_staff_handler_is_gated_or_allowlisted() -> None:
    unclassified = sorted(key for key, reach in _staff().items() if not GATES & reach and key not in UNGATED_STAFF_HANDLERS)
    assert not unclassified, (
        "staff handlers neither behind the TOTP gate nor in bot/totp_policy.py — gate them "
        f"(bot/totp_gate.py) or list them with the reason they need no code: {unclassified}"
    )


def test_the_allowlist_names_live_ungated_handlers_only() -> None:
    staff = _staff()
    gone = sorted(key for key in UNGATED_STAFF_HANDLERS if key not in staff)
    assert not gone, f"bot/totp_policy.py lists handlers that are not staff handlers (any more): {gone}"
    gated = sorted(key for key in UNGATED_STAFF_HANDLERS if GATES & staff[key])
    assert not gated, f"gated, so not «safe without a code» — drop them from bot/totp_policy.py: {gated}"


def test_every_reason_says_its_kind_and_why() -> None:
    for key, reason in UNGATED_STAFF_HANDLERS.items():
        assert reason.startswith(KINDS), (key, reason)
        assert len(reason.split(": ", 1)[1]) >= 10, (key, reason)


@pytest.mark.parametrize(
    "handler",
    [
        # The gaps of the review: WARP, the split, maintenance, broadcasts, roles, blocks.
        "admin_warp.warp_enable", "admin_warp.warp_disable", "admin_warp.warp_restart",
        "admin_warp.warp_killswitch_toggle", "admin_warp.warp_upload_start", "admin_warp.warp_upload_receive",
        "admin_warp.warp_delete",
        "admin_warp_split.warp_split_add_cmd", "admin_warp_split.warp_split_del_cmd",
        "admin_warp_split.warp_split_reload_cmd",
        "admin_warp_split_ui.warp_split_add_start", "admin_warp_split_ui.warp_split_add_receive",
        "admin_warp_split_ui.warp_split_del_execute", "admin_warp_split_ui.warp_split_apply",
        "admin_warp_split_sources.warp_split_source_on", "admin_warp_split_sources.warp_split_source_off",
        "admin_warp_split_sources.warp_split_sources_apply", "admin_warp_split_sources.warp_split_pending_apply",
        "admin_maintenance.admin_maintenance_enable_start", "admin_maintenance.admin_maintenance_enable_default",
        "admin_maintenance.admin_maintenance_enable_message", "admin_maintenance.admin_maintenance_disable",
        "admin.admin_announcement_send", "admin.admin_announcement_schedule_request",
        "admin.admin_announcement_schedule_time", "admin.admin_announcement_batch_action",
        "admin.admin_set_moderator", "admin.admin_block_user_confirm", "admin.admin_unblock_user_confirm",
        "admin_modules.admin_module_enable_exec", "admin_bundles.admin_bundles_run",
        "ssh_port.ssh_port_confirm", "ufw.ufw_deadman_confirm",
        # Already gated before: the fallback mode and the relays stay so.
        "admin_fallback.fallback_switch", "admin_fallback.fallback_origin", "admin_relays.relay_add_start",
        "admin_relays.relay_connect", "admin_relays.relay_connect_address", "admin_relays.relay_host_key_confirm",
    ],
)
def test_the_reviewed_gaps_are_gated(handler: str) -> None:
    staff = _staff()
    assert handler in staff, handler
    assert GATES & staff[handler], handler


def test_every_dangerous_action_has_a_call_site_and_labels() -> None:
    sources = "\n".join(path.read_text(encoding="utf-8") for path in (ROOT / "bot").rglob("*.py"))
    called = set(re.findall(r'action="([a-z_]+)"', sources))
    # The wizard's modes are named through f"wizard_{mode.key}" (tests/test_totp_gate.py).
    missing = sorted(a for a in DANGEROUS_ACTIONS if a not in called and not a.startswith("wizard_"))
    assert not missing, f"dangerous actions without a gate call: {missing}"
    for label in DANGEROUS_ACTIONS.values():
        for locale in ("ru", "en"):
            assert label in _CATALOGS[locale], (locale, label)


def test_the_docs_mirror_the_inventory() -> None:
    for doc in ("docs/wizard.md", "docs/wizard.ru.md"):
        text = (ROOT / doc).read_text(encoding="utf-8")
        missing = [action for action in DANGEROUS_ACTIONS if f"`{action}`" not in text]
        assert not missing, (doc, missing)
        assert "bot/totp_policy.py" in text, doc


# ── the new gates stop ────────────────────────────────────────────────────────


class FakeTotp:
    def __init__(self, *, enabled: bool = True, elevated: bool = False, enabled_for: set[int] | None = None) -> None:
        self.enabled = enabled
        self.enabled_for = enabled_for
        self.elevated = elevated

    async def is_enabled(self, user_id: int) -> bool:
        return self.enabled if self.enabled_for is None else user_id in self.enabled_for

    def is_elevated(self, user_id: int) -> bool:
        return self.elevated

    async def verify(self, user_id: int, code: str, *, purpose: str, allow_backup: bool = True) -> VerifyResult:
        self.elevated = True
        return VerifyResult("totp", 10)


class FakeMessage:
    def __init__(self, message_id: int = 10, text: str = "") -> None:
        self.message_id = message_id
        self.text = text
        self.chat = SimpleNamespace(id=UID, type="private")
        self.from_user = SimpleNamespace(id=UID, username="op")
        self.answers: list[tuple[str, Any]] = []
        self.deleted = False

    async def answer(self, text: str, reply_markup: Any = None, **_: Any) -> FakeMessage:
        self.answers.append((text, reply_markup))
        return FakeMessage(message_id=self.message_id + 100)

    async def delete(self) -> None:
        self.deleted = True

    async def edit_text(self, text: str, reply_markup: Any = None, **_: Any) -> None:
        self.answers.append((text, reply_markup))


class FakeCallback:
    def __init__(self, data: str, user_id: int = UID) -> None:
        self.data = data
        self.from_user = SimpleNamespace(id=user_id, username="op")
        self.message = FakeMessage()
        self.alerts: list[tuple[str | None, bool | None]] = []

    async def answer(self, text: str | None = None, show_alert: bool | None = None, **_: Any) -> None:
        self.alerts.append((text, show_alert))


class FakeBot:
    def __init__(self) -> None:
        self.edited: list[tuple[str, Any]] = []

    async def edit_message_text(self, text: str, *, chat_id: int, message_id: int, reply_markup: Any = None) -> None:
        self.edited.append((text, reply_markup))


class Users:
    def __init__(self, role: str = "SUPERADMIN") -> None:
        self.role = role
        self.calls: list[str] = []

    async def require_superadmin(self, user_id: int) -> Any:
        return SimpleNamespace(telegram_user_id=user_id, role=self.role)

    async def require_moderator_or_admin(self, user_id: int) -> Any:
        return SimpleNamespace(telegram_user_id=user_id, role=self.role)

    async def get_user(self, user_id: int) -> Any:
        self.calls.append("get_user")
        raise RuntimeError("past the gate")


def fsm() -> FSMContext:
    return FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=UID, user_id=UID))


@pytest.fixture(autouse=True)
def _private(monkeypatch: pytest.MonkeyPatch) -> None:
    async def yes(*_: Any, **__: Any) -> bool:
        return True

    for module in (admin, admin_maintenance, admin_warp, admin_warp_split):
        for name in ("ensure_private_callback", "ensure_private_message"):
            if hasattr(module, name):
                monkeypatch.setattr(module, name, yes)


class Recorder:
    """Any service method: recorded, so a test sees whether the gate let it run."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def __getattr__(self, name: str) -> Any:
        async def method(*_: Any, **__: Any) -> Any:
            self.calls.append(name)
            return SimpleNamespace(kill_switch=False, intended_state="on", changed=False)

        return method


async def test_warp_routes_and_kill_switch_stop_at_the_gate() -> None:
    warp, split = Recorder(), Recorder()
    services = SimpleNamespace(totp=FakeTotp(), users=Users(), warp=warp, warp_split=split)
    for fn, data in ((admin_warp.warp_enable, "admin:warp:enable"), (admin_warp.warp_disable, "admin:warp:disable:ok"),
                     (admin_warp.warp_killswitch_toggle, "admin:warp:killswitch:toggle:ok"),
                     (admin_warp.warp_delete, "admin:warp:delete:confirm")):
        state = fsm()
        await fn(FakeCallback(data), services, state=state)
        assert await state.get_state() == TotpStates.gate_code.state, fn.__name__
        assert (await state.get_data())[RESUME_KEY] == data
    assert warp.calls == [] and split.calls == [], "nothing ran before the code"


async def test_maintenance_on_and_off_stop_at_the_gate() -> None:
    maintenance = Recorder()
    services = SimpleNamespace(totp=FakeTotp(), users=Users(), maintenance=maintenance, announcements=Recorder())
    state = fsm()
    await admin_maintenance.admin_maintenance_disable(FakeCallback("admin:maintenance:disable:ok"), state, services, FakeBot())
    assert await state.get_state() == TotpStates.gate_code.state
    state = fsm()
    await admin_maintenance.admin_maintenance_enable_default(
        FakeCallback("admin:maintenance:enable:default"), state, services, FakeBot())
    assert await state.get_state() == TotpStates.gate_code.state
    assert maintenance.calls == []


class Maintenance:
    def __init__(self) -> None:
        self.enabled: list[str | None] = []

    def is_enabled(self) -> bool:
        return False

    async def enable(self, actor: int, message: str | None) -> None:
        self.enabled.append(message)


async def test_a_typed_banner_after_the_elevation_expired_enables_nothing() -> None:
    maintenance = Maintenance()
    services = SimpleNamespace(totp=FakeTotp(), users=Users(), maintenance=maintenance, announcements=Recorder())
    message = FakeMessage(text="Работы до 18:00")
    state = fsm()
    await state.set_state("MaintenanceStates:waiting_message")
    await admin_maintenance.admin_maintenance_enable_message(message, state, services, FakeBot())  # type: ignore[arg-type]
    assert maintenance.enabled == []
    assert message.answers and message.answers[-1][0] == t("relay_reauth")


async def test_the_broadcast_keeps_its_dialog_across_the_code(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[dict[str, Any]] = []

    class Announcements:
        async def send_to_all(self, **kwargs: Any) -> Any:
            sent.append(kwargs)
            return SimpleNamespace(total=3, success=3, failed=0, blocked=0)

    async def edit(*_: Any, **__: Any) -> bool:
        return True

    monkeypatch.setattr(admin, "safe_edit_message_text", edit)
    totp = FakeTotp()
    services = SimpleNamespace(totp=totp, users=Users(), announcements=Announcements())
    state = fsm()
    await state.set_state(AdminAnnouncementStates.confirming)
    await state.update_data(from_chat_id=UID, message_id=77, sel_roles=["APPROVED_USER"])
    callback = FakeCallback("admin:announce:send")
    await admin.admin_announcement_send(callback, state, services, FakeBot())  # type: ignore[arg-type]
    assert sent == [], "nothing is sent before the code"
    assert await state.get_state() == TotpStates.gate_code.state
    assert (await state.get_data())[DIALOG_KEY] == AdminAnnouncementStates.confirming.state

    # The code: the dialog is back, data and all; «▶️ Продолжить» carries the same button.
    bot = FakeBot()
    await security.totp_gate_code(FakeMessage(text="123456"), state, services, bot)  # type: ignore[arg-type]
    assert await state.get_state() == AdminAnnouncementStates.confirming.state
    data = await state.get_data()
    assert data["message_id"] == 77 and DIALOG_KEY not in data and RESUME_KEY not in data
    assert [b.callback_data for row in bot.edited[-1][1].inline_keyboard for b in row] == ["admin:announce:send"]

    await admin.admin_announcement_send(FakeCallback("admin:announce:send"), state, services, FakeBot())  # type: ignore[arg-type]
    assert len(sent) == 1 and sent[0]["message_id"] == 77


async def test_cancelling_the_code_keeps_the_dialog() -> None:
    services = SimpleNamespace(totp=FakeTotp(), users=Users())
    state = fsm()
    await state.set_state(AdminAnnouncementStates.confirming)
    await state.update_data(from_chat_id=UID, message_id=77)
    assert not await require_totp(FakeCallback("admin:announce:send"), state, services, action="broadcast", keep_dialog=True)  # type: ignore[arg-type]
    await security.totp_gate_cancel(FakeCallback("sec:gate:cancel"), state)  # type: ignore[arg-type]
    assert await state.get_state() == AdminAnnouncementStates.confirming.state
    assert (await state.get_data())["message_id"] == 77


async def test_a_gate_without_keep_dialog_ends_the_dialog_as_before() -> None:
    services = SimpleNamespace(totp=FakeTotp(), users=Users())
    state = fsm()
    await state.set_state(AdminAnnouncementStates.confirming)
    assert not await require_totp(FakeCallback("admin:module:uninst:x"), state, services, action="protocol_uninstall")  # type: ignore[arg-type]
    await security.totp_gate_code(FakeMessage(text="123456"), state, services, FakeBot())  # type: ignore[arg-type]
    assert await state.get_state() is None


async def test_the_moderator_role_stops_at_the_gate() -> None:
    users = Users()
    services = SimpleNamespace(totp=FakeTotp(), users=users)
    state = fsm()
    await admin.admin_set_moderator(FakeCallback("admin:setmoderator:42:ok"), services, state=state)  # type: ignore[arg-type]
    assert await state.get_state() == TotpStates.gate_code.state
    assert users.calls == [], "the role was not touched"


async def test_a_block_asks_a_superadmin_with_totp_and_lets_a_moderator_through() -> None:
    users = Users()
    services = SimpleNamespace(totp=FakeTotp(enabled_for={UID}), users=users)
    state = fsm()
    await admin.admin_block_user_confirm(FakeCallback("admin:block:confirm:42"), services, FakeBot(), state=state)  # type: ignore[arg-type]
    assert await state.get_state() == TotpStates.gate_code.state and users.calls == []
    # A moderator has no TOTP: the gate is open and the block goes on (here: to get_user).
    moderator = FakeCallback("admin:block:confirm:42", user_id=777)
    state = fsm()
    await admin.admin_block_user_confirm(moderator, SimpleNamespace(totp=FakeTotp(enabled_for={UID}), users=users), FakeBot(), state=state)  # type: ignore[arg-type]
    assert await state.get_state() is None and users.calls == ["get_user"]


async def test_a_typed_split_command_asks_the_code_then_for_the_command_again() -> None:
    feeds = Recorder()
    totp = FakeTotp()
    services = SimpleNamespace(totp=totp, users=Users(), warp_split_feeds=feeds)
    state = fsm()
    message = FakeMessage(text="/warp_split_add 203.0.113.0/24")
    await admin_warp_split.warp_split_add_cmd(message, services, state)  # type: ignore[arg-type]
    assert feeds.calls == []
    assert await state.get_state() == TotpStates.gate_code.state
    assert (await state.get_data())[REPEAT_KEY] is True
    bot = FakeBot()
    await security.totp_gate_code(FakeMessage(text="123456"), state, services, bot)  # type: ignore[arg-type]
    text, markup = bot.edited[-1]
    assert markup == with_ok() and t("totp_gate_repeat_command") in text
    # Elevated now: the same command runs.
    await admin_warp_split.warp_split_add_cmd(FakeMessage(text="/warp_split_add 203.0.113.0/24"), services, state)  # type: ignore[arg-type]
    assert feeds.calls == ["add_manual"]


class Document:
    file_size = 120


class DocMessage(FakeMessage):
    def __init__(self) -> None:
        super().__init__(text="")
        self.document = Document()


class DownloadBot(FakeBot):
    async def download(self, document: Any, destination: Any) -> None:
        destination.write(b"[Interface]\nPrivateKey = c2VjcmV0\n")  # not a full config: refused after reading


class Warp:
    def __init__(self) -> None:
        self.installed: list[str] = []

    async def install_config(self, text: str) -> int:
        self.installed.append(text)
        return 1


async def test_a_warp_config_after_the_elevation_expired_is_refused_and_deleted() -> None:
    warp = Warp()
    services = SimpleNamespace(totp=FakeTotp(), users=Users(), warp=warp)
    message = DocMessage()
    state = fsm()
    await admin_warp.warp_upload_receive(message, state, services, DownloadBot())  # type: ignore[arg-type]
    assert warp.installed == [] and message.deleted, "the PrivateKey left the chat"
    assert message.answers[-1][0] == t("relay_reauth")


async def test_a_read_warp_config_is_deleted_even_when_it_is_refused() -> None:
    warp = Warp()
    services = SimpleNamespace(totp=FakeTotp(elevated=True), users=Users(), warp=warp)
    message = DocMessage()
    await admin_warp.warp_upload_receive(message, fsm(), services, DownloadBot())  # type: ignore[arg-type]
    assert message.deleted and warp.installed == []
