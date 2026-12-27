"""The rescue bot's process (scripts/vpn-bot-rescue, docs/rescue-bot.md).

In-process, under VPN_BOT_RESCUE_SELFTEST=1: every path below a temporary root, every command a
stub here, the Bot API a recorder, the clocks the test's. deploy.sh runs this suite as root on the
production host.
"""

from __future__ import annotations

import base64
import errno
import importlib.machinery
import importlib.util
import io
import json
import os
import re
import string
import sys
import time
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

import utils.redact as bot_redact
from config.settings import _telegram_api_base
from utils import totp as otp

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "vpn-bot-rescue"
TOKEN = "123456789:" + "A" * 35
SECRET = otp.encode_secret(b"0123456789abcdefghij")
BOSS, SECOND, STRANGER = 100, 200, 666
BACKUP = "backup-abcdef1-20261201T100000.tar.gz"
OLD_BACKUP = "backup-abcdef2-20261101T100000.tar.gz"


class Clock:
    def __init__(self) -> None:
        self.wall, self.boot = 1_800_000_000.0, 5000.0

    def go(self, seconds: float) -> None:
        self.wall += seconds
        self.boot += seconds


@pytest.fixture
def mod(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> ModuleType:
    monkeypatch.setenv("VPN_BOT_RESCUE_SELFTEST", "1")
    monkeypatch.setenv("VPN_BOT_RESCUE_ROOT", str(tmp_path / "root"))
    monkeypatch.setenv("VPN_BOT_RESCUE_BIN", str(tmp_path / "bin"))
    for name in ("root/opt/vpn-service/services", "root/opt/vpn-service/logs", "root/run/vpn-bot", "root/root", "root/proc", "bin"):
        (tmp_path / name).mkdir(parents=True)
    (tmp_path / "root/opt/vpn-service/services/heartbeat.py").touch()
    loader = importlib.machinery.SourceFileLoader("vpn_bot_rescue_under_test", str(SCRIPT))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, loader.name, module)
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    loader.exec_module(module)
    return module


@pytest.fixture
def clock(mod: ModuleType, monkeypatch: pytest.MonkeyPatch) -> Clock:
    c = Clock()
    monkeypatch.setattr(mod, "boottime", lambda: c.boot)
    monkeypatch.setattr(mod.time, "time", lambda: c.wall)
    return c


class FakeApi:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.updates: list[Any] = []
        self.files: list[bytes] = []
        self.fail: Exception | None = None

    def call(self, method: str, *, within: float = 0, **params: Any) -> Any:
        if method == "getUpdates":
            self.calls.append((method, params))
            answer = self.updates.pop(0) if self.updates else []
            if isinstance(answer, Exception):
                raise answer
            return answer
        self.calls.append((method, params))
        if self.fail is not None:
            raise self.fail
        return {"message_id": 1000 + len(self.calls)}

    def document(self, chat: int, name: str, data: bytes, caption: str) -> Any:
        self.files.append(data)
        self.calls.append(("sendDocument", {"chat_id": chat, "caption": caption}))

    def shown(self) -> list[tuple[int, str]]:
        return [(p["chat_id"], p["text"]) for m, p in self.calls if m in ("sendMessage", "editMessageText")]

    def last(self) -> tuple[str, list[str]]:
        """The text shown last and the callback data under it."""
        params = [p for m, p in self.calls if m in ("sendMessage", "editMessageText")][-1]
        return params["text"], [b["callback_data"] for row in params["reply_markup"]["inline_keyboard"] for b in row]

    def alerts(self) -> list[str]:
        return [p["text"] for m, p in self.calls if m == "answerCallbackQuery" and p.get("show_alert")]


class FakeHost:
    """What the server says; the tests change it."""

    def __init__(self, mod: ModuleType, clock: Clock) -> None:
        self.mod, self.clock = mod, clock
        self.beat: float | None = clock.boot
        self.now_busy = ""
        self.why = mod.Cause("crash", "ValueError: boom")
        self.done: list[str] = []
        self.found: list[dict[str, str]] | None = [
            {"name": BACKUP, "created": "2026-12-01T10:00:00Z", "sha": "a" * 40, "db": "keep"},
            {"name": OLD_BACKUP, "created": "2026-11-01T10:00:00Z", "sha": "b" * 40, "db": "restore"}]
        self.running = False
        self.ok = True
        self.starts = True

    def last_beat(self) -> float | None:
        return self.beat

    def busy(self) -> str:
        return self.now_busy

    def cause(self) -> Any:
        return self.why

    def restart(self) -> bool:
        self.done.append("restart")
        self.beat = self.clock.boot + 1 if self.starts else None
        return True

    def backups(self) -> list[dict[str, str]] | None:
        return self.found

    def describe(self, sha: str) -> str:
        return {"a": "v3.7.0", "b": "v3.6.0"}[sha[0]]

    def start_rollback(self, archive: str) -> bool:
        self.done.append(f"rollback {archive}")
        self.running = True
        return self.starts

    def rollback_runs(self) -> bool:
        return self.running

    def rollback_ok(self) -> bool:
        return self.ok

    def version(self) -> str:
        return "v3.7.0-4-gabcdef1"

    def services(self) -> list[tuple[str, str]]:
        return [("xray", "active"), ("danted", "failed")]

    def last_deploy(self) -> tuple[str, str]:
        return "2026-12-01 10:00 UTC", "ok"

    def log_file(self) -> bytes:
        return b"the log"


class Lab:
    def __init__(self, mod: ModuleType, clock: Clock, monkeypatch: pytest.MonkeyPatch) -> None:
        self.mod, self.clock, self.mp = mod, clock, monkeypatch
        self.admins(({"id": BOSS, "lang": "ru", "totp": None}, {"id": SECOND, "lang": "en", "totp": None}))
        self.api, self.host = FakeApi(), FakeHost(mod, clock)
        self.bot = self.new_process()
        self._id = 10

    def admins(self, admins: tuple[dict[str, Any], ...]) -> None:
        self.mod.write_private(self.mod.BOT_FILE, {"token": TOKEN, "id": 123456789, "username": "rescue_bot", "api_base": ""})
        self.verb("access", {"admins": list(admins)})

    def verb(self, name: str, data: object = None) -> int:
        self.mp.setattr(sys, "stdin", io.StringIO(json.dumps(data)))
        return int(self.mod.main(name.split()))

    def new_process(self) -> Any:
        bot = self.mod.Rescue(self.api, self.host)
        bot.pause = Pause(self.clock)
        # The worker's job right here: the tests look at what it left.
        bot.spawn = lambda job: job()
        return bot

    def update(self, kind: str, body: dict[str, Any]) -> dict[str, Any]:
        self._id += 1
        return {"update_id": self._id, kind: body}

    def message(self, text: str, who: int = BOSS, *, chat: str = "private", age: float = 0) -> dict[str, Any]:
        where = {"id": who if chat == "private" else -5, "type": chat}
        return self.update("message", {"message_id": 7, "from": {"id": who}, "chat": where, "date": int(self.clock.wall - age), "text": text})

    def press(self, data: str, who: int = BOSS, message: int = 50) -> None:
        self.get(self.update("callback_query", {"id": "q", "from": {"id": who}, "data": data,
                                                "message": {"message_id": message, "chat": {"id": who, "type": "private"}}}))

    def get(self, *updates: Any) -> float:
        self.api.updates.append(list(updates))
        return float(self.bot.poll())

    def button(self, start: str) -> str:
        return next(data for data in self.api.last()[1] if data.startswith(start))


