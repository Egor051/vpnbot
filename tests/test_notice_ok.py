"""«✅ Ок» under every message the bot sends by itself (services/notices.py) and what a press of it
does (bot/middlewares/notice_ok.py).

* The source: every message sent (or edited to its last state) without buttons is in EXCEPTIONS with
  the reason, and every entry there is still needed; every loop over the admins is one tested here.
* What goes to the admins ends with the button — a reboot of main and of a relay first of all; the
  cards that wait for a decision do not have it, and become the result once it is made.
* The press, through the middlewares of bot/app.py in their own order: the message goes, nothing else.
* The broadcasts: the button in the recipient's language, sent at once, on schedule and by «Повторить».
"""

from __future__ import annotations

import ast
import asyncio
import json
import re
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiogram import Bot, Dispatcher, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import AnswerCallbackQuery, CopyMessage, DeleteMessage, EditMessageReplyMarkup, EditMessageText
from aiogram.types import (
    CallbackQuery,
    Chat,
    InaccessibleMessage,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    MessageId,
    Update,
    User,
)
from fake_timer import FakeTimer
from test_admin_wizard_handlers import wizard_run
from test_input_prompt import ChatSession
from test_packages_ui import host, pv_host, report
from test_totp_gate import FakeTotp

import bot.app as app
from adapters.clock import ClockProvider
from bot import packages_notice_views as nv
from bot import wizard_views as wv
from bot.fsm.ttl_storage import TTLMemoryStorage
from bot.handlers import admin, admin_fallback, security, ssh_port, ufw
from bot.keyboards import admin as kb
from bot.keyboards.warp_split_sources_keyboard import warp_split_pending_keyboard
from bot.messages import remember_config_document
from bot.miniapp import MiniAppNotifier
from bot.packages_report import PackagesReporter
from bot.progress import SHOW_AFTER_SECONDS
from bot.wizard_notifier import TelegramWizardNotifier
from db.database import Database
from i18n import t, use_locale
from models.dto import TelegramUserProfile
from models.dto import User as DbUser
from models.enums import UserRole, VpnKeyType
from repositories.announcements import AnnouncementRepository
from repositories.users import UserRepository
from services.announcements import AnnouncementResult, AnnouncementService
from services.anomaly_detection import AnomalyDetectionService
from services.compromise import CompromiseService
from services.failover_start import place_keyboard
from services.ip_change import IpChangeService
from services.key_expiry import KeyExpiryService
from services.miniapp import WAIT, Wizard
from services.notices import OK_CALLBACK, OK_CALLBACKS, leads_on, with_ok
from services.packages import PackagesSettings
from services.packages_notices import PackagesNotice
from services.relay_hardening import RelayHardeningMonitor
from services.relay_health import AdminsUnreachable, broadcast_to_admins, deliver_to_admins
from services.relay_net import RelayNetMonitor
from services.relay_personal_key import PersonalKeyMonitor
from services.relay_sshd_override import SshdOverrideMonitor
from services.ssh_port import SshPortMonitor, relay_confirm_keyboard
from services.ssh_port import parse_state as parse_migration
from services.trial_access import TrialAccessService
from services.ufw import UfwDeadmanMonitor
from services.wizard import StatusSnapshot
from warp.manager import WarpManager

pytestmark = pytest.mark.timeout(60)

ROOT = Path(__file__).resolve().parents[1]
UID = 77
USER = User(id=UID, is_bot=False, first_name="a")
CHAT = Chat(id=UID, type="private")
SINCE = 1_700_000_000


def buttons(markup: Any) -> list[str]:
    return [str(b.callback_data) for row in markup.inline_keyboard for b in row]


def ends_with_ok(markup: Any) -> bool:
    return isinstance(markup, InlineKeyboardMarkup) and [b.callback_data for b in markup.inline_keyboard[-1]] == [OK_CALLBACK] \
        and buttons(markup).count(OK_CALLBACK) == 1


# ── the source ───────────────────────────────────────────────────────────────

KEY = "holds the key: it is kept, or deleted by hand"
COPY = "a text to be copied, or a preview of one"

# «file.function» → (how many such messages it has, why there is no «✅ Ок» under them).
EXCEPTIONS: dict[str, tuple[int, str]] = {
    "bot/handlers/admin._send_pending_owner_key": (2, KEY),
    "bot/handlers/keys.trial_key_show": (1, KEY),
    "bot/relay_setup_notifier.hand_over": (1, KEY),
    "services/trial_access._deliver_key_to_user": (2, KEY),
    "bot/handlers/admin_bundles.run_bulk": (1, "paused: the restarted bot goes on in this message"),
    "services/full_backup.tick": (1, "progress: the IP change after a restore starts, its result is a message of its own"),
    "bot/handlers/admin_key_templates.tpl_desc_input": (1, COPY),
    "bot/handlers/admin_key_templates.tpl_description_ask": (1, COPY),
    "bot/handlers/admin_packages.packages_ai": (1, COPY),
    "bot/handlers/admin_routing.routing_export": (1, COPY),
    "bot/handlers/admin_routing.routing_text_ask": (1, COPY),
    "bot/handlers/admin_template_text._ask": (1, COPY),
    "bot/handlers/admin_key_type_sources._send_text": (1, COPY),
    "bot/handlers/admin_template_text.review_template": (1, COPY),
    "bot/handlers/admin_user_texts.text_ask": (1, COPY),
    "bot/handlers/admin_user_texts.text_input": (1, COPY),
    "bot/handlers/first_setup.setup_ask": (1, "«Отправьте …»: bot/input_prompt.py deletes it once it is answered"),
    "bot/handlers/admin_fallback.fallback_proxy_notice_send": (
        1, "the source of the copies: the button is added when nothing is left to copy (failed == 0)"),
    "bot/private_chat.ensure_private_message": (1, "goes to a group only, where the button does not work"),
    "bot/middlewares/notice_ok.put_away": (1, "the press itself: «✅ Прочитано» in place of the message, no buttons"),
}

