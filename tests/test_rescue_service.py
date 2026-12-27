"""The main bot's side of the rescue bot (services/rescue.py, services/heartbeat.py,
bot/handlers/admin_rescue.py, docs/rescue-bot.md): the helper is a recorder, no process, no network."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from aiogram.exceptions import TelegramNetworkError, TelegramUnauthorizedError
from aiogram.methods import GetMe, GetUpdates

import i18n
from bot.handlers import admin_rescue
from bot.rescue_views import rescue_keyboard, rescue_text
from i18n import t
from models.dto import ShellResult
from services.heartbeat import BEAT_SECONDS, Heartbeat
from services.rescue import META_OFFERED, META_SILENT, RescueError, RescueService, RescueStatus, parse_status
from services.superadmins import SuperadminSet
from test_admin_fallback_ui import FakeCallback

BOSS, SECOND = 100, 200
MAIN, TOKEN = "111111111:" + "M" * 35, "123456789:" + "R" * 35


class Helper:
    """vpn-bot-rescue as the bot sees it: its verbs, its files."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.stdin: list[Any] = []
        self.hidden: list[tuple[str, ...]] = []
        self.files: dict[str, Any] = {}
        self.active = False
        self.fails: set[str] = set()
        self.test = {"ok": True, "error": ""}
        self.used: set[tuple[str, str]] = set()
        self.until = 0

    async def run(self, path: Path, args: Any, *, input_text: str | None = None, sensitive_values: Any = (), **_: Any) -> ShellResult:
        verb = args[0]
        self.calls.append(tuple(args))
        self.hidden.append(tuple(sensitive_values))
        if verb in self.fails:
            return ShellResult(args=[], returncode=1, stdout="", stderr="no")
        out = ""
        if input_text is not None:
            self.files[verb] = json.loads(input_text)
        if verb == "on":
            self.active = True
        elif verb == "off":
            self.active, self.files = False, {}
        elif verb == "status":
            bot = self.files.get("configure")
            out = json.dumps({"configured": bot is not None, "username": (bot or {}).get("username", ""), "enabled": self.active, "active": self.active,
                              "started": [BOSS], "polled_ago": 3, "problem": ""})
        elif verb == "claim":
            out = json.dumps({"ok": (args[1], args[2]) not in self.used, "until": self.until})
            self.used.add((args[1], args[2]))
        elif verb == "wrong":
            out = json.dumps({"wrong": 5 if self.until else 1, "until": self.until, "new": self.until > 0})
        elif verb == "test":
            out = json.dumps(self.test)
        return ShellResult(args=[], returncode=0, stdout=out, stderr="")

    def verbs(self) -> list[str]:
        return [c[0] for c in self.calls if c[0] != "status"]


class Meta(dict[str, str]):
    async def get_meta(self, key: str) -> str | None:
        return self.get(key)

    async def set_meta(self, key: str, value: str) -> None:
        self[key] = value


class Env:
    def __init__(self, tmp_path: Path) -> None:
        self.helper, self.meta, self.audit = Helper(), Meta(), SimpleNamespace(write=AsyncMock())
        self.admins = SuperadminSet({BOSS})
        self.secrets: dict[int, str | None] = {}
        self.steps: dict[int, int] = {}
        self.languages: dict[int, str | None] = {BOSS: "ru"}
        self.probe = AsyncMock(return_value=(123456789, "rescue_bot"))
        self.offer = True
        path = tmp_path / "vpn-bot-rescue"
        path.touch()

        async def secrets_of(ids: Any) -> dict[int, str | None]:
            return {i: self.secrets.get(i) for i in ids}

        async def used_steps(ids: Any) -> dict[int, int]:
            return {i: self.steps[i] for i in ids if i in self.steps}

        async def language(user: int) -> str | None:
            return self.languages.get(user)

        async def may_offer() -> bool:
            return self.offer

        self.users = SimpleNamespace(require_superadmin=AsyncMock())
        self.service = RescueService(
            users=self.users, audit=self.audit, store=self.meta, totp=SimpleNamespace(secrets_of=secrets_of, used_steps=used_steps), admin_ids=self.admins,  # type: ignore[arg-type]
            language=language, runner=self.helper, bot_token=MAIN, api_base="", probe=self.probe, may_offer=may_offer, helper=path)  # type: ignore[arg-type]


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(tmp_path)