class Pause:
    def __init__(self, clock: Clock) -> None:
        self.clock = clock

    def wait(self, seconds: float) -> bool:
        self.clock.go(seconds)
        return False


@pytest.fixture
def lab(mod: ModuleType, clock: Clock, monkeypatch: pytest.MonkeyPatch) -> Lab:
    return Lab(mod, clock, monkeypatch)


# --------------------------------------------------------------------------- #
# Whom it answers
# --------------------------------------------------------------------------- #
def test_a_stranger_and_a_group_get_no_answer_at_all(lab: Lab) -> None:
    lab.get(lab.message("/start", STRANGER), lab.message("/start", BOSS, chat="supergroup"))
    lab.press("st", STRANGER)
    assert [m for m, _ in lab.api.calls] == ["getUpdates", "getUpdates"]


def test_start_is_remembered_and_shows_the_menu_in_the_admins_language(lab: Lab) -> None:
    lab.get(lab.message("/start", SECOND))
    text, buttons = lab.api.last()
    assert "Rescue bot" in text and buttons == ["st", "log", "rs", "rb"]
    assert lab.bot.state["started"] == [SECOND]


def test_a_changed_list_of_admins_is_read_without_a_restart(lab: Lab) -> None:
    lab.admins(({"id": STRANGER, "lang": "ru", "totp": None},))
    lab.bot.stamps = ()
    lab.get()
    lab.get(lab.message("/start", BOSS), lab.message("/start", STRANGER))
    assert [chat for chat, _ in lab.api.shown()] == [STRANGER]