SENDS = {"send_message", "answer", "reply", "copy_message", "send_html_or_plain"}
EDITS = {"edit_message_text", "edit_text", "safe_edit_message_text", "edit"}
# The end of a progress message (bot/progress.py ProgressMessage): its text, then its buttons.
ENDS = {"result", "finish"}
# Answers to a CallbackQuery / an InlineQuery are no messages of the chat.
QUERIES = {"callback", "query", "inline_query"}


def functions(node: ast.AST, name: str = "") -> Iterator[tuple[str, ast.AST]]:
    """Every node under *node* with the name of the innermost function it stands in."""
    for child in ast.iter_child_nodes(node):
        inside = child.name if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef) else name
        yield inside, child
        yield from functions(child, inside)


def called(node: ast.AST) -> str:
    if not isinstance(node, ast.Call):
        return ""
    return node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")


def without_buttons(node: ast.AST) -> bool:
    """A message sent or edited with no ``reply_markup`` (or a literal None)."""
    if called(node) in ENDS:
        assert isinstance(node, ast.Call)
        owner = ast.unparse(node.func.value) if isinstance(node.func, ast.Attribute) else ""
        if not owner.endswith("view") or any(isinstance(arg, ast.Starred) for arg in node.args):
            return False
        ends = [k.value for k in node.keywords if k.arg == "markup"] or node.args[1:2]
        return not ends or (isinstance(ends[0], ast.Constant) and ends[0].value is None)
    if called(node) not in SENDS | EDITS:
        return False
    assert isinstance(node, ast.Call)
    if isinstance(node.func, ast.Attribute) and ast.unparse(node.func.value) in QUERIES:
        return False
    given = {k.arg: k.value for k in node.keywords}
    if given.keys() & {None, "results", "show_alert"}:
        return False
    markup = given.get("reply_markup")
    return markup is None or (isinstance(markup, ast.Constant) and markup.value is None)


def sources() -> Iterator[tuple[str, ast.Module]]:
    for base in ("bot", "services", "warp"):
        for path in sorted((ROOT / base).rglob("*.py")):
            yield path.relative_to(ROOT).with_suffix("").as_posix(), ast.parse(path.read_text(encoding="utf-8"))


def test_every_message_without_the_button_is_known() -> None:
    found = Counter(f"{file}.{name}" for file, tree in sources() for name, node in functions(tree) if without_buttons(node))
    allowed = {place: count for place, (count, _) in EXCEPTIONS.items()}
    new = {place: count for place, count in found.items() if count > allowed.get(place, 0)}
    assert not new, f"no buttons under the message: add reply_markup=with_ok() (services/notices.py) or an exception: {new}"
    dead = {place: count for place, count in allowed.items() if found[place] < count}
    assert not dead, f"no such message any more, take it out of EXCEPTIONS: {dead}"


@pytest.mark.parametrize(("code", "bare"), [
    ("await message.answer(text)", True),
    ("await callback.message.answer(text)", True),
    ("await bot.send_message(1, text, reply_markup=None)", True),
    ("await safe_edit_message_text(callback.message, text)", True),
    ("await message.answer(text, reply_markup=with_ok())", False),
    ("await callback.answer(text)", False),
    ("await event.answer(results=[], cache_time=60)", False),
    ("await message.answer(**kwargs)", False),
    ("await view.result(text)", True),
    ("await self.view.finish(text, None)", True),
    ("await view.result(text, with_ok())", False),
    ("await view.finish(markup=with_ok())", False),
    ("await view.result(*screen)", False),
    ("task.result()", False),
])
def test_what_the_pass_counts(code: str, bare: bool) -> None:
    tree = ast.parse(f"async def f():\n    {code}")
    assert any(without_buttons(node) for _, node in functions(tree)) is bare


# ── the button ───────────────────────────────────────────────────────────────

def test_the_button_is_the_last_row_once_and_the_markup_is_left_alone() -> None:
    markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="a", callback_data="a"), InlineKeyboardButton(text="b", url="https://example.com")]])
    before = markup.model_copy(deep=True)
    made = with_ok(markup)
    assert made.inline_keyboard[0] == before.inline_keyboard[0] and ends_with_ok(made) and len(made.inline_keyboard) == 2
    assert markup == before
    assert with_ok(made) == made and with_ok(with_ok()) == with_ok()
    for lang, text in (("ru", "✅ Ок"), ("en", "✅ OK")):
        with use_locale(lang):
            assert with_ok().inline_keyboard == [[InlineKeyboardButton(text=text, callback_data="notice:ok")]]
    assert leads_on(markup) and leads_on(made) and not leads_on(with_ok()) and not leads_on(None)


# ── what goes to the admins ──────────────────────────────────────────────────

ADMINS = frozenset({1, 2})
OPEN = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="📦", callback_data="pkg:h:3")]])


class Sent:
    """A bot that keeps what it was asked to send and edit."""

    def __init__(self) -> None:
        self.messages: list[tuple[int, str, Any]] = []
        self.edits: list[tuple[int, str, Any]] = []
        self.marked: list[tuple[int, int, Any]] = []

    async def send_message(self, chat_id: int, text: str, reply_markup: Any = None, **_: Any) -> Any:
        self.messages.append((chat_id, text, reply_markup))
        return SimpleNamespace(message_id=500 + len(self.messages))

    async def edit_message_text(self, text: str, *, chat_id: int, message_id: int, reply_markup: Any = None) -> None:
        self.edits.append((message_id, text, reply_markup))

    async def edit_message_reply_markup(self, *, chat_id: int, message_id: int, reply_markup: Any = None) -> None:
        self.marked.append((chat_id, message_id, reply_markup))


class Meta:
    def __init__(self) -> None:
        self.data: dict[str, str] = {}

    async def get_meta(self, key: str) -> str | None:
        return self.data.get(key)

    async def set_meta(self, key: str, value: str) -> None:
        self.data[key] = value


