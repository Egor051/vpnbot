"""The watch over the main server on a relay abroad (scripts/vpn-relay-watch, docs/rescue-bot.md).

In-process, under VPN_RELAY_WATCH_SELFTEST=1: every path below a temporary root, the clock the
test's, the Bot API and the main server are functions here. deploy.sh runs this suite as root on
the production host.
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import io
import json
import re
import sys
import urllib.error
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from test_vpn_relay_agent import Host, agent

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "vpn-relay-watch"
TOKEN = "123456789:" + "R" * 35
BOSS, SECOND = 100, 200
T0 = 1_800_000_000
CONFIG: dict[str, Any] = {
    "token": TOKEN, "api_base": "", "name": "he1", "mark": "0123456789abcdef", "host": "127.0.0.1", "port": 443, "ssh": [54321, 22],
    "admins": [{"id": BOSS, "lang": "ru"}, {"id": SECOND, "lang": "en"}], "failover": False,
}


def _load(name: str, script: Path, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    loader = importlib.machinery.SourceFileLoader(name, str(script))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, loader.name, module)
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    loader.exec_module(module)
    return module


@pytest.fixture
def mod(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> ModuleType:
    monkeypatch.setenv("VPN_RELAY_WATCH_SELFTEST", "1")
    monkeypatch.setenv("VPN_RELAY_WATCH_ROOT", str(tmp_path / "root"))
    monkeypatch.setenv("VPN_RELAY_WATCH_BIN", str(tmp_path / "bin"))
    (tmp_path / "bin").mkdir()
    return _load("vpn_relay_watch_under_test", SCRIPT, monkeypatch)


class World:
    """The main server as this relay sees it, and what Telegram got."""

    def __init__(self, mod: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
        self.mod, self.now = mod, T0
        self.open: set[int] = {443, 54321}
        self.net = True
        self.asked: list[int] = []
        self.sent: list[tuple[int, str, list[str]]] = []
        self.answers: dict[int, str] = {}
        monkeypatch.setattr(mod, "tcp_opens", self.tcp)
        monkeypatch.setattr(mod, "own_network", lambda: self.net)
        monkeypatch.setattr(mod, "send", self.send)
        monkeypatch.setattr(mod.deliver, "__defaults__", (self.send, mod.time.monotonic))

    def tcp(self, host: str, port: int, timeout: float = 0) -> bool:
        self.asked.append(port)
        return port in self.open

    def send(self, config: Any, admin: Any, text: str, buttons: Any = (), **_: Any) -> str:
        answer = self.answers.get(admin["id"], "")
        if not answer:
            self.sent.append((admin["id"], text, list(buttons)))
        return answer

    def minutes(self, count: int, config: dict[str, Any] | None = None) -> dict[str, Any]:
        """*count* looks, a minute apart; the state after the last."""
        for _ in range(count):
            state = self.mod.one_pass(self.mod.parse_config(config or CONFIG), self.now)
            self.now += 60
        return state  # type: ignore[no-any-return]

    def said(self, who: int = BOSS) -> list[str]:
        found = [text for to, text, _ in self.sent if to == who]
        self.sent.clear()
        return found


@pytest.fixture
def world(mod: ModuleType, monkeypatch: pytest.MonkeyPatch) -> World:
    return World(mod, monkeypatch)


# --------------------------------------------------------------------------- #
# What it writes
# --------------------------------------------------------------------------- #
def test_one_message_when_the_server_is_gone_and_one_when_it_is_back(world: World) -> None:
    world.minutes(3)
    world.open = set()
    world.minutes(5)
    assert not world.said(), "four minutes: a reboot"
    state = world.minutes(1)
    assert state["told"] == "down"
    assert {to for to, *_ in world.sent} == {BOSS, SECOND} and all(not buttons for *_, buttons in world.sent), "nobody there to answer a button"
    english, russian = world.sent[1][1], world.said()[0]
    assert "Основной сервер не отвечает</b> уже 5 мин" in russian and "relay he1" in russian and "у хостера" in russian
    assert "Пользователям делать ничего не нужно" in russian and "тказоустойчивость" not in russian
    assert "The main server has not answered</b> for 5 min" in english
    world.minutes(30)
    assert not world.said()
    world.open = {443, 54321}
    world.minutes(1)
    assert not world.said(), "one good look is not yet a return"
    world.minutes(5)
    back = world.said()
    assert len(back) == 1 and "снова отвечает" in back[0] and "36 мин" in back[0]


@pytest.mark.parametrize("between", ["the relay had no network", "the relay was off"])
def test_two_good_looks_with_a_hole_between_them_are_not_a_return(world: World, between: str) -> None:
    world.open = set()
    world.minutes(6)
    assert len(world.said()) == 1
    world.open = {443, 54321}
    world.minutes(1)
    if between == "the relay was off":
        world.now += 3600
    else:
        world.open, world.net = set(), False
        world.minutes(1)
        world.open, world.net = {443, 54321}, True
    world.minutes(1)
    assert not world.said(), "the first good look after the hole"
    world.minutes(1)
    assert len(world.said()) == 1


def test_a_planned_reboot_is_not_worth_a_word(world: World) -> None:
    for _ in range(3):
        world.minutes(2)
        world.open = set()
        world.minutes(4)
        world.open = {443, 54321}
    world.minutes(5)
    assert not world.sent


def test_the_softer_message_when_only_the_vpn_port_is_silent(world: World) -> None:
    world.open = {54321}
    state = world.minutes(6)
    assert state["told"] == "port" and world.sent[0][2] == ["status"]
    text = world.said()[0]
    assert "Сервер работает, а VPN на нём не отвечает" in text and "443" in text and "«📊 Статус»" in text
    world.open = {443, 54321}
    world.minutes(3)
    assert "VPN на основном сервере снова отвечает" in world.said()[0]


def test_an_answer_of_any_ssh_port_is_an_answer(world: World) -> None:
    world.open = {22}
    assert world.minutes(1)["seen"] == "port"


def test_ssh_is_left_alone_while_the_vpn_port_answers(world: World) -> None:
    world.minutes(3)
    assert set(world.asked) == {443}


def test_a_server_that_flaps_between_the_two_is_told_once_until_it_settles(world: World) -> None:
    """SSH now answers and now does not: five minutes without the VPN port are enough to speak."""
    for i in range(6):
        world.open = {54321} if i % 2 else set()
        world.minutes(1)
    assert len(world.said()) == 1
    world.open = set()
    world.minutes(8)
    assert "Основной сервер не отвечает" in world.said()[0], "then it is gone for good: that is another thing"


def test_the_time_the_server_is_gone_does_not_count_the_silent_vpn_port_before_it(world: World) -> None:
    world.open = {54321}
    world.minutes(10)
    assert "уже 5 мин" in world.said()[0]
    world.open = set()
    world.minutes(6)
    assert "Основной сервер не отвечает</b> уже 5 мин" in world.said()[0], "SSH answered until six minutes ago"
    world.open = {54321}
    world.minutes(6)
    assert "VPN на нём не отвечает</b> уже 21 мин" in world.said()[0], "and the port has been silent all the time"
    world.open = {443, 54321}
    world.minutes(3)
    assert "Он не отвечал 22 мин" in world.said()[0]


def test_the_server_that_is_back_was_gone_for_as_long_as_it_was(world: World) -> None:
    world.open = {54321}
    world.minutes(10)
    world.open = set()
    world.minutes(7)
    world.said()
    world.open = {443, 54321}
    world.minutes(3)
    back = world.said()[0]
    assert "Основной сервер снова отвечает" in back and "Он не отвечал 7 мин" in back


def test_a_relay_without_a_network_says_nothing_of_the_server(world: World) -> None:
    world.open, world.net = set(), False
    assert world.minutes(30)["seen"] == "net" and not world.sent
    world.net = True
    world.minutes(5)
    assert not world.sent, "the five minutes begin when the relay can see"
    world.minutes(1)
    assert len(world.said()) == 1


def test_a_relay_that_was_off_itself_begins_anew(world: World) -> None:
    world.open = set()
    world.minutes(3)
    world.now += 3600
    world.minutes(5)
    assert not world.sent


def test_one_reminder_after_a_day(world: World) -> None:
    config = world.mod.parse_config(CONFIG)
    state: dict[str, Any] = {}
    events = []
    for minute in range(3 * 24 * 60):
        state, event = world.mod.step(state, "down", T0 + minute * 60)
        if event:
            events.append((minute, event, state["lasted"]))
    assert events == [(5, "down", 300), (5 + 24 * 60, "still_down", 300 + 86400)]
    assert "24 ч 5 мин" in world.mod.message(config, "ru", "still_down", 300 + 86400)


def test_the_failover_is_named_when_it_is_on(mod: ModuleType) -> None:
    """It goes round a block; with the server itself off every way ends there (docs/failover.md)."""
    text = mod.message(mod.parse_config({**CONFIG, "failover": True}), "ru", "down", 300)
    assert "Отказоустойчивость включена" in text and "ничего не переключилось" in text


def test_the_name_of_the_relay_is_text(mod: ModuleType) -> None:
    config = mod.parse_config({**CONFIG, "name": "a<b>&"})
    assert "a&lt;b&gt;&amp;" in mod.message(config, "en", "back_down", 60)


def test_every_text_is_there_in_both_languages(mod: ModuleType) -> None:
    assert mod.TEXTS["ru"].keys() == mod.TEXTS["en"].keys()
    for key, text in mod.TEXTS["ru"].items():
        assert set(re.findall(r"{(\w+)}", text)) == set(re.findall(r"{(\w+)}", mod.TEXTS["en"][key])), key
    assert not re.search(r"[А-Яа-яЁё]", "".join(mod.TEXTS["en"].values()))


# --------------------------------------------------------------------------- #
# Telegram
# --------------------------------------------------------------------------- #
def test_what_did_not_get_out_is_tried_again_and_nobody_is_told_twice(world: World) -> None:
    world.open = set()
    world.answers = {SECOND: "net"}
    state = world.minutes(6)
    assert state["error"] == "net" and state["unsent"]["ids"] == [SECOND]
    assert len(world.said()) == 1
    world.answers = {}
    state = world.minutes(1)
    assert [to for to, *_ in world.sent] == [SECOND] and state["unsent"] is None and state["error"] == ""


def test_an_admin_who_has_not_opened_the_bot_is_not_asked_again(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    world.open = set()
    world.answers = {BOSS: "start"}
    state = world.minutes(6)
    assert state["unsent"] is None and [to for to, *_ in world.sent] == [SECOND]
    assert f"{BOSS} has not opened" in capsys.readouterr().err


def test_a_revoked_token_stops_the_round(world: World) -> None:
    world.open = set()
    world.answers = {BOSS: "token", SECOND: "token"}
    state = world.minutes(6)
    assert state["error"] == "token" and state["unsent"]["ids"] == [BOSS, SECOND]


class _Answer(io.BytesIO):
    def __enter__(self) -> _Answer:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


def test_it_only_sends_and_the_buttons_are_the_rescue_bots(mod: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    asked: list[tuple[str, Any]] = []

    def urlopen(request: Any, timeout: float) -> _Answer:
        asked.append((request.full_url, json.loads(request.data)))
        return _Answer(b'{"ok": true}')

    monkeypatch.setattr(mod.urllib.request, "urlopen", urlopen)
    config = mod.parse_config(CONFIG)
    assert mod.send(config, config["admins"][0], "text", ("status", "ok")) == ""
    url, body = asked[0]
    assert url == f"https://api.telegram.org/bot{TOKEN}/sendMessage" and body["chat_id"] == BOSS
    buttons = [row[0] for row in body["reply_markup"]["inline_keyboard"]]
    monkeypatch.setenv("VPN_BOT_RESCUE_SELFTEST", "1")
    monkeypatch.setenv("VPN_BOT_RESCUE_ROOT", str(tmp_path / "rescue"))
    rescue = _load("vpn_bot_rescue_for_watch", ROOT / "scripts" / "vpn-bot-rescue", monkeypatch)
    assert [(b["text"], b["callback_data"]) for b in buttons] == [(rescue.TEXTS["ru"]["btn_status"], "st"), (rescue.TEXTS["ru"]["btn_ok"], "ok")]
    methods = set(re.findall(r"/(\w+)\"", SCRIPT.read_text(encoding="utf-8").split('"""', 2)[2]))
    assert "sendMessage" in methods and "getUpdates" not in SCRIPT.read_text(encoding="utf-8").split('"""', 2)[2]


