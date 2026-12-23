"""The wizard's screens in the Russian bot, rendered with what its helpers really answer.

tests/fixtures/wizard_answers.jsonl holds one answer of each kind — plans, results, failed
steps, findings, progress lines — collected from the wizard's own tests, with their codes.
Each is shown in Russian with its code and without one (a helper older than the bot), and no
English phrase may be left outside the collapsed details. The other screens fed by a root
helper (certificate, site, SSH port, domain, cores, uninstall, first setup) are rendered with
their usual problems.

Pure rendering: no database, no process, no network.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from bot import cert_views, rotation_views, setup_views, site_views, uninstall_texts, wizard_views
from i18n import use_locale
from services.cert import CertStatus
from services.core_update import CoreOverview, CoreState
from services.protocol_uninstall import UninstallPlan, UninstallReport
from services.service_text import DETAILS_CLOSE, DETAILS_OPEN, say, say_check, say_document, service_text
from services.site import SiteStatus
from services.wizard import parse_status
from test_first_setup_bot import _view
from test_russian_screens import english_left, shown, without_codes
from test_wizard_views import run
from utils.formatting import h

pytestmark = pytest.mark.timeout(60)

ANSWERS = Path(__file__).parent / "fixtures" / "wizard_answers.jsonl"


def answers() -> list[dict[str, Any]]:
    return [json.loads(line) for line in ANSWERS.read_text(encoding="utf-8").splitlines()]


def in_russian(answer: dict[str, Any]) -> str:
    said = service_text(answer)
    if answer["event"] != "plan":
        return h(say(said))
    # A plan's lines that start with a mark are a diff or a list of files: data.
    plan = say_document(said, limit=20_000).replace("<pre>", "").replace("</pre>", "")
    return "\n".join(line for line in plan.split("\n") if not line.lstrip().startswith(("+ ", "- ", "~ ", "− ")))


@pytest.mark.parametrize("old", [False, True], ids=["codes", "without_codes"])
def test_no_answer_of_the_wizard_is_shown_in_english(old: bool) -> None:
    left = {}
    with use_locale("ru"):
        for answer in answers():
            if words := english_left(in_russian(without_codes(answer) if old else answer)):
                left[answer["text"][:200]] = words
    assert not left


# The findings' keys as the sources write them: items.add("red", "disk", …), item(ctx, level, "tls", …).
_KEY = re.compile(r"""\b(?:items|self)\.(?:add|say)\(\s*[^,()]+,\s*f?"([a-z][a-z0-9_:]*)"""
                  r"""|\b_?(?:item|note|gate|Gate)\((?:ctx,\s*)?[^,()]+,\s*f?"([a-z][a-z0-9_:]*)""")


def test_every_finding_has_a_russian_title() -> None:
    root = Path(__file__).resolve().parents[1]
    keys = set()
    for path in (*(root / "scripts/wizard").iterdir(), *(root / "services").glob("*.py")):
        if path.is_file() and (path.suffix == ".py" or path.name.startswith("vpn-bot-wizard")):
            keys |= {a or b for a, b in _KEY.findall(path.read_text(encoding="utf-8"))}
    assert {"disk", "listeners", "handshake", "outside"} <= keys
    with use_locale("ru"):
        missing = [key for key in sorted(keys) if say_check(key.rstrip(":")) == key.rstrip(":")]
        assert say_check("core:xray") == "программы Xray и Hysteria2: Xray"
        assert say_check("listen:127.0.0.1:8443") == "порт: 127.0.0.1:8443"
    # Terms that are the same in Russian.
    assert set(missing) - {"green", "yellow", "red"} == {"netplan", "nginx", "relay"}


def test_the_english_bot_shows_the_answers_as_they_are() -> None:
    """…and names the bot's buttons, which the helpers know in Russian, as they are there."""
    russian = re.compile(r"[А-Яа-яЁё]")
    with use_locale("en"):
        said = [(answer["text"], say(service_text(answer))) for answer in answers()]
        assert say("press «⬆️ Обновить агент»; «🧙 Мастер настройки → ⬆️ Xray / Hysteria2»; «нет такой»") == (
            "press «⬆️ Update the agent»; «🧙 Setup wizard → ⬆️ Xray / Hysteria2»; «нет такой»")
    assert all(text == shown for text, shown in said if not russian.search(text))
    assert not [shown for _, shown in said if russian.search(shown)]


