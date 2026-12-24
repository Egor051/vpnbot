"""«Если упадёт main / he2 / he3 / ru1, то …» (services/failover_outlook.py): worked out from the
configuration, with ⚠️ wherever there is no other way."""

from __future__ import annotations

import dataclasses
from typing import Any

from conftest import make_relay

from bot.resilience import MAX_SHOWN, outlook_lines
from i18n import use_locale
from models.dto import Relay, RelayAgent
from models.failover_settings import FailoverSettings, FailoverView
from services.failover_outlook import Facts, Outlook, outlooks

MAIN = "198.51.100.1"
NOW = "2026-12-23T00:00:00+00:00"
ADDRESS = {"ru1": "203.0.113.11", "ru2": "203.0.113.12", "he2": "203.0.113.22", "he3": "203.0.113.23"}
ID = {"ru1": 1, "ru2": 4, "he2": 2, "he3": 3}


def _relay(name: str, *, live: str = MAIN, current: str = "main", chooses: bool = True, host: str = "", agent: str = "18",
           main_ok: bool = False) -> Relay:
    """A relay that forwards to *live*; one in Russia chooses by itself (*chooses*) and is on *current*."""
    status: dict[str, Any] = {"live_target": live}
    if name.startswith("ru") and chooses:
        status["failover"] = {"enabled": True, "state": {"current": current, "status": "ok", "upstreams": {
            "main": {"ok": main_ok or current == "main"}, "he2": {"ok": True}, "he3": {"ok": True}}}}
    return dataclasses.replace(
        make_relay(relay_id=ID[name], name=name), host=host or f"{name}.example.net", enabled=True,
        location="internal" if name.startswith("ru") else "external",
        agent=RelayAgent(ADDRESS[name], 22, "ssh-ed25519 AAAA", "origin.example.net", (443,), (443,), agent, NOW, last_status=status),
    )


def _facts(*relays: Relay, on: bool = True, dns: bool = True, acting: int | None = None, dead: tuple[str, ...] = (), **more: Any) -> Facts:
    view = FailoverView(settings=FailoverSettings(enabled=on, dns=dns), mode_on=acting is not None, acting=acting)
    values: dict[str, Any] = dict(names=3, dns_ready=True, alive={r.id: r.name not in dead for r in relays if r.external})
    return Facts(relays=relays, view=view, main_ipv4=MAIN, **(values | more))


def _said(facts: Facts) -> dict[str, list[str]]:
    """server → its lines, ⚠️ with a «!»."""
    return {o.relay.name if o.relay is not None else "main": [("!" if line.warn else "") + line.key.removeprefix("ft_if_") for line in o.lines]
            for o in outlooks(facts)}


def _line(facts: Facts, server: str, key: str) -> dict[str, object]:
    found: Outlook = next(o for o in outlooks(facts) if (o.relay.name if o.relay is not None else "main") == server)
    return next(line.params for line in found.lines if line.key == f"ft_if_{key}")


def test_everything_on_and_alive() -> None:
    """Production as it should be: ru1 in Russia, he2 and he3 abroad."""
    facts = _facts(_relay("ru1"), _relay("he2"), _relay("he3"))
    assert _said(facts) == {
        "main": ["main_names_move", "main_relay_moves", "!main_off"],
        "he2": ["keys", "spare_left"], "he3": ["keys", "spare_left"],
        "ru1": ["!ru_alone"],
    }
    assert _line(facts, "main", "main_names_move") == {"spare": "he2", "minutes": 10}
    assert _line(facts, "main", "main_relay_moves") == {"name": "ru1", "spare": "he2", "minutes": 2}
    assert _line(facts, "he2", "spare_left") == {"spare": "he3"}


def test_a_dead_spare_is_never_promised() -> None:
    facts = _facts(_relay("ru1"), _relay("he2"), _relay("he3"), dead=("he2",))
    assert _line(facts, "main", "main_names_move")["spare"] == "he3" and _line(facts, "main", "main_relay_moves")["spare"] == "he3"
    assert "!no_spare_left" in _said(facts)["he3"]
    assert _said(_facts(_relay("ru1"), _relay("he2"), dead=("he2",)))["main"] == ["!main_no_spare", "!main_relay_stays", "!main_off"]