@pytest.mark.parametrize(("code", "said"), [(400, "start"), (403, "start"), (401, "token"), (404, "token"), (429, "net"), (502, "net")])
def test_what_telegram_refuses(mod: ModuleType, monkeypatch: pytest.MonkeyPatch, code: int, said: str) -> None:
    def urlopen(request: Any, timeout: float) -> Any:
        raise urllib.error.HTTPError(request.full_url, code, "no", {}, io.BytesIO(b"{}"))  # type: ignore[arg-type]

    monkeypatch.setattr(mod.urllib.request, "urlopen", urlopen)
    config = mod.parse_config(CONFIG)
    assert mod.send(config, config["admins"][0], "text") == said


# --------------------------------------------------------------------------- #
# The verbs
# --------------------------------------------------------------------------- #
def _call(mod: ModuleType, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], verb: str, data: Any = None) -> tuple[int, dict[str, Any]]:
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(data) if data is not None else ""))
    code = mod.main([verb])
    out = capsys.readouterr()
    assert TOKEN not in out.out + out.err
    return code, json.loads(out.out)


def test_set_greets_first_and_keeps_a_private_file(mod: ModuleType, world: World, monkeypatch: pytest.MonkeyPatch,
                                                   capsys: pytest.CaptureFixture[str]) -> None:
    kept = mod.hp(mod.CONFIG_FILE)
    for failed in ("start", "token", "net"):
        world.answers = {BOSS: failed}
        assert _call(mod, monkeypatch, capsys, "set", {**CONFIG, "greet": BOSS}) == (4, {"ok": False, "failed": failed})
        assert not kept.exists(), "nothing stays"
    world.answers = {}
    code, out = _call(mod, monkeypatch, capsys, "set", {**CONFIG, "greet": BOSS})
    assert code == 0 and out["enabled"] is True and (out["mark"], out["bot"]) == (CONFIG["mark"], "123456789")
    assert [(to, buttons) for to, _, buttons in world.sent] == [(BOSS, ["ok"])] and "he1" in world.said()[0]
    assert kept.stat().st_mode & 0o777 == 0o600 and "greet" not in json.loads(kept.read_text(encoding="utf-8"))
    # A new token from the bot by itself: no greeting.
    assert _call(mod, monkeypatch, capsys, "set", CONFIG)[0] == 0 and not world.sent
    assert _call(mod, monkeypatch, capsys, "run")[1] == {"ok": True, "seen": "ok"}
    status = _call(mod, monkeypatch, capsys, "status")[1]
    assert (status["enabled"], status["seen"], status["told"], status["error"]) == (True, "ok", "", "")
    assert mod.hp(mod.STATE_FILE).stat().st_mode & 0o777 == 0o600
    assert _call(mod, monkeypatch, capsys, "off") == (0, {"ok": True, "enabled": False})
    assert not kept.exists() and not mod.hp(mod.STATE_FILE).exists()
    assert _call(mod, monkeypatch, capsys, "status")[1] == {"enabled": False}
    assert _call(mod, monkeypatch, capsys, "off")[0] == 0, "twice is as good as once"