async def test_connecting_checks_the_token_and_keeps_it_out_of_everything(env: Env, caplog: pytest.LogCaptureFixture) -> None:
    env.secrets = {BOSS: "ABCDEFGHIJKLMNOP"}
    status = await env.service.connect(BOSS, f"  {TOKEN}\n")
    assert status.state == "ok" and env.helper.verbs() == ["configure", "access", "on"]
    assert env.helper.files["configure"] == {"token": TOKEN, "id": 123456789, "username": "rescue_bot", "api_base": ""}
    assert env.helper.files["access"] == {"admins": [{"id": BOSS, "lang": "ru", "totp": "ABCDEFGHIJKLMNOP", "step": 0}]}
    assert all(TOKEN not in part for call in env.helper.calls for part in call), "never in argv"
    assert (TOKEN,) in env.helper.hidden
    assert TOKEN not in repr(env.audit.write.await_args_list) and TOKEN not in caplog.text and not env.meta


@pytest.mark.parametrize(("typed", "answer", "key"), [
    pytest.param("hello", None, "rescue_err_token", id="no-token"),
    pytest.param(MAIN, None, "rescue_err_same", id="the-main-bot"),
    pytest.param("111111111:" + "Z" * 35, None, "rescue_err_same", id="the-main-bots-new-token"),
    pytest.param(TOKEN, TelegramUnauthorizedError(GetMe(), "Unauthorized"), "rescue_err_refused", id="revoked"),
    pytest.param(TOKEN, TelegramNetworkError(GetMe(), "timeout"), "rescue_err_net", id="no-network"),
])
async def test_a_refused_token_changes_nothing(env: Env, typed: str, answer: Exception | None, key: str) -> None:
    env.probe.side_effect = answer
    with pytest.raises(RescueError) as caught:
        await env.service.connect(BOSS, typed)
    assert caught.value.key == key and env.helper.calls == []
    assert TOKEN not in str(caught.value)


async def test_the_list_follows_every_change_and_only_a_change(env: Env) -> None:
    await env.service.connect(BOSS, TOKEN)
    env.helper.calls.clear()
    await env.service.sync()
    assert env.helper.calls == []
    env.admins.changed = env.service.poke
    env.admins.add_claimed(SECOND)
    assert env.service._changed.is_set()
    await env.service.sync()
    assert [a["id"] for a in env.helper.files["access"]["admins"]] == [BOSS, SECOND]
    env.secrets[SECOND] = "ABCDEFGHIJKLMNOP"
    env.languages[SECOND] = "en"
    await env.service.sync()
    assert env.helper.files["access"]["admins"][1] == {"id": SECOND, "lang": "en", "totp": "ABCDEFGHIJKLMNOP", "step": 0}
    assert env.helper.verbs() == ["access", "access"]


async def test_a_code_used_in_one_bot_is_used_in_both(env: Env) -> None:
    await env.service.status()
    env.helper.calls.clear()
    assert await env.service.claim_step(BOSS, 59_000_001) == (True, 0) and await env.service.wrong_code(BOSS) == (0, 0, False)
    assert env.helper.calls == [], "no rescue bot: nobody is asked"
    await env.service.connect(BOSS, TOKEN)
    env.secrets[BOSS], env.steps[BOSS] = "ABCDEFGHIJKLMNOP", 59_000_000
    await env.service.sync()
    assert env.helper.files["access"]["admins"][0]["step"] == 59_000_000
    assert await env.service.claim_step(BOSS, 59_000_001) == await env.service.claim_step(SECOND, 59_000_001) == (True, 0)
    assert await env.service.claim_step(BOSS, 59_000_001) == (False, 0)
    env.helper.until = 1_800_000_000
    assert await env.service.claim_step(BOSS, 59_000_002) == (True, 1_800_000_000)
    assert await env.service.wrong_code(BOSS) == (5, 1_800_000_000, True)
    env.helper.fails |= {"claim", "wrong"}
    assert await env.service.wrong_code(BOSS) == (0, 0, False)
    assert await env.service.claim_step(BOSS, 59_000_001) == (True, 0), "the main bot's second factor does not depend on the other one"