# --------------------------------------------------------------------------- #
# Polling
# --------------------------------------------------------------------------- #
def test_the_offset_is_stored_before_the_update_is_handled(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[int] = []

    def handle(update: dict[str, Any]) -> None:
        seen.append(lab.mod.read_private(lab.mod.STATE_FILE)["offset"])
        raise RuntimeError("a crash")

    monkeypatch.setattr(lab.bot, "handle", handle)
    update = lab.message("/start")
    lab.get(update)
    assert seen == [update["update_id"] + 1]
    again = lab.new_process()
    again.poll()
    assert lab.api.calls[-1][1]["offset"] == update["update_id"] + 1, "a new process goes on after it"


@pytest.mark.parametrize(("error", "wait", "problem"), [
    pytest.param(("ApiError", 409, "Conflict"), 30.0, "conflict", id="another-poller"),
    pytest.param(("ApiError", 429, "Too Many Requests", 77), 77.0, "flood", id="flood"),
    pytest.param(("ApiError", 401, "Unauthorized"), 300.0, "token", id="revoked"),
    pytest.param(("ApiError", 502, "Bad Gateway"), 15.0, "api", id="server-error"),
    pytest.param(("NetError", "timeout"), 10.0, "net", id="no-network"),
])
def test_a_failed_poll_waits_and_goes_on(lab: Lab, error: tuple[Any, ...], wait: float, problem: str) -> None:
    lab.api.updates.append(getattr(lab.mod, error[0])(*error[1:]))
    assert lab.bot.poll() == wait
    lab.bot.publish()
    assert lab.mod.read_private(lab.mod.STATUS_FILE)["problem"] == problem
    assert not lab.get() and lab.bot.problem == ""


def test_the_token_is_in_no_error_and_no_log_line(mod: ModuleType, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(*_: Any, **__: Any) -> None:
        raise OSError(f"https://api.telegram.org/bot{TOKEN}/getUpdates")

    monkeypatch.setattr(mod.urllib.request, "urlopen", refused)
    with pytest.raises(mod.NetError) as caught:
        mod.Api(TOKEN).call("getUpdates")
    mod.log(f"{caught.value} {TOKEN}")
    assert TOKEN not in str(caught.value) and TOKEN not in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# What changes something
# --------------------------------------------------------------------------- #
def test_a_restart_is_confirmed_and_waits_for_the_answer(lab: Lab) -> None:
    lab.press("rs")
    assert lab.host.done == []
    lab.press(lab.button("rs:yes"))
    assert lab.host.done == ["restart"]
    assert lab.api.last()[0] == lab.mod.TEXTS["ru"]["restart_ok"]


def test_a_restart_that_does_not_help_says_the_cause(lab: Lab) -> None:
    lab.host.starts = False
    lab.press("rs")
    lab.press(lab.button("rs:yes"))
    text, buttons = lab.api.last()
    assert "не отвечает" in text and "ValueError: boom" in text and "rb" in buttons


def test_a_button_older_than_five_minutes_does_nothing(lab: Lab) -> None:
    lab.press("rs")
    old = lab.button("rs:yes")
    lab.clock.go(301)
    lab.press(old)
    assert lab.host.done == [] and lab.api.alerts() == [lab.mod.TEXTS["ru"]["expired"]]
    lab.get(lab.message("/restart", age=400))
    assert lab.api.alerts() == [lab.mod.TEXTS["ru"]["expired"]], "an old message is not even answered"


def _forged(lab: Lab, data: str, who: int = BOSS, message: int = 50) -> None:
    """The press does nothing: no restart, no rollback, the message stays, the pop-up says so."""
    before, shown = len(lab.api.alerts()), len(lab.api.shown())
    lab.press(data, who, message)
    lang = "en" if who == SECOND else "ru"
    assert lab.host.done == [] and len(lab.api.shown()) == shown
    assert lab.api.alerts()[before:] == [lab.mod.TEXTS[lang]["foreign"]]


@pytest.mark.parametrize("step", ["rs:yes", "rb:", "rb:yes"])
def test_a_button_works_only_for_its_admin_in_its_message(lab: Lab, step: str) -> None:
    lab.press(step[:2])
    if step == "rb:yes":
        lab.press(lab.button("rb:"))
    real = lab.button(step)
    assert len(real.encode()) <= 64
    _forged(lab, real, message=51)                      # the same button in another message
    _forged(lab, real, who=SECOND)                      # …of another superadmin
    verb, at, mark = real.rsplit(":", 2)
    _forged(lab, f"{verb}:{int(at) + 200}:{mark}")      # …made younger
    _forged(lab, f"{verb}:{at}:{mark[:-1]}")
    _forged(lab, f"{verb}:{at}:ё{mark[1:]}")
    _forged(lab, f"{verb}:{at}")                        # what a relay with the token could write
    _forged(lab, "rs:yes")
    _forged(lab, f"rs:yes:{at}:{mark}" if step != "rs:yes" else f"rb:yes0123456789ab:{at}:{mark}")
    lab.press(real)
    assert lab.api.alerts()[-1] == lab.mod.TEXTS["ru"]["foreign"], "the real one asks nothing more"
    assert lab.host.done == {"rs:yes": ["restart"], "rb:": [], "rb:yes": [f"rollback {BACKUP}"]}[step]


def test_a_forged_button_does_not_end_the_dialog_of_a_rollback(lab: Lab) -> None:
    lab.admins(({"id": BOSS, "lang": "ru", "totp": SECRET},))
    lab.bot.stamps = ()
    lab.get()
    lab.press("rb")
    lab.press(lab.button("rb:"))
    lab.press(lab.button("rb:yes"))
    _forged(lab, f"rs:yes:{int(lab.clock.wall)}:{'A' * 22}")
    assert BOSS in lab.bot.codes


def test_the_key_of_the_buttons_is_kept_nowhere(lab: Lab) -> None:
    lab.press("rs")
    button = lab.button("rs:yes")
    lab.bot = lab.new_process()   # a restart, or a rescue bot on another server
    _forged(lab, button)


def test_a_message_that_had_to_be_sent_anew_has_buttons_that_work(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    real = lab.api.call

    def call(method: str, **params: Any) -> Any:
        if method == "editMessageText":
            raise lab.mod.ApiError(400, "Bad Request: message to edit not found")
        return real(method, **params)

    monkeypatch.setattr(lab.api, "call", call)
    lab.press("rs")
    sent = [p for m, p in lab.api.calls if m == "sendMessage"][-1]
    assert [b["callback_data"] for row in sent["reply_markup"]["inline_keyboard"] for b in row] == ["menu"]
    signed = [p for m, p in lab.api.calls if m == "editMessageReplyMarkup"][-1]
    button = signed["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
    lab.press(button, message=signed["message_id"])
    assert lab.host.done == ["restart"]


@pytest.mark.parametrize("busy", ["deploy", "wizard", "reboot"])
def test_nothing_is_changed_while_something_else_goes(lab: Lab, busy: str) -> None:
    lab.press("rs")
    confirm = lab.button("rs:yes")
    lab.host.now_busy = busy
    lab.press(confirm)
    lab.press("rb")
    assert lab.host.done == []
    assert all(lab.mod.TEXTS["ru"][f"busy_{busy}"] in text for text in lab.api.alerts()) and len(lab.api.alerts()) == 2
    lab.press("st")
    assert "Состояние сервера" in lab.api.last()[0], "looking is always possible"


def test_a_rollback_without_the_second_factor(lab: Lab) -> None:
    lab.press("rb")
    text, buttons = lab.api.last()
    assert "Откатить версию" in text and [b[:3] for b in buttons] == ["rb:", "rb:", "men"]
    lab.press(buttons[1])
    assert "Вернётся и база от 2026-11-01" in lab.api.last()[0]
    lab.press(buttons[0])
    assert "База останется нынешней" in lab.api.last()[0]
    lab.press(lab.button("rb:yes"))
    assert lab.host.done == [f"rollback {BACKUP}"]
    # Another process sees its end: the rescue bot may have been restarted.
    lab.host.running = False
    lab.host.beat = lab.clock.boot
    lab.bot = lab.new_process()
    lab.bot.rollback_end()
    assert "Версия v3.7.0 возвращена" in lab.api.last()[0]
    before = len(lab.api.calls)
    lab.bot.rollback_end()
    assert len(lab.api.calls) == before, "said once"


def test_a_button_of_an_older_list_does_what_it_said_or_nothing(lab: Lab) -> None:
    """Two lists in two messages, and an update in between: the first place of the new list is
    another copy, and the old one would bring its database back now."""
    lab.press("rb")
    lab.press(lab.button("rb:"))
    yes = lab.button("rb:yes")
    kept, other = lab.host.found
    lab.host.found = [other, {**kept, "db": "restore"}]
    lab.press("rb")
    lab.press(yes)
    assert lab.host.done == [] and "Кнопка устарела" in str(lab.api.calls[-1])
    # The list on the screen is the last one, the server moved on without another list.
    lab.press("rb")
    lab.press(lab.button("rb:"))
    lab.host.found = [kept]
    lab.press(lab.button("rb:yes"))
    assert lab.host.done == [] and lab.api.last()[0] == lab.mod.TEXTS["ru"]["rollback_changed"]


def test_a_full_disk_leaves_the_status_the_logs_and_the_alert(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    """What the rescue bot is for: it says that the disk is full, and it does not die of it."""
    lab.get(lab.message("/start"))

    def full(path: str, value: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(lab.mod, "write_private", full)
    before = lab.bot.state["offset"]
    lab.press("st")
    assert lab.api.last()[0].startswith(lab.mod.TEXTS["ru"]["status"]), "answered"
    assert lab.bot.state["offset"] > before and not lab.bot.saved
    lab.press("rb")
    lab.press(lab.button("rb:"))
    lab.press(lab.button("rb:yes"))
    assert lab.host.done == [] and lab.api.last()[0] == lab.mod.TEXTS["ru"]["rollback_no_state"]
    assert lab.bot.state["rollback"] is None
    lab.api.calls.clear()
    _live(lab, 6, beats=False)
    assert lab.api.shown(), "the alert"


def test_a_failed_rollback_and_an_unreadable_list_are_said(lab: Lab) -> None:
    lab.bot.save(rollback={"admin": BOSS, "message": 5, "version": "v3.6.0"})
    lab.host.ok = False
    lab.bot.rollback_end()
    assert "Откат не удался" in lab.api.last()[0]
    lab.host.found = None
    lab.press("rb")
    assert lab.api.last()[0] == lab.mod.TEXTS["ru"]["rollback_list_failed"]
    lab.host.found = []
    lab.press("rb")
    assert lab.api.last()[0] == lab.mod.TEXTS["ru"]["rollback_none"]


# --------------------------------------------------------------------------- #
# The second factor
# --------------------------------------------------------------------------- #
def _code(lab: Lab, shift: int = 0) -> str:
    return otp.hotp(base64.b32decode(SECRET + "=" * (-len(SECRET) % 8)), int(lab.clock.wall) // 30 + shift)


def _ask_for_the_code(lab: Lab) -> None:
    lab.press("rb")
    lab.press(lab.button("rb:"))
    lab.press(lab.button("rb:yes"))


@pytest.fixture
def guarded(lab: Lab) -> Lab:
    lab.admins(({"id": BOSS, "lang": "ru", "totp": SECRET}, {"id": SECOND, "lang": "en", "totp": None}))
    lab.bot.admins = lab.mod.load_admins()
    return lab


def test_a_rollback_asks_for_the_code_and_a_code_works_once(guarded: Lab) -> None:
    lab = guarded
    _ask_for_the_code(lab)
    assert lab.host.done == [] and "Резервные коды здесь не подходят" in lab.api.last()[0]
    code = _code(lab)
    lab.get(lab.message(code))
    assert lab.host.done == [f"rollback {BACKUP}"]
    assert ("deleteMessage", {"chat_id": BOSS, "message_id": 7}) in lab.api.calls
    lab.host.running = False
    lab.bot.save(rollback=None)
    _ask_for_the_code(lab)
    lab.get(lab.message(code))
    assert len(lab.host.done) == 1 and "Код не подошёл" in lab.api.last()[0], "the same code again"


def test_a_code_the_main_bot_took_does_not_work_here_and_the_other_way_round(guarded: Lab, capsys: pytest.CaptureFixture[str]) -> None:
    lab = guarded
    now = int(lab.clock.wall) // 30
    lab.admins(({"id": BOSS, "lang": "ru", "totp": SECRET, "step": now},))
    lab.bot = lab.new_process()
    _ask_for_the_code(lab)
    lab.get(lab.message(_code(lab)))
    assert lab.host.done == [] and "Код не подошёл" in lab.api.last()[0]
    lab.clock.go(30)
    lab.get(lab.message(_code(lab)))
    assert lab.host.done == [f"rollback {BACKUP}"]
    capsys.readouterr()
    for step, free in ((now + 1, False), (now + 2, True), (now + 2, False)):
        assert lab.verb(f"claim {BOSS} {step}") == 0
        assert json.loads(capsys.readouterr().out) == {"ok": free, "until": 0}
    lab.clock.go(30)
    _ask_for_the_code(lab)
    lab.get(lab.message(_code(lab)))
    assert len(lab.host.done) == 1 and "Код не подошёл" in lab.api.last()[0], "the main bot took it a moment ago"


def test_a_step_that_is_not_of_now_is_nobodys(guarded: Lab, capsys: pytest.CaptureFixture[str]) -> None:
    now = int(guarded.clock.wall) // 30
    for args in (f"{BOSS} {now + 100}", f"{BOSS} x", f"-1 {now}"):
        assert guarded.verb(f"claim {args}") == 2
    assert not guarded.mod.hp(guarded.mod.STEPS_FILE).exists()


def test_a_code_that_cannot_be_written_down_starts_nothing(guarded: Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    lab = guarded
    _ask_for_the_code(lab)

    def full(*_: object) -> bool:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(lab.mod, "claim_step", full)
    lab.get(lab.message(_code(lab)))
    assert lab.host.done == []


def test_five_wrong_codes_close_the_rollback_also_after_a_restart(guarded: Lab) -> None:
    lab = guarded
    _ask_for_the_code(lab)
    for _ in range(5):
        lab.get(lab.message("000000" if _code(lab) != "000000" else "111111"))
    texts = dict(lab.api.shown())
    assert "Пять неверных кодов" in texts[BOSS] and str(BOSS) in texts[SECOND]
    lab.bot = lab.new_process()
    _ask_for_the_code(lab)
    lab.get(lab.message(_code(lab)))
    assert lab.host.done == []
    lab.clock.go(16 * 60)
    _ask_for_the_code(lab)
    lab.get(lab.message(_code(lab)))
    assert lab.host.done == [f"rollback {BACKUP}"]


def test_five_wrong_codes_in_all_close_both_bots(guarded: Lab, capsys: pytest.CaptureFixture[str]) -> None:
    lab = guarded
    now = int(lab.clock.wall) // 30
    for count in (1, 2, 3):
        assert lab.verb(f"wrong {BOSS}") == 0
        assert json.loads(capsys.readouterr().out) == {"wrong": count, "until": 0, "new": False}
    _ask_for_the_code(lab)
    for left in (1, 0):
        lab.get(lab.message("000000" if _code(lab) != "000000" else "111111"))
        assert left == 0 or "Осталось попыток: 1" in lab.api.last()[0]
    assert "ни в основном боте" in dict(lab.api.shown())[BOSS]
    until = int(lab.clock.wall) + 900
    for args in (f"claim {BOSS} {now}", f"claim {BOSS} 0"):
        assert lab.verb(args) == 0
        assert json.loads(capsys.readouterr().out) == {"ok": False, "until": until}
    assert lab.verb(f"wrong {BOSS}") == 0
    assert json.loads(capsys.readouterr().out) == {"wrong": 0, "until": until, "new": False}
    assert lab.verb(f"claim {SECOND} {now}") == 0, "the others are not locked"
    assert json.loads(capsys.readouterr().out)["ok"]
    assert lab.verb(f"forget {BOSS}") == 0 and lab.verb(f"claim {BOSS} {now}") == 0
    assert json.loads(capsys.readouterr().out)["ok"], "a console reset takes the lock along"


def test_a_code_right_in_one_bot_starts_the_count_anew_in_both(guarded: Lab, capsys: pytest.CaptureFixture[str]) -> None:
    lab = guarded
    for _ in range(4):
        lab.verb(f"wrong {BOSS}")
    lab.verb(f"claim {BOSS} {int(lab.clock.wall) // 30}")
    capsys.readouterr()
    lab.verb(f"wrong {BOSS}")
    assert json.loads(capsys.readouterr().out) == {"wrong": 1, "until": 0, "new": False}


def test_without_a_rescue_bot_the_main_bot_counts_by_itself(guarded: Lab, capsys: pytest.CaptureFixture[str]) -> None:
    """0 in a row: there is no list of both, so services/totp.py keeps its own count."""
    lab = guarded
    lab.mod.hp(lab.mod.BOT_FILE).unlink()
    for _ in range(6):
        assert lab.verb(f"wrong {BOSS}") == 0
        assert json.loads(capsys.readouterr().out) == {"wrong": 0, "until": 0, "new": False}


def test_a_backup_code_and_a_secret_that_is_not_known_do_not_open_it(guarded: Lab) -> None:
    lab = guarded
    _ask_for_the_code(lab)
    lab.get(lab.message("abcd-efgh"))
    assert "Код не подошёл" in lab.api.last()[0]
    lab.admins(({"id": BOSS, "lang": "ru", "totp": ""},))
    lab.bot.admins = lab.mod.load_admins()
    _ask_for_the_code(lab)
    assert lab.api.last()[0] == lab.mod.TEXTS["ru"]["rollback_code_unknown"]
    lab.get(lab.message(_code(lab)))
    assert lab.host.done == []


def test_a_code_after_five_minutes_and_while_a_deploy_goes(guarded: Lab) -> None:
    lab = guarded
    _ask_for_the_code(lab)
    lab.clock.go(301)
    lab.get(lab.message(_code(lab)))
    assert lab.api.last()[0] == lab.mod.TEXTS["ru"]["expired"]
    _ask_for_the_code(lab)
    lab.host.now_busy = "deploy"
    lab.get(lab.message(_code(lab)))
    assert lab.host.done == [] and "обновление или откат" in lab.api.last()[0]


# --------------------------------------------------------------------------- #
# The alert
# --------------------------------------------------------------------------- #
def _live(lab: Lab, minutes: float, *, beats: bool) -> None:
    for _ in range(int(minutes * 60 / 25)):
        lab.clock.go(25)
        if beats:
            lab.host.beat = lab.clock.boot - 5
        lab.get()
        lab.bot.look()


def test_one_message_when_the_bot_is_silent_and_one_when_it_is_back(lab: Lab) -> None:
    _live(lab, 5, beats=True)
    assert lab.api.shown() == []
    _live(lab, 2, beats=False)
    assert lab.api.shown() == [], "three minutes are not over"
    _live(lab, 10, beats=False)
    assert [chat for chat, _ in lab.api.shown()] == [BOSS, SECOND]
    assert "не работает" in lab.api.shown()[0][1] and "ValueError: boom" in lab.api.shown()[0][1]
    lab.bot = lab.new_process()
    _live(lab, 10, beats=False)
    assert len(lab.api.shown()) == 2, "a restart of the rescue bot does not repeat it"
    _live(lab, 1, beats=True)
    assert len(lab.api.shown()) == 4 and "снова работает" in lab.api.shown()[2][1]


@pytest.mark.parametrize("gone", [pytest.param(False, id="the_mark_stays"), pytest.param(True, id="the_mark_is_gone")])
def test_the_three_minutes_count_from_the_last_sign_of_life(lab: Lab, gone: bool) -> None:
    _live(lab, 5, beats=True)
    last = lab.host.beat
    lab.host.beat = None if gone else last
    while not lab.api.shown():
        lab.clock.go(25)
        lab.get()
        lab.bot.look()
        assert lab.clock.boot - last < 400
    assert lab.mod.DOWN_SECONDS <= lab.clock.boot - last < lab.mod.DOWN_SECONDS + 25


def test_an_ordinary_deploy_a_reboot_and_a_lost_network_are_no_alert(lab: Lab) -> None:
    lab.host.now_busy = "deploy"
    _live(lab, 40, beats=False)
    lab.host.now_busy = ""
    _live(lab, 2.5, beats=False)
    assert lab.api.shown() == [], "the count begins after the deploy"
    for _ in range(40):
        lab.clock.go(25)
        lab.api.updates.append(lab.mod.NetError("timeout"))
        lab.bot.poll()
        lab.bot.look()
    assert lab.api.shown() == []


def test_an_alert_nobody_got_is_sent_again(lab: Lab) -> None:
    lab.api.fail = lab.mod.NetError("timeout")
    _live(lab, 5, beats=False)
    lab.api.fail = None
    before = len(lab.api.shown())
    _live(lab, 1, beats=False)
    assert len(lab.api.shown()) == before + 2


# --------------------------------------------------------------------------- #
# The server, through its commands
# --------------------------------------------------------------------------- #
def _stub(mod: ModuleType, name: str, script: str) -> None:
    path = mod.ROOT.parent / "bin" / name
    path.write_text(f"#!/bin/sh\n{script}\n", encoding="utf-8")
    path.chmod(0o755)


def _show(mod: ModuleType, **facts: str) -> None:
    lines = "\n".join(f"{k}={v}" for k, v in {"LoadState": "loaded", **facts}.items())
    _stub(mod, "systemctl", f"cat <<'EOF'\n{lines}\nEOF")


@pytest.mark.parametrize(("facts", "journal", "cause"), [
    pytest.param({"LoadState": "not-found"}, "", "gone", id="no-unit"),
    pytest.param({"ActiveState": "inactive", "Result": "success"}, "", "stopped", id="stopped-by-hand"),
    pytest.param({"ActiveState": "activating", "Result": "oom-kill"}, "Killed", "oom", id="oom"),
    pytest.param({"ActiveState": "activating", "Result": "exit-code", "ExecMainStatus": "203"}, "x", "venv", id="no-interpreter"),
    pytest.param({"ActiveState": "activating", "Result": "exit-code"}, "ModuleNotFoundError: No module named 'aiogram'", "venv", id="no-library"),
    pytest.param({"ActiveState": "activating", "Result": "exit-code"}, "ImportError: cannot import name 'x' from 'bot.app'", "code", id="code"),
    pytest.param({"ActiveState": "activating", "Result": "exit-code"}, "sqlite3.DatabaseError: database disk image is malformed", "db", id="database"),
    pytest.param({"ActiveState": "activating", "Result": "exit-code"}, "aiogram.exceptions.TelegramUnauthorizedError: Unauthorized", "token", id="token"),
    pytest.param({"ActiveState": "activating", "Result": "exit-code"}, "config.settings.SettingsError: BOT_TOKEN", "env", id="settings"),
    pytest.param({"ActiveState": "failed", "Result": "exit-code"}, "ZeroDivisionError: division by zero", "crash", id="crash"),
    pytest.param({"ActiveState": "active", "Result": "success", "ActiveEnterTimestampMonotonic": "0"}, "working", "hung", id="active-but-hangs"),
])
def test_the_cause_in_plain_words(mod: ModuleType, facts: dict[str, str], journal: str, cause: str) -> None:
    _show(mod, **facts)
    _stub(mod, "journalctl", f"cat <<'EOF'\n{journal}\nEOF")
    found = mod.Host().cause()
    assert found.key == cause
    assert mod.tr("ru", f"cause_{found.key}") != mod.tr("en", f"cause_{found.key}")


def test_the_old_error_before_the_last_two_starts_is_not_the_cause(mod: ModuleType) -> None:
    _show(mod, ActiveState="failed", Result="exit-code")
    start = f"Starting {mod.BOT_UNIT} - VPN Telegram Bot..."
    lines = [start, "ModuleNotFoundError: No module named 'x'", start, "ZeroDivisionError: a", start, "ZeroDivisionError: b"]
    _stub(mod, "journalctl", "cat <<'EOF'\n" + "\n".join(lines) + "\nEOF")
    assert mod.Host().cause().key == "crash"


def test_a_broken_database_and_a_missing_venv_do_not_matter_to_it(lab: Lab, mod: ModuleType) -> None:
    """Nothing of the project is opened: garbage in every place the main bot needs."""
    app = mod.hp(mod.APP_DIR)
    (app / "data").mkdir()
    (app / "data/vpn.db").write_bytes(b"garbage")
    lab.bot.host = mod.Host()
    _stub(mod, "systemctl", 'case "$*" in *"-- vpn-bot.service") printf "LoadState=loaded\\nActiveState=activating\\nResult=exit-code\\nExecMainStatus=203\\n";; esac')
    _stub(mod, "journalctl", "echo status=203/EXEC")
    lab.press("st")
    assert "библиотеки бота" in lab.api.last()[0]
    source = SCRIPT.read_text(encoding="utf-8")
    imported = set(re.findall(r"^(?:import|from) ([\w.]+)", source, re.MULTILINE))
    assert {name.split(".")[0] for name in imported} <= set(sys.stdlib_module_names) - {"sqlite3"}
    assert source.startswith("#!/usr/bin/python3 -I\n")


def test_the_log_has_both_sources_and_no_secret(mod: ModuleType) -> None:
    mod.write_private(mod.BOT_FILE, {"token": TOKEN})
    mod.write_private(mod.TOTP_FILE, {"1": SECRET})
    mod.hp(mod.ENV_FILE).write_text("BOT_TOKEN='987654321:short-but-secret'\nSOCKS5_PASSWORD=hunter2hunter2 # why\nPUBLIC_HOST=vpn.example.net\n", encoding="utf-8")
    _stub(mod, "journalctl", f"echo 'before the logger {TOKEN} hunter2hunter2 {SECRET} 987654321:short-but-secret'")
    mod.hp(f"{mod.APP_DIR}/logs/bot.log").write_text("y" * 100 + "\npath /sub/abcdefghijklmnopqrst on vpn.example.net\n", encoding="utf-8")
    data = mod.Host().log_file().decode()
    assert "before the logger" in data and "vpn.example.net" in data
    for secret in (TOKEN, "hunter2", SECRET, "short-but-secret", "abcdefghijklmnopqrst"):
        assert secret not in data


@pytest.mark.parametrize("held", [True, False])
def test_a_deploy_is_known_by_its_lock(mod: ModuleType, held: bool) -> None:
    lock = mod.hp(mod.DEPLOY_LOCK)
    lock.touch()
    st = lock.stat()
    place = f"{mod.os.major(st.st_dev):02x}:{mod.os.minor(st.st_dev):02x}:{st.st_ino if held else st.st_ino + 1}"
    mod.hp("/proc/locks").write_text(f"1: FLOCK  ADVISORY  WRITE 712 {place} 0 EOF\n2: POSIX  ADVISORY  READ 9 00:19:5 0 EOF\n", encoding="ascii")
    _show(mod, ActiveState="inactive")
    assert mod.Host().busy() == ("deploy" if held else "")


def test_a_restart_holds_the_locks_of_a_deploy_and_of_the_wizard(mod: ModuleType, tmp_path: Path) -> None:
    """While the bot restarts neither can begin; the locks are free again afterwards."""
    _stub(mod, "systemctl", f"""case "$1" in
  restart) for lock in {mod.hp(mod.DEPLOY_LOCK)} {mod.hp(mod.WIZARD_LOCK)}; do flock -n "$lock" true && echo free || echo held; done >> {tmp_path}/seen; echo restart >> {tmp_path}/seen;;
  is-system-running) echo running;; list-units) ;; *) echo ActiveState=inactive;; esac""")
    assert mod.Host().restart() is True
    assert (tmp_path / "seen").read_text().split() == ["held", "held", "restart"]
    with mod.maintenance() as free:
        assert free


@pytest.mark.parametrize("what", ["deploy", "wizard", "unit"])
def test_what_began_after_the_press_is_not_disturbed(lab: Lab, mod: ModuleType, tmp_path: Path, what: str) -> None:
    """The bot is stopped by a deploy on purpose: a restart that was confirmed a moment earlier leaves it so."""
    begun = "active" if what == "unit" else "inactive"
    _stub(mod, "systemctl", f'case "$1" in restart|reset-failed) echo "$1" >> {tmp_path}/seen;; list-units) ;; is-system-running) echo running;; *) echo ActiveState={begun};; esac')
    lab.press("rs")
    confirm = lab.button("rs:yes")
    real, lab.host.restart = mod.Host(), lambda: real.restart()   # type: ignore[method-assign]
    if what == "unit":
        lab.press(confirm)
    else:
        with open(mod.hp(mod.DEPLOY_LOCK if what == "deploy" else mod.WIZARD_LOCK), "w", encoding="ascii") as lock:
            mod.fcntl.flock(lock, mod.fcntl.LOCK_EX)
            lab.press(confirm)
    assert not (tmp_path / "seen").exists()
    assert "Перезапустить бота" not in lab.api.last()[0] and lab.api.last()[0] == mod.tr("ru", "busy", busy=mod.tr("ru", "busy_deploy"))


def test_a_lock_that_cannot_be_made_does_not_leave_the_bot_down(mod: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    def full(*_: Any, **__: Any) -> int:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(mod.os, "open", full)
    with mod.maintenance() as free:
        assert free


def test_a_writing_verb_leaves_the_sandbox_of_the_bot_without_root(mod: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    """deploy/vpn-bot.nonroot.example.service: ProtectSystem=strict holds for a helper of sudo too."""
    ns = {"/proc/self/ns/mnt": "mnt:[4026532999]", "/proc/1/ns/mnt": "mnt:[4026531841]"}
    monkeypatch.setattr(mod, "SELFTEST", False)
    monkeypatch.setattr(mod.os, "geteuid", lambda: 0)
    monkeypatch.setattr(mod.os, "readlink", lambda path: ns[path])
    monkeypatch.delenv(mod.HOSTNS_ENV, raising=False)
    for argv in (["configure"], ["access"], ["on"], ["off"], ["claim", "5", "59000001"], ["wrong", "5"], ["forget", "5"]):
        again = mod.host_mount_namespace_argv(argv)
        assert again is not None and again[:3] == ["nsenter", "--mount=/proc/1/ns/mnt", "--"] and again[-len(argv):] == argv
    for argv in (["run"], ["status"], ["test", "5"], []):
        assert mod.host_mount_namespace_argv(argv) is None, "reads, or the unit with a sandbox of its own"
    monkeypatch.setenv(mod.HOSTNS_ENV, "1")
    assert mod.host_mount_namespace_argv(["on"]) is None, "never twice"
    monkeypatch.delenv(mod.HOSTNS_ENV)
    ns["/proc/self/ns/mnt"] = ns["/proc/1/ns/mnt"]
    assert mod.host_mount_namespace_argv(["on"]) is None, "already there: root's unit"


def test_a_run_of_the_wizard_and_a_boot_are_busy(mod: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    _stub(mod, "systemctl", 'case "$*" in *list-units*) echo "vpn-bot-wizard-7.service loaded active running";; *) echo ActiveState=inactive;; esac')
    assert mod.Host().busy() == "wizard"
    _stub(mod, "systemctl", 'case "$1" in is-system-running) echo starting;; list-units) ;; *) echo ActiveState=inactive;; esac')
    monkeypatch.setattr(mod, "boottime", lambda: 60.0)
    assert mod.Host().busy() == "reboot"
    monkeypatch.setattr(mod, "boottime", lambda: 7200.0)
    assert mod.Host().busy() == "", "a boot job that hangs for hours does not lock the rescue bot"


def test_the_heartbeat_and_a_version_without_it(mod: ModuleType) -> None:
    beat = mod.hp(mod.HEARTBEAT)
    host = mod.Host()
    assert host.last_beat() is None
    beat.write_text(f"{mod.boottime():.3f}\n", encoding="ascii")
    assert host.last_beat() == pytest.approx(mod.boottime(), abs=5)
    beat.write_text("garbage", encoding="ascii")
    assert host.last_beat() is None
    mod.hp(mod.HEARTBEAT_SOURCE).unlink()
    now = int(time.clock_gettime(time.CLOCK_MONOTONIC) * 1_000_000)
    _show(mod, ActiveState="active", ActiveEnterTimestampMonotonic=str(now))
    assert host.last_beat() is None, "an older version that has only just begun"
    _show(mod, ActiveState="active", ActiveEnterTimestampMonotonic="0")
    assert (host.last_beat() is not None) == (now > 60_000_000)


def test_the_list_of_versions_and_the_unit_of_the_rollback(mod: ModuleType, tmp_path: Path) -> None:
    lines = ["[rollback:head sha=" + "c" * 40 + " live_schema=54]",
             f"[rollback:backup name={BACKUP} created=2026-12-01T10:00:00Z sha={'a' * 40} eligible=yes db=keep reason=ok bytes=5]",
             f"[rollback:backup name={OLD_BACKUP} created=2026-11-01T10:00:00Z sha={'b' * 40} eligible=no db=- reason=current bytes=5]",
             "[rollback:backup name=../../etc/passwd created=x sha=x eligible=yes db=keep reason=ok bytes=5]"]
    _stub(mod, "systemd-run", f"echo \"$@\" >> {tmp_path}/calls\ncat <<'EOF'\n" + "\n".join(lines) + "\nEOF")
    _stub(mod, "systemctl", 'case "$1" in is-system-running) echo running;; list-units) ;; *) echo ActiveState=inactive;; esac')
    host = mod.Host()
    assert [b["name"] for b in host.backups() or []] == [BACKUP]
    assert host.start_rollback(BACKUP) and not host.start_rollback("x; reboot")
    listed, begun = (tmp_path / "calls").read_text(encoding="utf-8").splitlines()
    assert "--setenv=ROLLBACK_LIST=1" in listed and "--wait" in listed
    assert f"--unit={mod.ROLLBACK_UNIT}" in begun and f"--setenv=ROLLBACK_ARCHIVE={BACKUP}" in begun and "--wait" not in begun
    _stub(mod, "systemd-run", "exit 1")
    assert host.backups() is None and not host.start_rollback(BACKUP)


def test_a_rollback_keeps_the_wizard_out_until_it_is_over(mod: ModuleType, tmp_path: Path) -> None:
    """The unit's own command, run here in place of systemd: a restore of a backup writes the same files."""
    _stub(mod, "systemctl", 'case "$1" in is-system-running) echo running;; list-units) ;; *) echo ActiveState=inactive;; esac')
    _stub(mod, "systemd-run", 'while [ "${1#--}" != "$1" ]; do shift; done; "$@" </dev/null >/dev/null 2>&1 &')
    lock, script = mod.hp(mod.WIZARD_LOCK), mod.hp(f"{mod.APP_DIR}/scripts/redeploy.sh")
    script.parent.mkdir(parents=True, exist_ok=True)
    mod.os.mkfifo(tmp_path / "end")
    script.write_text(f"flock -n {lock} true && echo free > {tmp_path}/seen || echo held > {tmp_path}/seen\ncat {tmp_path}/end\n", encoding="utf-8")
    assert mod.Host().start_rollback(BACKUP) is True
    with open(tmp_path / "end", "w", encoding="ascii"):   # opens when the rollback has come to its end
        assert (tmp_path / "seen").read_text(encoding="ascii").split() == ["held"]
        with mod.maintenance() as free:
            assert not free
    with open(lock, "w", encoding="ascii") as again:
        mod.fcntl.flock(again, mod.fcntl.LOCK_EX)   # free once it is over


@pytest.mark.parametrize("what", ["deploy", "wizard", "unit"])
def test_no_rollback_begins_beside_what_began_after_the_code(lab: Lab, mod: ModuleType, tmp_path: Path, what: str) -> None:
    begun = "active" if what == "unit" else "inactive"
    _stub(mod, "systemctl", f'case "$1" in list-units) ;; is-system-running) echo running;; *) echo ActiveState={begun};; esac')
    _stub(mod, "systemd-run", f"echo begun >> {tmp_path}/calls")
    real, lab.host.start_rollback = mod.Host(), lambda archive: real.start_rollback(archive)   # type: ignore[method-assign]
    lab.press("rb")
    lab.press(lab.button("rb:"))
    confirm = lab.button("rb:yes")
    if what == "unit":
        lab.press(confirm)
    else:
        with open(mod.hp(mod.DEPLOY_LOCK if what == "deploy" else mod.WIZARD_LOCK), "w", encoding="ascii") as held:
            mod.fcntl.flock(held, mod.fcntl.LOCK_EX)
            lab.press(confirm)
    assert not (tmp_path / "calls").exists() and not lab.bot.state.get("rollback")
    assert lab.api.last()[0] == mod.tr("ru", "busy", busy=mod.tr("ru", "busy_deploy"))


# --------------------------------------------------------------------------- #
# The verbs
# --------------------------------------------------------------------------- #
def test_the_files_are_private_and_off_forgets_everything(lab: Lab, mod: ModuleType, capsys: pytest.CaptureFixture[str]) -> None:
    assert lab.verb("configure", {"token": TOKEN, "username": "rescue_bot", "api_base": ""}) == 0
    assert lab.verb("access", {"admins": [{"id": BOSS, "lang": "xx", "totp": SECRET}, {"id": SECOND, "lang": "en", "totp": ""}]}) == 0
    files = [mod.hp(path) for path in (mod.BOT_FILE, mod.ADMINS_FILE, mod.TOTP_FILE)]
    assert {f.stat().st_mode & 0o777 for f in files} == {0o600}
    assert SECRET not in files[1].read_text(encoding="utf-8")
    assert mod.load_admins()[SECOND] == mod.Admin(SECOND, "en", True)
    _show(mod, ActiveState="active", UnitFileState="enabled")
    assert lab.verb("status") == 0
    said = capsys.readouterr().out
    assert json.loads(said)["username"] == "rescue_bot" and TOKEN not in said and SECRET not in said
    assert lab.verb("off") == 0
    assert not any(f.exists() for f in files)
    assert lab.verb("access", {"admins": []}) == 2, "no list and no secrets without a token"
    assert lab.verb("on") == 2


def test_forget_takes_one_admins_second_factor_away(guarded: Lab) -> None:
    lab = guarded
    assert lab.verb(f"forget {BOSS}") == 0
    assert lab.mod.load_admins()[BOSS].totp is False and lab.mod.read_private(lab.mod.TOTP_FILE) == {}


@pytest.mark.parametrize("data", [
    pytest.param({"token": "x"}, id="no-token"),
    pytest.param({"token": TOKEN, "username": "a b"}, id="name"),
    pytest.param({"token": TOKEN, "username": "ab", "api_base": "file:///etc"}, id="address"),
    pytest.param({"token": TOKEN, "username": "ab", "api_base": "http://192.0.2.1:8081"}, id="plain-http"),
    pytest.param({"token": TOKEN, "username": "ab", "api_base": "https://u:p@example.net"}, id="login"),
])
def test_configure_refuses_what_is_no_bot(lab: Lab, data: dict[str, str]) -> None:
    assert lab.verb("configure", data) == 2


@pytest.mark.parametrize("base", ["http://[::1]:8081", "http://127.0.0.1:8081", "https://api.example.net/bot", "http://localhost:8081"])
def test_the_address_the_main_bot_uses_is_good_here_too(lab: Lab, monkeypatch: pytest.MonkeyPatch, base: str) -> None:
    assert _telegram_api_base("TELEGRAM_API_BASE", base) == base
    assert lab.verb("configure", {"token": TOKEN, "username": "ab", "api_base": base}) == 0
    assert lab.mod.read_private(lab.mod.BOT_FILE)["api_base"] == base


def test_another_token_starts_the_process_again_with_a_state_of_its_own(lab: Lab, capsys: pytest.CaptureFixture[str]) -> None:
    """A restored backup, or another bot connected: the old process ends by itself, and what it
    wrote in the meantime is not the new bot's — its offset would skip updates."""
    lab.get(lab.message("/start"))
    assert lab.bot.state["started"] == [BOSS]
    lab.verb("configure", {"token": "987654321:" + "N" * 35, "username": "another_bot"})
    lab.bot.save(offset=5000)
    with pytest.raises(SystemExit) as left:
        lab.get()
    assert left.value.code == 0, "Restart=always"
    capsys.readouterr()
    lab.verb("status")
    said = json.loads(capsys.readouterr().out)
    assert said["username"] == "another_bot" and said["started"] == [] and said["polled_ago"] is None
    fresh = lab.new_process()
    assert fresh.state == {"bot": 987654321}


def test_a_held_lock_is_found_in_a_list_that_is_read_line_by_line(mod: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    lock, locks = tmp_path / "deploy.lock", tmp_path / "locks"
    lock.touch()
    st = lock.stat()
    monkeypatch.setattr(mod, "hp", lambda path: locks if path == "/proc/locks" else lock)
    other = "1: FLOCK  ADVISORY  WRITE 10 00:18:1 0 EOF\n"
    mine = f"2: FLOCK  ADVISORY  WRITE 11 {os.major(st.st_dev):02x}:{os.minor(st.st_dev):02x}:{st.st_ino} 0 EOF\n"
    for text, held in ((other, False), (other + mine, True), (other + mine.replace("FLOCK", "POSIX"), False)):
        locks.write_text(text, encoding="ascii")
        assert mod.lock_held("/run/x.lock") is held
    locks.write_text(other * 20, encoding="ascii")
    monkeypatch.setattr(mod, "MAX_LOCKS_BYTES", 100)
    assert mod.lock_held("/run/x.lock"), "not read to its end: nothing is changed meanwhile"


def test_what_proc_has_is_read_from_its_start(mod: ModuleType) -> None:
    """/proc files cannot be read from their end."""
    assert "MemTotal" in mod.head_of(Path("/proc/meminfo"), 8192)


def test_a_file_others_can_read_is_not_used(mod: ModuleType) -> None:
    mod.write_private(mod.BOT_FILE, {"token": TOKEN})
    mod.hp(mod.BOT_FILE).chmod(0o644)
    assert mod.read_private(mod.BOT_FILE) is None


# --------------------------------------------------------------------------- #
# The texts, the copies, the unit
# --------------------------------------------------------------------------- #
def test_both_languages_say_the_same_things(mod: ModuleType) -> None:
    ru, en = mod.TEXTS["ru"], mod.TEXTS["en"]
    assert set(ru) == set(en)

    def fields(text: str) -> set[str]:
        return {name for _, name, _, _ in string.Formatter().parse(text) if name}

    for key in ru:
        assert fields(ru[key]) == fields(en[key]), key
        assert not re.search(r"systemctl|sudo|\.env|journalctl|/etc/|/opt/|vpn-bot\.service", ru[key] + en[key]), key
        for lang in (ru, en):
            for button in re.findall(r"«([^»]+)»", lang[key]):
                assert button in lang.values(), (key, button)


def test_every_cause_and_busy_state_has_a_text(mod: ModuleType) -> None:
    source = SCRIPT.read_text(encoding="utf-8")
    causes = {key for key, _ in mod.CAUSES} | set(re.findall(r'Cause\("(\w+)"', source)) | {"conflict", "hung"}
    assert {f"cause_{c}" for c in causes} == {k for k in mod.TEXTS["ru"] if k.startswith("cause_")}


def test_the_redaction_is_the_bots(mod: ModuleType) -> None:
    for name, pattern in vars(bot_redact).items():
        if name.endswith("_RE") and hasattr(mod, name):
            assert getattr(mod, name).pattern == pattern.pattern, name
    sample = f"token={TOKEN} Bearer {'x' * 20} https://u:p@h/sub/{'q' * 20} {'ab' * 16}"
    assert mod.redact(sample) == bot_redact.redact_text(sample)


def test_the_unit_lives_without_the_main_bot() -> None:
    unit = (ROOT / "deploy/host/systemd/vpn-bot-rescue.service").read_text(encoding="utf-8")
    lines = [line for line in unit.splitlines() if line and not line.startswith("#")]
    assert not [line for line in lines if re.search(r"(After|Requires|Wants|BindsTo|PartOf)=.*vpn-bot\.service", line)]
    for want in ("ExecStart=/usr/local/sbin/vpn-bot-rescue run", "MemoryMax=64M", "Restart=always", "StartLimitIntervalSec=0",
                 "ConditionPathExists=/etc/vpn-bot/rescue/bot.json"):
        assert want in lines