def test_without_a_spare_server() -> None:
    assert _said(_facts(_relay("ru1"))) == {"main": ["!main_no_spare", "!main_relay_stays", "!main_off"], "ru1": ["!ru_alone"]}


def test_switched_off_nothing_moves_by_itself() -> None:
    facts = _facts(_relay("ru1", chooses=False), _relay("he2"), on=False, dns=False)
    assert _said(facts)["main"] == ["!main_names_by_hand", "!main_relay_stays", "!main_off"]


def test_the_dns_half_that_cannot_work() -> None:
    relays = (_relay("ru1"), _relay("he2"))
    assert "!main_names_by_hand" in _said(_facts(*relays, dns_ready=False))["main"]
    assert "!main_no_names" in _said(_facts(*relays, names=0))["main"]
    assert "!main_unwatched" in _said(_facts(_relay("he2")))["main"], "only a relay in Russia can tell that main is cut off"


def test_everything_goes_through_he2_now() -> None:
    """Production on the day of the update: the names at he2, ru1 through it."""
    facts = _facts(_relay("ru1", live=ADDRESS["he2"], current="he2"), _relay("he2"), _relay("he3"), acting=2)
    assert _said(facts)["main"] == ["main_names_there", "main_relay_there", "!main_off"]
    assert _said(facts)["he2"] == ["keys", "acting_next", "user_next"]
    assert _line(facts, "he2", "acting_next") == {"spare": "he3"} and _line(facts, "he2", "user_next")["spare"] == "he3"
    assert _said(facts)["he3"] == ["keys", "spare_left"]


def test_the_last_spare_in_use() -> None:
    facts = _facts(_relay("ru1", live=ADDRESS["he2"], current="he2"), _relay("he2"), acting=2)
    assert _said(facts)["he2"] == ["keys", "!acting_alone", "!user_stays"]
    alive = _facts(_relay("ru1", live=ADDRESS["he2"], current="he2", main_ok=True), _relay("he2"), acting=2)
    assert _said(alive)["he2"] == ["keys", "!acting_alone", "user_main"], "main answers the relay: it goes there"


def test_a_spare_in_use_with_the_names_moved_by_hand_only() -> None:
    facts = _facts(_relay("he2"), _relay("he3"), dns=False, acting=2)
    assert _said(facts)["he2"] == ["keys", "!acting_by_hand"]


def test_a_relay_in_russia_with_another_one() -> None:
    assert _said(_facts(_relay("ru1"), _relay("ru2"), _relay("he2")))["ru1"] == ["ru_next"]
    by_ip = _facts(_relay("ru1", host="203.0.113.11"), _relay("ru2"), _relay("he2"), proxy=True, backup=True)
    assert _said(by_ip)["ru1"] == ["!ru_stuck", "!ru_proxy", "!ru_backup"], "an address is not a name: nothing to move"
    assert _said(_facts(_relay("ru1"), _relay("he2"), proxy=True))["ru1"] == ["!ru_alone", "!ru_proxy"]


def test_the_keys_with_mains_address_are_counted() -> None:
    facts = _facts(_relay("ru1"), _relay("he2"), direct_keys=12, direct_people=7)
    assert _line(facts, "main", "main_direct") == {"keys": 12, "people": 7}


def test_the_text_in_both_languages_fits_a_message() -> None:
    many = [dataclasses.replace(_relay("he2"), id=100 + n, name=f"he-{n}", host=f"he-{n}.example.net") for n in range(20)]
    facts = _facts(_relay("ru1"), _relay("he2"), *many, proxy=True, backup=True, direct_keys=12, direct_people=7)
    for locale in ("ru", "en"):
        with use_locale(locale):
            text = "\n".join(outlook_lines(facts))
            assert len(text) < 3000 and text.count("<b>") == MAX_SHOWN and "ft_if" not in text and "{" not in text
            assert "⚠️" in text