@pytest.mark.parametrize("change", [
    pytest.param({"token": "x"}, id="token"),
    pytest.param({"api_base": "http://api.example.net"}, id="plain-http"),
    pytest.param({"api_base": "https://api.example.net/?x="}, id="query"),
    pytest.param({"host": "main.example.net"}, id="a-name"),
    pytest.param({"host": "192.0.2.1"}, id="not-loopback-in-a-test"),
    pytest.param({"port": "443"}, id="port-as-text"),
    pytest.param({"port": 70000}, id="port-too-big"),
    pytest.param({"ssh": []}, id="no-ssh"),
    pytest.param({"admins": []}, id="nobody"),
    pytest.param({"admins": [{"id": "100"}]}, id="id-as-text"),
    pytest.param({"name": "a\nb"}, id="name"),
    pytest.param({"mark": "?"}, id="mark"),
    pytest.param({"greet": 5}, id="greet-a-stranger"),
])
def test_a_config_that_is_not_one_is_refused(mod: ModuleType, world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
                                             change: dict[str, Any]) -> None:
    code, out = _call(mod, monkeypatch, capsys, "set", {**CONFIG, **change})
    assert code == 2 and out["ok"] is False and not mod.hp(mod.CONFIG_FILE).exists() and not world.sent


def test_only_a_public_address_outside_the_tests(mod: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mod, "SELFTEST", False)
    for host in ("127.0.0.1", "10.0.0.1", "169.254.169.254"):
        with pytest.raises(mod.Refused):
            mod.parse_config({**CONFIG, "host": host})
    assert mod.parse_config({**CONFIG, "host": "8.8.8.8"})["host"] == "8.8.8.8"