DEPLOY_OK = ("===== DEPLOY OK =====\n  deployed         : a1b2c3d -> b2c3d4e\n  schema_version   : 41 -> 42 (target 42)\n"
             "=====================\n⚠ deployed b2c3d4e, the plan was for d4e5f6a (origin/main moved during the deploy)")


def report(mode: str, state: str, *events: dict[str, Any]) -> str:
    snap = parse_status("\n".join(json.dumps(event) for event in events))
    return wizard_views.final_text(run(mode=mode, state=state, active=False), snap)


def uninstall_plan() -> str:
    return uninstall_texts.uninstall_plan_text(UninstallPlan.from_json({
        "protocol": "hysteria2", "sha256": "0" * 64, "state": "installed",
        "blocking": ["the module is still enabled in the bot — switch it off first"],
        "warnings": [], "files": [{"path": "/etc/hysteria", "action": "keep", "reason": "shared with another service"}],
    }, bot_warnings=[]))


def core(error: str) -> str:
    return rotation_views.core_component_text(CoreOverview(
        CoreState(component="xray", installed=True, version="v26.1.0", pinned="v26.1.0"), None, None, error=error))


SCREENS: dict[str, Callable[[], str]] = {
    "deploy_ok": lambda: report("update", "succeeded", {"event": "result", "text": DEPLOY_OK, "verdict": "ok"}),
    "selfcheck": lambda: report(
        "selfcheck", "succeeded",
        {"event": "item", "level": "red", "key": "listeners",
         "text": "not in the firewall set and not declared closed: 8080/tcp (0.0.0.0)"},
        {"event": "item", "level": "yellow", "key": "disk:boot", "text": "a check of tomorrow has failed somehow"}),
    "cert_problems": lambda: cert_views.screen_text(CertStatus({
        "domain": "example.net", "acme": {"installed": True, "version": "3.1.0", "cron": True},
        "domains": [{"name": "example.net", "keylength": "2048", "not_after": "2027-01-23T00:00:00Z", "san": ["example.net"],
                     "reloadcmd": "systemctl restart hysteria-server"}],
        "consumers": [{"name": "nginx", "installed": False, "why": "nginx.service is not installed"}],
        "problems": [{"level": "yellow", "text": (
            "acme.sh renews with another Cloudflare token (abc123, the bot's is def456) — «Проверить продление» switches it to the bot's")}],
    }), [], token_fp="abc123"),
    "site_error": lambda: site_views.screen_text(SiteStatus({"ok": False, "problems": ["no nginx vhost listens on 127.0.0.1:8443"]})),
    "core_offline": lambda: core("GitHub unreachable (Temporary failure in name resolution)"),
    "uninstall_plan": uninstall_plan,
    "uninstall_failed": lambda: uninstall_texts.uninstall_report_text(UninstallReport(
        "hysteria2", ok=False, errors=("E: Could not get lock /var/lib/dpkg/lock-frontend",), rolled_back=True)),
    "setup_failed": lambda: setup_views.setup_text(_view(
        step="cert", waiting="retry", note="the run #7 ended as failed: nginx: reload failed",
        states={"domain": "ok", "token": "ok", "dns": "ok", "cert": "fail"},
        notes={"token": "stored", "dns": "vpn.example.com → 203.0.113.7 (created; before: none)"})),
    "setup_waiting": lambda: setup_views.setup_text(_view(
        step="install", waiting="run", note="waiting for the run #3 (protocol)", states={"cert": "ok", "totp": "skip"},
        notes={"cert": "a certificate for vpn.example.com is issued", "totp": "skipped"})),
}


@pytest.mark.parametrize("name", SCREENS)
def test_a_russian_screen_has_no_english(name: str) -> None:
    with use_locale("ru"):
        text = SCREENS[name]()
    assert not english_left(text), shown(text)[0]


def test_a_deploy_report_is_one_line_and_the_block_is_in_the_details() -> None:
    with use_locale("ru"):
        visible, details = shown(SCREENS["deploy_ok"]())
    assert "b2c3d4e" in visible and "d4e5f6a" in visible and "DEPLOY OK" not in visible
    assert "===== DEPLOY OK =====" in details


def test_a_block_keeps_its_details_outside_the_pre() -> None:
    with use_locale("ru"):
        text = SCREENS["selfcheck"]() + report("core", "failed", {"event": "result", "text": "refused <by> the server of tomorrow"})
    for pre in text.split("<pre>")[1:]:
        assert DETAILS_OPEN not in pre.partition("</pre>")[0] and DETAILS_CLOSE not in pre.partition("</pre>")[0]
    assert "refused &lt;by&gt; the server of tomorrow" in text