async def test_a_code_right_after_the_start_is_asked_about_too(env: Env) -> None:
    """Before the first look at the helper nobody knows whether there is a rescue bot: the helper does."""
    env.helper.used = {(str(BOSS), "59000001")}
    assert await env.service.claim_step(BOSS, 59_000_001) == (False, 0)


async def test_a_helper_that_does_not_answer_is_told_once_until_it_answers_again(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[str] = []
    reach = True

    async def deliver(bot: Any, ids: Any, text: str, markup: Any) -> None:
        if not reach:
            raise RuntimeError("no admin was reached")
        assert text == t("rescue_codes_silent") and set(ids) == {BOSS}
        sent.append(markup.inline_keyboard[0][0].callback_data)

    monkeypatch.setattr("services.rescue.deliver_to_admins", deliver)
    env.service.bot = SimpleNamespace()  # type: ignore[assignment]
    await env.service.connect(BOSS, TOKEN)
    await env.service.claim_step(BOSS, 59_000_001)
    await env.service.tell_silent()
    assert sent == [] and META_SILENT not in env.meta
    env.helper.fails.add("claim")
    assert await env.service.claim_step(BOSS, 59_000_002) == (True, 0), "the code is taken all the same"
    assert env.service._changed.is_set(), "told at once, not at the next pass"
    await env.service.wrong_code(BOSS)   # it answered this one: the failure is still to be told
    reach = False
    with pytest.raises(RuntimeError):
        await env.service.tell_silent()
    reach = True
    await env.service.tell_silent()
    for step in (59_000_003, 59_000_004):
        await env.service.claim_step(BOSS, step)
        await env.service.tell_silent()
    env.service._silent = None   # another process of the bot: what was told is in the database
    await env.service.claim_step(BOSS, 59_000_005)
    await env.service.tell_silent()
    assert sent == ["rsc:menu"]
    env.helper.fails.clear()
    await env.service.claim_step(BOSS, 59_000_006)
    await env.service.tell_silent()
    env.helper.fails.add("wrong")
    await env.service.wrong_code(BOSS)
    await env.service.tell_silent()
    assert sent == ["rsc:menu"] * 2, "another failure, after it worked"


async def test_a_second_factor_that_goes_on_closes_the_rollback_first(env: Env) -> None:
    """The database has it only afterwards: a process that ends in between leaves nothing open."""
    await env.service.second_factor_on(BOSS)
    assert env.helper.verbs() == [], "there is no rescue bot"
    await env.service.connect(BOSS, TOKEN)
    assert env.helper.files["access"]["admins"][0]["totp"] is None
    await env.service.second_factor_on(BOSS)
    assert env.helper.files["access"]["admins"][0]["totp"] == ""
    env.secrets[BOSS] = "ABCDEFGHIJKLMNOP"
    await env.service.sync()
    assert env.helper.files["access"]["admins"][0]["totp"] == "ABCDEFGHIJKLMNOP"
    env.secrets.clear()
    await env.service.second_factor_on(BOSS)   # …and it was not stored after all
    await env.service.sync()
    assert env.helper.files["access"]["admins"][0]["totp"] is None and env.service._silent is None
    env.helper.fails.add("access")
    await env.service.second_factor_on(BOSS)
    assert env.service._silent is True, "TOTP goes on all the same, and the superadmins are told"


async def test_the_loop_tells_it_even_when_the_helper_answers_nothing(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    told = asyncio.Event()

    async def deliver(bot: Any, ids: Any, text: str, markup: Any) -> None:
        told.set()

    monkeypatch.setattr("services.rescue.deliver_to_admins", deliver)
    env.service.bot = SimpleNamespace()  # type: ignore[assignment]
    await env.service.connect(BOSS, TOKEN)
    env.helper.fails |= {"claim", "status", "access"}
    task = asyncio.create_task(env.service.loop())
    try:
        await env.service.claim_step(BOSS, 59_000_001)
        async with asyncio.timeout(10):
            await told.wait()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_a_helper_that_is_gone_is_told_only_where_a_rescue_bot_was(env: Env) -> None:
    env.service._helper.unlink()
    assert await env.service.claim_step(BOSS, 59_000_001) == (True, 0)
    assert env.service._silent is None
    env.service._configured = True
    env.helper.fails.add("claim")
    assert await env.service.claim_step(BOSS, 59_000_001) == (True, 0)
    assert env.service._silent is True


async def test_nothing_is_written_without_a_rescue_bot(env: Env) -> None:
    await env.service.begin()
    await env.service.sync()
    assert env.helper.verbs() == []
    await env.service.connect(BOSS, TOKEN)
    env.helper.files.clear()   # «Компрометация» switched it off on the host itself
    env.secrets[BOSS] = "ABCDEFGHIJKLMNOP"
    await env.service.sync()
    assert "access" not in env.helper.files


async def test_a_restored_server_switches_it_on_again(env: Env) -> None:
    env.helper.files["configure"] = {"username": "rescue_bot"}
    await env.service.begin()
    assert env.helper.verbs() == ["access", "on"]
    env.helper.calls.clear()
    await env.service.begin()
    assert env.helper.verbs() == []


async def test_it_is_offered_once_and_not_in_the_first_setup(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[str] = []

    async def deliver(bot: Any, ids: Any, text: str, markup: Any) -> None:
        sent.append(markup.inline_keyboard[0][0].callback_data)

    monkeypatch.setattr("services.rescue.deliver_to_admins", deliver)
    env.service.bot = SimpleNamespace()  # type: ignore[assignment]
    env.offer = False
    await env.service.offer()
    assert sent == [] and META_OFFERED not in env.meta
    env.offer = True
    await env.service.offer()
    await env.service.offer()
    assert sent == ["rsc:menu"]


async def test_off_forgets_it(env: Env) -> None:
    await env.service.connect(BOSS, TOKEN)
    await env.service.off(BOSS)
    assert (await env.service.status()).state == "off"
    assert [c.kwargs["action"] for c in env.audit.write.await_args_list] == ["rescue_connected", "rescue_disconnected"]


@pytest.mark.parametrize(("status", "state"), [
    pytest.param(RescueStatus(), "off", id="off"),
    pytest.param(RescueStatus(configured=True), "stopped", id="stopped"),
    pytest.param(RescueStatus(configured=True, active=True), "starting", id="starting"),
    pytest.param(RescueStatus(configured=True, active=True, polled_ago=5), "ok", id="ok"),
    pytest.param(RescueStatus(configured=True, active=True, polled_ago=500), "silent", id="silent"),
    pytest.param(RescueStatus(configured=True, active=True, polled_ago=5, problem="token"), "token", id="token"),
    pytest.param(RescueStatus(configured=True, active=True, polled_ago=5, problem="conflict"), "conflict", id="conflict"),
    pytest.param(RescueStatus(configured=True, active=True, polled_ago=5, problem="net"), "net", id="net"),
    pytest.param(RescueStatus(configured=True, active=True, polled_ago=5, problem="api"), "api", id="server_error"),
    pytest.param(RescueStatus(configured=True, active=True, polled_ago=5, problem="flood"), "ok", id="flood-passes"),
])
def test_every_state_has_a_text_and_a_way_back(status: RescueStatus, state: str) -> None:
    assert status.state == state
    for language in ("ru", "en"):
        with i18n.use_locale(language):
            assert i18n.t(f"rescue_state_{state}", bot="x") in rescue_text(RescueStatus(**{**_fields(status), "username": "x"}), [])
    buttons = [b.callback_data for row in rescue_keyboard(status).inline_keyboard for b in row]
    assert buttons[-1] == "admin:grp:ops"
    assert ("rsc:start" in buttons) == (state in ("stopped", "silent"))


def _fields(status: RescueStatus) -> dict[str, Any]:
    return {name: getattr(status, name) for name in RescueStatus.__slots__}


def test_a_status_that_is_no_json_is_refused() -> None:
    with pytest.raises(RescueError):
        parse_status("sudo: a password is required")


# --------------------------------------------------------------------------- #
# The screen
# --------------------------------------------------------------------------- #
class State:
    def __init__(self) -> None:
        self.state: Any = None

    async def set_state(self, state: Any) -> None:
        self.state = state

    async def clear(self) -> None:
        self.state = None


def _services(env: Env) -> Any:
    user = SimpleNamespace(username="second", first_name="S", telegram_user_id=SECOND)
    users = SimpleNamespace(require_superadmin=AsyncMock(), get_user=AsyncMock(return_value=user))
    return SimpleNamespace(rescue=env.service, users=users, totp=None)


async def test_the_token_is_deleted_first_and_the_answer_leads_on(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    order: list[str] = []
    env.probe.side_effect = lambda _: order.append("probe") or (123456789, "rescue_bot")
    monkeypatch.setattr(admin_rescue, "require_superadmin", AsyncMock())
    monkeypatch.setattr(admin_rescue, "still_elevated", AsyncMock(return_value=True))
    monkeypatch.setattr(admin_rescue, "ensure_private_message", AsyncMock(return_value=True))
    env.admins.add_claimed(SECOND)
    message = SimpleNamespace(text=TOKEN, from_user=SimpleNamespace(id=BOSS), answer=AsyncMock(),
                              delete=AsyncMock(side_effect=lambda: order.append("delete")))
    state = State()
    await admin_rescue.rescue_token(message, state, _services(env))  # type: ignore[arg-type]
    assert order == ["delete", "probe"]
    text = message.answer.await_args.args[0]
    assert "@rescue_bot подключён" in text and "@second" in text and TOKEN not in text
    message.answer.reset_mock()
    message.text = "nonsense"
    await admin_rescue.rescue_token(message, state, _services(env))  # type: ignore[arg-type]
    assert "не похоже на токен" in message.answer.await_args.args[0]


@pytest.mark.parametrize("error", ["", "start", "token", "net", "api"])
async def test_the_check_says_how_it_went(env: Env, monkeypatch: pytest.MonkeyPatch, error: str) -> None:
    await env.service.connect(BOSS, TOKEN)
    env.helper.test = {"ok": not error, "error": error}
    shown: list[str] = []

    async def edit(_: Any, text: str, reply_markup: Any = None) -> None:
        shown.append(text)

    monkeypatch.setattr(admin_rescue, "_guard", AsyncMock(return_value=True))
    monkeypatch.setattr(admin_rescue, "safe_edit_message_text", edit)
    monkeypatch.setattr(admin_rescue, "safe_callback_answer", AsyncMock())
    await admin_rescue.rescue_test(FakeCallback("rsc:test"), _services(env))  # type: ignore[arg-type]
    assert i18n.t(f"rescue_test_{error or 'ok'}") in shown[0]


# --------------------------------------------------------------------------- #
# The heartbeat
# --------------------------------------------------------------------------- #
async def test_only_an_answered_poll_is_a_sign_of_life(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    now = [1000.0]
    monkeypatch.setattr("services.heartbeat.boottime", lambda: now[0])
    path = tmp_path / "heartbeat"
    beat = Heartbeat(path)
    ok = AsyncMock(return_value="answer")
    assert await beat(ok, None, GetMe()) == "answer" and not path.exists()  # type: ignore[arg-type]
    with pytest.raises(TelegramNetworkError):
        await beat(AsyncMock(side_effect=TelegramNetworkError(GetMe(), "x")), None, GetUpdates())  # type: ignore[arg-type]
    assert not path.exists()
    await beat(ok, None, GetUpdates())  # type: ignore[arg-type]
    assert path.read_text(encoding="ascii") == "1000.000\n"
    now[0] += BEAT_SECONDS - 1
    await beat(ok, None, GetUpdates())  # type: ignore[arg-type]
    assert path.read_text(encoding="ascii") == "1000.000\n", "not at every poll"
    now[0] += 1
    await beat(ok, None, GetUpdates())  # type: ignore[arg-type]
    assert path.read_text(encoding="ascii") == f"{now[0]:.3f}\n"


async def test_no_directory_for_the_heartbeat_is_no_error(tmp_path: Path) -> None:
    await Heartbeat(tmp_path / "none" / "heartbeat")(AsyncMock(return_value=[]), None, GetUpdates())  # type: ignore[arg-type]
