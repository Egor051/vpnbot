"""What the user reads: the screens and notices of the Russian bot, rendered with the answers
the root helpers and the relay agent give — errors first.

* No English word outside the technical terms (i18n/keep_english.txt), ``<code>`` / ``<pre>``
  and the collapsed «Технические подробности».
* An answer without a code (a relay whose agent is older than the bot) reads the same.
* What the bot cannot translate is still there: in the details, whole.
* The English bot shows the same screens without a Russian word.

Pure rendering: no database, no process, no network.
"""

from __future__ import annotations

import html
import re
from collections.abc import Callable, Iterator, Mapping
from dataclasses import replace
from typing import Any

import pytest

from bot import packages_views, relay_roles, relays
from bot.details import place_details
from bot.handlers.common import service_error_text
from bot.handlers.relay_hardening import filter_screen
from bot.handlers.ssh_port import relay_ssh_line
from i18n import en, service_en, service_ru, use_locale
from models.dto import Relay, RelayAgent
from scripts.service_phrases import english_words, keep_english
from services.packages import RelayRunReport, main_packages
from services.relay_failover import failover_state
from services.relay_net import net_status_of, render_alert
from services.relays import CheckResult, PairingCheckFailed, RelayFailoverRefused, RelayPackagesRefused, unit_gone_update
from services.service_text import DETAILS_CLOSE, DETAILS_OPEN, say, say_sentence, service_text
from utils.formatting import h

pytestmark = pytest.mark.timeout(30)

KEEP = keep_english()
_DETAILS = re.compile(r"<blockquote expandable>(.*?)</blockquote>", re.DOTALL)
# The data of a rendered screen: hosts and domains, times, hashes and keys, paths, units and
# interfaces of the project, a route as `ip` prints it, a copy's name.
_DATA = re.compile(
    r"https?://\S+|\bdocs/[\w.-]+|(?<![\w<])/[\w./@*+-]+|'[^'\n]*'|\b\d{4}-?\d\d-?\d\dT[\d:]+Z?(?:-\w+)?|\bvia \S+ dev \w+"
    r"|\b(?=[a-z]*\d)[0-9a-f]{6,64}\b|\b[\w-]{43}(?!\w)|\b[\w-]+(?:\.[\w-]+)+\b|\bbackup-[\w-]+"
    r"|\b(?:he\d|HE\d|eth0|awg0|vless-in|vpn-[a-z-]+)\b")
# A command to run on the server, up to the next Russian word or the end of the sentence.
_COMMAND = re.compile(r"\b(?:sudo|journalctl|systemctl|dkms|dpkg|apt|apt-get)\b[\w .:=/@+-]*?(?=\s*[А-Яа-яЁё(,;«]|\. |$)", re.ASCII | re.MULTILINE)
_CYRILLIC_WORD = re.compile(r"[А-Яа-яЁё]{2,}")


def shown(text: str) -> tuple[str, str]:
    """What a message shows at once, and its collapsed details."""
    placed = place_details(text)
    return _DETAILS.sub("", placed), html.unescape("\n".join(_DETAILS.findall(placed)))


def english_left(text: str) -> list[str]:
    visible, _ = shown(text)
    visible = _DATA.sub(" ", _COMMAND.sub(" ", visible))
    return english_words(visible, KEEP)


def without_codes(answer: Any) -> Any:
    """The answer of a helper from before the codes: the same texts, no msg/args."""
    if isinstance(answer, Mapping):
        return {k: without_codes(v) for k, v in answer.items() if not re.fullmatch(r"(\w+_)?(msgs?|args)", k)}
    return [without_codes(v) for v in answer] if isinstance(answer, list) else answer


# ── the answers ──
NET = {"result": "dns", "name": "github.com", "dns": {"ok": False, "error": "Temporary failure in name resolution"},
       "tcp": [], "unreachable": [], "since": 1797670000, "fails": 3}
KEYLESS = ("ssh port: NOT moving 22 -> 54321 — root's authorized_keys has no personal key (only command= lines: the "
           "agent's, the jump key); phase 1 would start (22 and 54321), but with key-only login and no key of yours a "
           "lost port is a lost relay. Add your own key first; nothing moves until then")
PENDING = ("PENDING CONFIRM (reverts at 2026-12-20 10:05:00 UTC) — main probe did not confirm it: tcp 443 timed out; "
           "confirm from a NEW ssh session: the bot does it by itself (vpn-relay-agent input-confirm — through the hub in "
           "the fallback mode; «🛡 Подтвердить входной фильтр» on the relay's card), or run `vpn-relay-apply input-confirm` in one")