def app_part(*names: str, **scope: Any) -> dict[str, Any]:
    """Functions nested in bot/app.py ``_build_app``, as they are, on fakes."""
    build = next(node for node in ast.parse(Path(app.__file__).read_text(encoding="utf-8")).body
                 if isinstance(node, ast.AsyncFunctionDef) and node.name == "_build_app")
    wanted: list[ast.stmt] = [node for node in build.body if getattr(node, "name", "") in names]
    assert len(wanted) == len(names)
    found = {**vars(app), **scope}
    exec(compile(ast.Module(body=wanted, type_ignores=[]), "bot/app.py", "exec"), found)  # noqa: S102 - our own source
    return found


SETTINGS = SimpleNamespace(admin_ids=ADMINS)


async def _split_alert(bot: Any, tmp_path: Path) -> None:
    await app_part("_warp_split_alert", bot=bot, settings=SETTINGS)["_warp_split_alert"]("text")


async def _totp_alert(bot: Any, tmp_path: Path) -> None:
    async def get_by_id(user_id: int) -> Any:
        return SimpleNamespace(language="en" if user_id == 2 else "ru")

    alert = app_part("_totp_alert", bot=bot, settings=SETTINGS, users_repo=SimpleNamespace(get_by_id=get_by_id))["_totp_alert"]
    await alert(lambda: t("btn_notice_ok"))
    assert {chat: markup.inline_keyboard[-1][0].text for chat, _, markup in bot.messages} == {1: "✅ Ок", 2: "✅ OK"}


async def _scheduled(bot: Any, tmp_path: Path) -> None:
    notifier = TelegramWizardNotifier(bot=bot, service=None, admin_ids=ADMINS)  # type: ignore[arg-type]
    assert await notifier.scheduled_alert(wizard_run(origin="scheduled", state="failed"), StatusSnapshot())


async def _anomaly(bot: Any, tmp_path: Path) -> None:
    await AnomalyDetectionService._send_alert_to_admins(SimpleNamespace(bot=bot, _admin_ids=ADMINS), "text")  # type: ignore[arg-type]


async def _warp(bot: Any, tmp_path: Path) -> None:
    await WarpManager._broadcast_admins(SimpleNamespace(bot=bot, _settings=SETTINGS), "text", "down")  # type: ignore[arg-type]


def _monitor(cls: Any) -> Callable[[Any, Path], Awaitable[None]]:
    async def send(bot: Any, tmp_path: Path) -> None:
        await cls(store=Meta(), admin_ids=ADMINS, bot=bot)._send("text", OPEN)
        assert all(buttons(markup) == ["pkg:h:3", OK_CALLBACK] for _, _, markup in bot.messages)

    return send


def migration(phase: int, since: int = SINCE) -> str:
    return json.dumps({"from": [54321], "to": 60022, "phase": phase, "since": since, "done_iso": "2026-11-12T10:00:00Z"})


def firewall(state: str, armed_at: int = SINCE) -> str:
    return json.dumps({"state": state, "armed_at": armed_at, "ssh_ports": [54321],
                       "changes": [{"what": "incoming policy", "from": "allow", "to": "deny"}]})


async def _ssh_port(bot: Any, tmp_path: Path) -> None:
    """The start waits for «Подтвердить»; done and called off are told and may go."""
    path = tmp_path / "ssh.json"
    monitor = SshPortMonitor(store=Meta(), admin_ids=ADMINS, path=path, bot=bot)
    for phase, since in ((1, SINCE), (0, SINCE), (1, SINCE + 1), (2, SINCE + 1)):
        path.write_text(migration(phase, since), encoding="utf-8")
        before = len(bot.messages)
        await monitor.check_once()
        assert len(bot.messages) == before + len(ADMINS)
        if phase == 1:
            assert not any(OK_CALLBACK in buttons(markup) for _, _, markup in bot.messages[before:])
            del bot.messages[before:]


async def _ufw(bot: Any, tmp_path: Path) -> None:
    path = tmp_path / "ufw.json"
    monitor = UfwDeadmanMonitor(store=Meta(), admin_ids=ADMINS, path=path, bot=bot)
    for number, state in enumerate(("pending", "confirmed", "reverted")):
        path.write_text(firewall(state, SINCE + number), encoding="utf-8")
        before = len(bot.messages)
        await monitor.check_once()
        assert len(bot.messages) == before + len(ADMINS)
        if state == "pending":
            assert not any(OK_CALLBACK in buttons(markup) for _, _, markup in bot.messages[before:])
            del bot.messages[before:]


async def _broadcast(bot: Any, tmp_path: Path) -> None:
    await broadcast_to_admins(bot, ADMINS, "text")
    await broadcast_to_admins(bot, ADMINS, "text", OPEN)
    await deliver_to_admins(bot, ADMINS, "text", OPEN)
    assert buttons(OPEN) == ["pkg:h:3"]
    assert buttons(bot.messages[-1][2]) == ["pkg:h:3", OK_CALLBACK]


# Every loop that sends something to the admins: a notice …
BROADCASTERS: dict[str, Callable[[Any, Path], Awaitable[None]]] = {
    "services/relay_health.broadcast_to_admins": _broadcast,
    "bot/app._warp_split_alert": _split_alert,
    "bot/app._totp_alert": _totp_alert,
    "bot/wizard_notifier.scheduled_alert": _scheduled,
    "services/anomaly_detection._send_alert_to_admins": _anomaly,
    "warp/manager._broadcast_admins": _warp,
    "services/relay_net._send": _monitor(RelayNetMonitor),
    "services/relay_sshd_override._send": _monitor(SshdOverrideMonitor),
    "services/relay_hardening._send": _monitor(RelayHardeningMonitor),
    "services/relay_personal_key._send": _monitor(PersonalKeyMonitor),
    "services/ssh_port._send": _ssh_port,
    "services/ufw._send": _ufw,
}
# … or a card that waits for a decision.
CARDS = {
    "bot/app._warp_split_card": warp_split_pending_keyboard,
    "bot/app._relay_place_card": lambda: place_keyboard([SimpleNamespace(id=5, name="ru1")]),  # type: ignore[list-item]
    "bot/handlers/start._notify_admins": lambda: kb.access_request_keyboard(5),
    "bot/handlers/keys.trial_request_proto": lambda: kb.trial_request_keyboard(5),
}