def test_a_config_others_can_read_is_not_used(mod: ModuleType, world: World) -> None:
    mod.write_json(mod.CONFIG_FILE, CONFIG)
    mod.hp(mod.CONFIG_FILE).chmod(0o644)
    assert mod.status() == {"enabled": False}


def test_another_address_of_the_server_starts_a_new_count(world: World) -> None:
    world.open = set()
    world.minutes(4)
    world.minutes(5, {**CONFIG, "host": "127.0.0.2"})
    assert not world.sent


def test_its_own_network_is_asked_of_the_relays_check(mod: ModuleType, tmp_path: Path) -> None:
    stub = tmp_path / "bin" / "vpn-relay-netcheck"
    for result, works in (("ok", True), ("github", True), ("dns", False), ("egress", False)):
        stub.write_text(f'#!/bin/sh\n[ "$*" = "check --no-state" ] && echo \'{{"result": "{result}"}}\'\n', encoding="utf-8")
        stub.chmod(0o755)
        assert mod.own_network() is works, result
    stub.unlink()
    assert mod.own_network() is True, "an unknown answer does not silence it"


def test_the_units_run_it_every_minute_only_with_a_config() -> None:
    service = (ROOT / "deploy/relay/vpn-relay-watch.service").read_text(encoding="utf-8")
    timer = (ROOT / "deploy/relay/vpn-relay-watch.timer").read_text(encoding="utf-8")
    assert "ConditionPathExists=/etc/vpn-relay/watch.json" in service and "ExecStart=/usr/local/sbin/vpn-relay-watch run" in service
    assert "MemoryMax=64M" in service and "OnUnitActiveSec=60" in timer.replace("OnUnitActiveSec=1min", "OnUnitActiveSec=60")


