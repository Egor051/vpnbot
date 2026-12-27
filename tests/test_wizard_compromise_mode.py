"""«🚨 Компрометация» — scripts/wizard/vpn-bot-wizard-compromise (docs/compromise.md) on a fake host
(tests/reality_fakes.py); a thread plays the bot (FakeBot) for the secrets that live in its database.

* REALITY without a grace: a new key AND a new shortId, the old one gone at once — checked inside
  apply, so a later failure keeps a REALITY that works instead of the leaked one.
* The TOTP key file: the new key first next to the old one while the bot re-encrypts, then the new
  one alone; a bot that did not re-encrypt leaves both (every secret still decrypts).
* A leftover claim file is removed.
* The bot's own rotations are asked once (``apply``) and never undone by a rollback.
"""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
from typing import Any

import pytest
from reality_fakes import PRIV, PUB, SID, CoreHost, outcome, run_phase
from test_wizard_ipchange_mode import FakeBot

pytestmark = pytest.mark.timeout(120)

OLD_KEY = base64.urlsafe_b64encode(b"k" * 32).decode()
BOT_PLAN = {"ok": True, "users": 4, "lines": ["Hysteria2: 3 key(s) of 2 user(s) get a new password"],
            "breaks": ["Hysteria2 links imported by hand stop working"], "warnings": [], "blocking": []}
ANSWERS: dict[str, dict[str, Any]] = {
    "plan": BOT_PLAN,
    "totp": {"ok": True, "count": 1},
    "apply": {"ok": True, "text": "hy2: 3 key(s)"},
    "verify": {"ok": True, "text": "every TOTP secret decrypts; 3 hy2 key(s) rotated"},
}
ALL = ("hy2=1", "socks5=1", "subs=1", "reality=1", "totp=1")


class CompromiseHost(CoreHost):
    def __init__(self, tmp: Path) -> None:
        super().__init__(tmp)
        self.write("/etc/vpn-bot/totp.key", OLD_KEY + "\n", 0o600)
        self.write("/etc/vpn-bot/claim.json", '{"version": 1}', 0o600)

    def keys(self) -> list[str]:
        return [ln for ln in self.file("/etc/vpn-bot/totp.key").read_text().splitlines() if ln]


@pytest.fixture
def host(tmp_path: Path) -> CompromiseHost:
    return CompromiseHost(tmp_path)


def _run(host: CompromiseHost, run_id: int, *params: str, answers: dict[str, Any] | None = None,
         launcher: bool = False) -> tuple[list[dict[str, Any]], FakeBot]:
    with FakeBot(host, run_id, answers or ANSWERS) as bot:
        events = run_phase(host, run_id, "compromise", "plan", *params, launcher=launcher)
        assert outcome(events) == "planned", events
        events = run_phase(host, run_id, "compromise", "execute", *params, launcher=launcher)
    return events, bot


def test_the_plan_says_who_is_affected_and_what_breaks(host: CompromiseHost) -> None:
    with FakeBot(host, 80, ANSWERS) as bot:
        events = run_phase(host, 80, "compromise", "plan", *ALL)
    text = next(e for e in events if e["event"] == "plan")["text"]
    assert "affects 4 user(s)" in text and "REALITY (no grace" in text and "/etc/vpn-bot/totp.key" in text
    assert "claim: /etc/vpn-bot/claim.json removed" in text
    assert "disable and enable TOTP again" in text, "the plan says what re-encryption does not cover"
    asked = bot.asked[0]
    assert asked["what"] == "plan" and asked["hy2"] == 1 and asked["reality"] == 1 and asked["new_sid"] and asked["old_sid"] == SID


def test_everything_ticked_rotates_everything(host: CompromiseHost) -> None:
    events, bot = _run(host, 81, *ALL)
    assert outcome(events) == "succeeded", events
    reality = host.reality()
    assert reality["privateKey"] != PRIV and len(reality["shortIds"]) == 1 and reality["shortIds"][0] != SID
    assert f"XRAY_REALITY_PUBLIC_KEY={PUB}" not in host.env_text()
    keys = host.keys()
    assert len(keys) == 1 and keys[0] != OLD_KEY and len(base64.urlsafe_b64decode(keys[0])) == 32
    assert oct(host.file("/etc/vpn-bot/totp.key").stat().st_mode & 0o777) == "0o600"
    assert not host.file("/etc/vpn-bot/claim.json").exists()
    assert [a["what"] for a in bot.asked] == ["plan", "totp", "apply", "verify"]
    assert bot.asked[2]["new_sid"] == reality["shortIds"][0], "the bot moves the keys' shortId to the new one"
    log = host.file("/var/log/vpn-bot-wizard/81.log").read_text()
    assert "the old one(s) still there" in log and OLD_KEY not in log and keys[0] not in log
    assert "systemctl try-restart vpn-bot-subscription.service" in host.calls.read_text()