def test_every_loop_over_the_admins_is_one_of_these() -> None:
    loops = {f"{file}.{name}" for file, tree in sources() for name, node in functions(tree)
             if isinstance(node, ast.For) and "admin" in ast.unparse(node.iter)
             and any(called(inner) in SENDS for inner in ast.walk(node))}
    assert loops == BROADCASTERS.keys() | CARDS.keys()


@pytest.mark.parametrize("place", BROADCASTERS)
async def test_what_the_admins_are_told_ends_with_the_button(place: str, tmp_path: Path) -> None:
    bot = Sent()
    await BROADCASTERS[place](bot, tmp_path)
    assert {chat for chat, _, _ in bot.messages} == ADMINS
    assert all(ends_with_ok(markup) for _, _, markup in bot.messages)


async def test_the_reboot_notices_of_main_and_a_relay_can_be_closed() -> None:
    """The report the task began with: a relay's had «📦 Открыть» only, main's «🔁 Безопасный ребут» too."""
    said: dict[str, list[str]] = {}
    for name, machine in (("main", host()), ("relay", pv_host(3))):
        bot = Sent()
        notify = app_part("_packages_notify", bot=bot, settings=SETTINGS)["_packages_notify"]
        await notify(PackagesNotice("reboot", machine, PackagesSettings()))
        assert len(bot.messages) == len(ADMINS) and all(ends_with_ok(markup) for _, _, markup in bot.messages)
        said[name] = buttons(bot.messages[0][2])
    assert said == {"main": ["wiz:start:reboot", "pkg:h:main", "pkg:ntf", OK_CALLBACK], "relay": ["pkg:h:3", "pkg:ntf", OK_CALLBACK]}
    assert ends_with_ok(nv.notice_keyboard(PackagesNotice("updates", pv_host(3), PackagesSettings())))


async def test_a_notice_nobody_got_is_still_sent_again() -> None:
    class Blocked(Sent):
        async def send_message(self, chat_id: int, text: str, reply_markup: Any = None, **_: Any) -> Any:
            raise TelegramBadRequest(method=None, message="chat not found")  # type: ignore[arg-type]

    with pytest.raises(AdminsUnreachable):
        await deliver_to_admins(Blocked(), ADMINS, "text")  # type: ignore[arg-type]


def test_the_cards_that_wait_for_a_decision_do_not_have_it() -> None:
    m = parse_migration(migration(1))
    markups = [make() for make in CARDS.values()]
    markups += [relay_confirm_keyboard(1, m), wv.plan_keyboard(wizard_run(plan_ready=True)), nv.levels_keyboard(PackagesSettings())]
    assert all(OK_CALLBACK not in buttons(markup) for markup in markups)


@pytest.mark.parametrize("kind", ["done", "refused", "corrected"])
async def test_the_end_of_a_packages_run_and_the_message_that_started_it(kind: str, fake_timer: FakeTimer) -> None:
    bot = Sent()
    told = report(kind=kind, run={"state": "ok"}, message_id=40, last_here=True)
    await PackagesReporter(bot)(told)  # type: ignore[arg-type]
    shown = [markup for _, _, markup in (*bot.messages, *bot.edits)]
    assert len(shown) == (1 if kind == "corrected" else 2) and all(ends_with_ok(markup) for markup in shown)
    progress = Sent()
    running = PackagesReporter(progress)  # type: ignore[arg-type]
    await running(report(kind="progress", run={"state": "running"}, message_id=40))
    await fake_timer.parked(1)
    await running(report(kind="progress", stopped=True, message_id=40))
    assert [markup for _, _, markup in progress.edits] == [None] and progress.messages == []


async def test_the_end_of_the_mini_apps_wait() -> None:
    async def language(_user_id: int) -> Any:
        return SimpleNamespace(language="en")

    services = SimpleNamespace(users=SimpleNamespace(get_user=language), miniapp=None)
    for ended in ("done", "back"):
        bot = Sent()
        await MiniAppNotifier(bot, services).tell(ended, Wizard(WAIT, "app.example.com", UID, SINCE, message_id=40))  # type: ignore[arg-type]
        (_, _, told), (_, _, waited) = bot.messages[0], bot.edits[0]
        assert ends_with_ok(told) and ends_with_ok(waited)
        assert told.inline_keyboard[-1][0].text == "✅ OK", "the reader's language"


# ── what the users are told ──────────────────────────────────────────────────

async def _expiring(bot: Any, get_user: Any) -> None:
    key: Any = SimpleNamespace(id=5, owner_user_id=UID, key_type=VpnKeyType.XRAY)
    service: Any = SimpleNamespace(bot=bot, users=SimpleNamespace(get_by_id=get_user))
    await KeyExpiryService._notify_owner_expiring_soon(service, key, 3, await get_user(UID))
    for text in ("key_expired_suspended", "key_expired_revoked"):
        await KeyExpiryService._notify_owner_expired(service, key, text)
    assert len(bot.messages) == 3


async def _rejected_trial(bot: Any, get_user: Any) -> None:
    await TrialAccessService._notify_user_rejected(SimpleNamespace(bot=bot), UID, "en")  # type: ignore[arg-type]


async def _access_decision(bot: Any, get_user: Any) -> None:
    services: Any = SimpleNamespace(users=SimpleNamespace(get_user=get_user))
    for key in ("notify_approved", "notify_rejected", "notify_user_blocked"):
        await admin._safe_notify(bot, services, UID, key)
    assert len(bot.messages) == 3