def status(**more: Any) -> dict[str, Any]:
    return {
        "agent": "17", "live_target": "203.0.113.5", "checkout": {"describe": "v3.6.0"}, "check": {"rc": 0},
        "units": {"vpn-relay.service": "active", "vpn-relay-check.timer": "failed", "xray.service": "not-found"},
        "update": {"state": "noop", "message": "already at or past v3.6.0", "msg": "already_past", "args": {"latest": "v3.6.0"}},
        "input_status": "OK (tcp 443,54321; confirmed 2026-12-19T10:00:00Z by main-probe)",
        "personal_keys": 1, "net": NET, **more,
    }


def relay(**more: Any) -> Relay:
    agent = RelayAgent(
        ssh_host="198.51.100.7", ssh_port=22, host_key="ssh-ed25519 AAAA", target_host="vpn.example.com",
        tcp_ports=(443,), udp_ports=(443,), agent_version="17", paired_at="2026-12-18T10:00:00", last_status=status(**more),
        last_status_at="2026-12-19T10:00:00",
    )
    return Relay(id=7, name="he3", label="HE3", host="he3.example.com", source_ips=(), enabled=True, in_subscriptions=True,
                 note=None, created_at="2026-12-01T00:00:00", updated_at="2026-12-01T00:00:00", created_by=None,
                 updated_by=None, agent=agent, basic_visible=True)


def card(**more: Any) -> str:
    return relays.relay_card_text(relay(**more), active_keys=3, probe=None)


def update_line(message: str, state: str = "failed") -> str:
    return card(update={"state": state, "message": message})


def report(kind: str, **over: Any) -> str:
    return packages_views.report_text(RelayRunReport(**{"kind": kind, "relay_id": 7, "relay": "he3", "scope": "all",
                                                        "chat_id": 1, "message_id": 2, **over}))


def packages_check(**over: Any) -> dict[str, Any]:
    return {"v": 1, "checked_at": 1765000000, "ok": True, "error": "", "refreshed": True, "sources_broken": [],
            "packages": [], "counts": {}, "kept_back": [], "held": [], "preflight": [], "reboot": {"required": False}, **over}


def packages_host(**over: Any) -> str:
    host = main_packages(packages_check(**over))
    assert host is not None
    return packages_views.host_text(host, "main") + packages_views.host_line(host)


def failover(**over: Any) -> str:
    state = failover_state({"enabled": True, "state": {
        "current": "main", "status": "switch_failed", "at": 1797670000, "conntrack": False,
        "upstreams": {"main": {"ok": False, "stage": "cut"}, "he2": {"ok": True}}, **over}})
    return "\n".join(relay_roles.internal_lines(relay(), state, enabled=True))


# id → the screen, with an answer that carries no code: what an older helper sends.
SCREENS: dict[str, Callable[[], str]] = {
    "card_noop": card,
    "card_update_failed": lambda: update_line("the update unit ended without a result — see journalctl -u vpn-relay-update on the relay"),
    "card_update_git": lambda: update_line("git fetch failed: fatal: unable to access 'https://github.com/': Could not resolve host: github.com"),
    "card_update_unknown": lambda: update_line("a brand new trouble nobody has translated yet"),
    "card_filter_pending": lambda: card(input_status=PENDING),
    "card_filter_off": lambda: card(input_status="off (RELAY_INPUT_FILTER=off)"),
    "card_filter_absent": lambda: card(input_status="ABSENT (table inet vpnrelay_input not loaded)"),
    "filter_screen": lambda: filter_screen([relay(input_status=PENDING)])[0],
    "ssh_line": lambda: relay_ssh_line(relay(ssh_migration={"ssh_port": "22", "state": "steady"})),
    "ssh_keyless": lambda: h(say_sentence(KEYLESS)),
    "ssh_steady": lambda: h(say_sentence("ssh port: 54321 (SSH_PORT, default); migrated from 22 at 2026-12-19T10:00:00Z")),
    "net_alert": lambda: render_alert(relay(), net_status_of({"net": NET}), 1797670000),  # type: ignore[arg-type]
    "failover": lambda: failover(error="vpn-relay-apply exited 21: nft: Operation not permitted"),
    "unit_gone": lambda: h(say_sentence(service_text(unit_gone_update({"state": "running"}), "message"))),
    "pair_check": lambda: h(service_error_text(PairingCheckFailed(CheckResult(tcp=False, udp=True)))),
    "failover_refused": lambda: h(service_error_text(RelayFailoverRefused(relay="he3", stage="tls", error="handshake failure"))),
    "packages_refused_error": lambda: h(service_error_text(RelayPackagesRefused(
        "the dpkg lock is held (apt-get 4242)", refused="dpkg_lock", relay="he3"))),
    "packages_progress": lambda: report("progress", run={"state": "running", "step": "upgrade", "done": 25, "planned": 25}),
    "packages_unit": lambda: report("done", run={
        "state": "failed", "reason": "unit",
        "message": "the upgrade's unit ended without a verdict — journalctl -u vpn-pkg-update on the relay"}),
    "packages_apt": lambda: report("done", run={
        "state": "failed", "reason": "apt_failed", "system_state": "degraded",
        "message": "E: Could not get lock /var/lib/dpkg/lock-frontend. It is held by process 4242 (apt-get)"}),
    "packages_refused": lambda: report("refused", reason="disk", error="E: You don't have enough free space in /var/cache/apt/archives/."),
    "packages_lost": lambda: report("lost", outcome="timeout", remaining=2),
    "packages_check_error": lambda: packages_host(ok=False, error="apt-get update failed: Temporary failure resolving 'archive.ubuntu.com'"),
    "packages_dkms": lambda: packages_host(kernel={"reboot_blocked": True, "why": (
        "amneziawg is not installed by dkms for 6.8.0-1 (added) — after a reboot into it awg0 and WARP would not come back; "
        "`dkms autoinstall -k 6.8.0-1` first")}),
}


