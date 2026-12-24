"""The UX of the switch of the DNS names (its automatics: tests/test_fallback_auto.py).

Driven against the real FallbackService of tests/test_fallback_mode.py and the
screens of bot/handlers/admin_fallback.py (the fakes of tests/test_admin_fallback_ui.py):

* C1 — «🧭 Настроить имена»: the token (deleted, checked against the zone at once),
  the origin offered, the failover set filled with explained candidates — all checked,
  one confirmation — and the preflight.
* C4 — «Перевести имена» with an empty set opens the candidates, checked, each with why; the
  «move these names» button adds them and the SAME action switches. Every refusal
  names its cause and offers the button that removes it.
"""

from __future__ import annotations

from typing import Any

import pytest
from test_admin_fallback_ui import FakeCallback, FakeMessage, _callbacks, _fsm, _services
from test_fallback_mode import MAIN, ORIGIN, SPARE, TOKEN, ZONE, Fallback, _ready
from test_relay import ADMIN

from bot.fsm.states import AdminFallbackStates
from bot.handlers import admin_fallback, admin_resilience
from bot.keyboards.admin_fallback import name_tag
from i18n import t

pytestmark = pytest.mark.timeout(60)


@pytest.fixture(autouse=True)
def _private_chat(monkeypatch: pytest.MonkeyPatch) -> None:
    async def yes(*_: Any) -> bool:
        return True

    monkeypatch.setattr(admin_fallback, "ensure_private_callback", yes)
    monkeypatch.setattr(admin_fallback, "ensure_private_message", yes)
    monkeypatch.setattr(admin_resilience, "ensure_private_callback", yes)


@pytest.fixture
async def world(tmp_path: Any) -> Any:
    w = await Fallback(tmp_path).start()
    yield w
    await w.close()


async def test_not_set_up_the_advanced_screen_offers_the_setup(world: Fallback) -> None:
    await world.relay("he1", location="external")
    callback = FakeCallback("admin:ft:more")
    await admin_resilience.resilience_more(callback, _fsm(), _services(world))  # type: ignore[arg-type]
    text, markup = callback.message.edits[-1]
    assert "admin:ft:setup" in _callbacks(markup) and "admin:ft:go" not in _callbacks(markup)
    assert t("ft_more_setup") in text


# ── C4: «Перевести имена» with an empty set ───────────────────────────────────


async def test_enable_with_an_empty_set_opens_the_checked_candidates_then_switches(world: Fallback) -> None:
    await world.spare()
    world.cf.add(ZONE, MAIN)
    await world.relay("ru1", target=ZONE, ssh="198.51.100.7", source="198.51.100.7/32")
    services = _services(world)
    state = _fsm()
    on = FakeCallback("admin:ft:go")
    await admin_fallback.fallback_confirm(on, services, state)  # type: ignore[arg-type]
    text, markup = on.message.edits[-1]
    assert f"☑️ <code>{ZONE}</code>" in text, "the candidate is checked"
    assert t("fb_cand_why_sni") in text and t("fb_cand_why_relay", relays="ru1") in text, "each with why"
    assert f"admin:ft:cand:o:{name_tag(ZONE)}" in _callbacks(markup)
    assert "admin:ft:go:names" in _callbacks(markup)
    assert await world.repo.list_names() == [], "nothing was added before the confirmation"

    go = FakeCallback("admin:ft:go:names")
    await admin_fallback.fallback_on_with_names(go, state, services)  # type: ignore[arg-type]
    assert [n.name for n in await world.repo.list_names()] == [ZONE]
    overview = await world.service.overview(ADMIN)
    assert overview.mode_on and overview.state == "on", "the SAME action switched"
    assert "✅ " + t("fb_step_dns") in go.message.edits[-2][0] or "✅ " + t("fb_step_dns") in go.message.edits[-1][0]
    assert SPARE in go.message.edits[-1][0] and _callbacks(go.message.edits[-1][1]) == ["admin:ft"]


async def test_unchecking_every_candidate_is_refused_with_a_reason(world: Fallback) -> None:
    await world.spare()
    services = _services(world)
    state = _fsm()
    toggle = FakeCallback(f"admin:ft:cand:o:{name_tag(ZONE)}")
    await admin_fallback.fallback_candidate_toggle(toggle, state, services)  # type: ignore[arg-type]
    assert f"⬜ <code>{ZONE}</code>" in toggle.message.edits[-1][0]
    go = FakeCallback("admin:ft:go:names")
    await admin_fallback.fallback_on_with_names(go, state, services)  # type: ignore[arg-type]
    assert go.alerts[-1] == (t("fb_cand_nothing_checked"), True)
    assert not (await world.service.overview(ADMIN)).mode_on