async def _new_address(bot: Any, get_user: Any) -> None:
    async def notice_keys(_spec: Any) -> list[tuple[int, int, str]]:
        return [(UID, 5, "xray")]

    service: Any = SimpleNamespace(bot=bot, notice_keys=notice_keys, _recipient=get_user, sleep=_nothing, _audit=_nothing)
    await IpChangeService._broadcast(service, 1, {"reason": "ip"})


async def _compromised(bot: Any, get_user: Any) -> None:
    service: Any = SimpleNamespace(bot=bot, _recipient=get_user, sleep=_nothing, _audit=_nothing)
    await CompromiseService._broadcast(service, 1, {"users": {str(UID): {"xray": [5]}}})


async def _nothing(*_: Any, **__: Any) -> None:
    return None


@pytest.mark.parametrize("told", [_expiring, _rejected_trial, _access_decision, _new_address, _compromised],
                         ids=lambda told: told.__name__.strip("_"))
async def test_what_a_user_is_told_ends_with_the_button_in_their_language(told: Any) -> None:
    async def get_user(_user_id: int) -> Any:
        return SimpleNamespace(language="en")

    bot = Sent()
    with use_locale("ru"):  # whoever caused it
        await told(bot, get_user)
    assert bot.messages and all(ends_with_ok(markup) for _, _, markup in bot.messages)
    assert {markup.inline_keyboard[-1][0].text for _, _, markup in bot.messages} == {"✅ OK"}


# ── the press ────────────────────────────────────────────────────────────────

class Telegram(ChatSession):
    """The chat, with the refusals of Telegram: *refuse* holds the methods it does not allow."""

    def __init__(self) -> None:
        super().__init__()
        self.refuse: set[type[Any]] = set()
        self.calls: list[str] = []
        self.alerts: list[str | None] = []
        self.copies: list[tuple[int, Any]] = []

    async def make_request(self, bot: Bot, method: Any, timeout: Any = None) -> Any:
        self.calls.append(type(method).__name__)
        if type(method) in self.refuse:
            raise TelegramBadRequest(method=method, message="Bad Request: message can't be deleted for everyone")
        if isinstance(method, AnswerCallbackQuery):
            self.alerts.append(method.text)
        if isinstance(method, EditMessageReplyMarkup):
            assert method.message_id is not None
            if method.message_id not in self.screen:
                raise TelegramBadRequest(method=method, message="Bad Request: message to edit not found")
            self.buttons[method.message_id] = buttons(method.reply_markup) if method.reply_markup else []
            return True
        if isinstance(method, CopyMessage):
            self.copies.append((int(method.chat_id), method.reply_markup))
            return MessageId(message_id=1)
        return await super().make_request(bot, method, timeout)

    def put(self, message_id: int, text: str, markup: Any = None) -> None:
        self._put(message_id, text, markup)


class World:
    """The dispatcher with the outer middlewares of bot/app.py, registered by its own lines."""

    def __init__(self, *routers: Router, blocked: bool = False, maintenance: bool = False, language: str | None = None, **services: Any) -> None:
        self.telegram = Telegram()
        self.bot = Bot("1:t", session=self.telegram)
        self.panel_stopped: list[int] = []
        self.handled: list[str | None] = []
        user = DbUser(UID, "u", "U", UserRole.BLOCKED_USER if blocked else UserRole.APPROVED_USER, "now", "now", "now" if blocked else None, language=language)

        async def get_user(_user_id: int) -> DbUser:
            return user

        async def require_superadmin(_user_id: int) -> DbUser:
            return user

        users = SimpleNamespace(get_user=get_user, require_superadmin=require_superadmin)
        catch_all = Router()

        @catch_all.callback_query()
        async def handler(callback: CallbackQuery) -> None:
            self.handled.append(callback.data)

        self.dp = Dispatcher(storage=TTLMemoryStorage(), services=SimpleNamespace(
            auto_refresh=SimpleNamespace(cancel_owner=self.panel_stopped.append), users=users, **services))
        self._as_in_the_app(users, maintenance)
        for router in (*routers, catch_all):
            self.dp.include_router(router)
        self.state = self.dp.fsm.get_context(self.bot, UID, UID)

    def _as_in_the_app(self, users: Any, maintenance: bool) -> None:
        build = next(node for node in ast.parse(Path(app.__file__).read_text(encoding="utf-8")).body
                     if isinstance(node, ast.AsyncFunctionDef) and node.name == "_build_app")
        lines = [node for node in build.body if ".outer_middleware(" in ast.unparse(node)
                 or re.match(r"(maintenance|blocked|locale|nav_origin|live_refresh)_middleware = ", ast.unparse(node))]
        banner = SimpleNamespace(is_enabled=lambda: maintenance, banner_text=lambda: "banner", alert_text=lambda: "works")
        exec(compile(ast.Module(body=lines, type_ignores=[]), "bot/app.py", "exec"),  # noqa: S102 - our own source
             {**vars(app), "dp": self.dp, "settings": SETTINGS, "maintenance_service": banner, "user_service": users})

    async def press(self, data: str, on: int = 7, *, chat: Chat = CHAT, old: bool = False) -> None:
        message: Any = InaccessibleMessage(chat=chat, message_id=on, date=0) if old else Message(
            message_id=on, date=datetime.now(timezone.utc), chat=chat, text="x")
        await self.dp.feed_update(self.bot, Update(update_id=1, callback_query=CallbackQuery(
            id="1", from_user=USER, chat_instance="x", data=data, message=message)))

    async def type(self, text: str, message_id: int = 900) -> None:
        self.telegram.put(message_id, text)
        await self.dp.feed_update(self.bot, Update(update_id=1, message=Message(
            message_id=message_id, date=datetime.now(timezone.utc), chat=CHAT, from_user=USER, text=text)))