@pytest.fixture(params=SCREENS, ids=str)
def screen(request: pytest.FixtureRequest) -> Callable[[], str]:
    return SCREENS[request.param]


def test_a_russian_screen_has_no_english(screen: Callable[[], str]) -> None:
    with use_locale("ru"):
        text = screen()
    assert not english_left(text), shown(text)[0]


def test_an_english_screen_has_no_russian(screen: Callable[[], str]) -> None:
    with use_locale("en"):
        text = screen()
    assert not _CYRILLIC_WORD.findall(shown(text)[0])


def test_the_english_catalogue_has_no_russian() -> None:
    """A button a helper names in Russian is named in English when it is said."""
    with use_locale("en"):
        left = {key: say(text) for key, text in service_en.PHRASES.items() if _CYRILLIC_WORD.search(say(text))}
    left |= {key: text for key, text in {**en.STRINGS, **service_en.CODES}.items() if _CYRILLIC_WORD.search(text)}
    # The language's own name, a line install.sh prints in Russian, the screens of the fallback mode.
    allowed = ("lang_name_ru", "relay_host_key_check", "fb_", "btn_fb_")
    assert not [key for key in left if not key.startswith(allowed)]


def test_what_is_not_translated_stays_in_the_details() -> None:
    with use_locale("ru"):
        visible, details = shown(update_line("a brand new trouble nobody has translated yet"))
        apt = shown(SCREENS["packages_apt"]())[1]
    assert "brand new trouble" not in visible and "a brand new trouble nobody has translated yet" in details
    assert "It is held by process 4242 (apt-get)" in apt


@pytest.mark.parametrize("answer", [
    pytest.param({"state": "noop", "message": "already at or past v3.6.0", "msg": "already_past", "args": {"latest": "v3.6.0"}}, id="noop"),
    pytest.param(unit_gone_update({"state": "running"}), id="unit_gone"),
])
def test_an_old_agent_says_the_same(answer: dict[str, Any]) -> None:
    old = without_codes(answer)
    assert "msg" not in old and old["message"] == answer["message"]
    with use_locale("ru"):
        assert update_line_of(answer) == update_line_of(old)


def update_line_of(update: Mapping[str, Any]) -> str:
    return card(update=dict(update))


def test_the_examples_of_the_task() -> None:
    with use_locale("ru"):
        assert "Уже стоит последняя версия (v3.6.0)" in h(say_sentence("already at or past v3.6.0"))
        progress = SCREENS["packages_progress"]()
        unit = SCREENS["packages_unit"]()
    assert "upgrade" not in progress and "25" in progress
    assert "unit" not in shown(unit)[0]


def test_no_phrase_of_the_catalogue_has_an_english_word() -> None:
    texts = {**service_ru.PHRASES, **service_ru.CODES}
    left = {key: words for key, text in texts.items() if (words := english_left(re.sub(r"\{\w+\}", " 1 ", text).replace("app/v", "")))}
    assert not left, "translate the word, or add the term to i18n/keep_english.txt"


def test_the_check_sees_an_english_phrase() -> None:
    assert english_left("Обновление: already at or past v3.6.0") == ["already", "at", "or", "past"]
    assert not english_left("Обновление Xray через <code>apt upgrade</code>, файл xray.service")


def _all_texts() -> Iterator[str]:
    yield from (screen() for screen in SCREENS.values())


def test_no_mark_of_the_details_is_left() -> None:
    with use_locale("ru"):
        for text in _all_texts():
            assert not re.search(f"[{DETAILS_OPEN}{DETAILS_CLOSE}]", place_details(text))


def test_a_relay_without_a_status_renders() -> None:
    bare = relay()
    assert bare.agent is not None
    with use_locale("ru"):
        assert not english_left(relays.relay_card_text(replace(bare, agent=replace(bare.agent, last_status={})),
                                                       active_keys=None, probe=None))