async def test_a_refused_switch_names_the_cause_and_the_button_that_fixes_it(world: Fallback) -> None:
    await _ready(world)
    world.cf.token_status = "disabled"
    run = FakeCallback("admin:ft:go:ok")
    await admin_fallback.fallback_switch(run, _fsm(), _services(world))  # type: ignore[arg-type]
    text, markup = run.message.edits[-1]
    assert "❌" in text and "❌ " + t("fb_step_preflight") in text
    assert "admin:ft:tok:set" in _callbacks(markup), "the token's fix"
    assert not (await world.service.overview(ADMIN)).mode_on


async def test_enable_before_the_setup_offers_the_setup(world: Fallback) -> None:
    on = FakeCallback("admin:ft:go")
    await admin_fallback.fallback_confirm(on, _services(world), _fsm())  # type: ignore[arg-type]
    text, markup = on.message.edits[-1]
    assert text == t("fb_on_not_configured") and "admin:ft:setup" in _callbacks(markup)


async def test_the_confirmation_is_the_plan_with_every_step_waiting(world: Fallback) -> None:
    await _ready(world)
    on = FakeCallback("admin:ft:go")
    await admin_fallback.fallback_confirm(on, _services(world), _fsm())  # type: ignore[arg-type]
    text, markup = on.message.edits[-1]
    assert text.count("⚪") == 4 and _callbacks(markup)[0] == "admin:ft:go:ok"


# ── C1: the setup ─────────────────────────────────────────────────────────────


async def test_the_setup_walks_token_origin_names_preflight(world: Fallback) -> None:
    services = _services(world)
    world.token_file.delete()
    world.cf.add(ZONE, MAIN)
    he1 = await world.relay("he1", ssh=SPARE, location="external")
    await world.relay("ru1", target=ZONE, ssh="198.51.100.7", source="198.51.100.7/32")
    state = _fsm()

    start = FakeCallback("admin:ft:setup")
    await admin_fallback.fallback_setup(start, state, services)  # type: ignore[arg-type]
    assert await state.get_state() == AdminFallbackStates.token.state
    assert t("fb_setup_step", step=1, total=4) in start.message.answers[-1][0]

    typed = FakeMessage(TOKEN)
    await admin_fallback.fallback_token_input(typed, state, services)  # type: ignore[arg-type]
    assert typed.deleted and TOKEN not in typed.everything()
    step2, markup = typed.answers[-1]
    assert t("fb_token_zone_ok", zone=f"<code>{ZONE}</code>") in step2
    assert t("fb_setup_step", step=2, total=4) in step2
    assert ORIGIN in step2 and "admin:ft:origin:sug" in _callbacks(markup)

    origin = FakeCallback("admin:ft:origin:sug")
    await admin_fallback.fallback_origin(origin, state, services)  # type: ignore[arg-type]
    assert await world.service.origin() == ORIGIN
    step3 = origin.message.edits[-1][0]
    assert t("fb_setup_step", step=3, total=4) in step3 and f"☑️ <code>{ZONE}</code>" in step3

    names = FakeCallback("admin:ft:setup:names:ok")
    await admin_fallback.fallback_setup_names(names, state, services)  # type: ignore[arg-type]
    assert [n.name for n in await world.repo.list_names()] == [ZONE]
    assert t("fb_setup_step", step=4, total=4) in names.message.edits[-1][0]
    assert await world.service.configured()
    assert (await world.get(he1.id)).external and not (await world.service.overview(ADMIN)).mode_on, "nothing is switched"


async def test_a_token_that_does_not_see_the_zone_says_so(world: Fallback) -> None:
    await world.spare()
    with pytest.raises(Exception) as caught:
        await world.service.check_zone(ADMIN, "other.example.org")
    assert getattr(caught.value, "key", "") == "fb_err_token_zone"
    assert await world.service.check_zone(ADMIN) == ZONE


async def test_a_switch_of_the_bots_own_passes_the_same_preflight(world: Fallback) -> None:
    await _ready(world)
    report = await world.service._switch("failover", None)
    assert report.started and report.complete
    assert "fb_pf_agent_failed" not in [i.key for i in report.preflight.items]  # type: ignore[union-attr]