def test_only_bot_secrets_touch_nothing_on_the_host(host: CompromiseHost) -> None:
    events, bot = _run(host, 82, "hy2=1", "subs=1", launcher=True)  # the launcher's real runner
    assert outcome(events) == "succeeded", events
    assert host.reality()["privateKey"] == PRIV and host.keys() == [OLD_KEY]
    assert host.file("/etc/vpn-bot/claim.json").exists()
    assert [a["what"] for a in bot.asked] == ["plan", "apply", "verify"]
    assert "systemctl restart xray" not in host.calls.read_text()


def test_a_bot_failure_after_reality_keeps_the_new_reality(host: CompromiseHost) -> None:
    answers = {**ANSWERS, "apply": {"ok": False, "text": "socks5: the helper refused"}}
    events, _bot = _run(host, 83, "socks5=1", "reality=1", answers=answers)
    assert outcome(events) == "rolled_back", events
    assert host.reality()["privateKey"] != PRIV, "REALITY passed its check: the leaked key does not come back"
    result = [e for e in events if e["event"] == "result"][-1]["text"]
    assert "kept: REALITY" in result and "the bot's rotations are kept" in result
    assert "systemctl try-restart vpn-bot-subscription.service" in host.calls.read_text(), "the readers see the new .env"


def test_reality_that_fails_its_check_goes_back(host: CompromiseHost) -> None:
    host.set("core-broken", "1")
    events, bot = _run(host, 84, "reality=1", "hy2=1")
    assert outcome(events) == "rolled_back", events
    assert host.reality()["privateKey"] == PRIV and host.reality()["shortIds"] == [SID]
    assert f"XRAY_REALITY_PUBLIC_KEY={PUB}\n" in host.env_text()
    assert "apply" not in [a["what"] for a in bot.asked], "the bot's part never ran"


def test_a_bot_that_does_not_re_encrypt_leaves_both_keys(host: CompromiseHost) -> None:
    answers = {**ANSWERS, "totp": {"ok": False, "text": "decrypt failed"}}
    events, _bot = _run(host, 85, "totp=1", answers=answers)
    assert outcome(events) == "rolled_back", events
    keys = host.keys()
    assert len(keys) == 2 and keys[1] == OLD_KEY, "the new key first, the old one still there: every secret decrypts"
    assert "with both keys" in [e for e in events if e["event"] == "result"][-1]["text"]


def test_no_totp_key_file_is_nothing_to_re_encrypt(host: CompromiseHost) -> None:
    os.unlink(host.file("/etc/vpn-bot/totp.key"))
    events, bot = _run(host, 86, "totp=1")
    assert outcome(events) == "succeeded", events
    assert "totp" not in [a["what"] for a in bot.asked]
    assert not host.file("/etc/vpn-bot/claim.json").exists()


def test_nothing_ticked_is_refused(host: CompromiseHost) -> None:
    events = run_phase(host, 87, "compromise", "plan")
    assert outcome(events) == "failed"
    assert "nothing ticked" in next(e for e in events if e["event"] == "plan")["text"]


def test_the_rescue_bot_is_switched_off_and_its_token_deleted(host: CompromiseHost) -> None:
    events, _bot = _run(host, 95, "rescue=1")
    assert outcome(events) == "succeeded", events
    assert "vpn-bot-rescue" not in host.calls.read_text()
    host.write("/etc/vpn-bot/rescue/bot.json", "{}", 0o600)
    token = host.file("/etc/vpn-bot/rescue/bot.json")
    host.stub("vpn-bot-rescue", f'rm -f "{token}"\n')
    with FakeBot(host, 96, ANSWERS):
        events = run_phase(host, 96, "compromise", "plan", "rescue=1")
        assert "@BotFather" in next(e for e in events if e["event"] == "plan")["text"]
        events = run_phase(host, 96, "compromise", "execute", "rescue=1")
    assert outcome(events) == "succeeded", events
    assert not token.exists() and "vpn-bot-rescue off" in host.calls.read_text()
    assert host.keys() == [OLD_KEY] and host.reality()["privateKey"] == PRIV


def test_a_rescue_token_that_stays_fails_the_run(host: CompromiseHost) -> None:
    host.write("/etc/vpn-bot/rescue/bot.json", "{}", 0o600)
    host.stub("vpn-bot-rescue", "echo no permission\nexit 1\n")
    events, _bot = _run(host, 97, "rescue=1")
    assert outcome(events) != "succeeded"
    assert "no permission" in json.dumps(events)