def test_the_middleware_stands_right_after_the_language() -> None:
    dp = World().dp
    assert [type(m).__name__ for m in dp.callback_query.outer_middleware] == [
        "LocaleMiddleware", "NoticeOkMiddleware", "MaintenanceModeMiddleware", "BlockedUserMiddleware",
        "NavOriginMiddleware", "LiveRefreshStopMiddleware", "ConfigDocumentCleanupMiddleware"]
    assert "NoticeOkMiddleware" not in [type(m).__name__ for m in dp.message.outer_middleware]


async def _busy(world: World) -> dict[str, Any]:
    """A dialog in progress, a config on the screen (8) and the notice (7) under it."""
    world.telegram.put(8, "config.conf")
    world.telegram.put(7, "notice", with_ok())
    await world.state.set_state("Any:step")
    await world.state.update_data(typed="abc")
    await remember_config_document(world.state, key_id=5, message_ids=[8], payload="x")
    return await world.state.get_data()


@pytest.mark.parametrize("data", sorted(OK_CALLBACKS))
async def test_a_press_takes_the_message_away_and_touches_nothing_else(data: str) -> None:
    world = World()
    before = await _busy(world)
    await world.press(data)
    assert world.telegram.screen == {8: "config.conf"} and world.telegram.alerts == [None]
    assert await world.state.get_state() == "Any:step" and await world.state.get_data() == before
    assert world.handled == [] and world.panel_stopped == []
    # Any other button does all of it: the chain is the real one.
    await world.press("keys:list", on=9)
    assert world.telegram.screen == {} and world.handled == ["keys:list"] and world.panel_stopped == [UID]


@pytest.mark.parametrize("gate", ["blocked", "maintenance"])
async def test_a_gate_does_not_keep_the_message(gate: str) -> None:
    world = World(blocked=gate == "blocked", maintenance=gate == "maintenance")
    before = await _busy(world)
    await world.press(OK_CALLBACK)
    assert world.telegram.screen == {8: "config.conf"} and world.telegram.alerts == [None]
    assert await world.state.get_data() == before
    await world.press("keys:list", on=8)
    assert world.handled == [] and world.telegram.alerts[-1], "the gate is there for everything else"


@pytest.mark.parametrize("old", [False, True], ids=["message", "inaccessible"])
async def test_what_cannot_be_deleted_is_marked_as_read(old: bool) -> None:
    world = World(language="en")
    world.telegram.put(7, "notice", with_ok(OPEN))
    world.telegram.refuse = {DeleteMessage}
    await world.press(OK_CALLBACK, old=old)
    assert world.telegram.screen == {7: "✅ Read"} and world.telegram.buttons[7] == [] and world.telegram.alerts == [None]
    # A photo has no text to replace: the buttons go.
    world.telegram.put(7, "photo", with_ok(OPEN))
    world.telegram.refuse = {DeleteMessage, EditMessageText}
    await world.press(OK_CALLBACK, old=old)
    assert world.telegram.screen == {7: "photo"} and world.telegram.buttons[7] == [] and world.telegram.alerts == [None, None]
    # Nothing is allowed: the user is told so.
    world.telegram.put(7, "photo", with_ok())
    world.telegram.refuse = {DeleteMessage, EditMessageText, EditMessageReplyMarkup}
    await world.press(OK_CALLBACK, old=old)
    with use_locale("en"):
        assert world.telegram.alerts[-1] == t("notice_delete_by_hand")
    assert world.telegram.buttons[7] == [OK_CALLBACK]


async def test_an_old_message_goes_by_its_ids_and_a_second_press_is_silent() -> None:
    world = World()
    world.telegram.put(7, "notice", with_ok())
    await world.press(OK_CALLBACK, old=True)
    assert world.telegram.screen == {} and world.telegram.calls == ["DeleteMessage", "AnswerCallbackQuery"]
    await world.press(OK_CALLBACK)
    assert world.telegram.alerts == [None, None] and world.telegram.calls[2:] == ["DeleteMessage", "AnswerCallbackQuery"]


async def test_a_group_keeps_its_messages() -> None:
    world = World()
    world.telegram.put(7, "notice", with_ok())
    await world.press(OK_CALLBACK, chat=Chat(id=-100, type="supergroup"))
    assert world.telegram.screen == {7: "notice"} and world.telegram.alerts == [t("private_only_text")] and world.handled == []


# ── a card becomes the result ────────────────────────────────────────────────