# --------------------------------------------------------------------------- #
# The agent's two requests (scripts/vpn-relay-agent, v22)
# --------------------------------------------------------------------------- #
class AgentHost(Host):
    """The agent's sandbox with a vpn-relay-watch that keeps its stdin and answers what a test sets."""

    def __init__(self, tmp: Path) -> None:
        self.rc, self.said = 0, {"ok": True}
        self.state: dict[str, Any] = {"enabled": False}
        super().__init__(tmp)

    def stubs(self) -> None:
        super().stubs()
        for name, data in (("said", self.said), ("state", self.state)):
            (self.tmp / f"watch-{name}.json").write_text(json.dumps(data), encoding="utf-8")
        self.stub("vpn-relay-watch", f'case "$1" in\n  status) cat "{self.tmp}/watch-state.json" ;;\n'
                                     f'  set) cat > "{self.tmp}/watch-stdin"; cat "{self.tmp}/watch-said.json"; exit {self.rc} ;;\n'
                                     f'  off) echo "{{}}"; exit {self.rc} ;;\nesac\n')


@pytest.fixture
def host(tmp_path: Path) -> AgentHost:
    found = AgentHost(tmp_path)
    found.pair(paired=True)
    return found


def test_the_agent_hands_the_config_on_and_reports_no_token(host: AgentHost) -> None:
    host.state = {"enabled": True, "mark": "0123456789abcdef", "bot": "123456789", "seen": "ok", "told": "", "error": "", "since": T0, "at": T0,
                  "token": TOKEN}
    rc, payload = host.run("main-watch-set", stdin=json.dumps(CONFIG))
    assert rc == 0, payload
    assert json.loads((host.tmp / "watch-stdin").read_text(encoding="utf-8")) == CONFIG
    expected = {key: value for key, value in host.state.items() if key != "token"}
    assert payload["main_watch"] == expected and TOKEN not in json.dumps(payload)
    assert TOKEN not in "\n".join(host.calls()), "never in argv"
    rc, status = host.run("status")
    assert rc == 0 and status["main_watch"] == expected


def test_the_agent_says_why_it_was_not_set_up(host: AgentHost) -> None:
    host.rc, host.said = 4, {"ok": False, "failed": "start"}
    rc, payload = host.run("main-watch-set", stdin=json.dumps(CONFIG))
    assert rc == 4 and payload["main_watch"] == {"enabled": False, "failed": "start"}
    host.rc, host.said = 2, {"ok": False, "error": "no mark"}
    rc, payload = host.run("main-watch-set", stdin="{}")
    assert rc == 2 and "no mark" in payload["error"]


@pytest.mark.parametrize("stdin", [pytest.param("", id="nothing"), pytest.param("x" * (33 << 10), id="too-much")])
def test_the_agent_reads_a_bounded_config(host: AgentHost, stdin: str) -> None:
    rc, payload = host.run("main-watch-set", stdin=stdin)
    assert rc == 2 and "no config" in payload["error"] and not (host.tmp / "watch-stdin").exists()


def test_the_agent_switches_it_off_and_a_status_without_the_helper_is_off(host: AgentHost) -> None:
    rc, payload = host.run("main-watch-off")
    assert rc == 0 and payload["main_watch"] == {"enabled": False}
    host.rc = 4
    assert host.run("main-watch-off")[0] == 4


def test_nobody_unpaired_sets_a_watch(tmp_path: Path) -> None:
    host = AgentHost(tmp_path)
    host.pair(paired=False)
    assert host.run("main-watch-set", stdin=json.dumps(CONFIG))[0] == 3 and not (tmp_path / "watch-stdin").exists()


def test_the_requests_are_exact() -> None:
    for request in ("main-watch-set token=x", "main-watch-off now", "main-watch-set x"):
        with pytest.raises(agent.Refused):
            agent.parse_request(request)