class Helper:
    """The root helper behind «Подтвердить»."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    async def run(self, _helper: Path, args: Any, **_: Any) -> Any:
        self.calls.append(list(args))
        return SimpleNamespace(returncode=0, stdout="confirmed\n", stderr="")


def decision(kind: str, tmp_path: Path, **over: Any) -> tuple[World, Helper, Path, str]:
    helper, path = Helper(), tmp_path / f"{kind}.json"
    common = {"store": Meta(), "admin_ids": ADMINS, "path": path, "runner": helper}
    if kind == "ssh":
        path.write_text(migration(1), encoding="utf-8")
        world = World(security.router, ssh_port.router, ssh_port=SshPortMonitor(**common), ufw_deadman=None, **over)  # type: ignore[arg-type]
        return world, helper, path, f"sshport:ok:60022:{SINCE}"
    path.write_text(firewall("pending"), encoding="utf-8")
    world = World(security.router, ufw.router, ufw_deadman=UfwDeadmanMonitor(**common), ssh_port=None, **over)  # type: ignore[arg-type]
    return world, helper, path, f"ufw:ok:{SINCE}"


@pytest.fixture(autouse=True)
def _detach() -> Iterator[None]:
    """A router belongs to one dispatcher for good: let the next test have it."""
    yield
    for module in (security, ssh_port, ufw):
        module.router._parent_router = None


RESULT = {"ssh": "ssh_port_confirmed", "ufw": "ufw_confirmed"}


@pytest.mark.parametrize("old", [False, True], ids=["message", "inaccessible"])
@pytest.mark.parametrize("kind", ["ssh", "ufw"])
async def test_a_confirmed_card_is_the_result(kind: str, old: bool, tmp_path: Path) -> None:
    world, helper, _, data = decision(kind, tmp_path, totp=None)
    world.telegram.put(7, "the card")
    await world.press(data, old=old)
    assert len(helper.calls) == 1
    assert list(world.telegram.screen) == [7], "in its place, not a second message"
    assert t(RESULT[kind], port=60022, line="confirmed") == world.telegram.screen[7]
    assert world.telegram.buttons[7] == [OK_CALLBACK]


@pytest.mark.parametrize("kind", ["ssh", "ufw"])
async def test_with_the_code_asked_in_between_it_is_still_the_card(kind: str, tmp_path: Path) -> None:
    """The gate's «▶️ Продолжить» is under the code prompt: it carries the card's message id."""
    world, helper, _, data = decision(kind, tmp_path, totp=FakeTotp())
    world.telegram.put(7, "the card")
    await world.press(data)
    prompt = world.telegram.last_id
    assert helper.calls == [] and set(world.telegram.screen) == {7, prompt}
    await world.type("123456")
    assert [d.split("~")[0] for d in world.telegram.buttons[prompt]] == [f"{data}@7"]
    await world.press(world.telegram.buttons[prompt][0], on=prompt)
    assert len(helper.calls) == 1
    assert t(RESULT[kind], port=60022, line="confirmed") == world.telegram.screen[7]
    assert world.telegram.buttons[7] == [OK_CALLBACK] and prompt not in world.telegram.screen


@pytest.mark.parametrize("code", [False, True], ids=["at_once", "behind_the_code"])
@pytest.mark.parametrize("fails", [False, True], ids=["done", "failed"])
@pytest.mark.parametrize("kind", ["ssh", "ufw"])
async def test_a_slow_confirmation_is_shown_beside_the_card(
    kind: str, fails: bool, code: bool, tmp_path: Path, fake_timer: FakeTimer,
) -> None:
    """The card keeps «Подтвердить» for another try — the dead-man goes on counting — and becomes
    the result only when it is one; the progress goes away with the work."""
    world, helper, _, data = decision(kind, tmp_path, totp=FakeTotp() if code else None)
    world.telegram.put(7, "the card")
    world.telegram.buttons[7] = [data]
    on, press = 7, data
    if code:
        await world.press(data)
        on = world.telegram.last_id
        await world.type("123456")
        press = world.telegram.buttons[on][0]
    before, gate = set(world.telegram.screen) - {on}, asyncio.Event()

    async def slow(_helper: Path, args: Any, **_: Any) -> Any:
        helper.calls.append(list(args))
        await gate.wait()
        return SimpleNamespace(returncode=1 if fails else 0, stdout="confirmed\n", stderr="busy")

    helper.run = slow  # type: ignore[method-assign]
    pressed = asyncio.create_task(world.press(press, on=on))
    await fake_timer.parked(1)
    await fake_timer.advance(SHOW_AFTER_SECONDS)
    (progress,) = set(world.telegram.screen) - before - {7}
    assert "🔄" in world.telegram.screen[progress] and world.telegram.screen[7] == "the card"
    gate.set()
    await pressed
    assert progress not in world.telegram.screen
    if fails:
        assert world.telegram.screen[7] == "the card" and world.telegram.buttons[7] == [data]
    else:
        assert world.telegram.screen[7] == t(RESULT[kind], port=60022, line="confirmed") and world.telegram.buttons[7] == [OK_CALLBACK]


@pytest.mark.parametrize("kind", ["ssh", "ufw"])
async def test_an_outdated_card_is_left_with_the_button_alone(kind: str, tmp_path: Path) -> None:
    world, helper, path, data = decision(kind, tmp_path, totp=FakeTotp())
    path.write_text(migration(2) if kind == "ssh" else firewall("confirmed"), encoding="utf-8")
    world.telegram.put(7, "the card", with_ok())
    world.telegram.buttons[7] = [data]
    await world.press(data)
    assert world.telegram.buttons[7] == [OK_CALLBACK] and world.telegram.screen == {7: "the card"}
    assert world.telegram.alerts == [t("ssh_port_confirm_stale" if kind == "ssh" else "ufw_confirm_stale")]
    assert helper.calls == [] and await world.state.get_state() is None, "no code is asked for it"
    # A state that cannot be read is no reason to take «Подтвердить» away.
    path.write_text("{", encoding="utf-8")
    world.telegram.buttons[7] = [data]
    await world.press(data)
    assert world.telegram.buttons[7] == [data]


# ── the broadcasts ───────────────────────────────────────────────────────────

LANGUAGES = {1: "ru", 2: "en", 3: None}
OK_TEXT = {1: "✅ Ок", 2: "✅ OK", 3: "✅ Ок"}


class Broadcasts:
    def __init__(self, db: Database) -> None:
        self.users, self.db = UserRepository(db), db
        self.telegram = Telegram()
        self.bot = Bot("1:t", session=self.telegram)
        audit = SimpleNamespace(clock=ClockProvider(), write=self._quiet)
        self.service = AnnouncementService(
            users=SimpleNamespace(require_superadmin=self._quiet),  # type: ignore[arg-type]
            users_repo=self.users, announcements=AnnouncementRepository(db), audit=audit,  # type: ignore[arg-type]
            delay_seconds=0)

    async def _quiet(self, *_: Any, **__: Any) -> None:
        return None

    @property
    def said(self) -> dict[int, str]:
        """Recipient → the text of the button under the copy, which is its only row."""
        assert all(ends_with_ok(markup) and len(markup.inline_keyboard) == 1 for _, markup in self.telegram.copies)
        return {chat: markup.inline_keyboard[0][0].text for chat, markup in self.telegram.copies}


@pytest.fixture
async def sent(tmp_path: Path) -> AsyncIterator[Broadcasts]:
    db = Database(tmp_path / "vpn.db")
    await db.connect()
    try:
        await db.bootstrap()
        world = Broadcasts(db)
        for uid, language in LANGUAGES.items():
            await world.users.upsert_profile(TelegramUserProfile(uid, f"u{uid}", "U"), UserRole.APPROVED_USER, "now")
            await world.users.set_language(uid, language, "now")
        yield world
    finally:
        await db.close()


@pytest.mark.parametrize("ledger", [True, False], ids=["ledger", "no_ledger"])
async def test_a_copy_has_the_button_in_its_readers_language(sent: Broadcasts, ledger: bool) -> None:
    if not ledger:
        sent.service.announcements = None
    with use_locale("en"):  # the admin's
        result = await sent.service.send_to_all(actor_user_id=1, bot=sent.bot, from_chat_id=1, message_id=77)
    assert (result.success, result.failed) == (3, 0) and sent.said == OK_TEXT


async def test_a_scheduled_one_too(sent: Broadcasts) -> None:
    await sent.service.schedule_to_all(actor_user_id=1, from_chat_id=1, message_id=77, scheduled_at="2020-01-01T00:00:00+00:00")
    (result,) = await sent.service.check_and_send_due(sent.bot)
    assert result.success == 3 and sent.said == OK_TEXT


async def test_the_retry_too_and_a_language_that_cannot_be_read_stops_nothing(
    sent: Broadcasts, monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent.telegram.refuse = {CopyMessage}
    first = await sent.service.send_to_all(actor_user_id=1, bot=sent.bot, from_chat_id=1, message_id=77)
    assert first.failed == 3 and first.announcement_id is not None and first.source == (1, 77)
    sent.telegram.refuse = set()
    read = sent.users.get_by_id

    async def broken(user_id: int) -> Any:
        if user_id == 3:
            raise RuntimeError("database is locked")
        return await read(user_id)

    monkeypatch.setattr(sent.users, "get_by_id", broken)
    again = await sent.service.resume_batch(actor_user_id=1, bot=sent.bot, announcement_id=first.announcement_id, retry_failed=True)
    assert (again.success, again.failed) == (3, 0) and sent.said == OK_TEXT


async def test_the_maintenance_message_and_a_notice_too(sent: Broadcasts) -> None:
    bot: Any = Sent()
    await sent.service.send_text_to_all(actor_user_id=1, bot=SimpleNamespace(
        send_message=lambda *, chat_id, text, reply_markup: bot.send_message(chat_id, text, reply_markup)), text="works")  # type: ignore[arg-type]
    assert {chat: markup.inline_keyboard[-1][0].text for chat, _, markup in bot.messages} == OK_TEXT


class FallbackNotice:
    """What fallback_proxy_notice_send asks of the fallback and the announcements."""

    endpoints: Any = None

    def __init__(self, failed: int) -> None:
        self.failed = failed
        self.marked_before_the_end: list[Any] = []
        self.bot = Sent()

    async def proxy_notice(self) -> tuple[str, ...]:
        return ("socks5",)

    async def clear_proxy_notice(self, _actor: int) -> None:
        return None

    async def send_to_all(self, *, bot: Any, message_id: int, **_: Any) -> AnnouncementResult:
        assert bot.messages[-1][2] is None, "the source has no button while it is copied"
        self.marked_before_the_end = list(bot.marked)
        return AnnouncementResult(announcement_id=1, total=3, success=3 - self.failed, failed=self.failed, last_seen_id=3)


@pytest.mark.parametrize("failed", [0, 1])
async def test_the_source_of_the_copies_gets_the_button_once_nothing_is_left_to_copy(
    failed: int, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def yes(*_: Any, **__: Any) -> bool:
        return True

    shown: list[str] = []

    async def show(_callback: Any, _services: Any, text: str) -> None:
        shown.append(text)

    for name in ("_guard", "require_totp", "safe_callback_answer"):
        monkeypatch.setattr(admin_fallback, name, yes)
    monkeypatch.setattr(admin_fallback, "_show", show)
    monkeypatch.setattr(admin_fallback, "proxy_notice_text", lambda *_: "the proxies moved")
    notice = FallbackNotice(failed)
    monkeypatch.setattr(admin_fallback, "_service", lambda _services: notice)
    callback = SimpleNamespace(from_user=USER, message=SimpleNamespace(chat=CHAT), data="admin:ft:pxn:ok")
    await admin_fallback.fallback_proxy_notice_send(
        callback, None, SimpleNamespace(announcements=notice), notice.bot)  # type: ignore[arg-type]
    assert shown and notice.marked_before_the_end == []
    if failed:
        assert notice.bot.marked == [], "«Повторить» still copies it"
    else:
        ((chat, message, markup),) = notice.bot.marked
        assert (chat, message) == (UID, 501) and ends_with_ok(markup)


@pytest.mark.parametrize("failed", [0, 1])
async def test_the_retry_of_a_batch_gives_its_source_the_button(failed: int, monkeypatch: pytest.MonkeyPatch) -> None:
    async def yes(*_: Any, **__: Any) -> bool:
        return True

    async def resume_batch(**_: Any) -> AnnouncementResult:
        return AnnouncementResult(announcement_id=4, total=3, success=3 - failed, failed=failed, last_seen_id=3, source=(UID, 501))

    for name in ("ensure_private_callback", "require_superadmin", "require_totp", "safe_callback_answer", "_show_announcement_batches"):
        monkeypatch.setattr(admin, name, yes)
    bot = Sent()
    callback = SimpleNamespace(from_user=USER, message=SimpleNamespace(chat=CHAT), data="admin:announce:retry:4:ok")
    await admin.admin_announcement_batch_action(
        callback, SimpleNamespace(announcements=SimpleNamespace(resume_batch=resume_batch)), bot)  # type: ignore[arg-type]
    assert [(chat, message) for chat, message, _ in bot.marked] == ([] if failed else [(UID, 501)])
